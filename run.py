"""Single-command entrypoint for Sentinel AI (unified backend + AI engine)."""

from __future__ import annotations

import sys

from sentinel.launcher import main

if __name__ == "__main__":
    sys.exit(main())
