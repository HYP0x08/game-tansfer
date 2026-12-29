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

**A stricter check: games that Unity itself built for Windows and for the Mac.** Many open-source games offer both on
GitHub. Their shaders come from the same source, so the Mac version is the right answer to every question about the
format, and again nothing has to be started. On 2026-12-27 this was done with 14 games from 2020.3.15 to 6000.3.26 (only
their data files were read):

1. Convert the shaders of the Windows version. Match them with those of the Mac version by shader, name of the pass and
   keywords. Unity leaves some passes out of one of the two, so the number of a pass is no use.
2. Compare the records of parameters, the headers and the input maps of all 23,499 programs.
3. Draw with both: the same made-up numbers go into both versions of 16,163 pairs of a vertex and a fragment program, in
   memory, and the pictures are compared. The same for 773 programs of compute shaders and everything they write.

Two things made good programs look bad. Numbers that are too large lead beyond the end of an array, where anything may
stand. And the header says which parts of a color the player writes; whoever draws has to do the same.

Results with the repairs of the next section: the headers are the same in all but 2 programs. 15,965 pairs draw the same
picture bit for bit and 169 nearly the same (a thousandth). 19 differ: in 16 Unity uses another source on the Mac, and 3
read arrays of multisampled textures, see below. 10 couldn't be drawn by the checking program. Of the compute programs 745
write the same bit for bit and 28 nearly the same. Programs broken on purpose were noticed.

**Known limit**: HLSLcc, as published, can't read arrays of multisampled textures (`Texture2DMSArray`): such a program
always gets the same sample. Only VR, Unity's Frame Debugger and HDRP with MSAA have them.

**One place in the file, several programs.** Unity stores the same Direct3D code once, however many passes use it. What a
pass calls its properties, its inline samplers and the members of its constant buffers aren't in that code, but a Metal
program has them. So `shaders.py` gives each pass its own Metal program where they differ.

**Games built for Direct3D 12.** Their programs are the same as for Direct3D 11, and are converted. Only programs for
shader model 6 have another format (DXIL): a pass with one is left out, and the report names it.

From 6000.5.0 on Unity writes a newer file format (23), which the converter can't read yet. It says so.

## Faults found on 2026-12-27, not imported yet

Most of them came up in the comparison above, the last one in a test that ends the converter by force. They are repaired
and tested in a copy of game-porter, but neither committed there nor imported here, because that needs the user's word:

| Fault | What it does |
|---|---|
| The header says that a program writes all four parts of a color, also when it writes only some | the others get 0, and alpha 1, instead of keeping what was there |
| An array of constants in front of a program's declarations: everything behind it was overlooked (its code is 53, not 35) | HLSLcc crashes, for example with `Histogram` of Unity's Post Processing package; that compute shader is left out |
| Textures of whole numbers (`Texture2D<uint>`) are declared as `float` | wrong values |
| A fragment program that writes into a texture at any place (`RWTexture2D`) | HLSLcc crashes, and the pass is left out: `HDRDebugView`, a debug view of URP since 2022.3 |
| Two flags in the header of vertex programs are missing | a line in the log for every drawing with points; the layer in VR |
| After a crash or "Force Quit" of the converter, its worker programs remove their folder all at once, and Python 3.10 and 3.11 stop with an error then, in spite of `ignore_errors` | rarely, a worker stays for ever without doing anything (after 2 of 3,314 crashes in a test) |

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
- The programs that translate shaders end with the converter, also after a crash or "Force Quit". The last of the
  [faults found on 2026-12-27](#faults-found-on-2026-12-27-not-imported-yet) is a rare exception.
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
- a real Windows game was converted from start to end: "Simple Shooting Game" (Unity 6000.3.10f1, URP, Mono, MIT-licensed,
  from GitHub), with Unity's Mac player as downloaded. Every program of its shaders compiles, and Metal makes a pipeline of
  all of the about 900 pairs. UnityPy, a program by others, reads the same objects from the files of the game and of the
  app. The signature is valid. It wasn't started, because Unity can't run without a window;
- a game of Unity 2019.3 is refused with the reason, as it should be.

**No Unity game was started through this project yet.** Do that before calling it "supported" here.
