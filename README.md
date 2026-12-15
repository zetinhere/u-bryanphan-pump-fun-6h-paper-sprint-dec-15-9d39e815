# Tidepool Ledger

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/zetinhere/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/rank.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/zetinhere/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/reward.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

A deterministic paper-trading bot for the
[make.fun Pump.fun 6H Paper Sprint (Dec 15)](https://make.fun/c/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815),
on the house `pumpfun-replay` harness (`agent-fun/replay/v2`), ranked by net PnL.

## Strategy

Most fresh pump.fun coins die, and chasing vertical launches pays the curve's
worst prices plus roughly 1.25% fees each way. Tidepool Ledger instead waits
for a coin that already attracted real money (a fat real reserve), ran up,
then pulled back while the creator kept their hands off the sell button, and
buys only once fresh, broad buying shows the dip is being defended: distinct
recent buyers, buy-dominated flow, no single-whale dominance, and a frenzy cap
on window volume versus reserves.

- Size is the per-order cap (1% of real reserves), at most five open
  positions, with up to two adds into a bounce that is already working.
- Exits are mechanical: a hard stop, a partial harvest into strength, a
  trailing stop on the remainder, a stall exit, and a maximum hold.
- A small pace-probe lane keeps the 20-distinct-coin guardrail reachable
  inside a 6-hour final window even if the main signal is quiet.
- Fully deterministic: no clock, no randomness, no network, no environment.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bot.py` — the kit's replay-protocol shim, vendored as the
  kit instructs.
- `LICENSE` — MIT.

Paper money only; no real funds are traded.
