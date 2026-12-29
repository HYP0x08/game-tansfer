# 通用游戏转换器

Pitfalls met while building this project, in English: what happened, why, and what to do. Read the section you are about
to work on. Add new ones here as soon as they cost you time. Rules that must never be broken are in `CLAUDE.md`; how
things work is in `docs/`.

## Recognising games

- **The first game was not what it was thought to be.** `Natsumajo.exe` was called an RPG Maker game; it is Godot 4.6.1
  (the .exe has a section `pck` and ends with `GDPC`). Look at the files before choosing a route.
- **One big .exe can be a whole game.** Godot appends its pack to the program; Enigma Virtual Box packs RPG Maker games
  into one file. An .exe alone is a valid input, and so is a folder.
- **One small .exe may be only the engine.** Many Godot games are offered as two downloads, `X.exe` and `X.pck`. Say
  which file is missing instead of "not a game".
- **The files next to a chosen program may be another game's.** With a Unity game unpacked into Downloads, every other
  .exe there was taken for it.
- **A folder that macOS doesn't let us read looks empty**, and "No Windows game was found here" is the wrong answer
  then. `os.listdir` says what happened (`Source.check`); `Path.exists()` hides it from Python 3.14 on.
- **Unpacking can lose the folders.** Some .zip files have `\` between the names, and Finder makes one file of that, which
  is called `ChipSet\a.png`. The game was recognised as usual, and in the app every picture was missing.
- **People choose Downloads.** Every program in there is looked at, so nothing may read whole programs slowly. Searching
  each for the engine's version took 52 seconds for 150 programs.
- **A backend that says "incomplete" ends the search.** The backends after it aren't asked, and no folder below is looked
  at. NW.js's files beside an RPG Maker VX Ace game, or above any other, hid the game that way. Say so only when nothing
  else is there.
- **Advice has to work when somebody follows it to the letter.** "Give the folder the game's name" was said to people
  whose folder had that name already. A test now does what the checklist says and checks that it helped.
- **Looking into a file can fetch it from iCloud.** A Desktop can hold hundreds of files whose names alone are on this
  Mac (`st_flags` says so). Choose by the name which ones are worth opening.
- **Copies are often incomplete, or there are two of them.** A download that broke off, only the engine without the
  data, an old and a new version in one folder: say which file is missing, and let the user choose between two.
- **A pattern can be slow without looking like it.** Two neighbouring parts that both match spaces, or a search for
  `"..."` that starts again at every `"` of an unfinished text, take four times as long for twice the size. Try long
  lines without an end.

## Godot

- **The pack must be named like the program**: `Contents/Resources/<executable name>.pck`. The official 4.6 release
  template has no `--main-pack`, `--path` or `--script`, so nothing else can point to it.
- **`override.cfg`** is read from `Contents/Resources` and `Contents/MacOS`, not from beside the .app.
- **Black textures on Apple Silicon are BPTC in Godot 3, not S3TC.** Image formats 22 to 24 in files named `.s3tc.stex`
  come out black in 3.6 (GLES3 on macOS has no BPTC). S3TC works, and Godot 4 shows both. An early test here said the
  opposite because the test project's setting was inverted: check what a sample really contains.
- **Embedded packs of 4.0 to 4.2 have no "relative offsets" flag**: file offsets may count from the start of the .exe.
  Cutting the pack out of the .exe without fixing them gives a pack that opens and then fails to load files.
- **Template version = game version, exactly**, and `.mono` templates for C# games. arm64 templates exist from 3.3 on
  (3.3-stable was downloaded and started); older ones are Intel programs and need Rosetta.
- **Fetch one file, not the whole template archive.** The archives have 0.4 to 1.4 GB; `remotezip.py` reads only
  `macos.zip` (3.x: `osx.zip`) out of them with HTTP ranges.
- **Every generation says something else when it starts.** 3.0 prints no header, 4.0 to 4.3 don't name the scenes they
  load, 4.6 names the file a scene is stored under, 4.7 both names. A marker that fits one version made good games of
  others fail. The table is in `docs/godot.md`.
- **The template's program changes its name, too**: 4.8 has one program per processor instead of a universal one.
- **The first start with Forward+ or Mobile takes 16 to 54 seconds**: macOS translates the graphics programs, once per
  app. That isn't a hang. `boot()` waits up to 180 s for these renderers.
- **A link to the user's file is no protection: a game writes through it.** Games that keep settings or levels beside
  their program changed the user's own folder when they were played without converting. Give them clones, and keep what
  they have written, or their progress is gone with the temporary app.
- **A copy put over a folder meets the other kind.** A game can delete a folder and write a file with its name, and its
  next version can bring one where the old one had the other. `os.replace` then fails at every start: make room first.
- **`--headless` needs neither the screen nor the sound system** in all versions from 4.0 on, so games can be
  test-started without disturbing anyone. Godot 3's Mac programs can't do that.

## RPG Maker MV and MZ

More in `docs/rpgmaker-mv-mz.md`, "Pitfalls".

- **`HOME` alone doesn't isolate a program**, neither NW.js nor SDL: they ask macOS for the home folder. Set
  `CFFIXED_USER_HOME` as well. Without it, test games wrote into the real Library.
- **An app that is started with another home leaves an empty `<identifier>.plist`** in the real `~/Library/Preferences`:
  a system service writes it. The protection of the test start prevents it.
- **MZ refuses to start below `/private/var`** ("Please move the Game.app to a different folder."), and that is where
  temporary folders are. `page.js` answers that question for it.
- **`canPlayType("audio/mp4")` says yes, and then AAC doesn't play**: the free build of Chromium has no decoder for it.
- **Some MV games run too fast on screens above 60 Hz**: one step per refresh. The version number doesn't tell which;
  count the steps.
- **`node-main` breaks the folder for the saves**, because both engines derive it from `process.mainModule`. Use
  `inject_js_start`.
- **Never mix the saves of two folders.** `global.rpgsave` lists the others: with the author's one among the player's
  files, the game shows the author's. The first MV versions save in `save` beside `www`, not in `www/save`.
- **Plugins were written for Windows and for Node.js 1 to 9**: paths with backslashes, `%USERPROFILE%`, `fs.writeFile`
  without a callback. Each of these fails on a Mac, some without an error.
- **`eval` isn't a script of its own**: `const` and `class` of the evaluated code stay inside. To run a game's file as
  its page would, make a `<script>` of its content (`runTheGamesOwn` in `page.js`).
- **`locales` and `credits.html` lie beside NW.js, but a game may use these names as well.** Look into a file before
  leaving it out because of its name.
- **`ditto` can't read a .zip file with a program in front of it**, and NW.js games are published that way. `tar` can.
  `/usr/bin/unzip` can, too, but stops at the first name like `主角.png` and has only a part of the files out by then.
  Nobody noticed as long as the test's packages had English names. Which program copes with which names:
  `docs/rpgmaker-mv-mz.md`, "Packed or incomplete".

## RPG Maker XP, VX, VX Ace

More in `docs/rpgmaker-xp-vx-ace.md`, "Pitfalls".

- **There is no ready-made mkxp-z that works.** The project's own builds expire after 90 days, and the newest one ended
  at the start of every game, because its libiconv doesn't know `utf-8-mac`. We build a pinned commit.
- **Build options can vanish without an error.** ANGLE was missing from a build that had "succeeded"; one line of the
  summary said so. The script now checks the finished program.
- **One line of Ruby 1.8 (`when 1:`) stops the whole game** in today's Ruby. The scripts are changed for that, only in
  memory.
- **A script that Ruby can read may still mean something else.** `x = f (1) + 2` was `f(1) + 2` and is `f(3)`; `return` in
  a `proc` ended the proc and ends the function; a Chinese character counted as three, and scripts make widths of a
  text's size, compare `name[0, 3]` with one character, or ask whether `text[i]` is below 128. No error says so. The
  list: `docs/rpgmaker-xp-vx-ace.md`, "Old Ruby".
- **Don't remember what an old Ruby did, ask it.** 1.8.1 and 1.9.2 can still be built on this Mac in a minute
  (`docs/testing.md`, "Asking an old Ruby"). They corrected rules that we had from their source code, among them where a
  statement begins: not behind `else`, `do` or `def name(a)`, not even in the next line. And they showed that most of
  what we repaired in VX Ace's scripts can't be in them: its own Ruby couldn't read it either.
- **Behind an error Ripper isn't to be trusted**: it takes a text for code, or a new line for one that doesn't count. And
  its `token` can read past the end of a line, which crashes the engine. Correct one error at a time, from the top.
- **A syntax tree leaves things out**: the last `return x` in a function is just `x` there, brackets are gone, and the
  place of a list begins at its bracket. Look at the text at that place, too.
- **`node.children` makes new objects each time.** Whether two parts are the same one, only their places say; and going
  through a tree twice takes twice as long. Collect everything in one go.
- **The engine has a small stack.** A function that calls itself for every part in a syntax tree ended with "stack level
  too deep" in long scripts of `a + b + c + ...`. Use a list of what is still to do.
- **F12 runs all scripts of the game again, in the same Ruby**, but not our own. Whatever is prepared once has to stand a
  second run.
- **`[game-transfer] error` in the log means one thing for the test start: the save folder can't be used.** Other
  messages need other words.
- **mkxp-z waits for ever for the first picture of a video that isn't Ogg Theora.** Our report said that such videos are
  left out. Nobody had tried it, and every WMV stopped the game. What a report promises needs a test.
- **A game's `rescue` misses the engine's `SDLError`**, e.g. for a damaged picture: it isn't a `StandardError`. RPG Maker's
  own `RGSSError` is one.
- **mkxp-z crashes when Ruby frees a viewport before a sprite in it.** Scripts forget both at the same time, and the
  crash comes some scenes later. Keep what others need for as long as they need it (`VIEWPORTS` in `compat.rb`).
- **Ruby raises an error when it searches a text with one wrong byte in it.** A single character in another encoding, in
  a comment of any script, kept the whole game from starting: our own search had failed. Search in the bytes (`text.b`).
- **An empty folder can be part of a game.** Games save into `Save\` or `System\` and stop when it is missing. Both were
  left out of the app when they held only Finder's notes or RPG Maker's library.
- **No `prepend` on anything that a game's script can extend.** Games use `alias`, which leads back to itself after a
  `prepend` ("stack level too deep"). Nearly all extend `Graphics.update`, so good games failed the test start.
- **Ruby on Windows does more than Ruby on a Mac**, and games rely on it: `\r\n` in a text is read as `\n`,
  `ENV["AppData"]` is found in any case, `FindWindow` means `FindWindowA`. A missing `ENV` text stops the game.
- **Change what a game reads only when it didn't write it.** Reading `\r\n` as `\n` also changed settings that a game had
  written with `Marshal`: volume 8 became 5. Try such a change with every byte from 0 to 255, written and read again.
- **The engine's Ruby has other settings than Ruby in Terminal.** It sets `Encoding.default_internal`, so data that a
  game writes without `b` ended with an error, but only in the engine. Tests of our scripts have to set the same.
- **mkxp-z blames the script in the first line of the backtrace.** When a game opened a file that isn't there, that was
  our `saves.rb`, as if the converter were at fault. `Exception#backtrace` puts our lines behind the game's now.

## RPG Maker 2000 and 2003

More in `docs/rpgmaker-2000-2003.md`, "Pitfalls".

- **EasyRPG takes a game with an English menu for a Western one**, although everybody in it speaks Japanese: it looks
  only at the menu's words and at file names. Then all dialogue is unreadable. Read what people say, and pass
  `--encoding`.
- **EasyRPG saves its command-line options as the player's settings.** Pass nothing about window, sound or keys.
- **EasyRPG writes to `~/.config/EasyRPG` even for `--help`.** Never call it without an isolated home folder.
- **After showing an error EasyRPG ignores SIGTERM.** Only SIGKILL ends it.
- **Games name hundreds of files of the standard package that they never use.** A missing file is no proof that a game
  needs the package.
- **MIDI music goes past SDL**, straight to macOS. Silence needs both SDL's dummy driver and `--no-audio`.

## File names and code pages

More in `docs/file-names.md`.

- **Garbled file names are the normal case for old games from East Asia**, for every RPG Maker, and each program that
  unpacks garbles them in another way. Don't guess when it can be proven: the right names are in the game's data. Turn a
  name back into bytes in every code page and look which of them the data has.
- **An encrypted game has nothing to compare with**, so its right names are a guess, however sure it looks. Never take a
  name away then, but give the files both: a wrong name that nobody asks for does no harm, and a clone takes no space
  (on APFS; on other disks it is a copy).
- **On a Mac in Chinese the garbled names are plain ASCII**: `\203^\203C`. A rule that looks for odd letters misses them.
- **A Mac in the game's own language garbles names, too.** Apple's code pages for East Asia aren't the ones of Windows:
  ～ becomes 〜, … becomes ⋯, and 戦 in a Chinese archive becomes numbers. One such name stops a game. Test with
  `__CF_USER_TEXT_ENCODING` for the game's own country, not only for others.
- **When several explanations fit, the one that changes least has to win.** Names of numbers fit every pair of code
  pages. The first one in the list was taken, and seven right names of the same game became nonsense.
- **ガ, é and 각 can also be written as several characters**, and macOS's functions for paths (`NSURL`,
  `fileSystemRepresentation`) always do that. The disk finds the file either way, but every comparison of names fails:
  mkxp-z didn't find a single picture with such a letter in its name, and a game stops at the first one. No test had
  noticed, because the names in ours (霧, カモメ) have no marks. **Use ガ, é and 각 in made-up names, in both forms**, and
  𠮷 or an emoji: with one character of four bytes in any file name, no game started, because `iconv` stopped there.
- **Windows doesn't tell É from é either, or Г from г**, not only A from a. `tolower` in C only knows a to z.
- **Ruby on a Mac drops characters from paths that can't be seen**, such as U+200C in `بازی‌ها` and U+200D in 👩‍💻, in
  `File.expand_path`, `absolute_path` and `require`. The disk doesn't, so nothing in such a folder was found, and no game
  started there. Our build of mkxp-z has a Ruby that keeps them; `/usr/bin/ruby`, which runs some tests, doesn't. Run
  the tests with the real engines once with such a name in `$TMPDIR`.
- **`unicodedata.normalize("NFC", name)` destroys names.** Korea's code page has 268 Chinese characters twice, and NFC
  makes one of the two. macOS lists each as it was written. Use `filenames.composed()`.
- **Python's code pages aren't Windows' either**: no private characters (U+E000 and up) in cp932 beyond F9 and none in
  cp949, an error where Windows has a control character, and one of two for the characters that cp932 has twice.
- **Signs say nothing about a language**: ① Ⅱ ♥ ² and emoji are in names everywhere. Counted as "no word", they made
  intact Japanese music (`ボス①.ogg`) Chinese.
- **Windows packs names in MS-DOS's code page in Europe** (850, 852, 866), while the game's data is in the one of Windows.
  Some of these names come out right by themselves (król): one right name doesn't prove that the others are.
- **A guess must not beat a proof.** Ten short Romanian texts fit Portuguese as well, but a file called `pădure` that
  the data names is in one code page only.
- **A backslash can be the half of a character, and a folder at the same time**: a Japanese game with English texts asks
  for 能力表 as `”\—Í•\`, and EasyRPG Player looks for `—Í•` in the folder `”`. Test names with 表, ソ, 能 and 十.
- **Turn back only numbers from `\200` up.** `\057` is `/`: a crafted archive could lead out of the folder that way.
- **The same bytes are a title in several languages.** The letter in the library's name (`RGSS104J.dll`) is no proof:
  most Chinese games for RPG Maker XP were made with the Japanese one. Everyday characters tell the languages apart,
  and better still the letters in the game's own texts.
- **Test with names in two languages, too**: Korean games keep the Japanese names of their music. Such a mix is no word
  list of any one language, and right Korean names were replaced by nonsense because of that.
- **Korean looks like everyday Chinese**: the same bytes, in texts and in garbled file names. Only a list of common
  syllables tells them apart, and does it very well: two names are enough.
- **Dots and quotes don't tell the language.** `……` and `「` have the same bytes in the Chinese and the Korean code page,
  and in Russian texts dashes and quotes aren't letters. Counting them made most Korean and Russian dialogues Chinese.
- **Test such rules with thousands of real words and sentences in every language**, also those that are fine as they
  are. macOS's own `.strings` files have them. Every rule that was made up while looking at ten examples was wrong
  somewhere else.

## Mac apps

- **Nothing may change inside a signed app.** Saves, logs and settings go elsewhere, or macOS refuses to start the app
  the next time.
- **Bundle identifiers must be ASCII.** With Japanese or Chinese letters in it, Metal's shader compiler fails while the
  game runs ("could not build module"), because its cache folder is named after the identifier.
- **The program in `Contents/MacOS` needs an ASCII name.** `codesign --deep` crashes (its stack overflows, exit code
  -10, the only message is "replacing existing signature") when it is called `ゲーム`, `é` or `한`: letters that macOS
  splits into a letter and a mark. The split form signs, but then Godot 3.6 crashes at its start. `AppBuilder` calls the
  program `Game` in such cases. The .app itself may have any name.
  Unity games were hit too: with a が, é or 한 in the title they failed at the very end. Tests with other Japanese titles
  had passed, and nobody had tried this one. A pitfall found in one engine is worth a look at the others.
- **Files from a CD are read-only, and Finder can lock files; a copy keeps both.** Then the app can't be signed again or
  deleted, and the game can't write to such a save. `macapp.clone` and `saves.py` unlock every copy (`paths.unlock`).
- **Apps need links.** macOS 26 can store them on exFAT and FAT disks, too: apps on such disks had a sound signature and
  passed the test start. `convert.py` tries it out before the long work instead of asking for the disk's format.
- **Run `xattr -cr` before `codesign`**, or Finder's notes make it fail with "resource fork, Finder information, or
  similar detritus not allowed".
- **`lipo`, `git`, `clang` and `python3` in `/usr/bin` are stubs** that open an installer when Apple's Command Line
  Tools are missing. Don't call them during a conversion; `macho.py` slices universal programs in Python.
- **`ditto`, `unzip` and `cp` pass macOS's download mark on** (`com.apple.quarantine`), and macOS may refuse to start such
  a copy. Conversions clear it before signing; whatever else starts a copied program has to do that itself.
- **`xattr -cr` follows links** and removes the notes of the files they lead to, which are the user's. Use `-crs`.
- **A link in the game's folder can make the app impossible to sign**, when it leads out of the app. A link that is to
  be copied itself is resolved first; one inside a folder that leads outside is reported before the long work.
- **"No space left" comes from many places and in many words**: `cp`, `codesign`, Python's `OSError`, a truncated zip.
  Catch it where it happens and say it once, plainly. Otherwise people read about a damaged download or a bad signature.
  `codesign` writes a program anew and only speaks of an "internal error in Code Signing subsystem" when there is no room
  for that: `macapp.sign` looks at the free space.

## Saves

- **All RPG Maker MV games write `file1.rpgsave`**, and most of their programs are called `Game.exe` or "Start Game". A
  save folder named after the program is shared by games that then overwrite each other's progress. Name it after the
  title.
- **A half copy looks like saves from another Mac.** Copy under a hidden name and rename at the end.
- **A link that leads nowhere blocks `mkdir`.** When saves are moved to another folder, create that folder together with
  the link, or the engine can't save.
- **People keep a game's Windows version in a folder with the game's name.** Choosing the folder above it for the saves
  must not make the two one. `saves.own_folder` looks before it adopts a folder.
- **Trying something out can reach the user's saves.** A check with the option `--saves` would have moved the real saves
  of a game into a temporary folder: the user had played it in the meantime. Such checks get a home folder of their own.
- **On a disk for Windows (exFAT) macOS deletes `._x` together with `x`.** `shutil.rmtree` lists both first and then fails
  with "No such file": moving saves to a folder that Finder had looked at didn't work.
- **On exFAT and FAT disks macOS 26 doesn't know its own names.** It lists `ガ`, `é` and `한` as split letters, but deletes
  (exFAT) or renames (FAT) a file only by the name as it was written: "No such file or directory". `shutil.rmtree` left
  whole folders behind, which filled the disk. Opening works with both. `folders._either` tries both; use `folders.remove`.
- **The later date doesn't show the better saves.** A game that was only opened on another Mac has the newest files, and a
  copy can have today's date. `saves._which` compares the contents with what this Mac left there itself.
- **Moving saves while the game is open loses progress**: it goes on writing into the old folder. Ask first whether it is
  open (`saves.refuse_when_open`), also when it is played without an app.
- **There must be no moment without the saves**, not even between two renames: a power cut can come there. On APFS
  `renamex_np` lets two folders change their names in one step.
- **Compare folders by what the disk calls them** (`paths.spot`): upper and lower case, `が` as one or two characters,
  and links all give several spellings for one place.
- **What a folder is called says nothing when it is a link.** A link named `Downloads` led into a game's folder, and saves
  were accepted there. Resolve it first (`os.path.realpath`), then look at names.
- **A folder `Saves` in a backup can be right or one too deep.** Many XP to VX Ace games keep their saves in one, others
  don't, and the names of the files are the same. Look at the present saves and the Windows game (`saves._within`,
  `saves._depth`); when they don't tell, say so. Refusing sent people to a folder with which the game had no saves.
- **A path on a disk that isn't connected gives "Permission denied"**, not "No such file": only macOS may make folders
  in `/Volumes`. People then look for a permission that is missing. `model.disk_gone` knows better.

## The test start

- **Small programs hold their messages back.** C's `stdout` is only written every 4 KB when it goes to a file or a pipe,
  and SIGTERM throws the rest away: a game that ran well looked as if it had never started. `boot.py` gives the game a
  pseudo-terminal, so every line comes at once (and removes the colour codes that some engines then add).
- **Chromium can't start its sandbox inside ours.** NW.js games get `--no-sandbox` in the test start, and only there.
- **The protection hides the folder a game was started from.** Then `getcwd` fails, and with it NW.js's scripts. The
  test start and the test mode launcher change into the isolated home folder first.
- **An app without Info.plist may still start from the command line.** A script that wrote no plist, because plistlib
  could not be imported, went unnoticed until the app was opened with `open`. Test through LaunchServices too (that
  shows the app: only with the user's word).
- **Windows and music in the middle of somebody's work.** Our tests did that at first. Now checks are silent, start
  without a window where the engine can, and the profile denies the window server and the sound services, so that a
  wrong option can't show or play anything (`docs/mac-app.md`).
- **The last lines of a program are lost when nobody holds its side of the pseudo-terminal.** macOS throws them away as
  soon as the program ends. `boot.Output` keeps it open until everything is read.
- **When an app crashes, macOS opens a window about it, and that stays**, also when a script started the app. Programs
  inherit the ports through which macOS learns of a crash; the test start gives them back (`boot.NO_CRASH_WINDOW`).
- **macOS shows a window about new programs, too**: "Verifying…", when the check at the first start takes longer than
  about two seconds. In one day of tests that happened dozens of times, mostly for a few milliseconds, but it can take
  the keyboard. Many starts at once and large apps make it likely. The log tells: `/usr/bin/log show --last 1h
  --predicate 'process == "CoreServicesUIAgent"'`, lines with `startProgressForInfo`.
- **Asking macOS which app is in front can make the asking program an app itself**, with an icon in the Dock. The old
  functions of the Process Manager do that (`GetFrontProcess`, `GetProcessForPID`). The script that watched over our
  quiet test starts had a Python icon there because of them, eleven times. `lsappinfo` is harmless. The log names
  every program that became an app: `/usr/bin/log show --last 1h --predicate 'process == "launchservicesd" AND
  eventMessage CONTAINS "CHECKIN"'`.
- **A stand-in for an engine agrees with you.** Tests with ordinary Ruby had passed, but in the real engine every game
  with a Japanese title that uses `%APPDATA%` stopped: texts from `ENV` have no encoding there. Ask the real engine once,
  too, whatever a stand-in answers.
- **A game may open another app** (its web page, a second program) through macOS, and that one runs without our
  protection. The profile denies `lsopen`.
- **A game doesn't hear a key at every moment.** When a script plays a game (docs/testing.md), a key that comes while a
  scene still opens is lost, and one that is held for some pictures counts twice. Wait for the scene, and take the key
  away after the game has looked once (`Input.update`).
- **Tests that pass may look at nothing.** Change one line of the code at a time, by a script, and see which changes no
  test notices (`docs/testing.md`, "Do the tests notice anything?"). It was about one in ten, in code with many tests.
- **A checker has to fail once, too.** Before believing that 16,000 pictures are the same, give it one that is wrong on
  purpose, and look whether the thing in question occurs in what it reads at all: one of the faults could only show in 1
  of 14 games. Inputs drawn by lot can be wrong themselves: a number that points outside of an array looked like a
  fault of the translation.
- **Output that was cut off misleads.** A traceback stood behind the 6,000 characters that a script of ours had kept,
  so a rare fault stayed unexplained for hours. Write all of it into a file, and errors as well.
- **A cancel can come between any two lines.** Between starting a program and noting its number it left a game running
  for good; during the clean-up it left folders behind; after the last step it reported "cancelled" for a finished app.
  See `boot.Output` and `cancel.py`.

## The Mac app (Swift)

The full list is in `docs/app.md`, "Pitfalls". Those that cost the most time:

- **`Process` passes arguments in decomposed Unicode (NFD)**: `ゲ` arrives as two characters. It is the same file for
  macOS but not the same text for Python. The converter compares paths as the disk spells them (`paths.spot`).
- **No `@State`, `#Preview`, `@Observable`**: they are macros whose plug-in only comes with Xcode, so the app wouldn't
  compile with Apple's Command Line Tools alone.
- **`UserDefaults.standard` ignores `$HOME`.** A test that uses it changes the user's real settings.
- **Read a process's stdout and stderr on threads of their own.** `FileHandle.bytes` makes one wait for the other.
- **What VoiceOver reads can be tested without a window**: a view's texts, its buttons, and pressing them (`Reading` in
  `app/tests/UISnapshots.swift`). A view only tells it while `accessibilityEnhancedUserInterface` is set on the
  `NSApplication`.
- **`NSApp.terminate` hangs in a block of the main queue or a main-actor `Task`** when the app has to wait before it
  quits. From a key, a click or `perform(_:with:afterDelay:)` it works, and tests have to call it like that, too.

## Texts and translations

- **A placeholder must not swallow the next sentence.** "{} moved there; the old copy is still in {}." also matched the
  sentence before it. `language.py` first tries every sentence by itself and allows more in a placeholder only when that
  gives nothing ("Dr. X is now a Mac app.").
- **Names look like the end of a sentence**: "~/3. Saves", "Dr. X". Where a name gets into a message, tell
  `language.remember`. (The first version also remembered the "." of a relative path. After that nothing was translated any
  more: every sentence has one.) The same for parentheses, "Quest (Demo)": a message can have its own.
- **A sentence that is joined with `+` counts as two texts** in `test_language.py`, and `translate` finds neither. Write
  one f-string, over several lines when it is long. (Whole sentences may be added one by one.)
- **Say each thing in one place: an event or the log.** The app's details and the command line show both, so warnings
  stood there twice. A tool that is started writes its events to its own log, too (`ECHO` in `engines/unity.py`).

## Python

- **Homebrew's python3 can be broken on this macOS.** 3.15.0 and 3.13.18 fail with `import plistlib`: their `pyexpat`
  wants `XML_SetAllocTrackerActivationThreshold`, which macOS's libexpat doesn't have. `python3.11` and
  `/usr/bin/python3` (3.9) work. Choose a Python by trying the imports, never by its version number (`python.py`).
- **Code must run on Python 3.9**: no `match`, no `X | Y` types at run time, no `zip(strict=)`.
- **`io.BufferedReader(raw)` closes `raw` when it is garbage-collected.** A temporary one closed our download stream.
- **`(?!\S*…)` at every word reads the rest of the line again and again.** A line of 40 KB in a damaged `Game.ini` took
  12 seconds. Give what looks ahead a limit (`\S{0,99}`).
- **A regular expression that begins with a fixed character is 5 to 40 times as fast** on big files as one that begins
  with a choice (`[34]`) or a look-behind: up to 3 GB instead of 70 MB per second. Find the fixed part first, then look
  around it.
- **`PYTHONDONTWRITEBYTECODE=1` for everything that runs from inside an app**: a `__pycache__` breaks its signature.
- **argparse forgets an optional value when an option comes before it**: with `nargs="?"`, the folder in `convert game
  --test off folder` is "unrecognized". `parse_intermixed_args` takes it, but crashes when the program's name has a `%`.
  `cli.typed` takes it from what `parse_known_args` leaves over.
- **A signal handler that raises can do so before any line**: between making a folder and noting that it was made, and at
  the first line of a `finally` or `except`, which then doesn't clean up. So: `cancel.later()` around the first kind, and
  `atexit` for whatever must not stay (a started game, a temporary folder). `fixtures.stopped(..., functions={...})`
  cancels before every line and shows what is left.
- **KeyboardInterrupt also comes in the middle of Python's own library.** Of 144 cancels at random lines of a process pool
  7 hung, got lost or came out as "cannot release un-acquired lock". Block the signal while the pool works
  (`signal.pthread_sigmask`), ask for it in between (`signal.sigpending`), and take every error after a cancel for the
  cancel. game-porter's `gameport/cancel.py` does that.
- **After Ctrl-C, `subprocess.run` gives a program a quarter of a second, then kills it.** What it has begun stays: up to
  1 GB of a half unpacked Mac player, and macOS's `pkgutil` went on writing. A program that has to clean up needs `Popen`,
  a SIGINT of its own, and time (`_run` in `engines/unity.py`).
- **A cancel after the end is too late.** The Unity bridge looked for what was left running when the app was finished. A
  cancel in that tenth of a second was reported as "cancelled", and the next conversion found the app in its way.
- **Test a cancel through the whole chain, not only in each part.** game-porter had passed 2,000 of them. Through this
  project's own command 6 of 132 went wrong, all in the bridge between the two.
- **The workers of a process pool outlive a parent that was killed**, and wait for work for ever. Each needs a thread that
  waits for the parent's end (`multiprocessing.parent_process().join()`).
- **Replacing a file takes two renames, and a cancel can come between them.** Then the old one is gone and the new one
  isn't there. Put both into one `try`, and on `BaseException` move the old one back if its place is empty.
- **`shutil.rmtree` loses against a program that still writes there.** Rename the folder first: whatever uses its old name
  fails from then on.
- **`shutil.rmtree(ignore_errors=True)` can raise an error all the same** (`FileNotFoundError`, Python 3.10 and 3.11)
  when several programs remove the same folder at that moment. In a thread that was to end a process, the process
  stayed. Seen in 2 of 3,300 tries.
- **In Python 3.10 `Path.rename` doesn't call `os.rename`.** A test that replaced the latter did nothing there. Run the
  tests on every Python that is supported, not only on the one at hand.

## macOS shell

- `xargs -I` cuts off at 255 bytes; use a helper script. macOS itself has no `timeout` (`perl -e 'alarm N; exec @ARGV'`)
  and no `cat -A`. In zsh an unmatched glob ends the command, and `log` is a command of zsh itself: `/usr/bin/log`.
- **A script's `&` makes a program ignore Ctrl-C (SIGINT), and everything that it starts.** Tests that cancel something
  waited for a minute and failed, but only when they were started that way. `tests/run.py` sets the signal back.
- **Don't chain a `cd` with commands that delete or change things.** When the `cd` (or an `rm` before it) fails, the rest
  runs in the wrong folder. Absolute paths and `set -e`.
- The sandbox profile needs real paths: `/tmp` and `/var` are links to `/private/...`.

## Game Porter import

- **"Damaged" needs proof.** An encrypted file looks just like a damaged one. A Unity file is called incomplete only when
  the game itself names it and it is missing, or when it ends before its own header or table says so. The size in the
  header alone proves nothing: tools that repack a game's files may leave the old one there.
- **A file in the game's folder needn't belong to the game.** An update with fewer scenes leaves the old ones there. The
  first version of the damage check refused such games for a file that nothing opens.
- **A number from a damaged file can be anything.** A loop that counts to it runs for minutes, a buffer of that size takes
  gigabytes. Compare it with what the file can hold first.
- **A shader that compiles can still draw nothing.** Metal took every program that was made for Unity 6's player, also in
  a game of 2021.3. But those programs wait for a function constant that an older player never sets, and Metal makes no
  pipeline from them. Compare with what Unity itself made for that player (docs/unity.md), not only with the compiler.
- **Equal Direct3D code isn't an equal program.** Unity stores such code once for all passes that use it, and game-porter
  wrote each pass's Metal program over that place. The last one won: an outline in the fill's color, a pass that takes the
  nearest pixel but smooths. Comparing with Unity's own shaders didn't show it, because none of them has such passes.
- **HLSLcc believes what it is told.** It crashes, or writes wrong code without a word, when a program writes into a
  texture or reads whole numbers from one and the description of the program doesn't say so. Unity leaves that
  description out, so game-porter has to find it in the Direct3D code: every such kind of texture needs a test.
- **A guess about Unity's format needs a game that Unity itself built for Windows and for the Mac.** Both have the same
  shaders, so what we make from the one must be what the other has. The first form of a new record looked right, passed
  its tests, and was wrong. Find the passes by name: their numbers differ (docs/unity.md).
- **Unity changes such things within a version.** 2021.3.9 and 2021.3.10 write shader objects differently, and the
  players of 2022.3.22 and 2022.3.45 want different headers. Read it from the files at hand, not from a table of versions.
- **Code for one Unity version that no test runs can be broken from the start.** The part for 2020.3 had a wrong name in
  it since game-porter's first release, so every such game stopped at its first shader. `test_shader_layouts` there makes
  up a shader in each of the four forms. No game is needed for that.
- **What makes something count as complete has to come last.** Unity's two Mac players of a version share a folder. The
  folder of the second was there while it was still being copied; after a cancel every conversion took it for whole and
  made apps with parts missing.
- **While the garbage collector has stopped a game's threads, nothing on its way may wait for one of them.** Not for our
  own locks, and not for malloc's either (`VirtualAlloc` used `calloc`). With six threads that take memory all the time,
  the runtime before got stuck in every run (`pehost_threads_test.c`).
- **macOS's usual mutex isn't fair.** A thread that takes it again and again can keep another one waiting for as long as
  it likes. Where somebody has to get it, use `PTHREAD_MUTEX_POLICY_FAIRSHARE_NP`.
- **A stopped thread can take a lock's only wake-up with it.** macOS wakes one of those that wait for a
  `pthread_mutex_t`. When pehost's garbage collector had stopped just that thread, nobody woke the others, the collector
  among them, and the game stood still for good. A lock that a thread needs to let others go on is tried again and again
  (`lock_threads` in `k32_thread.c`), never waited for.
- **A count that two locks guard isn't guarded.** pehost's threads gave up their own reference under one lock, their
  handles under another. When both happened at once, 7 to 9% of the threads' records leaked. The count is atomic now, and
  only two functions change it. The fix alone made the freeze above more frequent: test the whole after each step.
- **A Mach port's name goes a moment after the thread it was for.** `pthread_join` returns earlier. A test that counts
  them waits until the process has one thread (`proc_pidinfo`).
- **A cancel can leave a `cp` behind.** When Ctrl-C comes while Python starts it, Python doesn't know of it, and it goes
  on writing into the folder that is being removed. Remove until the folder is gone, and build where nobody looks.
- **A test waits until its stand-in runs** before it looks for what that writes. On a busy Mac a small program can take
  seconds to start. A `sleep` at the beginning of the stand-in shows such a mistake every time.
- **macOS doesn't permit a signal to the group of a process that has just ended** and wasn't waited for: that is a
  `PermissionError`, not a `ProcessLookupError`. A conversion failed with it when Unity ended just as it was stopped.
- **A tool that reads a game's files can run for ever.** With one in twenty randomly damaged AssetBundles HLSLcc did.
  Whatever is started needs a limit.
- **Unity looks into `data.unity3d` first, for each of its files.** The converter began with the loose ones. After a new,
  packed version of a game was unpacked over an old one, it asked for the wrong Unity, or switched a file to Metal that
  nobody opens. In what order an engine looks is a question for the engine's own code, not a guess.
- **The check and the conversion have to look for a thing in the same way.** The conversion found the Mac player that an
  earlier one had downloaded, the check only looked into Unity's Editor: from then on it ended with an error for every
  IL2CPP game of that Unity version. Try the check beside the conversion in every combination: what is on the Mac, what
  is set, what can be reached.
- **"Trying again" is a promise.** Say it only of an error that can pass. A 404 doesn't: say what else would do.
- `engines/unity` holds a **commit** of game-porter (`engines/unity.commit`). Uncommitted work there isn't included:
  commit it there, then run `scripts/update_unity.sh`.
- **After an import, run `tests/run.py unity`.** It names what is new for people: sentences of game-porter without a
  Chinese text, and warnings that only its log has. A sentence that nobody sees goes into `tests/unity-not-shown.txt`.
- **Test translations with the real texts.** Made-up reasons in a test hid that the real ones had no translation. Copy
  them from the source, or let the source say them.
- **A text that `translate` changed isn't always translated.** The placeholder of another one ("{} can't be converted.")
  can take in a whole sentence. So a test for missing translations looks for English that is left.
- **Never let a Mac thread wait in a signal handler.** That breaks off what it was waiting for in the kernel. CoreAudio's
  thread never recovers from it: the sound was gone until the game was restarted. Stop threads with `thread_suspend`.
- **Unity 6 has other names for the engine functions of objects**: `Camera::get_targetTexture_Injected(System.IntPtr)`
  instead of `Camera::get_targetTexture()`. What pehost wraps by name (`ph_..._icall`) needs both. With only one of them
  nothing happens in the other Unity versions, and nothing says so.
- **A pipe ends when the last program has closed it**, not when the one we started ends. Something that game-porter had
  left running kept the converter waiting for ever. `unity.convert` stops reading at the "done" event.

## Downloads

- `https://dl.nwjs.io/versions.json` is gone (404); the list is `https://nwjs.io/versions.json`.
- mkxp-z publishes no releases, and its automatic builds are deleted after 90 days: never point a download at them.
- **macOS's `unzip` stops at the first name like `主角.png`** ("disk full?") when the archive says that it comes from
  DOS: that is every archive of GitHub, and many from Windows. `ditto -x -k`, `tar -xf` and Python's `zipfile` don't.
- GitHub redirects release files to signed links that expire. Resolve the link again before each retry.
- **Go on with a broken download only when it is certain to be the same file**: its checksum is known, or the rest comes
  with the same ETag. And read `Content-Range`: not every server sends the part that was asked for.
- **Python doesn't always notice that a connection broke.** When the server has said how much it sends, `read(n)` just
  gives less. When the answer comes in chunks (GitHub's own archives), it raises `IncompleteRead`, which isn't an
  `OSError`.
- **`truncate(n)` doesn't move the position in the file.** Without a `seek(n)` the next write leaves zeros in between.
- **A Python from python.org has no certificates** until the user installs them. `remotezip._trusted` gives it macOS's
  own list. Never switch the check off.
