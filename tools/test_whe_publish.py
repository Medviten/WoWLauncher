"""python -I -m unittest discover tools"""
import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import whe_publish


def entry(path, size):
    return {"path": path, "size": size}


class PlanBundles(unittest.TestCase):
    def test_flat_folder_too_big_for_one_bundle_is_chunked(self):
        entries = {f"Data/Pack/{i:03}.bin": entry(f"Data/Pack/{i:03}.bin", 60 * 2**20) for i in range(20)}
        entries["Data/Pack/base.MPQ"] = entry("Data/Pack/base.MPQ", 10)
        config = {"bundleRoots": ["Data/Pack"], "bundleMaxMB": 150, "bundleMinFiles": 2, "ifMissing": ["base.MPQ"]}
        plans = whe_publish.plan_bundles(entries, config)
        self.assertEqual([len(members) for _, members in plans], [2] * 10)
        bundled = [e["path"] for _, members in plans for e in members]
        self.assertEqual(bundled, sorted(p for p in entries if not p.endswith(".MPQ")))

    def test_small_folder_stays_one_bundle(self):
        entries = {f"Data/Pack/{i}.bin": entry(f"Data/Pack/{i}.bin", 1) for i in range(3)}
        config = {"bundleRoots": ["Data/Pack"], "bundleMinFiles": 2}
        self.assertEqual(whe_publish.plan_bundles(entries, config), [("Data/Pack", None)])


if __name__ == "__main__":
    unittest.main()
