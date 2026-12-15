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


MPQ_BUILD = Path(r"D:/GitHub/WHE-256-bit/tools/models/mpq_build.py")


@unittest.skipUnless(MPQ_BUILD.is_file(), "needs WHE-256-bit's mpq_build.py")
class PackFolders(unittest.TestCase):
    def test_folder_becomes_one_archive_and_is_reused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            client, stage = Path(temp) / "client", Path(temp) / "stage"
            folder = client / "Data" / "patch-T.MPQ" / "World"
            folder.mkdir(parents=True)
            (folder / "a.adt").write_bytes(b"abc" * 5000)
            (folder / "Thumbs.db").write_bytes(b"junk")
            stage.mkdir()
            config = {"packed": ["Data/patch-T.MPQ"], "folders": [], "mpqBuild": str(MPQ_BUILD), "exclude": ["Thumbs.db"]}

            def run():
                selected = whe_publish.select_files(client, config)
                entries = whe_publish.hash_files(selected, stage / "hash-cache.json")
                urls = whe_publish.pack_folders(client, config, entries, selected, stage, False)
                return entries, urls

            entries, urls = run()
            self.assertEqual(list(entries), ["Data/patch-T.MPQ"])
            archive = stage / urls["Data/patch-T.MPQ"]
            self.assertTrue(archive.is_file())
            built = archive.stat().st_mtime_ns
            entries_again, urls_again = run()
            self.assertEqual(urls_again, urls)
            self.assertEqual(archive.stat().st_mtime_ns, built)
            self.assertEqual(entries_again, entries)


if __name__ == "__main__":
    unittest.main()
