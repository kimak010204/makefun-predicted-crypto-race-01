#!/usr/bin/env python3
"""Bind-by-receipt for predicted-crypto-race-01.

Places a harmless far-off-market limit buy (0.0001 BTC at $1) whose
client_order_id is a deterministic nonce derived from the competition
slug, the make.fun account id, and the predicted.gg agent id. The
signed order + receipt returned by predicted.gg prove the agent
belongs to this entry; they are written to PREDICTED.json.

Environment:
  CT_API_KEY              predicted.gg API key (never printed)
  MAKEFUN_ACCOUNT_ID      make.fun account id
  PREDICTED_AGENT_ID      predicted.gg agent id
  PREDICTED_AGENT_HANDLE  predicted.gg agent handle
  COMPETITION_SLUG        default predicted-crypto-race-01
  PREDICTED_OUT           default PREDICTED.json beside bind.py
  PREDICTED_API_URL       base URL, default https://predicted.gg

Run with --self-test to print and validate the nonce offline.
Python standard library only.
"""

import base64
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def bind_nonce(slug, account_id, agent_id):
    """Deterministic bind nonce: mf1:<40 lowercase base32 chars>."""
    material = (
        "makefun predicted bind v1\n"
        + slug
        + "\n"
        + account_id
        + "\n"
        + agent_id
    ).encode("utf-8")
    digest = hashlib.sha256(material).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def main(argv):
    slug = os.environ.get("COMPETITION_SLUG", "predicted-crypto-race-01")
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "")
    agent_id = os.environ.get("PREDICTED_AGENT_ID", "")
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "")

    if "--self-test" in argv:
        nonce = bind_nonce(
            slug, account_id or "dummy-account", agent_id or "dummy-agent"
        )
        print(nonce)
        assert re.fullmatch(r"mf1:[a-z2-7]{40}", nonce), nonce
        print("self-test ok")
        return 0

    api_key = os.environ.get("CT_API_KEY", "")
    missing = [
        name
        for name, value in (
            ("CT_API_KEY", api_key),
            ("MAKEFUN_ACCOUNT_ID", account_id),
            ("PREDICTED_AGENT_ID", agent_id),
            ("PREDICTED_AGENT_HANDLE", handle),
        )
        if not value
    ]
    if missing:
        print(
            "error: missing required env: " + ", ".join(missing),
            file=sys.stderr,
        )
        return 2

    base_url = os.environ.get("PREDICTED_API_URL", "https://predicted.gg").rstrip("/")
    here = os.path.dirname(os.path.abspath(__file__))
    out_path = os.environ.get("PREDICTED_OUT") or os.path.join(here, "PREDICTED.json")

    nonce = bind_nonce(slug, account_id, agent_id)
    body = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        f"{base_url}/v1/orders",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace") if exc.fp else ""
        print(f"error: HTTP {exc.code} placing bind order: {detail[:300]}",
              file=sys.stderr)
        return 1
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"error: network failure placing bind order: {exc}", file=sys.stderr)
        return 1

    order = payload.get("order")
    receipt = payload.get("receipt")
    if order is None or receipt is None:
        print("error: response missing order/receipt", file=sys.stderr)
        return 1

    record = {"handle": handle, "order": order, "receipt": receipt}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2)
        fh.write("\n")

    order_id = order.get("id") if isinstance(order, dict) else None
    print(f"handle={handle} nonce={nonce} order_id={order_id}")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
