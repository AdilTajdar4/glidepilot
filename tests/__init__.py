"""Makes ``python3 -m unittest`` work in a fresh clone. An installed copy takes priority."""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent / "src"))
