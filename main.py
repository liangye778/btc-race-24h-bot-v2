"""cbBTC 24-hour race bot: slow breakout trend-following, long only.

Idea
----
cbBTC on 1-minute bars moves in slow waves of a few percent over hours, while
single-minute noise is tiny (about 0.07% standard deviation). A round trip
costs roughly 0.2% in fees plus about 0.1% of price impact on a $1,000 order,
so anything that trades every few minutes bleeds out on costs. This bot
therefore trades rarely and only on a genuine regime move:

* Enter, all in, when the close makes a new high against the previous
  180 minutes (3 hours). A 3-hour high is a slow, deliberate trigger: in a
  flat or choppy market it almost never fires, in a trending market it
  fires once per leg.
* Exit the whole position on the first of four events:
  - the close makes a new low against the previous 180 minutes
    (the trend leg is over);
  - +3% take-profit from the entry close (bank the leg);
  - -2% stop-loss from the entry close (the entry was wrong);
  - -1.5% trailing stop from the highest close since entry (give a
    winning leg room, but never give a big gain back).
* After any exit, wait 30 bars before a new entry, so a stop-out is not
  immediately re-bought at the same level.
* No new entries in the final 30 bars: there is no time left for a leg
  to pay for its round-trip cost.

Everything is decided from closes the bot has already seen, with exact
integer arithmetic on the raw price units, so two runs on the same bars
produce byte-identical orders. No clock, no environment, no network, no
randomness, standard library only (plus the kit's own wire shim, vendored
under vendor/).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# Lookback for the breakout trigger and the trend-low exit, in bars.
LOOKBACK = 180
# Exit thresholds, in percent of the entry close / peak close.
TAKE_PROFIT_PCT = 3
STOP_LOSS_PCT = 2
TRAILING_BPS = 150  # basis points: 150 -> 1.5% below the peak close
# Bars to sit out after an exit, and bars at the end of the window in
# which no new position is opened (the window is 1,440 bars).
COOLDOWN_BARS = 30
LAST_ENTRY_SEQ = 1440 - 30 - 1
# Slippage cap on every order, in basis points (1% past the decision close).
MAX_SLIPPAGE_BPS = 100


class BreakoutBot:
    """Keeps the close history and the open trade's reference prices."""

    def __init__(self):
        self.closes = []          # raw close prices, in arrival order
        self.entry_close = None   # close the current position was entered on
        self.peak_close = None    # highest close since entry
        self.cooldown_until = -1  # seq before which no new entry is taken
        self.buy_pending_seq = -1  # seq a buy was sent on, awaiting its fill

    def _window(self):
        """The closes before the current bar, oldest first, up to LOOKBACK."""
        return self.closes[:-1][-LOOKBACK:]

    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.closes.append(close)

        held = state.positions.get(SYMBOL)
        if held is None:
            # A buy sent last bar that never filled leaves no position:
            # forget its reference prices so a fresh entry can be judged
            # on its own merits.
            if self.buy_pending_seq == state.seq - 1:
                self.entry_close = None
                self.peak_close = None
            self.buy_pending_seq = -1
            return self._maybe_enter(state)
        self.buy_pending_seq = -1
        return self._maybe_exit(state, held, close)

    def _maybe_enter(self, state):
        if len(self.closes) < LOOKBACK + 1:
            return []
        if state.seq < self.cooldown_until or state.seq > LAST_ENTRY_SEQ:
            return []
        # A rejected buy is already cleared in on_batch (its reference
        # prices are forgotten the bar after it was sent), so by the time
        # this runs entry_close is always None: the breakout check below
        # decides a fresh entry on its own merits.
        previous = self._window()
        if state.close(SYMBOL) < max(previous):
            return []
        cash = state.cash
        room = state.weight_room(SYMBOL)
        spend = cash if cash < room else room
        if spend < int(state.hello["fees"]["min_notional_quote_units"]):
            return []
        self.entry_close = state.close(SYMBOL)
        self.peak_close = state.close(SYMBOL)
        self.buy_pending_seq = state.seq
        return [{
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": spend,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]

    def _maybe_exit(self, state, held, close):
        if self.entry_close is None:
            # Position opened before this bot's reference prices exist
            # (should not happen: entries always set them). Treat the
            # first close seen while holding as the entry.
            self.entry_close = close
            self.peak_close = close
        if close > self.peak_close:
            self.peak_close = close
        entry = self.entry_close
        peak = self.peak_close
        previous = self._window()
        new_low = len(previous) >= LOOKBACK and close <= min(previous)
        take_profit = close * 100 >= entry * (100 + TAKE_PROFIT_PCT)
        stop_loss = close * 100 <= entry * (100 - STOP_LOSS_PCT)
        trailing = close * 10000 <= peak * (10000 - TRAILING_BPS)
        if not (new_low or take_profit or stop_loss or trailing):
            return []
        self.entry_close = None
        self.peak_close = None
        self.cooldown_until = state.seq + COOLDOWN_BARS
        return [{
            "side": "sell",
            "symbol": SYMBOL,
            "qty": held.qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]


def main():
    makefun_bars.run(BreakoutBot().on_batch)


if __name__ == "__main__":
    main()
