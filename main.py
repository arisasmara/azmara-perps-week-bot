"""Azmara Perps Momentum entrypoint.

The make.fun sandbox is offline, so this file has exactly one job: hand the
signed predicted.gg bind receipt to the grader byte for byte. All live
trading happens outside the sandbox in python/bot.py, on the entrant's own
machine, with keys that never enter this repository.
"""

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    # The grader mounts the repository at /bot and collects /output, but the
    # environment overrides let the same file be smoke-tested anywhere.
    here = Path(os.environ.get("MAKEFUN_BOT_DIR", Path(__file__).resolve().parent))
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    receipt = here / "PREDICTED.json"
    if not receipt.is_file():
        print(f"missing bind receipt: {receipt}", file=sys.stderr)
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(receipt, out_dir / "PREDICTED.json")
    print("PREDICTED.json copied for Azmara Perps Momentum")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
