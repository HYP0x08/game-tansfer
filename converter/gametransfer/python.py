"""Find a Python for the Unity backend, which needs a newer one than macOS has (3.10; 3.11 for IL2CPP games).

A Python is chosen by trying it, not by its version number: Homebrew builds newer than the running macOS exist whose
plistlib can't be loaded (agent.md, "Python")."""
import os
import subprocess
import sys
from functools import lru_cache

NAMES = ["python3", *[f"python3.{minor}" for minor in range(14, 9, -1)]]
FOLDERS = ("/opt/homebrew/bin", "/usr/local/bin", "/Library/Frameworks/Python.framework/Versions/Current/bin")
TRY = "import sys, plistlib, ssl, zlib, ctypes; print('%d.%d' % sys.version_info[:2])"


@lru_cache(maxsize=None)
def version(path):
    """(3, 11) when this Python works, else None."""
    if not os.access(path, os.X_OK):
        return None
    try:
        done = subprocess.run([path, "-I", "-c", TRY], capture_output=True, text=True, timeout=30)
        return tuple(int(n) for n in done.stdout.split(".")) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def find(*wanted):
    """The first Python that satisfies the first of the versions in `wanted` that any does, e.g. find((3, 11), (3, 10)).
    $GAMETRANSFER_UNITY_PYTHON comes first, then the running Python, then the usual places. None when there is none."""
    chosen = os.environ.get("GAMETRANSFER_UNITY_PYTHON")
    candidates = [chosen] if chosen else [sys.executable] + [f"{folder}/{name}" for folder in FOLDERS for name in NAMES]
    for minimum in wanted:
        for path in candidates:
            if path and (version(path) or (0,)) >= minimum:
                return path
    return None
