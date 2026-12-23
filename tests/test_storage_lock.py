import tempfile
import threading
import unittest
from pathlib import Path

from jarvis_v2.storage_lock import InterProcessFileLock


class InterProcessFileLockTests(unittest.TestCase):
    def test_same_thread_can_nest_distinct_lock_instances_for_same_path(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "store.lock"
            first = InterProcessFileLock(path)
            second = InterProcessFileLock(path)
            with first.acquire():
                with second.acquire():
                    self.assertTrue(path.exists())

    def test_same_process_thread_wait_is_bounded_by_lock_timeout(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "store.lock"
            holder = InterProcessFileLock(path, timeout=1)
            contender = InterProcessFileLock(path, timeout=0.05)
            outcomes = []

            with holder.acquire():
                def acquire_from_other_thread():
                    try:
                        with contender.acquire():
                            outcomes.append("acquired")
                    except TimeoutError:
                        outcomes.append("timeout")

                worker = threading.Thread(target=acquire_from_other_thread)
                worker.start()
                worker.join(timeout=1)

                self.assertFalse(worker.is_alive(), "thread lock wait exceeded its timeout")
                self.assertEqual(outcomes, ["timeout"])

            with contender.acquire():
                self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
