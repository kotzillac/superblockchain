# SPDX-License-Identifier: GPL-3.0-or-later
import os
import tempfile
import unittest

import main


class TestCli(unittest.TestCase):
    def test_defaults(self):
        a = main.parse_args([])
        self.assertEqual(a.port, 8080)
        self.assertFalse(a.headless)
        self.assertFalse(a.mine)
        self.assertIsNone(a.data_dir)
        self.assertEqual(a.bootstrap, [])
        self.assertFalse(a.no_mdns)

    def test_flags(self):
        a = main.parse_args(["--headless", "--mine", "--port", "9000",
                             "--data-dir", "x", "--bootstrap",
                             "/ip4/1.2.3.4/tcp/1/p2p/X"])
        self.assertTrue(a.headless)
        self.assertTrue(a.mine)
        self.assertEqual(a.port, 9000)
        self.assertEqual(a.data_dir, "x")
        self.assertEqual(a.bootstrap, ["/ip4/1.2.3.4/tcp/1/p2p/X"])

    def test_data_dir_actually_configures_storage(self):
        # db.DB_PATH is computed at import time, so --data-dir must rewrite it,
        # otherwise every node writes into the same default directory.
        import db

        original = db.DB_PATH
        try:
            chosen = os.path.join(tempfile.mkdtemp(), "chain")
            resolved = main.configure_data_dir("9876")
            self.assertEqual(resolved, "9876")
            self.assertEqual(db.DB_PATH, "9876")
            self.assertEqual(os.environ["DOCHACOIN_DB_PATH"], "9876")
            resolved = main.configure_data_dir(chosen)
            self.assertEqual(db.DB_PATH, chosen)
            self.assertTrue(os.path.isdir(chosen))
        finally:
            db.DB_PATH = original


if __name__ == "__main__":
    unittest.main()
