import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.build_space import check_space, inventory, preflight


class BuildSpace(unittest.TestCase):
    def test_aggregate_and_separate_volumes(self):
        requests = [("output", "out", 4), ("cache", "cache", 3), ("temporary", "tmp", 2)]
        for free, label in [((6, 9), "output"), ((8, 1), "temporary"), ((4, 0), "cache")]:
            with self.assertRaisesRegex(OSError, label):
                check_space(requests, lambda p: (p.name == "tmp", free[p.name == "tmp"]))
        groups = check_space(requests, lambda p: (p.name == "tmp", 7))
        self.assertEqual([g["required"] for g in groups], [7, 2])

    def test_no_write_on_shortage(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            saved = root / "old.zip"
            saved.write_bytes(b"original")
            with patch("scripts.build_space.shutil.disk_usage", return_value=type("Usage", (), {"free": 0})):
                with self.assertRaises(OSError):
                    preflight(root / "new", [(None, 150)], public=True)
            self.assertEqual(list(root.iterdir()), [saved])
            self.assertEqual(saved.read_bytes(), b"original")

    def test_inventory_keeps_unknown_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp)
            for folder in (".cache", "release-2.6.0/Core/build", "release-2.6.0/assets",
                           "release-2.6.0/Core/Toolbox-Portable-2.6.0-x64", "misc"):
                path = dist / folder
                path.mkdir(parents=True)
                (path / "test").write_bytes(b"hello")
            os.link(dist / "misc/test", dist / "misc/linked")
            before = sorted(dist.rglob("*"))
            entries = list(inventory([dist, dist / "."]))
            self.assertEqual(sum(e["bytes"] for e in entries), 25)
            self.assertEqual(len(entries), 5)
            self.assertEqual(before, sorted(dist.rglob("*")))


def mutate_history(path, worker):
    from toolbox.storage import HistoryStore
    store = HistoryStore(path)
    for index in range(20):
        store.append({"id": f"{worker}-{index}"})
        if index % 2 and not store.delete(f"{worker}-{index-1}"):
            raise AssertionError("lost update")


class HistoryConcurrency(unittest.TestCase):
    def test_mixed_writers(self):
        from concurrent.futures import ProcessPoolExecutor
        from toolbox.storage import HistoryStore

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.json"
            store = HistoryStore(path)
            store.append({"id": "keep"})
            with ProcessPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(mutate_history, path, i) for i in range(4)]
                for future in futures:
                    future.result(timeout=35)
            result = store.list(100)
            self.assertEqual(result["total"], 41)
            self.assertEqual({row["id"] for row in result["items"]},
                             {"keep"} | {f"{i}-{j}" for i in range(4) for j in range(1,20,2)})
