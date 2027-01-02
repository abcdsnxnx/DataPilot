"""Start DataPilot from the Windows IDE or command line."""

import subprocess
import sys
from pathlib import Path


def main(*arguments: str) -> int:
    launcher = Path(__file__).with_suffix(".ps1")
    try:
        return subprocess.call(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(launcher),
                *arguments,
            ]
        )
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
