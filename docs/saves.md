# Saves

Code: `converter/gametransfer/saves.py`. Commands and JSON: [app-protocol.md](app-protocol.md).

## Where they are

Every backend names exactly one folder, `SaveSpec.folder`:

| Engine | Folder |
|---|---|
| RPG Maker (all) | `~/Library/Application Support/Game Transfer/Saves/<app name>` |
| Godot | the game's own `user://` folder ([godot.md](godot.md)) |
| Unity | Unity's `persistentDataPath` ([unity.md](unity.md)) |

The converted app has it in its Info.plist (`GameTransferSaves`), so `saves <app>` works wherever the app is moved.
"Play without converting" uses the same folder: playing first and converting later keeps the progress.

## Keeping them somewhere else

The engine's folder becomes a **symbolic link** to the folder the user chose. Why a link and not a setting:

- It works the same for every engine, also for those with a fixed save folder.
- It can be changed at any time without building or signing the app again. A signed app must not change.
- The files stay ordinary files in the user's folder: easy to back up, sync, or carry to another Mac.

Rules the code keeps, each with a test in `tests/test_saves.py`:

- Saves are never deleted and never overwritten. Files are copied, compared, and only then is the old folder renamed
  to `<name> (kept <date>)`. A folder the user chose is never renamed or emptied.
- If the new folder already has saves of this game (from another Mac, say), those are used and the old ones are kept.
- In the chosen folder each game gets a folder of its own, named like the app. All RPG Maker MV games write
  `file1.rpgsave`: two games in one folder would overwrite each other.
- The target folder is created together with the link: a program can't `mkdir` through a link that leads nowhere.
- A linked folder that is gone (a disk that isn't connected) is reported as `reachable: false`. Nothing is moved then.
- `--saves` is checked before the long work of a conversion, not after it.

Saves that came with the Windows game (`SaveSpec.seed`) are copied in only when the save folder has none.

## Limits

- Settings in `~/Library/Preferences/*.plist` (Unity's PlayerPrefs) can't be linked.
- The link is per user and per Mac. On another Mac, choose the folder again there: the saves in it are picked up.
- Two Macs playing at the same time from one synced folder overwrite each other's saves, as with any synced file.
