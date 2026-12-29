# Testing

```sh
python3 converter/tests/run.py            # all converter tests, several at a time
python3 converter/tests/run.py saves mv   # only tests with one of these words in their name
zsh app/tests/run_tests.sh                # the Mac app
```

**No test may show a window or play a sound.** People work on the Mac where the tests run. `tests/run.py` sets
`GAMETRANSFER_TEST=quiet` for everything; do the same when you convert something by hand to try it
(`GAMETRANSFER_TEST=quiet ./game-transfer convert ...`, or `--test quiet`). Never start a converted app, its test mode
or `play` just to look. What can't be checked quietly is reported as "not tested", and the user decides.

**Start few new programs.** macOS checks each one at its first start, and shows a window ("Verifying…") when that takes
longer than about two seconds: for a large app, on a slow network, or when many start at once. So a stand-in for an
engine is a shell script that the test gives to `/bin/sh` (`scripts_through_sh` in `test_pipeline.py`), and real
engines are started one at a time.

**Never try out `--saves` or `saves --move-to` with a real game**: they work on the real save folder, and somebody may
have played. Give the command a home folder of its own: `HOME=<folder> CFFIXED_USER_HOME=<folder>`.

They need no internet and no game: every game file is made up in the test (`tests/fixtures.py` builds Windows programs
with sections, icons and version texts). `test_pipeline.py` really signs an app and starts it under the protection,
with a shell script as the "engine". `test_command_line.py` starts the launcher as people do, with a home folder of its
own.

**Run them with `/usr/bin/python3` (3.9) before finishing**: that is the oldest Python we support, and the one a Mac with
only Apple's Command Line Tools has.

**A test that can't fail proves nothing.** After writing one, break the code on purpose and see it fail. (When a script
does that with many breaks, let it run the tests without one first. Tests that fail anyway "notice" everything.)

Tests that need a real runtime or a real game are skipped unless the environment names one:

| Variable | What it is |
|---|---|
| `GAMETRANSFER_TEST_RUNTIMES` | a runtimes cache (normally `tools/runtimes`): tests that start the real engines |
| `GAMETRANSFER_TEST_GODOT_GAME` | a Windows Godot game, e.g. `Natsumajo.exe` |
| `GAMETRANSFER_TEST_DISK` | a folder on a disk with another format: `test_saves` keeps the chosen saves there. Make small disk images (`hdiutil create -size 64m -fs ExFAT -volname x x.dmg`, `hdiutil attach -nobrowse -mountpoint ...`): exFAT, FAT32, HFS+ and APFS differ in how they list names and in what they can do in one step |

**Where the tests run is part of the test.** Now and then set `TMPDIR` to a folder whose name has characters that can't be
seen, such as U+200C and U+200D (`بازی‌ها 👩‍💻`). On 2026-12-28 that showed that no game for RPG Maker XP, VX and VX Ace
started from such a folder. The tests with the real engines pass there now. `ScriptTests` doesn't: it uses macOS's own
Ruby, which still loses these characters.

The Unity backend has its own suite: `cd engines/unity && PYTHONPATH=converter python3.11 -m unittest discover -s
converter/tests` (several minutes; six modules side by side take less than one). All of it passes, except
`test_lifted_instructions_...` when `tools/il2cpp/venv` was made with a broken Python (agent.md, "Python").
`test_convert` there makes whole apps of made-up games, with `/usr/bin/true` as Unity's player, and starts none.

## Playing a real game without a window

A test start only shows that a game begins. On 2026-12-27 scripts of ours played two real games further, still without
a window and without sound: they saved, quit, started again and loaded. The scripts aren't in the repository, but the
way is short:

- **One more script in front of the game's own**, only in the test's copy. It presses keys by answering what the game
  asks (RPG Maker XP, VX, VX Ace: `Input.trigger?`, `repeat?`, `press?`, `dir4`, once more round in every
  `Graphics.update`; MV, MZ: a plugin that sends `keydown` and `keyup`). After each step it waits for the scene or the
  message that has to come, and writes place, gold, steps and switches into the log.
- **The protection of the test start stays.** `boot.boot_test` is replaced by a function that starts the converted app
  once for each session, all in the same made-up home folder. For `play`, see `EngineTests.unseen`.
- **What is compared**: the game's state before saving and after loading in a new start; the files in the save folder;
  the signature of the app afterwards; the messages of the engine and of our scripts.
- **The game's own mistakes are no fault of ours.** Look into its script before changing the converter: on Windows it
  would stop there, too.
- **Every session has to say that it got to its end.** A tour of all scenes ran out of time before the last one, three
  times, and looked fine: everything was the same as the time before. `Graphics.frame_rate = 600` makes RPG Maker XP, VX
  and VX Ace play several times as fast.

This needs no user, but it is no substitute for one: nobody sees the window, hears the music or feels how it plays.

## Do the tests notice anything?

Tests that pass may look at nothing. For the Ruby files of RPG Maker XP, VX and VX Ace that was tried on 2026-12-28: a
script took a copy of the converter, changed one line of the code, ran the tests that belong to it, put the line back
and took the next one. It left lines out, turned `&&` into `||`, made conditions always or never true, dropped one half
of them. About one change in ten went unnoticed at first. Each of those means one of three things: a test is missing
(the most, and two real faults came up while writing them); the line does nothing and can go; or it only saves time or
guards against something that nobody can show, and then a comment should say so.

- Run the tests without a change first, or tests that fail anyway "notice" everything.
- A change can make an endless loop: give the tests a time limit, and count that as noticed.
- Two of these scripts at a time need a copy each.

## Asking an old Ruby

What a script for RPG Maker XP or VX did on Windows, only Ruby 1.8.1 can say, and for VX Ace 1.9.2. Both can still be
built with Xcode's compiler, also on an Apple chip, in a minute. (`miniruby` is Ruby without its extensions, so without
Zlib, and without RGSS. `powerpc` only makes the old `configure` believe in a system that it knows.)

| | Source, below `https://cache.ruby-lang.org/pub/ruby/` | SHA-256 |
|---|---|---|
| 1.8.1 | `1.8/ruby-1.8.1.tar.gz` | `d0f1e19fc7a14233ed0e1335867f7a7ddb18b85ab4c58795c5fc5a562710de4e` |
| 1.9.2 | `1.9/ruby-1.9.2-p290.tar.gz` | `1cc817575c4944d3d78959024320ed1d5b7c2b4931a855772dacad7c3f6ebd7e` |

```sh
export CC=clang CFLAGS="-O0 -std=gnu89 -w -fcommon -fno-strict-aliasing -Wno-implicit-function-declaration \
  -Wno-implicit-int -Wno-int-conversion -Wno-incompatible-pointer-types -Wno-incompatible-function-pointer-types \
  -Wno-return-type"
./configure --build=powerpc-apple-darwin8 && make miniruby
./miniruby -Ku script.rb    # -Ku: texts are UTF-8, as in RGSS
```

Ways to compare, from simple to thorough. All were needed: each found something that the ones before hadn't.

1. **The checks of our own tests**: `CHECKS` in `test_rpgmaker_rgss_oldruby.py` says what the Ruby of the time gave. Run
   them there, with a few lines that stand in for RGSS.
2. **Programs made up by lot** from the forms that matter, run by the old Ruby and, after our changes, by the engine.
   Let every function write down what it was called with, and compare these lists, not only the results. A rule for
   something rare needs a lot of its own: programs with a little of everything hardly ever come across it.
3. **Published scripts**, which can't be run without their game: the syntax tree that the old Ruby makes of a script,
   against the one that today's makes of the changed script. 1.8.1 can't print its tree: that took a small addition in C.
4. **Every function of Ruby's own classes**, called with a few dozen values each.

The old Rubys have faults of their own. 1.9.2 crashes now and then after some hundred programs, and `"".upto("b")` never
ends in 1.8.1: run such lists in parts, with a time limit.

## Before saying that a kind of game works

1. Convert a real game of that engine and version and read its report.
2. The test start passed, and the picture (`<Name>-test-mode/boot-test/picture.png`; Godot makes one only with
   `--test window`) shows the title screen.
3. Someone opens the app normally (Finder or `open`), plays into the game, saves, quits, loads. That shows windows and
   plays sound: it is the user's part, or needs their word.
4. Only then does README.md list it as "supported". Until then it is "experimental", whatever the tests say.

Never put a game's files, pictures or scripts into the repository, not even as a test fixture.
