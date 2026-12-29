# RPG Maker XP, VX and VX Ace

Code: `converter/gametransfer/engines/rpgmaker_rgss.py` (the backend) and four small Ruby files beside it,
`rpgmaker_rgss_compat.rb`, `rpgmaker_rgss_oldruby.rb`, `rpgmaker_rgss_saves.rb`, `rpgmaker_rgss_test.rb`;
`scripts/build_mkxpz.sh` (the runtime); `converter/tests/test_rpgmaker_rgss.py` and `test_rpgmaker_rgss_oldruby.py`.
Everything below was seen on an Apple M4 with macOS 26.2 between 2026-12-26 and 2026-12-28, or read in the source code
of the engine and of Ruby; the last sections say what was tried on which sample, and what wasn't.

**Status: experimental.** One real game, for VX Ace, was converted, and a script played it without a window and without
sound. For XP and VX all samples are small games made for the tests. Nobody has played one by hand. The next step is
under "To call it supported".

## The idea

These games are Ruby scripts, data, pictures and sounds for one fixed library, RGSS, which is a Windows DLL. **mkxp-z**
is a free rebuild of that library for other systems, with a Ruby of its own (3.1.3). A conversion is

1. a clone of `mkxp-z.app`;
2. the game's own files, unchanged, in `Contents/Game/`;
3. `mkxp.json`, the engine's settings, and a readable copy of `Game.ini`;
4. small Ruby scripts that run before the game's: they send everything the game writes to the save folder, stand in for
   Windows functions, and change what was written for an old Ruby.

## What a game looks like

| | XP | VX | VX Ace |
|---|---|---|---|
| Library named in `Game.ini` | `RGSS10x...dll` | `RGSS20x...dll` | `RGSS30x.dll`, often in `System\` |
| Data files | `.rxdata` | `.rvdata` | `.rvdata2` |
| Encrypted archive | `Game.rgssad` | `Game.rgss2a` | `Game.rgss3a` |
| Picture | 640x480, 40 per second | 544x416, 60 | 544x416 or up to 640x480, 60 |
| Ruby on Windows | 1.8 | 1.8 | 1.9 |
| Saves, beside the program | `Save1.rxdata` | `Save1.rvdata` | `Save01.rvdata2` |
| Standard package (RTP) | `RTP1=Standard` | `RTP=RPGVX` | `RTP=RPGVXAce` |

- **`Game.ini`** has the section `[Game]` with `Library`, `Scripts`, `Title`, `RTP`. It is named like the program, so a
  renamed `Hero.exe` has a `Hero.ini` and a `Hero.rgss3a`. The text is in the code page of the maker's Windows, and
  nothing says which: `_encoding_of()` takes UTF-8 when it is valid, then the code page in which the title has the same
  letters as the game's own texts, and for encrypted games the likeliest one ([file-names.md](file-names.md)). UTF-16
  and byte order marks occur. As in Windows, a pair of quotes around a whole value doesn't belong to it.
- **`Data/Scripts.*`** is Ruby's Marshal format 4.8: an array of `[number, name, source code packed with zlib]`.
  `marshal()` reads only arrays, numbers and texts and refuses all else. Nothing from a game is ever evaluated by us.
- **Encrypted archives** hold `Data` and `Graphics`. mkxp-z opens them itself, as RGSS does, so they stay as they are
  and we never open one. The scripts in them can't be checked beforehand, which the checklist says (with other words
  when there is no archive and the scripts are damaged). For the tests, `archive()` in the test file writes both formats
  (version 1 of XP and VX, version 3 of VX Ace).

## The runtime

mkxp-z, branch `dev`, commit `a8f9d9ee331034b7778d0f6c3a5603de8b87388f` of 2026-11-22, built by
`scripts/build_mkxpz.sh`. Our name for it is `2.4.2-a8f9d9e-gt3`; the last number counts our own changes. (The newest
tag, v2.4.2, is from May 2023 and 1,102 commits older.) License: GPL 2.0 or later; for a program that contains OpenSSL,
as ours does, GPL 3.0 or later.

**Where it is looked for** (`_places()`): first the cache, `<data folder>/runtimes/mkxp-z/<version>/`, then
`runtimes/mkxp-z/<version>/` in the standalone app, which brings one along. That app is signed: its copy is only read.

### Why we build it

There is no ready-made build that works and lasts:

- GitHub has no releases.
- The project's automatic builds can be fetched without a login, e.g.
  `https://nightly.link/mkxp-z/mkxp-z/workflows/autobuild/dev/mkxp-z.macos.arm64.app.dev-a8f9d9e.zip` (SHA-256
  `2de7b256687fc2e83f7c0d9a6a0e79797723e6899a331e7ef54306f25552cfd3`), but they expire after 90 days, and this one ends
  at the start of every game, at `Loading path cache...`. Cause: it contains GNU's libiconv, which doesn't know the
  encoding `utf-8-mac` (<https://github.com/mkxp-z/mkxp-z/issues/396>, a fix is in pull request 397).
- `Z-universal.zip` of <https://github.com/m5kro/mkxp-z/releases/tag/launcher> is somebody's own build, not the
  project's. It was looked at but never started here.

### Building

`scripts/build_mkxpz.sh [<output folder> [<work folder>]]`

- Needs Xcode (for `ibtool`; the Metal toolchain isn't needed), cmake and ninja. meson 1.9.2 and bison 3.8.2 are
  fetched with checksums and stay in the work folder. All sources are pinned: mkxp-z by commit, its libraries by the
  checksums in its own `subprojects/*.wrap`, SDL_image by commit.
- 150 MB of downloads, then about 6 minutes with 6 jobs; 2 GB in the work folder. A second run with the same work folder
  goes on where the first one stopped. In a fresh clone of this repository, with an empty work folder and slow
  downloads, it took a quarter of an hour (2026-12-27). Two builds aren't the same byte for byte, so a check sum only
  tells which one was tried.
- Result, 37 MB: `mkxp-z.app`, `stdlib/` (Ruby's standard library), `scripts/preload/` (mkxp-z's scripts for old games),
  `LICENSE.txt` (mkxp-z's license and those of the libraries in it), `BUILD.txt` (sources, options, all changes),
  `build_mkxpz.sh` (the script that made it; the GPL wants it to go along with the program). The standalone app takes
  the whole folder.
- The script checks that the program is for Apple Silicon, needs only libraries of macOS, contains ANGLE and SDL's
  driver without windows, and has no folder names of this Mac in it. macOS 11 or newer.

Options that differ from the project's own builds:

| | Why |
|---|---|
| `iconv_system=enabled` | the crash above |
| `cjk_fallback_font=true` | fonts of Windows are missing on a Mac; the replacement has to have Chinese and Japanese characters |
| `angle=enabled`, `angle_metal=enabled` | ANGLE draws with Metal. Without it mkxp-z uses Apple's old OpenGL, see "Pitfalls" |
| `angle_vulkan=disabled`, `angle:x11=disabled` | not for macOS; see "Pitfalls" |
| `sdl2:use_video_offscreen=enabled` | SDL's driver without windows, for test starts |

Changes to the source, each checked by the script (`change`):

| File | Change | Why |
|---|---|---|
| `src/main.cpp` | no check for `~/Downloads` | mkxp-z refuses to start below it, to protect games that lie beside the program. Ours are inside the app |
| `src/meson.build` | FluidSynth reads DLS | macOS's own instruments for MIDI music have that format |
| `src/filesystem/filesystemImplApple.mm` | `mkxp.json` is read as UTF-8 | the Mac's old default encoding was used: `冒険` in the title or the save folder came out garbled |
| `src/config.cpp` | no second conversion | it guessed an encoding for a text that is right already |
| `src/filesystem/filesystemImplApple.mm` | `/private` | below `/private` no file was found, because one side of a comparison lacked it. macOS has its temporary folders there |
| `src/filesystem/composed.h` (new), used by `filesystem.cpp` and `filesystemImplApple.mm` | names are compared with every letter in one piece, and small and capital letters of all scripts are the same | no picture and no sound with a letter like ダ, é or 한 in its name was found, nor `école` for `École`; one name with an emoji stopped the start. See "Pitfalls" |
| Ruby's `file.c` | a path keeps all of its characters | a game or an app in a folder like `بازی‌ها` didn't start, see "Pitfalls" |
| `binding/binding-mri.cpp` | errors are printed, too: `Message: ...` | they were only shown in a window, where a test start doesn't see them |
| `src/offscreen.h` (new), used by `src/main.cpp` and `src/eventthread.cpp` | with `SDL_VIDEODRIVER=offscreen` no message boxes, no Touch Bar, no window for the keys, no question about the screen; a crash ends the program by itself | a test start that shows nothing at all. For a program that crashes, macOS opens a window |
| SDL's `src/video/offscreen/SDL_offscreenopengles.c` | the default display instead of one from a list | that list (`eglQueryDevicesEXT`) is missing in ANGLE |

**To change the version**: `VERSION`, `COMMIT` and `SDL_IMAGE` in the script; run it (it stops when a change doesn't fit
any more); only then `VERSION` in the backend, because `app/build_app.sh` looks for that one; compare `mkxp.json` in the
source with `_config()` and `OWN_SETTINGS`; run the tests with the real engine; then convert and play games again.

## What is in an app

```
<Name>.app/Contents/
  MacOS/<Name>                  mkxp-z's program ("Game" when the name isn't plain ASCII, see macapp.py)
  Game/                         the game's files, mkxp.json, Game.ini
  Resources/game-transfer/      the scripts that run first, ruby/ (standard library), rtp/<name> (standard packages)
  Resources/mkxp-z license.txt
```

Not copied: programs beside `Game.ini`, `RGSS*.dll`, saves beside the program, `Thumbs.db` and the like. Every folder of
the game is there (all but `__MACOSX`), also one that held only such files: games save in folders of their own, and one
that is missing stops them. VX Ace's own `System\` often holds nothing but the library.

`mkxp.json` (`_config()`; the engine accepts comments, we write plain JSON):

| Setting | |
|---|---|
| `execName` | the name of the `.ini` file and of the encrypted archive |
| `rgssVersion`, `windowTitle` | |
| `dataPathOrg`, `dataPathApp` | the engine's folder below `~/Library/Application Support` for the player's keys. It is the save folder, so everything of a game is in one place |
| `preloadScript` | the order matters: mkxp-z's, `compat.rb`, `oldruby.rb`, `saves.rb`, the game's own, `test.rb` |
| `rubyLoadpath` | the standard library, for games that `require` something. Its `openssl` isn't usable |
| `RTP` | standard packages, as further places to look for files |
| `midiSoundFont` | `gs_instruments.dls` of macOS, unless the game names one it brings. The engine looks for that one in the current folder and reads it late in VX Ace games, so `saves.rb` has it read before it changes the folder |
| `gameTransfer` | ours: the save folder, the saves that were copied, the encoding of the game's country, a message. The scripts read it as `CFG["gameTransfer"]` |

Paths are relative to `Contents/Game`, where the engine starts. Only scripts are looked for in `Contents/Resources`
first, hence `game-transfer/saves.rb`. A game that was made for mkxp-z brings its own `mkxp.json`: looks and behaviour
are taken from it (`OWN_SETTINGS`), and its patches; its own first scripts run after ours. The files that it names are
looked for in the copy with the right names: in the user's folder they may still be garbled (`file-names.md`).

## Saves: two folders that look like one

On Windows these games write beside the program, with any of Ruby's functions. In an app that isn't allowed (it is
signed), and `run` must not change the user's game either. `rpgmaker_rgss_saves.rb`:

- **The save folder becomes the current folder.** So whatever writes to a relative path writes there, also in ways that
  nobody thought of. A full path into the game's folder is turned into one in the save folder.
- **Reading** looks in the save folder, then in the game's folder. That is done for `File`, `File::Stat`, `FileTest`,
  `IO`, `Dir`, Zlib's packed files, `load`, `require` and `load_data`; for pictures and sounds the engine's own list of
  places is changed (`System.mount`). Listings (`Dir.glob`, `entries`, `Dir.open`, ...) show both together. `a` and `A`
  are the same, as on Windows.
- **A file of the game that is changed** is copied to the save folder first.
- **A file of the game that is deleted** is noted in `.game-transfer-deleted` in the save folder, with its date, and not
  seen any more. When it has another date, it came with a new version of the game and is seen again.
- **The folder can't be reached** (a disk that isn't connected): the game shows a message and ends. It creates nothing:
  a game that started with an empty list of saves would look as if they were lost.
- **Folders that every Windows has** are below `Windows/` in the save folder (`PLACES`): `%USERPROFILE%`, with
  `Documents`, `My Documents`, `Saved Games` and `Desktop` in it, `%APPDATA%`, `%LOCALAPPDATA%`, `%TEMP%`, and
  `%SystemRoot%` with `Fonts` in it, for games that install a font. They are made when a game asks for one of them.
  The variables are set in `ENV` itself, so `ENV.has_key?` and the like answer as on Windows; `[]`, `fetch`, `values_at`
  and `to_h` also make the folders. A game can set the variables to something else.
  `%USERNAME%` is `Player`: games show the name, and the Mac user's is nobody's business.
- **Names without an encoding**, or in the one of the game's country, become UTF-8 first (`utf8()`). See "Pitfalls".

Saves that lie beside the Windows program are copied into the empty save folder once (`SaveSpec.seed`), not into the
app. **Saves in a folder of their own** (`Saves/Save01.rvdata2`, not rare) are not: `saves.seed()` puts everything into
one folder. They get into the app with the game's files and are found there; saving over them or deleting them works as
described above.

## Windows functions

Games call Windows through `Win32API.new(library, function, ...)`. What answers is in the module `Win32API_Impl`: the
functions of mkxp-z's `win32_wrap.rb` and those that `rpgmaker_rgss_compat.rb` adds. `Win32API_Impl.answer` looks the
names up as Windows and Ruby do there: the library may be in a folder and in any spelling (`user32.DLL`), and
`FindWindow` means `FindWindowA`, but not `FindWindowW`.

| | Answer |
|---|---|
| Mouse, `GetKeyboardState`, `FindWindow` (`RGSS Player`), `GetClientRect`, Alt+Return by `keybd_event` | mkxp-z's |
| `FindWindowEx` | the game's window as well, and none behind it: scripts look for one after the other |
| `GetKeyState`, `GetAsyncKeyState`, `ShowCursor` | ours, because mkxp-z's differ from Windows: the first gives 1 for a key that is down (Windows: the highest bit), the second never says that a key went down since the last question (the lowest bit), the third gives no number |
| `GetActiveWindow`, `GetForegroundWindow`, `GetFocus` | the same number as `FindWindow` (42). Mouse scripts compare them |
| `GetPrivateProfileString`, `...Int`, `WritePrivateProfileString` | settings files, in the two folders above |
| `CopyFile` | the same |
| `RtlMoveMemory` | only for pictures, see below |
| `MultiByteToWideChar`, `WideCharToMultiByte` | text conversion. Code page 0 is UTF-8 here, as everything that came from Windows is (file names); a text that isn't valid UTF-8 is read in the encoding of the game's country (from `Game.ini`) |
| `SHGetFolderPath`, `SHGetSpecialFolderPath`, both also with `W` (the path in UTF-16) | the user's folders in Windows, see above |
| `GetSystemMetrics` (0 and 1), `GetTickCount`, `timeGetTime`, `Sleep` | |
| `KGL2.klib`, a library for light and shadow that VX Ace games bring | mkxp-z's `kgl2_wrap.rb`. It goes into the app when a script names the library, or when the scripts are in an encrypted archive and can't be read |
| Any other | returns 0 and is named once in the log: `[Win32API] [user32:SetWindowPos] ...` |

The checklist names what isn't in the table (`ANSWERED`; the tests compare it with what is there in the engine),
libraries that the game brings (`.dll`), and `DL`.

**Pictures in memory.** A script that is in very many games ("quickly store Bitmaps") keeps a picture of the screen in
every save. It reads the points from the memory of the Windows program: they start at
`[[[object_id * 2 + 16] + 8] + 16]`. `RtlMoveMemory` gives every picture a made-up address for which these three steps
work, and gets the points through mkxp-z's `Bitmap#raw_data`. Windows has the lowest line first and blue, green, red,
alpha; mkxp-z the highest line first and red, green, blue, alpha. So pictures in saves from Windows are right, too.

**Lines of texts.** On Windows, Ruby gives `\n` for the `\r\n` in a file that was opened without `b`. So a game may cut
its own quests or settings with `split("\n")`. `lines()` in `saves.rb` does the same, but only

- for reading (`r`) and for names like `.txt`, `.ini`, `.csv`. Other files hold data, and a game that forgot the `b` there
  must still get all bytes;
- for files that came with the game. What a game writes isn't changed here, so it has to come back unchanged, too: some
  keep `Marshal.dump` or encrypted text in an `.ini`. That includes a text of the game that it has added to or copied: it
  is in the save folder then and keeps its `\r\n`;
- for files without a zero byte and without a `\r` that stands alone. Ruby's `:textmode` turns that one into `\n` as well.
  So a text in UTF-16 keeps its `\r\n`.

One thing is stricter in such a text than in others: `read` with a number after `ungetc` ends with an `IOError`.

What a game writes gets into the file as it is, also without `b`, unless the game names an encoding: `unchanged()` opens
such files with `:internal_encoding => nil`.

`WritePrivateProfileString` writes `\n`, so that a game that also reads its settings file with `File` finds the same lines
as on Windows.

## What mkxp-z does differently

`compat.rb` and `saves.rb` also stand in where mkxp-z isn't like RPG Maker's own library:

| In RPG Maker | In mkxp-z | Now |
|---|---|---|
| What a script has forgotten (a sprite without `dispose`, that nothing knows any more) disappears within a second or so, because the old Ruby cleaned up all the time | It stays for minutes: a menu's picture over the map | `Graphics.transition`, which shows a new scene, has Ruby clean up, at most once in a second |
| VX, VX Ace: a viewport can be disposed of before the sprites in it. They only aren't shown any more | The next picture ends with "disposed viewport" | The viewport is hidden, and only disposed of when nothing is in it any more |
| A viewport and its sprites can be forgotten together | Ruby frees them in any order, and a sprite without its viewport crashes the program, some scenes later | Viewports are kept as long as something is in them (`VIEWPORTS`) |
| Scripts for the whole keyboard have an `Input.update` of their own and ask Windows for the keys | It looks at the keys only in its own `Input.update`: no key is ever down | When that one hasn't run for some pictures, `GetKeyState` and the others call it |
| Anything but `nil` and `false` is yes: `font.shadow = 1` | `TypeError` | yes |
| `Audio.se_play("")`, `Bitmap.new("")`: an error that a script can catch | The whole program ends | That error (`Errno::ENOENT`) |
| `Audio.bgm_play(name, 80, 100, nil)` begins at the beginning | `TypeError` | 0 |
| VX Ace has `DL`. Scripts for the keyboard use it for a place of 256 bytes | There is no `DL` | Such a place (`DL.malloc`, `DL::CPtr`) and nothing else of it |
| VX Ace: a new `RPG::Map` has `""` as the names of its pictures for battles | `nil` | `""` |
| `Font.exist?` is true for the fonts that come with the Japanese RPG Maker, and some games end without them | false: it only knows the fonts in the game's folder, but it takes another one for those that are missing | true for the fonts without which a script ends the game |

## Old Ruby

XP and VX had Ruby 1.8.1 and VX Ace had 1.9.2; mkxp-z has 3.1.3. `rpgmaker_rgss_oldruby.rb` changes the game's scripts
in memory (`$RGSS_SCRIPTS`), before mkxp-z runs them, and brings back some functions. (mkxp-z's own
`ruby_classic_wrap.rb` has others: `Hash#index`, `TRUE`, `Object#type`.)

- **Only where it is needed, and only if Ruby can read the result.** The log names every script that was changed, and
  every one that stays unreadable. What is put in gets no line of its own, so messages name the right one.
- **Ruby itself says where**: its list of the words (`Ripper`) in scripts that it can't read, its syntax tree
  (`RubyVM::AbstractSyntaxTree`) in the others. So texts and comments stay as they are.
- **What needs the whole game** (`settle`: a class and its parent with the same `@@a`, classes that read numbers from a
  text) is done in front of the script that starts it (`$scene.main`, `rgss_main`), and of the last one.
- **A game for a newer Ruby** keeps its meaning: one that brings an `mkxp.json`, or has a script with something that its
  RPG Maker couldn't read (`a&.b`, in XP and VX also `->`). Only what can't be read is repaired there.
- **Scripts in events** are changed as well, in XP and VX, when `load_data` reads a map, the common events or the
  battles: Ruby sees them only when the event happens, and an error there ends the game in the middle. That is the
  command "Script" (355, and 655 for each further line), a script as a condition (111 with 12) and in a route (45 in a
  209 or in the route of an event). Not for a map that an old save of XP brings.

**Scripts that Ruby can't read any more.** One of them stops the whole game. What VX Ace's own Ruby couldn't read either
isn't in its games, so nothing is changed there for that.

| | What it was | Now | For |
|---|---|---|---|
| `when 1: a`, `if a: b`, also `elsif`, `unless`, `while`, `until`, `for`, `rescue` | `then` or `do` | that word | XP, VX |
| `place (3, 4)`, `x = [size ()]`, `draw (*list)` | the same without the space | without it, also in a text for `eval` | XP, VX |
| `next`, `break`, `redo` or `retry` outside of a loop | an error only when the game got there | the same | XP, VX |
| `callcc { \|$back\| }` | a place to come back to, for F12 | `nil`: mkxp-z has its own F12 | XP, VX |
| `/[\x80-\xff]/`, `/[\200-\377]/`, `/[\x00-\x1f\x7f-\x9f]/` | bytes | the characters that begin with them | XP, VX |
| A character in another encoding | Ruby 1.8 didn't mind | replaced, if something else has to be changed, too | XP, VX |
| `else` in a function without a `rescue` | it did nothing | `;` | all |
| `draw 1, 2,` and then `end`, `else` or `}` | the last comma did nothing | without it | VX Ace |

**Scripts that mean something else now.** There is no error, or one at a place where nothing is wrong.

| | What it was | For |
|---|---|---|
| `a, a.b = c, d` | `a.b` was looked up when `a` had its new value | all |
| `x.y -= z rescue nil` | `rescue` was for all of it, now it is for `z` | all |
| `@@a` outside of every class, or in a class and later in its parent | allowed | all |
| `@a` outside of every class | allowed | XP |
| `RUBY_VERSION == "1.8.1"`, in XP also `defined?(Hangup)` | how scripts find out their RPG Maker. Those that ask for mkxp-z get the true answer | all |
| `x = f (1) + 2` | `f(1) + 2`, now `f((1) + 2)`. Only at the beginning of a statement it has always been that: behind a new line, `;` or `(`. But not behind `else`, `do`, `{ \|x\|` or `def name(a)`, and not in the next line either | XP, VX |
| `x = f (1), 2` and `x = f ()` | `[f(1), 2]` and nothing in the brackets, now `f(1, 2)` and `f(nil)` | XP, VX |
| `a = *b`, `return *b` | the only thing in `b`, now always a list | XP, VX |
| `return` in a `proc` | it ended the proc, now the function around it | XP, VX |
| `class A < C`, when there is an `A` with another parent | a new class. mkxp-z goes on with the old one | XP, VX |
| `text.size * 12`, `name.size / 3` | the size was the number of bytes, three for a Chinese or Japanese character. Now a width that is made of it is only a third. Repaired in products and in `/ 3` | XP, VX |
| `name[3, 3] == "木"`, `text[i] < 128`, `text.size <= 66` beside `text[0, 66]`, `letter.size == 1` | pieces were counted in bytes, too. A function that does one of these counts on it, so in it all pieces and sizes of the same text are in bytes again, and after the second one `text[i]` is a number. Whether it is a text is only decided when the game gets there: lists stay as they are | XP, VX |
| `/<(\w+)>/` | `\w` was every character that isn't ASCII, too. Only in patterns that are written as such | XP, VX |
| `"\x83[5]"`, a mark that message scripts put into a text and look for with `when "\x83"` | a byte that is no character. Now it breaks the text; `"\u{f0083}"`, a character that nobody writes, doesn't | XP, VX |
| `text[0]` | a number. Only `text[0] - 97`, `"abc".include?(text[0])` and classes that read a text for `Marshal.load` | XP, VX |
| `eval(Zlib::Inflate.inflate($RGSS_SCRIPTS[n][2]))`: a first script that starts the others | they get the changed texts | XP, VX |
| `Graphics.snap_to_bitmap` with a library of Windows | mkxp-z's own, when that library gives nothing | XP |

**Functions.** All: `nil.to_s` gives a text that can be changed (VX Ace's own `Window_Base` does that);
`sprintf("%d%", 50)` is `50%`; `window.select(1)` reaches the window's `method_missing`; `"#{5.class}"` is `Fixnum` in
games that have the word. XP and VX: `["a", 1].to_s` is `a1`; `(1.1 * 3).to_s` is `3.3`, with 15 digits at most;
`rect.to_a` is `[rect]`; `text.each { |line| }`, `text.to_a` and the like, because a text was a list of its lines;
`Array#nitems`, `Thread.critical`; a function `using` of the game. VX Ace: `nil.id` is an error again.

**Known, and not repaired.** Each was asked of the old Rubys. They are rare in the scripts that we have, or nothing in a
script shows whether it counts on it.

- Texts: `text[0] == 97` and the like in other places; sizes, positions and pieces in bytes in other places, among them
  `index`, `slice!`, `text[0, 3] = "a"`, and a piece that gets a name before it is compared (`a = name[0, 3]`,
  `case name[0, 3]`); `Regexp.new("\\w")` and `\W`; `"a" == 1`, which was `nil`; bytes that are joined with letters
  outside ASCII (`[255].pack("C") + "é"`), and a search in a text with such bytes; `"abc" =~ "b"`; `"abc"[2..0]`, which
  was `nil`; `File#getc`, a number then; `Hash#to_s`, `Time#to_s`.
- Forms that Ruby can't read any more, so that the whole game stops: `{ |@x| }`, `{ |$x| }`, `{ |a.b| }`, `{ |a[0]| }`
  and `def a(b = b)`. None of the published scripts has one.
- Names: `{ |x| }` changed an `x` outside of the block; `@@a` in a class and later in its parent were two things (both
  have the parent's now); `methods.include?("a")`, a symbol now.
- Blocks: `yield 1, 2` gave both to `{ |x| }`, as a list, and so did `each_with_index`; `proc` and `Proc.new` without a
  block took that of the function; a `lambda` could be called with too much or with nothing; `break` in a `proc`; going
  back to a `callcc`.
- Lists: `a[1, 2] = nil` took two things out; `[1, 2, 3][2..0]` was `nil`; `hash.select { |a| }` had the name and the
  value in `a`, and gave a list; `[nil, 1].max` was `1`; `a = 1, *[]` was `1`; `[*nil]` was `[nil]`; the order of a
  hash, and in all three of equal things after `sort`; something new in a hash while going through it; `indexes`.
- Errors: `x = name a rescue 5`, also in VX Ace, and `x ||= a rescue 5` left `x` as it was; `Integer(nil)` and
  `sprintf("%d", nil)` were 0.
- Numbers: `2 ** -1` was `0.5` and `6.quo(4)` `1.5`, now fractions; `rand(100)` gives others after `srand(5)`.
- Rare forms: `f (g (1), 2).x` at the beginning of a statement, in a script that can't be read anyway; `if a.b Name:`
  with the rest in the next lines, which is a call with an option today; a first line with an encoding that Ruby
  doesn't know; in VX Ace `f g (1) { } do |x|`, two blocks without brackets around the first call, which today's Ruby
  can't read.

**How to find out what an old Ruby did**: ask it, see [testing.md](testing.md), "Asking an old Ruby". Remembering it,
and even reading its source code, was wrong several times here.

## Fonts, music, videos

- **Fonts** come from the game's folder `Fonts` only, never from macOS. The engine knows the names in the font's own
  language, too (黑体 and SimHei). A font beside the program, which players are asked to install in Windows, is put
  into `Fonts`. For all others there is WenQuanYi Micro Hei.
- **MIDI** is played with macOS's instruments. FluidSynth first tries the file as a SoundFont and prints
  `fluidsynth: error: Not a SoundFont file`: harmless.
- **WMA** is silent. The checklist says so.
- **Videos** play only as Ogg Theora. For any other the engine would wait for its first picture for ever, so
  `GameTransfer.video` looks at the beginning of the file and leaves it out. The log and the checklist say so. What it
  doesn't notice, and the engine waits for as well: a Theora video that is damaged right behind its beginning, or one of
  a few kilobytes, which it has read to the end before the first picture.

## The standard packages (RTP)

Games may leave out the pictures and music that came with RPG Maker and use the player's copy. That is a package for
Windows which we don't download or pass on. The user copies the folder (`Standard`, `RPGVX`, `RPGVXAce`) to
`<data folder>/rtp/`, or names another place in the settings: `{"rtp": {"RPGVXAce": "<folder>"}}` (with `~`, too). It is
also found with one or two folders around it, as in `rtp/Enterbrain/RGSS3/RPGVXAce`. It is put into the app. It is
"missing" when `Game.ini` asks for it and the game has no window design of its own, else only a warning.
For an encrypted game it is always only a warning: nobody can see whether its archive has one.

## Playing without converting

`run()` makes a temporary copy of the runtime whose start folder has only our `mkxp.json`, `Game.ini` and fonts. The
game's folder is one more place to look for files, like a standard package, and `gameTransfer.game` names it for our
scripts. So paths from the game's own `mkxp.json` have to be full ones here: with a patch that it can't find, the engine
doesn't start the game. Saves are in the same folder as those of the converted app. The original save files are hidden
(`hidden`), because copies of them are in the save folder.

The copy loses macOS's mark for downloaded files (`xattr -crs`), which every file of a downloaded Game Transfer has:
macOS may refuse to start a program with it. In a conversion `macapp.sign()` does the same.

## The test start

`boot()` sets `GAME_TRANSFER_TEST=1`. Only then `rpgmaker_rgss_test.rb` does something:

- it prints `[game-transfer] running` when the game's scripts update the screen and there are more than two colours on
  it, or after 20 seconds;
- it saves pictures of the screen (`Graphics.snap_to_bitmap`) into the test's home folder, for the picture check;
- message boxes are printed (`[game-transfer] message: ...`) instead of shown. The game would wait for a click forever.

There are two ways to start (`BootSpec`). Both are silent:

- **Without a window** (`quiet`, tried first): `SDL_VIDEODRIVER=offscreen`. SDL then has no windows, and ANGLE draws
  into memory, with Metal as always. Nothing is asked of the screen, so the protection keeps the engine from macOS's
  window server (`screen=False`): it couldn't show anything even by mistake. The picture check works as well.
- **With a window** (`--test window`, or when the first way failed): the app as the player starts it. Only this shows
  whether SDL's part for macOS works: the window, full screen, keys.

The sound is off by `ALSOFT_DRIVERS=null` (`mute_env`): OpenAL Soft then has only its silent output. Keeping the engine
from the sound system isn't enough: without any output mkxp-z shows an error and ends.

## For players

- Alt+Return or the green button: full screen. F1: keys and controllers. F12: back to the title. F2: pictures per
  second.
- A file `mkxp.json` in the save folder changes the engine's settings for one game, e.g. `{"smoothScaling": 1}` for soft
  instead of sharp pixels. (The engine takes the setting; the difference wasn't looked at.)

## Pitfalls

**Building**

- **ANGLE disappears without an error** when something for it is missing; the only sign was `ANGLE: NO` in the summary.
  An option of ours for another library had caused it. Now it is required, and the result is checked for it.
- **Without its Vulkan part ANGLE doesn't link** (`angle::ChoosePreferredWindowSystem`): its build file then believes in
  X11, even on a Mac. Hence `-Dangle:x11=disabled`.
- **No work folder below `/tmp`**: cmake calls it `/tmp`, meson `/private/tmp`, and they don't find each other's files.
- **cmake from MacPorts or Homebrew brings its own folders** into the build (`-I/opt/local/include`). Hence
  `CMAKE_IGNORE_PREFIX_PATH`, a `PATH` without them, and a check of `build.ninja`.
- **`-ffile-prefix-map` breaks Ruby**, which has `#include __FILE__`. So the folder's name is replaced in the finished
  program, by text of the same length.
- **git doesn't see changes to the libraries**, which meson unpacks into `subprojects/`. The script keeps the original
  beside such a file (`.orig`) and changes it only after `meson setup`.

**Running**

- **Ruby's `:textmode` isn't what Windows does**: it makes `\n` of a single `\r`, too. `Marshal` writes the number 8 as
  that byte, so a volume of 8 that a game kept in an `.ini` came back as 5. See "Lines of texts".
- **The engine sets `Encoding.default_internal`**, so Ruby makes UTF-8 of all that is written without `b`. For data
  (`f.write(Marshal.dump(200))`) that ended with `Encoding::UndefinedConversionError`, and texts in the encoding of the
  game's country became other bytes. An ordinary Ruby doesn't do that, so our tests set it as well. See "Lines of texts".
- **Texts from `ENV` have no encoding in the engine's Ruby.** Joined with others they stop the game
  (`Encoding::CompatibilityError`) as soon as both have letters outside ASCII: so every game with a Japanese or Chinese
  title that keeps its files in `%APPDATA%`. Our tests with ordinary Ruby had passed. The same tests in the engine found
  it: whatever a stand-in answers has to be asked of the engine once, too.
- **For an app that crashes, macOS opens a window**, also when a script started it. (Seen here: one second after a test
  app had crashed, "Problem Reporter" came up and stayed.) In a start without a window the engine therefore catches such
  signals and ends with 128 + their number.
- **With Apple's OpenGL the picture is wrong after the window's size has changed**: sometimes only an enlarged corner of
  the game is shown, until the next change. The driver changes the viewport behind mkxp-z's back. That is why ANGLE has
  to be there. It wasn't tried yet whether the picture is always right with it.
- **Until `gt3` no picture and no sound with a letter like ダ, é or 한 in its name was found**, neither in a folder nor
  in an archive (`No such file or directory`): every Korean name, and many in every Japanese game. Such a letter can also
  be written as several characters (タ and ゛). macOS's functions for paths (`NSURL`, `fileSystemRepresentation`) always
  make that of it, and mkxp-z compared the result with the names as they are. In the other form, which `tar` and others
  write when they unpack a game, the file was found and then not opened. No test had noticed: the names in ours were 霧
  and カモメ, which have no marks, and the one real game is Chinese. `test_letters_with_marks` has ガ, É, 각 and 𠮷, in
  both forms and in archives.
- **One name with a character of four bytes (an emoji, a rare character like 𠮷) and the game didn't start at all**, also
  until `gt3`. mkxp-z put letters together with `iconv` and didn't look whether that worked. Apple's stops at such a
  character: `Graphics/𠮷.png` became `Graphics/`, whose files the engine then listed again and again, until it crashed
  after "Loading path cache...".
- **For Windows `École.png` and `éCOLE.PNG` are one file**, and so are `Герой` and `герой`, or `ＡＢ` and `ａｂ`. mkxp-z only
  knew that for a to z. Since `gt3` it holds for all letters, for pictures, sounds and `load_data`, also in archives.
- **On a Mac, Ruby leaves characters out of a path that can't be seen** (`File.expand_path`, `absolute_path` and
  `require`): U+200C to U+200F, U+202A to U+202E and some more, which old disks of a Mac (HFS+) ignored. APFS doesn't.
  U+200C is in many Persian words, for example in the one for "games", U+200D joins the parts of emojis like 👩‍💻, and
  U+202A comes along when a path is copied from a window of Windows. A game or a converted app in a folder with such a
  name didn't start at all, until `gt3`.
- **In lists of files a name may have that other form, too.** For macOS it is the same file, but for a script
  `Dir.entries("Save").include?("データ1")` was false. `names()` and `glob()` give every letter in one piece
  (`composed`), and a pattern is tried in both forms. What is left, all of it rare: `?` and `[ア-ン]` in a pattern still
  count characters as the disk has them; `Dir.glob("é*")` finds `é1` but not `É1` (for A to Z both are found); and a
  script that itself writes a letter as several characters doesn't find such a name in a list.
- **`Game.ini` has to be tidy**: a byte order mark, spaces around `=` or a last line without its end make the engine
  miss entries. `_ini()` writes it again.
- **After a `prepend`, an `alias` leads back to itself** ("stack level too deep"). Very many games extend
  `Graphics.update` with `alias`, some `Bitmap.new` or `File.exist?`: with our changes in front of these functions, the
  test start failed for the first and the app itself stopped for the others. Now our scripts change functions the way
  games do (`alias_method`), and none of the changed ones calls another one that a game can extend. In the tests a
  made-up game extends all of them in three ways, and then everything is checked again (`EXTENDED`).
- **mkxp-z's `win32_wrap.rb` takes the names of libraries and functions for constants of Ruby.** `System/fmodex`,
  `user32.DLL`, `7z.dll` or `_lopen` ended the game with a `NameError`, mostly before its title screen. And only `call`
  was changed there, not `Call`, which Ruby on Windows has, too. `compat.rb` replaces all three.
- **Errors in our first scripts are only noticed later.** An exception or `exit` there is ignored at that moment, the
  remaining ones still run, and then the engine stops before the game's scripts.
- **One character in another encoding, even in a comment**, and Ruby refuses to search in that script (`invalid byte
  sequence in UTF-8`). A search of ours failed that way, and by the point before, nothing of the game ran. `scrub` a
  text of the game first, or search in its bytes (`script.b =~ /.../n`).
- **Ruby on Windows does more than Ruby on a Mac**, and games rely on it: `\r\n` in a text is read as `\n`,
  `ENV["AppData"]` is found in any case, `Win32API` takes `FindWindow` for `FindWindowA` and has `Call` besides `call`.
- **macOS's Ruby (2.6), which runs `ScriptTests`, isn't the engine's (3.1).** Only in the old one a Hash at the end of
  the arguments counts as options, and only there `Dir.open` calls `Dir#initialize`. A change that passes `ScriptTests`
  has to pass `EngineTests`, too.
- **A video that can't be played stopped the game for ever** (WMV, AVI, MPG), while our checklist said that it is left
  out. Nobody had tried it. What a report promises needs a test like everything else. See "Fonts, music, videos".
- **`rescue` doesn't catch every error of the engine.** `SDLError`, which `Bitmap.new` raises for a damaged picture, has
  another parent than RPG Maker's `RGSSError`. Our `Bitmap.new` raises the latter.
- **The engine lists all files at the start.** What a game writes and then loads as a picture isn't found:
  `System.reload_cache`, which `Bitmap.new` does when it is needed.
- **In encrypted archives `a` and `A` differ** for `load_data`. `System.desensitize` gives the right spelling.
- **`Dir.entries` calls `Dir.open` inside Ruby**, and so came back to our own change of it. `names()` uses `glob`.
- **SDL ignores `$HOME`.** Only `CFFIXED_USER_HOME` moves the engine's folder in a test start.
- **`Graphics.display_width` and `display_height` are half as large as they should be** on a Retina screen, and so is
  `GetSystemMetrics`. Nothing known depends on it.

## What was proven, and on what

Samples: small games made for the tests, for XP, VX and VX Ace, open and encrypted, laid out like a Windows game. They
draw text in several scripts, play MIDI, save in several ways and count how often they were played.

**With the present runtime** (`gt3`, program SHA-256 `80c2b295...`), on 2026-12-28, all of it without a window and without
sound:

| | Sample | Result |
|---|---|---|
| Conversion, protected test start, picture check | nine: XP, VX and VX Ace, each open and encrypted, and the three of `EngineTests`: XP open (冒険の書), VX encrypted (Émile 😀), VX Ace encrypted (勇者の試験) | passed, signature valid, the Windows game unchanged. The engine draws with `ANGLE Metal Renderer` |
| A window, a Dock icon | the same, with `gt2` | none: the list of windows was looked at all the time |
| The pictures, looked at | XP open, VX encrypted, VX Ace encrypted | size, colours, Japanese and Chinese text right |
| Saving and loading while it runs; points of a picture through `RtlMoveMemory` | all nine; the three of `EngineTests` | right |
| 98 checks: files, folders, names, settings, functions and folders of Windows, texts, pictures, fonts, sprites in viewports, videos that can't be played, keys. 4 more at the next start: what was deleted, renamed and written, the player's `mkxp.json` | XP, VX and VX Ace, open, titles in GBK | right |
| The same in a game that extends all the functions that our scripts change, with `alias` (twice) and with modules | XP, VX and VX Ace, open | right |
| Pictures, sounds and data whose names have letters like ガ, É, 각, 𠮷 and U+200C, in one piece on the disk and in several, asked for in small and in capital letters | XP and VX Ace, open and encrypted; the forms on the disk also with VX, and on a disk with HFS+ | all found |
| 96 odd names of pictures: signs like `#`, `%` and `;`, spaces, emojis, letters of many scripts | XP and VX Ace, open | all found |
| A game, or an app, in a folder with characters that can't be seen, five kinds | XP converted, VX Ace converted and played as it is | right |
| `when 1:` in a script, and in a script inside an event | three XP samples; XP and VX | repaired, the game runs |
| Patches and a sound font of a game made for mkxp-z | XP and VX Ace open, converted and played | found (macOS's instruments under another name, not listened to) |
| Played twice without converting, the second time with another save folder | VX Ace open (女王の塔 😀) | the saves went along to the new folder, the second start loaded them |
| A script with an error | VX Ace open | recognised by the test start |

**A real game: Spring End** (`RWLinno/Spring-End` on GitHub, VX Ace, MIT license), on 2026-12-27, and again with the
present scripts and the present runtime on 2026-12-28, without a window and without sound:

- `convert --test quiet`: the test start passed after 11 seconds, and so did the picture check. The author's 18 saves
  from Windows were found and copied.
- A script of ours pressed the keys and looked into the engine after each step. New game, the beginning, walking, the
  menu, save, quit; start again, load: place, gold, party, switches and playing time were the same. The saves were in
  the save folder, and the app's signature was valid afterwards.
- The same with `play`: new game, save, quit, the saves moved to another folder, start again, load.
- Each of the 18 saves, loaded through the game's own menu: in 17 the player can walk on at once. The last one is in the
  middle of the story's end, which goes on over three more maps until the player can walk again.
- A tour in a copy: all 26 maps, 13 scenes (menus, shop, cooking, the end of the game), a battle, and the five windows
  for messages, choices, numbers, items and moving text. No error came from the engine or from our scripts. Three scenes
  stop with errors that are in the game's own scripts: they use things that the author has taken out.
- The standalone app, moved into a folder with a Chinese and a Persian name and started without its window
  (`--headless`), with an empty home folder: it converted the game with the engine that it brings along, and the test
  start passed.
- One fault of ours was found that way: `nil.to_s` can't be changed in today's Ruby, and VX Ace's own `Window_Base` does
  that (`FrozenError`). `rpgmaker_rgss_oldruby.rb` gives it a copy now.
- What this doesn't show: how it looks in a window, and how it sounds. The copy on GitHub lacks a picture and much of
  the music. Where the game asks for such a file it stops and says so (`No such file or directory - Audio/BGM/...`),
  with nine of the 18 saves as soon as they are loaded. So in the tour, and for the saves, a script of ours went on
  without the file.

**Three real games for XP and VX were only read**, not converted: `RMXP-Hero` (XP), `XP-MBBS-7.0` (XP) and `Ulesia`
(VX), all from GitHub and with free licenses. They are recognised, `check` says that they can be converted, and the
engine's Ruby can read all of their 635 scripts. 29 of those, all in the two XP games, are changed because they would
mean something else today: nine of them for the size of a Chinese text.

**The scripts for an old Ruby**, on 2026-12-28. Ruby 1.8.1 and 1.9.2 themselves were the measure
([testing.md](testing.md)):

| | Sample | Result |
|---|---|---|
| 35 checks for XP, 33 for VX, 17 for VX Ace, each once more after F12, which runs all scripts again | `OldGameTests`, made up | right in the engine, and what the old Rubys say to the same scripts |
| Can Ruby read them? | scripts published on GitHub: 4,013 texts for XP and VX, 2,633 for VX Ace | all that the old Rubys can read (3,460 and 2,582). 29 of these couldn't be read before |
| Do they mean the same after our changes? The syntax tree of the old Ruby was compared with today's | the same | 3,409 and 2,564 are equal. The other 69 were looked at: they differ where they are meant to, or in nothing that counts; three were too deep for the old Ruby to print |
| Programs made up by lot, run by the old Ruby and in the engine (`gt2`; `gt3` differs from it only in names of files) | 64,278 that the old Rubys could read, with a little of everything | the same results, but for 22. What those have is under "Known, and not repaired" |
| The same for scripts that count a text in bytes | 60,000 for XP and VX, in the ways of the table under "Old Ruby" | all the same |
| Ruby's own functions, called with many values | 190,000 calls for 1.8.1, 280,000 for 1.9.2 | VX Ace: no difference that a game could notice. XP, VX: what is under "Functions" and "Known, and not repaired" |
| How much longer the start takes | the scripts of six whole games, 95 to 432 of them | 0.04 to 0.23 seconds, 0.8 for one that needs many changes |

**Sprites and viewports that scripts forget or dispose of in any order** (`compat.rb`), on 2026-12-28, made up, in the
engine (`gt2`):

| | Result |
|---|---|
| 50,000 steps by lot (sprites, planes, windows, maps, viewports: made, changed, forgotten, disposed of), 30 times for XP, VX and VX Ace | no crash, no error. Without our changes VX and VX Ace stop with "disposed viewport" |
| 1,200 scenes, one after the other | the memory doesn't grow: 75 to 43 MB for XP, 95 to 50 MB for VX and VX Ace |
| The time that it takes at a new scene | 1 to 5 thousandths of a second, 4 to 12 in Spring End |

**With a window and sound**, before the user asked for tests without them. `gt1` is the same without the start that
shows nothing; the build before it still drew with Apple's OpenGL:

| | Runtime, sample | Result |
|---|---|---|
| The tests of `EngineTests` that there were | `gt1`, the same samples | passed |
| Opened through LaunchServices, twice | before `gt1`, XP encrypted | counts 1 and 2; everything in the save folder; signature valid afterwards |
| Saves moved with `saves --move-to`, opened again | the same | count 3: loaded and saved there, the link stays a link |
| That folder is gone | the same | message, nothing written anywhere |
| Two saves of the Windows game taken over, one deleted in the game | the same | both copied; the deleted one stays deleted after a restart |
| macOS's MIDI instruments | a C program with the FluidSynth of the build | six instruments give sound (measured, not heard) |

Without the engine: the three Ruby files with macOS's Ruby 2.6 and with the engine's Ruby 3.1.3, with stand-ins for the
engine's functions (`ScriptTests`; nearly the same checks as above); titles in seven encodings.

## Not tested

- **A real game for XP or VX**, and a second one for VX Ace: `RonaldoBento/dragonshadow` on GitHub was only read.
- **A real game played by a person**, from beginning to end.
- **The window, since ANGLE is in**: how it looks, changing its size, full screen, sharpness on a Retina screen. `gt2`
  and `gt3` were never started with a window at all. What `gt2` changed does nothing then, as far as its source shows.
- Sound by ear, controllers, the window for keys (F1), a real standard package, a real game's video. (The engine played
  a made-up one in Ogg Theora to its end, without a window.)
- Other Macs, older versions of macOS, Gatekeeper on another Mac. Intel Macs: there is no build for them.

## To call it supported

These steps show windows and play music, so they are the user's, or need their word:

1. Convert a real XP game and a real VX Ace game, better in Japanese or Chinese, and read the reports. (Spring End is a
   VX Ace game in Chinese.)
2. Look at the title screen: text, window design, music. Make the window larger and smaller; go to full screen and back.
3. Play: a map, a conversation, a battle, save, quit, open again, load, delete a save.
4. Move the saves to another folder and load once more.

The tests with the real engine need no game, show nothing and play nothing. They take a good minute. Run them after
every change of the engine or of the Ruby files:
`GAMETRANSFER_TEST_RUNTIMES=tools/runtimes /usr/bin/python3 converter/tests/run.py rgss.Engine`.
