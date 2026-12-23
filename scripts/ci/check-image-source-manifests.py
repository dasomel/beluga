#!/usr/bin/env python3
"""#777: offline gate for the licence texts and source manifests of the Beluga images (make validate)."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import image_source_manifests as lib  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    try:
        counts = lib.check_repository(parser.parse_args().root)
    except (lib.ManifestError, OSError, UnicodeDecodeError) as error:
        print(f"image source manifests FAIL: {error}", file=sys.stderr)
        return 1
    print("image source manifests OK: " + ", ".join(f"{v} {k}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
