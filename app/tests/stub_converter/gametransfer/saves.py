"""Stand-in for gametransfer.saves: looks, moves (--move-to) and brings back (--default). A folder whose path contains
"Has Saves" already has saves; one with "Not Allowed" is refused; one with "Not Connected" is on a disk that is gone."""
import json
import sys

from . import stub


def main():
    args = stub.record("saves")
    folder = stub.option(args, "--move-to")
    if "--json" not in args:
        print("stub: expected --json", file=sys.stderr)
        return 2
    if folder and "Not Allowed" in folder:
        print(json.dumps({"ok": False, "error": f"Saves can't be kept in {folder}: Permission denied."}))
        return 2
    if folder or "--default" in args:
        out = stub.move(folder)
        if not folder:
            out["message"] = f"The game keeps its saves in the normal place again, {stub.NORMAL}. {out['moved']} save files " \
                             f"copied back; the folder {out['kept_aside']} is still there."
    else:
        out = dict(stub.look(), moved=0, kept_aside=None)
        out["message"] = f"{out['files']} save files in {out['location']}."
    print(json.dumps(stub.localized(dict(out, ok=True, game="Stub Game")), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
