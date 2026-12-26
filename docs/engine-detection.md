# Which engine is it?

Code: `detect.py`, and `inspect()` of each backend. Icons and version texts of an .exe: `pe.py`. Nothing is started.

**Look at the files, not at the look of the game.** `Natsumajo.exe`, the first game of this project, was thought to be
an RPG Maker game and is a Godot game.

| Engine | Sure sign |
|---|---|
| Unity | `<Name>_Data/` with `globalgamemanagers` or `data.unity3d` |
| RPG Maker MV / MZ | `js/rpg_core.js` / `js/rmmz_core.js`, in `www/` (MV) or beside the .exe (MZ) |
| Other NW.js games | `package.json` whose `main` is a page, and files of NW.js (`nw.dll`, `nw.pak`, ...) |
| RPG Maker XP / VX / VX Ace | `Game.ini` naming `RGSS1xx` / `RGSS2xx` / `RGSS3xx.dll`; `Game.rgssad`, `.rgss2a`, `.rgss3a` |
| RPG Maker 2000 / 2003 | `RPG_RT.ldb` and `RPG_RT.lmt`; the database says which of the two |
| Godot | a pack that starts with `GDPC`: a `.pck` file, or appended to the .exe (which then ends with `GDPC`) |

Order: Unity, MV/MZ and NW.js, XP/VX/Ace, 2000/2003, Godot. The chosen folder is looked at first, then its subfolders
down to three levels (unpacked archives); two games on the same level are an error that names them.

## Recognised, but there is no backend yet

`detect.SIGNS`: GameMaker, Ren'Py, KiriKiri, Wolf RPG Editor, SRPG Studio, NScripter, Unreal, LÖVE, XNA/MonoGame/FNA,
Cocos2d-x, Clickteam Fusion, Adobe AIR, DX Library, Electron, NW.js games in one packed file, Flash, Java. The user gets
the engine's name and a plain "can't convert those yet". A new backend goes into `engines/`, its name into
`engines.MODULES`, and its line out of `SIGNS`.

## Not a game folder

- **Archives** (.zip, .rar, .7z, .lzh): "unpack it first". We don't unpack: names in Japanese or Chinese archives need
  the right code page, and Finder or The Unarchiver ask for it.
- **Installers** (Inno Setup, NSIS, InstallShield) are named as such.
- **Enigma Virtual Box** packs a whole game (often RPG Maker MV) into one .exe: sections `.enigma1`/`.enigma2`. Such a
  program is recognised and the user is asked for the unpacked game.
- UPX, MPRESS, ASPack, VMProtect and Themida are named when the engine isn't recognised.
