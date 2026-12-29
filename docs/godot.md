# Godot games

Code: `converter/gametransfer/godot_pck.py` (reads packs and project settings), `engines/godot.py` (the backend),
`converter/tests/test_godot.py`. The engine's behaviour below was seen on an Apple M4 with macOS 26.2, or read in the
engine's source; the last section says which is which.

## The idea

A Godot game is one **pack** (`GDPC`) with everything in it, plus an engine program that knows nothing about the game.
Godot publishes the same program for macOS: the "export templates" of each version. So a conversion is

1. the pack, unchanged except for its internal addresses where needed, as `Contents/Resources/<program>.pck`;
2. the release program from the official macOS template **of exactly the same engine version** as
   `Contents/MacOS/<program>`;
3. icon, Info.plist, signature.

Scripts, scenes and pictures are the same on all platforms. What isn't: native add-ons (`.dll`), C#, and engine builds
the game's makers changed.

## Versions

| Godot | Program in the template | Runs as | Pack | Test start | Graphics on the M4 |
|---|---|---|---|---|---|
| 3.0.6 | `osx.zip`: `godot_osx_release.fat` | Intel, needs Rosetta | 1 | passed | OpenGL ES 3 |
| 3.1.2, 3.2.3 | `osx.zip`: `godot_osx_release.64` | Intel, needs Rosetta | 1 | passed | OpenGL ES 3 |
| 3.3, 3.3.4, 3.4.5, 3.5.3, 3.6.3 | the same name | Apple Silicon | 1 | passed | OpenGL ES 3 |
| 4.0.4, 4.1.4, 4.2.2 | `macos.zip`: `godot_macos_release.universal` | Apple Silicon | 2 | passed, picture too | Vulkan (MoltenVK); OpenGL in 4.0.4 |
| 4.3 | the same | Apple Silicon | 2, relative | passed, picture too | Vulkan, OpenGL |
| 4.4.1 | the same | Apple Silicon | 2, relative | passed, picture too | Metal |
| 4.5.2 | the same | Apple Silicon | 3 | passed, picture too | Metal |
| 4.6.1 | the same | Apple Silicon | 3 | passed, picture too | Metal, OpenGL |
| 4.7.2 | the same | Apple Silicon | 4 | passed, picture too | Metal |
| 4.8 | `godot_macos_release.arm64` beside `.x86_64` | Apple Silicon | 4 | passed, picture too | Metal, OpenGL |

"Passed" means a small made-up game, embedded in an .exe, was converted with the real download and started by
`boot.py`. The last column has only what was really tried.

- **Download**:
  `https://github.com/godotengine/godot-builds/releases/download/<v>-<status>/Godot_v<v>-<status>_export_templates.tpz`,
  a zip of 0.4 to 1.4 GB. `remotezip.py` fetches only `templates/macos.zip` or `templates/osx.zip` (28 to 126 MB). 4.6
  is `4.6`, not `4.6.0`. Status is `stable`, `rc2`, `beta1`, ...
- Templates that a Godot editor on this Mac has installed are the same files and are used first. They are below
  `~/Library/Application Support/Godot/`: `export_templates/4.6.1.stable/macos.zip`, 3.x
  `templates/3.6.3.stable/osx.zip` (only tried with a made-up folder).
- In the cache (`runtimes/godot/<v>-<status>/`) there is only one processor's part, signed again, with its checksum in
  `runtime.json`: 27 to 90 MB.
- Apple has announced that Rosetta will be cut down after macOS 27. Games older than Godot 3.3 may stop working then.
- **The version comes from the .exe** (`4.6.1.stable.official` in its data; `custom_build` and `mono` are there too),
  else from the pack's header, which knows no status. `_build()` looks for the words behind the number first: a pattern
  that begins with a fixed character is searched 5 to 40 times as fast. (A Downloads folder with 150 programs took 52
  seconds before, now 7.)
- **A version that never came out**: a build that somebody made after the release of 4.3 calls itself `4.3.1.rc`, and
  there is no 4.3.1. When the server answers 404, the nearest older release of the same minor version is taken
  (`_releases()`); the cache keeps it under the name that was asked for. (Read in the source: an engine looks only at the
  major and minor version of a pack. Such a game wasn't tried.)
- An engine opens only some packs. 3.x: format 1. 4.0 to 4.4: 2. 4.5, 4.6: 2 and 3. 4.7, 4.8: 2 to 4. And none from a
  newer minor version. So always take the game's own version, never "the newest one".

## The pack

Little-endian. Header: `GDPC`, format, major, minor, patch (5 × u32). Then:

| Format | Header goes on with | Directory | A file's place |
|---|---|---|---|
| 1 | 16 reserved u32 | right after the header | u64, **absolute in the file on disk** |
| 2 | flags u32, file base u64, 16 reserved u32 | right after the header | file base + u64; the base is absolute, or with flag 2 relative to the pack |
| 3, 4 | flags u32, file base u64, directory offset u64, reserved | at the end | file base + u64, both relative to the pack |

- Directory: number of files, then per file: length of the name (**filling included**), name filled with zeros to 4
  bytes, offset u64, size u64, MD5 (16 bytes), and from format 2 on flags u32. Names begin with `res://` in formats 1
  and 2 only.
- Pack flags: 1 = directory encrypted, 2 = relative, 4 = sparse bundle (4.5+). File flags: 1 = encrypted, 2 = removed
  (4.4+), 4 = delta (4.6+).
- An .exe with an embedded pack ends with the pack, its size (u64) and `GDPC`. The program's section `pck` points to it
  too. When the program was signed after the export, a signature follows and only the section helps.
- Godot 3's `PCKPacker` (used by games that make packs themselves) writes no MD5s: 16 zero bytes, which can't be
  checked.
- `project.binary` has the settings that differ from the defaults (`ECFG`, then name and Variant). Godot 3 and 4 number
  the Variant types differently from 5 on. `name.macos` goes before `name`; with several such variants Godot 4 takes
  the first and Godot 3 the last. A setting can have a value of any type (a project edited by hand, damage):
  `Settings.get()` alone sees to it that a text is a text (`TYPES`).
- When `project.binary` is missing, the engine reads `project.godot`, the same settings as a text: a game that somebody
  has packed again. 4.6.1 started such a game. (`Settings.add()` reads the simple values of such texts.)
- Exported scenes and imported pictures are stored under other names: `main.tscn.remap` and `x.png.import` name the
  real file. A `uid://` main scene (4.4+) is looked up in `.godot/uid_cache.bin`; the text is base 34, `a` to `y`, `0`
  to `8`.

**Taking a pack out of an .exe**: from 4.3 on the bytes can be cut out as they are. Before that the addresses count
from the start of the .exe. A plain slice opens, and then nothing in it is found ("Couldn't load file
'res://project.binary'"). `Pack.write()` subtracts the pack's start from every offset (format 1) or from the file base
(format 2). Every file is then compared with its MD5: 0.6 s for Natsumajo's 553 MB.

## Where the Mac engine looks

- **The pack**: `Contents/Resources/<program's name without its last extension>.pck`. Release templates of 4.6 have no
  `--main-pack`, `--path` or `--script`. The program's name has no dots, so that there is only one way to read it.
- **`override.cfg`** (settings that win over the pack's): 3.x beside the program in `Contents/MacOS`; 4.x also in
  `Contents/Resources`. From 4.6 on a project can switch it off. It can also change the title and the save folder, so
  `_settings()` reads it, too: 4.6.1 used the folder that we say, and kept its own when the project had switched the file
  off. A project can name another file for this (`project_settings_override`); that isn't looked at.
- **More packs** that a game loads itself (add-ons, translations): beside the program worked in 3.0.6, 3.2.3, 3.6.3,
  4.2.2 and 4.6.1. Relative and `res://` paths worked in 3.0.6 and 4.6.1 only; those two change their working directory
  to `Contents/Resources`. So such files go to `Resources`, with a relative link in `MacOS`. (Data files directly in
  `MacOS` get their signature in extended attributes, which are easily lost.)
- **Native add-ons**: beside the program, then `Contents/Frameworks/<file name>`. Not used yet: a game never brings the
  Mac library, but someone could get it from the add-on's makers.

## Files next to the game

A game can read anything that lies beside its program: more packs, videos, a list of words, `voices.zip`. `_beside()`
sorts what is there:

| | What | In the app |
|---|---|---|
| `beside` | `override.cfg`; packs without a project of their own, or with this game's title | always |
| `around` | everything else, when the folder is this game's own | yes; the checklist names it (`ready`) |
| `left_out` | the same, when it isn't, or when that can't be told; and always a pack beside another program with its name | no; a warning names it, also in the report, and says what to do |
| `unreadable` | links that lead nowhere, files that macOS doesn't let us read. In a folder that is taken along also links that lead out of it | no; a warning names them |

Whose folder is it?

- **Named like the game** (title, program or pack; one name may be in the other): the game's own, unless there is a
  second game: a program with another pack, for any system, or with another version of this one. A helper program, the
  same game a second time, an add-on, or many files change nothing. Two characters are enough for a name (`归途`), but a
  Latin one of two letters has to be the first word (`Go v1.2`, not `Good old things`), and names that say nothing
  (`Game`) only count when they are the whole title.
- **A name that says nothing** (`Game`, `win64`): the game's own, unless there is any other program or pack with a title
  of its own, a folder with a program or a pack in it, or more than 40 other files and folders.
- **A folder for all games** (`Games`, `游戏`) or any other name: not the game's.
- **Desktop, Downloads and the like**: only `override.cfg` and packs are looked at, and nothing is said about the rest.

`_not_taken()` finds the last kind in folders, for the checklist and for the copy, so what is "ready" can be copied. A
folder with such a file is really copied, without a clone. (A link right beside the program that leads to a folder
elsewhere is followed. Inside a folder it isn't: nobody knows how much is there, or whether it leads in a circle.) Not
more than 100,000 files of a folder are looked at.

Whoever follows the advice (a new folder with the name that the checklist gives, with only the game and its files)
gets all of them into the app; `test_the_advice_works` does that for every reason. Never taken: programs and libraries
of any system, read-me files, licences.

Only files that can hold a pack are opened (`.pck`, `.exe`, Godot's endings for Linux programs), and none that is still
in iCloud: macOS would fetch it. When a folder beside the game has the name of the app's program, or a pack that of its
pack, the program is called `Godot` instead. (A file with that name is the game's Linux program and stays out.)

**More than one game** in a folder is an error that names the packs: different titles, but also two programs whose packs
have the same title and different content (an old and a new version, the demo). One pack for two kinds of processors
(`Game.x86_32.exe`, `Game.x86_64.exe`) is one game. A pack without a program, beside one that has its game, is an add-on
and no second game, whatever its title is. (An add-on that was made as a project of its own probably always has one; no
real export was looked at.)

## Saves

`user://` is below `~/Library/Application Support/`, on Windows below `%APPDATA%\`:

- `Godot/app_userdata/<project name>`, or
- with `application/config/use_custom_user_dir` the folder `custom_user_dir_name` (may have `/`), else the project
  name.

`user_folder()` follows `OS.get_safe_dir_name()` of each version:

- Spaces and control characters at both ends go.
- Each of `:*?"<>|` becomes `-`. So do `/` and `\`, except in a custom name, where `..` becomes `-`.
- From 4.0 a name of `.` or `..` becomes `dot` or `twodots`. From 4.3 dots at the end go. From 4.5 `//` in a custom
  name becomes `/`.
- A project without a name uses `[unnamed project]` (seen from 3.5.3 on; 3.0.6 to 3.4.5 take the resource folder, which
  we don't support).

A game can also save beside its program (`OS.get_executable_path()`). On a Mac that is inside the signed app. We can't
see that beforehand; a folder `save` or `saves` beside the program gets a warning. Played without converting, such a
game keeps its saves ("Playing without converting", below), also when the folder isn't the game's own and `saves` stays
out of an app: `run()` takes it along in any case. Otherwise the game would begin anew, and that new save would hide the
old one from then on. (Not in Downloads and the like, where nothing is said about it either.) Such saves don't get into
an app that is made later.

## The test start

`--verbose` makes the engine say what it does. Markers: the engine's header, the graphics line, the main scene.

| Version | What it prints |
|---|---|
| 3.0 | no header. `OpenGL ES 3.0 Renderer: Apple M4`, `load resource: res://...` |
| 3.1 to 3.6 | `Godot Engine v3.6.3.stable.official...`, the same graphics line, `Loading resource: res://...` |
| 4.0 to 4.2 | header, `Vulkan API 1.2.231 - Forward+ - Using Vulkan Device #0: Apple - Apple M4`, **no resource lines** |
| 4.3 | header, `Vulkan 1.2.283 - Forward+ - Using Device #0: ...`, no resource lines |
| 4.4, 4.5 | header, `Metal 3.2 - Forward+ - Using Device #0: Apple - Apple M4 (Apple9)`, `Loading resource: res://...` |
| 4.6 | the same with `Metal 4.0`; the resource line has the name the file is stored under (`res://.godot/exported/...`) |
| 4.7, 4.8 | the same; `Loading resource: res://main.tscn remapped: res://...` (both names) |
| 4.x, OpenGL | `OpenGL API 4.1 Metal - 90.5 - Compatibility - Using Device: Apple - Apple M4` |

The marker for the scene takes either name. A project can turn messages off: `application/run/print_header` (4.3+),
`application/run/disable_stdout` (everything). Then less is checked.

- **Release programs keep their output back** when it isn't a terminal: 4 KB blocks, and the rest is lost when the
  program is stopped. That looks like a game that says nothing. `boot.py` therefore gives it a pseudo-terminal.
- **The first start of an app with Forward+ or Mobile takes long**: 16 to 20 s on the M4 with other work running, once
  54 s. macOS translates the graphics programs and keeps them per app (bundle identifier), outside the home folder.
  Later starts take 0.5 s. The test start fills that cache, so the player doesn't see the wait. Time limit: 180 s for
  these renderers.
- **Without a window**: `--headless` runs everything but the graphics: the pack is loaded, the first scene starts, the
  game's own scripts run (the window's size is 64×64 for them). No graphics line, no picture. Checked with macOS
  denying the window server and all sound services: 4.0.4, 4.2.2, 4.3, 4.4.1, 4.5.2, 4.7.2 and 4.8 with made-up games,
  4.6.1 with Natsumajo. 4.0 to 4.4 would otherwise show a Dock icon. Godot 3's programs for the Mac have no such mode.
  A script can fail for want of a picture (`get_image()` gives nothing), so a problem found this way isn't `sure`.
- **Without sound**: `--audio-driver Dummy`, in all versions.
- **Picture**: `--write-movie user://game-transfer.png --fixed-fps 5 --quit-after 60` writes 60 PNGs and a .wav (12
  seconds of the game). A relative path would mean `res://`, inside the app. `--write-movie` came with 4.0,
  `--quit-after` with 4.1 (4.0 is stopped after 12 s). Godot 3 has nothing like it.

## Playing without converting

`run()` makes an app in the temporary folder whose `<program>.pck` is a **clone of the original pack or .exe**. Every
version from 3.0 to 4.8 also looks for a pack at the end of the file it is given. Only from an .exe with a signature
behind the pack it has to be taken out (the `pck` section is looked up in the running program only).

**Clones and no links**, of the pack and of everything beside it: a game can write to what lies beside its program, and
through a link it changed and deleted the user's files. Clones are instant and take no space on the same disk; a game on
another disk is really copied, which takes a while and needs the space.

What the game writes there would be gone with the temporary app. `beside.py` looks at sizes and times before and after
the game, in `MacOS` (which is also the working folder at the start) and in `Resources`:

- What is new or changed goes to `~/Library/Application Support/Game Transfer/Beside the program/<title>` (the title as
  for a save folder, without the version). Each file gets there in one step, and only those that this start has changed:
  the game can be open twice. What it has deleted is noted in `.game-transfer-deleted`.
- The next start puts it back and leaves out what was deleted (an empty folder stays). These files win over the game's
  own, also over those of a newer version of the game, and also when one is a file and the other a folder. Whoever
  deletes that folder starts afresh.
- One warning names the files and the folder. A game that writes nothing there has no such folder and no warning.
- A cancel stops the game and then does the same. After a crash of Game Transfer itself or a power cut the changes are
  lost.
- A new pack that the game writes for itself under the name of the app's own isn't kept.

## What gets lost, and what can't be converted

| Case | How it is seen | What we say |
|---|---|---|
| Native add-on (GDExtension, GDNative) | `windows...= "x.dll"` in `.gdextension`/`.gdnlib`, and the .dll is there | asks before converting without it |
| The same, but the download has no .dll | | a note: Windows does without it, too |
| GodotSteam and other builds of the engine | the .exe imports `steam_api*.dll`; `custom_build` | asks / a note |
| Godot 3 with BPTC pictures | format 22 to 24 in `.stex`, although the name says `.s3tc.stex` | a note: they are black |
| Encrypted | pack flag 1, file flag 1, or `.gde` scripts | not possible; we never look for a key |
| Newer than this converter | pack format 5 and up, engine 4 to 9 | not possible yet; the version is named |
| Unreadable | a Godot program with something behind it, or a `.pck` beside it, that is no pack | not possible: damaged, or a format of the makers' own |
| Only the engine | a Godot program without either | the missing file is named |
| C# (.NET edition) | `.cs` in a 4.x pack, feature `C#`, `.mono/` in a 3.x pack, or `.cs` in one whose .exe is the .NET edition (`mono`) | not yet, see below |
| Godot 2, double precision builds | version, `double` | no official Mac program |

BPTC (3.x only): the Mac's OpenGL can't show it and Godot 3 can't unpack it. S3TC is fine, and Godot 4 shows both.

### C# games: what it would take

Read in the source, nothing tried.

- **4.x**: templates with .NET exist for macOS (`Godot_v4.6.1-stable_mono_export_templates.tpz`, 125 MB). The engine
  wants `data_<project>_macos_arm64/` beside the program or in `Contents/Resources`: the game's assemblies,
  `GodotSharp.dll` and a .NET runtime for osx-arm64. The Windows game has `data_<project>_windows_x86_64/` with the
  same assemblies, which are for any platform, and the Windows runtime. To do: take the game's own assemblies, add
  Microsoft's runtime of the same version, rewrite `*.deps.json`, sign every library. The folder may also be in the
  pack (`dotnet/embed_build_outputs`). Games compiled with NativeAOT can't be converted.
- **3.x**: the assemblies are in the pack (`.mono/assemblies/Release/`) or in `data_<project>/Assemblies`. The Mac
  template brings its own Mono. Windows exports use the class library `net_4_x_win`, the Mac one `net_4_x`.

## Window size on a Retina display

Godot 4 (`allow_hidpi` is on by default) counts real pixels. Godot's own Mac export of Natsumajo would open a window of
640×392 points on a 2x display, a quarter of the area it has on Windows, and in games that don't enlarge their picture
all texts would be half as large. With `NSHighResolutionCapable = false` in Info.plist the window gets the size it has
on Windows (1280×752 points) and macOS doubles the pixels.

We build Mac apps of games whose makers never saw them on such a display, so the size on Windows wins
(`_every_pixel()`), with two exceptions: games that start maximized or in full screen **and** enlarge their picture
(`display/window/stretch/mode`) look sharper with every pixel and lose nothing; and a window of more than 1440×860
wouldn't fit on a Mac's screen. Godot 3 has `allow_hidpi` off by default; there the makers' setting counts.

## Pitfalls

- **codesign crashes when the program's name has a composed letter** (`é`, `が`, `한`), with exit code -10 and only
  "replacing existing signature" as its message. It doesn't recognise the app's own program (composed on disk,
  decomposed from CoreFoundation), signs the app inside itself again and again, and overflows its stack. With the
  decomposed name codesign works, but **Godot 3 crashes at the start** (in `CFBundleGetBundleWithIdentifier`). So the
  program has a plain ASCII name; for other titles it is `Godot`. The names of the .app and of folders above it don't
  matter.
- **A pack name with other letters than the program's isn't found**: both are derived from one variable in
  `_assemble()`.
- **`names()` without endings must return everything**: `str.endswith(())` is False, and every check by name was
  silently skipped for a while.
- **The template's program has a different name in almost every generation**, see the table. The pattern takes any
  ending and prefers the one with the processor's name.
- **An .exe alone may be only the engine.** ROTA, for example, offers `ROTA.exe` and `ROTA.pck` as two downloads on
  GitHub. The message names the missing file.

## What was proven, and how

**A real game, from start to end**: `Natsumajo.exe` (4.6.1, OpenGL, 14,619 files, embedded): converted with the real
download, protected test start passed, picture looked at (title screen), opened like Finder does (`open`; the signature
was still valid afterwards), played without converting. Nobody has played into the game, saved and loaded yet.

**Real exports**, made with the official editors of 3.6.3, 4.2.2 and 4.6.1 as embedded .exe: converted, all files
compared, started; a plain slice fails in 3.6.3 and 4.2.2. (The report says "closed by itself": these projects quit on
purpose, with exit code 7.) Played through a link to the .exe in 3.0.6, 3.6.3, 4.2.2, 4.6.1 and 4.8 (3.0.6 and 4.8 with
made-up games).

**Made-up small games** with the real engines: all rows of the version table. A title with Japanese letters, dots and
symbols: 3.6.3 and 4.6.1, including the name of the save folder; the 4.6.1 one also opened like Finder does.

**Saves in a folder the user chose** (the engine's folder is a link): Natsumajo wrote its settings there and read a
changed one back at the next start; a made-up 3.6.3 game wrote and renamed its log files there. The link stayed.

**Made-up games in the real 4.6.1**, converted and started without a window: a pack with only `project.godot`; an
`override.cfg` with a title and a save folder of its own (the engine wrote its log there), also one that is switched off;
a data folder with the name of the app's program, which the game then found beside its program.

**Playing and writing beside the program**: with a shell script as the engine, in every way that `test_beside.py` lists.
The real 4.6.1 did it without a window (`RealEngineTests`: files that a game makes, changes and deletes,
found again at the next start). With a window it wasn't tried.

**A real Godot 3 game, converted but not started**: ROTA from GitHub (3.6.1, `.exe` and `.pck`, custom save folder, Steam
add-on). Its author offers a Mac version made by Godot: the pack in our app is the same, byte for byte (SHA-256). The
Mac version also brings the library of the Steam add-on; the Windows download lacks its own, and the report says so. Our
app wasn't started, because Godot 3 can't run without a window.

**Only recognised, not converted**: other open-source games from GitHub. GDTLancer (3.5, embedded, own build), AMSG (4.0,
embedded), HexChess (3.5.3, C#: refused). All their files fit the checksums.

**Not tested**: playing, saving and loading by a person (step 3 in [testing.md](testing.md); until then the backend
calls every Godot game "experimental"); starting a real Godot 3 game; games with native add-ons or GodotSteam;
rc and beta versions; a C# game of Godot 3 whose assemblies lie outside the pack (it is refused because of its `.cs`
files; no real export was looked at); a game on another disk, whose clones are real copies; an .exe that was really signed after the export (only made up); sparse bundles, delta files;
macOS versions before 26; Intel Macs.
