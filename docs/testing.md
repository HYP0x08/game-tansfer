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

The Unity backend has its own suite: `cd engines/unity && PYTHONPATH=converter python3.11 -m unittest discover -s
converter/tests` (several minutes; run modules side by side). `test_preflight` has one assertion that is out of date
upstream ("steam or fmod" vs. "steam, fmod or unity_player"). `test_cancel_...` and `test_no_scene` can fail when many
modules run at once; they pass alone. `test_lifted_instructions_...` fails when `tools/il2cpp/venv` was made with a
broken Python (agent.md, "Python").

## Before saying that a kind of game works

1. Convert a real game of that engine and version and read its report.
2. The test start passed, and the picture (`<Name>-test-mode/boot-test/picture.png`; Godot makes one only with
   `--test window`) shows the title screen.
3. Someone opens the app normally (Finder or `open`), plays into the game, saves, quits, loads. That shows windows and
   plays sound: it is the user's part, or needs their word.
4. Only then does README.md list it as "supported". Until then it is "experimental", whatever the tests say.

Never put a game's files, pictures or scripts into the repository, not even as a test fixture.
