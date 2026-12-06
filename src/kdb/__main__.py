"""Allow running the CLI via `python -m kdb`."""

import sys

from kdb.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
