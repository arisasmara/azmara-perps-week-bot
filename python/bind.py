"""Bind-by-receipt for Azmara Perps Momentum.

Places one far-below-touch resting BTC-USD limit buy whose client order
id is the deterministic make.fun nonce, then writes PREDICTED.json at the
repository root. The order sits at $1, so it never fills and adds no fill
to the record; its signed receipt is what links agent to entry.

Environment: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID,
PREDICTED_AGENT_HANDLE. Keys are read from the environment only.
"""

import base64
import hashlib
import json
import os
import urllib.request
from pathlib import Path

SLUG = "predicted-perps-week-01"


def nonce(account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode()).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def main() -> int:
    key = os.environ["CT_API_KEY"]
    handle = os.environ["PREDICTED_AGENT_HANDLE"]
    order_id = nonce(os.environ["MAKEFUN_ACCOUNT_ID"], os.environ["PREDICTED_AGENT_ID"])
    payload = {
        "client_order_id": order_id,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        "https://api.predicted.gg/v1/orders",
        data=json.dumps(payload).encode(),
        headers={
            "User-Agent": "azmara-perps-week-bot",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        accepted = json.loads(resp.read().decode())
    out = Path(__file__).resolve().parent.parent / "PREDICTED.json"
    out.write_text(
        json.dumps(
            {"handle": handle, "order": accepted["order"], "receipt": accepted["receipt"]},
            indent=2,
        )
        + "\n"
    )
    print(f"bind receipt for @{handle} written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
