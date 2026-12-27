"""What the stand-in commands share (see __init__.py)."""
import importlib.util
import json
import os
import platform
import sys
import unicodedata
from pathlib import Path

APP_NAME = "Stub Game"
NORMAL = "~/Library/Application Support/Game Transfer/Saves/" + APP_NAME
LEFT_OUT = "The saves of the Windows game (1 save file) aren't used, because the save folder has files already."
ENVIRONMENT = ("PATH", "PYTHONUNBUFFERED", "PYTHONIOENCODING", "PYTHONDONTWRITEBYTECODE", "PYTHONNOUSERSITE", "PYTHONPATH",
               "PYTHONHOME", "GAMETRANSFER_DATA_DIR", "GAMEPORT_DATA_DIR", "GAMETRANSFER_LANG", "GAMETRANSFER_TEST")


def folder():
    path = os.environ.get("GAMETRANSFER_STUB_DIR")
    return Path(path) if path else None


def record(module):
    """Note this call. Returns its arguments. Swift's Process hands over decomposed letters (NFD: ゲ in two parts), which
    name the same file but aren't the same text, so they are noted the way people type them."""
    if folder():
        call = {"module": module, "argv": [unicodedata.normalize("NFC", a) for a in sys.argv[1:]], "cwd": os.getcwd(),
                "python": platform.python_version(), "pid": os.getpid(),
                "env": {name: os.environ[name] for name in ENVIRONMENT if name in os.environ}}
        with open(folder() / "calls.jsonl", "a", encoding="utf-8") as out:
            out.write(json.dumps(call, ensure_ascii=False) + "\n")
    return sys.argv[1:]


def option(args, name):
    """The value after an option, or None."""
    return args[args.index(name) + 1] if name in args else None


def localized(answer):
    """The texts in the language the app asked for, as far as the real converter has them: its own language.py and
    translations are used, so that the pictures of a Chinese window look like the real ones."""
    source = Path(__file__).resolve().parents[4] / "converter/gametransfer/language.py"
    if os.environ.get("GAMETRANSFER_LANG", "en") == "en" or not source.is_file():
        return answer
    spec = importlib.util.spec_from_file_location("real_language", source)
    language = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(language)
    return language.localized(answer)


def emit(**event):
    """One event. Printed without flush on purpose: the app has to make Python's output unbuffered."""
    print(json.dumps(localized(event), ensure_ascii=False))


# ---- the save folder ---------------------------------------------------------------------------------------------------
def _state():
    path = folder() / "saves.json" if folder() else None
    return json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {"custom": None, "files": 3}


def look():
    """The `saves` object, as gametransfer.saves.look() makes it. While there is a file $GAMETRANSFER_STUB_DIR/left-out, the
    Windows game has saves that aren't used."""
    state = _state()
    where = state["custom"] or os.path.expanduser(NORMAL)
    gone = "Not Connected" in where or (bool(state["custom"]) and (folder() / "disk-gone").exists())
    others = {"other_saves": "/Games/Stub Game", "message": LEFT_OUT} if folder() and (folder() / "left-out").exists() else {}
    return {"folder": NORMAL, "location": where, "custom": bool(state["custom"]), "exists": not gone, "reachable": not gone,
            "readable": True, "files": 0 if gone else state["files"],
            "problem": f"The saves are in {where}, which can't be reached now. Connect that disk, or go back to the normal "
                       "place." if gone else None, **others}


def answer(message, moved=0, kept_aside=None, other_saves=None):
    """What gametransfer.saves says after a change."""
    return dict(look(), moved=moved, kept_aside=kept_aside, other_saves=other_saves, message=message)


def move(chosen):
    """Keep the saves in the game's own folder inside `chosen`; None: in the normal place again."""
    state, before = _state(), look()
    if chosen is not None and Path(chosen).name != APP_NAME:
        chosen = str(Path(chosen) / APP_NAME)  # like the real one: every game gets a folder of its own
    if chosen == state["custom"]:
        return answer(f"The saves already are in {before['location']}.")
    if folder():
        (folder() / "saves.json").write_text(json.dumps(dict(state, custom=chosen)), encoding="utf-8")
    now, old, count = look()["location"], before["location"], before["files"]
    if chosen is None:
        return answer(f"The game keeps its saves in the normal place again, {NORMAL}. {count} save files copied back; the "
                      f"folder {old} is still there.", count, old)
    if "Has Saves" in chosen:
        return answer(f"The game now uses the 3 save files already in {now}, last saved 2026-12-24 19:04. Its saves until "
                      f"now, last saved 2026-12-26 21:30, were kept in {old}.", 0, old, old)
    return answer(f"The game now keeps its saves in {now}. {count} save files moved there; the old copy is still in {old}.",
                  count, old)


def use(source):
    """Go on with a copy of the saves in `source`."""
    kept = f"{look()['location']} (kept 2026-12-26 21.45.10)"
    return answer(f"The game now uses the 3 save files from {source}, last saved 2026-12-26 21:30. Its saves until now, last "
                  f"saved 2026-12-24 19:04, were kept in {kept}.", 3, kept, kept)
