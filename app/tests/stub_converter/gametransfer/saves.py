"""Stand-in for gametransfer.saves: looks, moves (--move-to), brings back (--default) and goes on with others (--use). A folder
whose path contains "Has Saves" already has saves; one with "Not Allowed" is refused; one with "Not Connected" is on a disk
that is gone; one with "Slow" takes a second. While there is a file $GAMETRANSFER_STUB_DIR/disk-gone, every chosen folder is
gone."""
import json
import sys
import time

from . import stub


def main():
    args = stub.record("saves")
    folder, source = stub.option(args, "--move-to"), stub.option(args, "--use")
    if "--json" not in args:
        print("stub: expected --json", file=sys.stderr)
        return 2
    if folder and "Slow" in folder:
        time.sleep(1)
    if folder and "Not Allowed" in folder:
        print(json.dumps(stub.localized({"ok": False, "error": f"Saves can't be kept in {folder}: Permission denied."}),
                         ensure_ascii=False))
        return 2
    if folder or "--default" in args:
        out = stub.move(folder)
    elif source:
        out = stub.use(source)
    else:
        out = stub.answer(f"The game's save folder is {stub.NORMAL} (3 save files).")
    print(json.dumps(stub.localized(dict(out, ok=True, game="Stub Game")), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
