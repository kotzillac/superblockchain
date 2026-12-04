# SPDX-License-Identifier: GPL-3.0-or-later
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


if __name__ == "__main__":
    unittest.main()
