"""Run all: python -m unittest discover -s tests -t ."""
import sys
from pathlib import Path

# Every test module imports unittest_sandbox (here) first, and then Simmer's modules (in server/).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
