# SPDX-License-Identifier: GPL-3.0-or-later
"""AGENTS.md must describe the project as the plan builds it."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).parent


class TestAgentsMd(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    def test_headings_in_order(self):
        headings = [
            "# AGENTS.md — карта проекта",
            "## Что это",
            "## Карта файлов",
            "## Команды",
            "## Поток данных",
            "## Правила",
            "## Формат данных",
            "## Где смотреть дальше",
        ]
        positions = [self.text.find(h) for h in headings]
        self.assertNotIn(-1, positions, f"missing heading(s): {positions}")
        self.assertEqual(positions, sorted(positions))

    def test_file_map_lists_every_file(self):
        section = self.text.split("## Карта файлов", 1)[1].split("## Команды", 1)[0]
        for name in ["main.py", "tui.py", "node.py", "chain.py", "p2p.py",
                     "bootstrap.py", "identity.py", "db.py", "smartcontract.py",
                     "dvm.pyx", "dHeavyHash.py", "requirements.txt"]:
            self.assertIn(f"`{name}`", section, f"{name} missing from file map")

    def test_commands_block(self):
        section = self.text.split("## Команды", 1)[1].split("## Поток данных", 1)[0]
        for cmd in ["pip install -r requirements.txt",
                    "python setup.py build_ext --inplace",
                    'python -m unittest discover -s . -p "test_*.py" -v',
                    "python main.py",
                    "python main.py --headless --port 8080",
                    "python bootstrap.py --port 4001"]:
            self.assertIn(cmd, section, f"{cmd} missing from commands")

    def test_rules_block(self):
        section = self.text.split("## Правила", 1)[1].split("## Формат данных", 1)[0]
        self.assertIn("GPL-3.0-or-later", section)
        self.assertIn("ed25519", section)
        self.assertIn("meta:schema = 3", section)
        self.assertIn("Дедупликацию делает `chain.add_transaction`", section)
        self.assertIn("next_nonce", section)
        self.assertIn("miner(20)", self.text)
        self.assertIn("status(1)", self.text)
        self.assertIn("balance:<20>", self.text)


if __name__ == "__main__":
    unittest.main()
