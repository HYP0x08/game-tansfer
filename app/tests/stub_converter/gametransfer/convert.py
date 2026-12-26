"""Stand-in for gametransfer.convert. Modes ($GAMETRANSFER_STUB):

  built           (default) everything went well, nothing was checked; done has only the fields it needs
  no-summary      built, but without a headline and the report's lists (`summary`)
  boot-tested     built, and the checks on this Mac pass
  check-failed    built, but the test start fails
  existing-saves  built, the checks are not available, and the real game has saves on this Mac
  odd             built, but some fields of the events have another type than expected (a newer converter)
  unsupported     the game can't be converted
  failed          the conversion fails
  crash           stops with a traceback and no done event
  slow            3 s per stage
  stubborn        slow, and ignores SIGINT
  quiet           0.5 s per stage and nothing on stderr: stdout events must still arrive as they happen
--no-boot-test and --saves <folder> are honoured. The test-mode launcher only records that it ran.
"""
import json
import os
import signal
import sys
import time
from pathlib import Path

from . import stub
from .stub import emit

MODE = os.environ.get("GAMETRANSFER_STUB") or "built"
CHECK_MODES = ("boot-tested", "check-failed", "existing-saves")


def stage(name, message, progress):
    emit(event="stage", stage=name, message=message, progress=progress)
    if MODE != "quiet":
        print(f"[{name}] working", file=sys.stderr)
    time.sleep(3 if MODE in ("slow", "stubborn") else 0.5 if MODE == "quiet" else 0.1)


def write_reports(out, result):
    report_md, report_json = out / "Stub Game-report.md", out / "Stub Game-report.json"
    report_md.write_text(f"# Stub Game: {result}\n")
    report_json.write_text(json.dumps({"result": result}))
    return {"report_md": str(report_md), "report_json": str(report_json)}


def write_test_mode(out):
    """The test-mode launcher next to the app. This one only records that it ran: it never starts anything."""
    folder = out / "Stub Game-test-mode"
    folder.mkdir(exist_ok=True)
    command = folder / "Play Stub Game in test mode.command"
    command.write_text('#!/bin/zsh\n'
                       '# Stub test-mode launcher: it only records that it ran.\n'
                       'mkdir -p "${0:A:h}/logs"\n'
                       'echo "stub test mode ran: ${0:A}" > "${0:A:h}/logs/stub-launch.log"\n')
    command.chmod(0o755)
    return str(command)


def run_checks(out, boot_test):
    """Stages and check events; returns the done fields that go with them."""
    picture = None
    if not boot_test:
        stage("boot_test", "Skipping the test start", 0.9)
        boot = ("skipped", "The test start was turned off.")
    elif MODE == "existing-saves":
        stage("boot_test", "Skipping the test start (protection not available)", 0.9)
        boot = ("unavailable", "macOS didn't allow a protected test start here, and the game is never test-started "
                               "without that protection.")
    else:
        stage("boot_test", "Test-starting the game (a window opens for a few seconds)", 0.9)
        if MODE == "boot-tested":
            boot = ("passed", "The game started. It kept running for 6 more seconds in a protected test start.")
            picture = ("passed", "The game draws its first screen.")
        else:
            boot = ("failed", "The game closed by itself 2 seconds after it was started. Not seen: it reached its "
                              "first screen.")
    for name, check in (("boot", boot), ("picture", picture)):
        if check:
            emit(event="check", name=name, state=check[0], message=check[1])
    saves = (["~/Library/Application Support/Stub Co/Stub Game", "~/Library/Preferences/unity.Stub Co.Stub Game.plist"]
             if MODE == "existing-saves" else [])
    return {"evidence": "boot-tested" if boot[0] == "passed" else "built", "attention": boot[0] == "failed",
            "existing_saves": saves, "test_mode": write_test_mode(out)}, [boot[1]] if boot[0] == "failed" else []


def main():
    args = stub.record("convert")
    saves_to = stub.option(args, "--saves")
    given = [a for i, a in enumerate(args) if not a.startswith("--") and args[i - 1] != "--saves"]
    if "--progress-json" not in args or len(given) != 2:
        print("stub: expected <game> <output> --progress-json", file=sys.stderr)
        return 2
    out = Path(given[1])
    out.mkdir(parents=True, exist_ok=True)
    if MODE == "stubborn":
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    print(f"stub converter: mode={MODE} game={given[0]}", file=sys.stderr)

    stage("inspect", "Looking at the game", 0)
    print("this line is not JSON")
    emit(event="heartbeat")  # unknown event types are kept as log lines
    if MODE == "unsupported":
        why = "This is a game made with GameMaker. Game Transfer can't convert those yet."
        emit(event="done", result="unsupported", headline="Stub Game can't be converted.", message=why, app=None,
             summary={"what_we_did": [], "whats_missing": [why], "next_steps": ["Check back after an update."]},
             **write_reports(out, "unsupported"))
        return 1
    stage("tools", "Getting the Mac version of Godot (62 MB)", 0.15)
    if MODE == "crash":
        raise RuntimeError("stub crash before any done event")
    stage("assemble", "Putting the Mac app together – “quoted” ✓", 0.5)
    emit(event="warning", message="Windows-only plug-in not included: steam_api64.dll.")
    if MODE == "failed":
        print("Traceback (most recent call last):\n  ...\nValueError: stub failure", file=sys.stderr)
        emit(event="done", result="failed", headline="Conversion failed: the disk is full.",
             message="There isn't enough free space for the app. Free some, or choose an output folder on another disk.",
             app=None, report_md=None, report_json=None, summary=None)
        return 2
    stage("assemble", "Signing the app for this Mac", 0.8)
    app = out / "Stub Game.app"
    app.mkdir(exist_ok=True)
    checked, problems = run_checks(out, "--no-boot-test" not in args) if MODE in CHECK_MODES else ({}, [])
    if checked or saves_to:
        checked["saves"] = stub.move(saves_to) if saves_to else stub.look()
    if MODE == "odd":
        emit(event="check", name="boot", state="from-the-future", message=None)
        checked = {"evidence": 1, "attention": "no", "existing_saves": None, "test_mode": False, "saves": ["unexpected"]}
    missing, steps = [*problems, "The Steam overlay"], ["Open the app and play."]
    if isinstance(checked.get("saves"), dict):
        steps.insert(0, f"Saves are kept in {checked['saves']['location']}. That can be changed at any time.")
    summary = {"what_we_did": ["Recognised the game: Godot 4.6.1.",
                               "Put the game's own files together with the Mac version of its engine.",
                               "Signed the app so that this Mac starts it."],
               "whats_missing": missing, "next_steps": steps}
    headline = "Stub Game was built as a Mac app, not tested yet."
    if MODE in ("boot-tested", "check-failed"):
        headline = "Stub Game is now a Mac app" + (", but a check found a problem." if checked["attention"] else ".")
    elif MODE == "no-summary":
        headline, summary = "", None
    files = write_reports(out, "built")
    stage("report", "Writing the report", 1)
    for text in missing:  # as the real one: the app must list each only once
        emit(event="warning", message=text)
    emit(event="done", result="built", headline=headline, message="", app=str(app), summary=summary, **files, **checked)
    return 0


if __name__ == "__main__":
    sys.exit(main())
