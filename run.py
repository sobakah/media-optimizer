#!/usr/bin/env python3
"""Standalone launcher so a repository checkout stays runnable as ./run.py.

The actual code lives in the sibling package directory ``media_optimizer/``.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

try:
    from media_optimizer.cli import main
except ModuleNotFoundError as exc:
    if exc.name != "media_optimizer":
        raise
    print(f"media-optimizer: the folder 'media_optimizer' is missing beside {Path(__file__).name} in {HERE}.\n"
          "Download or clone the whole repository, not single files.", file=sys.stderr)
    sys.exit(2)

if __name__ == "__main__":
    sys.exit(main())
