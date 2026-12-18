#!/usr/bin/env python3
"""batchdl - background batch downloader with a terminal UI."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from batchdl.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
