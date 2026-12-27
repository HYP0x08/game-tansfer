"""What a signal does, with this process as the converter."""
import contextlib
import os
import signal
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gameport import cancel


@contextlib.contextmanager
def listening():
    """Signals are heard as by a converter that was started on the command line."""
    before = {number: signal.getsignal(number) for number in cancel.SIGNALS}
    with mock.patch.object(cancel, "_heard", False):
        cancel.listen()
        try:
            yield
        finally:
            for number, handler in before.items():
                signal.signal(number, handler)


class Cancel(unittest.TestCase):
    def test_only_the_first_one_counts(self):
        for first, second in cancel.SIGNALS, cancel.SIGNALS[::-1]:
            with listening():
                self.assertFalse(cancel.asked())
                with self.assertRaises(KeyboardInterrupt):
                    os.kill(os.getpid(), first)
                    self.fail("it went on")
                for number in first, second:  # the clean-up isn't disturbed
                    os.kill(os.getpid(), number)
                self.assertTrue(cancel.asked())

    def test_one_that_waits(self):
        done = []
        for number in cancel.SIGNALS:
            with listening():
                with self.assertRaises(KeyboardInterrupt):
                    with cancel.later():
                        os.kill(os.getpid(), number)
                        done.append(cancel.asked())
                    self.fail("it went on")
                self.assertTrue(cancel.asked())
        self.assertEqual(done, [True, True])


if __name__ == "__main__":
    unittest.main()
