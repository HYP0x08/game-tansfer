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

## Shaders of the different Unity versions

Since Unity 2020.2 a shader object in a game's files has had four forms. `gameport/shader_model.py` reads and writes all
of them:

| What is special | Unity |
|---|---|
| every program has its own lists of parameters | 2020.2.0 to 2020.3.1, 2021.1.0 |
| the programs of a pass share a list (`m_CommonParameters`) | from 2020.3.2 and 2021.1.1 on |
| keywords are numbers in a list of the shader's (`m_KeywordNames`) | 2021.2.0 to 2021.3.9, 2022.1.0 to 2022.1.12 |
| one list of programs for every kind of player (`m_PlayerSubPrograms`), parameters in the shader's packed part | from 2021.3.10 and 2022.1.13 on |

Unity's Mac players have wanted their Metal programs in several ways, too: another header, color outputs numbered by a
macro or by a function constant, positions `invariant` or not. That changed within 2021.3 and 2022.3. So nothing looks it
up by version: `gameport/style.py` reads it from the programs that Unity itself put into the player the game gets.

**How to check it without a game.** Unity ships the same built-in shaders in its Windows and in its Mac player. Convert
those of the Windows player and compare them with those of the Mac player: that shows every difference, and nothing has to
be started. It was done with 30 versions from 2020.2.7 to 6000.4.12. Headers, keywords and vertex inputs are equal, except
for one flag of the programs for VR headsets, and all 4,922 programs compile. It doesn't show how a whole game looks: no
game of 2020.2 to 2023.2 was converted in this project. It doesn't show either what Unity's own shaders don't have, such as
passes that share their code. For that the tests in `test_shader_layouts` and `test_translate` make up shaders.

**One place in the file, several programs.** Unity stores the same Direct3D code once, however many passes use it. What a
pass calls its properties, its inline samplers and the members of its constant buffers aren't in that code, but a Metal
program has them. So `shaders.py` gives each pass its own Metal program where they differ.

**Games built for Direct3D 12.** Their programs are the same as for Direct3D 11, and are converted. Only programs for
shader model 6 have another format (DXIL): a pass with one is left out, and the report names it.

From 6000.5.0 on Unity writes a newer file format (23), which the converter can't read yet. It says so.

## Games with damaged files

Before anything else game-porter looks at the files that Unity puts into the `*_Data` folder, and at those with the
game's own code (`gameport/inspect_game.py`). What people are told depends on what can be proven:

| What it finds | What it says |
|---|---|
| a file is missing that the game itself names (its scenes, and what they refer to); a file ends before its own header, table of objects or list of blocks says so; nothing was written where the header, a packed block or one of the shaders belongs | the game's files are incomplete or damaged: unpack or download the game again |
| any other file that can't be read | it may be damaged or encrypted; an encrypted game can't be converted |
| an AssetBundle or a file with a name of its own (`resources.assets.bak`) that can't be read, or that is from another version of Unity | nothing before the conversion, which goes on; the report names it |

- Only the files of this build count. An update with fewer scenes leaves `level7` in the folder, and nothing opens it.
  An update from an older version of Unity leaves AssetBundles whose shaders have another form.
- Unity looks into `data.unity3d` first, for each of its files, and so does the converter: loose files beside it are from
  an earlier version of the game. Only when Unity couldn't open it either (it isn't a pack at all) the loose ones count.
- The layouts from the Unity install are compared with the game's own objects before anything is converted. An AssetBundle
  or a file with a name of its own is asked only when no other file has shaders, and one that fits is enough.
- What isn't noticed before the conversion: damage in the middle of a file (some of it shows while converting), and a
  `.resS`, `.resource` or `StreamingAssets` file that is missing or cut off (that shows only in the game).

## Conversions that don't finish

- The app is put together in the hidden folder `.<Name>-work` in the output folder and moved to its place when it is
  complete and signed. A failed conversion leaves its reports at most, a cancelled one nothing.
- After a crash or a power cut the next conversion empties that folder and uses it again. A lock on it (`flock`) tells
  such a leftover from a conversion that still runs. On a disk without locks nobody can tell, and the message says so.
- A cancel can come between any two steps, also inside Python's own library, where it can hang, get lost or turn into
  another error. `gameport/cancel.py` lets it wait where something mustn't be cut in two, and only the first one counts.
  None of more than 2,000 cancels at random moments and lines hung or got lost.
- The bridge (`engines/unity.py`) passes a cancel on as one SIGINT and gives game-porter a minute to clean up, also when
  a downloaded package is being added. Once game-porter has said that the app is built, a cancel comes too late.
- The programs that translate shaders end with the converter, also after a crash or "Force Quit".
- HLSLcc can run for ever on a damaged shader. It has a minute for each; then that one is left out.
- A full disk is named as such, whichever program ran into it.
- Unity's Mac player comes into `tools/unity-players` in one piece, after everything else of its package. So one that is
  there is whole.

## Which parts of Unity a Mac needs

None as a rule: the Mac player is downloaded. When people get it from Unity Hub instead: Hub lists *Mac Build Support
(IL2CPP)* for a Mac, but no *(Mono)*. The player for Mono games is a part of the Mac Editor. So the hints for a Mono game
name only the version, and never something to tick.

Without an Editor, the layouts of a version's objects come from TypeTreeDumps. When the Mac player isn't there yet
either, the check doesn't look whether they can be got: it says "ready", the player is downloaded, and then the
conversion stops and says what is missing. The next check asks for the whole Unity. That needs a version that
TypeTreeDumps doesn't have, `"typetree_dumps_download": false` in `local.json`, or a broken file. On 2026-12-27
TypeTreeDumps had all 252 versions of 2021.3, 2022.3, 6000.0 and 6000.3 that Unity listed.

## Unity's Chinese edition

Versions like `2022.3.2f1c1` are from Unity China. Unity's release list, the object layouts (TypeTreeDumps) and the
IL2CPP function lists don't have them.

- Its Mac player comes from `download.unitychina.cn`, from a folder named after the build of Unity. The game's own
  `UnityPlayer.dll` has that build number.
- For the other two, the version that it goes back to is taken (`2022.3.2f1`), and compared with the game's files as for
  every game.
- One real package was downloaded, checked and made into an app with a made-up game. No game made with that edition was
  converted yet.

## What lies beside the program

Only the `*_Data` folder gets into the app. Mod loaders (BepInEx, MelonLoader), which many games have for a translation,
get into a game through a Windows DLL and can't work in the Mac app. The check and the report name them. The report also
names other folders beside the .exe, if there are no more than five: with more, the folder isn't the game's alone.

Two games in one folder: the player is asked to choose one, as with every other engine. Until then the first one was
taken without a word.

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
