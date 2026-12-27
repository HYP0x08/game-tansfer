# Unity games: the imported game-porter

`engines/unity/` is an unchanged export of the user's own project **game-porter** (commit in `engines/unity.commit`).
Everything about converting Unity games is documented there: start with `engines/unity/README.md`, details in
`engines/unity/converter/README.md`. This page only covers how it is tied in.

## Rules

- **Never edit files in `engines/unity/`.** Fix Unity bugs in the game-porter repository, commit there, then run
  `zsh scripts/update_unity.sh <game-porter checkout>`. The script takes only committed work, refuses to run when
  something in `engines/unity/` was changed here, and records the commit.
- Its helper programs are built once with `zsh engines/unity/setup.sh` into `engines/unity/tools/` (not tracked, about
  32 MB, needs Apple's Command Line Tools and internet). Set `PYTHON=<path>` when the default `python3` is broken
  (agent.md, "Python").

## The bridge

`converter/gametransfer/engines/unity.py` recognises a Unity game (a `*_Data` folder with `globalgamemanagers` or
`data.unity3d`) and hands the rest to `python3 -m gameport.preflight` / `gameport.convert` in a process of its own:

- game-porter needs Python 3.10 (3.11 for IL2CPP games); the rest of this project runs on 3.9. `python.py` finds a
  Python that works by trying it. `$GAMETRANSFER_UNITY_PYTHON` chooses one.
- Before a conversion the bridge asks for game-porter's checklist (`unity.needs`), and when one of the helper programs
  is missing, the conversion ends there as for every other engine: with a report that says what to do. game-porter
  itself looks for them only after it got Unity's Mac player, which has up to 700 MB. Its hint names the script as seen
  from its own folder; `unity.preflight` puts the whole path of `setup.sh` there. The standalone app has no `setup.sh`
  inside, so the hint is to build the app again there. Whatever else is missing game-porter says itself.
- Its events and exit codes are the protocol of the whole project ([app-protocol.md](app-protocol.md)), so they pass
  through unchanged; the bridge only adds `saves` to the `done` event.
- Ctrl-C and SIGTERM are passed on as SIGINT. game-porter then removes what it made and sends its own `done`. It has a
  minute for that; then it is ended, with everything it has started. An app that was finished already is kept.
- Data (downloaded Unity players, Steam and FMOD packages, `local.json`): `engines/unity/tools/` in a checkout,
  `~/Library/Application Support/Game Transfer/unity/` for the standalone app (`$GAMEPORT_DATA_DIR`).

There is no "play without converting" for Unity games: the shaders have to be translated first.

## The question at the start

Some converted games ask at every start which picture to draw: **Original**, as the game draws it, or **Smoother**, with
the 3D at 75% of the size, then enlarged and sharpened (AMD's FSR 1.0, which is in Unity's render pipeline). They are
IL2CPP games with that pipeline whose files have the shaders for it; the report says so. The game's own process asks, in
Chinese or English, so it is the same from Finder and in test mode. The test start answers it (`PEHOST_PICTURE=original`).
Whoever starts such a game from a script has to do the same, or it waits for ever. Details:
`engines/unity/converter/README.md`, "A choice of picture".

## Saves

Unity's save folder can't be chosen, so the converter links it ([saves.md](saves.md)):

| Unity | Folder below `~/Library/Application Support/` |
|---|---|
| 6000.0 | the app's bundle identifier, `local.gameporting.<company>.<product>` |
| others | `<company>/<product>` |
| older games that already have it | `unity.<company>.<product>` |

Unity 6000.0 never uses `<company>/<product>`: that is the folder of the real Mac game then, if there is one. The names
come from the game's `app.info`. When one of them can't be a folder's (blank, `..`, with `/`, or beginning with `~`),
the save folder isn't known, and nothing is linked or moved.

After a conversion the folder is taken from the test start (where the game really wrote). `PlayerPrefs` are a file in
`~/Library/Preferences`, which can't be linked: macOS replaces the file when it saves.

## What is proven

game-porter's own table of tested games is in `engines/unity/README.md`. In this project:

- the import passes game-porter's test suite (docs/testing.md names the known exceptions);
- the bridge is tested with a stand-in process: events, exit codes, cancelling, save folders (`tests/test_unity.py`);
- what game-porter tells people is there in Chinese. `tests/test_unity_texts.py` lets the imported `report.py` describe
  made-up conversions and fails when a part of it was never reached. In the other modules it looks for whole sentences
  without a translation; those that nobody sees are in `tests/unity-not-shown.txt`, with the reason. It can't find a
  reason that isn't a whole sentence ("truncated blocks info"), and what Unity or macOS say themselves stays English;
- `check` was run on a real Windows game (Unity 6000.3.10f1, Mono, an MIT-licensed one from GitHub): ready to convert;
- a game of Unity 2019.3 is refused with the reason, as it should be.

**No Unity game was converted from start to end through this project yet.** Do that before calling it "supported" here.
