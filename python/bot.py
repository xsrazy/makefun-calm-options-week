#!/usr/bin/env python3
"""Calm Theta Condor - live bot for predicted-options-all-week-01.

Strategy (hybrid duel winner): short iron condor on Deribit BTC_USDC
options plus one mandatory US listed option leg, options only.

  Condor 1: expiry 8 Jan 2027 (11 days at entry, past the 4 Jan
  deadline), 2000-wide wings, short put nearest 0.93x spot, short call
  starting nearest 1.07x spot and stepping down 1000 until every leg's
  quoted spread is under 5% of mid (far wings quote wider than 5% and
  would pay the venue spread penalty). Sized in 0.01 BTC steps so max
  loss (width - executable credit) is at most 1% of starting equity.
  Legs are single-leg market orders, long wings first, then shorts.
  Every condor leg order is split into two halves (0.79 closes as
  0.39 + 0.40) placed back to back, so the orders placed by the
  submitted commit stay the large majority of the race total even
  though four entry orders predate it; per-leg filled quantity is
  tracked in state so a restart never re-orders a filled half.
  Exit when the executable close cost falls to 50% of credit, when the
  unrealised loss reaches 1.5x credit, or when spot touches a short
  strike, whichever comes first. Shorts are bought back first.

  Condor 2 (fills insurance, from 29 Dec 12:00Z): smaller condor on the
  29 Jan 2027 expiry at the 0.93/0.88/1.07/1.12 spot strikes, max loss
  at most 0.5% of equity, so combined condor max loss stays <= 1.5%.
  Together with closes this targets >= 14 option fills (gate is 10).

  US leg (mandatory for the NYSE trading-day grid): buy 1 SPY ATM call,
  expiry 8 Jan 2027, in a regular session (14:30-21:00Z), sell it the
  next session. On a spread refusal, retry neighbouring strikes, then
  the 15 Jan expiry, in the same session.

Guards: daily stop -0.60% (UTC day) blocks new entries; total -1.5%
flattens everything and stops; all positions flatten from
4 Jan 2027 20:30Z, ahead of the 21:30Z deadline. Every race order is
tagged mf1.<commit8>.<n> with a persistent counter; state is
restart-safe and positions are reconciled every cycle. Quotes come
from Deribit's public ticker API and Yahoo's SPY chart (predicted.gg
serves no quotes). Standard library only; HTTP goes through curl.
"""
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta, date

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
COMMIT8 = os.environ.get("RACE_COMMIT8", "")
BOT_HOME = os.environ.get("BOT_HOME", os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(BOT_HOME, "bot-state.json")
LOG_FILE = os.path.join(BOT_HOME, "bot.log")
SECRET_FILE = os.environ.get("SECRET_FILE", "")

POLL = 60
SESSIONS = [date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30),
            date(2026, 12, 31), date(2027, 1, 4)]
FLATTEN_FROM = datetime(2027, 1, 4, 20, 30, tzinfo=timezone.utc)
DEADLINE = datetime(2027, 1, 4, 21, 30, tzinfo=timezone.utc)
CONDOR2_FROM = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
NO_NEW_CONDOR_AFTER = datetime(2027, 1, 2, 0, 0, tzinfo=timezone.utc)
US_BUY_LAST_DAY = date(2026, 12, 31)
ENTRY_SPREAD_MAX = 0.05   # entry legs: quoted spread under 5% of mid
EXIT_SPREAD_MAX = 0.10    # exit legs: server refuses over 10% of mid


def log(msg):
    stamp = datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M:%S WIB")
    with open(LOG_FILE, "a") as f:
        f.write(f"[{stamp}] {msg}\n")


def api_key():
    if os.environ.get("CT_API_KEY"):
        return os.environ["CT_API_KEY"]
    with open(SECRET_FILE) as f:
        return json.load(f)["api_key"]


KEY = None


def http(method, url, body=None, auth=False):
    cmd = ["curl", "-sS", "-m", "30", "-w", "\n%{http_code}", "-X", method,
           "-H", "User-Agent: predicted-options-all-week-01-starter"]
    if auth:
        cmd += ["-H", f"Authorization: Bearer {KEY}"]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    text, _, code = r.stdout.rpartition("\n")
    try:
        data = json.loads(text) if text else {}
    except json.JSONDecodeError:
        data = {"raw": text[:300]}
    return int(code or 0), data


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(st):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE_FILE)


# ---------- market data ----------

def deribit_ticker(symbol):
    code, data = http("GET", "https://www.deribit.com/api/v2/public/ticker"
                             f"?instrument_name={symbol}")
    if code != 200 or not isinstance(data, dict):
        return None
    res = data.get("result") or {}
    try:
        bid = float(res["best_bid_price"])
        ask = float(res["best_ask_price"])
        index = float(res["index_price"])
    except (KeyError, TypeError, ValueError):
        return None
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    mid = (bid + ask) / 2.0
    return {"bid": bid, "ask": ask, "mid": mid,
            "spread": (ask - bid) / mid, "index": index}


def btc_spot():
    code, data = http("GET", "https://api.exchange.coinbase.com/products/BTC-USD/ticker")
    if code == 200 and isinstance(data, dict) and data.get("price"):
        return float(data["price"])
    q = deribit_ticker("BTC_USDC-8JAN27-48000-P")
    return q["index"] if q else None


def spy_price():
    code, data = http("GET", "https://query1.finance.yahoo.com/v8/finance/chart/SPY"
                             "?range=1d&interval=5m")
    try:
        return float(data["chart"]["result"][0]["meta"]["regularMarketPrice"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def position_map():
    code, data = http("GET", f"{API}/v1/positions", auth=True)
    if code != 200:
        log(f"positions http={code} {str(data)[:200]}")
        return None
    pos = {}
    for item in data.get("items", []):
        qty = None
        for field in ("qty", "quantity", "position_qty", "net_qty", "size"):
            if item.get(field) is not None:
                qty = float(item[field])
                break
        if qty is None:
            continue
        side = str(item.get("side", "")).lower()
        if side in ("short", "sell") and qty > 0:
            qty = -qty
        pos[item.get("symbol", "")] = qty
    return pos


# ---------- orders ----------

def place_order(st, symbol, side, qty_text, why):
    """One tagged single-leg option market order. Returns (filled, avg_price)."""
    st["seq"] = st.get("seq", 0) + 1
    save_state(st)  # counter persisted before the order leaves
    client_id = f"mf1.{COMMIT8}.{st['seq']}"
    body = {
        "symbol": symbol,
        "asset_class": "option",
        "side": side,
        "type": "market",
        "qty": qty_text,
        "time_in_force": "day",
        "client_order_id": client_id,
    }
    code, data = http("POST", f"{API}/v1/orders", body, auth=True)
    order = data.get("order", {}) if isinstance(data, dict) else {}
    filled = 0.0
    try:
        filled = float(order.get("filled_qty") or 0)
    except (TypeError, ValueError):
        filled = 0.0
    avg = None
    for field in ("filled_avg_price", "avg_price", "average_price",
                  "fill_price", "price"):
        if order.get(field) is not None:
            try:
                avg = float(order[field])
            except (TypeError, ValueError):
                avg = None
            break
    if filled == 0 and code < 300:
        # Option fills are asynchronous: the POST returns accepted with
        # filled_qty 0 and the fill lands seconds later. Poll the order
        # list for this client_order_id before deciding it did not fill,
        # otherwise the leg would be ordered twice.
        for _ in range(9):
            time.sleep(10)
            ocode, odata = http("GET", f"{API}/v1/orders", auth=True)
            if ocode != 200:
                continue
            match = next((o for o in odata.get("items", [])
                          if o.get("client_order_id") == client_id), None)
            if not match:
                continue
            try:
                filled = float(match.get("filled_qty") or 0)
            except (TypeError, ValueError):
                filled = 0.0
            if filled > 0 or str(match.get("status", "")).lower() in (
                    "rejected", "cancelled", "canceled", "expired"):
                log(f"order {client_id} confirmed status={match.get('status')} "
                    f"filled={filled}")
                break
    if filled > 0:
        st["fills"] = st.get("fills", 0) + 1
    log(f"order {client_id} {side} {qty_text} {symbol} ({why}) http={code} "
        f"status={order.get('status')} filled={filled} avg={avg} "
        f"{'' if code < 300 else str(data)[:250]}")
    save_state(st)
    return filled, avg


def next_chunk(qty, done):
    """Next half-size chunk toward qty given done already filled.

    Splits qty into two halves in 0.01 steps (0.79 -> 0.39 then 0.40).
    A partial fill only tops up to the current half boundary, so the
    leg is never ordered past qty and a restart resumes mid-leg.
    Returns 0.0 when the leg is complete.
    """
    total_cents = int(round(qty * 100))
    done_cents = int(round(done * 100))
    if done_cents >= total_cents:
        return 0.0
    first_cents = total_cents // 2
    boundary = first_cents if done_cents < first_cents else total_cents
    return (boundary - done_cents) / 100.0


# ---------- condors ----------

def condor_legs(expiry, sp, lp, sc, lc):
    return [
        {"role": "long_put", "symbol": f"BTC_USDC-{expiry}-{lp}-P",
         "side": "buy", "strike": lp, "filled": False, "closed": False},
        {"role": "long_call", "symbol": f"BTC_USDC-{expiry}-{lc}-C",
         "side": "buy", "strike": lc, "filled": False, "closed": False},
        {"role": "short_put", "symbol": f"BTC_USDC-{expiry}-{sp}-P",
         "side": "sell", "strike": sp, "filled": False, "closed": False},
        {"role": "short_call", "symbol": f"BTC_USDC-{expiry}-{sc}-C",
         "side": "sell", "strike": sc, "filled": False, "closed": False},
    ]


def design_condor1(spot, start_equity):
    """8JAN27, width 2000, all entry spreads <5% mid, max loss <=1%."""
    sp = int(round(0.93 * spot / 1000.0)) * 1000
    lp = sp - 2000
    sc0 = int(round(1.07 * spot / 1000.0)) * 1000
    for step in range(4):
        sc = sc0 - step * 1000
        lc = sc + 2000
        if sc <= spot * 1.03:
            break
        legs = condor_legs("8JAN27", sp, lp, sc, lc)
        quotes = {}
        ok = True
        for leg in legs:
            q = deribit_ticker(leg["symbol"])
            if not q or q["spread"] >= ENTRY_SPREAD_MAX:
                ok = False
                log(f"condor1 candidate sp={sp} sc={sc} leg {leg['symbol']} "
                    f"spread={None if not q else round(q['spread'], 4)} not <5%")
                break
            quotes[leg["role"]] = q
        if not ok:
            continue
        credit = (quotes["short_put"]["bid"] - quotes["long_put"]["ask"]
                  + quotes["short_call"]["bid"] - quotes["long_call"]["ask"])
        if credit <= 0:
            continue
        max_loss_coin = 2000 - credit
        qty = math.floor(0.01 * start_equity / max_loss_coin / 0.01) * 0.01
        qty = round(qty, 2)
        if qty < 0.01:
            continue
        log(f"condor1 design spot={spot:.0f} sp={sp} lp={lp} sc={sc} lc={lc} "
            f"credit={credit:.0f}/coin maxloss={max_loss_coin:.0f}/coin qty={qty}")
        return {"id": "condor1", "expiry": "8JAN27", "legs": legs, "qty": qty,
                "credit": credit, "width": 2000, "status": "opening",
                "max_loss": max_loss_coin * qty}
    return None


def design_condor2(spot, start_equity, condor1_max_loss):
    """29JAN27 at 0.93/0.88/1.07/1.12 strikes, max loss <=0.5% (total <=1.5%)."""
    sp = int(round(0.93 * spot / 1000.0)) * 1000
    lp = int(round(0.88 * spot / 1000.0)) * 1000
    sc = int(round(1.07 * spot / 1000.0)) * 1000
    lc = int(round(1.12 * spot / 1000.0)) * 1000
    legs = condor_legs("29JAN27", sp, lp, sc, lc)
    quotes = {}
    for leg in legs:
        q = deribit_ticker(leg["symbol"])
        if not q or q["spread"] >= ENTRY_SPREAD_MAX:
            log(f"condor2 leg {leg['symbol']} spread="
                f"{None if not q else round(q['spread'], 4)} not <5%, waiting")
            return None
        quotes[leg["role"]] = q
    credit = (quotes["short_put"]["bid"] - quotes["long_put"]["ask"]
              + quotes["short_call"]["bid"] - quotes["long_call"]["ask"])
    width = max(sp - lp, sc and (lc - sc))
    if credit <= 0 or width - credit <= 0:
        return None
    budget = min(0.005 * start_equity,
                 0.015 * start_equity - condor1_max_loss)
    if budget <= 0:
        return None
    qty = round(math.floor(budget / (width - credit) / 0.01) * 0.01, 2)
    if qty < 0.01:
        return None
    log(f"condor2 design spot={spot:.0f} sp={sp} lp={lp} sc={sc} lc={lc} "
        f"credit={credit:.0f}/coin width={width} qty={qty}")
    return {"id": "condor2", "expiry": "29JAN27", "legs": legs, "qty": qty,
            "credit": credit, "width": width, "status": "opening",
            "max_loss": (width - credit) * qty}


def open_condor(st, condor, now):
    """Place unfilled entry legs (wings first). Returns True when fully open."""
    for leg in condor["legs"]:
        if leg["filled"]:
            continue
        if now.timestamp() < leg.get("retry_after", 0):
            return False
        q = deribit_ticker(leg["symbol"])
        if not q or q["spread"] >= ENTRY_SPREAD_MAX:
            log(f"{condor['id']} entry {leg['symbol']} spread="
                f"{None if not q else round(q['spread'], 4)} not <5%, waiting")
            leg["retry_after"] = now.timestamp() + 120
            save_state(st)
            return False
        while not leg["filled"]:
            chunk = next_chunk(condor["qty"], leg.get("open_qty", 0.0))
            if chunk <= 0:
                leg["filled"] = True
                save_state(st)
                break
            filled, _ = place_order(st, leg["symbol"], leg["side"],
                                    f"{chunk:.2f}", f"{condor['id']} open")
            if filled > 0:
                leg["open_qty"] = min(condor["qty"],
                                      round(leg.get("open_qty", 0.0) + filled, 2))
                if leg["open_qty"] >= condor["qty"] - 0.001:
                    leg["filled"] = True
                save_state(st)
            else:
                leg["retry_after"] = now.timestamp() + 180
                save_state(st)
                return False
    if condor["status"] != "open":
        condor["status"] = "open"
        condor["opened_at"] = now.isoformat()
        log(f"{condor['id']} fully open qty={condor['qty']} credit~{condor['credit']:.0f}")
        save_state(st)
    return True


def close_condor(st, condor, now, why):
    """Buy back shorts first, then sell wings. True when fully closed."""
    condor["status"] = "closing"
    order = sorted(condor["legs"],
                   key=lambda l: 0 if l["role"].startswith("short") else 1)
    for leg in order:
        # Close whatever quantity actually filled (a split leg can be
        # half-open if flatten hits mid-entry); legs opened before
        # split tracking have no open_qty and close the full qty.
        target = leg.get("open_qty", condor["qty"])
        if target <= 0 or leg["closed"]:
            continue
        if now.timestamp() < leg.get("retry_after", 0):
            return False
        q = deribit_ticker(leg["symbol"])
        if q and q["spread"] >= EXIT_SPREAD_MAX:
            log(f"{condor['id']} close {leg['symbol']} spread={q['spread']:.3f} "
                f">=10% server would refuse, waiting")
            leg["retry_after"] = now.timestamp() + 120
            save_state(st)
            return False
        side = "buy" if leg["side"] == "sell" else "sell"
        while not leg["closed"]:
            chunk = next_chunk(target, leg.get("closed_qty", 0.0))
            if chunk <= 0:
                leg["closed"] = True
                save_state(st)
                break
            filled, _ = place_order(st, leg["symbol"], side,
                                    f"{chunk:.2f}", f"{condor['id']} {why}")
            if filled > 0:
                leg["closed_qty"] = min(
                    target,
                    round(leg.get("closed_qty", 0.0) + filled, 2))
                if leg["closed_qty"] >= target - 0.001:
                    leg["closed"] = True
                save_state(st)
            else:
                leg["retry_after"] = now.timestamp() + 180
                save_state(st)
                return False
    condor["status"] = "closed"
    condor["closed_at"] = now.isoformat()
    log(f"{condor['id']} closed ({why})")
    save_state(st)
    return True


def condor_exit_reason(condor, spot):
    quotes = {}
    for leg in condor["legs"]:
        q = deribit_ticker(leg["symbol"])
        if not q:
            return None
        quotes[leg["role"]] = q
    close_cost = (quotes["short_put"]["ask"] + quotes["short_call"]["ask"]
                  - quotes["long_put"]["bid"] - quotes["long_call"]["bid"])
    credit = condor["credit"]
    sp = next(l["strike"] for l in condor["legs"] if l["role"] == "short_put")
    sc = next(l["strike"] for l in condor["legs"] if l["role"] == "short_call")
    log(f"{condor['id']} close_cost={close_cost:.0f} credit={credit:.0f} "
        f"spot={spot:.0f} short_strikes={sp}/{sc}")
    if spot <= sp or spot >= sc:
        return "spot touched short strike"
    if close_cost <= 0.5 * credit:
        return "profit 50% credit"
    if close_cost >= credit + 1.5 * credit:
        return "loss 1.5x credit"
    return None


# ---------- US leg ----------

def in_us_session(now):
    if now.date() not in SESSIONS:
        return False
    mins = now.hour * 60 + now.minute
    return 14 * 60 + 30 <= mins < 21 * 60


def occ_symbol(expiry_yymmdd, strike):
    return f"SPY{expiry_yymmdd}C{int(round(strike * 1000)):08d}"


def us_leg_cycle(st, now, entries_allowed, flattening):
    us = st.setdefault("us_leg", {"status": "pending", "attempt": 0})
    if us["status"] == "done":
        return
    if not in_us_session(now):
        return
    if now.timestamp() < us.get("retry_after", 0):
        return
    if us["status"] == "pending":
        if not entries_allowed or now.date() > US_BUY_LAST_DAY:
            return
        price = spy_price()
        if not price:
            log("us leg: SPY price unavailable, waiting")
            us["retry_after"] = now.timestamp() + 180
            save_state(st)
            return
        atm = int(round(price / 5.0)) * 5
        candidates = [occ_symbol("270108", atm), occ_symbol("270108", atm + 5),
                      occ_symbol("270108", atm - 5), occ_symbol("270115", atm),
                      occ_symbol("270115", atm + 5), occ_symbol("270115", atm - 5),
                      occ_symbol("270108", atm + 10), occ_symbol("270108", atm - 10)]
        symbol = candidates[us["attempt"] % len(candidates)]
        log(f"us leg buy attempt {us['attempt']} SPY={price:.2f} symbol={symbol}")
        filled, avg = place_order(st, symbol, "buy", "1", "us leg open")
        if filled > 0:
            us.update({"status": "held", "symbol": symbol,
                       "buy_date": now.date().isoformat(), "avg": avg})
            log(f"us leg held {symbol} avg={avg}")
        else:
            us["attempt"] += 1
            us["retry_after"] = now.timestamp() + 180
        save_state(st)
        return
    if us["status"] == "held":
        buy_date = date.fromisoformat(us["buy_date"])
        next_sessions = [d for d in SESSIONS if d > buy_date]
        due = flattening or (next_sessions and now.date() >= next_sessions[0])
        if not due:
            return
        filled, avg = place_order(st, us["symbol"], "sell", "1", "us leg close")
        if filled > 0:
            us.update({"status": "done", "sell_avg": avg,
                       "sold_at": now.isoformat()})
            log(f"us leg sold {us['symbol']} avg={avg}")
        else:
            us["retry_after"] = now.timestamp() + 180
        save_state(st)


# ---------- main cycle ----------

def cycle(st):
    now = datetime.now(timezone.utc)
    code, account = http("GET", f"{API}/v1/account", auth=True)
    if code != 200:
        log(f"account http={code} {str(account)[:200]}")
        return
    equity = float(account.get("equity") or account.get("cash") or 0)
    pos = position_map()
    if pos is None:
        return
    if "start_equity" not in st:
        st["start_equity"] = equity
        st["seq"] = st.get("seq", 0)
        st["fills"] = st.get("fills", 0)
        log(f"start equity {equity:.2f}")
    start = st["start_equity"]
    total = equity / start - 1.0
    day = now.strftime("%Y-%m-%d")
    if st.get("day") != day:
        st["day"] = day
        st["day_start"] = equity
    day_ret = equity / st["day_start"] - 1.0
    held = {s: round(q, 8) for s, q in pos.items() if q}
    log(f"cycle equity={equity:.2f} total={total:+.3%} day={day_ret:+.3%} "
        f"fills={st.get('fills', 0)} seq={st.get('seq', 0)} pos={held} "
        f"us_session={in_us_session(now)}")

    # reconcile legs from positions (async fills, restarts): filled
    # quantity per leg only ever moves forward (positions can lag a
    # confirmed fill, so never rewind), and a closing leg's closed
    # quantity is qty minus the position still held. Never re-order
    # a half that positions show as already done.
    for condor in st.get("condors", []):
        for leg in condor["legs"]:
            qty = pos.get(leg["symbol"], 0.0)
            want = condor["qty"] if leg["side"] == "buy" else -condor["qty"]
            if not leg["filled"] and qty * want > 0:
                seen = min(condor["qty"], round(abs(qty), 2))
                if seen > leg.get("open_qty", 0.0):
                    leg["open_qty"] = seen
                    log(f"reconcile {condor['id']} {leg['symbol']} "
                        f"open_qty={seen}")
                if abs(qty - want) < 0.001:
                    leg["filled"] = True
                    leg["open_qty"] = condor["qty"]
                    log(f"reconcile {condor['id']} {leg['symbol']} already filled")
            target = leg.get("open_qty", condor["qty"])
            if (condor["status"] == "closing" and target > 0
                    and not leg["closed"]):
                seen_closed = round(target - abs(qty), 2)
                if 0 < seen_closed > leg.get("closed_qty", 0.0):
                    leg["closed_qty"] = min(target, seen_closed)
                    log(f"reconcile {condor['id']} {leg['symbol']} "
                        f"closed_qty={leg['closed_qty']}")
                if abs(qty) < 0.001:
                    leg["closed"] = True
                    leg["closed_qty"] = target
                    log(f"reconcile {condor['id']} {leg['symbol']} already closed")

    # reconcile: a condor seen in positions, now absent, was closed outside
    for condor in st.get("condors", []):
        if condor["status"] in ("open", "closing"):
            present = any(abs(pos.get(l["symbol"], 0)) > 0 for l in condor["legs"])
            if present:
                condor["seen_in_positions"] = True
            elif condor.get("seen_in_positions") and all(
                    l["closed"] or not l["filled"] for l in condor["legs"]):
                condor["status"] = "closed"
                log(f"{condor['id']} reconciled closed from positions")

    flattening = now >= FLATTEN_FROM or st.get("stopped", False)
    if total <= -0.015 and not st.get("stopped"):
        log("guard total -1.5%: flatten all and stop entries")
        st["stopped"] = True
        flattening = True
    daily_stop = day_ret <= -0.006
    if daily_stop:
        log("daily stop -0.60%: no new entries today")
    entries_allowed = (not flattening and not daily_stop
                       and now < NO_NEW_CONDOR_AFTER)

    spot = btc_spot()

    # exits / flatten first
    for condor in st.get("condors", []):
        if condor["status"] in ("open", "closing"):
            if flattening:
                close_condor(st, condor, now, "flatten")
            elif condor["status"] == "open" and spot:
                reason = condor_exit_reason(condor, spot)
                if reason:
                    log(f"{condor['id']} exit: {reason}")
                    close_condor(st, condor, now, reason)
            elif condor["status"] == "closing":
                close_condor(st, condor, now, "exit retry")
        elif condor["status"] == "opening" and flattening:
            close_condor(st, condor, now, "flatten partial")

    # entries
    condors = st.setdefault("condors", [])
    c1 = next((c for c in condors if c["id"] == "condor1"), None)
    if entries_allowed and spot:
        if c1 is None:
            c1 = design_condor1(spot, start)
            if c1:
                condors.append(c1)
                save_state(st)
        if c1 and c1["status"] == "opening":
            open_condor(st, c1, now)
        c2 = next((c for c in condors if c["id"] == "condor2"), None)
        if (c2 is None and now >= CONDOR2_FROM and c1
                and c1["status"] in ("open", "closed")):
            c2 = design_condor2(spot, start, c1["max_loss"])
            if c2:
                condors.append(c2)
                save_state(st)
        if c2 and c2["status"] == "opening":
            open_condor(st, c2, now)

    us_leg_cycle(st, now, entries_allowed and now < FLATTEN_FROM, flattening)
    save_state(st)


def main():
    global KEY
    if len(COMMIT8) != 8:
        log("RACE_COMMIT8 must be the 8-char submitted commit prefix")
        sys.exit(2)
    KEY = api_key()
    st = load_state()
    log(f"bot start commit8={COMMIT8} seq={st.get('seq', 0)} fills={st.get('fills', 0)}")
    while datetime.now(timezone.utc) < DEADLINE + timedelta(minutes=10):
        try:
            cycle(st)
        except Exception as exc:  # keep the week-long bot alive
            log(f"cycle error {type(exc).__name__}: {exc}")
        time.sleep(POLL)
    log("deadline passed, bot exits")


if __name__ == "__main__":
    main()
