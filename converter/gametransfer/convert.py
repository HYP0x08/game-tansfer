"""Convert a Windows game into a Mac app.

    python3 -m gametransfer.convert <game> [output folder] [--saves FOLDER] [--test auto|quiet|window|off]
                                    [--allow-missing-packages] [--progress-json]

Writes <Name>.app, <Name>-report.md and .json, and <Name>-test-mode/ into the output folder (without one: the current
folder). The game is only read; nothing that exists is overwritten, except earlier reports whose app isn't there.
Everything is put together in a hidden folder next to the result, so a conversion that fails or is cancelled leaves
nothing behind.
Events and exit codes: docs/app-protocol.md.
"""
import atexit
import errno
import json
import os
import re
import shutil
import sys
import time
import traceback
from contextlib import suppress
from pathlib import Path

from . import boot, cancel, detect, language, macapp, preflight, report as reports, saves
from .cli import parser, typed
from .language import translate
from .model import InputError, TransferError, disk_gone, reason
from .paths import alive, expand, inside, load_config, shown
from .pipeline import Context

WORK = ".game-transfer-work-"
# What changes in a message while a step goes on: "(about a minute)", then "(2 of 3 parts)"; ": 5 min so far"
COUNTED = re.compile(r" \((about a minute|[\d,]+ of .*)\)|: [^:]* so far$|\d")
# The test start: without a window where the engine can do that, and with one only if that found a problem; never with
# a window; with a window, for a look at the first screen; not at all
TESTS = ("auto", "quiet", "window", "off")


class MissingError(TransferError):
    kind = "packages"


def convert(path, output, test=None, allow_missing=False, saves_to=None, config=None, emit=None, log=None):
    """Convert one game. Returns the report. Errors are reported (report, "done" event) and then raised.
    test: one of TESTS; None: what $GAMETRANSFER_TEST says, else "auto"."""
    emit, log, started = emit or (lambda event: None), log or (lambda text: None), time.time()
    report = {"result": "failed", "warnings": [], "did": [], "checks": {}, "advice": []}
    made, files, ctx = [], None, None  # what this run created; removed again when it fails or is cancelled
    atexit.register(_remove, made)  # if a cancel comes just when that begins
    try:
        emit({"event": "stage", "stage": "inspect", "message": "Looking at the game", "progress": 0.01})
        preflight.check_mac()
        game, backend = detect.identify(path)
        engine = f"{translate(game.engine_name)} {game.engine_version or ''}".rstrip()
        log(f"[inspect] {game.title}: {engine} ({translate('; ').join(map(translate, game.evidence))})")
        test = test or os.environ.get("GAMETRANSFER_TEST") or "auto"
        if test not in TESTS:
            raise InputError(f"The test start can be {', '.join(TESTS)}, but not {test}.")
        output = expand(output).absolute()
        _output_folder(output, game)
        if saves_to is not None and backend is not None and not game.problems:  # before the long work, not after it
            spec = backend.saves(game)
            if spec is None:
                raise InputError(saves.UNKNOWN)
            saves.refuse_when_open(spec.folder, game.app_name)
            saves.check(spec.folder, saves_to, game.app_name, avoid=_game_folder(game))
        config = config if config is not None else load_config()
        needs = preflight.checklist(game, backend, config)
        if hasattr(backend, "convert") and not any(need.blocking for need in needs):
            return _delegated(game, backend, output, emit, log, test, allow_missing, saves_to)
        report["profile"] = dict(preflight.describe(game, backend), input=str(expand(path).absolute()),
                                 facts=game.facts)
        app, test_dir = output / f"{game.app_name}.app", output / f"{game.app_name}-test-mode"
        files = output / f"{game.app_name}-report.json", output / f"{game.app_name}-report.md"
        _nothing_in_the_way(app, test_dir, *files)
        checked = report["preflight"] = preflight.result(game, needs)
        report["warnings"] += checked["warnings"]
        report["advice"] += preflight.steps(need for need in checked["requirements"] if need["blocking"])
        if checked["blockers"] or not checked["ok"] and not allow_missing:
            if checked["missing_packages"] and not checked["blockers"]:
                raise MissingError(" ".join(checked["missing_packages"]), advice=report["advice"])
            report["result"] = "unsupported"
            report["blockers"] = checked["blockers"] + checked["missing_packages"] + checked["unsupported_packages"]
            return _finish(report, files, emit)
        report["warnings"] += checked["missing_packages"] + checked["unsupported_packages"]

        with cancel.later():  # here and below: what was made and the note about it go together
            work = _work_folder(output)
            made.append(work)
        ctx = Context(work, config, emit, log)
        ctx.step("tools", 0.03, 0.45, f"Getting the Mac version of {game.engine_name}")
        runtime = backend.prepare(game, ctx)
        ctx.step("assemble", 0.45, 0.80, "Putting the Mac app together")
        builder = macapp.AppBuilder(work / app.name, game.app_name, game.title,
                                    macapp.identifier(game.engine, game.title or game.app_name))
        builder.info[macapp.ENGINE_KEY] = f"{game.engine} {game.engine_version or ''}".strip()
        spec = backend.saves(game)
        builder.info[macapp.SAVES_KEY] = spec.folder
        backend.build(game, runtime, builder, ctx)
        builder.finish(extra_icons=[game.exe] if game.exe else [])
        ctx.step("assemble", 0.80, 0.88, "Signing the app for this Mac")
        macapp.sign(builder.path)
        _nothing_in_the_way(app)
        with cancel.later():
            builder.path.rename(app)
            made.append(app)
        report["did"] += ["Put the game's own files together with the Mac version of its engine.",
                          "Signed the app so that this Mac starts it."]
        with cancel.later():
            test_dir.mkdir()
            made.append(test_dir)
        plan = backend.boot(game)
        report["test_mode"] = str(boot.write_test_mode(test_dir, app, game.title, plan, spec.folder))
        _checks(report, app, test_dir, plan, spec, ctx, emit, test)
        report["saves"] = _saves(report, spec, saves_to, game, ctx)
        report["warnings"] += [w for w in ctx.warnings if w not in report["warnings"]]
        report.update(result="built", app=str(app), seconds=round(time.time() - started, 1))
        shutil.rmtree(work, ignore_errors=True)
        cancel.no_more()
        made.clear()
        return _finish(report, files, emit, ctx.warnings)
    except (Exception, KeyboardInterrupt) as exc:
        cancel.no_more()
        _remove(made)
        if not isinstance(exc, _Reported):
            _failed(exc, report, files, emit)
        raise


def _remove(made):
    while made:
        shutil.rmtree(made[-1], ignore_errors=True)
        made.pop()


class _Reported(TransferError):
    """An error whose "done" event was sent already."""


def _checks(report, app, test_dir, plan, spec, ctx, emit, test):
    """The protected test start and, where the engine can make one, the picture check. A check that breaks is noted; it
    never fails a built app. A start without a window can fail because of just that. Then a normal start has to show
    the problem too, unless the engine is sure of it or no window may be shown."""
    def note(name, done):
        report["checks"][name] = done
        emit({"event": "check", "name": name, "state": done["state"], "message": done["message"]})
    starts = {"auto": [plan.quiet, plan], "quiet": [plan.quiet], "window": [plan], "off": []}[test]
    starts, tried = [start for start in starts if start], []
    if not starts:
        ctx.step("boot_test", 0.88, 0.99, "Skipping the test start")
        return note("boot", boot.record("skipped", "The test start was turned off." if test == "off" else
                                        "This engine can't be test-started without showing a window, so it wasn't."))
    for start in starts:
        ctx.step("boot_test", 0.88, 0.99, "Test-starting the game (without a window or sound)" if start is plan.quiet else
                 "Test-starting the game (a window opens for a few seconds)")
        tried.append((start, *_test_start(app, test_dir, start, spec, ctx)))
        if tried[-1][1]["state"] == "passed" or start.sure and tried[-1][1]["state"] == "failed":
            break
    # the last start counts, unless it couldn't be made
    start, done, picture = next((t for t in reversed(tried) if t[1]["state"] != "unavailable"), tried[-1])
    note("boot", dict(done, window=start is plan, other_starts=[t[1] for t in tried if t[1] is not done]))
    if done.get("real_saves_changed"):
        ctx.warn("The game's save files changed during the test start. The game itself can't reach them then, so another "
                 "program did that. If you weren't playing this game just then, have a look at your saves.")
    if picture:
        note("picture", picture)
    elif done["state"] == "passed" and start is plan.quiet:
        note("picture", boot.record("skipped", "The test start showed no window, so the first screen wasn't looked at."))


def _test_start(app, test_dir, start, spec, ctx):
    """(the record of the test start, that of the picture check or None)"""
    def careful(check, *args):
        try:
            return check(*args)
        except (OSError, ValueError, TransferError) as exc:
            return dict(boot.record("unavailable", f"The check stopped: {reason(exc)}"), traceback=traceback.format_exc())

    def both():
        with boot.Protected(app, test_dir, start, spec.folder, ctx.runtimes) as place:
            done = careful(boot.boot_test, place, lambda m, f: ctx.stage(m, 0.8 * f))
            look = start.picture and done["state"] == "passed"
            return done, careful(boot.picture_test, place, lambda m, f: ctx.stage(m, 0.8 + 0.2 * f)) if look else None
    done = careful(both)
    return done if isinstance(done, tuple) else (done, None)


def _saves(report, spec, saves_to, game, ctx):
    """Put the saves where the user wants them and bring those that came with the game. Problems here are warnings.
    Returns what saves.look() does, and what saves.move() did when it was asked to. Once something has changed there, it's
    too late for a cancel: the app is ready."""
    moved = {}
    try:
        if saves_to is not None:
            moved = _moved(spec.folder, saves_to, game, game.app_name, ctx.warn, last=True)
            if not moved["other_saves"]:  # else it was a warning
                ctx.log(translate(moved["message"]))
        with cancel.later(last=True):
            if saves.seed(spec):
                ctx.log(translate("Copied the saves that came with the Windows game."))
    except (TransferError, OSError) as exc:
        ctx.warn(f"The save folder couldn't be set up: {reason(exc)}")
    if spec.note:
        ctx.warn(spec.note)
    now, left = dict(moved, **saves.look(spec.folder)), saves.left_out(spec, game.folder)
    if left:
        ctx.warn(left["message"])
        report["advice"].append(saves.instead(left, now, report["profile"]["input"]))
        now["other_saves"] = now.get("other_saves") or left["other_saves"]
    return now


def _moved(folder, saves_to, game, name, warn, last=False):
    saves.refuse_when_open(folder, name)
    out = saves.move(folder, saves_to, name, avoid=_game_folder(game), last=last)
    if out["other_saves"]:  # the new place had saves already: the user has to know which ones the game uses
        warn(out["message"])
    return out


def _delegated(game, backend, output, emit, log, test, allow_missing, saves_to):
    """A backend that does the whole conversion itself (Unity): pass its events on and add the save folder. Its test
    start always shows a window."""
    done = dict(backend.convert(game, output, emit, log, test in ("auto", "window"), allow_missing))
    cancel.no_more()
    emit = _whoever_listens(emit)
    start, _, more = (done.get("headline") or "").partition(": ")
    if more and (done.get("message") or "").startswith(more.rstrip(".\u2026")):
        done["headline"] = start + "."  # "Conversion failed: <what the message says>"
    report = backend.report_of(done)
    about = report["summary"] = dict(report.get("summary") or {})
    done["saves"], done["summary"] = None, _lists(about)
    if done["result"] == "built":
        folder, moved = backend.used_save_folder(done), {}

        def warn(text):
            emit({"event": "warning", "message": text})
            about["whats_missing"] = done["summary"]["whats_missing"] = [*done["summary"]["whats_missing"], text]
        try:
            if saves_to is not None:
                emit({"event": "stage", "stage": "report", "message": "Setting up the save folder", "progress": 1.0})
                if folder is None:
                    raise InputError(saves.UNKNOWN)
                moved = _moved(folder, saves_to, game, Path(done["app"]).stem, warn)
                if not moved["other_saves"]:  # else it was a warning
                    log(translate(moved["message"]))
        except (TransferError, OSError) as exc:
            warn(f"The save folder couldn't be set up: {reason(exc)}")
        done["saves"] = dict(moved, **saves.look(folder)) if folder else None
    emit(done)
    report = dict(report, result=done["result"], app=done.get("app"), saves=done["saves"], done=done)
    if done["result"] == "failed":
        raise _Reported(done.get("message") or done.get("headline") or "The conversion failed.")
    return report


# ---- folders -------------------------------------------------------------------------------------------------------
def _game_folder(game):
    """The folder that is only read, or None when the game is a file in a folder with other things."""
    return game.folder if game.whole_folder else None


def _output_folder(output, game):
    if any(part.lower().endswith(".app") for part in Path(os.path.realpath(output)).parts):
        raise InputError("Choose an output folder that isn't inside an app.")
    if game.whole_folder and inside(output, game.folder):
        raise InputError("Choose an output folder outside the game's folder: that one is only read, never changed.")
    try:
        output.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise disk_gone(output) or InputError(f"The output folder can't be used: {reason(exc)}.") from None
    if not os.access(output, os.W_OK):
        raise InputError(f"Nothing can be written into {output}. Choose another output folder.")


def _nothing_in_the_way(*paths):
    for path in paths:
        if os.path.lexists(path) and not (path.name.endswith(("-report.json", "-report.md")) and _old_report(path)):
            raise FileExistsError(f"{path} exists already. Move it away, or choose another output folder.")


def _old_report(path):
    """An empty file or a report that this converter wrote. Without its app (that is looked for first), it may be
    replaced."""
    try:
        if not path.stat().st_size:
            return True
        found = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        return isinstance(found, dict) and {"result", "converter", "summary"} <= set(found)
    except (OSError, ValueError):
        return False


def _work_folder(output):
    """A hidden folder of this process in the output folder. Those that a crash or a power cut left are removed: they
    are this converter's own and hold nothing but unfinished apps. They have to be old as well: on a disk that several
    Macs use, a process of another Mac isn't seen from here."""
    for old in output.glob(WORK + "*"):
        pid = old.name[len(WORK):]
        try:
            if pid.isdigit() and not old.is_symlink() and not alive(int(pid)) and \
                    time.time() - old.stat().st_mtime > 3600:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
    work = output / f"{WORK}{os.getpid()}"
    work.mkdir()
    try:
        (work / "link").symlink_to("target")
        (work / "link").unlink()
    except OSError as exc:
        shutil.rmtree(work, ignore_errors=True)
        if exc.errno == errno.ENOSPC:
            raise
        if exc.errno == errno.ENAMETOOLONG:
            raise InputError(f"The output folder can't be used: {reason(exc)}.") from None
        raise InputError("Mac apps can't be stored on this disk: it has no links, which they need. Choose an output "
                         "folder on another disk. The saves can be kept on this one.") from None
    return work


# ---- the end -------------------------------------------------------------------------------------------------------
def _done(result, headline, message, **more):
    return dict({"event": "done", "result": result, "headline": headline, "message": message, "app": None,
                 "report_md": None, "report_json": None, "evidence": None, "attention": False, "existing_saves": [],
                 "test_mode": None, "saves": None, "summary": None}, **more)


def _whoever_listens(emit):
    """For the end, when everything is in place: nothing fails any more because the reader of the events has gone."""
    def tell(event):
        try:
            emit(event)
        except BrokenPipeError:
            pass
    return tell


def _finish(report, files, emit, told=()):
    """told: the warnings that were sent already."""
    cancel.no_more()
    emit = _whoever_listens(emit)
    emit({"event": "stage", "stage": "report", "message": "Writing the report", "progress": 1.0})
    built = report["result"] == "built"
    try:
        about = reports.write(report, *files)
    except OSError as exc:
        if not built:
            raise
        report["warnings"].append(f"The report couldn't be written: {reason(exc)}.")
        about, files = reports.summary(report), (None, None)
    for text in about["whats_missing"] if built else ():
        if text not in told:
            emit({"event": "warning", "message": text})
    emit(_done(report["result"], about["headline"], "" if built else " ".join(about["whats_missing"]),
               app=report.get("app"), report_json=files[0] and str(files[0]), report_md=files[1] and str(files[1]),
               evidence=about["evidence"],
               attention=about["attention"], test_mode=report.get("test_mode"), saves=report.get("saves"),
               summary=_lists(about)))
    return report


def _lists(summary):
    """The report's lists for the "done" event, where they get translated. The report itself is always English."""
    return {name: summary.get(name) or [] for name in ("what_we_did", "whats_missing", "next_steps")}


def explain(exc):
    """(kind, headline, message) in plain words."""
    if isinstance(exc, KeyboardInterrupt):
        return "cancelled", "Conversion cancelled.", "The conversion was stopped before it finished."
    if isinstance(exc, FileExistsError):
        text = str(exc) if "exists already" in str(exc) else f"{exc.filename or exc} exists already."
        return "exists", "Conversion failed: there already are files with this game's name.", text
    text = str(exc) if len(str(exc)) <= 1000 else str(exc)[:1000] + " \u2026"
    if isinstance(exc, TransferError):
        return exc.kind, "Conversion failed.", text
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return "space", "Conversion failed: the disk is full.", \
                "There isn't enough free space for the app. Free some, or choose an output folder on another disk."
        return "files", "Conversion failed.", \
            f"{shown(exc.filename)} can't be used: {reason(exc)}." if exc.filename else reason(exc)
    return "unexpected", "Conversion failed: something unexpected went wrong.", f"{type(exc).__name__}: {text}"[:300]


def _failed(exc, report, files, emit):
    kind, headline, message = explain(exc)
    report["result"] = "failed"
    report["error"] = {"kind": kind, "headline": headline, "message": message, "detail": getattr(exc, "detail", "")}
    if kind in ("unexpected", "files"):
        report["error"]["detail"] = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    written = {}
    if files and kind not in ("exists", "cancelled"):
        try:
            reports.write(report, *files)
            written = {"report_json": str(files[0]), "report_md": str(files[1])}
        except OSError:
            pass
    emit(_done("failed", headline, message, summary=_lists(reports.summary(report)) if report["advice"] else None,
               **written))


# ---- command -------------------------------------------------------------------------------------------------------
def json_events():
    """Keep the real stdout for events; whatever else is printed, by child processes too, goes to stderr."""
    sys.stdout.flush()
    events = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)

    def emit(event):
        events.write(language.as_json(event))
        events.flush()
    return emit


def on_screen():
    """(emit, log) for somebody who reads along: each step, what the checks have shown, what the log has beyond that, and
    in Terminal one line below it all that says how far it is. A download of some hundred MB says nothing else until it
    is finished."""
    live, shown, said = bool(sys.stderr) and sys.stderr.isatty(), "", (None, "")

    def log(text, end="\n"):  # as one piece: Unity's messages come from threads
        print(("\r    \r" if live else "") + text + end + shown, end="", file=sys.stderr, flush=True)

    def words(event):
        nonlocal said
        text, before = event.get("message") or "", said
        if event["event"] == "stage":
            said = event["stage"], COUNTED.sub("", text)
            return "" if said == before else f"[{said[0]}] {translate(text)}"
        if event["event"] == "check":
            name = reports.NAMES.get(event["name"])
            about = f"{translate(name)} ({translate(event['state'])}): " if name else ""
            return f"[{said[0]}] {about}{translate(text)}"
        if event["event"] == "warning" and said[0] != "report":  # those of the report are in the list at the end
            return f"[{said[0]}] {translate(f'Warning: {text}')}"
        return ""

    def emit(event):
        nonlocal shown
        line, before = words(event), shown
        shown = f"{event['progress']:.0%}" if live and event["event"] == "stage" else ""
        if line or shown != before:
            with suppress(OSError):  # the window was closed: that comes as a signal, too
                log(line, end="\n" if line else "")
    return emit, log


def options(name, values, description):
    ap = parser(name, values, description)
    ap.add_argument("game", nargs="?", help="the game's .exe or its folder")
    ap.add_argument("--saves", metavar="FOLDER", help="keep the game's saves in this folder")
    ap.add_argument("--progress-json", action="store_true", help="print one JSON event per line (docs/app-protocol.md)")
    return ap


def main(argv=None):
    ap = options("convert", "<game> [FOLDER]", "Convert a Windows game into a Mac app.")
    ap.add_argument("output", nargs="?", metavar="FOLDER", help="for the app; without it, the folder that you are in")
    ap.add_argument("--test", choices=TESTS, help="the test start of the app: auto (without a window where the engine can "
                    "do that, and with one only if that finds a problem), quiet (never with a window), window (with one, "
                    "for a look at the first screen) or off")
    ap.add_argument("--no-boot-test", dest="test", action="store_const", const="off", help="the same as --test off")
    ap.add_argument("--allow-missing-packages", action="store_true",
                    help="convert even when a part of the game has no Mac version, without that part")
    args = typed(ap, argv)
    language.any_terminal()
    cancel.on_signals()
    emit, log = on_screen()
    if args.progress_json:
        emit = json_events()
    without = "Can be converted without the parts above (--allow-missing-packages)."
    try:
        report = convert(args.game, args.output or os.curdir, args.test, args.allow_missing_packages, args.saves,
                         emit=emit, log=log)
    except (Exception, KeyboardInterrupt) as exc:
        kind, _headline, message = explain(exc)
        print(translate(f"Not converted: {message}"), file=sys.stderr)
        for text in getattr(exc, "advice", ()):
            print("- " + translate(text), file=sys.stderr)
        if isinstance(exc, MissingError):
            print(translate(without), file=sys.stderr)
        if kind == "unexpected":
            traceback.print_exc()
        return 2
    if not args.progress_json:
        about = report.get("summary") or {}
        print(translate(about.get("headline", "")))
        for text in (about.get("whats_missing") or []) + (report.get("advice") or []):
            print("- " + translate(text))
        if report.get("app"):
            print(report["app"])
        elif (report.get("preflight") or {}).get("can_override"):
            print(translate(without))
    return 0 if report["result"] == "built" else 1


if __name__ == "__main__":
    sys.exit(main())
