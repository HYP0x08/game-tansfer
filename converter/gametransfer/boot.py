"""Start a converted app once, protected, and tell from its messages whether the game runs. Also the test mode: a folder
next to the app with a launcher that uses the same protection.

Protection: a home folder of its own (HOME, CFFIXED_USER_HOME) and a sandbox profile: no internet, no reading of the
user's files except the app, writing only in that home folder and in macOS's temporary folders, no starting of other
apps, and no access at all to the game's real saves. A game is never test-started without it: if macOS refuses the
profile, the check is "unavailable". Only the process group that was started here is ever stopped.

A test start plays no sound. Where the engine can do it, it shows no window either (BootSpec.quiet).
"""
import fcntl
import os
import pty
import re
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import macapp, saves
from .model import ToolError
from .paths import expand, real_home
from .pictures import count_colours

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
PROFILE = "protect-saves.sb"
STOP_GRACE = 5
CANCELS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # Ctrl-C, the app's Cancel button, a closed Terminal window
NOT_TESTED = ["gameplay", "controls", "saving and loading", "later scenes", "sound", "videos"]
COLOURS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")  # what programs send to a terminal for coloured text
OUR_MARK = re.compile(r"^\[game-transfer\] ((script )?error|message:) *")  # what our own scripts put before a message
# messages that suggest the protection got in the way, and not a fault of the app. Chromium names files in "sandbox/"
BLOCKED = re.compile(r"Operation not permitted|Permission denied|[Ss]andbox(?!/)|[Nn]etwork is unreachable|ERR_INTERNET|"
                     r"(Could not|Cannot|Couldn't|Unable to) (resolve|connect)|ERR_NAME_NOT_RESOLVED")


# ---- the protection ------------------------------------------------------------------------------------------------
def profile_text(title):
    """The sandbox profile. Paths come in as parameters, so the folder can be moved."""
    title = re.sub(r"[\r\n]+", " ", title)
    return f"""(version 1)
; Protection for test starts of {title} (made by Game Transfer). Later rules win.
(allow default)
; no internet
(deny network-outbound (remote ip "*:*"))
(deny network-bind (local ip "*:*"))
; no reading of files in the real home, except the app and its test folder (looking up names still works)
(deny file-read-data (subpath (param "REAL_HOME")))
(allow file-read-data (subpath (param "APP")) (subpath (param "TEST_DIR")))
; writing only in macOS's temporary folders and in the home folders for tests, never in the app
(deny file-write*)
(allow file-write* (subpath "/private/var/folders") (subpath "/private/var/tmp") (subpath "/private/tmp")
  (subpath "/dev"))
(deny file-write* (subpath (param "REAL_HOME")) (subpath (param "APP")) (subpath (param "TEST_DIR")))
(allow file-write* (subpath (string-append (param "TEST_DIR") "/home"))
  (subpath (string-append (param "TEST_DIR") "/boot-test/home")))
; no starting of other apps: they would run without this protection
(deny lsopen)
; the game's real saves, wherever they are kept: no access at all
(deny file-read* file-write* (subpath (param "SAVES")))
"""


# Added for the check. Whatever the game tries, macOS then has no way to play a sound for it ...
NO_SOUND = """; no sound
(deny mach-lookup (global-name "com.apple.audio.audiohald") (global-name "com.apple.audio.coreaudiod")
  (global-name "com.apple.audio.SystemSoundServer-OSX") (global-name "com.apple.audio.systemsoundserverd")
  (global-name-regex #"^com\\.apple\\.speech\\."))
"""
# ... or to show a window (for a quiet start that doesn't need the screen)
NO_SCREEN = """; no windows
(deny mach-lookup (global-name "com.apple.windowserver.active") (global-name "com.apple.windowserver"))
"""


# Added when the engine in the cache is started in place of the app's copy of it. ENGINE is the folder around its .app
ENGINE = """; the engine: only reading
(allow file-read-data (subpath (param "ENGINE")))
(deny file-write* (subpath (param "ENGINE")))
"""


# macOS learns of a crash through ports that every program inherits, and then opens a window about it, which stays. A test
# start reports a crash itself. So this runs first: it gives these ports back and becomes the program in its arguments.
NO_CRASH_WINDOW = """
import os, sys
try:
    import ctypes
    lib, crash, resource, corpse = ctypes.CDLL(None), 1 << 10, 1 << 11, 1 << 13
    lib.task_set_exception_ports(ctypes.c_uint.in_dll(lib, "mach_task_self_").value, crash | resource | corpse, 0, 1, 5)
except Exception:
    pass
os.execv(sys.argv[1], sys.argv[1:])
"""


def sandboxed(profile, real, app, test_dir, real_saves):
    out = [SANDBOX_EXEC]
    for name, path in (("REAL_HOME", real), ("APP", app), ("TEST_DIR", test_dir), ("SAVES", real_saves)):
        out += ["-D", f"{name}={path}"]
    return out + ["-f", str(profile)]


def environment(home, spec):
    return dict({"HOME": str(home), "CFFIXED_USER_HOME": str(home), "__CFPREFERENCES_AVOID_DAEMON": "1"}, **spec.env)


class Protected:
    """An app that can be started under the protection. The folder boot-test in the test folder is made for it."""

    def __init__(self, app, test_dir, spec, saves_folder, runtimes=None):
        self.app, self.test_dir, self.spec = Path(os.path.realpath(app)), Path(os.path.realpath(test_dir)), spec
        self.engine = Path(os.path.realpath(Path(runtimes) / spec.engine)) if spec.engine else self.app
        self.folder, self.saves_folder = self.test_dir / "boot-test", saves_folder
        self.home, self.profile = self.folder / "home", self.folder / "protection.sb"

    def __enter__(self):
        if not macapp.program(self.engine).is_file():  # someone emptied the cache during the conversion, for one
            raise ToolError(f"{macapp.program(self.engine)} isn't there.")
        shutil.rmtree(self.folder, ignore_errors=True)  # of an earlier start of this app
        self.home.mkdir(parents=True)
        self.profile.write_text((self.test_dir / PROFILE).read_text(encoding="utf-8") + NO_SOUND
                                + ("" if self.spec.screen else NO_SCREEN) + (ENGINE if self.spec.engine else ""),
                                encoding="utf-8")
        return self

    def __exit__(self, *_error):
        pass

    def _sandboxed(self):
        command = sandboxed(self.profile, real_home(), self.app, self.test_dir,
                            os.path.realpath(expand(self.saves_folder)))
        return [sys.executable, "-I", "-S", "-B", "-c", NO_CRASH_WINDOW, command[0], "-D", f"ENGINE={self.engine.parent}"] \
            + command[1:]

    def refused(self):
        """None when macOS applies the protection here (tried on /usr/bin/true), else the reason."""
        try:
            done = subprocess.run(self._sandboxed() + ["/usr/bin/true"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return str(exc)
        return None if done.returncode == 0 else done.stderr.strip()[:600] or f"exit code {done.returncode}"

    def start(self, out, args, env=()):
        """Start the game with this Output."""
        args = [arg.replace("{app}", str(self.app)) if self.spec.engine else arg for arg in args]
        out.start(self._sandboxed() + [str(macapp.program(self.engine)), *args, *self.spec.mute_args],
                  cwd=str(self.home),
                  env={**os.environ, **environment(self.home, self.spec), **self.spec.mute_env, **dict(env)})


def has_screen():
    """False when no one is logged in at the screen here (a remote login): a game couldn't open its window."""
    try:
        done = subprocess.run(["/bin/launchctl", "managername"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return done.returncode != 0 or done.stdout.strip() == "Aqua"


# ---- test mode -----------------------------------------------------------------------------------------------------
def _in_quotes(text):
    """Text for inside double quotes in zsh."""
    return re.sub(r'([\\"$`])', r"\\\1", text)


def write_test_mode(test_dir, app, title, spec, saves_folder):
    """Write the protection and a launcher into the new folder test_dir. Returns the launcher's path."""
    test_dir, app = Path(test_dir), Path(app)
    (test_dir / PROFILE).write_text(profile_text(title), encoding="utf-8")
    env = " ".join(f'{key}="{value if value.startswith("$") else _in_quotes(value)}"'
                   for key, value in environment("$home", spec).items())
    argv = sandboxed(f"$here/{PROFILE}", "$real_home", "$app", "$here", "$real_saves") + ["$exe"]
    argv += [_in_quotes(a) for a in spec.args]
    command = " ".join(f'"{a}"' for a in argv)
    name = app.stem
    launcher = test_dir / f"Play {name} in test mode.command"
    launcher.write_text(f"""#!/bin/zsh
# Play {name} in test mode: it can't read or change your saves, has no internet, can't read your files and can only
# write into this folder (home/). What it reports goes to logs/. Keep this folder next to {name}.app.
# Made by Game Transfer.
here=${{0:A:h}}
app="${{here:h}}/{_in_quotes(app.name)}"
exe="$app/Contents/MacOS/{_in_quotes(macapp.program(app).name)}"
if [[ ! -x "$exe" ]]; then
  print -r -- "{_in_quotes(app.name)} isn't next to this folder. Keep them in the same folder."
  exit 1
fi
real_home=${{HOME:A}}
real_saves="$real_home/{_in_quotes(saves_folder[2:])}"
real_saves=${{real_saves:A}}  # it may be a link to another disk
home="$here/home"
log="$here/logs/$(date +%Y%m%d-%H%M%S).log"
mkdir -p "$home" "$here/logs"
cd -- "$home" || exit 1  # the protection hides the folder this was started from, and some engines can't stand that
print -r -- "Playing in test mode: your saves are not touched. Log: $log"
{env} \\
  {command} > "$log" 2>&1
print -r -- "The game has closed (exit code $?). You can close this window."
""", encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


# ---- watching the game's messages ----------------------------------------------------------------------------------
class Watcher:
    """Reads what the game writes to its output and its logs while it runs."""

    def __init__(self, spec):
        self.markers = [(key, re.compile(regex), text) for key, regex, text in spec.markers]
        self.failures = [(re.compile(regex), text) for regex, text in spec.failures]
        self.seen, self.failed, self.blocked, self.last, self._open = {}, [], [], [], {}

    def read(self, paths, final=False):
        for path in paths:
            if path not in self._open:
                try:
                    self._open[path] = [open(path, "rb"), b""]
                except OSError:
                    continue
            entry = self._open[path]
            *lines, entry[1] = (entry[1] + entry[0].read()).split(b"\n")
            if final and entry[1]:
                lines, entry[1] = lines + [entry[1]], b""
            for line in lines:
                self._line(line.decode("utf-8", "replace").strip())

    def close(self):
        for file, _rest in self._open.values():
            file.close()

    def _line(self, line):
        line = COLOURS.sub("", line)
        for key, regex, _text in self.markers:
            if key not in self.seen and regex.search(line):
                self.seen[key] = line[:300]
        for regex, text in self.failures:
            if len(self.failed) < 20 and regex.search(line):
                self.failed.append({"meaning": text, "line": line[:500]})
        if BLOCKED.search(line) and len(self.blocked) < 10:
            self.blocked.append(line[:300])
        if line:
            self.last = (self.last + [line[:500]])[-15:]

    @property
    def complete(self):
        return all(key in self.seen for key, _regex, _text in self.markers)

    def missing(self):
        return [text for key, _regex, text in self.markers if key not in self.seen]


@contextmanager
def uncancelled():
    """A cancel (Ctrl-C and the like) that arrives in here waits until the end of it."""
    came, old = [], {}
    if threading.current_thread() is threading.main_thread():
        old = {number: signal.getsignal(number) for number in CANCELS}
        for number in [number for number in CANCELS if callable(old[number])]:
            signal.signal(number, lambda *args: came.append(args))
    try:
        yield
    finally:
        for number, handler in old.items():
            if callable(handler):
                signal.signal(number, handler)
        if came:
            old[came[0][0]](*came[0])


class Output:
    """Starts a program and passes on what it writes, as it comes: write(bytes) is called from a thread. The program gets
    a (pseudo) terminal to write to. Into a file or a pipe most programs write only when 4 KB have come together, and
    what they still hold back is lost when they are stopped; to a terminal they send every line at once."""

    def __init__(self, write):
        self.proc, self._write, self._thread, self._theirs = None, write, None, None

    def start(self, argv, **options):
        ours, self._theirs = pty.openpty()
        try:
            mode = termios.tcgetattr(self._theirs)
            mode[1] &= ~termios.OPOST  # no carriage returns
            termios.tcsetattr(self._theirs, termios.TCSANOW, mode)
            with uncancelled():  # or the program could go on without anyone knowing of it
                self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=self._theirs,
                                             stderr=subprocess.STDOUT, start_new_session=True, **options)
                self._thread = threading.Thread(target=self._read, args=(ours,), daemon=True)
                self._thread.start()
        except BaseException:
            if self.proc is None:
                os.close(ours)
                os.close(self._theirs)
            raise

    def _read(self, ours):
        try:
            while True:
                data = os.read(ours, 1 << 16)
                if not data:
                    break
                self._write(data)
        except (OSError, ValueError):  # the end of a terminal is an error on some systems
            pass
        finally:
            os.close(ours)

    def stop(self):
        """Stop the program (if it was started) and everything it started, and wait until all it wrote has arrived."""
        if self.proc is None or self._theirs is None:
            return
        with uncancelled():
            stop(self.proc)
            # When the last one closes the program's side, macOS throws away what wasn't read yet. So it was kept open here
            end = time.monotonic() + 2
            while time.monotonic() < end and \
                    struct.unpack("i", fcntl.ioctl(self._theirs, termios.TIOCOUTQ, bytes(4)))[0]:
                time.sleep(0.01)
            os.close(self._theirs)
            self._theirs = None
            self._thread.join(timeout=2)


def stop(proc, grace=STOP_GRACE):
    """Stop a program that was started with start_new_session=True, and everything it started."""
    for number, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, number)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            continue
        if not _group_alive(proc.pid):
            break


def _group_alive(group):
    for _ in range(10):
        try:
            os.killpg(group, 0)
        except (ProcessLookupError, PermissionError):
            return False
        time.sleep(0.1)
    return True


# ---- the test start ------------------------------------------------------------------------------------------------
def record(state=None, message=""):
    return {"state": state, "message": message, "not_tested": list(NOT_TESTED)}


def boot_test(place, progress=None):
    """Start the app protected until every marker was seen and it ran spec.watch more seconds, then stop it. place: the
    Protected. Returns a record: state "passed", "failed" or "unavailable", a message, and what was seen.
    progress(message, fraction)."""
    spec, home, progress = place.spec, place.home, progress or (lambda message, fraction: None)
    if spec.screen and not has_screen():
        return record("unavailable", "No one is logged in at this Mac's screen, so the game couldn't open its window.")
    refused = place.refused()
    if refused:
        return dict(record("unavailable", "macOS didn't allow a protected test start here, and the game is never "
                           "test-started without that protection."), detail=refused)
    console, before = place.folder / "console.txt", saves.marks(place.saves_folder)
    watcher, outcome, ready_at, started = Watcher(spec), None, None, time.monotonic()
    with open(console, "wb", buffering=0) as file:
        out = Output(file.write)
        try:
            place.start(out, spec.args)
            while outcome is None:
                time.sleep(0.25)
                watcher.read(_logs(console, home, spec))
                now = time.monotonic() - started
                if out.proc.poll() is not None:
                    outcome = "exited"
                elif watcher.failed:
                    outcome = "error"
                elif ready_at is None and watcher.complete:
                    ready_at = now
                    progress("The game has started; watching it for a few seconds", 0.5)
                elif ready_at is not None and now - ready_at >= spec.watch:
                    outcome = "running"
                elif ready_at is None and now >= spec.timeout:
                    outcome = "timeout"
                else:
                    progress(None, 0.5 * now / spec.timeout if ready_at is None else
                             0.5 + 0.5 * (now - ready_at) / spec.watch)
        finally:
            out.stop()
    seconds = time.monotonic() - started
    watcher.read(_logs(console, home, spec), final=True)
    watcher.close()
    written = [p.relative_to(home).as_posix() for p in saves.files(home)]
    own = place.saves_folder[2:] + "/"
    done = dict(record(), seconds=round(seconds, 1), seen=watcher.seen, not_seen=watcher.missing(),
                errors=watcher.failed, blocked_hints=watcher.blocked, last_lines=watcher.last,
                exit_code=out.proc.returncode if outcome == "exited" else None, console=str(console),
                wrote=written[:40], wrote_total=len(written), saved=[p for p in written if p.startswith(own)][:20],
                real_saves_changed=before != saves.marks(place.saves_folder))
    done["state"], done["message"] = verdict(outcome, done, seconds, spec)
    return done


def _logs(console, home, spec):
    return [console] + sorted(p for pattern in spec.log_files for p in home.glob(pattern) if p.is_file())


def verdict(outcome, rec, seconds, spec):
    """(state, message) from how the test start ended."""
    if outcome == "running" and not rec["errors"]:
        shown = [text for key, _regex, text in spec.markers if key in rec["seen"]]
        return "passed", (f"The game started{': ' + ', '.join(shown) if shown else ''}. It kept running for "
                          f"{spec.watch:.0f} more seconds in a protected test start.")
    if rec["errors"]:
        why = f"The game reported an error: {rec['errors'][0]['meaning']}."
        said = OUR_MARK.sub("", rec["errors"][0]["line"]).strip()
        if said:
            why += f" It says: \u201c{said if len(said) <= 200 else said[:199] + '…'}\u201d."
    elif outcome == "exited":
        why = f"The game closed by itself {seconds:.0f} seconds after it was started."
    else:
        why = f"The game didn't get ready within {spec.timeout:.0f} seconds."
        if rec["not_seen"]:
            why += f" Not seen: {', '.join(rec['not_seen'])}."
    if rec["blocked_hints"]:
        why += " The protection may be the cause: a test start has no internet and can't read your other files."
    return "failed", why


# ---- the picture check ---------------------------------------------------------------------------------------------
def picture_test(place, progress=None):
    """Let the engine write a picture of what it draws (spec.picture) and check that there is something on it."""
    pic, home, kept = place.spec.picture, place.home, place.folder / "picture.png"
    if pic.args is not None:  # a second, short start; otherwise the picture was made during the test start
        if progress:
            progress("Taking a picture of the game", 0)
        with open(place.folder / "picture.txt", "wb", buffering=0) as file:
            out = Output(file.write)
            try:
                place.start(out, pic.args, pic.env)
                out.proc.wait(timeout=pic.timeout)
            except subprocess.TimeoutExpired:
                pass
            finally:
                out.stop()
    made = sorted(home.glob(pic.files))
    if not made:
        return record("unavailable", "The game didn't write a picture of its screen.")
    shutil.copyfile(made[-1], kept)
    for path in made:  # a film's frames would take a lot of space; all were made just now, in the test folder
        path.unlink()
    colours = count_colours(kept.read_bytes())
    if colours is None:
        return dict(record("unavailable", "The picture of the game's screen can't be read."), picture=str(kept))
    state = "passed" if colours > 2 else "failed"
    message = "The game draws its first screen." if state == "passed" else "The game's first screen is empty."
    return dict(record(state, message), picture=str(kept), colours=colours)
