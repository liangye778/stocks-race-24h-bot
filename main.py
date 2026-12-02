"""stocks-race-24h-20261202-0400: dip-buying race bot for tokenized US stocks.

One causal strategy runs on every window, dev and race alike -- no window
detection, no schedule, no look-ahead. It trades NVDAX / QQQX / SPYX / TSLAX
against USDC, one 1-minute bar at a time, long only, from $1,000 paper money.

Idea, in one line: buy a sharp 15-minute dip in an asset whose 60-minute
trend is still up, but only while the whole market's 120-minute trend is not
deeply down; then get out on a stop, a trailing stop, a half-position
take-profit, or a time limit -- whichever comes first.

Why this shape (measured on the published dev window, 1,440 one-minute
bars, with the harness's own fill model: 10 bps fee, 5 bps slippage,
constant-product impact against each bar's open depth):

* The dev window is choppy, not trending. Plain trend following loses
  (the kit's momentum baseline: -$36.40, EMA-cross: -$64.77) because
  1-minute closes whipsaw and a full round trip costs ~36 bps at full size.
  Breakouts lose for the same reason. Range trading degenerates on the
  flat bars (QQQX is flat 69% of minutes).
* Buying dips is the one leg with a real edge here: dip buys win 60-80%
  of round trips. But dips keep dipping in a down-drift, so two filters
  are load-bearing: the asset's own 60-minute return must be >= 0, and
  the equal-weight market's 120-minute return must be >= -20 bps. With
  both filters the dip leg is +$7.57 net on dev, 21 trades, 75% wins,
  0.5% max drawdown. Without the market filter the same entries bleed
  in the window's second half; without the trend filter they catch
  falling knives.
* Trade count is a guardrail, not a vanity metric: the race needs >= 20
  filled orders. The half-position take-profit (+0.7%) and the trailing
  stop (-0.4% from the peak, only while in profit) are what lift the
  count from ~12 to 21 without giving the edge away -- each costs a
  little upside, each buys one more filled order and one more chance
  to re-enter on the next dip.

Rules, all in integer basis points off raw closes (deterministic: no
clock, no environment, no randomness, no network):

* ENTRY (per symbol, only when flat in it): 15-minute return <= -35 bps
  AND 60-minute return >= 0 AND market regime on (mean 120-minute
  return of the four symbols >= -20 bps). Buy 30% of equity.
  No new entries in the final 20 batches (a fill there could not earn).
* REGIME OFF: the market filter fails -> sell every position in full
  immediately. Cash is the safe asset in a down-drift.
* EXIT (per symbol): stop -0.6% vs average cost, OR half sold at
  +0.7% (once), OR trailing stop -0.4% from the highest close since
  entry (only while +0.2% or better vs cost), OR 120 batches held.
* SIZING: 30% of equity per entry, one position per symbol, at most
  four positions; buys of one reply never exceed cash on hand.
  max_slippage_bps 300: wide vs the ~20 bps a normal fill moves from
  the latest close, tight enough to refuse a freak gap.

Standard library only. The wire protocol is the kit's Python shim,
vendored byte-identical under vendor/.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- tuned constants (basis points unless noted) ---------------------------
DIP_LB = 15            # dip lookback, bars
DIP_BPS = 35           # enter when the 15-minute return is at or below this
TREND_LB = 60          # asset trend lookback, bars
TREND_MIN_BPS = 0      # asset 60-minute return must be at or above this
REGIME_LB = 120        # market-regime lookback, bars
REGIME_MIN_BPS = -20   # mean 120-minute return of the universe
SIZE_BPS = 3000        # buy size, share of equity (30%)
STOP_BPS = -60         # stop loss vs average cost, bps (-0.6%)
PARTIAL_BPS = 70       # sell half at +0.7% vs average cost
TRAIL_BPS = -40        # trailing stop from peak close since entry, bps
TRAIL_ARM_BPS = 20     # trailing stop only arms at +0.2% vs cost
MAX_HOLD = 120         # exit after this many batches held
LAST_ENTRY_SEQ = 1420  # no new buys once the window is nearly over
MAX_SLIPPAGE_BPS = 300

SYMBOLS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]

# Per-symbol close history, one raw close per batch (carried forward when a
# bar is missing, exactly as the shim's latest close does).
closes = {s: [] for s in SYMBOLS}
# Per-symbol open-trade bookkeeping, keyed by symbol while a position is held.
entry_seq = {}
peak_close = {}
partial_done = {}


def _bps(now, then):
    """Return of `now` vs `then` in integer basis points (None if no base)."""
    if then is None or then <= 0:
        return None
    return (now - then) * 10000 // then


def _avg_cost_price(state, symbol):
    """Average cost of the held position, in raw price units (or None)."""
    holding = state.positions.get(symbol)
    if holding is None or holding.qty <= 0:
        return None
    info = state.symbols[symbol]
    # cost_quote_units is total USDC spent (quote_scale decimals);
    # price units are per whole token at price_scale, qty at qty_scale.
    scale = 10 ** (info["qty_scale"] + info["price_scale"]
                   - state.hello["capital"]["quote_scale"])
    return holding.cost * scale // holding.qty


def _regime_on(state):
    """True while the equal-weight market's 120-minute return is >= -20 bps."""
    i = state.seq
    if i < REGIME_LB:
        return False
    total = 0
    for s in SYMBOLS:
        hist = closes[s]
        if len(hist) <= REGIME_LB or hist[i] is None or hist[i - REGIME_LB] is None:
            return False
        total += _bps(hist[i], hist[i - REGIME_LB])
    return total // len(SYMBOLS) >= REGIME_MIN_BPS


def on_batch(state, batch):
    if state.warming_up:
        return []
    i = state.seq
    for s in SYMBOLS:
        closes[s].append(state.close(s))
    # Forget bookkeeping for positions the harness no longer holds.
    for s in list(entry_seq):
        if s not in state.positions:
            entry_seq.pop(s, None)
            peak_close.pop(s, None)
            partial_done.pop(s, None)

    orders = []
    regime = _regime_on(state)

    if not regime:
        # Market regime off: flatten everything, take no new risk.
        for symbol in list(state.positions):
            holding = state.positions[symbol]
            orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
        return orders

    cash_left = state.cash
    # Never open more positions than the harness allows, whatever the
    # universe size: the cap (10 here) binds before the symbol list does
    # if a future window ever carried more symbols.
    max_positions = state.hello["caps"]["max_open_positions"]
    for symbol in SYMBOLS:
        hist = closes[symbol]
        price = hist[i]
        if price is None:
            continue
        held = symbol in state.positions
        if not held:
            if i >= LAST_ENTRY_SEQ or i < TREND_LB:
                continue
            if len(state.positions) + sum(
                    1 for o in orders if o["side"] == "buy") >= max_positions:
                continue
            dip = _bps(price, hist[i - DIP_LB]) if i >= DIP_LB else None
            trend = _bps(price, hist[i - TREND_LB])
            if dip is not None and dip <= -DIP_BPS and trend is not None \
                    and trend >= TREND_MIN_BPS:
                size = state.equity * SIZE_BPS // 10000
                room = state.weight_room(symbol)
                if room < size:
                    size = room
                if size >= 1000000 and size <= cash_left:
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": size,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
                    cash_left -= size
                    entry_seq[symbol] = i
                    peak_close[symbol] = price
                    partial_done[symbol] = False
            continue

        # Held: manage the exit.
        holding = state.positions[symbol]
        cost = _avg_cost_price(state, symbol)
        if cost is None:
            continue
        if price > peak_close.get(symbol, price):
            peak_close[symbol] = price
        ret = _bps(price, cost)
        trail = _bps(price, peak_close[symbol])
        if not partial_done.get(symbol, False) and ret >= PARTIAL_BPS:
            qty = holding.qty // 2
            if state.value(symbol, qty) >= 1000000:
                orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                partial_done[symbol] = True
                continue
        if ret <= STOP_BPS \
                or i - entry_seq.get(symbol, i) >= MAX_HOLD \
                or (ret >= TRAIL_ARM_BPS and trail <= TRAIL_BPS):
            orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    return orders


makefun_bars.run(on_batch)
