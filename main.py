"""Entry point kept for the .bat wrappers: `python main.py` (interactive) or with options,
see `python main.py --help`."""

import sys

from examtopics.cli import main

if __name__ == "__main__":
    sys.exit(main())
