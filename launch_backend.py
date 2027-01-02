"""Start only the DataPilot Gateway from a Windows IDE."""

import sys

from start_datapilot import main


if __name__ == "__main__":
    raise SystemExit(main("-BackendOnly", *sys.argv[1:]))
