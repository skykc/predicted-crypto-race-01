#!/usr/bin/env python3
"""Senja Momentum II - live paper-trading bot for predicted-crypto-race-01.

Strategy in one paragraph: long-only trend following on BTC-USD, ETH-USD and
SOL-USD, sized for the MPPM(gamma=10) score, which punishes variance and
drawdown far more than it rewards raw return. Each position is about
$4,000 of notional (4% of the $100,000 paper account), at most two are open
at once, and a position is only opened in the strongest uptrend of the
three symbols (price above the slow EMA, fast EMA above slow EMA, positive
15-minute momentum). Exits are a +60 bps take-profit, a -120 bps stop-loss,
a loose trailing stop once a trade is well in profit, and a 4-hour
time-stop. The aim is a small, steady positive return in both 12-hour UTC
splits with drawdown kept under about 1.5%, not a lottery ticket.

Hard race gates handled here:
  * every race order is tagged client_order_id = mf1.<commit8>.<n> with a
    persistent monotonic counter (100% tagged, gate is 80%),
  * at least 10 fills: entry standards loosen on a schedule if fills fall
    behind (see entry_threshold), targeting 10-14 fills in total,
  * crypto symbols only, long only,
  * everything is flattened from 2026-12-23T11:30Z, no new entries after
    2026-12-23T10:30Z, and the loop stops once flat past the flatten time,
  * a 1.2% equity drawdown from the $100,000 start flattens and halts.

predicted.gg serves no market quotes, so prices come from Kraken's public
ticker (the venue named on the instruments), with Coinbase spot as a
fallback. Account, positions and fills are always read back from
predicted.gg itself; local state only carries EMAs, counters and timers.

Environment:
  PREDICTED_API_KEY  agent Bearer key (required unless BOT_DRY_RUN=1)
  COMMIT8            first 8 hex chars of the submitted commit
  BOT_STATE          state JSON path (default: bot-state.json by this file)
  BOT_LOG            JSONL log path   (default: bot-log.jsonl by this file)
  BOT_DRY_RUN=1      probe prices/account and log decisions, place no orders

Usage: python3 bot.py [--once]
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = "https://predicted.gg"
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
KRAKEN_PAIR = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD"}
MIN_QTY = {"BTC-USD": 0.00006, "ETH-USD": 0.002, "SOL-USD": 0.05}

NOTIONAL_USD = 4000.0
MAX_POSITIONS = 2
TAKE_PROFIT_BPS = 60.0
STOP_LOSS_BPS = -120.0
TRAIL_ARM_BPS = 45.0
TRAIL_GIVEBACK_BPS = 35.0
TIME_STOP_SEC = 4 * 3600
COOLDOWN_SEC = 45 * 60
TICK_SEC = 60
START_EQUITY = 100000.0
DD_HALT_FRAC = 0.012
TARGET_FILLS = 12
MAX_FILLS = 14
MIN_FILLS_GATE = 10

RACE_END = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc).timestamp()
NO_ENTRY_AFTER = datetime(2026, 12, 23, 10, 30, tzinfo=timezone.utc).timestamp()
FLATTEN_FROM = datetime(2026, 12, 23, 11, 30, tzinfo=timezone.utc).timestamp()

HERE = Path(__file__).resolve().parent
STATE_PATH = Path(os.environ.get("BOT_STATE") or HERE / "bot-state.json")
LOG_PATH = Path(os.environ.get("BOT_LOG") or HERE / "bot-log.jsonl")
DRY_RUN = os.environ.get("BOT_DRY_RUN") == "1"
COMMIT8 = (os.environ.get("COMMIT8") or "00000000")[:8]


def now_ts() -> float:
    return time.time()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(event: str, **fields) -> None:
    """Append one sanitised JSON line. Secrets are never passed in here."""
    record = {"ts": iso(now_ts()), "event": event}
    record.update(fields)
    line = json.dumps(record, default=str)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


# --------------------------------------------------------------------------
# HTTP helpers: every call has a timeout and bounded retries.
# --------------------------------------------------------------------------

def http_json(method: str, url: str, body=None, headers=None, retries: int = 3):
    data = json.dumps(body).encode() if body is not None else None
    last_error = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("User-Agent", "senja-momentum-ii/1.0")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if raw[:1] in b"{[" else {})
        except urllib.error.HTTPError as err:
            raw = err.read()
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"raw": raw[:200].decode("utf-8", "replace")}
            # 503 signing_unavailable is explicitly safe to resend; other
            # 4xx answers are final and returned to the caller.
            if err.code == 503 and attempt + 1 < retries:
                last_error = (err.code, payload)
                time.sleep(2 * (attempt + 1))
                continue
            return err.code, payload
        except Exception as err:  # network hiccup: back off and retry
            last_error = (0, {"error": str(err)[:200]})
            time.sleep(2 * (attempt + 1))
    return last_error if last_error else (0, {"error": "no attempt made"})


def api(method: str, path: str, body=None):
    key = os.environ.get("PREDICTED_API_KEY") or ""
    return http_json(method, API_BASE + path, body=body,
                     headers={"Authorization": "Bearer " + key})


def kraken_prices() -> dict:
    pairs = ",".join(KRAKEN_PAIR[s] for s in SYMBOLS)
    status, payload = http_json(
        "GET", f"https://api.kraken.com/0/public/Ticker?pair={pairs}")
    prices = {}
    if status == 200 and isinstance(payload, dict):
        for pair_key, row in (payload.get("result") or {}).items():
            for symbol in SYMBOLS:
                base = symbol.split("-")[0]
                if base in pair_key or (base == "BTC" and "XBT" in pair_key):
                    try:
                        prices[symbol] = float(row["c"][0])
                    except Exception:
                        pass
    return prices


def coinbase_price(symbol: str):
    status, payload = http_json(
        "GET", f"https://api.coinbase.com/v2/prices/{symbol}/spot", retries=2)
    if status == 200 and isinstance(payload, dict):
        try:
            return float(payload["data"]["amount"])
        except Exception:
            return None
    return None


def fetch_prices() -> dict:
    prices = kraken_prices()
    for symbol in SYMBOLS:
        if symbol not in prices:
            fallback = coinbase_price(symbol)
            if fallback:
                prices[symbol] = fallback
    return prices


def seed_history(state: dict) -> None:
    """Warm the EMAs from Kraken 5-minute candles so the first tick already
    knows the trend instead of waiting hours for samples to accumulate."""
    for symbol in SYMBOLS:
        if len(state["history"].get(symbol, [])) >= 10:
            continue
        pair = KRAKEN_PAIR[symbol]
        status, payload = http_json(
            "GET", f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=5",
            retries=2)
        if status != 200 or not isinstance(payload, dict):
            continue
        for pair_key, rows in (payload.get("result") or {}).items():
            if pair_key == "last" or not isinstance(rows, list):
                continue
            closes = []
            for row in rows[-72:]:
                try:
                    closes.append([float(row[0]), float(row[4])])
                except Exception:
                    continue
            if closes:
                state["history"][symbol] = closes
                fast = slow = closes[0][1]
                for _, close in closes[1:]:
                    fast += (2.0 / 4.0) * (close - fast)    # ~15 min EMA
                    slow += (2.0 / 13.0) * (close - slow)   # ~60 min EMA
                state["ema_fast"][symbol] = fast
                state["ema_slow"][symbol] = slow
                log("seeded", symbol=symbol, candles=len(closes),
                    ema_fast=round(fast, 4), ema_slow=round(slow, 4))


# --------------------------------------------------------------------------
# Persistent state
# --------------------------------------------------------------------------

def load_state() -> dict:
    state = {
        "counter": 0,
        "history": {},
        "ema_fast": {},
        "ema_slow": {},
        "meta": {},            # symbol -> entry bookkeeping for open trades
        "cooldown_until": {},  # symbol -> epoch seconds
        "pending_entry": {},   # symbol -> {ts, order_id}
        "pending_exit": {},    # symbol -> {ts, order_id}
        "halted": False,
        "entries": 0,
        "exits": 0,
    }
    try:
        saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            state.update(saved)
    except Exception:
        pass
    return state


def save_state(state: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except OSError as err:
        log("state_save_error", error=str(err)[:200])


# --------------------------------------------------------------------------
# Order placement, with the volume-cap retry the venue is known for.
# --------------------------------------------------------------------------

def find_max_qty(payload):
    """Dig a max_qty out of an error body, wherever the venue nested it."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key == "max_qty":
                try:
                    return float(value)
                except Exception:
                    return None
            found = find_max_qty(value)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = find_max_qty(item)
            if found:
                return found
    return None


def fmt_qty(qty: float) -> str:
    text = f"{qty:.8f}".rstrip("0").rstrip(".")
    return text if text else "0"


def place_order(state: dict, symbol: str, side: str, qty: float, why: str):
    """Place one tagged market order. Returns the order dict or None.

    The tag counter is bumped and persisted before each attempt, so a crash
    can never reuse a client_order_id. A 422 volume_cap (orders are capped
    at 10% of the last minute's volume) is retried at 85% of the venue's
    stated max_qty, up to three times, each with the next tag.
    """
    if DRY_RUN:
        # Preview the next tag without burning it: a dry tick against the
        # real state file must not consume counter values.
        preview = f"mf1.{COMMIT8}.{state['counter'] + 1}"
        log("dry_run_order", tag=preview, symbol=symbol, side=side,
            qty=fmt_qty(qty), why=why)
        return {"id": "dry-run", "client_order_id": preview, "status": "dry"}
    attempt_qty = qty
    for attempt in range(4):
        state["counter"] += 1
        tag = f"mf1.{COMMIT8}.{state['counter']}"
        save_state(state)
        body = {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
            "qty": fmt_qty(attempt_qty),
        }
        status, payload = api("POST", "/v1/orders", body)
        if status in (200, 202) and isinstance(payload, dict):
            order = payload.get("order") or {}
            log("order_accepted", tag=tag, symbol=symbol, side=side,
                qty=body["qty"], why=why, order_id=order.get("id"),
                status=order.get("status"))
            return order
        code = ""
        if isinstance(payload, dict):
            err = payload.get("error") or {}
            code = err.get("code") or payload.get("code") or ""
        log("order_rejected", tag=tag, symbol=symbol, side=side,
            qty=body["qty"], why=why, http=status, code=code,
            detail=json.dumps(payload)[:400])
        if status == 422 and "volume" in json.dumps(payload).lower():
            max_qty = find_max_qty(payload)
            if max_qty and attempt < 3:
                attempt_qty = max_qty * 0.85
                if attempt_qty < MIN_QTY.get(symbol, 0):
                    log("volume_cap_below_min", symbol=symbol,
                        max_qty=max_qty)
                    return None
                continue
        return None
    return None


# --------------------------------------------------------------------------
# Signal maths
# --------------------------------------------------------------------------

def update_ema(state: dict, symbol: str, price: float, ts: float) -> None:
    history = state["history"].setdefault(symbol, [])
    history.append([ts, price])
    del history[:-360]
    fast = state["ema_fast"].get(symbol, price)
    slow = state["ema_slow"].get(symbol, price)
    # One sample a minute: fast EMA ~5 samples, slow EMA ~20 samples.
    state["ema_fast"][symbol] = fast + (2.0 / 6.0) * (price - fast)
    state["ema_slow"][symbol] = slow + (2.0 / 21.0) * (price - slow)


def momentum_bps(state: dict, symbol: str, price: float, minutes: int = 15):
    history = state["history"].get(symbol, [])
    if not history:
        return 0.0
    cutoff = now_ts() - minutes * 60
    reference = None
    for ts, past in history:
        if ts <= cutoff:
            reference = past
        else:
            break
    if reference is None:
        reference = history[0][1]
    if not reference:
        return 0.0
    return (price / reference - 1.0) * 10000.0


def trend_score(state: dict, symbol: str, price: float) -> float:
    fast = state["ema_fast"].get(symbol, price)
    slow = state["ema_slow"].get(symbol, price)
    if not slow:
        return -999.0
    return ((price / slow - 1.0) * 10000.0
            + (fast / slow - 1.0) * 10000.0
            + momentum_bps(state, symbol, price))


def entry_threshold(fills: int, ts: float) -> float:
    """Minimum trend score for a new entry, loosened as the fill gate
    deadline approaches so the >=10 fill gate is met without overtrading
    early. Normal standard is a clear uptrend; inside the last hours a
    flat-but-strongest symbol may be rotated in with a minimum hold."""
    seconds_left = RACE_END - ts
    if fills >= MIN_FILLS_GATE:
        return 12.0
    if seconds_left < 3 * 3600:
        return -20.0
    if seconds_left < 6 * 3600:
        return 4.0
    # Pace guard: a long downtrend must not leave the fill gate to the last
    # hours, when two positions cycling every ~25 minutes cannot reach 10
    # fills. If fills are behind a linear pace, ease the standard earlier.
    if seconds_left < 9 * 3600 and fills < 7:
        return 2.0
    if seconds_left < 12 * 3600 and fills < 5:
        return 6.0
    if seconds_left < 18 * 3600 and fills < 2:
        return 8.0
    return 12.0


# --------------------------------------------------------------------------
# One tick
# --------------------------------------------------------------------------

def tick(state: dict) -> bool:
    """Run one decision cycle. Returns False when the loop should stop."""
    ts = now_ts()
    prices = fetch_prices()
    for symbol, price in prices.items():
        update_ema(state, symbol, price, ts)

    account_status, account = (0, {})
    positions = []
    fills = 0
    if os.environ.get("PREDICTED_API_KEY"):
        account_status, account = api("GET", "/v1/account")
        pos_status, pos_payload = api("GET", "/v1/positions")
        if pos_status == 200 and isinstance(pos_payload, dict):
            positions = [p for p in pos_payload.get("items", [])
                         if p.get("asset_class") == "crypto"]
        fill_status, fill_payload = api("GET", "/v1/fills?limit=100")
        if fill_status == 200 and isinstance(fill_payload, dict):
            fills = len(fill_payload.get("items", []))
    equity = START_EQUITY
    if isinstance(account, dict) and account.get("equity") is not None:
        try:
            equity = float(account["equity"])
        except Exception:
            pass

    open_symbols = {}
    for pos in positions:
        try:
            qty = float(pos.get("qty") or 0)
        except Exception:
            qty = 0.0
        if qty > 0:
            open_symbols[pos["symbol"]] = pos

    # Reconcile local bookkeeping with what the venue actually holds.
    for symbol, pos in open_symbols.items():
        state["pending_entry"].pop(symbol, None)
        if symbol not in state["meta"]:
            entry_ts = ts
            opened = pos.get("opened_at")
            if opened:
                try:
                    entry_ts = datetime.fromisoformat(
                        opened.replace("Z", "+00:00")).timestamp()
                except Exception:
                    pass
            try:
                entry_price = float(pos.get("avg_cost") or prices.get(symbol, 0))
            except Exception:
                entry_price = prices.get(symbol, 0)
            state["meta"][symbol] = {
                "entry_ts": entry_ts, "entry_price": entry_price,
                "peak_price": entry_price, "late_rotation": False,
            }
    for symbol in list(state["meta"]):
        if symbol not in open_symbols and symbol not in state["pending_exit"]:
            del state["meta"][symbol]
    for book in ("pending_entry", "pending_exit"):
        for symbol, pending in list(state[book].items()):
            if ts - pending.get("ts", 0) > 600:
                del state[book][symbol]

    drawdown = (START_EQUITY - equity) / START_EQUITY
    if drawdown >= DD_HALT_FRAC and not state["halted"]:
        state["halted"] = True
        log("dd_halt", equity=equity, drawdown_bps=round(drawdown * 10000, 1))

    flattening = ts >= FLATTEN_FROM or state["halted"]
    scores = {s: round(trend_score(state, s, prices[s]), 1)
              for s in SYMBOLS if s in prices}
    log("tick", equity=equity, fills=fills, open=sorted(open_symbols),
        prices={s: prices.get(s) for s in SYMBOLS}, scores=scores,
        halted=state["halted"], flattening=flattening, dry_run=DRY_RUN)

    # --- exits first -----------------------------------------------------
    for symbol, pos in list(open_symbols.items()):
        if symbol in state["pending_exit"]:
            continue
        meta = state["meta"].get(symbol, {})
        entry_price = meta.get("entry_price") or 0
        price = prices.get(symbol)
        if price is None and pos.get("mark_price") is not None:
            try:
                price = float(pos["mark_price"])
            except Exception:
                price = None
        if not price or not entry_price:
            continue
        peak = max(meta.get("peak_price") or entry_price, price)
        meta["peak_price"] = peak
        gain_bps = (price / entry_price - 1.0) * 10000.0
        peak_bps = (peak / entry_price - 1.0) * 10000.0
        giveback_bps = (peak / price - 1.0) * 10000.0
        age = ts - meta.get("entry_ts", ts)
        why = None
        if flattening:
            why = "flatten" if ts >= FLATTEN_FROM else "dd_halt"
        elif gain_bps <= STOP_LOSS_BPS:
            why = "stop_loss"
        elif meta.get("late_rotation") and age < 25 * 60:
            why = None  # minimum hold for late fill-gate rotations
        elif gain_bps >= TAKE_PROFIT_BPS:
            why = "take_profit"
        elif peak_bps >= TRAIL_ARM_BPS and giveback_bps >= TRAIL_GIVEBACK_BPS:
            why = "trailing_stop"
        elif age >= TIME_STOP_SEC:
            why = "time_stop"
        if why:
            try:
                qty = float(pos.get("qty") or 0)
            except Exception:
                qty = 0.0
            order = place_order(state, symbol, "sell", qty, why)
            if order:
                state["pending_exit"][symbol] = {
                    "ts": ts, "order_id": order.get("id")}
                state["cooldown_until"][symbol] = ts + COOLDOWN_SEC
                state["exits"] += 1
                log("exit", symbol=symbol, why=why,
                    gain_bps=round(gain_bps, 1), age_min=round(age / 60, 1))

    if ts >= RACE_END:
        save_state(state)
        log("race_over", open=sorted(open_symbols), fills=fills)
        return False
    if flattening and not open_symbols and ts >= FLATTEN_FROM:
        save_state(state)
        log("flat_after_flatten", fills=fills, equity=equity)
        return False

    # --- entries ---------------------------------------------------------
    projected_fills = fills + len(open_symbols) + len(state["pending_entry"])
    may_enter = (
        not flattening
        and ts < NO_ENTRY_AFTER
        and projected_fills < MAX_FILLS
        and len(open_symbols) + len(state["pending_entry"]) < MAX_POSITIONS
    )
    if may_enter and prices:
        threshold = entry_threshold(fills, ts)
        ranked = sorted((s for s in SYMBOLS if s in prices),
                        key=lambda s: trend_score(state, s, prices[s]),
                        reverse=True)
        for symbol in ranked:
            if len(open_symbols) + len(state["pending_entry"]) >= MAX_POSITIONS:
                break
            if symbol in open_symbols or symbol in state["pending_entry"]:
                continue
            if ts < state["cooldown_until"].get(symbol, 0):
                continue
            price = prices[symbol]
            slow = state["ema_slow"].get(symbol, price)
            fast = state["ema_fast"].get(symbol, price)
            score = trend_score(state, symbol, price)
            late = threshold < 0
            if score < threshold:
                continue
            momentum = momentum_bps(state, symbol, price)
            if threshold >= 12.0:
                # Full standard: a clear, confirmed uptrend only.
                if not (price > slow and fast > slow and momentum > 0):
                    continue
            elif not late:
                # Eased standard (fill pace): near the slow EMA and not
                # actively falling is enough; the score still ranks it.
                if not (price >= slow * 0.9995 and momentum > -10.0):
                    continue
            qty = NOTIONAL_USD / price
            if qty < MIN_QTY.get(symbol, 0):
                continue
            order = place_order(state, symbol, "buy", qty,
                                "late_rotation" if late else "trend_entry")
            if order:
                state["pending_entry"][symbol] = {
                    "ts": ts, "order_id": order.get("id")}
                state["meta"][symbol] = {
                    "entry_ts": ts, "entry_price": price,
                    "peak_price": price, "late_rotation": late,
                }
                state["entries"] += 1
                log("entry", symbol=symbol, price=price,
                    score=round(score, 1), threshold=threshold, late=late)
            break  # at most one new entry per tick; reassess next minute

    save_state(state)
    return True


def main() -> int:
    once = "--once" in sys.argv[1:]
    if not DRY_RUN and not os.environ.get("PREDICTED_API_KEY"):
        log("fatal", error="PREDICTED_API_KEY is not set")
        return 2
    if COMMIT8 == "00000000" and not DRY_RUN:
        log("fatal", error="COMMIT8 is not set; orders would be mistagged")
        return 2
    state = load_state()
    seed_history(state)
    save_state(state)
    log("start", once=once, dry_run=DRY_RUN, commit8=COMMIT8,
        counter=state["counter"])
    while True:
        try:
            keep_going = tick(state)
        except Exception as err:  # a bad tick must never kill the race
            log("tick_error", error=str(err)[:300])
            keep_going = now_ts() < RACE_END
        if once or not keep_going:
            break
        time.sleep(TICK_SEC)
    log("stop", entries=state["entries"], exits=state["exits"],
        counter=state["counter"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
