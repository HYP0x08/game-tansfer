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
import argparse
import os
import shlex
import sys
from pathlib import Path

from . import __version__
from .language import translate


def launcher():
    """How the program for these commands can be called, by somebody in the folder where this was started. It says
    itself how that was done. The Mac app doesn't use it, and a standalone app has none: then this is None."""
    program = Path(__file__).resolve().parents[2] / "game-transfer"
    return os.environ.get("GAMETRANSFER_COMMAND") or (str(program) if program.is_file() else None)


def command(*words):
    """One of these commands as it can be pasted."""
    program = launcher() or "./game-transfer"
    return " ".join(shlex.quote(str(word)) for word in (program, *words))


def parser(name, values, description):
    """For the arguments of one command. What it can't do without is optional for argparse: typed() asks for it."""
    return argparse.ArgumentParser(prog=f"game-transfer {name}", usage=f"%(prog)s {values} [options]",
                                   description=description)


def typed(ap, argv, needed="Say which game: its .exe or its folder."):
    """The arguments. What people get wrong most is said in their language, without argparse's words for it: a path with
    spaces has no quotes around it, or there is no game at all."""
    args, more = ap.parse_known_args(argv)
    unknown = [word for word in more if word.startswith("-") and word != "-"]  # "Quest - The Game" is a path
    if "output" in args and not unknown:
        if more and not args.output:  # argparse doesn't wait for it any more when an option came before it
            args.output = more.pop(0)
        if args.output and not os.path.lexists(args.game) and os.path.lexists(f"{args.game} {args.output}"):
            more.insert(0, args.output)
    if unknown:
        wrong = f"There is no option {unknown[0]}."
        if not unknown[0].startswith("--"):  # "Quest -Sub Title-" may be a path, too
            wrong = f"There is no option {unknown[0]}. A path with spaces needs quotes around it."
    elif more:
        wrong = f"This is too much: {' '.join(more)}. A path with spaces needs quotes around it."
    elif not args.game and not getattr(args, "install_package", None):
        wrong = needed
    else:
        return args
    ap.print_usage(sys.stderr)
    ap.exit(2, translate(wrong) + "\n")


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
        return convert(rest)
    print(__doc__.strip(), file=sys.stdout if command in ("", "-h", "--help", "help") else sys.stderr)
    return 0 if command in ("", "-h", "--help", "help") else 64


if __name__ == "__main__":
    sys.exit(main())
