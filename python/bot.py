"""Azmara Perps Momentum: a week-long crypto perpetuals paper bot.

Strategy in one paragraph: MPPM at gamma=10 punishes variance about five
times as hard as it rewards return, and one liquidation scores the floor,
so this bot never reaches for leverage. It holds small, volatility-scaled
long or short slices of the seven Hyperliquid perpetuals predicted.gg
lists, sized by multi-horizon momentum (6h, 24h and 72h returns, each
divided by the instrument's own realised volatility, plus an EMA trend
term and a small funding tilt). Gross exposure is capped near half of
equity, shorts are capped tighter than longs, a drawdown guard halves
then flattens exposure, and every order is tagged mf1.<commit8>.<n> with
the sequence persisted to disk before the order is sent, so a restart can
never reuse an idempotency key. Each instrument is isolated: one refused
order never cancels the rest of the tick, and a volume-cap refusal is
retried once at half size in the same tick.

Environment (keys stay local, never in the repo):
  CT_API_KEY            predicted.gg agent key, or
  PREDICTED_SECRET_FILE path to a JSON file holding {"api_key": ...}
  RACE_COMMIT8          first 8 hex chars of the submitted commit
  STATE_FILE            seq / peak / day state (default ./perps-state.json)
  TICK_SEC              seconds between ticks (default 300)
  ONCE=1                run a single tick and exit
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
HL = "https://api.hyperliquid.xyz/info"
RACE_END = "2027-01-02T23:48:00+00:00"
UA = "azmara-perps-week-bot"

# Base share of the gross budget per instrument; liquid majors carry most
# of the book, thin alts are seasoning rather than the meal.
WEIGHTS = {
    "BTC": 0.30,
    "ETH": 0.25,
    "SOL": 0.20,
    "HYPE": 0.10,
    "ZEC": 0.07,
    "XRP": 0.04,
    "NEAR": 0.04,
}
GROSS_MAX = 0.55          # hard ceiling on sum |notional| / equity
SHORT_FACTOR = 0.70       # shorts sized at 70% of the equivalent long
STEP_FRAC = 0.04          # largest single order, as a fraction of equity
MIN_TRADE_USD = 300.0     # below this, fees and spread eat the signal
DEADBAND_FRAC = 0.006     # ignore target drift smaller than 0.6% of equity


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def log(message: str) -> None:
    print(f"[{stamp()}] {message}", flush=True)


def http_json(url: str, payload=None, key: str | None = None, timeout: int = 20):
    """JSON over HTTP, preferring curl: some networks stall urllib on TLS."""
    body = None if payload is None else json.dumps(payload)
    try:
        cmd = ["curl", "-sS", "--max-time", str(timeout), "-H", f"User-Agent: {UA}"]
        if key:
            cmd += ["-H", f"Authorization: Bearer {key}"]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json", "-d", body]
        cmd.append(url)
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
        if out.returncode != 0:
            raise RuntimeError(f"curl {url}: {out.stderr.strip()[:200]}")
        return json.loads(out.stdout)
    except (FileNotFoundError, json.JSONDecodeError):
        headers = {"User-Agent": UA, "Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(
            url, data=None if body is None else body.encode(), headers=headers
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())


class Venue:
    """Thin predicted.gg client; errors carry the venue's own words."""

    def __init__(self, key: str):
        self.key = key

    def get(self, path: str):
        data = http_json(API + path, key=self.key)
        if isinstance(data, dict) and data.get("code"):
            raise RuntimeError(f"{path}: {data.get('code')} {data.get('message', '')}")
        return data

    def order(self, payload: dict) -> dict:
        # http_json cannot see the status code through curl without -w, so
        # orders go through urllib where a 422 body is readable.
        req = urllib.request.Request(
            API + "/v1/orders",
            data=json.dumps(payload).encode(),
            headers={
                "User-Agent": UA,
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.key}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            raise RuntimeError(f"HTTP {exc.code} order refused: {detail}") from exc


def hyperliquid(payload: dict):
    return http_json(HL, payload=payload, timeout=25)


def market_snapshot() -> dict:
    """Prices, hourly funding and 96 hourly closes for every instrument."""
    meta, ctxs = hyperliquid({"type": "metaAndAssetCtxs"})
    funding, marks = {}, {}
    for asset, ctx in zip(meta["universe"], ctxs):
        name = asset["name"]
        if name in WEIGHTS:
            funding[name] = float(ctx.get("funding") or 0.0)
            marks[name] = float(ctx.get("markPx") or 0.0)
    now_ms = int(time.time() * 1000)
    closes = {}
    for coin in WEIGHTS:
        candles = hyperliquid(
            {
                "type": "candleSnapshot",
                "req": {
                    "coin": coin,
                    "interval": "1h",
                    "startTime": now_ms - 96 * 3600 * 1000,
                    "endTime": now_ms,
                },
            }
        )
        closes[coin] = [float(c["c"]) for c in candles if float(c["c"]) > 0]
    return {"marks": marks, "funding": funding, "closes": closes}


def ema(values: list[float], span: int) -> float:
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for value in values[1:]:
        out = alpha * value + (1.0 - alpha) * out
    return out


def signal_for(closes: list[float], funding_hourly: float) -> tuple[float, float]:
    """Return (signal in -1..1, daily realised volatility).

    Each horizon's return is divided by the volatility expected over that
    horizon, so a 2% day in a quiet market counts for more than a 2% day
    in a storm. tanh keeps one wild horizon from maxing the position.
    """
    if len(closes) < 80:
        return 0.0, 0.02
    log_rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    recent = log_rets[-48:]
    hourly_var = sum(r * r for r in recent) / max(1, len(recent))
    daily_vol = max(0.004, math.sqrt(hourly_var * 24.0))

    def horizon(hours: int) -> float:
        ret = closes[-1] / closes[-1 - hours] - 1.0
        return ret / (daily_vol * math.sqrt(hours / 24.0))

    trend = (ema(closes[-48:], 12) / ema(closes[-48:], 48) - 1.0) / daily_vol
    score = (
        0.25 * horizon(6)
        + 0.40 * horizon(24)
        + 0.25 * horizon(72)
        + 0.35 * trend
    )
    # Positive funding is a tax on longs and a wage for shorts; tilt a
    # little, never enough to fight a real trend on its own.
    score -= max(-0.25, min(0.25, funding_hourly * 24.0 / 0.001 * 0.05))
    return math.tanh(score / 1.4), daily_vol


class State:
    """Persisted seq and risk memory; written before every order send."""

    def __init__(self, path: Path):
        self.path = path
        self.seq = 0
        self.peak = 0.0
        self.day = ""
        self.day_equity = 0.0
        self.flatten_until = ""
        if path.is_file():
            try:
                saved = json.loads(path.read_text())
                self.seq = int(saved.get("seq", 0))
                self.peak = float(saved.get("peak", 0.0))
                self.day = str(saved.get("day", ""))
                self.day_equity = float(saved.get("day_equity", 0.0))
                self.flatten_until = str(saved.get("flatten_until", ""))
            except (ValueError, OSError) as exc:
                log(f"state unreadable ({exc}); starting seq from clock")
                self.seq = int(time.time())

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "seq": self.seq,
                    "peak": self.peak,
                    "day": self.day,
                    "day_equity": self.day_equity,
                    "flatten_until": self.flatten_until,
                }
            )
        )
        tmp.replace(self.path)

    def next_id(self, commit8: str) -> str:
        self.seq += 1
        self.save()  # persist before send: a crash must not reuse the id
        return f"mf1.{commit8}.{self.seq}"


def risk_scale(state: State, equity: float) -> float:
    """Drawdown and profit-lock guard, evaluated once per tick."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state.day != today:
        state.day, state.day_equity = today, equity
    state.peak = max(state.peak, equity)
    state.save()
    if state.flatten_until and today < state.flatten_until:
        return 0.0
    if state.peak > 0 and equity < state.peak * 0.972:
        # A 2.8% peak drawdown at this size means the signal is wrong,
        # not unlucky. Flatten and sit out the rest of the UTC day; the
        # daily-split scoring rewards a flat day over a bleeding one.
        tomorrow = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        state.flatten_until = tomorrow + "T99"  # sorts after today, before next
        state.peak = equity
        state.save()
        log(f"drawdown guard: equity={equity:.2f} flattening for the day")
        return 0.0
    scale = 1.0
    if state.peak > 0 and equity < state.peak * 0.986:
        scale = 0.5
    if state.day_equity > 0 and equity > state.day_equity * 1.012:
        scale = min(scale, 0.55)  # bank part of a good day, keep some on
    return scale


def place(venue: Venue, state: State, commit8: str, symbol: str,
          side: str, notional: float, qty_text: str | None) -> str:
    """Send one tagged market order; halve once on a volume-cap refusal."""
    attempts = [notional, notional / 2.0]
    last_error: Exception | None = None
    for index, size in enumerate(attempts):
        if qty_text is None and size < MIN_TRADE_USD / 2.0:
            break
        payload = {
            "client_order_id": state.next_id(commit8),
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if qty_text is not None and index == 0:
            payload["qty"] = qty_text
            desc = f"qty={qty_text}"
        else:
            payload["notional"] = f"{size:.2f}"
            desc = f"notional={size:.2f}"
        try:
            accepted = venue.order(payload)
            order = accepted.get("order") or {}
            return (
                f"{side} {desc} id={payload['client_order_id']} "
                f"status={order.get('status', 'accepted')} "
                f"filled={order.get('filled_qty', '?')}"
            )
        except Exception as exc:  # venue refusal; maybe retry smaller
            last_error = exc
            if "volume_cap" not in str(exc):
                raise
            log(f"{symbol} volume_cap at {desc}; retrying at half size")
            qty_text = None
    raise RuntimeError(f"volume_cap persisted for {symbol}: {last_error}")


def tick(venue: Venue, state: State, commit8: str) -> None:
    account = venue.get("/v1/account")
    equity = float(account["equity"])
    cash = float(account["cash"])
    positions = {}
    for item in venue.get("/v1/positions").get("items", []):
        positions[item["symbol"]] = item
    scale = risk_scale(state, equity)
    market = market_snapshot()
    log(
        f"equity={equity:.2f} cash={cash:.2f} risk_scale={scale:.2f} "
        f"positions={ {s: p.get('qty') for s, p in positions.items()} }"
    )
    # Volatility targeting: when the whole complex is stormy, shrink the
    # gross budget so daily equity swings stay near half a percent.
    signals, vols = {}, {}
    for coin in WEIGHTS:
        signals[coin], vols[coin] = signal_for(
            market["closes"].get(coin, []), market["funding"].get(coin, 0.0)
        )
    avg_vol = sum(vols.values()) / len(vols)
    vol_scale = max(0.45, min(1.15, 0.022 / avg_vol)) if avg_vol > 0 else 1.0
    gross = GROSS_MAX * scale * vol_scale

    for coin, weight in WEIGHTS.items():
        symbol = f"{coin}-PERP.HYPERLIQUID"
        try:
            price = market["marks"].get(coin) or (
                market["closes"][coin][-1] if market["closes"].get(coin) else 0.0
            )
            pos = positions.get(symbol, {})
            qty = float(pos.get("qty") or 0.0)
            current = float(pos.get("market_value") or qty * price)
            signal = signals[coin]
            # Dead zone around zero: weak signals hold cash, not dust.
            # Above it, stretch the signal: tanh already compressed the
            # score once, and a moderate 0.4 reading is a real trend that
            # should carry a real, if still small, position.
            shaped = 0.0 if abs(signal) < 0.08 else math.tanh(signal * 2.2)
            target = equity * gross * weight * shaped
            if target < 0:
                target *= SHORT_FACTOR
            # Liquidation-distance brake, however unlikely at this size.
            liq = float(pos.get("liquidation_price") or 0.0)
            if qty and liq and price and abs(price - liq) / price < 0.25:
                target = current / 2.0
                log(f"{symbol} liquidation brake: price={price} liq={liq}")
            delta = target - current
            head = (
                f"{symbol} price={price:.6g} signal={signal:+.2f} "
                f"vol={vols[coin] * 100:.1f}% target={target:.0f} "
                f"current={current:.0f}"
            )
            if abs(delta) < max(MIN_TRADE_USD, equity * DEADBAND_FRAC):
                log(head + " hold")
                continue
            step = max(-equity * STEP_FRAC, min(equity * STEP_FRAC, delta))
            side = "buy" if step > 0 else "sell"
            # Closing to flat sends the exact held quantity, so no crumb
            # of position is left behind by rounding.
            qty_text = None
            if target == 0.0 and qty and abs(step) >= abs(current) * 0.98:
                qty_text = f"{abs(qty):.10f}".rstrip("0").rstrip(".")
            result = place(
                venue, state, commit8, symbol, side, abs(step), qty_text
            )
            log(head + " " + result)
        except Exception as exc:
            # Isolation: this instrument fails alone, the tick continues.
            log(f"{symbol} error isolated: {exc}")


def load_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    secret_file = os.environ.get("PREDICTED_SECRET_FILE", "").strip()
    if secret_file:
        return str(json.loads(Path(secret_file).read_text())["api_key"])
    raise RuntimeError("set CT_API_KEY or PREDICTED_SECRET_FILE")


def main() -> int:
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        raise RuntimeError("RACE_COMMIT8 must be 8 hex characters")
    state = State(Path(os.environ.get("STATE_FILE", "perps-state.json")))
    venue = Venue(load_key())
    tick_sec = max(60, int(os.environ.get("TICK_SEC", "300")))
    end = datetime.fromisoformat(RACE_END)
    log(f"starting Azmara Perps Momentum commit8={commit8} seq={state.seq}")
    while True:
        if datetime.now(timezone.utc) >= end:
            log("race window closed; bot stopping")
            return 0
        try:
            tick(venue, state, commit8)
        except Exception as exc:
            log(f"tick error: {exc}")
        if os.environ.get("ONCE") == "1":
            return 0
        time.sleep(tick_sec)


if __name__ == "__main__":
    raise SystemExit(main())
