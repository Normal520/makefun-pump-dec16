"""Deterministic paper-trading bot for make.fun pumpfun-replay/v2 (6h window).

Paper money only: this bot only answers the replay harness on stdin/stdout.
It never touches the network, a wallet, or real funds.

Idea, in one paragraph: most fresh pump.fun bonding curves die quietly, and
the ones that pay usually show it early -- many distinct buyers (not one
wallet wash-trading), buy lamports clearly ahead of sell lamports, net SOL
flowing into the curve, and a price that has lifted off its launch level
without going vertical. So the bot watches every young curve, scores that
early demand, buys a small fixed stake (capped by the harness's 1%-of-real-
reserve order cap) in the best few, and then manages exits mechanically:
take-profit, a trailing stop once a trade is meaningfully green, a hard
stop, an exit when fresh sell pressure overwhelms buys or the creator
sells, and time stops so capital keeps rotating into new coins. Each mint
is traded at most once, positions are capped well under the harness limit
in practice, and everything is flattened before the 6-hour window ends.
Pacing is explicit: if the count of distinct coins traded falls behind the
pace needed for the 20-coin guardrail, the entry filters relax in tiers
rather than the bot sitting in cash and failing the guardrail. Exits are
deliberately quick (a +22% take-profit and a ~4-minute time stop): on the
dev window, holding young curves longer mostly gave gains back, and fast
rotation is what makes the distinct-coin guardrail reachable at all.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- window / pacing -------------------------------------------------------
# The final window is 6 hours; at ~0.4s per slot that is ~54,000 slots.
# The hello message carries no end slot, so elapsed slots from the first
# batch are the clock. Stop opening late, flatten before the end so the
# harness never has to close a position for us at a stale mark.
WINDOW_SLOTS = 54_000
NO_NEW_BUYS_AFTER = 49_500
FLATTEN_AFTER = 52_500
TARGET_DISTINCT = 40          # guardrail is 20 round trips >= 0.01 SOL
MIN_ROUND_TRIP = SOL // 100   # 0.01 SOL, the guardrail's minimum buy

# --- entry filters (tier 0 = strict; higher tiers relax for pacing) --------
MAX_AGE_SLOTS = 3_000         # only young curves (~20 minutes)
MIN_AGE_SLOTS = 15            # let the first prints settle (~6 seconds)
STAKE_LAMPORTS = 5 * SOL // 100        # 0.05 SOL target stake
MIN_STAKE_LAMPORTS = 12 * SOL // 1_000  # 0.012 SOL: above the 0.01 floor
BUY_SLIPPAGE_BPS = 3_000
SELL_SLIPPAGE_BPS = 10_000    # exits must fill; a failed sell is worse

TIERS = (
    # min_trades, min_buyers, min_buy_ratio, min_net_inflow_sol,
    # max_sell_share_of_buys, min_price_ratio, max_price_ratio
    (11, 7, 0.62, 1.1, 0.42, 1.12, 3.0),
    (8, 6, 0.58, 0.7, 0.50, 1.07, 3.4),
    (6, 4, 0.53, 0.4, 0.60, 1.02, 4.0),
)

# --- exits -----------------------------------------------------------------
TAKE_PROFIT = 0.22            # +22% over cost: bank it, memecoins round-trip
HARD_STOP = -0.10             # -10%: the early-demand thesis was wrong
TRAIL_ARM = 0.12              # trailing stop arms once +12% was seen
TRAIL_DROP = 0.08             # ...and fires on an 8% fall from the peak
TIME_STOP_SLOTS = 600         # ~4 min with <5% to show: rotate out
MAX_HOLD_SLOTS = 2_000        # ~13 min hard cap on any position
STALE_SLOTS = 600             # no trades for ~4 min and not green: leave


class Coin:
    """Running demand statistics for one mint, from its event stream."""

    __slots__ = (
        "mint", "creator", "created_slot", "first_price", "price",
        "peak_price", "trades", "buys", "sells", "buy_lamports",
        "sell_lamports", "buyers", "creator_sold", "last_trade_slot",
        "recent", "price_hist",
    )

    def __init__(self, mint, creator, slot):
        self.mint = mint
        self.creator = creator
        self.created_slot = slot
        self.first_price = None
        self.price = None
        self.peak_price = None
        self.trades = 0
        self.buys = 0
        self.sells = 0
        self.buy_lamports = 0
        self.sell_lamports = 0
        self.buyers = set()
        self.creator_sold = False
        self.last_trade_slot = slot
        self.recent = deque()       # (slot, is_buy, lamports), last ~200 slots
        self.price_hist = deque()   # (slot, price), for momentum checks


coins = {}          # mint -> Coin (insertion ordered, deterministic)
traded = set()      # mints we have bought (or have a buy in flight for)
attempts = {}       # mint -> buy attempts (a rejected buy may retry once)
entry_slot = {}     # mint -> slot the buy was decided
entry_peak = {}     # mint -> best price seen since entry
sell_sent = set()   # mints with a sell already in flight / done
first_slot = None


def _price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def _observe(state, batch):
    """Fold this batch's events into the per-coin demand statistics."""
    touched = []
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(mint, e.get("creator"), e["slot"])
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(mint, e.get("creator"), e["slot"])
            coins[mint] = coin
        if kind != "TradeEvent":
            continue
        slot = e["slot"]
        amount = int(e.get("quote_amount") or e.get("sol_amount") or 0)
        coin.trades += 1
        coin.last_trade_slot = slot
        if e["is_buy"]:
            coin.buys += 1
            coin.buy_lamports += amount
            if e.get("user"):
                coin.buyers.add(e["user"])
        else:
            coin.sells += 1
            coin.sell_lamports += amount
            if coin.creator and e.get("user") == coin.creator:
                coin.creator_sold = True
        coin.recent.append((slot, bool(e["is_buy"]), amount))
        while coin.recent and coin.recent[0][0] < slot - 200:
            coin.recent.popleft()
        price = _price(state.curves.get(mint))
        if price:
            if coin.first_price is None:
                coin.first_price = price
            coin.price = price
            if coin.peak_price is None or price > coin.peak_price:
                coin.peak_price = price
            coin.price_hist.append((slot, price))
            while coin.price_hist and coin.price_hist[0][0] < slot - 400:
                coin.price_hist.popleft()
        touched.append(mint)
    # A rejected/failed buy frees the mint for one retry; a filled sell is
    # final for that mint (we never re-enter a coin).
    for f in batch["fills"]:
        if f["status"] != "filled" and f["side"] == "buy":
            traded.discard(f["mint"])
            entry_slot.pop(f["mint"], None)
        if f["side"] == "sell" and f["status"] != "filled":
            sell_sent.discard(f["mint"])
    return touched


def _momentum_ok(coin, slot):
    """Price rising over ~100 slots, but not vertical in the last ~40."""
    hist = coin.price_hist
    if not hist or coin.price is None:
        return False
    old = None
    recent = None
    for s, p in hist:
        if s <= slot - 60:
            old = p
        if s <= slot - 25:
            recent = p
    if old is None:
        return True  # too young to judge; other filters carry it
    if coin.price < old * 1.02:
        return False  # demand already fading
    if recent and coin.price > recent * 1.65:
        return False  # vertical candle: we'd be exit liquidity
    return True


def _score(coin, slot, tier):
    """Demand score if the coin passes the tier's filters, else None."""
    (min_trades, min_buyers, min_buy_ratio, min_net_sol,
     max_sell_share, min_ratio, max_ratio) = TIERS[tier]
    age = slot - coin.created_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return None
    if coin.creator_sold or coin.price is None or coin.first_price is None:
        return None
    if coin.trades < min_trades or len(coin.buyers) < min_buyers:
        return None
    # Distinct buyers excluding the creator: one wallet plus its creator
    # alt is not demand.
    others = len(coin.buyers) - (1 if coin.creator in coin.buyers else 0)
    if others < min_buyers - 1:
        return None
    if coin.buys / max(1, coin.trades) < min_buy_ratio:
        return None
    net_inflow = coin.buy_lamports - coin.sell_lamports
    if net_inflow < min_net_sol * SOL:
        return None
    if coin.buy_lamports <= 0:
        return None
    if coin.sell_lamports / coin.buy_lamports > max_sell_share:
        return None
    ratio = coin.price / coin.first_price
    if ratio < min_ratio or ratio > max_ratio:
        return None
    if not _momentum_ok(coin, slot):
        return None
    # Score: breadth of buyers first, then net inflow, then a price that
    # has lifted but is not stretched. Deterministic, no randomness.
    return (
        len(coin.buyers) * 2.0
        + min(net_inflow / SOL, 12.0)
        + min(ratio, 2.0) * 2.0
        - coin.sell_lamports / coin.buy_lamports * 4.0
    )


def _exit_reason(state, mint, slot, elapsed):
    """Why to sell this holding now, or None to keep holding."""
    holding = state.positions.get(mint)
    if holding is None or mint in sell_sent:
        return None
    if any(p.order["side"] == "sell" and p.order["mint"] == mint
           for p in state.pending.values()):
        return None
    curve = state.curves.get(mint)
    if curve is not None and curve.complete:
        return None  # harness closes completed curves itself
    coin = coins.get(mint)
    price = _price(curve)
    if elapsed >= FLATTEN_AFTER:
        return "flatten"
    if coin is not None and coin.creator_sold:
        return "creator-sold"
    held = slot - entry_slot.get(mint, slot)
    if held >= MAX_HOLD_SLOTS:
        return "max-hold"
    if price is None or holding.cost_lamports <= 0:
        return None
    # Mark-to-market return, haircut for the ~1.25% sell-side fees.
    value = holding.token_amount * price * 0.9875
    ret = value / holding.cost_lamports - 1.0
    peak = entry_peak.get(mint)
    if peak is None or price > peak:
        entry_peak[mint] = price
        peak = price
    entry_price = holding.cost_lamports / max(1, holding.token_amount)
    peak_ret = peak / entry_price - 1.0 if entry_price > 0 else 0.0
    if ret >= TAKE_PROFIT:
        return "take-profit"
    if ret <= HARD_STOP:
        return "hard-stop"
    if peak_ret >= TRAIL_ARM and price <= peak * (1.0 - TRAIL_DROP):
        return "trailing-stop"
    if coin is not None:
        # Fresh sell pressure: sells in the last ~200 slots overwhelm buys
        # while the trade is not comfortably green.
        buy_recent = sum(a for _, b, a in coin.recent if b)
        sell_recent = sum(a for _, b, a in coin.recent if not b)
        if sell_recent > buy_recent * 2.5 and sell_recent > SOL and ret < 0.0:
            return "sell-pressure"
        if slot - coin.last_trade_slot >= STALE_SLOTS and ret < 0.0:
            return "stale"
    if held >= TIME_STOP_SLOTS and ret < 0.05:
        return "time-stop"
    return None


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    elapsed = slot - first_slot
    touched = _observe(state, batch)
    caps = state.hello["caps"]
    orders = []

    # Exits first: they free position slots and cash for new entries.
    for mint in sorted(state.positions):
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        if _exit_reason(state, mint, slot, elapsed):
            orders.append({
                "side": "sell",
                "mint": mint,
                "token_amount": state.positions[mint].token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            sell_sent.add(mint)

    if elapsed >= NO_NEW_BUYS_AFTER:
        return orders
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Sells decided this batch do not free a slot until they fill, so only
    # count positions the harness already considers committed.
    if slots_free <= 0:
        return orders

    # Pacing: are we behind the distinct-coin pace the guardrail needs?
    expected = TARGET_DISTINCT * elapsed / WINDOW_SLOTS
    behind = expected - len(traded)
    tier = 0 if behind < 1.5 else (1 if behind < 4 else 2)
    # Late-window catch-up: with under a third of the window left and the
    # guardrail not yet met, breadth matters more than selectivity.
    if elapsed > WINDOW_SLOTS * 2 // 3 and len(traded) < 22:
        tier = 2

    candidates = []
    seen = set()
    for mint in touched:
        if mint in seen or mint in traded or mint in state.positions:
            continue
        seen.add(mint)
        if attempts.get(mint, 0) >= 2:
            continue
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete:
            continue
        # Real reserve must support a guardrail-sized buy under the 1% cap
        # without the stake being dust, and not be so large the coin has
        # already graduated past the early-demand phase.
        if curve.real_quote_reserves < 1.0 * SOL:
            continue
        if curve.real_quote_reserves > 120 * SOL:
            continue
        score = _score(coin, slot, tier)
        if score is not None:
            candidates.append((score, mint))
    candidates.sort(key=lambda item: (-item[0], item[1]))

    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    for _score_value, mint in candidates:
        if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        cap = state.max_buy_lamports(mint)
        amount = min(STAKE_LAMPORTS, cap * 95 // 100)
        if amount < MIN_STAKE_LAMPORTS:
            continue  # cap too small yet; a later print may lift it
        if free < amount + tx:
            break
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        traded.add(mint)
        attempts[mint] = attempts.get(mint, 0) + 1
        entry_slot[mint] = slot
        coin = coins.get(mint)
        if coin is not None and coin.price:
            entry_peak[mint] = coin.price
        free -= amount + tx
        slots_free -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
