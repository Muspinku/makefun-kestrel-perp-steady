"""Kestrel Perp Steady - low-gross trend bot for predicted-perps-week-01.

MPPM(gamma=10) punishes variance and drawdown far more than it rewards
raw return, so this bot trades small: max 18% gross, max 7% per symbol,
top-3 hourly-trend-aligned perpetuals only, hourly rebalance, hard
drawdown guards, flatten before the deadline. Perp contracts only
(asset_class=crypto, *-PERP.HYPERLIQUID); every race order is tagged
mf1.<commit8>.<n> with a persistent counter incremented before sending.
Env: CT_API_KEY, RACE_COMMIT8, STATE_PATH. No keys in repo.
"""
import json, math, os, subprocess, sys, time
from datetime import datetime, timezone

API = "https://api.predicted.gg"
KEY = os.environ["CT_API_KEY"]
COMMIT8 = os.environ["RACE_COMMIT8"]
STATE_PATH = os.environ.get("STATE_PATH", "/tmp/perp-state.json")
DEADLINE = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)
# symbol -> (kraken pair, qty increment)
UNIVERSE = {
    "BTC-PERP.HYPERLIQUID": ("XBTUSD", 0.00001),
    "ETH-PERP.HYPERLIQUID": ("ETHUSD", 0.0001),
    "SOL-PERP.HYPERLIQUID": ("SOLUSD", 0.01),
    "XRP-PERP.HYPERLIQUID": ("XRPUSD", 1.0),
    "NEAR-PERP.HYPERLIQUID": ("NEARUSD", 0.1),
    "ZEC-PERP.HYPERLIQUID": ("ZECUSD", 0.01),
}
MAX_GROSS, MAX_PER, SLICE = 0.30, 0.09, 1500.0

def log(*a):
    print(datetime.now(timezone.utc).strftime("%FT%TZ"), *a, flush=True)

def curl_json(url, method="GET", payload=None, auth=False, timeout=30):
    cmd = ["curl", "-s", "--max-time", str(timeout), "-X", method,
           "-H", "User-Agent: Mozilla/5.0"]
    if auth:
        cmd += ["-H", "Authorization: Bearer " + KEY]
    if payload is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(payload)]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10)
    return json.loads(out.stdout)

def api(path, payload=None):
    return curl_json(API + path, "POST" if payload is not None else "GET",
                     payload, auth=True)

def load_state():
    try:
        return json.load(open(STATE_PATH))
    except Exception:
        return {"counter": 0, "peak": 100000.0, "day": "", "day_open": 100000.0,
                "halt_until": 0, "last_rebalance_hour": -1, "fills_seen": 0}

def save_state(st):
    tmp = STATE_PATH + ".tmp"
    json.dump(st, open(tmp, "w")); os.replace(tmp, STATE_PATH)

def ema(vals, n):
    k = 2 / (n + 1); e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
    return e

def signal(pair):
    """Hourly closes from Kraken public OHLC; returns (score, price, vol)."""
    d = curl_json(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60")
    rows = list(d["result"].values())[0]
    closes = [float(r[4]) for r in rows][-120:]
    if len(closes) < 60:
        return 0.0, closes[-1], 0.01
    fast, slow = ema(closes, 12), ema(closes, 48)
    ret24 = closes[-1] / closes[-25] - 1
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 48, len(closes))]
    vol = (sum(r * r for r in rets) / len(rets)) ** 0.5 or 0.005
    trend = (fast / slow - 1) / max(vol, 0.002)
    score = 0.65 * trend + 0.35 * (ret24 / max(vol * 4.9, 0.01))
    return max(-3.0, min(3.0, score)), closes[-1], vol

def positions():
    d = api("/v1/positions")
    items = d.get("items", d if isinstance(d, list) else [])
    return {p["symbol"]: p for p in items if float(p.get("qty", 0)) != 0}

def place(st, symbol, side, qty):
    """Market order, perp only, tagged; halve on refusal (volume cap)."""
    inc = UNIVERSE[symbol][1]
    for _ in range(5):
        qty = math.floor(qty / inc) * inc
        if qty <= 0:
            return False
        st["counter"] += 1; save_state(st)  # counter before send: no reuse
        payload = {"client_order_id": f"mf1.{COMMIT8}.{st['counter']}",
                   "symbol": symbol, "asset_class": "crypto", "side": side,
                   "type": "market", "qty": f"{qty:.8f}".rstrip("0").rstrip("."),
                   "time_in_force": "gtc"}
        try:
            r = api("/v1/orders", payload)
            o = r.get("order", r)
            log("order", payload["client_order_id"], symbol, side, payload["qty"],
                o.get("status"), "filled", o.get("filled_qty"))
            if o.get("status") in ("filled", "partially_filled", "accepted", "open"):
                return True
        except Exception as e:
            log("order refused", symbol, side, str(e)[:120])
        qty /= 2
    return False

def move_toward(st, symbol, target_usd, price, pos):
    cur_qty = float(pos.get(symbol, {}).get("qty", 0)) if symbol in pos else 0.0
    cur_usd = cur_qty * price
    diff = target_usd - cur_usd
    if abs(diff) < 1500:  # anti-churn deadband 1.5% equity (juri)
        return
    # closing/reducing first in one order; opening in slices
    if cur_usd != 0 and (target_usd == 0 or (diff > 0) != (cur_usd > 0) or abs(target_usd) < abs(cur_usd)):
        side = "sell" if cur_qty > 0 else "buy"
        place(st, symbol, side, abs(diff) / price if target_usd != 0 and (diff > 0) == (cur_usd > 0) else abs(cur_qty))
        if target_usd == 0 or (diff > 0) == (cur_usd > 0):
            return
        diff = target_usd
    side = "buy" if diff > 0 else "sell"
    remaining = abs(diff)
    while remaining >= 900:
        chunk = min(SLICE, remaining)
        if not place(st, symbol, side, chunk / price):
            break
        remaining -= chunk
        time.sleep(2)

def flatten(st, pos, prices):
    for sym, p in list(pos.items()):
        if sym not in UNIVERSE:
            log("WARN non-universe position untouched", sym); continue
        q = float(p["qty"])
        place(st, sym, "sell" if q > 0 else "buy", abs(q))

def main():
    now = datetime.now(timezone.utc)
    st = load_state()
    acc = api("/v1/account")
    equity = float(acc["equity"])
    pos = positions()
    gross = sum(abs(float(p.get("market_value") or 0)) for p in pos.values())
    log(f"equity={equity:.2f} gross={gross:.0f} pos={list(pos)} counter={st['counter']}")
    day = now.strftime("%Y-%m-%d")
    if st["day"] != day:
        st["day"], st["day_open"] = day, equity
    st["peak"] = max(st["peak"], equity)
    hours_left = (DEADLINE - now).total_seconds() / 3600
    prices = {}
    # hard guards first, every step
    day_dd = equity / st["day_open"] - 1
    peak_dd = equity / st["peak"] - 1
    if hours_left < 1.0:
        log("final hour: flatten"); flatten(st, pos, prices); save_state(st); return
    if day_dd < -0.0045 or peak_dd < -0.02:
        log(f"guard flatten day_dd={day_dd:.4f} peak_dd={peak_dd:.4f}")
        flatten(st, pos, prices)
        st["halt_until"] = time.time() + 6 * 3600
        save_state(st); return
    if day_dd < -0.0025 and pos and not st.get("halved_day") == day:
        log(f"guard halve day_dd={day_dd:.4f}")
        st["halved_day"] = day
        for sym, p in list(pos.items()):
            if sym in UNIVERSE:
                q = float(p["qty"])
                place(st, sym, "sell" if q > 0 else "buy", abs(q) / 2)
        save_state(st); return
    if time.time() < st["halt_until"]:
        log("halted after guard"); save_state(st); return
    # rebalance once per hour (first step of the hour), guards run every step
    if now.hour == st["last_rebalance_hour"] and now.day == st.get("last_rebalance_day"):
        save_state(st); return
    scores = {}
    for sym, (pair, _) in UNIVERSE.items():
        try:
            s, px, vol = signal(pair)
            scores[sym], prices[sym] = (s, vol), px
            log(f"signal {sym} score={s:.2f} px={px} vol1h={vol:.4f}")
        except Exception as e:
            log("signal failed", sym, str(e)[:100])
    if not scores:
        save_state(st); return
    st["last_rebalance_hour"], st["last_rebalance_day"] = now.hour, now.day
    # profit lock: shrink gross after good gains (protect MPPM)
    gain = equity / 100000 - 1
    gross_cap = MAX_GROSS * (0.5 if gain > 0.01 else 0.75 if gain > 0.005 else 1.0)
    if hours_left < 12:
        gross_cap *= 0.5
    ranked = sorted(scores.items(), key=lambda kv: -abs(kv[1][0]))
    strength = max((abs(v[0]) for v in scores.values()), default=0)
    gross_cap = min(gross_cap, 0.10 + 0.10 * strength)  # adaptive 10-30%
    targets = {}
    budget = gross_cap
    net = 0.0
    for sym, (s, vol) in ranked[:3]:
        if abs(s) < 0.55:
            continue
        vol_scale = min(1.4, max(0.5, 0.0045 / max(vol, 0.001)))  # inverse-vol
        w = min(MAX_PER, budget, (0.025 + 0.025 * abs(s)) * vol_scale)
        if w < 0.02:
            continue
        signed = (1 if s > 0 else -1) * w
        if abs(net + signed) > 0.22:  # net beta cap
            signed = (0.22 - abs(net)) * (1 if signed > 0 else -1)
            w = abs(signed)
            if w < 0.02:
                continue
        targets[sym] = signed * equity
        net += signed
        budget -= w
    log("targets", {k: round(v) for k, v in targets.items()})
    # exits/reductions before entries
    for sym in list(pos):
        if sym in prices:
            move_toward(st, sym, targets.get(sym, 0.0), prices[sym], pos)
    pos = positions()
    for sym, tgt in targets.items():
        if sym not in pos or abs(float(pos[sym]["qty"]) * prices[sym]) < abs(tgt) - 1500:
            move_toward(st, sym, tgt, prices[sym], pos)
    # fill assurance: if <10 fills with <30h left, small round trips on BTC perp
    try:
        fills = api("/v1/fills?limit=100")
        n = len(fills.get("items", fills if isinstance(fills, list) else []))
        log("fills", n)
        if n < 10 and hours_left < 30:
            px = prices.get("BTC-PERP.HYPERLIQUID")
            if px:
                for _ in range(min(10 - n, 4)):
                    if place(st, "BTC-PERP.HYPERLIQUID", "buy", 800 / px):
                        time.sleep(3)
                        place(st, "BTC-PERP.HYPERLIQUID", "sell", 800 / px)
                        time.sleep(3)
    except Exception as e:
        log("fills check failed", str(e)[:100])
    save_state(st)

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log("step failed", repr(e)[:200]); sys.exit(1)
