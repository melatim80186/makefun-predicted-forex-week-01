"""Calm Tide Forex: one-shot tick for predicted-forex-week-01 (stdlib only).

Diversified mean-reversion fade across six forex pairs on predicted.gg.
Signal: fade the blend of 24h (0.4) and 120h (0.6) log moves from Kraken
4h OHLC, tanh-scaled against fixed daily-vol priors, inverse-vol weights
normalized to 1.0x equity gross, capped 0.28x per pair. Backtest rationale
and audit live in the entrant's ANALYSIS notes; trend following was tested
and rejected, and Kraken USDJPY/USDCAD stale prints were excluded from
sizing because they manufacture fake fade edge.

Run one tick:  CT_API_KEY=... RACE_COMMIT8=<8hex> python3 bot.py
Optional env:  DRY_RUN=1 (plan only), STATE_PATH, PREDICTED_API_URL.
Every race order is tagged client_order_id mf1.<commit8>.<n> with n
persisted in the state file. One rejected order never crashes the tick.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
USER_AGENT = "calm-tide-forex/1.0"
ET = ZoneInfo("America/New_York")

# symbol -> (kraken pair, fixed daily vol prior)
UNIVERSE = {
    "EUR-USD.KRAKEN": ("EURUSD", 0.0045),
    "GBP-USD.KRAKEN": ("GBPUSD", 0.0045),
    "AUD-USD.KRAKEN": ("AUDUSD", 0.0055),
    "USD-CAD.KRAKEN": ("USDCAD", 0.0040),
    "USD-CHF.KRAKEN": ("USDCHF", 0.0050),
    "EUR-GBP.MASSIVE_FX": ("EURGBP", 0.0030),
}
GROSS = 1.0
PAIR_CAP = 0.28
CHUNK_FRAC = 0.24          # one order adds at most 25% of equity; stay under
DEADBAND_FRAC = 0.02       # ignore deltas under 2% of equity
STALE_DEADBAND_FRAC = 0.01  # ... or 1% if no order for 6h (fills gate)
MIN_TICK_GAP_SEC = 900     # at most one order tick per 15 minutes
START_EQUITY = 100000.0
SOFT_FLOOR = 98500.0       # below: halve gross
HARD_FLOOR = 97000.0       # below: target flat
HOLIDAY_START = datetime(2026, 12, 31, 15, 0, tzinfo=ET)
HOLIDAY_END = datetime(2027, 1, 3, 18, 0, tzinfo=ET)
HOLIDAY_SCALE = 0.35


def _curl_json(url, api_key, payload, timeout):
    """One HTTP call via curl. On this machine urllib through the egress
    proxy truncates large chunked bodies (IncompleteRead on the 14KB
    instruments list, every time), while curl is reliable; the API key
    travels in a mode-600 curl config file, never in argv."""
    import subprocess
    import tempfile

    config_lines = [f'user-agent = "{USER_AGENT}"', 'header = "Accept: application/json"']
    if api_key:
        config_lines.append(f'header = "Authorization: Bearer {api_key}"')
    if payload is not None:
        config_lines.append('header = "Content-Type: application/json"')
    fd, config_path = tempfile.mkstemp(prefix="calm-tide-curl-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write("\n".join(config_lines) + "\n")
        cmd = ["curl", "-sS", "--max-time", str(timeout), "-K", config_path,
               "-w", "\n%{http_code}"]
        stdin = None
        if payload is not None:
            cmd += ["--data-binary", "@-"]
            stdin = json.dumps(payload).encode()
        cmd.append(url)
        proc = subprocess.run(cmd, input=stdin, capture_output=True, timeout=timeout + 10)
    finally:
        os.unlink(config_path)
    if proc.returncode != 0:
        raise RuntimeError(f"curl exit {proc.returncode}: "
                           f"{proc.stderr.decode(errors='replace')[:200]}")
    body, _, code = proc.stdout.rpartition(b"\n")
    if not code.decode(errors="replace").strip().startswith("2"):
        raise RuntimeError(f"HTTP {code.decode(errors='replace').strip()} {url}: "
                           f"{body.decode(errors='replace')[:300]}")
    return json.loads(body.decode())


def http_json(url, api_key=None, payload=None, timeout=30):
    # Retry transport failures. Retrying an order POST is safe:
    # client_order_id is the idempotency key, so a re-send returns the
    # original accepted order instead of placing a second one.
    last_exc = None
    for attempt in range(3):
        try:
            return _curl_json(url, api_key, payload, timeout)
        except RuntimeError as exc:
            if str(exc).startswith("HTTP "):
                raise
            last_exc = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"transport failed after 3 tries {url}: {last_exc}")


def market_open(now_et):
    """Forex hours: Sun 17:00 ET -> Fri 17:00 ET, daily pause 16:55-17:15 ET."""
    wd = now_et.weekday()  # Mon=0 .. Sun=6
    minutes = now_et.hour * 60 + now_et.minute
    if wd == 5:
        return False, "saturday"
    if wd == 6 and minutes < 17 * 60:
        return False, "sunday before 17:00 ET open"
    if wd == 4 and minutes >= 17 * 60:
        return False, "friday after 17:00 ET close"
    if 16 * 60 + 55 <= minutes < 17 * 60 + 15:
        return False, "daily rollover pause 16:55-17:15 ET"
    # New Year closure: Thu Dec 31 17:00 ET -> Sun Jan 3 17:00 ET. The
    # weekend rule alone misses Friday Jan 1 daytime, so name it outright.
    closure_start = datetime(2026, 12, 31, 17, 0, tzinfo=ET)
    closure_end = datetime(2027, 1, 3, 17, 0, tzinfo=ET)
    if closure_start <= now_et < closure_end:
        return False, "New Year closure Dec 31 17:00 ET to Jan 3 17:00 ET"
    return True, "open"


def kraken_closes(pair, bars=40):
    """Last `bars` 4h closes from Kraken public OHLC (no key)."""
    doc = http_json(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=240")
    if doc.get("error"):
        raise RuntimeError(f"Kraken {pair}: {doc['error']}")
    key = next(k for k in doc["result"] if k != "last")
    closes = [float(row[4]) for row in doc["result"][key] if float(row[4]) > 0]
    return closes[-bars:]


def signal(closes, vol_prior):
    """Fade score in (-1, 1): positive means go long the pair."""
    if len(closes) < 31:
        return 0.0
    move_24h = math.log(closes[-1] / closes[-7])    # 6 x 4h bars
    move_120h = math.log(closes[-1] / closes[-31])  # 30 x 4h bars
    z_fast = move_24h / vol_prior
    z_slow = move_120h / (vol_prior * math.sqrt(5.0))
    return -(0.4 * math.tanh(z_fast) + 0.6 * math.tanh(z_slow))


def unit_value_usd(symbol, price, eur_usd_price):
    """USD value of one unit of base currency."""
    base, _, quote = symbol.split(".")[0].partition("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    if base == "EUR" and quote == "GBP":
        return eur_usd_price
    raise RuntimeError(f"no USD conversion for {symbol}")


def floor_to_increment(qty, increment):
    if increment <= 0:
        return qty
    steps = math.floor(qty / increment + 1e-9)
    return steps * increment


def fmt_qty(qty, increment):
    decimals = max(0, min(8, -int(math.floor(math.log10(increment))))) if increment < 1 else 0
    return f"{qty:.{decimals}f}"


def load_state(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"n": int(time.time()), "last_order_ts": 0, "last_tick_ts": 0}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.replace(tmp, path)


def main():
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    dry = os.environ.get("DRY_RUN", "") == "1"
    state_path = os.environ.get("STATE_PATH", "calm-tide-state.json")
    if not api_key:
        print("CT_API_KEY missing", file=sys.stderr)
        return 2
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be 8 hex chars", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    now_et = now.astimezone(ET)
    stamp = now.isoformat(timespec="seconds")
    state = load_state(state_path)

    open_now, why = market_open(now_et)
    if not open_now:
        print(f"[{stamp}] market closed ({why}); tick skipped")
        return 0
    if not dry and now.timestamp() - state.get("last_tick_ts", 0) < MIN_TICK_GAP_SEC:
        print(f"[{stamp}] last order tick too recent; skipped")
        return 0

    account = http_json(f"{API_BASE}/v1/account", api_key)
    equity = float(account.get("equity") or 0)
    if equity <= 0:
        print(f"[{stamp}] equity unavailable", file=sys.stderr)
        return 1

    instruments = {}
    doc = http_json(f"{API_BASE}/v1/instruments?asset_class=fx", api_key)
    for item in doc.get("items", []):
        instruments[item["symbol"]] = item

    positions = {}
    doc = http_json(f"{API_BASE}/v1/positions", api_key)
    for item in doc.get("items", []):
        positions[item["symbol"]] = float(item.get("qty") or 0)

    # Prices and signals.
    closes_by_symbol = {}
    for symbol, (pair, _vol) in UNIVERSE.items():
        try:
            closes_by_symbol[symbol] = kraken_closes(pair)
        except Exception as exc:  # one bad feed must not kill the tick
            print(f"[{stamp}] price feed failed for {symbol}: {exc}", file=sys.stderr)
    if "EUR-USD.KRAKEN" not in closes_by_symbol:
        print(f"[{stamp}] EUR-USD feed down; cannot value EUR-GBP, tick skipped")
        return 0
    eur_usd = closes_by_symbol["EUR-USD.KRAKEN"][-1]

    gross = GROSS
    if equity < HARD_FLOOR:
        gross = 0.0
    elif equity < SOFT_FLOOR:
        gross *= 0.5
    if HOLIDAY_START <= now_et < HOLIDAY_END:
        gross *= HOLIDAY_SCALE

    raw = {}
    for symbol, (_pair, vol) in UNIVERSE.items():
        if symbol in closes_by_symbol:
            raw[symbol] = signal(closes_by_symbol[symbol], vol) / vol
    norm = sum(abs(v) for v in raw.values()) or 1.0
    targets = {}
    for symbol, value in raw.items():
        weight = gross * value / norm
        targets[symbol] = max(-PAIR_CAP, min(PAIR_CAP, weight)) * equity

    stale = now.timestamp() - state.get("last_order_ts", 0) > 6 * 3600
    deadband = (STALE_DEADBAND_FRAC if stale else DEADBAND_FRAC) * equity
    print(f"[{stamp}] equity={equity:.2f} gross={gross:.2f} deadband={deadband:.0f} "
          f"dry={dry} positions={ {k: round(v, 2) for k, v in positions.items() if v} }")

    placed = 0
    for symbol in sorted(targets):
        inst = instruments.get(symbol)
        if inst is None or inst.get("close_only"):
            print(f"  {symbol}: not listed / close-only, skipped")
            continue
        price = closes_by_symbol[symbol][-1]
        unit = unit_value_usd(symbol, price, eur_usd)
        current_usd = positions.get(symbol, 0.0) * unit
        delta_usd = targets[symbol] - current_usd
        print(f"  {symbol}: price={price:g} target=${targets[symbol]:.0f} "
              f"current=${current_usd:.0f} delta=${delta_usd:.0f}")
        if abs(delta_usd) < deadband:
            continue
        chunk_usd = max(-CHUNK_FRAC * equity, min(CHUNK_FRAC * equity, delta_usd))
        qty = abs(chunk_usd) / unit
        increment = float(inst.get("qty_increment") or 0)
        min_qty = float(inst.get("min_qty") or 0)
        qty = floor_to_increment(qty, increment)
        if qty < min_qty or qty <= 0:
            print(f"    qty {qty:g} below min_qty {min_qty:g}, skipped")
            continue
        state["n"] = int(state.get("n", 0)) + 1
        client_order_id = f"mf1.{commit8}.{state['n']}"
        order = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": "fx",
            "side": "buy" if chunk_usd > 0 else "sell",
            "type": "market",
            "qty": fmt_qty(qty, increment),
            "time_in_force": "gtc",
        }
        if dry:
            print(f"    DRY would send {order}")
            continue
        try:
            accepted = http_json(f"{API_BASE}/v1/orders", api_key, payload=order)
        except Exception as exc:  # rejected order: log, keep going
            print(f"    order refused {client_order_id}: {exc}", file=sys.stderr)
            continue
        placed += 1
        state["last_order_ts"] = now.timestamp()
        status = (accepted.get("order") or {}).get("status", "accepted")
        filled = (accepted.get("order") or {}).get("filled_qty", "?")
        print(f"    sent {client_order_id} {order['side']} qty={order['qty']} "
              f"status={status} filled={filled}")

    if not dry:
        state["last_tick_ts"] = now.timestamp()
        save_state(state_path, state)
    print(f"[{stamp}] tick done, orders placed={placed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
