"""Stopping in an orderly way. Ctrl-C, the app's Cancel button (SIGTERM) and a closed Terminal window (SIGHUP) all raise
KeyboardInterrupt, so whatever was begun is tidied up."""
import signal
import threading
from contextlib import contextmanager

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def on_signals():
    """For the programs, once at their start."""
    for number in SIGNALS:
        if number != signal.SIGHUP or signal.getsignal(number) != signal.SIG_IGN:  # ignored: started with nohup
            signal.signal(number, _cancel)


def _cancel(_signum, _frame):
    no_more()  # a second one must not interrupt the clean-up
    raise KeyboardInterrupt


def no_more():
    """Everything is in place, or being cleaned up: a cancel that comes now would leave half of it, or be reported after
    the result was. (Nothing happens when the code is used as functions, without on_signals.)"""
    if threading.current_thread() is threading.main_thread():
        for number in SIGNALS:
            if signal.getsignal(number) is _cancel:
                signal.signal(number, signal.SIG_IGN)


@contextmanager
def later():
    """A cancel that arrives in here waits until the end of it."""
    came, old = [], {}
    if threading.current_thread() is threading.main_thread():
        old = {number: signal.getsignal(number) for number in SIGNALS}
        for number in [number for number in SIGNALS if callable(old[number])]:
            signal.signal(number, lambda *args: came.append(args))
    try:
        yield
    finally:
        for number, handler in old.items():
            if callable(handler):
                signal.signal(number, handler)
        if came:
            old[came[0][0]](*came[0])
