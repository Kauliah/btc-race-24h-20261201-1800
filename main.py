"""Slow breakout trend bot for CBBTC (cbBTC/USDC) on 1-minute bars.

Idea, in one paragraph: one-minute cbBTC moves are tiny (about 7 bps of
noise) next to the roughly 26 bps a full round trip costs, so scalping
cannot pay. The only moves worth catching are the multi-hour trend legs,
so this bot waits for a genuine 2-hour breakout, rides the leg, and gets
out on the first clear sign the leg is over. It holds at most one
position, trades at full size, and never trades more than a few times a
day, because every extra round trip is $2.60 of cost on a $1,000 account.

Entry (flat only): the latest close prints a new high over the previous
120 closes. No new entries in the last 120 bars of the window, where a
fresh leg has no time to pay for its own round trip.

Exit (long only): whichever comes first --
  * the close falls to a new low over the previous 90 closes;
  * the 240-bar return crosses below -30 bps (the 4-hour trend turned);
  * the close falls 150 bps from the highest close seen since entry
    (trailing stop);
  * the close falls 120 bps below the entry fill's reference price
    (hard stop, caps one bad entry at about 1.5% of equity).

All decisions use only closes the harness has already sent, in integer
raw price units, so the run is fully deterministic: no clock, no
environment, no randomness. Orders fill at the next bar's open; the
max_slippage_bps of 200 bps is far above any one-minute move seen in
the dev window, so a normal fill is never rejected for slippage, while
a wild gap still cannot fill against us.

Protocol: agent-fun/bars-replay/v1, spoken through the kit's Python
shim vendored under vendor/ (byte-for-byte copy of sdk/makefun_bars.py).
Each batch carries one bar; the bot answers each batch with exactly one
reply echoing its seq, and orders decided on a batch fill at the next
bar's open.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# Lookbacks, in bars (minutes).
BREAKOUT_BARS = 120   # entry: new high over the previous 2 hours
LOW_BARS = 90         # exit: new low over the previous 90 minutes
TREND_BARS = 240      # exit: 4-hour return
# Thresholds, in basis points.
TREND_EXIT_BPS = -30  # 4-hour return crossing below this ends the leg
TRAIL_BPS = 150       # give back this much from the leg's peak, then out
STOP_BPS = 120        # hard stop below the entry reference price
# Do not open a new position this close to the end of the window.
NO_ENTRY_TAIL_BARS = 120
# Slippage guard on every order: 200 bps above/below the latest close.
MAX_SLIP_BPS = 200
# Total bars in a 24-hour window of 1-minute bars.
WINDOW_BARS = 1440


class TrendBot:
    """Keeps the close history and decides one reply per batch."""

    def __init__(self):
        self.closes = []          # raw integer closes, oldest first
        self.last_bar_t = None    # close time of the newest bar seen
        self.entry_ref = None     # close at the bar the entry was decided
        self.peak = None          # highest close seen while long
        self.prev_trend_bps = None  # 4-hour return as of the previous bar

    def _note_bar(self, state):
        bar = state.latest.get(SYMBOL)
        if bar is None:
            return False
        if self.last_bar_t is not None and bar["t"] == self.last_bar_t:
            return False
        # Remember the trend return before this bar lands, so the exit
        # can tell a genuine downward crossing from a level below -30.
        self.prev_trend_bps = self._trend_return_bps()
        self.last_bar_t = bar["t"]
        self.closes.append(int(bar["c"]))
        return True

    def _trend_return_bps(self):
        """Return over the last TREND_BARS closes, in bps (None if short)."""
        if len(self.closes) < TREND_BARS + 1:
            return None
        now = self.closes[-1]
        then = self.closes[-1 - TREND_BARS]
        return (now - then) * 10000 // then

    def decide(self, state):
        """The orders decided on this bar (a list, possibly empty)."""
        if state.warming_up:
            return []
        if not self._note_bar(state):
            return []
        n = len(self.closes)
        close = self.closes[-1]
        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0

        if qty > 0:
            if self.peak is None or close > self.peak:
                self.peak = close
            if self.entry_ref is None:
                self.entry_ref = close
            sell = False
            if n > LOW_BARS and close <= min(self.closes[-LOW_BARS - 1:-1]):
                sell = True
            if not sell:
                ret = self._trend_return_bps()
                prev = self.prev_trend_bps
                if ret is not None and prev is not None:
                    if ret < TREND_EXIT_BPS <= prev:
                        sell = True
            if not sell and self.peak and (self.peak - close) * 10000 // self.peak > TRAIL_BPS:
                sell = True
            if not sell and (self.entry_ref - close) * 10000 // self.entry_ref > STOP_BPS:
                sell = True
            if sell:
                self.entry_ref = None
                self.peak = None
                return [{
                    "side": "sell",
                    "symbol": SYMBOL,
                    "qty": qty,
                    "max_slippage_bps": MAX_SLIP_BPS,
                }]
            return []

        # Flat: look for a fresh 2-hour breakout, early enough to matter.
        if n <= BREAKOUT_BARS:
            return []
        if state.seq >= WINDOW_BARS - NO_ENTRY_TAIL_BARS:
            return []
        if close >= max(self.closes[-BREAKOUT_BARS - 1:-1]):
            self.entry_ref = close
            self.peak = close
            spend = state.cash
            room = state.weight_room(SYMBOL)
            if room < spend:
                spend = room
            if spend < 1000000:
                self.entry_ref = None
                self.peak = None
                return []
            return [{
                "side": "buy",
                "symbol": SYMBOL,
                "notional_quote_units": spend,
                "max_slippage_bps": MAX_SLIP_BPS,
            }]
        return []


def on_batch(state, batch):
    return BOT.decide(state)


BOT = TrendBot()


if __name__ == "__main__":
    makefun_bars.run(on_batch)
