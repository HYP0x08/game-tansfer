"""Start a converted app once, protected, and tell from its messages whether the game runs. Also the test mode: a folder
next to the app with a launcher that uses the same protection.

Protection: an isolated home folder (HOME, CFFIXED_USER_HOME) and a sandbox profile: no internet, no reading of the
user's files except the app and its test folder, no writing in the real home except in the test folder, and no access
at all to the game's real saves. A game is never test-started without it: if macOS refuses the profile, the check is
"unavailable". Only the process group that was started here is ever stopped.
"""
import os
import pty
import re
import shutil
import signal
import struct
import subprocess
import termios
import threading
import time
import zlib
from pathlib import Path

from . import macapp, saves
from .paths import expand, real_home

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
PROFILE = "protect-saves.sb"
STOP_GRACE = 5
NOT_TESTED = ["gameplay", "controls", "saving and loading", "later scenes", "sound", "videos"]
COLOURS = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")  # what programs send to a terminal for coloured text
OUR_MARK = re.compile(r"^\[game-transfer\] ((script )?error|message:) *")  # what our own scripts put before a message
# messages that suggest the protection got in the way, and not a fault of the app. Chromium names files in "sandbox/"
BLOCKED = re.compile(r"Operation not permitted|Permission denied|[Ss]andbox(?!/)|[Nn]etwork is unreachable|ERR_INTERNET|"
                     r"(Could not|Cannot|Couldn't|Unable to) (resolve|connect)|ERR_NAME_NOT_RESOLVED")


# ---- the protection ------------------------------------------------------------------------------------------------
def _quoted(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile_text(title, saves_folder):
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
; no writing in the real home, except in the test folder
(deny file-write* (subpath (param "REAL_HOME")))
(allow file-write* (subpath (param "TEST_DIR")))
; the game's real saves: no access at all
(deny file-read* file-write* (subpath (string-append (param "REAL_HOME") {_quoted("/" + saves_folder[2:])})))
"""


def sandboxed(profile, real, app, test_dir):
    return [SANDBOX_EXEC, "-D", f"REAL_HOME={real}", "-D", f"APP={app}", "-D", f"TEST_DIR={test_dir}", "-f",
            str(profile)]


def environment(home, spec):
    return dict({"HOME": str(home), "CFFIXED_USER_HOME": str(home), "__CFPREFERENCES_AVOID_DAEMON": "1"}, **spec.env)


def usable(profile, real, app, test_dir):
    """None when macOS applies the profile here (tried on /usr/bin/true), else the reason."""
    try:
        done = subprocess.run(sandboxed(profile, real, app, test_dir) + ["/usr/bin/true"], capture_output=True,
                              text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    return None if done.returncode == 0 else done.stderr.strip()[:600] or f"exit code {done.returncode}"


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
    (test_dir / PROFILE).write_text(profile_text(title, saves_folder), encoding="utf-8")
    env = " ".join(f'{key}="{value if value.startswith("$") else _in_quotes(value)}"'
                   for key, value in environment("$home", spec).items())
    argv = sandboxed(f"$here/{PROFILE}", "$real_home", "$app", "$here") + ["$exe"] + [_in_quotes(a) for a in spec.args]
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


class Output:
    """Starts a program and passes on what it writes, as it comes: write(bytes) is called from a thread. The program gets
    a (pseudo) terminal to write to. Into a file or a pipe most programs write only when 4 KB have come together, and
    what they still hold back is lost when they are stopped; to a terminal they send every line at once."""

    def __init__(self, write):
        self._write, self._thread = write, None

    def start(self, argv, **options):
        ours, theirs = pty.openpty()
        try:
            mode = termios.tcgetattr(theirs)
            mode[1] &= ~termios.OPOST  # no carriage returns
            termios.tcsetattr(theirs, termios.TCSANOW, mode)
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=theirs, stderr=subprocess.STDOUT,
                                    start_new_session=True, **options)
        except BaseException:
            os.close(ours)
            raise
        finally:
            os.close(theirs)  # the program has its own; when that is closed as well, the thread ends
        self._thread = threading.Thread(target=self._read, args=(ours,), daemon=True)
        self._thread.start()
        return proc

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

    def finish(self):
        """Wait until everything has arrived (after the program was stopped)."""
        if self._thread:
            self._thread.join(timeout=2)


def stop(proc, grace=STOP_GRACE):
    """Stop a program started here with start_new_session=True, and everything it started. A cancel that arrives
    meanwhile waits until that is done."""
    if proc is None:
        return
    main = threading.current_thread() is threading.main_thread()
    old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM}) if main else None
    try:
        for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                continue
            if not _group_alive(proc.pid):
                break
    finally:
        if main:
            signal.pthread_sigmask(signal.SIG_SETMASK, old)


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


def boot_test(app, test_dir, spec, saves_folder, progress=None):
    """Start the app protected until every marker was seen and it ran spec.watch more seconds, then stop it. Returns
    a record: state "passed", "failed" or "unavailable", a message, and what was seen. progress(message, fraction)."""
    progress = progress or (lambda message, fraction: None)
    app, test_dir, real = os.path.realpath(app), Path(os.path.realpath(test_dir)), str(real_home())
    profile = test_dir / PROFILE
    if not has_screen():
        return record("unavailable", "No one is logged in at this Mac's screen, so the game couldn't open its window.")
    refused = usable(profile, real, app, test_dir)
    if refused:
        return dict(record("unavailable", "macOS didn't allow a protected test start here, and the game is never "
                           "test-started without that protection."), detail=refused)
    folder = test_dir / "boot-test"
    home, console = folder / "home", folder / "console.txt"
    home.mkdir(parents=True)
    argv = sandboxed(profile, real, app, test_dir) + [str(macapp.program(app)), *spec.args]
    before = saves.marks(saves_folder)
    progress("Test-starting the game (a window opens for a few seconds)", 0)
    watcher, outcome, ready_at, proc = Watcher(spec), None, None, None
    started = time.monotonic()
    with open(console, "wb", buffering=0) as file:
        out = Output(file.write)
        try:
            proc = out.start(argv, env={**os.environ, **environment(home, spec)}, cwd=str(home))
            while outcome is None:
                time.sleep(0.25)
                watcher.read(_logs(console, home, spec))
                now = time.monotonic() - started
                if proc.poll() is not None:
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
            stop(proc)
            out.finish()
    seconds = time.monotonic() - started
    watcher.read(_logs(console, home, spec), final=True)
    watcher.close()
    written = [p.relative_to(home).as_posix() for p in saves.files(home)]
    inside = saves_folder[2:] + "/"
    out = dict(record(), seconds=round(seconds, 1), seen=watcher.seen, not_seen=watcher.missing(),
               errors=watcher.failed, blocked_hints=watcher.blocked, last_lines=watcher.last,
               exit_code=proc.returncode if outcome == "exited" else None, console=str(console),
               wrote=written[:40], wrote_total=len(written), saved=[p for p in written if p.startswith(inside)][:20],
               real_saves_changed=before != saves.marks(saves_folder))
    out["state"], out["message"] = verdict(outcome, out, seconds, spec)
    return out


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
def picture_test(app, test_dir, spec, progress=None):
    """Let the engine write a picture of what it draws (spec.picture) and check that there is something on it."""
    pic, folder = spec.picture, Path(os.path.realpath(test_dir)) / "boot-test"
    home = folder / "home"
    if pic.args is not None:  # a second, short start; otherwise the picture was made during the test start
        app, real = os.path.realpath(app), str(real_home())
        if progress:
            progress("Taking a picture of the game", 0)
        argv = sandboxed(folder.parent / PROFILE, real, app, folder.parent) + [str(macapp.program(app)), *pic.args]
        with open(folder / "picture.txt", "wb") as out:
            proc = subprocess.Popen(argv, env={**os.environ, **environment(home, spec), **pic.env}, cwd=str(home),
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            try:
                proc.wait(timeout=pic.timeout)
            except subprocess.TimeoutExpired:
                pass
            finally:
                stop(proc)
    made = sorted(home.glob(pic.files))
    if not made:
        return record("unavailable", "The game didn't write a picture of its screen.")
    kept = folder / "picture.png"
    shutil.copyfile(made[-1], kept)
    for path in made:  # a film's frames would take a lot of space; all were made just now, in the test folder
        path.unlink()
    colours = count_colours(kept.read_bytes())
    if colours is None:
        return dict(record("unavailable", "The picture of the game's screen can't be read."), picture=str(kept))
    state = "passed" if colours > 2 else "failed"
    message = "The game draws its first screen." if state == "passed" else "The game's first screen is empty."
    return dict(record(state, message), picture=str(kept), colours=colours)


def count_colours(png, rows=48, columns=64):
    """How many different colours a grid of points on an 8-bit PNG has, or None when it can't be read."""
    try:
        if png[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        width, height, depth, kind, _c, _f, interlace = struct.unpack_from(">IIBBBBB", png, 16)
        size = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[kind]
        if depth != 8 or interlace:
            return None
        at, data = 8, b""
        while at < len(png):
            length, name = struct.unpack_from(">I4s", png, at)
            data += png[at + 8:at + 8 + length] if name == b"IDAT" else b""
            at += 12 + length
        raw, row, stride, seen = zlib.decompress(data), bytearray(width * size), width * size, set()
        wanted = {height * i // rows for i in range(rows)}
        for y in range(height):
            start = y * (stride + 1)
            row = _unfilter(raw[start], bytearray(raw[start + 1:start + 1 + stride]), row, size)
            if y in wanted:
                for i in range(columns):
                    x = width * i // columns * size
                    seen.add(bytes(row[x:x + min(size, 3)]))
        return len(seen)
    except (KeyError, IndexError, struct.error, zlib.error):
        return None


def _unfilter(kind, line, above, size):
    if kind == 1:
        for i in range(size, len(line)):
            line[i] = (line[i] + line[i - size]) & 255
    elif kind == 2:
        line = bytearray((a + b) & 255 for a, b in zip(line, above))
    elif kind == 3:
        for i in range(len(line)):
            line[i] = (line[i] + ((line[i - size] if i >= size else 0) + above[i] >> 1)) & 255
    elif kind == 4:
        for i in range(len(line)):
            a, b, c = (line[i - size], above[i], above[i - size]) if i >= size else (0, above[i], 0)
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
    return line
