"""Run deterministic BAI theme tests in inherited CI without modifying its workflow."""
from pathlib import Path
import subprocess
import unittest


class ThemeTests(unittest.TestCase):
    def test_theme_contract_and_contrast(self):
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run(["node","--test","tests/test_bai_theme.mjs","tests/test_bai_product.mjs"],
                              cwd=root,capture_output=True,text=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
