# Saves

Code: `converter/gametransfer/saves.py`. Commands and JSON: [app-protocol.md](app-protocol.md).

## Where they are

Every backend names exactly one folder, `SaveSpec.folder`:

| Engine | Folder |
|---|---|
| RPG Maker (all), other NW.js games | `~/Library/Application Support/Game Transfer/Saves/<title>` |
| Godot | the game's own `user://` folder ([godot.md](godot.md)) |
| Unity | Unity's `persistentDataPath` ([unity.md](unity.md)) |

The converted app has it in its Info.plist (`GameTransferSaves`), so `saves <app>` works wherever the app is moved.
"Play without converting" uses the same folder: playing first and converting later keeps the progress.

`<title>` is the game's own title (`saves.default_folder`), not the program's name: many games call their program
"Start Game", and two of them would load and overwrite each other's `file1.rpgsave`. A version number at the end
("Ver1.02") is left out, so that the next version finds the saves; a plain number stays, because "Quest 2" isn't
"Quest". A title that says nothing ("Game", "Project1") gives way to the app's name.

## Keeping them somewhere else

The engine's folder becomes a **symbolic link** to the folder the user chose. Why a link and not a setting:

- It works the same for every engine, also for those with a fixed save folder.
- It can be changed at any time without building or signing the app again. A signed app must not change.
- The files stay ordinary files in the user's folder: easy to back up, sync, or carry to another Mac.

Rules the code keeps, each with a test in `tests/test_saves.py`:

- Saves are never deleted and never overwritten. Files are copied, compared, and only then is the old folder renamed
  to `<name> (kept <date>)`. A folder the user chose is never renamed or emptied.
- **A copy is there completely or not at all.** It is made under a hidden name (`.<name>.new-<pid>`) and renamed when it
  is complete. Otherwise a full disk or a cancel would leave half of the saves in the new folder, and the next try
  would take them for the game's saves "from another Mac". When the link can't be made, the finished copy goes again.
- If the new folder already has saves of this game (from another Mac, say), those are used and the old ones are kept.
  The user is told, also in a conversion's report: otherwise it would look as if the progress was lost.
- The target folder is created together with the link: a program can't `mkdir` through a link that leads nowhere.
- A linked folder that is gone (a disk that isn't connected) is reported as `reachable: false`. Nothing is moved then.
- `--saves` is checked before the long work of a conversion, not after it.
- Only a game's own folder is ever replaced by a link: strictly below `~/Library/Application Support/`, and none that
  others use too (`Godot`, `Godot/app_userdata`, `Game Transfer`, ...).
- macOS's own files (`.DS_Store`, `._*`) are neither counted nor copied. Links among the saves stay links; a browser
  engine leaves one that leads nowhere (`SingletonLock`), which a disk for Windows can't take and doesn't need.

### Which folder inside the chosen one

Every game gets a folder of its own there, named like the app (`saves.own_folder`). All RPG Maker MV games write
`file1.rpgsave`: two games in one folder would overwrite each other. Names alone don't tell games apart, and many people
keep a game's Windows version in a folder with just that name. Therefore:

1. A small hidden list in the chosen folder, `.game-transfer.json`, says which game each folder belongs to (name of the
   folder → `SaveSpec.folder`). It moves along with a synced folder or an external disk, so another Mac finds the saves.
2. A folder that belongs to another game is never used: this game gets `<name> (2)`.
3. A folder that isn't in the list and isn't empty is only used when it looks like saves that someone copied there by
   hand: files named like RPG Maker's saves or like the ones this game has now, and no program or game data.
   (RPG Maker 2000 to VX Ace keep saves in the game's own folder.)
4. If the user chose the folder with the game's name itself, that one is used by the same rules, unless it is a disk.
5. Nothing inside the Windows game's folder is ever used, where that is known.

Saves that came with the Windows game (`SaveSpec.seed`) are copied in only when the save folder has none.

## Limits

- Settings in `~/Library/Preferences/*.plist` (Unity's PlayerPrefs) can't be linked.
- The link is per user and per Mac. On another Mac, choose the folder again there: the saves in it are picked up.
- Two Macs playing at the same time from one synced folder overwrite each other's saves, as with any synced file.
