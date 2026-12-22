#!/usr/bin/env python3
"""Quiet Harbor Crypto — volatility-capped trend basket with profit lock.

Live paper-trading bot for predicted.gg (crypto race, 24h window).
Long-only spot BTC/ETH/SOL, small gross exposure, profit lock and
loss guards tuned for MPPM gamma=10 scoring, which punishes variance
heavily: the goal is a small, steady positive drift, never a blow-up.

Environment:
  CT_API_KEY       predicted.gg API key (required unless DRY_RUN=1)
  RACE_COMMIT8     8-hex git commit prefix used to tag every order
                   client_order_id as mf1.<commit8>.<n> (required live)
  PREDICTED_API_URL  base URL, default https://predicted.gg
  STATE_FILE       state JSON path, default bot-state.json beside bot.py
  LOG_FILE         optional log file (also prints to stdout)
  DRY_RUN=1        fetch prices, print the plan, place nothing
  ONCE=1           run a single tick and exit
  POLL_SEC         seconds between ticks, default 90
  DEADLINE_UTC     race deadline, default 2026-12-23T12:00:00Z

Python standard library only.
"""

import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

BASE_URL = os.environ.get("PREDICTED_API_URL", "https://predicted.gg").rstrip("/")
KRAKEN_URL = "https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60"

# predicted.gg symbol -> Kraken pair
UNIVERSE = {
    "BTC-USD": "XBTUSD",
    "ETH-USD": "ETHUSD",
    "SOL-USD": "SOLUSD",
}

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

PER_ASSET_CAP = 0.06        # max 6% of equity per asset
GROSS_CAP = 0.14            # max 14% gross exposure
FALLBACK_GROSS = 0.025      # 2.5% split equally when no positive signal
MIN_ORDER_NOTIONAL = 150.0  # dollars
DUST_NOTIONAL = 80.0        # skip gaps below this
TRANCHE_FRACTION = 1.0 / 4.0
LOCK_EARLY = 1.0012         # +0.12% before 2026-12-23T00:00Z
LOCK_LATE = 1.0006          # +0.06% after 2026-12-23T00:00Z
LOCK_SWITCH = "2026-12-23T00:00:00Z"
LOSS_GUARD = 0.9988         # -0.12%
DRAWDOWN_GUARD = 0.9985     # equity <= peak * this ...
DRAWDOWN_GROSS = 0.04       # ... and gross above 4% -> halve positions
HALT_SECONDS = 3 * 3600
FLATTEN_BEFORE_DEADLINE_SEC = 25 * 60
TIMEOUT_SEC = 20


def parse_iso(text):
    """Parse an ISO-8601 UTC timestamp into an aware datetime."""
    cleaned = text.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def now_utc():
    return datetime.now(timezone.utc)


def fmt_qty(value):
    """Format a quantity with 6 decimals, trailing zeros trimmed."""
    text = f"{value:.6f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text if text else "0"


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------

class Logger:
    def __init__(self, path=None):
        self.path = path

    def log(self, message):
        stamp = now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
        line = f"[{stamp}] {message}"
        print(line, flush=True)
        if self.path:
            try:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                pass


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def http_json(method, url, headers=None, body=None):
    """One HTTP request returning parsed JSON (or {} for empty bodies).

    Retries once on 5xx / network errors after 5s. On 429, sleeps
    Retry-After (capped at 120s) and retries once.
    """
    data = None
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"

    last_error = None
    for attempt in range(2):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
            last_error = RuntimeError(f"HTTP {exc.code} {method} {url}: {raw[:300]}")
            if exc.code == 429 and attempt == 0:
                retry_after = exc.headers.get("Retry-After", "10")
                try:
                    wait = min(float(retry_after), 120.0)
                except ValueError:
                    wait = 10.0
                time.sleep(max(wait, 0.0))
                continue
            if 500 <= exc.code < 600 and attempt == 0:
                time.sleep(5)
                continue
            raise last_error
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = RuntimeError(f"network error {method} {url}: {exc}")
            if attempt == 0:
                time.sleep(5)
                continue
            raise last_error
    raise last_error


class PredictedClient:
    def __init__(self, api_key):
        self.api_key = api_key

    def _headers(self):
        return {"Authorization": f"Bearer {self.api_key}"}

    def get_account(self):
        return http_json("GET", f"{BASE_URL}/v1/account", headers=self._headers())

    def get_positions(self):
        return http_json("GET", f"{BASE_URL}/v1/positions", headers=self._headers())

    def place_order(self, client_order_id, symbol, side, qty_str):
        body = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "qty": qty_str,
            "time_in_force": "gtc",
        }
        return http_json(
            "POST", f"{BASE_URL}/v1/orders", headers=self._headers(), body=body
        )


# --------------------------------------------------------------------------
# Defensive parsing of account / positions payloads
# --------------------------------------------------------------------------

def _to_float(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pick(mapping, names):
    for name in names:
        if isinstance(mapping, dict) and name in mapping:
            val = _to_float(mapping[name])
            if val is not None:
                return val
    return None


def parse_account(payload):
    """Return (equity, cash, buying_power); any may be None."""
    root = payload if isinstance(payload, dict) else {}
    nested = root.get("account") if isinstance(root.get("account"), dict) else {}
    equity = _pick(root, ["equity", "account_equity", "net_liquidation", "nav"])
    if equity is None:
        equity = _pick(nested, ["equity", "account_equity", "net_liquidation", "nav"])
    cash = _pick(root, ["cash", "cash_balance", "available_cash"])
    if cash is None:
        cash = _pick(nested, ["cash", "cash_balance", "available_cash"])
    buying = _pick(root, ["buying_power", "buyingPower", "available_buying_power"])
    if buying is None:
        buying = _pick(nested, ["buying_power", "buyingPower"])
    if equity is None and cash is not None:
        equity = cash
    return equity, cash, buying


def parse_positions(payload):
    """Return {symbol: {"qty": float, "qty_str": str, "mark": float|None}}."""
    if isinstance(payload, dict):
        # Live predicted.gg shape is {"as_of": ..., "items": [...]}.
        rows = (
            payload.get("items")
            or payload.get("positions")
            or payload.get("data")
            or []
        )
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    positions = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = row.get("symbol") or row.get("asset") or row.get("ticker")
        if not symbol:
            continue
        qty_raw = None
        for key in ("qty", "quantity", "shares", "amount", "position_qty"):
            if key in row and row[key] is not None:
                qty_raw = row[key]
                break
        qty = _to_float(qty_raw)
        if qty is None:
            continue
        mark = _pick(
            row, ["mark_price", "markPrice", "current_price", "price", "last_price"]
        )
        qty_str = str(qty_raw) if isinstance(qty_raw, str) else fmt_qty(abs(qty))
        positions[str(symbol)] = {"qty": qty, "qty_str": qty_str, "mark": mark}
    return positions


# --------------------------------------------------------------------------
# Market data (Kraken public hourly candles)
# --------------------------------------------------------------------------

def fetch_closes(pair):
    """Hourly closes for a Kraken pair, oldest first."""
    payload = http_json("GET", KRAKEN_URL.format(pair=pair))
    if payload.get("error"):
        raise RuntimeError(f"Kraken error for {pair}: {payload['error']}")
    result = payload.get("result") or {}
    candles = None
    for key, value in result.items():
        if key != "last" and isinstance(value, list):
            candles = value
            break
    if not candles:
        raise RuntimeError(f"Kraken returned no candles for {pair}")
    closes = []
    for candle in candles:
        # [time, open, high, low, close, vwap, volume, count]
        try:
            closes.append(float(candle[4]))
        except (TypeError, ValueError, IndexError):
            continue
    if len(closes) < 26:
        raise RuntimeError(f"not enough candles for {pair}: {len(closes)}")
    return closes


def asset_signal(closes):
    """Return (score, vol24, last_price) from hourly closes."""
    last = closes[-1]
    mom24 = last / closes[-25] - 1.0
    mom6 = last / closes[-7] - 1.0
    log_rets = [
        math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 24, len(closes))
    ]
    mean = sum(log_rets) / len(log_rets)
    var = sum((r - mean) ** 2 for r in log_rets) / max(len(log_rets) - 1, 1)
    vol24 = math.sqrt(var)
    score = (0.6 * mom24 + 0.4 * mom6) / max(vol24, 0.004)
    return score, vol24, last


def target_weights(signals):
    """signals: {symbol: (score, vol, price)} -> {symbol: weight}."""
    positive = {s: sc for s, (sc, _v, _p) in signals.items() if sc > 0}
    mean_vol = sum(v for _sc, v, _p in signals.values()) / max(len(signals), 1)
    vol_scale = min(max(0.02 / max(mean_vol, 0.02), 0.4), 1.0)

    if not positive:
        each = (FALLBACK_GROSS * vol_scale) / len(signals)
        return {s: each for s in signals}

    total_score = sum(positive.values())
    weights = {}
    for symbol, score in positive.items():
        weights[symbol] = min(GROSS_CAP * score / total_score, PER_ASSET_CAP)
    for symbol in signals:
        weights.setdefault(symbol, 0.0)
    gross = sum(weights.values())
    if gross > GROSS_CAP:
        weights = {s: w * GROSS_CAP / gross for s, w in weights.items()}
    weights = {s: w * vol_scale for s, w in weights.items()}
    return weights


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

DEFAULT_STATE = {
    "next_n": 1,
    "start_equity": None,
    "peak_equity": None,
    "locked": False,
    "halted": False,
    "halt_until": None,
    "breaches": 0,
    "orders_placed": 0,
    "last_tick": None,
    "flattened_for_deadline": False,
    "half_gross": False,
}


def load_state(path):
    state = dict(DEFAULT_STATE)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            state.update(stored)
    except (OSError, ValueError):
        pass
    return state


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Bot
# --------------------------------------------------------------------------

class Bot:
    def __init__(self, logger, dry_run=False):
        self.logger = logger
        self.dry_run = dry_run
        self.api_key = os.environ.get("CT_API_KEY", "")
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if dry_run and not self.commit8:
            self.commit8 = "dryrun00"  # placeholder tag for printed plan only
        here = os.path.dirname(os.path.abspath(__file__))
        self.state_file = os.environ.get("STATE_FILE") or os.path.join(
            here, "bot-state.json"
        )
        self.deadline = parse_iso(
            os.environ.get("DEADLINE_UTC", "2026-12-23T12:00:00Z")
        )
        self.lock_switch = parse_iso(LOCK_SWITCH)
        self.state = load_state(self.state_file)
        self.client = PredictedClient(self.api_key) if self.api_key else None

    # -- order plumbing ----------------------------------------------------

    def persist(self):
        """Save state, except in dry runs (which must leave no trace:
        consuming order numbers or seeding start_equity from a fake
        $100k dry run would pollute the real race)."""
        if not self.dry_run:
            save_state(self.state_file, self.state)

    def next_client_order_id(self):
        n = int(self.state.get("next_n") or 1)
        self.state["next_n"] = n + 1
        return f"mf1.{self.commit8}.{n}"

    def place(self, symbol, side, qty_str, reason):
        cid = self.next_client_order_id()
        self.logger.log(
            f"order {cid} {side} {qty_str} {symbol} ({reason})"
        )
        if self.dry_run:
            return {"dry_run": True}
        result = self.client.place_order(cid, symbol, side, qty_str)
        self.state["orders_placed"] = int(self.state.get("orders_placed") or 0) + 1
        order = result.get("order") if isinstance(result, dict) else None
        order_id = order.get("id") if isinstance(order, dict) else None
        self.logger.log(f"  -> accepted order id={order_id}")
        return result

    def flatten(self, positions, reason):
        """Sell exact held quantity of every long position."""
        placed = 0
        for symbol, pos in sorted(positions.items()):
            if pos["qty"] > 0:
                self.place(symbol, "sell", pos["qty_str"], reason)
                placed += 1
        return placed

    # -- one tick -----------------------------------------------------------

    def tick(self):
        now = now_utc()
        self.state["last_tick"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        # Prices first: needed for sizing and for valuing positions.
        signals = {}
        prices = {}
        for symbol, pair in UNIVERSE.items():
            closes = fetch_closes(pair)
            score, vol, last = asset_signal(closes)
            signals[symbol] = (score, vol, last)
            prices[symbol] = last

        if self.dry_run:
            equity = 100000.0
            positions = {}
        else:
            equity, _cash, _buying = parse_account(self.client.get_account())
            if equity is None:
                raise RuntimeError("could not parse equity from /v1/account")
            positions = parse_positions(self.client.get_positions())

        if self.state.get("start_equity") is None:
            self.state["start_equity"] = equity
        start = float(self.state["start_equity"])
        peak = self.state.get("peak_equity")
        peak = equity if peak is None else max(float(peak), equity)
        self.state["peak_equity"] = peak

        held_value = {}
        for symbol, pos in positions.items():
            mark = pos["mark"] if pos["mark"] else prices.get(symbol, 0.0)
            held_value[symbol] = pos["qty"] * mark
        gross_value = sum(v for v in held_value.values() if v > 0)
        gross_frac = gross_value / equity if equity > 0 else 0.0

        weights = target_weights(signals)
        if self.state.get("half_gross"):
            weights = {s: w * 0.5 for s, w in weights.items()}

        self.logger.log(
            "tick equity=%.2f start=%.2f peak=%.2f gross=%.2f (%.2f%%) "
            "prices=%s scores=%s targets=%s locked=%s halted=%s breaches=%s"
            % (
                equity,
                start,
                peak,
                gross_value,
                gross_frac * 100,
                {s: round(p, 2) for s, p in prices.items()},
                {s: round(sc, 3) for s, (sc, _v, _p) in signals.items()},
                {s: round(w * equity, 2) for s, w in weights.items()},
                self.state.get("locked"),
                self.state.get("halted"),
                self.state.get("breaches"),
            )
        )

        seconds_to_deadline = (self.deadline - now).total_seconds()

        # Deadline guard: flatten once inside the final 25 minutes.
        if seconds_to_deadline <= FLATTEN_BEFORE_DEADLINE_SEC:
            if not self.state.get("flattened_for_deadline"):
                self.flatten(positions, "deadline flatten")
                self.state["flattened_for_deadline"] = True
            self.persist()
            return seconds_to_deadline <= 0

        # Profit lock: bank the gain and sit out the rest of the window.
        lock_mult = LOCK_LATE if now >= self.lock_switch else LOCK_EARLY
        if not self.state.get("locked") and equity >= start * lock_mult:
            self.logger.log(
                f"profit lock hit: equity {equity:.2f} >= {start * lock_mult:.2f}"
            )
            self.flatten(positions, "profit lock")
            self.state["locked"] = True
            self.persist()
            return False
        if self.state.get("locked"):
            self.persist()
            return False

        # Loss guard.
        if equity <= start * LOSS_GUARD:
            breaches = int(self.state.get("breaches") or 0) + 1
            self.state["breaches"] = breaches
            self.logger.log(
                f"loss guard breach #{breaches}: equity {equity:.2f} "
                f"<= {start * LOSS_GUARD:.2f}; flattening"
            )
            self.flatten(positions, "loss guard")
            if breaches >= 2:
                self.state["halted"] = True
                self.state["halt_until"] = None
            else:
                halt_until = now.timestamp() + HALT_SECONDS
                self.state["halt_until"] = datetime.fromtimestamp(
                    halt_until, tz=timezone.utc
                ).strftime("%Y-%m-%dT%H:%M:%SZ")
                self.state["half_gross"] = True
            self.persist()
            return False

        # Halt checks.
        if self.state.get("halted"):
            self.persist()
            return False
        halt_until = self.state.get("halt_until")
        if halt_until and now < parse_iso(halt_until):
            self.logger.log(f"buy halt until {halt_until}; idling")
            self.persist()
            return False

        # Drawdown guard: halve everything on a sharp give-back.
        if equity <= peak * DRAWDOWN_GUARD and gross_frac > DRAWDOWN_GROSS:
            self.logger.log(
                f"drawdown guard: equity {equity:.2f} <= peak*"
                f"{DRAWDOWN_GUARD} with gross {gross_frac:.2%}; halving"
            )
            for symbol, pos in sorted(positions.items()):
                if pos["qty"] > 0:
                    self.place(
                        symbol, "sell", fmt_qty(pos["qty"] * 0.5),
                        "drawdown halve",
                    )
            self.persist()
            return False

        # Normal rebalance: move at most 1/3 of the gap per asset, which
        # also spreads deployment over several fills.
        for symbol in sorted(UNIVERSE):
            price = prices[symbol]
            target_value = weights.get(symbol, 0.0) * equity
            current_value = held_value.get(symbol, 0.0)
            gap = target_value - current_value
            if abs(gap) <= MIN_ORDER_NOTIONAL:
                continue
            step = gap * TRANCHE_FRACTION
            if abs(step) < DUST_NOTIONAL:
                continue
            # Never let a single step exceed the per-asset cap headroom.
            if step > 0:
                headroom = PER_ASSET_CAP * equity - current_value
                step = min(step, max(headroom, 0.0))
                if step < DUST_NOTIONAL:
                    continue
                qty = step / price
                self.place(symbol, "buy", fmt_qty(qty), "tranche to target")
            else:
                held_qty = positions.get(symbol, {}).get("qty", 0.0)
                if held_qty <= 0:
                    continue
                qty = min(abs(step) / price, held_qty)
                if qty * price < DUST_NOTIONAL:
                    continue
                self.place(symbol, "sell", fmt_qty(qty), "trim to target")

        self.persist()
        return False

    # -- main loop ----------------------------------------------------------

    def run(self):
        once = os.environ.get("ONCE") == "1"
        poll = float(os.environ.get("POLL_SEC", "90"))
        while True:
            try:
                finished = self.tick()
            except Exception as exc:  # never crash the loop on one tick
                self.logger.log(f"tick error: {exc}")
                finished = False
                try:
                    self.persist()
                except OSError:
                    pass
                if once:
                    raise
            if once or finished:
                return 0
            time.sleep(poll)


def main():
    logger = Logger(os.environ.get("LOG_FILE") or None)
    dry_run = os.environ.get("DRY_RUN") == "1"
    if not dry_run:
        if not os.environ.get("CT_API_KEY"):
            print("error: CT_API_KEY is required (or set DRY_RUN=1)", file=sys.stderr)
            return 2
        commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{8}", commit8):
            print(
                "error: RACE_COMMIT8 must be 8 lowercase hex chars",
                file=sys.stderr,
            )
            return 2
    bot = Bot(logger, dry_run=dry_run)
    if dry_run:
        logger.log("DRY_RUN: fetching Kraken prices, equity assumed 100000, "
                   "no orders will be placed")
    return bot.run()


if __name__ == "__main__":
    sys.exit(main())
