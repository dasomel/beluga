#!/usr/bin/env python3
"""D-DBT-8: the dbt CI lock is the image lock plus DuckDB, so the two files must move together (offline)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI_ONLY = {"dbt-duckdb", "duckdb"}


def pins(path):
    """name -> (version, sorted hashes) for every requirement in a compiled lock."""
    found = {}
    for block in re.split(r"\n(?=[A-Za-z0-9])", (ROOT / path).read_text(encoding="utf-8")):
        match = re.match(r"([A-Za-z0-9._-]+)==([^\s\\]+)", block)
        if match:
            found[match[1]] = (match[2], sorted(re.findall(r"--hash=(sha256:[0-9a-f]{64})", block)))
    return found


class DbtLockParity(unittest.TestCase):
    def test_ci_lock_is_image_lock_plus_duckdb(self):
        image, ci = pins("images/dbt/requirements.txt"), pins("requirements-dbt-ci.txt")
        self.assertTrue(image)
        self.assertEqual([name for name, (_, hashes) in {**ci, **image}.items() if not hashes], [])
        self.assertEqual(set(ci) - set(image), CI_ONLY)
        self.assertEqual(set(image) - set(ci), set())
        self.assertEqual({name: ci[name] for name in image}, image)


if __name__ == "__main__":
    unittest.main()
