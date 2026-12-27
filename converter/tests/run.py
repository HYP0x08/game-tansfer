"""Run the tests, several at a time: python3 converter/tests/run.py [words of test names ...]

Every test class runs in a process of its own (some start programs and wait for them). No test may show a window or
play a sound: $GAMETRANSFER_TEST is "quiet" for all of them. They compare the English texts, whatever language the
Mac has. Exit code 0: all passed."""
import os
import re
import signal
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
AT_ONCE = max(2, min(4, (os.cpu_count() or 2) // 2))


def names(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from names(item)
        else:
            yield item.id()


def run(tests):
    started = time.monotonic()
    env = dict(os.environ, PYTHONPATH=f"{HERE.parent}:{HERE}", PYTHONDONTWRITEBYTECODE="1", GAMETRANSFER_TEST="quiet",
               GAMETRANSFER_LANG="en")
    for name in ("GAMETRANSFER_TEST_RUNTIMES", "GAMETRANSFER_TEST_GODOT_GAME"):
        if env.get(name):  # the tests run in another folder than this program
            env[name] = os.path.abspath(env[name])
    done = subprocess.run([sys.executable, "-m", "unittest", "-v", *tests], cwd=HERE, capture_output=True, text=True,
                          errors="replace", env=env)
    return tests, done, time.monotonic() - started


def main():
    # A script's "&" makes a program ignore Ctrl-C, and everything that it starts. Then no test could cancel anything.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    sys.path[:0] = [str(HERE.parent), str(HERE)]
    sys.dont_write_bytecode = True
    wanted, groups = sys.argv[1:], {}
    for name in names(unittest.defaultTestLoader.discover(str(HERE))):
        if not wanted or any(word.lower() in name.lower() for word in wanted):
            key = name if "PipelineTests" in name else name.rsplit(".", 1)[0]  # the slow ones one by one
            groups.setdefault(key, []).append(name)
    failed, count, started = 0, 0, time.monotonic()
    with ThreadPoolExecutor(AT_ONCE) as pool:
        for tests, done, seconds in pool.map(run, sorted(groups.values(), key=len)):
            count += len(tests)
            if done.returncode:
                failed += 1
                print(f"FAILED {tests[0] if len(tests) == 1 else tests[0].rsplit('.', 1)[0]}\n{done.stderr[-6000:]}\n")
            elif "skipped=" in done.stderr:
                why = sorted(set(re.findall(r"skipped ['\"](.*)['\"]$", done.stderr, re.M)))
                print(f"skipped some of {tests[0].rsplit('.', 1)[0]}: {'; '.join(why)}")
    seconds = time.monotonic() - started
    print(f"{count} tests in {seconds:.0f} s:", f"{failed} groups FAILED" if failed else "all passed")
    return 1 if failed or not count else 0


if __name__ == "__main__":
    sys.exit(main())
