"""DipCore: capped dip-rider with a drift core.

Strategy (no clock, no randomness; floats are IEEE-754 doubles, so the two
graded runs agree byte for byte):
  * Core (drift sleeve): on the first scored batch, buy TSLAX with 35% of
    equity and QQQX with 20% of equity, wide-open slippage, and hold them to
    the end of the window. They ride the day's drift.
  * Dip sleeve: for NVDAX (and top-ups of TSLAX up to the weight cap), buy
    $150 when the trailing 3-bar close log-return is at or below -25 bps,
    at most one entry per symbol per 10 bars, with max_slippage_bps 5 -- so
    a buy only fills when the next open has not gapped up past the close.
    This turns the order into a dip-only fill: it pays the open only when
    the open is still at or below the close it was decided on.
  * Exits (NVDAX only; core symbols are never sold): hard stop at -30 bps
    vs cost, a trailing exit when the price has fallen 120 bps from the
    peak close since entry while still in profit, or a 240-bar max hold.
    Every exit also carries max_slippage_bps 5.

Risk control: one position per symbol, every buy capped by the harness
weight cap and by cash on hand; sells never fund same-reply buys.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy parameters (bps, bars, quote units; 1 USDC = 1_000_000) ---
CORE = (("TSLAX", 3500), ("QQQX", 2000))  # (symbol, bps of equity) bought once
CORE_SYMBOLS = {s for s, _ in CORE}
DIP_SYMBOLS = ("NVDAX", "TSLAX")          # TSLAX dip buys only top up the core
DIP_BPS = 25                              # 3-bar close log-return at or below -25 bps
DIP_SIZE = 150_000_000                    # $150 per dip buy, before caps
PACER_BARS = 10                           # min bars between buys of one symbol
STOP_BPS = 30                             # hard stop vs cost
TRAIL_BPS = 120                           # trailing exit from peak close, if in profit
MAX_HOLD_BARS = 240
CAP_BPS = 5                               # active orders: fill only near the close
CORE_CAP_BPS = 10_000                     # core orders: always fill
BPS = 10_000


class DipCore:
    def __init__(self):
        self.closes = {}        # symbol -> list of close ints, oldest first
        self.peak_close = {}    # symbol -> peak close int since entry
        self.entry_seq = {}     # symbol -> seq the current position was entered
        self.last_buy_seq = {}  # symbol -> seq of the latest buy
        self.core_done = False

    def dip(self, symbol):
        """True when the symbol's trailing 3-bar close log-return is <= -DIP_BPS."""
        c = self.closes.get(symbol)
        if c is None or len(c) < 4:
            return False
        return 10000.0 * math.log(c[-1] / c[-4]) <= -DIP_BPS

    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            self.closes.setdefault(bar["symbol"], []).append(int(bar["c"]))
        # A buy only advances the pacer once it has filled: a buy the market
        # refused (max_slippage) leaves the pacer where it was, so the dip
        # is retried on the next bar instead of being blocked for 10 bars.
        first_close = int(state.hello.get("first_close_ms", 0))
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id", "")
            if not cid.startswith("dip-"):
                continue
            decided = int(fill.get("decided_bar", 0))
            if first_close and decided >= first_close:
                self.last_buy_seq[fill["symbol"]] = (decided - first_close) // 60000
        # A position that is gone was sold (or never existed): drop its peak/entry.
        for symbol in list(self.peak_close):
            if symbol not in state.positions:
                self.peak_close.pop(symbol, None)
                self.entry_seq.pop(symbol, None)
        orders = []
        if state.warming_up:
            return orders
        caps = state.hello["caps"]
        fees = state.hello["fees"]
        min_notional = int(fees["min_notional_quote_units"])
        max_weight = int(caps["max_weight_bps"])
        spent = 0  # quote units of buys already sent in this reply

        # Core: buy once, on the first scored batch, and hold to the end.
        if not self.core_done:
            self.core_done = True
            for symbol, frac_bps in CORE:
                if state.close(symbol) is None:
                    continue
                room = max_weight * state.equity // BPS
                size = min(frac_bps * state.equity // BPS, room, state.cash - spent)
                if size >= min_notional:
                    orders.append({"side": "buy", "symbol": symbol,
                                   "client_id": "core-%d-%s" % (state.seq, symbol),
                                   "notional_quote_units": size,
                                   "max_slippage_bps": CORE_CAP_BPS})
                    spent += size

        # Exits: NVDAX only; core symbols (TSLAX, QQQX) are never sold.
        for symbol, held in list(state.positions.items()):
            if symbol in CORE_SYMBOLS:
                continue
            px = state.close(symbol)
            if px is None:
                continue
            peak = self.peak_close.get(symbol)
            if peak is None or px > peak:
                peak = px
                self.peak_close[symbol] = peak
            value = state.value(symbol, held.qty)
            # Return vs the volume-weighted fill price, as the backtest
            # measures it: cost holds the notionals (fee included), so the
            # fill price is cost less the fee, over the quantity.
            fee_bps = int(state.hello["fees"]["fee_bps"])
            fill_value = held.cost * (BPS - fee_bps) // BPS
            ret_bps = 10000.0 * (value / fill_value - 1.0) if fill_value > 0 else 0.0
            dd_bps = 10000.0 * (peak / px - 1.0) if peak > 0 else 0.0
            age = state.seq - self.entry_seq.get(symbol, state.seq)
            if (ret_bps <= -STOP_BPS
                    or (ret_bps > 0 and dd_bps >= TRAIL_BPS)
                    or age >= MAX_HOLD_BARS):
                orders.append({"side": "sell", "symbol": symbol, "qty": held.qty,
                               "client_id": "sell-%d-%s" % (state.seq, symbol),
                               "max_slippage_bps": CAP_BPS})

        # Dip entries: NVDAX in/out, TSLAX top-up only (its exits never fire).
        for symbol in DIP_SYMBOLS:
            if symbol in state.positions and symbol not in CORE_SYMBOLS:
                continue  # one active position per symbol
            if state.close(symbol) is None:
                continue
            if state.seq - self.last_buy_seq.get(symbol, -10 ** 9) < PACER_BARS:
                continue
            if not self.dip(symbol):
                continue
            held_value = 0
            held = state.positions.get(symbol)
            if held is not None:
                held_value = state.value(symbol, held.qty)
            room = max_weight * state.equity // BPS - held_value
            size = min(DIP_SIZE, room, state.cash - spent)
            if size >= min_notional:
                orders.append({"side": "buy", "symbol": symbol,
                               "client_id": "dip-%d-%s" % (state.seq, symbol),
                               "notional_quote_units": size,
                               "max_slippage_bps": CAP_BPS})
                spent += size
                self.entry_seq[symbol] = state.seq
                self.peak_close[symbol] = state.close(symbol)
        return orders


makefun_bars.run(DipCore().on_batch)
