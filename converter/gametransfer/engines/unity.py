"""Unity games: the bridge to game-porter, which is imported unchanged in engines/unity (docs/unity.md).

game-porter runs in a process of its own: it needs a newer Python, and has its own settings and helper programs. Its
events and results have the form that this converter uses for all engines (docs/app-protocol.md), so they pass through.
"""
import json
import os
import re
import subprocess
import threading
from pathlib import Path

from .. import paths, python
from ..model import Game, InputError, SaveSpec, ToolError

ID, NAME = "unity", "Unity"
VERSION = re.compile(rb"\d{1,4}\.\d+\.\d+[abcfpx]\d+")
SUPPORT = "~/Library/Application Support"
NO_PYTHON = ("Unity games need Python 3.10 or newer (3.11 for IL2CPP games). Install it from python.org or with "
             "Homebrew (brew install python@3.11), then try again.")


# ---- recognising ---------------------------------------------------------------------------------------------------
def _data_folder(folder):
    """The game's <Name>_Data folder: the chosen folder itself, or in it."""
    def is_data(path):
        return path.name.lower().endswith("_data") and path.is_dir() and \
            ((path / "globalgamemanagers").is_file() or (path / "data.unity3d").is_file())
    if is_data(folder):
        return folder
    try:
        found = sorted(p for p in folder.iterdir() if is_data(p))
    except OSError:
        return None
    return found[0] if found else None


def _version(data):
    for name in ("globalgamemanagers", "data.unity3d"):
        try:
            with open(data / name, "rb") as f:
                found = VERSION.search(f.read(4096))
        except OSError:
            continue
        if found:
            return found.group().decode()
    return None


def inspect(source):
    data = _data_folder(source.folder)
    if source.is_file and data:  # an .exe next to several games: its own data folder
        own = source.folder / f"{source.path.stem}_Data"
        data = own if _data_folder(own) == own else data
    if not data:
        return None
    try:
        lines = (data / "app.info").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    company, product = (lines + ["", ""])[:2]
    exe = data.parent / f"{data.name[:-5]}.exe"
    il2cpp = (data.parent / "GameAssembly.dll").is_file() or (data / "il2cpp_data").is_dir()
    return Game(engine=ID, engine_name=NAME, engine_version=_version(data), title=product or data.name[:-5],
                company=company or None, folder=data.parent, exe=exe if exe.is_file() else None,
                app_name=_app_name(product or data.name[:-5]),
                evidence=[f"it has a {data.name} folder with Unity's data"],
                facts={"data": str(data), "backend": "il2cpp" if il2cpp else "mono", "product": product})


def _app_name(product):
    """The name game-porter gives the app (assemble.app_identity)."""
    return "".join(c for c in product if c.isalnum() or c in "-_.") or "Game"


def saves(game):
    """Unity's place for saves; it can't be moved, so the converter links it (Application.persistentDataPath)."""
    return SaveSpec(f"{SUPPORT}/{game.company or 'DefaultCompany'}/{game.facts.get('product') or game.title}",
                    windows="%USERPROFILE%\\AppData\\LocalLow\\<company>\\<product>",
                    note="Settings that the game keeps in PlayerPrefs are in ~/Library/Preferences and can't be moved.")


def save_folder(company, product, identifier, version, home=None):
    """Where a converted app keeps its saves ("~/..."). Unity 6000.0 uses a folder named after the app's identifier;
    otherwise it is <company>/<product>, or in an older Unity unity.<company>.<product> when that exists already."""
    new, own, old = f"{company}/{product}", identifier, f"unity.{company}.{product}"
    names = [own, new, old] if (version or "").startswith("6000.0.") else [new, own, old]
    order = [f"{SUPPORT}/{name}" for name in names if name]
    return next((f for f in order if os.path.lexists(paths.expand(f, home))), order[0])


def app_save_folder(app, info):
    """The same for a converted app alone, without its report."""
    data = Path(app) / "Contents/Resources/Data"
    company, product = ((data / "app.info").read_text(encoding="utf-8", errors="replace").splitlines() + ["", ""])[:2]
    return save_folder(company, product, info.get("CFBundleIdentifier", ""), _version(data))


# ---- running game-porter -------------------------------------------------------------------------------------------
def _environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    root = paths.unity_dir()
    if paths.data_dir() != paths.ROOT / "tools":  # the standalone app: nothing may be written into it
        env.setdefault("GAMEPORT_DATA_DIR", str(paths.data_dir() / "unity"))
    if (root / "pydeps").is_dir():
        env.setdefault("GAMEPORT_LIFT_PYTHONPATH", str(root / "pydeps"))
    return env


def _command(module, *args, il2cpp=False):
    root = paths.unity_dir()
    if not (root / "converter/gameport").is_dir():
        raise ToolError(f"The Unity converter is missing ({paths.shown(root)}).")
    interpreter = python.find((3, 11), (3, 10)) if il2cpp else python.find((3, 10))
    if not interpreter:
        raise ToolError(NO_PYTHON)
    return [interpreter, "-m", f"gameport.{module}", *map(str, args)], str(root / "converter")


def _answer(command, folder, timeout=600):
    try:
        done = subprocess.run(command, cwd=folder, env=_environment(), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolError("The Unity converter didn't answer.", str(exc)) from None
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise ToolError("The Unity converter stopped unexpectedly.", (done.stderr or done.stdout)[-3000:]) from None


def preflight(game):
    """game-porter's own check: the object of `preflight --json`, without this converter's additions."""
    out = _answer(*_command("preflight", game.facts["data"], "--json", il2cpp=game.facts["backend"] == "il2cpp"))
    if "error" in out:
        raise InputError(out["error"])
    return out


def install_package(kind, path):
    return _answer(*_command("preflight", "--install-package", kind, path, "--json"))


def convert(game, output, emit, log, boot_test=True, allow_missing=False):
    """Run game-porter's conversion. Its events go to emit() as they arrive; returns its "done" event."""
    options = ([] if boot_test else ["--no-boot-test"]) + (["--allow-missing-packages"] if allow_missing else [])
    command, folder = _command("convert", game.facts["data"], output, "--progress-json", *options,
                               il2cpp=game.facts["backend"] == "il2cpp")
    proc = subprocess.Popen(command, cwd=folder, env=_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                            start_new_session=True)
    last = []

    def messages():
        for line in proc.stderr:
            last.append(line.rstrip("\n"))
            del last[:-40]
            log(line.rstrip("\n"))
    reader = threading.Thread(target=messages, daemon=True)
    reader.start()
    done = None

    def events():
        nonlocal done
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                log(line.rstrip("\n"))
                continue
            if event.get("event") == "done":
                done = event
            else:
                emit(event)
    try:
        events()
        proc.wait()
    except KeyboardInterrupt:  # cancelled: it removes what it made, then sends its "done"
        proc.send_signal(2)
        try:
            events()
            proc.wait(timeout=60)
        except (KeyboardInterrupt, subprocess.TimeoutExpired):
            proc.kill()
        raise
    finally:
        reader.join(timeout=5)
        proc.stdout.close()
        proc.stderr.close()
    if done is None:
        raise ToolError("The Unity converter stopped unexpectedly.", "\n".join(last))
    return done


def report_of(done):
    try:
        return json.loads(Path(done["report_json"]).read_text(encoding="utf-8"))
    except (KeyError, TypeError, OSError, ValueError):
        return {}


def used_save_folder(done):
    """The folder the converted app saved in during its test start, else the one its Unity version normally uses."""
    report = report_of(done)
    boot, profile = (report.get("validation") or {}).get("boot_test") or {}, report.get("profile") or {}
    if boot.get("wrote_own_folder") and boot.get("own_save_folder"):
        return boot["own_save_folder"]
    wrote = [p for p in boot.get("wrote_real_save_locations") or [] if not p.endswith(".plist")]
    return wrote[0] if wrote else save_folder(profile.get("company", ""), profile.get("product", ""),
                                              report.get("bundle_identifier", ""), profile.get("unity"))
