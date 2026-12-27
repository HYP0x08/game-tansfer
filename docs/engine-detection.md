# Which engine is it?

Code: `detect.py`, and `inspect()` of each backend. Icons and version texts of an .exe: `pe.py`. Nothing is started.

**Look at the files, not at the look of the game.** `Natsumajo.exe`, the first game of this project, was thought to be
an RPG Maker game and is a Godot game.

| Engine | Sure sign |
|---|---|
| Unity | `<Name>_Data/` with `globalgamemanagers` or `data.unity3d` |
| RPG Maker MV / MZ | `js/rpg_core.js` / `js/rmmz_core.js`, in `www/` (MV) or beside the .exe (MZ) |
| Other NW.js games | `package.json` whose `main` is a page, and files of NW.js (`nw.dll`, `nw.pak`, ...) in the same folder or around it |
| RPG Maker XP / VX / VX Ace | `Game.ini` naming `RGSS1xx` / `RGSS2xx` / `RGSS3xx.dll`; `Game.rgssad`, `.rgss2a`, `.rgss3a` |
| RPG Maker 2000 / 2003 | `RPG_RT.ldb` and `RPG_RT.lmt`; the database says which of the two |
| Godot | a pack that starts with `GDPC`: a `.pck` file, or appended to the .exe (which then ends with `GDPC`) |

Order: Unity, MV/MZ and NW.js, XP/VX/Ace, 2000/2003, Godot. The chosen folder is looked at first, then its subfolders
down to three levels (unpacked archives), at most 400 folders on each; two games on the same level are an error that
names them.

`model.Source` gives the names in a folder. It compares them as macOS does (any case, `が` as one or two characters),
leaves out macOS's own notes (`.DS_Store`, `._Game.exe`), and a file that can't be looked at doesn't hide the others.
When macOS doesn't let us read what was chosen, the user is told so, and where to allow it: it would look empty.

## A folder, or one program in it

A chosen folder is the game. A chosen program may lie among other games, in Downloads for example:

- A program that is a whole game itself (`whole_folder=False`, like a Godot game in one file) is that game, not the one
  whose files lie around it.
- A Unity program needs the `_Data` folder with its own name, unless it is one of Unity's own files.
- What the program itself is (an installer, a packed program) counts more than the files around it. In a chosen folder
  it is the other way round: `data.win` next to `setup.exe` is a GameMaker game.
- In a chosen folder, uninstallers are left out as long as there are other programs.
- A sign with any name (`*.xp3`) counts for a chosen file that is no program only when it is that file itself. A stray
  `.jar`, `.swf` or `.love` in Downloads counts for a chosen program only when it has the program's name
  (`detect._sign`). The advice about an archive, or to choose the whole folder, is only given where it fits.

## The app's name

The program's name, else the title, else the folder's name: the first one that says anything about the game.
`detect.generic` tells: "Game_x64 (1)", "Project1", "开始游戏" and "無題" don't, "2048" does. The folder for the saves
([saves.md](saves.md)) uses the same rule, but begins with the title. So two games whose makers never gave them a title
don't share a save folder.

A program that unpacked the game may have garbled these names. Then the right one counts, or none, if that can't be
found out: [file-names.md](file-names.md).

## Recognised, but there is no backend yet

`detect.SIGNS`: GameMaker, Ren'Py, KiriKiri, Wolf RPG Editor, SRPG Studio, NScripter, Unreal, LÖVE, XNA/MonoGame/FNA,
Cocos2d-x, Clickteam Fusion, Adobe AIR, DX Library, Electron, NW.js without a page that could be started, Flash, Java.
The user gets the engine's name and a plain "can't convert those yet". A new backend goes into `engines/`, its name into
`engines.MODULES`, and its line out of `SIGNS`.

NW.js games that are packed or incomplete aren't among them, unless there is nothing but NW.js: they can be converted
once their files are there, and the user is told how to get there ([rpgmaker-mv-mz.md](rpgmaker-mv-mz.md), "Packed or
incomplete").

## Not a game folder

- **Archives** (`detect.ARCHIVES`: .zip, .rar, .7z, .lzh, parts like .001 and .z01, pictures of CDs, ...): "unpack it
  first". We don't unpack: names in Japanese or Chinese archives need the right code page, and The Unarchiver asks for
  it.
- **Shortcuts** (`.lnk`, `.url`, and Finder's aliases, whose files begin with `book....mark` under any name) only lead
  to the game: the user is asked for the .exe itself.
- **Downloads that broke off**: when the .exe is much shorter than its own table of sections says, that is the answer,
  and not that the engine is unknown.
- **Archives that unpack themselves** (.exe) look like the game: "unpack it first", too. Known by what stands behind the
  program (7-Zip, RAR, LZH, CAB), by the resource `CABINET` (IExpress), or by a zip with an .exe in it. A zip without
  one may be the game's own data.
- **Files that lost their folders**: some programs for Windows write `ChipSet\a.png` into a .zip, with a backslash.
  Finder and `ditto` make one file of that name, right in the game's folder, and the engine finds nothing. More than two
  such names whose folder isn't there are an error that says so. The Unarchiver and `unzip` make folders of them.
- **Installers** (Inno Setup, NSIS, InstallShield, .msi) are named as such, unless there is a game next to them.
- **Enigma Virtual Box** packs a whole game (often RPG Maker MV) into one .exe: sections `.enigma1`/`.enigma2`. Such a
  program is recognised and the user is asked for the unpacked game.
- Not certain: a program is called an installer when the word `InstallShield` is anywhere in its first megabyte, and an
  archive when the zip at its end has any .exe in it. The reason can be wrong then; the game can't be converted anyway.
- UPX, MPRESS, ASPack, VMProtect and Themida are named when the engine isn't recognised.
- **Programs for MS-DOS and Windows 3.1** begin with `MZ` like today's (`pe.is_old`). The user is pointed to DOSBox.
- **Programs that were made to do harm** can name the same data millions of times. `pe.py` stops after 5,000 resources
  of one type or 64 MB of them, and after 256 characters of a name, so that no file keeps the check busy.
