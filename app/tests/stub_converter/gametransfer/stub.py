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
    """The `saves` object, as gametransfer.saves.look() makes it."""
    state = _state()
    gone = bool(state["custom"]) and "Not Connected" in state["custom"]
    return {"folder": NORMAL, "location": state["custom"] or os.path.expanduser(NORMAL), "custom": bool(state["custom"]),
            "exists": not gone, "reachable": not gone, "files": 0 if gone else state["files"]}


def move(chosen):
    """Keep the saves in the game's own folder inside `chosen`; None: in the normal place again."""
    state, before = _state(), look()
    if chosen is not None and Path(chosen).name != APP_NAME:
        chosen = str(Path(chosen) / APP_NAME)  # like the real one: every game gets a folder of its own
    if chosen == state["custom"]:
        return dict(before, moved=0, kept_aside=None, message=f"The saves already are in {before['location']}.")
    has_saves = chosen is not None and "Has Saves" in chosen
    state["custom"] = chosen
    if folder():
        (folder() / "saves.json").write_text(json.dumps(state), encoding="utf-8")
    now, count = look(), before["files"]
    if has_saves:
        message = f"The game now uses the 3 save files already in {now['location']}. Its saves until now were kept in " \
                  f"{before['location']}."
    else:
        message = f"The game now keeps its saves in {now['location']}. {count} save files moved there; the old copy is " \
                  f"still in {before['location']}."
    return dict(now, moved=0 if has_saves else count, kept_aside=before["location"], message=message)
