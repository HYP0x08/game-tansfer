"""game-transfer: play small Windows games on a Mac.

    game-transfer play <game> [--saves FOLDER]            play the Windows game right away, without converting it
    game-transfer convert <game> [FOLDER] [--saves FOLDER]    make a Mac app of it, in FOLDER or the current folder
    game-transfer check <game>                            what kind of game is it, and can it be converted?
    game-transfer saves <app or game>                     where are the saves?
    game-transfer saves <app or game> --move-to FOLDER    keep them somewhere else, e.g. on another disk
    game-transfer saves <app or game> --default           bring them back to the normal place
    game-transfer saves <app or game> --use FOLDER        go on with others: the Windows game's, a backup, kept ones

<game> is the game's .exe or its folder. "game-transfer <command> --help" shows all options.
"""
import os
import shlex
import sys
from pathlib import Path

from . import __version__


def command(*words):
    """One of these commands as it can be pasted, for somebody in the folder where this program was started. The
    launcher says how that was done."""
    program = os.environ.get("GAMETRANSFER_COMMAND") or "./game-transfer"
    return " ".join(shlex.quote(str(word)) for word in (program, *words))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    if command in ("-V", "--version", "version"):
        print(f"Game Transfer {__version__}")
        return 0
    if command == "play":
        from .run import main as run
        return run(rest)
    if command == "check":
        from .preflight import main as check
        return check(rest)
    if command == "saves":
        from .saves import main as saves
        return saves(rest)
    if command == "convert":
        from .convert import main as convert
        values = [a for i, a in enumerate(rest) if not a.startswith("-") and (not i or rest[i - 1] not in
                                                                              ("--saves", "--test"))]
        if len(values) == 1:
            rest = rest + [str(Path.cwd())]
        return convert(rest)
    print(__doc__.strip(), file=sys.stdout if command in ("", "-h", "--help", "help") else sys.stderr)
    return 0 if command in ("", "-h", "--help", "help") else 64


if __name__ == "__main__":
    sys.exit(main())
