#!/usr/bin/env python3
"""Entry point the native configuremachine scripts hand off to.

Run with `python3 -I`, so neither the environment nor user site-packages can
inject modules; this file adds only its own directory to the import path.
"""
import sys
from pathlib import Path

if sys.version_info < (3, 9):
    sys.stderr.write("MachineConfigs requires Python 3.9 or newer.\n")
    raise SystemExit(2)

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from runner.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
