# gameport: the converter core

Turns a complete Windows Unity **Mono** game folder into a native Apple Silicon Mac app using the runtime-swap route. Windows x64 **IL2CPP** games take the same route, plus a translation of their code (experimental, see [IL2CPP games](#il2cpp-games)). Set it up once with `zsh setup.sh` in the repository root (see [Setup](#setup)); [Game Porter](../app/README.md) is the window around it.

```
cd converter
python3 -m gameport.convert "<Windows game folder>" "<output folder>" [--progress-json] [--no-shader-check] [--no-boot-test] [--no-unity] [--allow-missing-packages]
```

The output folder gets `<Name>.app`, `<Name>-test-mode/` (see [Checks on this Mac](#checks-on-this-mac)), `<Name>-report.md` and `<Name>-report.json`. The input is never modified, and nothing existing is overwritten. The only exception is the reports of an earlier run that made no app (unsupported or failed), so a retry into the same folder works. The app is put together in a hidden work folder (`.<Name>-work`) and moved to its place when it is complete and signed. A failed run leaves at most its two reports there, a cancelled one nothing. After a crash or a power cut the next run uses the work folder again; while a conversion runs, it has a lock on that folder, so a second one of the same game into the same place is refused (`python3 -m unittest tests.test_convert`).

Exit codes: 0 built (also when a check failed), 1 unsupported, 2 failed (including cancelled by SIGINT/SIGTERM).

## What it does

1. **Inspect** (`inspect_game.py`): finds the game data folder, the Unity version, Mono vs IL2CPP, native plug-ins, Harmony/MonoMod in `Managed`, the files with shaders, and videos. Unsupported inputs get a plain-language reason. That includes games whose files use a format other than 22: Unity 2019 and older, and 6000.5 and newer, which write format 23. The Unity version is read from the file header for every format (`python3 -m unittest tests.test_inspect`). A game with files that are incomplete, damaged or can't be read isn't converted either, and the message names them. "Incomplete" needs proof: a file is missing that the game itself names (its scenes, and what they refer to), a file ends before its own header or table says so, or nothing was written where its header, a part of its packed data or one of its objects belongs; any other may just as well be encrypted. Only the files of this build count: `level5` of an earlier version with more scenes can stay in the folder. The same goes for the files with the game's code. A game may do without an AssetBundle, so one that can't be read, or that came from another version of Unity, is left as it is and named in the report. Damage in the middle of a file shows while converting, if at all, and a missing `.resS`, `.resource` or `StreamingAssets` file doesn't show (`tests.test_damaged`). What lies beside the `.exe` isn't part of the app: BepInEx and MelonLoader (mods, translations) and folders of the game's own are named.
2. **Find tools** (`tools.py`):
   - the exact Unity version's Mac player, from Unity Hub or `local.json`;
   - the object layouts, read from that same Unity install (`layouts.py`, see [Layouts](#layouts)) and verified by round-tripping this game's own objects;
   - the HLSLcc translator;
   - then the packages the game needs (`preflight.py`, see [Check before converting](#check-before-converting)), before the slow steps.
3. **Convert shaders** (`shaders.py`, `translate.py`, `metal.py`, `rdef.py`, `fixups.py`, `blob.py`): every D3D11 program becomes Metal. A shader object has had four forms since Unity 2020.2, and the Mac players have wanted their programs in several ways: another header, color outputs numbered by a macro or by a function constant, `invariant` positions. How the game's own player wants them is read from the programs that Unity put into it (`style.py`). An older player can't use a program made for a newer one, although Metal compiles it, and would draw nothing (`python3 -m unittest tests.test_shader_layouts`). Programs for Vulkan beside those for Direct3D 11 are left out. So is a pass with programs for shader model 6 (DXIL), which only Direct3D 12 runs; the report names it. Inline samplers (sampler states fixed in the shader) get names that HLSLcc turns into Metal `constexpr sampler`s (`python3 -m unittest tests.test_translate`). Compute shaders (`compute.py`) are converted the same way: each D3D11 kernel is translated and stored as Unity's own Mac builds store it (Metal variant, `computeMain` source with Unity's header, Metal argument indices, constant-buffer offsets of the Metal struct), so URP features that run on the GPU, such as Adaptive Probe Volumes, find their kernels (`python3 -m unittest tests.test_compute`).
4. **Graphics API** (`gfxapi.py`): Metal takes the first place in `BuildSettings.m_GraphicsAPIs`. Direct3D 11 or 12 must be in that list, else the game has no programs that can be translated.
5. **Mac video shader**: when the game has videos, `Hidden/VideoDecodeOSX` is copied in from a tiny Mac build that the user's own Unity makes once per Unity version (`video_shader.py`, see [Mac video shader](#mac-video-shader)).
6. **Game adapters & Steam**: `cinematics.py` for games using TeamCherry.Cinematics (Hollow Knight), `steam.py` for Steamworks.NET games (see [Steam plug-in](#steam-plug-in)), and `fmod.py` for games with FMOD sound (see [FMOD sound](#fmod-sound)).
7. **Sounds that repeat** (`sound_loops.py`): the ones with silence at their ends get loop points, so they don't drop out every time around, see [Sounds without gaps](#sounds-without-gaps).
8. **Shader check** (`validate.py`): every translated program is compiled once with this Mac's Metal compiler, see [Checks on this Mac](#checks-on-this-mac). An IL2CPP game's app takes the results with it (`shader_library.py`), so its shaders aren't compiled while the game is played, see [Shaders without stops](#shaders-without-stops).
9. **Assemble** (`assemble.py`):
   - Unity's player template plus the unchanged Windows data, copied with APFS clones, so big games cost little disk.
   - Windows-only modules and plug-ins are dropped.
   - The app name has no spaces (Unity 6000.0's Mac player can't open built-in videos from paths with spaces).
   - Games with built-in videos start with a small launcher (`helpers/launcher.c`, the app's main executable). It runs Unity's player in its own process, through a link with a plain path (`<user temp folder>/gameport/<hash>/<Name>.app`) when the app's path has anything but `A-Z a-z 0-9 / . _ -`; otherwise directly. Unity takes the link's path as its data path, so built-in videos open wherever the app is kept. The boot test starts through the link even from a plain path (`GAMEPORTER_START_THROUGH_LINK=1`), so every conversion tests it, and records `started_through_link` (`python3 -m unittest tests.test_launcher`, which compiles it and runs it in fake apps).
   - The app is signed ad hoc. First the copied game files' extended attributes are cleared: a download's quarantine flag, and Finder info such as a color tag, which `codesign` rejects (`python3 -m unittest tests.test_assemble`). That needs copies that can be changed, so in the app the copies of the game's read-only and locked files are neither read-only nor locked.
   - `codesign` says nothing of a full disk; the free space then tells. It isn't compared with the size of the game beforehand, because clones need none.

10. **Boot test and test mode** (`validate.py`), see below.
11. **Report** (`report.py`): plain-language summary, see below.

Reading and writing Unity files is done by `typetree.py`, with the layouts from `layouts.py`. The `lz4.py` module unpacks shader data and packs it again.

## Check before converting

```
python3 -m gameport.preflight "<Windows game folder>" [--config FILE] [--json]
python3 -m gameport.preflight --install-package steam|fmod "<downloaded file>" [--json]
```

`preflight.py` lists everything a game needs in a second or two, without changing it: the exact Unity version with its Mac player (Unity Hub lists *Mac Build Support (IL2CPP)* for a Mac; the one for Mono games is in the Editor), HLSLcc, the IL2CPP translator, the Mac Steam and FMOD packages, and what each remaining Windows plug-in means. Steam and FMOD go through the same checks as in a conversion. `--json` prints one object for the GUI; its fields are described at the top of `preflight.py`. Exit codes: 0 ready, 1 something to add or not supported, 2 the folder, settings, package or arguments can't be used.

- **To add** (`missing`): Unity, the tools, and the Steamworks.NET or FMOD package, each with what to download. The Steamworks.NET release comes from the version of the game's Windows Steam library (`STEAMWORKS_NET_RELEASES` in `steam.py`; add a line for each new release).
- **No Mac version** (`unsupported`): Wwise, anti-cheat, Epic Online Services, GOG Galaxy, FMOD in an IL2CPP game, and Steam or FMOD code that can't be read.
- **Notes** (`warning`, `optional`): unknown plug-ins, Harmony and MonoMod; and files a Mac doesn't need (Burst, controller helpers, Discord, the Windows runtime). Known plug-ins and their texts are in `PLUGINS` in `report.py`, which the report uses too.

A conversion runs the package part right after finding its tools and stops when something is missing (result "failed", with what to get) or has no Mac version (result "unsupported"). `--allow-missing-packages` converts the game without those parts, and the report lists them.

`--install-package` checks that the file is a Steamworks.NET or FMOD for Unity package (or its Mac library) with Apple Silicon code and copies it into `tools/steamworks-net/` or `tools/fmod/` (or the [data folder](#where-files-are)). Anything else is refused and nothing is written.

Tests: `python3 -m unittest tests.test_preflight` (with the sample games when present locally).

## Report

`<Name>-report.md` is written for someone who isn't a porting expert:
- a headline:
  - "Hollow Knight is converted and started correctly in a test run on this Mac." (boot test passed),
  - "Hollow Knight is converted, but it did not start correctly in a test run." (boot test failed),
  - "Hollow Knight is converted and ready to try on this Mac." (boot test not run),
  - or "Conversion failed: <reason>";
- for unsupported or failed results, the plain reason comes first;
- **What we did**, **Checks on this Mac** (each check's result, existing saves, what test mode protects, this Mac's macOS and GPU, what was not tested), **What's missing** (known plug-ins are explained, most serious first: FMOD and Wwise sound engines, Burst ("can be slower"), Steam, GOG Galaxy, Epic Online Services, controller helpers, Discord and the FBX helper. Any other plug-in is called unknown, and Harmony or MonoMod get an Apple Silicon warning. Also: effects left out, a Mac video effect that couldn't be made (with the reason, e.g. Unity has no active license), a path with spaces when the game has built-in videos (firm for Unity 6000.0, which is known to fail; a softer "if the videos don't play" for other versions, which played them in tests), videos the game couldn't open in its test start, and failed checks) and **Next steps** (the test-mode launcher; when the real game has saves on this Mac: "Opening <Name>.app directly uses your existing saves at …; use Play <Name> in test mode.command to keep them untouched");
- **Technical details** last: the step list, the evidence state, check details (failing shader programs, log milestones, rejected shaders, exceptions, video errors, files written in the test home), raw warnings and, for errors, the traceback.

`<Name>-report.json` has the same summary as `"summary": {"status": "built"|"unsupported"|"failed", "headline", "evidence": "boot-tested"|"built"|null, "attention": bool, "what_we_did": [...], "checks": [...], "whats_missing": [...], "next_steps": [...]}`. It also keeps the technical fields: `result`, `profile`, `steps`, `warnings`, `manifest`, `validation` (`shader_check`, `boot_test`, `saves`, `test_mode`) for a built app, and `error` for failures.

## Progress events (`--progress-json`)

For the GUI. stdout carries only JSON objects, one per line; everything else, including the step log, goes to stderr.

```
{"event": "stage", "stage": "inspect|tools|code|shaders|graphics_api|video|adapters|shader_check|assemble|boot_test|report", "message": "Translating graphics effects (3 of 11 files)", "progress": 0.26}
{"event": "check", "name": "shaders|boot", "state": "passed|failed|unavailable|skipped", "message": "<plain text>"}
{"event": "warning", "message": "<plain text>"}
{"event": "done", "result": "built|unsupported|failed", "headline": "<plain text>", "message": "<plain text or empty>", "app": "<path>"|null, "report_md": "<path>"|null, "report_json": "<path>"|null, "evidence": "boot-tested|built"|null, "attention": true|false, "existing_saves": ["~/Library/…"], "test_mode": "<path of the .command>"|null}
```

- Progress only goes up: inspect 0.05, tools 0.10 and 0.11 ("Checking the packages this game needs"), code 0.12 to 0.40 (IL2CPP games only: "Translating the game's code for Apple Silicon (12 of 95 parts)"), shaders 0.15 (IL2CPP: 0.40) to 0.60 (one event per shader file), graphics_api 0.62, video 0.64 (while Unity makes the Mac video effect, "Making the Mac video effect with Unity … : N min so far" about every 10 s), adapters 0.66, shader_check 0.67 to 0.77 ("Checking the graphics effects on this Mac (412 of 2,037)", about every 5%), assemble 0.79 to 0.86 (about 40 events, then "Signing the app" at 0.87), boot_test 0.90 to 0.98 ("Test-starting the game (a window opens for a few seconds)", then "Game started; watching it for a few seconds"), report 1.0.
- Every stage is announced, even when it has nothing to do (e.g. "No videos to prepare", "Skipping the game test start", "Can't check the graphics effects on this Mac").
- A built app gets exactly two `check` events, `shaders` then `boot`, after the boot_test stage and before the report stage.
- The warning events repeat "What's missing" for a built app. They arrive just before `done`.
- `evidence` is null unless the result is built; `attention` is true when a check failed. `existing_saves` and `test_mode` are filled in only for a built app; `existing_saves` lists only the existing saves this copy may use (see Checks on this Mac).
- There is exactly one `done` event, and it is always last, also for errors, bad arguments and cancellation.
- `app` is set only when the result is `built`. Report paths are null when no report was written (no game found, output already exists, cancelled).
- `tests/check_events.py <captured stdout> [exit code]` checks a capture against this contract.

## Checks on this Mac

`validate.py` checks the shaders before the app is put together and the app after that, and sets up test mode. A check that cannot run ends "unavailable" with a plain reason, and the conversion still succeeds. A check that breaks ends "failed"; the app is kept.

- **Shader check**: every unique translated Metal program (deduplicated by content) is compiled with this Mac's Metal compiler by `tools/metalcheck/metalcheck`, the same runtime compile Unity's player does. macOS gives each program two compiler processes, so several checkers run side by side, one per two cores: 26,806 programs take 2.6 minutes on an M4 instead of 8.7. Failures name the shaders that use the program. Off with `--no-shader-check`.
- **Boot test**: the game is started once in test mode, until its log shows the engine, Metal, scripts and a loaded first scene, then it is watched for 8 more seconds and stopped (its own process group: SIGTERM, then SIGKILL after 5 s, also on cancel). Gives up after 60 s without a scene. Passing gives the evidence state "Boot-tested". Videos the game couldn't open during the run (`AVFoundationVideoMedia error`, VideoPlayer errors) are counted and listed in the report. Off with `--no-boot-test`.
- **Test mode**: `<Name>-test-mode/Play <Name> in test mode.command` starts the game the same protected way:
  - its own home folder (`HOME`, `CFFIXED_USER_HOME`, `__CFPREFERENCES_AVOID_DAEMON=1`);
  - `protect-saves.sb`, a macOS sandbox profile: no internet, no reading files in the real home except the app and the test-mode folder, no writes except into the test-mode folder, and no access at all to the real game's saves, preferences and Steam folders.
  
  The game is never started without the profile. If `sandbox-exec` refuses it (inside a sandbox, exit 71), the boot test is "unavailable".
- **Existing saves**: `~/Library/Application Support/<company>/<product>`, `…/unity.<company>.<product>` and `~/Library/Preferences/unity.<company>.<product>.plist` are only checked for existence. Whether the converted app would use them is decided from where the game saved in its boot test (`saved_in` in the boot test record):
  - it saved only in its own folder, `~/Library/Application Support/<its bundle ID>` (Unity 6000.0 does this; the converter's bundle IDs are `local.gameporting.…`): the saves stay separate, and the report says so;
  - it saved where the real game's saves are: the report warns and points to test mode;
  - no evidence (not test-started, or it saved nothing): the report says it isn't known and points to test mode.

  `existing_saves` in the `done` event lists only the saves at risk, so Game Porter asks before opening only then.

Tests: `python3 -m unittest tests.test_validate`: log parsing on synthetic logs, the profile (compiled by `sandbox-exec` where it exists) and launcher, save detection with a fake home, the shader check with a fake checker, and the boot test's start/watch/stop with a fake game script standing in for the game. No converted game is started.

## Layouts

The converter reads three kinds of objects: Shader, BuildSettings (graphics API) and VideoClip (Hollow Knight's cutscenes). A built game's files don't describe their own layout, so `layouts.py` takes it from the game's Unity install. Nothing is downloaded or shipped.

- **Shader** and **BuildSettings**: the Editor ships files that carry their *Editor* layout (`Resources/unity_builtin_extra`, and a project template's `BuildSettings.asset`). The field names they share are read from Unity's own string table in `MacOS/Unity`. A built game uses the *player* layout, which differs by a short fixed list: the Editor-only base fields of every object, five Editor-only Shader fields, and two player-only BuildSettings strings (`EDITOR_ONLY`, `PLAYER_ONLY`).
- **VideoClip**: no Editor file carries it. Its 17-field player layout is the same from Unity 2020.3 to 6000.3, so it is written out in `layouts.py`.

Every conversion first round-trips the game's BuildSettings and one Shader per file byte for byte with these layouts. Reading any object fails unless the layout uses up exactly its bytes. Unity 6000.5 and newer write a newer file format (23) that isn't read yet; the converter says so instead of guessing.

Tests: `python3 -m unittest tests.test_layouts`. The rules are tested on synthetic layouts. Then every Unity install found (Unity Hub and `local.json`) must read and rewrite its Mac player's own built-in shaders byte for byte. When the old private layout files are in `tools/typetree-dumps/`, the install layouts must equal them. For 2020.3.25f1, 6000.0.61f1 and 6000.3 they do: Shader and BuildSettings identical in every attribute, VideoClip identical in everything the reader uses.

## Mac video shader

Windows builds don't include `Hidden/VideoDecodeOSX`, the shader the Mac player uses to draw video frames, not even as code that could be translated. The Editor ships only an outline of it and compiles it when it builds a Mac app. So for a game with videos, the user's own Unity makes a throwaway *helper build*, a tiny Mac app, and the converter copies the compiled shader out of its `unity_builtin_extra`.

- It looks in this order: a `video_shaders` entry in `local.json` (optional override), then `tools/video-shaders/<Unity version>/unity_builtin_extra` (made earlier), then it makes one.
- To make one, `video_shader.py` copies `video-shader-project/` (an empty scene with a video player; only Unity's built-in modules, so no downloads) to a work folder and runs the game's Unity version headless: `Unity -batchmode -nographics -quit -projectPath … -executeMethod GamePorterVideoShader.Build -buildTarget OSXUniversal`. The build is Mono, Metal only, with the video shader always included. The new file is kept only if it contains the shader. Unity runs in its own process group; cancelling the conversion stops it.
- This happens once per Unity version and usually takes a few minutes. The stage message counts the minutes. Unity's log is kept in `tools/video-shaders/<version>/build.log`.
- If Unity can't make it (for example no active license: sign in to Unity Hub), the conversion still succeeds and "What's missing" says why the videos may not play. `--no-unity` never starts Unity.
- `GAMEPORT_VIDEO_SHADER_CACHE=<folder>` uses another cache folder (the tests use this).

Tests: `python3 -m unittest tests.test_video_shader` runs the builder against a fake Unity (success, no license, script errors, no output, a hang with a timeout, cancel). The real Unity is never started by the tests.

## IL2CPP games

An IL2CPP game's code is Windows x86-64 machine code in `GameAssembly.dll`. `il2cpp.py` translates it for Apple Silicon ("Route 2A", explained in [docs/il2cpp-route-2a.html](../docs/il2cpp-route-2a.html)):

1. **Lift** ([`il2cpp/lift/`](il2cpp/lift/README.md)): every function of the DLL becomes C, about 12 s for Lantern Run's 28,997 functions.
2. **Compile**: clang (Apple's Command Line Tools) compiles that C with pehost ([`il2cpp/pehost/`](il2cpp/pehost/README.md)), the runtime that maps the DLL, stands in for its Windows imports and exports the `il2cpp_*` functions Unity's player calls. The exports come from the game's own Unity install (`il2cpp-api-functions.h`). All cores, about 50 s for Lantern Run on a 15-core M5 Pro. The result is `GameAssembly.dylib`; none of the DLL's machine code runs.
3. **Assemble**: Unity's arm64 **IL2CPP** player template replaces the Mono one (no `MonoBleedingEdge`). `Contents/Frameworks/` gets `GameAssembly.dylib` and the unchanged `GameAssembly.dll` (its data). `ScriptingAssemblies.json` keeps every assembly except the engine modules the Mac player lacks: the Mono rule (keep the ones with a `Managed/` DLL) would drop them all, and the player would find no classes.

The rest is the Mono route unchanged: shaders, graphics API, videos, signing, checks. The boot test counts the translated code's load line (`GameAssembly.dylib: …`) as the scripts milestone and its crash and missing-Windows-function lines as crashes. Steam calls compiled into the code go to the Mac Steam library through pehost's Steam bridge (`steam_interop.py`), which needs the Steamworks.NET `.unitypackage` itself, not just the library. FMOD isn't supported for IL2CPP games yet.

### Shaders without stops

A converted game's shaders are Metal source code. Unity's Mac player compiles a source the first time something is drawn with it, in the middle of the game: 30 ms each on an M4, and one new view of NatsunoAto needs dozens, so the picture stood still for up to 0.4 seconds. macOS keeps the results, but not for long: two days later the same 391 sources were compiled again.

The shader check has compiled them all by then. `shader_library.py` packs the results into `Contents/Resources/Data/gameport-shaders.bin` (336 MB for NatsunoAto's 26,806 programs), and pehost's `src/shaderlib.c` hands them to the player instead of compiling. A library made with other compile options than the player's would be a different one, so the check uses the options of that Unity version's player (`PLAYER_OPTIONS`, read from the running player; so far 2022.3). Without them, without the shader check, or for a source that isn't in the archive (Unity's own Mac effects), the player compiles as before. So it does where macOS refuses a library: they are made for the macOS version of the Mac that converts the game, and an older one can't be expected to read them. `PEHOST_SHADERS=off` leaves the archive out.

What remains is the graphics chip's own code, made per combination of shaders, picture format and blending. The app can't know those beforehand, so the first time ever that something is drawn still takes a moment; macOS keeps that code.

Tests: `python3 -m unittest tests.test_shader_library` (the archive, and that a conversion puts it in the app); `tests.test_il2cpp` reads one with pehost.

### A choice of picture

On a big screen the graphics chip sets the frame rate, and little but drawing fewer pixels helps it: at 2560×1440 on an M4 and without vertical sync, NatsunoAto makes 73 frames per second in one room and 23 in front of the kitchen's glass. With the 3D at 75% of the width and height it makes 102 and 43. With vertical sync a frame waits for the screen, so less of that shows: on a 100 Hz screen five places go from 66, 64, 56, 65 and 23 to 79, 67, 71, 67 and 43. Unity's Universal Render Pipeline can draw that way by itself, with AMD's FSR 1.0 to enlarge and sharpen the picture, but games made for Windows PCs rarely offer it.

It changes the picture, so the player decides. Each time the app starts, it asks for *Original*, as the game draws it, or *Smoother*. Return takes the last answer, the first time Original, which leaves everything as it is. pehost's `src/picture.c` asks and does it:

- Menus and text drawn over the picture keep the screen's size, and so do cameras that draw into a texture. What is part of the 3D, such as a phone in the character's hand, is drawn smaller and enlarged with it.
- The game never sees the other size: the two settings are changed only while the pipeline draws a frame.
- In three still views of NatsunoAto the enlarged picture is 33 to 39 dB (PSNR) from the original, with 10 to 28% more fine detail from the sharpening.

`picture.py` decides whether the app asks. It does for an IL2CPP game whose files have the shaders FSR needs, translated: a build can leave out variants its makers didn't use, and Unity then takes the nearest one, which shows wrong colours. `GamePorterSmallerPicture` in the app's `Info.plist` has the size and makes it ask; `PEHOST_PICTURE=original` or `smaller` answers for the player, as in the boot test. In test mode the last answer isn't remembered: its sandbox keeps the app from saving preferences.

Tests: `python3 -m unittest tests.test_picture` (which games get the choice); `tests.test_il2cpp` asks the question with AppKit, without showing it, and draws with a made-up engine.

Windows known folders (`SHGetKnownFolderPath`) map where a Mac Mono build of the game would look: AppData to `~/.config`, LocalAppData to `~/.local/share`, Documents to `~`.

**Tried so far:** Lantern Run (28,997 functions, about a minute to convert, passes its 69-check playthrough) and Vampire Survivors (a 158 MB `GameAssembly.dll` with about 367,000 functions; it starts, connects to Steam and renders on Metal). An instruction or Windows function that isn't covered yet stops the game with a message that names it. `python3 -m unittest tests.test_il2cpp` covers inspection, the template, the tool checks, the lifter report, the boot test's log lines and, when the lifter is set up, the translated instructions.

## Steam plug-in

For Windows Steamworks.NET games (`steam_api64.dll` / `steam_api.dll` plus `Steamworks` P/Invoke bindings in `Managed/*.dll`), `steam.py` checks local arm64/universal Mac `libsteam_api.dylib` candidates (never shipped in git):

- Lookup order: `$GAMEPORT_STEAM_MAC_DYLIB` (empty disables), `steam_mac_dylib` in `local.json`, extracted `steam_api.bundle` / `libsteam_api.dylib` in `tools/steamworks-net/`, or cached extraction from the `.unitypackage` files in `tools/steamworks-net/`.
- **Symbol check:** extracts the game's Steam P/Invoke entry points from ECMA-335 `ImplMap`/`ModuleRef` tables (filtered against the Windows `steam_api64.dll` export table so unshipped stubs don't cause false mismatches) and checks them against `nm -gU -arch arm64` on the Mac library.
- **When all symbols match:** installs `Contents/PlugIns/steam_api64.bundle`, patches `Steamworks` struct `ClassLayout.PackingSize` from 8 (Windows) to 4 (macOS) in a copy of the managed assembly, and—when a Steam App ID is found in `steam_appid.txt` or `steamapps/appmanifest_*.acf`—sets `LSEnvironment.SteamAppId` (and `SteamGameId`) in `Info.plist`.
- **When symbols are missing (or no local Mac library exists):** the conversion stops and says which package to get. With `--allow-missing-packages` it keeps the safe fallback (skips `steam_api64.dll`, leaves managed DLLs and `Info.plist` untouched) and reports the exact missing symbol count in "What's missing".
- **Damaged assemblies:** a `Managed/*.dll` that can't be read (cut short, bad offsets, obfuscated metadata) is skipped. When it holds the game's Steam code (Steamworks.NET by name, or it names `steam_api`), Steam is left out the same safe way, and the report names the file and why. A `.unitypackage` entry that would land outside its cache folder (absolute, drive-letter, backslash or `..` paths) is never written.

Tests: `python3 -m unittest tests.test_steam` covers synthetic PE/.NET metadata packing and P/Invoke extraction, `nm -gU` match/mismatch/arch checks, App ID discovery, `assemble()` bundle/`Info.plist` integration, report summaries, and (when present locally) real Steamworks.NET DLLs and `tools/steamworks-net/Steamworks.NET_2025.165.0.unitypackage`.

## FMOD sound

For Windows Mono games that ship FMOD (`fmodstudio.dll`, `fmodstudioL.dll`, `fmod.dll` or `fmodL.dll`), `fmod.py` installs the Mac libraries from the user's own FMOD for Unity package (never shipped in git) in `Contents/PlugIns/`. Nothing of the game is patched: FMOD's C# is the same on both systems.

- Lookup order: `$GAMEPORT_FMOD_MAC_DIR` (empty disables), `fmod_mac_dir` in `local.json`, then `tools/fmod/`. Each can be, or hold, an FMOD for Unity `.unitypackage` or its Mac bundles. Packages are extracted once into `tools/fmod/.extracted/`.
- **Version check:** the first two numbers must match the game's (2.02.35 serves a 2.02.07 game, not a 2.01 one); FMOD refuses anything else when the sound starts. Bundles without their package have no known version, so then only the functions are checked.
- **Symbol check:** as for Steam, every FMOD function the game calls must be in the Mac library's arm64 slice.
- `resonanceaudio.dll` and `gvraudio.dll` (3D audio add-ons) get their Mac versions when the same package has them.
- **When nothing fits,** or the game uses IL2CPP, the conversion stops and says why and which package to get. With `--allow-missing-packages` FMOD is left out and the report says the same.

Tests: `python3 -m unittest tests.test_fmod` (with the real package and Mullet Mad Jack Demo when present locally).

## Sounds without gaps

Sounds made from MP3 files carry silence that MP3 needs for itself: about 50 ms at the start, up to 30 ms or more at the end. When a game repeats one (rain, a fan, music), the sound drops out at every repeat, in the Windows game as well. `sound_loops.py` closes these gaps. It covers the sounds in the data folder's `*.resource` files and in `data.unity3d`; sounds in AssetBundles (`StreamingAssets`) stay as they are.

- **Finding them:** `helpers/soundloops.c` decodes every sound with the FMOD that is part of Unity's Mac player (`UnityPlayer.dylib` exports it; no window, no sound card). A sound counts when it is a second or longer, has 10 to 250 ms of silence at its ends, starts or stops suddenly beside it, and is about as loud at both ends. Sounds with pauses of their own (a clock, a voice) and those that swell and fade are left alone. For the rest it looks for the two places, close to the ends, where the sound goes on most smoothly from one to the other. 1,831 sounds take 4 seconds.
- **Closing the gap:** the two places are written into the sound's own header as loop points, the same ones that a WAV file's loop becomes. They take the header's padding, or the end of its seek table (which only makes jumping within the sound a little slower). No sound data changes, the file keeps its size, and a sound that is played once still plays whole.
- **Checking it:** the changed sound is played by the same FMOD over the end of its loop, in each of the three ways a player may load it (unpacked, compressed, streamed), and compared sample by sample. If one differs, the sound gets its old header back.
- The step never stops a conversion. `"sound_loops": false` in `local.json` turns it off. The report's technical details list every changed sound with its file, place, gap and loop.

Tests: `python3 -m unittest tests.test_sound_loops` (finding and playing need a Unity Mac player on this Mac, else they are skipped).

## Where files are

`paths.py` finds the converter's own files relative to itself, so the same code runs from a checkout and from inside the standalone app (`GamePorter.app/Contents/Resources/converter`).

| What | In a checkout | In the standalone app | Override |
|---|---|---|---|
| Shader translator | `tools/hlslcc/build/hlslcc_cli` | `Resources/bin/hlslcc_cli` | `GAMEPORT_HLSLCC` |
| Metal checker | `tools/metalcheck/metalcheck` | `Resources/bin/metalcheck` | `GAMEPORT_METALCHECK` |
| Launcher for games with videos | `tools/launcher/gameport-launcher` | `Resources/bin/gameport-launcher` | `GAMEPORT_LAUNCHER` |
| Finder of sounds that drop out | `tools/soundloops/soundloops` | `Resources/bin/soundloops` | `GAMEPORT_SOUNDLOOPS` |
| iced-x86 (IL2CPP) | `tools/il2cpp/venv` | `Resources/pydeps`, run by any Python 3.11 or newer | `GAMEPORT_LIFT_PYTHON`, `GAMEPORT_LIFT_PYTHONPATH` |
| Settings, Steam and FMOD packages, Mac video shaders | `converter/local.json`, `tools/steamworks-net/`, `tools/fmod/`, `tools/video-shaders/` | `local.json`, `steamworks-net/`, `fmod/` and `video-shaders/` in the data folder | `GAMEPORT_DATA_DIR` |

The data folder is `$GAMEPORT_DATA_DIR`. The standalone app sets it to `~/Library/Application Support/Game Porter`, because nothing may be written inside a signed app. The rest of this page names the checkout's folders. When the variable is set, for the command line too, `il2cpp/venv` in it is also tried for IL2CPP games.

Tests: `python3 -m unittest tests.test_standalone`.

## Setup

`zsh setup.sh` in the repository root does all of this and skips what is already built (`--force` rebuilds it). The single steps, from this folder:

- Build the shader translator once: `zsh helpers/build_hlslcc.sh`. It downloads Unity's HLSLcc from GitHub at a pinned commit into `tools/hlslcc/src`; `zsh helpers/build_hlslcc.sh <folder>` uses a copy that is already on this Mac, and `--asan` also builds a debug version.
- Build the Metal checker once: `zsh helpers/build_metalcheck.sh`. Without it, the shader check is "unavailable". `GAMEPORT_METALCHECK=<path>` uses another checker.
- Build the launcher once: `zsh helpers/build_launcher.sh`. Without it, apps with built-in videos start Unity directly and the report warns when the app's path has a space. `GAMEPORT_LAUNCHER=<path>` uses another launcher.
- Build the finder of sounds that drop out once: `zsh helpers/build_soundloops.sh`. Without it, the game's sounds stay as they are. (Game Porter's `app/build_app.sh` builds this, the checker and the launcher, too.)
- Unity installs are found in Unity Hub. For one that isn't in Hub, copy `local.example.json` to `local.json` and list it under `unity_roots`. `local.json` is not tracked, because it holds machine-specific paths. An optional `"video_shaders": {"<version>": "<path to a Mac unity_builtin_extra>"}` entry overrides the Mac video shader.
- IL2CPP games only: Apple's Command Line Tools (`xcode-select --install`) and, once, `zsh helpers/setup_il2cpp.sh` (the lifter's disassembler, iced-x86, into `tools/il2cpp/venv`; Python 3.11 or newer; pass a downloaded wheel to install offline). Unity Hub's 'Mac Build Support (IL2CPP)' module for the game's Unity version.
- Nothing else: object layouts and the Mac video shader come from the user's Unity install (see above).

## Tests

From the repository root:

```
PYTHONPATH=converter python3 -m unittest discover -s converter/tests
```

They need no game and no Unity. Tests that use a real game, a Unity install or a Steam or FMOD package run only when it is on this Mac, and are skipped otherwise. `tests/compare_data.py <reference .app> <candidate .app>` compares two converted apps' data file by file.
