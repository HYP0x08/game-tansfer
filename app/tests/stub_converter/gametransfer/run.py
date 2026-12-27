"""Stand-in for gametransfer.run. Its "game" is /bin/sleep. Modes ($GAMETRANSFER_RUN_STUB):

  played       (default) the game ends by itself after a second
  long         the game runs until it is stopped
  told         the same, and there is something to say before the game and after it
  slow         getting ready takes long, for cancelling before the game starts
  unsupported  the game can't be played this way
  failed       the game closes right after it was started
  crash        stops with a traceback and no done event
"""
import os
import signal
import subprocess
import sys
import time

from . import stub
from .stub import emit

MODE = os.environ.get("GAMETRANSFER_RUN_STUB") or "played"


def done(result, headline, message=""):
    emit(event="done", result=result, headline=headline, message=message)
    return {"played": 0, "unsupported": 1, "failed": 2}[result]


def cancel(signum, frame):
    """Like the real one: SIGTERM and SIGINT both close the game, once."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    raise KeyboardInterrupt


def play(args, playing):
    """The id of the "game" is added to `playing` once it runs."""
    for message, progress in (("Looking at the game", 0.01), ("Getting the Mac version of Godot (62 MB)", 0.4)):
        emit(event="stage", stage="tools", message=message, progress=progress)
        time.sleep(20 if MODE == "slow" else 0.2)
    if MODE == "unsupported":
        return done("unsupported", "This game can't be played this way.", "The game's data is encrypted.")
    if MODE == "crash":
        raise RuntimeError("stub crash before any done event")
    if stub.option(args, "--saves"):
        print(stub.move(stub.option(args, "--saves"))["message"], file=sys.stderr)
    if MODE == "told":
        emit(event="warning", message=stub.LEFT_OUT)
        emit(event="warning", message="Those in www/save weren't taken.")
    emit(event="stage", stage="start", message="Starting the game", progress=0.95)
    game = subprocess.Popen(["/bin/sleep", "60" if MODE in ("long", "told") else "0.1" if MODE == "failed" else "1"],
                            start_new_session=True)
    try:
        if stub.folder():
            (stub.folder() / "game.pid").write_text(str(game.pid))
        emit(event="playing", pid=game.pid)
        playing.append(game.pid)
        game.wait()
    finally:
        if game.poll() is None:
            game.terminate()
            game.wait()
        if MODE == "told":
            emit(event="warning", message="The game has written files beside its program.")
    if MODE == "failed":
        return done("failed", "The game closed right after it was started.", "ERROR: Couldn't open the game's data.")
    return done("played", "The game has ended.")


def main():
    args = stub.record("run")
    if "--progress-json" not in args:
        print("stub: expected --progress-json", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    playing = []
    try:
        return play(args, playing)
    except KeyboardInterrupt:
        return done("played", "The game was closed.") if playing else done("failed", "Cancelled before the game was started.")


if __name__ == "__main__":
    sys.exit(main())
