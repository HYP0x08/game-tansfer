"""Stand-in for the converter, for testing the Mac app without converting or starting anything.

It speaks the protocol of docs/app-protocol.md. Each command is told by an environment variable what to do; the modes
are listed in preflight.py, convert.py, run.py and saves.py. Works with Python 3.9.

Everything it is asked goes into $GAMETRANSFER_STUB_DIR, a folder that has to exist (without it nothing is recorded):
  calls.jsonl   one line per command: module, arguments, working folder, Python version, the environment the app sets
  saves.json    where the stub's game keeps its saves, so that preflight, run, convert and saves tell the same story
"""
