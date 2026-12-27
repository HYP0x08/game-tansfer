"""Stand-in for gametransfer.preflight. Modes ($GAMETRANSFER_PREFLIGHT_STUB):

  ready               (default) a Godot game; its Mac runtime will be downloaded; it can be played without converting
  experimental        an RPG Maker VX Ace game; its backend is experimental
  missing-runtime     the same game, but the Mac version of its engine has to be put on this Mac first
  recognized          a GameMaker game: known, but there is no converter for it
  unity               a Unity game with everything ready; it can't be played without converting
  missing-packages    a Unity game that needs FMOD and Steam, with an unknown plug-in
  unsupported-plugin  a Unity game with Wwise, which has no Mac version
  engine-blocker      a Unity game that is too old: nothing can be done
  can-run-blocked     a runnable engine, but this game has something that can't be overridden
  long-names          long Japanese and Chinese names, and many warnings
  hints               three warnings and three notes, about all kinds of things
  few-hints           the same with two of each
  newer               a newer converter: unknown values, and fields of another type
  invalid             no game there (exit code 2)
  crash               stops with a traceback and no JSON, as a broken Python setup would
  slow                takes 30 s
--install-package <kind> <path> succeeds unless the file name contains "bad". It copies nothing.
"""
import json
import os
import sys
import time
from pathlib import Path

from . import stub

MODE = os.environ.get("GAMETRANSFER_PREFLIGHT_STUB") or "ready"


def need(id, name, kind, status, summary, detail=None, version=None, files=(), action=None):
    return {"id": id, "name": name, "kind": kind, "status": status, "blocking": status in ("missing", "unsupported"),
            "overridable": kind in ("package", "plugin"), "summary": summary, "detail": detail,
            "version_needed": version, "files": list(files), "action": action}


def game(engine, name, version, support="supported", product="Stub Game", can_run=True, saves=True, **more):
    return dict({"engine": engine, "engine_name": name, "engine_version": version, "support": support,
                 "product": product, "company": "Stub Co", "app_name": stub.APP_NAME, "can_run": can_run,
                 "saves": stub.look() if saves else None, "evidence": ["the stub says so"], "unity": None,
                 "backend": None, "architecture": None, "packed_data": False, "shader_count": None,
                 "video_clips": None}, **more)


def unity(version="2022.3.38f1"):
    return game("unity", "Unity", version, can_run=False, unity=version, backend="mono", architecture="x64",
                shader_count=12, video_clips=0)


RUNTIME = need("engine", "Godot 4.6.1", "engine", "ready",
               "The Mac version of Godot 4.6.1 will be downloaded once (about 62 MB).", version="4.6.1")
EDITOR = need("unity", "Unity 2022.3.38f1 (Mac Build Support - Mono)", "tool", "ready",
              "Unity 2022.3.38f1's Mac player will be downloaded from Unity when you convert (Mac Build Support (Mono), "
              "212 MB, once for this Unity version). No Unity Editor needed.",
              "https://download.unity3d.com/stub/UnitySetup-Mac-Mono-Support-for-Editor-2022.3.38f1.pkg", "2022.3.38f1",
              action={"kind": "unity_player", "label": "Use Downloaded Package…",
                      "url": "https://download.unity3d.com/stub.pkg", "install_dir": None, "accept_extensions": ["pkg"],
                      "instructions": "Already have UnitySetup-Mac-Mono-Support-for-Editor-2022.3.38f1.pkg? Choose it "
                                      "instead of downloading it again. Download… gets it with your web browser."})
HLSLCC = need("hlslcc", "Shader translator (HLSLcc)", "tool", "ready", "Shader translator (HLSLcc) is ready.")
XINPUT = need("plugin:xinputinterface64", "Windows controller helper (XInputInterface64.dll)", "plugin", "optional",
              "XInputInterface64.dll is only needed on Windows.", files=["Plugins/x86_64/XInputInterface64.dll"])
FMOD = need("fmod", "FMOD for Unity 2.02", "package", "missing",
            "This game's sound uses FMOD 2.02.20, and there is no Mac FMOD library on this Mac yet.",
            "The game needs 412 FMOD functions", "2.02.20", ["Plugins/x86_64/fmodstudio.dll"],
            {"kind": "fmod", "label": "Add FMOD Package…", "url": "https://www.fmod.com/download",
             "instructions": "Download FMOD for Unity 2.02.x (best 2.02.20 or newer; the first two numbers must match), "
                             "the .unitypackage, from fmod.com (free account needed), then add it here or put it in "
                             "/stub/tools/fmod.",
             "install_dir": "/stub/tools/fmod", "accept_extensions": ["unitypackage", "bundle"]})
STEAM = need("steam", "Steamworks.NET 20.2.0", "package", "missing",
             "This game uses Steam, and there is no Mac Steam library on this Mac yet.",
             "The game needs 902 Steam functions", "20.2.0", ["Plugins/x86_64/steam_api64.dll"],
             {"kind": "steam", "label": "Add Steamworks.NET Package…",
              "url": "https://github.com/rlabrecque/Steamworks.NET/releases",
              "instructions": "Download Steamworks.NET_20.2.0.unitypackage (listed under release 20.2.0, Assets) from the "
                              "Steamworks.NET releases page, then add it here or put it in /stub/tools/steamworks-net.",
              "install_dir": "/stub/tools/steamworks-net", "accept_extensions": ["unitypackage", "bundle", "dylib"]})
UNKNOWN = need("plugin:groundsdk", "GRoundSDK.dll", "plugin", "warning",
               "GRoundSDK.dll is an unknown Windows-only plug-in with no Mac replacement. Features that need it won't "
               "work, though the game may still run.", files=["Plugins/x86_64/GRoundSDK.dll"])
WWISE = need("plugin:aksoundengine", "Wwise (AkSoundEngine.dll)", "plugin", "unsupported",
             "This game's sound uses Wwise (AkSoundEngine.dll), which Game Transfer can't set up for the Mac yet.",
             files=["Plugins/x86_64/AkSoundEngine.dll"])
TOO_OLD = need("engine", "Game version", "engine", "unsupported",
               "This game uses Unity 2017.4.9f1. Native Apple Silicon players exist only from Unity 2020.2 on, so it "
               "needs an engine upgrade (not automated yet).")
GAMEMAKER = need("problem-1", "GameMaker", "engine", "unsupported",
                 "This is a game made with GameMaker. Game Transfer can't convert those yet.")
ENCRYPTED = need("problem-1", "Godot", "engine", "unsupported",
                 "The game's data is encrypted, so it can't be moved to the Mac.")
MKXPZ = need("mkxp-z", "mkxp-z for Mac", "engine", "missing",
             "The Mac version of the game's engine (mkxp-z) isn't on this Mac yet. There is no ready-made download that "
             "works, so it has to be built once.", version="2.4.2",
             action={"kind": "tool", "label": "Build mkxp-z", "url": "https://github.com/mkxp-z/mkxp-z",
                     "instructions": "In Terminal, go to the folder with Game Transfer's source code and run: "
                                     'scripts/build_mkxpz.sh "/stub/runtimes/mkxp-z/2.4.2". It needs Xcode, cmake and '
                                     "ninja, downloads the source code and puts the result into that folder. If you have "
                                     "a finished copy, put it there.",
                     "install_dir": "/stub/runtimes/mkxp-z/2.4.2", "accept_extensions": []})
RTP = need("rtp-RPGVXAce", "RTP RPGVXAce", "package", "warning",
           "The game may use files from RPG Maker's standard package RPGVXAce, which isn't here. If it stops because of a "
           "missing picture or sound, add the package and convert it again.",
           action={"kind": "tool", "label": "Add the standard package", "url": None,
                   "instructions": "On a Windows PC with this game, look for the folder RPGVXAce in C:\\Program Files "
                                   "(x86)\\Common Files\\Enterbrain, and copy it to /stub/rtp. RPG Maker's makers offer "
                                   "the package (RTP) as a free download for Windows.",
                   "install_dir": "/stub/rtp/RPGVXAce", "accept_extensions": []})
HINTS = [
    need("windows", "Windows functions", "plugin", "warning", "The game uses functions of Windows that have no Mac "
         "version. It is told that they did nothing, so small extras (window handling, for example) may be missing."),
    need("wma", "Windows Media", "plugin", "warning", "Some of the game's music is in the format Windows Media (WMA) "
         "and stays silent on the Mac."),
    need("videos", "Videos", "plugin", "warning", "Some of the game's videos are in a format that can't be played on "
         "the Mac and are skipped.")]
NOTES = [
    need("scripts", "Scripts", "plugin", "optional", "The game's scripts are in its encrypted archive, so they weren't "
         "checked for parts that only work on Windows."),
    need("files", "Other files", "package", "optional", "There are other files next to the game. They aren't put into "
         "the app, because they may have nothing to do with it. If the game needs them, give the folder the game's "
         "name and check it again."),
    need("names", "File names", "package", "optional", "The program that unpacked the game has garbled some of its "
         "file names. They are put right in the app; the game's own folder stays as it is.")]
LONG = "魔法少女と終わらない夏休みの物語 ～星降る丘の約束と忘れられた図書館～ 完全版 Deluxe Edition 特別付録つき"


def answer(mode):
    ace = game("rpgmaker-ace", "RPG Maker VX Ace", "3.0.1", "experimental")
    about, needs = {
        "ready": (game("godot", "Godot", "4.6.1"), [RUNTIME]),
        "slow": (game("godot", "Godot", "4.6.1"), [RUNTIME]),
        "experimental": (ace, [need("mkxp-z", "mkxp-z for Mac", "engine", "ready", "The Mac version of the game's engine is ready."),
                               RTP]),
        "missing-runtime": (ace, [MKXPZ, RTP]),
        "recognized": (game("gamemaker", "GameMaker", None, "recognized", can_run=False, saves=False), [GAMEMAKER]),
        "unity": (unity(), [EDITOR, HLSLCC, XINPUT]),
        "missing-packages": (unity(), [EDITOR, HLSLCC, FMOD, STEAM, XINPUT, UNKNOWN]),
        "unsupported-plugin": (unity(), [EDITOR, HLSLCC, WWISE]),
        "engine-blocker": (unity("2017.4.9f1"), [TOO_OLD]),
        "can-run-blocked": (game("godot", "Godot", "4.6.1"), [ENCRYPTED]),
        "long-names": (dict(ace, product=LONG), [RUNTIME] + [
            need(f"plugin:{i}", f"とても長い名前のプラグイン{i}_VeryLongWindowsOnlyPluginName_v{i}.dll", "plugin", "warning",
                 f"第{i}个插件只能在 Windows 上运行，没有对应的 Mac 版本；需要它的功能可能无法使用。") for i in range(1, 5)]),
        "hints": (ace, [RUNTIME] + HINTS + NOTES),
        "few-hints": (ace, [RUNTIME] + HINTS[:2] + NOTES[:2]),
        "newer": (dict(game("bevy", "Bevy", None, "beta"), engine_version=0.18, saves="ask again later", company=7),
                  [dict(RUNTIME, status="from-the-future", files=None, action="none"), "not an object"]),
    }[mode]
    checked = [n for n in needs if isinstance(n, dict)]
    blocking = [n for n in checked if n["blocking"]]

    def summaries(status, overridable=True):
        return [n["summary"] for n in checked if n["status"] == status and n["overridable"] == overridable]
    return {"ok": not blocking, "can_override": bool(blocking) and all(n["overridable"] for n in blocking), "game": about,
            "requirements": needs, "blockers": summaries("unsupported", False) + summaries("missing", False),
            "missing_packages": summaries("missing"), "unsupported_packages": summaries("unsupported"),
            "warnings": summaries("warning")}


def fail(error):
    print(json.dumps(stub.localized({"ok": False, "error": error}), ensure_ascii=False))
    return 2


def main():
    args = stub.record("preflight")
    if args[-1:] != ["--json"]:
        print("stub: expected --json", file=sys.stderr)
        return 2
    if args[0] == "--install-package":
        kind, source = args[1], Path(args[2])
        if "bad" in source.name:
            return fail("This file is not a valid package.")
        print(json.dumps({"ok": True, "kind": kind, "installed_to": f"/stub/tools/{kind}/{source.name}",
                          "version": None, "source": source.name}))
        return 0
    if MODE == "invalid":
        return fail("No Windows game was found here. Choose the game's .exe file or the folder it is in.")
    if MODE == "crash":
        raise RuntimeError("stub preflight crash")
    if MODE == "slow":
        time.sleep(30)
    out = answer(MODE)
    print(json.dumps(stub.localized(out), ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
