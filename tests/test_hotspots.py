import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import os
from pathlib import Path
import tempfile
import threading
import unittest

import hotspots


def spin(stop):
    while not stop.is_set():
        sum(range(500))


class HotspotsTest(unittest.TestCase):
    def test_names_the_busy_function_and_leaves_out_the_waiting_one(self):
        stop = threading.Event()
        threads = [threading.Thread(target=spin, args=(stop,), name="spinner"),
                   threading.Thread(target=stop.wait, name="waiter")]
        for t in threads:
            t.start()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "hotspots.txt")
            hotspots.sample(path, seconds=.4)
            text = Path(path).read_text()
        stop.set()
        for t in threads:
            t.join()
        work, threads_now = text.split("ALL THREADS")
        self.assertIn("test_hotspots.py:spin", work)
        self.assertNotIn("waiter", work)
        self.assertIn("-- waiter", threads_now)


if __name__ == "__main__":
    unittest.main()
