"""A cancel: Ctrl-C or the Mac app's Cancel button (SIGINT), or "kill" (SIGTERM). It is KeyboardInterrupt here.

Python raises that in the main thread between any two steps, also inside its own library. There it can leave a lock in
disorder, come out as another error or get lost, and between making a folder and noting it nobody would remove the
folder. So a cancel waits while something is done that mustn't be cut in two (later), and what it has turned into on its
way doesn't matter (asked)."""
import contextlib
import signal

SIGNALS = signal.SIGINT, signal.SIGTERM
_heard = False


def listen():
    for number in SIGNALS:
        signal.signal(number, _hear)


def _hear(_signum, _frame):
    global _heard
    _heard = True
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)  # a second one must not interrupt the clean-up
    raise KeyboardInterrupt


def asked():
    """True once there was a cancel, also while it waits."""
    return _heard or not signal.sigpending().isdisjoint(SIGNALS)


@contextlib.contextmanager
def later():
    """A cancel waits until the end of the block. Threads and processes that are started in it never hear of one."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
