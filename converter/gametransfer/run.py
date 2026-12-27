"""Play a Windows game with its engine's Mac version, without making an app.

    python3 -m gametransfer.run <game> [--saves FOLDER] [--progress-json]

The game folder is only read. The saves are the ones the converted app uses, so playing first and converting later
keeps the progress. Events: docs/app-protocol.md.
"""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from . import boot, cancel, convert, detect, preflight, saves
from .cli import typed
from .language import translate
from .model import TransferError
from .paths import expand, load_config
from .pipeline import Context


class NotPossible(TransferError):
    kind = "unsupported"


def play(path, saves_to=None, config=None, emit=None, log=None, limit=None):
    """Start the game and wait until it is closed. limit: stop it after so many seconds (tests).
    Returns (exit code or None, the last lines it wrote, how many seconds it ran)."""
    emit, log = emit or (lambda event: None), log or (lambda text: None)
    emit({"event": "stage", "stage": "inspect", "message": "Looking at the game", "progress": 0.01})
    preflight.check_mac()
    game, backend = detect.identify(path)
    if game.problems or backend is None:
        raise NotPossible(" ".join(game.problems))
    if not hasattr(backend, "run"):
        raise NotPossible(f"{game.engine_name} games can only be played after they were converted into an app.")
    config = config if config is not None else load_config()
    checklist = preflight.checklist(game, backend, config)
    missing = [need.as_json() for need in checklist if need.blocking]
    blockers = [need for need in missing if not need["overridable"]]
    if blockers:
        raise NotPossible(" ".join(need["summary"] for need in blockers), advice=preflight.steps(blockers))
    without = [need.summary for need in checklist if need.id == "unreadable"]
    for text in [need["summary"] for need in missing] + preflight.steps(missing) + without:  # it goes without
        log(translate(text))
    last = bytearray()  # a game may write for hours: only the end is kept

    def keep(data):
        last.extend(data)
        del last[:-20000]
    output, work, after = boot.Output(keep), None, None
    try:
        with cancel.later():
            work = Path(tempfile.mkdtemp(prefix="game-transfer-run-"))
            atexit.register(shutil.rmtree, work, ignore_errors=True)  # if a cancel comes at the "finally" below
        ctx = Context(work, config, emit, log)
        ctx.step("tools", 0.03, 0.95, f"Getting the Mac version of {game.engine_name}")
        runtime = backend.prepare(game, ctx)
        spec = backend.saves(game)
        if saves_to is not None:
            saves.refuse_when_open(spec.folder, game.app_name)
            moved = saves.move(spec.folder, saves_to, game.app_name, avoid=convert._game_folder(game))
            if moved["other_saves"]:  # there were saves already: the user has to know which ones the game uses
                emit({"event": "warning", "message": moved["message"]})
            else:
                log(translate(moved["message"]))
        folder, new = _save_folder(spec), not saves.look(spec.folder)["files"]
        if (saves.seed(spec) or new) and spec.note:  # it may say which of the Windows game's saves these are
            emit({"event": "warning", "message": spec.note})
        left = saves.left_out(spec, game.folder)
        if left:
            emit({"event": "warning", "message": left["message"]})
            log(translate(saves.instead(left, saves.look(spec.folder), path)))
        ctx.step("start", 0.95, 1.0, "Starting the game")
        inner = work / "run"
        inner.mkdir()
        how = backend.run(game, runtime, folder, inner)
        after = how.after and atexit.register(how.after)  # as above
        with saves.playing(spec.folder):
            output.start([str(a) for a in how.argv], env={**os.environ, **how.env}, cwd=str(how.cwd or inner))
            started = time.monotonic()
            emit({"event": "playing", "pid": output.proc.pid})
            try:
                output.proc.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                pass
            code, seconds = output.proc.poll(), time.monotonic() - started
            output.stop()
        lines = boot.COLOURS.sub("", bytes(last).decode("utf-8", "replace")).splitlines()[-40:]
        for line in lines:
            log(line)
        return code, lines, seconds
    finally:
        with cancel.later():
            output.stop()
            atexit.unregister(after)
            said = after and after()
            if work:
                shutil.rmtree(work, ignore_errors=True)  # links to the game are removed, never followed
            if said:
                emit({"event": "warning", "message": said})


def _save_folder(spec):
    """The save folder as the engine sees it, ready to be written to."""
    now, folder = saves.look(spec.folder), expand(spec.folder)
    if now["problem"]:
        raise TransferError(now["problem"])
    Path(now["location"]).mkdir(parents=True, exist_ok=True)
    return folder


def main(argv=None):
    args = typed(convert.options("play", "<game>", "Play a Windows game on this Mac without converting it."), argv)
    cancel.on_signals()
    (send, log), playing = convert.on_screen(), []
    if args.progress_json:
        send = convert.json_events()

    def emit(event):
        if event["event"] == "playing":
            playing.append(event["pid"])
        send(event)

    def done(result, headline, message="", advice=(), new=True):
        cancel.no_more()
        emit({"event": "done", "result": result, "headline": headline, "message": message})
        if result != "played" or not args.progress_json:
            log(translate(message if message and new else headline))
        for text in advice:
            log("- " + translate(text))
        return {"played": 0, "unsupported": 1}.get(result, 2)
    try:
        code, lines, seconds = play(args.game, args.saves, emit=emit, log=log)
    except KeyboardInterrupt:
        return done("played", "The game was closed.") if playing else \
            done("failed", "Cancelled before the game was started.")
    except NotPossible as exc:
        return done("unsupported", "This game can't be played this way.", str(exc), exc.advice)
    except (TransferError, OSError) as exc:
        return done("failed", "The game couldn't be started.", convert.explain(exc)[2])
    except Exception as exc:
        traceback.print_exc()
        return done("failed", "The game couldn't be started.",
                    f"Something unexpected went wrong: {type(exc).__name__}: {exc}")
    if code and seconds < 20:  # some engines also end a normal game with another code than 0
        return done("failed", "The game closed right after it was started.", "\n".join(lines[-5:]),
                    new=False)  # these lines were in the log as they came
    return done("played", "The game has ended.")


if __name__ == "__main__":
    sys.exit(main())
