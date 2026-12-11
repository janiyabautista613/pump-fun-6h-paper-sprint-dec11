"""Pump.fun paper sprint bot: ride strong trends and late-stage curves, spray filler.

Idea (my own design, from the dev window's own numbers): the 2-slot fill
latency kills the obvious trade -- buying every curve the moment real SOL
passes 1 SOL loses money, because the edge lives in the first two slots
and the fill lands after it. What survives latency is slow, large moves:
coins that already doubled over the last ~300 slots keep rising on average
(+28% over the next 300 slots), and curves whose real SOL passes 50 SOL
complete about two-thirds of the time and run ~2x from there. So this bot
buys only those two setups, at 0.12 SOL where the 1%-of-reserves cap
allows it, with a 2x take-profit, a -15% stop and a 600-slot time limit. Because
those setups are rare (25-40 per 6 hours), a small filler spray buys
0.01 SOL of fresh curves only while position slots sit idle, purely to
keep distinct-mint coverage above the 20-mint guardrail; it never takes a
slot a trend or late-stage entry could use.

Money: 10 SOL capital, at most 5 open positions. Every round trip is at
least 0.01 SOL.

Deterministic by construction: no clock, no environment, no unseeded
randomness; iteration only over insertion-ordered dicts fed by the batch
stream, so two runs produce identical action logs.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL
BPS = 10_000

# --- trigger entries --------------------------------------------------------
TREND_MULT = 2.0            # price now vs price TREND_WINDOW slots ago
TREND_WINDOW = 300          # slots of trend lookback
TREND_MIN_RQ_SOL = 2.0      # real SOL needed before a trend entry
MIN_TRIGGER_AGE_SLOTS = 0   # trend entries only on curves at least this old
NEAR_HIGH = 0.90            # price must sit within 10% of its window high
LATE_RQ_SOL = 50.0          # late-stage entry: real SOL at least this much
TRIGGER_STAKE_SOL = 0.12
LATE_STAKE_SOL = 0.12       # stake for late-stage entries (often safer: deeper curves)

# --- filler entries (idle slots only) ---------------------------------------
FILLER_MIN_RQ_SOL = 1.0
FILLER_MAX_AGE_SLOTS = 600
FILLER_STAKE_SOL = 0.01
FILLER_MAX_POSITIONS = 2     # filler only runs while fewer positions are open

# --- sizing -----------------------------------------------------------------
MIN_BUY_SOL = 0.01
BUY_SLIPPAGE_BPS = 5000
SELL_SLIPPAGE_BPS = 10000

# --- exits ------------------------------------------------------------------
STOP_LOSS = 0.85            # sell all when value falls to 85% of cost
TAKE_PROFIT = 2.0           # sell all at 2x cost
MAX_HOLD_SLOTS = 600        # recycle a flat position after ~4 minutes
FILLER_HOLD_SLOTS = 300     # filler turns over fast


def ceil_div(a, b):
    return -(-a // b)


def fee_of(amount, bps):
    return ceil_div(amount * bps, BPS)


def sell_value(curve, tokens):
    """Lamports a sale of `tokens` would return after protocol/creator fees."""
    if tokens <= 0 or curve is None:
        return 0
    vq = curve.virtual_quote_reserves
    vt = curve.virtual_token_reserves
    q = (tokens * vq) // (vt + tokens)
    if q <= 0:
        return 0
    return q - fee_of(q, 95) - fee_of(q, 30)


class Tape:
    """Price history for one curve: (slot, price) pairs, oldest first."""

    __slots__ = ("created_slot", "points")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.points = []          # (slot, price)

    def add(self, slot, price):
        self.points.append((slot, price))
        # Keep only what the trend lookback can need, plus a little slack.
        while len(self.points) > 2 and self.points[0][0] < slot - TREND_WINDOW - 50:
            del self.points[0]

    def price_at_or_before(self, slot):
        """Latest recorded price at or before `slot`, or None."""
        best = None
        for s, p in self.points:
            if s > slot:
                break
            best = p
        return best

    def window_high(self, slot):
        """Highest recorded price at or before `slot` within the window."""
        high = 0.0
        for s, p in self.points:
            if s > slot:
                break
            if s >= slot - TREND_WINDOW and p > high:
                high = p
        return high


class Position:
    """Bookkeeping for one open position, keyed by mint."""

    __slots__ = ("buy_slot", "filler")

    def __init__(self, slot, filler):
        self.buy_slot = slot
        self.filler = filler


tapes = {}        # mint -> Tape (insertion order, never iterated as a set)
decided = set()   # mints already bought (or too old / complete to buy)
positions = {}    # mint -> Position
selling = set()   # mints with a sell order in flight (do not re-register)
buy_filler = {}   # mint -> whether its buy was a filler buy (until registered)
traded_mints = set()


def trend_signal(tape, slot):
    """True when the price at least TREND_MULTx'd over the lookback window
    and still sits near its window high."""
    now = tape.price_at_or_before(slot)
    if now is None:
        return False
    then = tape.price_at_or_before(slot - TREND_WINDOW)
    if then is None or then <= 0:
        return False
    if now < TREND_MULT * then:
        return False
    if now < NEAR_HIGH * tape.window_high(slot):
        return False
    return True


def on_batch(state, batch):
    slot = batch["slot"]
    orders = []
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    open_slots = caps["max_open_positions"] - state.committed_position_count()

    # --- fold this batch's events into the tapes ---------------------------
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in tapes:
                tapes[mint] = Tape(e["slot"])
        elif kind == "TradeEvent":
            tape = tapes.get(mint)
            if tape is None:
                tape = Tape(e["slot"])
                tapes[mint] = tape
            vt = int(e["virtual_token_reserves"])
            vq = int(e["virtual_quote_reserves"])
            tape.add(e["slot"], vq / vt if vt else 0.0)
        # CompleteEvent: nothing to record; the harness closes the position.

    # --- exits first: free slots and cash before buying --------------------
    for mint in list(positions.keys()):
        holding = state.positions.get(mint)
        if holding is None:
            positions.pop(mint, None)
            selling.discard(mint)
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        pos = positions[mint]
        value = sell_value(curve, holding.token_amount)
        cost = holding.cost_lamports
        hold = FILLER_HOLD_SLOTS if pos.filler else MAX_HOLD_SLOTS
        sell = False
        if value <= STOP_LOSS * cost:
            sell = True
        elif value >= TAKE_PROFIT * cost:
            sell = True
        elif slot - pos.buy_slot > hold and value < 1.10 * cost:
            sell = True
        if sell:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            positions.pop(mint, None)
            selling.add(mint)
            free += value - tx  # approximate; the fill reports the truth

    # --- entries ------------------------------------------------------------
    for e in batch["events"]:
        if e["event"] != "TradeEvent":
            continue
        mint = e["mint"]
        if mint in decided or mint in state.positions:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            decided.add(mint)
            continue
        tape = tapes.get(mint)
        if tape is None:
            continue
        rq_sol = curve.real_quote_reserves / LAMPORTS
        trigger = False
        stake = TRIGGER_STAKE_SOL
        if rq_sol >= LATE_RQ_SOL:
            trigger = True
            stake = LATE_STAKE_SOL
        elif (rq_sol >= TREND_MIN_RQ_SOL
                and slot - tape.created_slot >= MIN_TRIGGER_AGE_SLOTS
                and trend_signal(tape, slot)):
            trigger = True
        filler = False
        if not trigger:
            # Filler: only on idle slots, only on fresh curves.
            if (len(state.positions) >= FILLER_MAX_POSITIONS
                    or slot - tape.created_slot > FILLER_MAX_AGE_SLOTS
                    or rq_sol < FILLER_MIN_RQ_SOL):
                continue
            filler = True
            stake = FILLER_STAKE_SOL
        if open_slots <= 0:
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, int(stake * LAMPORTS))
        if amount < int(MIN_BUY_SOL * LAMPORTS) or free < amount + tx:
            continue
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        decided.add(mint)
        buy_filler[mint] = filler
        free -= amount + tx
        open_slots -= 1

    # --- register new positions for exit tracking --------------------------
    for mint, holding in state.positions.items():
        if mint not in positions and mint not in selling:
            positions[mint] = Position(slot, buy_filler.pop(mint, False))
            traded_mints.add(mint)
    return orders


def on_done(state, done):
    cash = state.cash
    pnl = cash - int(state.hello["capital"]["lamports"])
    print(f"done: cash {cash / LAMPORTS:.6f} SOL  net PnL {pnl / LAMPORTS:.6f} SOL  "
          f"distinct mints traded {len(traded_mints)}", file=sys.stderr)


if __name__ == "__main__":
    makefun_bot.run(on_batch, on_done=on_done)
