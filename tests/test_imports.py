"""库的边界：pcr_client / pcr_account 不能把 bot 框架拖进来。"""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class IsolationTests(unittest.TestCase):
    def test_core_packages_do_not_import_hoshino_or_nonebot(self):
        code = """
import sys
sys.path.insert(0, "lib")
import pcr_client
import pcr_account
assert "hoshino" not in sys.modules, "pcr_client/pcr_account 不应 import hoshino"
assert "nonebot" not in sys.modules, "pcr_client/pcr_account 不应 import nonebot"
print("ok")
"""
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
