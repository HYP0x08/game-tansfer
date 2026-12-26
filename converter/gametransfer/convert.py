"""Convert a Windows game into a Mac app.

    python3 -m gametransfer.convert <game> <output folder> [--saves FOLDER] [--no-boot-test]
                                    [--allow-missing-packages] [--progress-json]

Writes <Name>.app, <Name>-report.md and .json, and <Name>-test-mode/ into the output folder. The game is only read;
nothing that exists is overwritten, except the reports of an earlier try that made no app. Everything is put together
in a hidden folder next to the result, so a conversion that fails or is cancelled leaves nothing behind.
Events and exit codes: docs/app-protocol.md.
"""
import argparse
import errno
import json
import os
import re
import shutil
import signal
import sys
import time
import traceback
from pathlib import Path

from . import boot, detect, language, macapp, preflight, report as reports, saves
from .model import InputError, ToolError, TransferError
from .paths import load_config
from .pipeline import Context

WORK = ".game-transfer-work-"


class MissingError(TransferError):
    kind = "packages"


def convert(path, output, boot_test=True, allow_missing=False, saves_to=None, config=None, emit=None, log=None):
    """Convert one game. Returns the report. Errors are reported (report, "done" event) and then raised."""
    emit, log, started = emit or (lambda event: None), log or (lambda text: None), time.time()
    report = {"result": "failed", "warnings": [], "did": [], "checks": {}}
    made, files, ctx = [], None, None  # what this run created; removed again when it fails or is cancelled
    try:
        emit({"event": "stage", "stage": "inspect", "message": "Looking at the game", "progress": 0.01})
        preflight.check_mac()
        game, backend = detect.identify(path)
        log(f"[inspect] {game.title}: {game.engine_name} {game.engine_version or ''} ({'; '.join(game.evidence)})")
        output = Path(output).expanduser().absolute()
        _output_folder(output, game if backend else None)
        if saves_to and backend is not None and not game.problems:
            saves.check(backend.saves(game).folder, saves_to, game.app_name)  # before the long work, not after it
        if backend is not None and hasattr(backend, "convert"):
            return _delegated(game, backend, output, emit, log, boot_test, allow_missing, saves_to)
        report["profile"] = dict(preflight.describe(game, backend), input=str(Path(path).absolute()), facts=game.facts)
        app, test_dir = output / f"{game.app_name}.app", output / f"{game.app_name}-test-mode"
        files = output / f"{game.app_name}-report.json", output / f"{game.app_name}-report.md"
        _nothing_in_the_way(app, test_dir, *files)
        config = config if config is not None else load_config()
        needs = preflight.checklist(game, backend, config)
        checked = report["preflight"] = preflight.result(game, needs)
        report["warnings"] += checked["warnings"]
        if checked["blockers"] or not checked["ok"] and not allow_missing:
            if checked["missing_packages"] and not checked["blockers"]:
                raise MissingError(" ".join(checked["missing_packages"]))
            report["result"], report["blockers"] = "unsupported", checked["blockers"] + checked["unsupported_packages"]
            return _finish(report, files, emit)
        report["warnings"] += checked["missing_packages"] + checked["unsupported_packages"]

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
        builder.path.rename(app)
        made.append(app)
        report["did"] += ["Put the game's own files together with the Mac version of its engine.",
                          "Signed the app so that this Mac starts it."]
        test_dir.mkdir()
        made.append(test_dir)
        plan = backend.boot(game)
        report["test_mode"] = str(boot.write_test_mode(test_dir, app, game.title, plan, spec.folder))
        _checks(report, app, test_dir, plan, spec, ctx, emit, boot_test)
        report["saves"] = _saves(spec, saves_to, game, ctx)
        report["warnings"] += [w for w in ctx.warnings if w not in report["warnings"]]
        report.update(result="built", app=str(app), seconds=round(time.time() - started, 1))
        shutil.rmtree(work, ignore_errors=True)
        made = []
        return _finish(report, files, emit)
    except (Exception, KeyboardInterrupt) as exc:
        for folder in reversed(made):
            shutil.rmtree(folder, ignore_errors=True)
        if not isinstance(exc, _Reported):
            _failed(exc, report, files, emit)
        raise


class _Reported(TransferError):
    """An error whose "done" event was sent already."""


def _checks(report, app, test_dir, plan, spec, ctx, emit, wanted):
    """The protected test start and, where the engine can make one, the picture check. A check that breaks is noted;
    it never fails a built app."""
    ctx.step("boot_test", 0.88, 0.99, "Test-starting the game" if wanted else "Skipping the test start")

    def run(name, check, *args):
        try:
            done = check(*args)
        except (OSError, ValueError, TransferError) as exc:
            done = dict(boot.record("unavailable", f"The check stopped: {exc}"), traceback=traceback.format_exc())
        report["checks"][name] = done
        ctx.log(f"{name}: {done['state']}. {done['message']}")
        emit({"event": "check", "name": name, "state": done["state"], "message": done["message"]})
        return done
    if not wanted:
        run("boot", boot.record, "skipped", "The test start was turned off.")
        return
    done = run("boot", boot.boot_test, app, test_dir, plan, spec.folder, lambda m, f: ctx.stage(m, 0.8 * f))
    if plan.picture and done["state"] == "passed":
        run("picture", boot.picture_test, app, test_dir, plan, lambda m, f: ctx.stage(m, 0.8 + 0.2 * f))


def _saves(spec, saves_to, game, ctx):
    """Put the saves where the user wants them and bring those that came with the game. Problems here are warnings.
    Returns what saves.look() does, and what saves.move() did when it was asked to."""
    moved = {}
    try:
        if saves_to:
            moved = saves.move(spec.folder, saves_to, game.app_name)
            ctx.log(moved["message"])
        if saves.seed(spec):
            ctx.log("Copied the saves that came with the Windows game.")
    except (TransferError, OSError) as exc:
        ctx.warn(f"The save folder couldn't be set up: {exc}")
    if spec.note:
        ctx.warn(spec.note)
    return dict(moved, **saves.look(spec.folder))


def _delegated(game, backend, output, emit, log, boot_test, allow_missing, saves_to):
    """A backend that does the whole conversion itself (Unity): pass its events on and add the save folder."""
    done = dict(backend.convert(game, output, emit, log, boot_test, allow_missing))
    report = backend.report_of(done)
    done["saves"], done["summary"] = None, _lists(report.get("summary") or {})
    if done["result"] == "built":
        folder, moved = backend.used_save_folder(done), {}
        try:
            if saves_to:
                emit({"event": "stage", "stage": "report", "message": "Setting up the save folder", "progress": 1.0})
                moved = saves.move(folder, saves_to, Path(done["app"]).stem)
        except (TransferError, OSError) as exc:
            emit({"event": "warning", "message": f"The save folder couldn't be set up: {exc}"})
        done["saves"] = dict(moved, **saves.look(folder))
    emit(done)
    report = dict(report, result=done["result"], app=done.get("app"), saves=done["saves"], done=done)
    if done["result"] == "failed":
        raise _Reported(done.get("message") or done.get("headline") or "The conversion failed.")
    return report


# ---- folders -------------------------------------------------------------------------------------------------------
def _output_folder(output, game):
    place = Path(os.path.realpath(output))
    if any(p.suffix.lower() == ".app" for p in (place, *place.parents)):
        raise InputError("Choose an output folder that isn't inside an app.")
    if game and game.whole_folder and Path(os.path.realpath(game.folder)) in (place, *place.parents):
        raise InputError("Choose an output folder outside the game's folder: that one is only read, never changed.")
    try:
        output.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InputError(f"The output folder can't be used: {exc.strerror or exc}.") from None
    if not os.access(output, os.W_OK):
        raise InputError(f"Nothing can be written into {output}. Choose another output folder.")


def _nothing_in_the_way(*paths):
    for path in paths:
        if os.path.lexists(path) and not (path.name.endswith(("-report.json", "-report.md")) and _made_no_app(path)):
            raise FileExistsError(f"{path} exists already. Move it away, or choose another output folder.")


def _made_no_app(path):
    """A report of an earlier try that made no app may be replaced."""
    try:
        text = path.with_suffix(".json").read_text(encoding="utf-8")
        return json.loads(text).get("result") in ("unsupported", "failed")
    except (OSError, ValueError, AttributeError):
        return False


def _work_folder(output):
    """A hidden folder of this process in the output folder. Those of converters that aren't running any more (after
    a crash or a power cut) are removed: they are this converter's own and hold nothing but unfinished apps."""
    for old in output.glob(WORK + "*"):
        pid = old.name[len(WORK):]
        if pid.isdigit() and not old.is_symlink() and not _alive(int(pid)):
            shutil.rmtree(old, ignore_errors=True)
    work = output / f"{WORK}{os.getpid()}"
    work.mkdir()
    try:
        (work / "link").symlink_to("target")
        (work / "link").unlink()
    except OSError:
        shutil.rmtree(work, ignore_errors=True)
        raise InputError("Mac apps can't be stored on this disk: its format (exFAT, FAT or NTFS) is made for Windows. "
                         "Choose an output folder on another disk. The saves can be kept on this one.") from None
    return work


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


# ---- the end -------------------------------------------------------------------------------------------------------
def _done(result, headline, message, **more):
    return dict({"event": "done", "result": result, "headline": headline, "message": message, "app": None,
                 "report_md": None, "report_json": None, "evidence": None, "attention": False, "existing_saves": [],
                 "test_mode": None, "saves": None, "summary": None}, **more)


def _finish(report, files, emit):
    emit({"event": "stage", "stage": "report", "message": "Writing the report", "progress": 1.0})
    built = report["result"] == "built"
    try:
        about = reports.write(report, *files)
    except OSError as exc:
        if not built:
            raise
        report["warnings"].append(f"The report couldn't be written: {exc.strerror or exc}.")
        about, files = reports.summary(report), (None, None)
    for text in about["whats_missing"] if built else ():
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
    if isinstance(exc, TransferError):
        return exc.kind, "Conversion failed: " + _sentence(str(exc)), str(exc)
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return "space", "Conversion failed: the disk is full.", \
                "There isn't enough free space for the app. Free some, or choose an output folder on another disk."
        return "files", f"Conversion failed: {_sentence(exc.strerror or str(exc))}", str(exc)
    return "unexpected", "Conversion failed: something unexpected went wrong.", f"{type(exc).__name__}: {exc}"[:300]


def _sentence(text):
    first = re.split(r"(?<=[.!?])\s", text)[0].strip()
    return first if first.endswith((".", "!", "?")) else first + "."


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
    emit(_done("failed", headline, message, **written))


# ---- command -------------------------------------------------------------------------------------------------------
def cancel_on_signals():
    """SIGTERM works like Ctrl-C, once: a second one must not interrupt the clean-up."""
    def cancel(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)


def json_events():
    """Keep the real stdout for events; whatever else is printed, by child processes too, goes to stderr."""
    sys.stdout.flush()
    events = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)

    def emit(event):
        events.write(json.dumps(language.localized(event), ensure_ascii=False) + "\n")
        events.flush()
    return emit


def options(description, prog):
    ap = argparse.ArgumentParser(prog=prog, description=description)
    ap.add_argument("game", help="the game's .exe or its folder")
    ap.add_argument("--saves", metavar="FOLDER", help="keep the game's saves in this folder")
    ap.add_argument("--progress-json", action="store_true", help="print one JSON event per line (docs/app-protocol.md)")
    return ap


def main(argv=None):
    ap = options("Convert a Windows game into a Mac app.", "gametransfer.convert")
    ap.add_argument("output", help="the folder for the app")
    ap.add_argument("--no-boot-test", action="store_true", help="don't test-start the app")
    ap.add_argument("--allow-missing-packages", action="store_true",
                    help="convert even when a part of the game has no Mac version, without that part")
    args = ap.parse_args(argv)
    cancel_on_signals()
    emit = json_events() if args.progress_json else None
    try:
        report = convert(args.game, args.output, not args.no_boot_test, args.allow_missing_packages, args.saves,
                         emit=emit, log=lambda text: print(text, file=sys.stderr, flush=True))
    except (Exception, KeyboardInterrupt) as exc:
        kind, _headline, message = explain(exc)
        print(language.translate(f"Not converted: {message}"), file=sys.stderr)
        if kind == "unexpected":
            traceback.print_exc()
        return 2
    if not emit:
        about = report.get("summary") or {}
        print(language.translate(about.get("headline", "")))
        for text in about.get("whats_missing") or []:
            print("- " + language.translate(text))
        if report.get("app"):
            print(report["app"])
    return 0 if report["result"] == "built" else 1


if __name__ == "__main__":
    sys.exit(main())
