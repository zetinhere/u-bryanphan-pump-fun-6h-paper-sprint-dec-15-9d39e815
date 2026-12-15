"""Tidepool Ledger: a deterministic pump.fun paper-trading bot.

Protocol notes (agent-fun/replay/v2): the harness sends a hello message, then
one batch per slot; each batch carries events, marks, fills and the account,
and the bot replies with orders for that slot.  Orders decided on a slot fill
a couple of slots later, so every decision here uses only information already
seen in earlier batches.

Idea: most fresh pump.fun coins die, and chasing vertical launches pays the
curve's worst prices plus ~1.25% fees each way.  Instead this bot waits for a
coin that already attracted real money (a fat real reserve), ran up, then
pulled back hard while the creator kept their hands off the sell button, and
buys only once fresh broad buying shows the dip is being defended.  Size is
the per-order cap (1% of real reserves) so a single coin cannot sink the
book, at most five positions are open at once, and exits are mechanical:
a hard stop, a partial harvest into strength, a trailing stop on the rest,
a stall exit, and a maximum hold.  A small pace-probe lane keeps the
20-distinct-coin guardrail reachable inside a 6-hour final window even if
the main signal is quiet.  No clock, no randomness, no network, no env.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry gates -----------------------------------------------------------
MIN_AGE_SLOTS = 40            # let the launch chaos settle first
MAX_AGE_SLOTS = 5200          # stale curves rarely revive
MIN_REAL_SOL = 13.0           # real reserve band: proven demand, room to run
MAX_REAL_SOL = 75.0
DIP_MIN = 0.07               # price at least this far below its recent peak
DIP_MAX = 0.48               # deeper than this is usually a rug in progress
PEAK_MIN_AGE = 35            # peak must be behind us, not forming now
REF_SLOTS = 55               # reference price lookback for the dip check
FLOW_SLOTS = 70               # recent-flow window
MIN_BUY_SHARE = 0.52          # buys must dominate recent flow value
MAX_FLOW_TO_RESERVE = 2.4     # frenzy cap: window volume vs real reserve
MIN_BUYERS = 3                # distinct recent buyers (broad, not one whale)
MAX_CREATOR_SOLD_SOL = 0.22   # creator dumping vetoes the coin for good
MAX_SINGLE_BUY_SHARE = 0.62   # one buyer dominating flow is a warning
BOUNCE_MIN = 0.004            # price off its recent low: dip being defended

# --- sizing ----------------------------------------------------------------
MAX_STAKE_SOL = 1.00
MIN_STAKE_SOL = 0.11
MAX_COST_SOL = 2.2            # per-coin ceiling including adds
MAX_ADDS = 2
ADD_GAP_SLOTS = 28
ADD_TRIGGER = 0.03           # add only into a bounce already working

# --- exits -----------------------------------------------------------------
STOP_LOSS = -0.17
TAKE_PROFIT = 0.26
TAKE_FRACTION = 0.85
TRAIL_ARM = 0.17
TRAIL_GIVEBACK = 0.92        # exit rest below this fraction of peak price
STALL_SLOTS = 165
STALL_MIN_GAIN = 0.045
MAX_HOLD_SLOTS = 500
SLIPPAGE_BPS = 900

# --- pace probes (guardrail insurance, first ~6h only) ---------------------
WINDOW_SLOTS = 54_000         # roughly six hours of slots
PACE_TARGET_COINS = 27
PROBE_STAKE_SOL = 0.035
PROBE_MIN_REAL_SOL = 11.0
PROBE_MIN_DIP = 0.045
PROBE_MIN_AGE = 42


class Coin:
    __slots__ = ("created", "creator", "prices", "flow", "peak", "peak_slot",
                 "creator_sold", "traded", "vetoed")

    def __init__(self, created, creator):
        self.created = created
        self.creator = creator
        self.prices = deque()       # (slot, price)
        self.flow = deque()         # (slot, is_buy, sol, user)
        self.peak = 0.0
        self.peak_slot = created
        self.creator_sold = 0.0
        self.traded = False
        self.vetoed = False


coins = {}
held = {}          # mint -> dict(entry_slot, entry_price, peak, adds, cost, harvested, last_add)
start_slot = None
distinct_bought = set()


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def prune(coin, slot):
    while coin.prices and coin.prices[0][0] < slot - 900:
        coin.prices.popleft()
    while coin.flow and coin.flow[0][0] < slot - FLOW_SLOTS:
        coin.flow.popleft()


def ref_price(coin, slot):
    """Price about REF_SLOTS ago (oldest sample at or before that point)."""
    target = slot - REF_SLOTS
    chosen = None
    for s, p in coin.prices:
        if s <= target:
            chosen = p
        else:
            break
    return chosen


def recent_low(coin, slot):
    low = None
    for s, p in coin.prices:
        if s >= slot - 160 and (low is None or p < low):
            low = p
    return low


def flow_stats(coin):
    buy = sell = 0.0
    buyers = set()
    biggest = 0.0
    for _s, is_buy, sol, user in coin.flow:
        if is_buy:
            buy += sol
            buyers.add(user)
            if sol > biggest:
                biggest = sol
        else:
            sell += sol
    return buy, sell, buyers, biggest


def entry_signal(state, mint, slot, probe):
    """Return stake in lamports if this coin passes the gates, else 0."""
    coin = coins.get(mint)
    curve = state.curves.get(mint)
    if coin is None or curve is None or curve.complete or coin.vetoed:
        return 0
    if coin.created is None:
        return 0
    age = slot - coin.created
    real_sol = curve.real_quote_reserves / SOL
    price = price_of(curve)
    if price <= 0 or coin.peak <= 0:
        return 0
    dip = 1.0 - price / coin.peak
    if probe:
        if age < PROBE_MIN_AGE or real_sol < PROBE_MIN_REAL_SOL:
            return 0
        if dip < PROBE_MIN_DIP or dip > DIP_MAX:
            return 0
        if coin.creator_sold > MAX_CREATOR_SOLD_SOL:
            return 0
        cap = state.max_buy_lamports(mint)
        stake = min(int(PROBE_STAKE_SOL * SOL), cap)
        return stake if stake >= int(0.02 * SOL) else 0

    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return 0
    if real_sol < MIN_REAL_SOL or real_sol > MAX_REAL_SOL:
        return 0
    if dip < DIP_MIN or dip > DIP_MAX:
        return 0
    if slot - coin.peak_slot < PEAK_MIN_AGE:
        return 0
    ref = ref_price(coin, slot)
    if ref is None or price > ref * 1.02:
        return 0  # still falling versus the reference point: wait
    low = recent_low(coin, slot)
    if low is None or price < low * (1.0 + BOUNCE_MIN):
        return 0  # no sign the dip is being defended yet
    if coin.creator_sold > MAX_CREATOR_SOLD_SOL:
        coin.vetoed = True
        return 0
    buy, sell, buyers, biggest = flow_stats(coin)
    total = buy + sell
    if total <= 0 or buy / total < MIN_BUY_SHARE:
        return 0
    if len(buyers) < MIN_BUYERS:
        return 0
    if buy > 0 and biggest / buy > MAX_SINGLE_BUY_SHARE:
        return 0
    if total > MAX_FLOW_TO_RESERVE * max(real_sol, 1.0):
        return 0
    cap = state.max_buy_lamports(mint)
    stake = min(cap, int(MAX_STAKE_SOL * SOL))
    if stake < int(MIN_STAKE_SOL * SOL):
        return 0
    return stake


def pace_behind(slot):
    if start_slot is None:
        return False
    elapsed = slot - start_slot
    if elapsed < 1500 or elapsed > WINDOW_SLOTS:
        return False
    expected = PACE_TARGET_COINS * elapsed / WINDOW_SLOTS
    return len(distinct_bought) + 2 < expected


def on_batch(state, batch):
    global start_slot
    slot = batch["slot"]
    if start_slot is None:
        start_slot = slot
    orders = []
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    pending_mints = {p.order["mint"] for p in state.pending.values()}

    # Learn from this batch's events before deciding anything.
    touched = []
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            coins[mint] = Coin(e["slot"], e.get("creator") or e.get("user"))
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(None, e.get("creator"))
            coins[mint] = coin
        if kind == "TradeEvent":
            curve = state.curves.get(mint)
            price = price_of(curve)
            if price > 0:
                coin.prices.append((slot, price))
                if price > coin.peak:
                    coin.peak = price
                    coin.peak_slot = slot
            sol = int(e.get("quote_amount") or e.get("sol_amount") or 0) / SOL
            is_buy = bool(e.get("is_buy"))
            coin.flow.append((slot, is_buy, sol, e.get("user")))
            if not is_buy and coin.creator and e.get("user") == coin.creator:
                coin.creator_sold += sol
            prune(coin, slot)
            touched.append(mint)
        elif kind == "CompleteEvent":
            coin.vetoed = True

    # Drop bookkeeping for positions that are gone and not pending.
    for mint in list(held):
        if mint not in state.positions and mint not in pending_mints:
            del held[mint]

    # --- exits first: freeing a slot matters more than a new entry --------
    exit_candidates = [m for m in held if m in state.positions]
    for mint in exit_candidates:
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        if mint in pending_mints:
            continue
        info = held[mint]
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price <= 0 or info["entry_price"] <= 0:
            continue
        if price > info["peak"]:
            info["peak"] = price
        gain = price / info["entry_price"] - 1.0
        age = slot - info["entry_slot"]
        tokens = state.positions[mint].token_amount
        sell_all = False
        sell_frac = 0.0
        if gain <= STOP_LOSS:
            sell_all = True
        elif not info["harvested"] and gain >= TAKE_PROFIT:
            sell_frac = TAKE_FRACTION
            info["harvested"] = True
        elif info["peak"] >= info["entry_price"] * (1.0 + TRAIL_ARM) \
                and price < info["peak"] * TRAIL_GIVEBACK:
            sell_all = True
        elif age >= MAX_HOLD_SLOTS:
            sell_all = True
        elif age >= STALL_SLOTS and gain < STALL_MIN_GAIN:
            sell_all = True
        if sell_all:
            amount = tokens
        elif sell_frac > 0:
            amount = int(tokens * sell_frac)
        else:
            continue
        if amount <= 0 or free < tx:
            continue
        orders.append({"side": "sell", "mint": mint, "token_amount": amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        free -= tx
        pending_mints.add(mint)

    # --- adds into working bounces -----------------------------------------
    for mint, info in list(held.items()):
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        if mint in pending_mints or mint not in state.positions:
            continue
        if info["adds"] >= MAX_ADDS or slot - info["last_add"] < ADD_GAP_SLOTS:
            continue
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price <= 0 or price < info["entry_price"] * (1.0 + ADD_TRIGGER):
            continue
        cap = state.max_buy_lamports(mint)
        room = int(MAX_COST_SOL * SOL) - info["cost"]
        stake = min(cap, room, int(MAX_STAKE_SOL * SOL))
        if stake < int(0.05 * SOL) or free < stake + tx:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": stake,
                       "max_slippage_bps": SLIPPAGE_BPS})
        free -= stake + tx
        info["adds"] += 1
        info["cost"] += stake
        info["last_add"] = slot
        pending_mints.add(mint)

    # --- fresh entries ------------------------------------------------------
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Sells decided above do not free a committed slot until they fill.
    probe_mode = pace_behind(slot)
    seen = set()
    for mint in touched:
        if len(orders) >= caps["max_orders_per_batch"] or slots_free <= 0:
            break
        if mint in seen or mint in held or mint in pending_mints:
            continue
        seen.add(mint)
        coin = coins.get(mint)
        if coin is None or coin.traded:
            continue
        stake = entry_signal(state, mint, slot, probe=False)
        is_probe = False
        if stake <= 0 and probe_mode:
            stake = entry_signal(state, mint, slot, probe=True)
            is_probe = stake > 0
        if stake <= 0 or free < stake + tx:
            continue
        curve = state.curves.get(mint)
        price = price_of(curve)
        orders.append({"side": "buy", "mint": mint, "quote_lamports": stake,
                       "max_slippage_bps": SLIPPAGE_BPS})
        free -= stake + tx
        slots_free -= 1
        coin.traded = True
        distinct_bought.add(mint)
        held[mint] = {"entry_slot": slot, "entry_price": price, "peak": price,
                      "adds": 0, "cost": stake, "harvested": is_probe,
                      "last_add": slot}
        pending_mints.add(mint)

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
