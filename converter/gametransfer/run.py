"""Play a Windows game with its engine's Mac version, without making an app.

    python3 -m gametransfer.run <game> [--saves FOLDER] [--progress-json]

The game folder is only read. The saves are the ones the converted app uses, so playing first and converting later
keeps the progress. Events: docs/app-protocol.md.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from . import boot, convert, detect, preflight, saves
from .model import TransferError
from .paths import expand, load_config
from .pipeline import Context


class NotPossible(TransferError):
    kind = "unsupported"


def play(path, saves_to=None, config=None, emit=None, log=None, limit=None):
    """Start the game and wait until it is closed. limit: stop it after so many seconds (tests).
    Returns (exit code or None, the last lines it wrote)."""
    emit, log = emit or (lambda event: None), log or (lambda text: None)
    emit({"event": "stage", "stage": "inspect", "message": "Looking at the game", "progress": 0.01})
    preflight.check_mac()
    game, backend = detect.identify(path)
    if game.problems or backend is None:
        raise NotPossible(" ".join(game.problems))
    if not hasattr(backend, "run"):
        raise NotPossible(f"{game.engine_name} games can only be played after they were converted into an app.")
    config = config if config is not None else load_config()
    blockers = [n.summary for n in preflight.checklist(game, backend, config) if n.blocking and not n.overridable]
    if blockers:
        raise NotPossible(" ".join(blockers))
    work = Path(tempfile.mkdtemp(prefix="game-transfer-run-"))
    proc = None
    try:
        ctx = Context(work, config, emit, log)
        ctx.step("tools", 0.03, 0.95, f"Getting the Mac version of {game.engine_name}")
        runtime = backend.prepare(game, ctx)
        spec = backend.saves(game)
        if saves_to:
            log(saves.move(spec.folder, saves_to, game.app_name)["message"])
        folder = _save_folder(spec)
        saves.seed(spec)
        ctx.step("start", 0.95, 1.0, "Starting the game")
        inner = work / "run"
        inner.mkdir()
        how = backend.run(game, runtime, folder, inner)
        last = bytearray()  # a game may write for hours: only the end is kept

        def keep(data):
            last.extend(data)
            del last[:-20000]
        output = boot.Output(keep)
        proc = output.start([str(a) for a in how.argv], env={**os.environ, **how.env}, cwd=str(how.cwd or inner))
        emit({"event": "playing", "pid": proc.pid})
        try:
            proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            pass
        code = proc.poll()
        boot.stop(proc)
        output.finish()
        lines = boot.COLOURS.sub("", bytes(last).decode("utf-8", "replace")).splitlines()[-40:]
        for line in lines:
            log(line)
        return code, lines
    finally:
        boot.stop(proc)
        shutil.rmtree(work, ignore_errors=True)  # links to the game are removed, never followed


def _save_folder(spec):
    """The save folder as the engine sees it, ready to be written to."""
    now, folder = saves.look(spec.folder), expand(spec.folder)
    if not now["reachable"]:
        raise TransferError(f"The folder with the saves, {now['location']}, can't be reached now. Connect that disk, "
                            "or set the save folder back to the normal place.")
    Path(now["location"]).mkdir(parents=True, exist_ok=True)
    return folder


def main(argv=None):
    ap = convert.options("Play a Windows game on this Mac without converting it.", "gametransfer.run")
    args = ap.parse_args(argv)
    convert.cancel_on_signals()
    emit = convert.json_events() if args.progress_json else lambda event: None

    def log(text):
        print(text, file=sys.stderr, flush=True)

    def done(result, headline, message=""):
        emit({"event": "done", "result": result, "headline": headline, "message": message})
        if result != "played" or not args.progress_json:
            log(message or headline)
    started = time.monotonic()
    try:
        code, lines = play(args.game, args.saves, emit=emit, log=log)
    except KeyboardInterrupt:
        done("played", "The game was closed.")
        return 0
    except NotPossible as exc:
        done("unsupported", "This game can't be played this way.", str(exc))
        return 1
    except (TransferError, OSError) as exc:
        done("failed", "The game couldn't be started.", str(exc))
        return 2
    except Exception as exc:
        traceback.print_exc()
        done("failed", "The game couldn't be started.", f"Something unexpected went wrong: {type(exc).__name__}: {exc}")
        return 2
    if code and time.monotonic() - started < 20:  # some engines also end a normal game with another code than 0
        done("failed", "The game closed right after it was started.", "\n".join(lines[-5:]))
        return 2
    done("played", "The game has ended.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
