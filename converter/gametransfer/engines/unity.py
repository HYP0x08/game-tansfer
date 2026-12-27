"""Unity games: the bridge to game-porter, which is imported unchanged in engines/unity (docs/unity.md).

game-porter runs in a process of its own: it needs a newer Python, and has its own settings and helper programs. Its
events and results have the form that this converter uses for all engines (docs/app-protocol.md), so they pass through.
"""
import hashlib
import json
import os
import queue
import re
import shlex
import signal
import subprocess
import threading
from contextlib import suppress
from pathlib import Path

from .. import boot, cancel, paths, python
from ..detect import some
from ..language import remember, translate
from ..model import Action, Game, InputError, Need, SaveSpec, ToolError

ID, NAME = "unity", "Unity"
PACKAGES = ("steam", "fmod", "unity_player")  # what install_package() takes
HELPERS = ("hlslcc", "il2cpp_toolchain")  # the programs of game-porter's own in its checklist; setup.sh makes them
VERSION = re.compile(rb"\d{1,4}\.\d+\.\d+[abcfpx]\d+(c\d+)?")  # 2022.3.2f1c1 is one of Unity's Chinese edition
OF_UNITY = re.compile(r"UnityCrashHandler(32|64)?\.exe|UnityPlayer\.dll|GameAssembly\.dll", re.I)  # beside every game
SUPPORT = "~/Library/Application Support"
IDENTIFIER = "local.gameporting."  # what game-porter's bundle identifiers begin with
# What game-porter writes although an event says it, too. Its other warnings are only in what it writes
ECHO = re.compile(r"\[(shader_check|boot_test)\] state=|(unsupported|built|Cannot convert): |"
                  r"warning: (FMOD version|Steam library version|Windows-only plug-in|The app's location contains)|"
                  r"Downloading Unity \S+'s Mac player")
STOP_WITHIN = 60  # seconds that game-porter has for removing what it made after a cancel
NO_PYTHON = ("Unity games need Python 3.10 or newer (3.11 for IL2CPP games). Install it from python.org or with "
             "Homebrew (brew install python@3.11), then try again.")


# ---- recognising ---------------------------------------------------------------------------------------------------
def _data_folders(source):
    """The game's <Name>_Data folder: the chosen folder itself, or in it. A chosen program has one with its own name;
    others next to it belong to other games. More than one when that leaves it open."""
    def is_data(path):
        return path.name.lower().endswith("_data") and \
            any(os.path.isfile(path / name) for name in ("globalgamemanagers", "data.unity3d"))
    if is_data(source.folder):
        return [source.folder]
    if source.is_file and not OF_UNITY.fullmatch(source.path.name):
        own = source.find(f"{source.path.stem}_Data")
        return [own] if own and is_data(own) else []
    found = sorted(filter(is_data, map(source.folder.joinpath, source.names(source.folder))))
    # Beside a program that has its data, a folder without one is no second game: nothing could start it on Windows.
    return [data for data in found if _program(data).is_file()] or found


def _program(data):
    return data.parent / f"{data.name[:-5]}.exe"


def _version(data):
    for name in ("data.unity3d", "globalgamemanagers"):  # as Unity: loose files beside a pack are an older version's
        try:
            with open(data / name, "rb") as f:
                found = VERSION.search(f.read(4096))
        except OSError:
            continue
        if found:
            return found.group().decode()
    return None


def inspect(source):
    found = _data_folders(source)
    if not found:
        return None
    data = found[0]
    try:
        lines = (data / "app.info").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    company, product = (lines + ["", ""])[:2]
    exe = _program(data)
    il2cpp = (data.parent / "GameAssembly.dll").is_file() or (data / "il2cpp_data").is_dir()
    problems = []
    if len(found) > 1:
        names = some([path.name[:-5] for path in found], 5)
        problems = [f"This folder has more than one game: {names}. Choose one of them."]
    return Game(engine=ID, engine_name=NAME, engine_version=_version(data), title=product or data.name[:-5],
                company=company or None, folder=data.parent, exe=exe if exe.is_file() else None,
                app_name=_app_name(product or data.name[:-5]), support="experimental", problems=problems,
                evidence=[f"it has a {data.name} folder with Unity's data"],
                facts={"data": str(data), "backend": "il2cpp" if il2cpp else "mono", "product": product})


def _app_name(product):
    """The name game-porter gives the app (assemble.app_identity)."""
    return "".join(c for c in product if c.isalnum() or c in "-_.").lstrip(".") or "Game"


def _identifier(company, product):
    """The bundle identifier game-porter gives the app (assemble.app_identity)."""
    def part(name):
        letters = "".join(c for c in name.lower() if c.isalnum())
        plain = "".join(c for c in letters if c.isascii())
        if not name.strip():
            return "x"
        return plain if plain and plain == letters else \
            (plain or "x") + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    return f"{IDENTIFIER}{part(company)}.{part(product)}"


def saves(game):
    """Unity's place for saves; it can't be moved, so the converter links it (Application.persistentDataPath). None when
    the game doesn't say what it is called."""
    company, product = game.company or "", game.facts["product"]
    folder = save_folder(company, product, _identifier(company, product), game.engine_version)
    return folder and SaveSpec(
        folder, windows="%USERPROFILE%\\AppData\\LocalLow\\<company>\\<product>",
        note="Settings that the game keeps in PlayerPrefs are in ~/Library/Preferences and can't be moved.")


def _folder(*names):
    """~/Library/Application Support/<names>. The names come from the game, so None when one can't be that of a folder:
    a blank one or ".." would lead to the saves of other games, or out of there."""
    if any(not name.strip() or name in (".", "..") or name.startswith("~") or re.search(r"[/\0]", name)
           for name in names):
        return None
    return "/".join((SUPPORT, *names))


def save_folder(company, product, identifier, version):
    """Where a converted app keeps its saves ("~/..."), or None. Unity 6000.0 uses a folder named after the app's
    identifier (<company>/<product> is that of the real Mac game then); otherwise it is <company>/<product>, or in an
    older Unity unity.<company>.<product> when that exists already."""
    own, new, old = _folder(identifier), _folder(company, product), _folder(f"unity.{company}.{product}")
    if (version or "").startswith("6000.0."):
        return own
    return new and next((f for f in (new, own, old) if f and os.path.lexists(paths.expand(f))), new)


def app_save_folder(app, info):
    """The same for a converted app alone, without its report. None for an app that game-porter didn't make."""
    identifier, data = str(info.get("CFBundleIdentifier", "")), Path(app) / "Contents/Resources/Data"
    if not identifier.startswith(IDENTIFIER):
        return None
    company, product = ((data / "app.info").read_text(encoding="utf-8", errors="replace").splitlines() + ["", ""])[:2]
    return save_folder(company, product, identifier, _version(data))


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


def _run(command, folder, output, messages, meanwhile):
    """Run game-porter. output and messages read what it writes to stdout and stderr, in threads of their own.
    meanwhile(process) waits for its end; after a cancel or an error in there it gets the time to remove what it made."""
    proc, readers = None, []
    try:
        with cancel.later():  # or it could go on without anyone knowing of it
            proc = subprocess.Popen(command, cwd=folder, env=_environment(), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                    errors="replace", start_new_session=True)
            for read, stream in (output, proc.stdout), (messages, proc.stderr):
                reader = threading.Thread(target=read, args=(stream,), daemon=True)
                reader.start()
                readers.append((reader, stream))
        meanwhile(proc)
    except BaseException:
        if proc:
            proc.send_signal(signal.SIGINT)
            with suppress(subprocess.TimeoutExpired):
                proc.wait(STOP_WITHIN)
        raise
    finally:
        with cancel.later():
            if proc:
                boot.stop(proc)  # when it doesn't react, and for whatever it has left running
            for reader, stream in readers:
                reader.join(timeout=5)
                if not reader.is_alive():
                    stream.close()


def _answer(command, folder, timeout=600):
    said = {"out": "", "err": ""}
    try:
        _run(command, folder, lambda stream: said.update(out=stream.read()),
             lambda stream: said.update(err=stream.read()), lambda proc: proc.wait(timeout))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolError("The Unity converter didn't answer.", str(exc)) from None
    try:
        return json.loads(said["out"])
    except ValueError:
        raise ToolError("The Unity converter stopped unexpectedly.", (said["err"] or said["out"])[-3000:]) from None


def preflight(game):
    """game-porter's own check: the object of `preflight --json`, without this converter's additions. It names the
    scripts for its helper programs as if somebody were in its folder."""
    out = _answer(*_command("preflight", game.facts["data"], "--json", il2cpp=game.facts["backend"] == "il2cpp"))
    if "error" in out:
        raise InputError(out["error"])
    for action in [need["action"] for need in out["requirements"] if need["action"]]:
        if re.search(r"\bsetup\w*\.sh\b", action["instructions"]):
            action["instructions"] = _setup()
    return out


def _setup():
    script = paths.unity_dir() / "setup.sh"
    if not script.is_file():  # the standalone app: what was there when it was built is inside
        return ("This app was built without some of the helper programs for Unity games. In Terminal, go to the folder "
                "with Game Transfer's source code and run: zsh engines/unity/setup.sh && zsh app/build_app.sh --bundle")
    script = shlex.quote(str(script))
    remember(script)
    return ("The helper programs for Unity games have to be set up once. That needs Apple's Command Line Tools and "
            "the internet, and for games made with IL2CPP also Python 3.11 or newer. In Terminal, run: "
            f"zsh {script}")


def needs(game, config):
    """Only the helper programs that are missing: a conversion would notice that after it got Unity's Mac player, which
    has up to 700 MB. Everything else game-porter says itself."""
    return [Need(need["id"], need["name"], need["kind"], need["status"], need["summary"],
                 action=need["action"] and Action(**need["action"]))
            for need in preflight(game)["requirements"] if need["id"] in HELPERS and need["blocking"]]


def install_package(kind, path):
    return _answer(*_command("preflight", "--install-package", kind, path, "--json"))


def convert(game, output, emit, log, boot_test=True, allow_missing=False):
    """Run game-porter's conversion. Its events go to emit() as they arrive; returns its "done" event."""
    options = ([] if boot_test else ["--no-boot-test"]) + (["--allow-missing-packages"] if allow_missing else [])
    command, folder = _command("convert", game.facts["data"], output, "--progress-json", *options,
                               il2cpp=game.facts["backend"] == "il2cpp")
    events, last, done = queue.SimpleQueue(), [], None

    def results(stream):  # a cancel can't make it lose the line that it is just reading
        nonlocal done
        try:
            for line in stream:
                try:
                    event = dict(json.loads(line))
                except (ValueError, TypeError):
                    log(line.rstrip("\n"))
                    continue
                if event.get("event") == "done":  # the last one
                    done = event
                    break
                events.put(event)
        finally:
            events.put(None)

    def messages(stream):
        for line in stream:
            last.append(line.rstrip("\n"))
            del last[:-40]
            if not ECHO.match(line):
                text = line.rstrip("\n")
                log(translate(f"Warning: {text[9:]}") if text.startswith("warning: ") else text)

    def pass_on(proc):
        for event in iter(events.get, None):
            emit(event)
        proc.wait()
    try:
        _run(command, folder, results, messages, pass_on)
        cancel.no_more()
    except KeyboardInterrupt:
        if not done or done.get("result") != "built":
            raise  # else the app was finished already
    if done is None:
        raise ToolError("The Unity converter stopped unexpectedly.", "\n".join(last))
    return done


def report_of(done):
    try:
        return json.loads(Path(done["report_json"]).read_text(encoding="utf-8"))
    except (KeyError, TypeError, OSError, ValueError):
        return {}


def used_save_folder(done):
    """The folder the converted app saved in during its test start, else the one its Unity version normally uses; None
    when that isn't known."""
    report = report_of(done)
    test, profile = (report.get("validation") or {}).get("boot_test") or {}, report.get("profile") or {}
    wrote = [test["own_save_folder"]] if test.get("wrote_own_folder") else test.get("wrote_real_save_locations") or []
    for place in map(str, wrote):  # the game's settings are among them, a file in ~/Library/Preferences
        if place.startswith(SUPPORT + "/") and _folder(*place[len(SUPPORT) + 1:].split("/")):
            return place
    company, product, identifier = (str(found or "") for found in (
        profile.get("company"), profile.get("product"), report.get("bundle_identifier")))
    return save_folder(company, product, identifier, profile.get("unity"))
