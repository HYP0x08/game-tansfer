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

A Godot game can also write beside its program. That isn't this folder: an app can't keep it (a folder called `save` or
`saves` there gets a warning), and "Play without converting" takes such a folder along and keeps what changes in a place
of its own, `~/Library/Application Support/Game Transfer/Beside the program/<title>` ([godot.md](godot.md), "Playing
without converting"). `saves` neither shows nor moves it.

`<title>` is the game's own title (`saves.default_folder`), not the program's name: many games call their program
"Start Game", and two of them would load and overwrite each other's `file1.rpgsave`. A version number at the end
("Ver1.02") is left out, so that the next version finds the saves; a plain number stays, because "Quest 2" isn't
"Quest". A title that says nothing ("Game", "Project1") gives way to the app's name.

## Keeping them somewhere else

The engine's folder becomes a **symbolic link** to the folder the user chose. Why a link and not a setting:

- It works the same for every engine, also for those with a fixed save folder.
- It can be changed at any time without building or signing the app again. A signed app must not change.
- The files stay ordinary files in the user's folder: easy to back up, sync, or carry to another Mac.

`saves.py` decides which folder and whose saves; `folders.py` does the copying and renaming, without knowing about games.
Rules the code keeps, each with a test in `tests/test_saves.py`:

- **Saves are never deleted and never overwritten.** What gives way is renamed to `<name> (kept <date>)`, beside its old
  place. `saves <game>` lists these, and `--use <folder>` goes on with a copy of one of them.
- **A copy is there completely or not at all.** It is made under a hidden name (`.<name>.new-<pid>`), compared, and
  gets its place in one step (with one exception, see "Those of the Windows game"). Otherwise a full disk or a cancel
  would leave half of the saves in the new folder, and the next try would take them for saves "from another Mac".
  Copies that a crash left are removed the next time.
- **There is no moment without the saves**, whenever a cancel, a crash or a power cut comes: the finished copy and what
  is there change their names in one step (`renamex_np` with `RENAME_SWAP`). Only APFS can do that. On other disks it
  takes two renames, and a crash exactly between them leaves the saves under their `(kept ...)` name. The last steps of a
  move (the names, the list, the link) aren't interrupted by a cancel (`cancel.later`).
- **Nothing is moved while the game is open**: what it saves meanwhile would end up in the old place. Open is: this app,
  another app with the same name and save folder, or the Windows game played with `run` (`saves.playing`, a lock that
  macOS drops by itself when the program ends).
- Files that change during the copy (the game was opened just then, or a sync is going on) stop it.
- What Godot writes by itself when a game is only opened (`logs/`, `shader_cache/`, `vulkan/`) is copied, but doesn't
  count as saves. macOS's own files (`.DS_Store`, `._*`) are neither counted nor copied. Links among the saves stay
  links; a browser engine leaves one that leads nowhere (`SingletonLock`), which a disk for Windows can't take and
  doesn't need.
- **What the player deleted stays deleted.** RPG Maker XP to VX Ace games can delete files that came with them; the save
  folder has a list of these (`.game-transfer-deleted`, `folders.DELETED`). It's no save and isn't counted, but it goes
  wherever the saves go. It belongs to the saves beside it: with other saves (`--use`, or those in the chosen folder)
  only their own list counts.
- The target folder is created together with the link: a program can't `mkdir` through a link that leads nowhere.
- When the present saves can't be used, `look()` says why in `problem`, and nothing is moved: their disk isn't connected,
  their folder was moved or renamed, macOS doesn't allow access, or a file is still in iCloud.
- `--saves` is checked before the long work of a conversion, not after it.
- Only a game's own folder is ever replaced by a link: strictly below `~/Library/Application Support/`, and none that
  others use too (`Godot`, `Godot/app_userdata`, `Game Transfer`, ...).

### When there are saves in both places

`_which()` decides, by the contents:

| In the chosen folder is | The game goes on with |
|---|---|
| the same | either, only the link is made |
| what this Mac left there itself earlier (its fingerprint is in `Saves/.left-behind.json`) | the present ones, which were played on since |
| only a part of the present files, by their names (a game that was just opened on another Mac) | the present ones |
| anything else, such as saves from another Mac | the ones in the chosen folder |

The others are always kept, and the answer names them (`other_saves`), with the time of the last save in both. The app
then offers **Use the Other Saves Instead**, a report and `run` have a warning: otherwise it would look as if the
progress was lost.

### Which folder inside the chosen one

Every game gets a folder of its own there, named like the app (`saves.own_folder`). All RPG Maker MV games write
`file1.rpgsave`: two games in one folder would overwrite each other. Names alone don't tell games apart, and many people
keep a game's Windows version in a folder with just that name. Therefore:

1. A small hidden list in the chosen folder, `.game-transfer.json`, says which game each folder belongs to (name of the
   folder → `SaveSpec.folder`). It moves along with a synced folder or an external disk, so another Mac finds the saves.
   The game's folder is found by that list under any name.
2. A folder that belongs to another game is never used, and nothing is put into it: this game gets `<name> (2)`, or a
   folder beside it when that one was chosen.
3. A folder that isn't in the list and isn't empty is only used when it looks like saves that someone copied there by
   hand: files named like RPG Maker's saves or like the ones this game has now, or Godot's logs, and no program or game
   data. Otherwise the user hears that there may be saves in it. (RPG Maker 2000 to VX Ace keep saves in the game's own
   folder.)
4. If the user chose the folder with the game's name itself, that one is used by the same rules, unless it is a disk.
5. When the folder with the saves is missing, one with its name or its files counts as the same one, moved or renamed.
6. Nothing inside a Windows game's folder is ever used (`detect.inside_a_game`), nor inside an app.

### Going on with other saves

`--use <folder>` puts a copy of other saves in the place of the present ones, which are kept. People choose what they
have: the folder that they unpacked, or a disk with several backups. Copying that as it is would put the saves one
folder too deep, and the game would find none. So `saves._saves_in` looks what the folder is:

- A Windows game: only the game's own saves are taken.
- One that was a save folder itself (it was kept, or the list of the chosen folder says so): all of it.
- A folder with games in it: RPG Maker's saves that are right in the folder, beside the games, and nothing else. When
  there are none, the saves of the game in it, if exactly one there has this game's save folder. Otherwise it is
  refused.
- A folder with programs: refused.
- Otherwise the names of the files tell. They must lie where this game looks for them: called like the present ones,
  like RPG Maker's saves or like Godot's logs. When only folders in it have such files, it is refused, and the message
  names them. It never names one without saves. When no file says anything, the folder is taken as it is: other engines
  call their saves as they like. Names like `save1.dat` therefore only count for a game with a folder in `Saves/`.

RPG Maker XP, VX and VX Ace let a game's scripts choose the names (`saves.SCRIPTED` knows the same as
`rpgmaker_rgss.SAVE_NAME`) and a folder, and `Saves/Save01.rvdata2` isn't rare. Then the folder that has `Saves` in it
is the right one, and `Saves` itself would be copied one level too high. What tells (`saves._within`, `saves._depth`):

1. The present saves: are they in `Saves`, too?
2. The Windows game, when `Saves` was chosen in it, or the game itself: are there none beside its program?
3. Nothing, on a new Mac for example. Then what was chosen is copied as it is, and the message says what to choose if
   the game doesn't find the saves. Such a copy is noted in `Saves/.left-behind.json` (`_doubtful`) and isn't taken for
   a proof, until the game has saved something. Otherwise the second try would be refused because of the first.

### Those of the Windows game

Saves that came with the Windows game (`SaveSpec.seed`) are copied into the save folder by `convert` and `run`, as long
as that has none yet. Settings are no saves (`saves.SETTINGS`: the volume, the window, the keys): whoever only tried the
game before has some. They stay, and because no file is ever replaced, nothing is copied when one of the names is taken.

Beside settings the copied files get their names one after the other. This is the only place where a crash or a power
cut can leave a part of a copy. The next `play` or conversion brings the rest: when all that is there is settings and
files that are the same as those from Windows, and it isn't noted that all of them were there once (then the player
deleted some).

When there are others already, the saves from Windows are left out, and the game hides them from itself. That would look
as if they were lost, so `check`, `convert` and `run` say it, with the command that uses them (`saves.left_out`,
`saves.instead`). It names what the user chose, not the folder: another program in there can have saves of its own. They
don't when the game went on from the same saves before (their fingerprint is in `Saves/.left-behind.json` as well), or
when they are there.

## Limits

- Settings in `~/Library/Preferences/*.plist` (Unity's PlayerPrefs) can't be linked.
- Whoever deletes **all** saves that were copied from the Windows game gets them again with the next `play` or
  conversion, also when settings are left. It is noted that they were copied (`Saves/.left-behind.json`), but that isn't
  used here: somebody who empties the folder to start again with the saves from Windows would get none, without a word.
- The link is per user and per Mac. On another Mac, choose the folder again there: the saves in it are picked up.
- Two Macs playing at the same time from one synced folder overwrite each other's saves, as with any synced file.
- Two different games with the same title have the same save folder, wherever it is. (Godot does the same with a game's
  Windows version.)
- When somebody deletes `.game-transfer.json`, two games whose apps have the same name can't be told apart in that folder.
- A game that is open in another user's account, or on another Mac, isn't noticed.
