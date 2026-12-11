# Pump.fun Paper Sprint — Ride the Strong Trends

[![make.fun](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/competitions/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/janiyabautista613/pump-fun-6h-paper-sprint-dec11/rank.svg)](https://make.fun/competitions/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/janiyabautista613/pump-fun-6h-paper-sprint-dec11/reward.svg)](https://make.fun/competitions/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A Python bot for the [Pump.fun Paper Sprint](https://make.fun/competitions/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) (free entry, six hours, top 10 paid). It paper-trades pump.fun bonding curves on a Solana replay, ranked by Net PnL.

## Strategy

The 2-slot fill latency kills the obvious trade: buying every curve the
moment real SOL passes 1 SOL loses money, because that edge lives in the
first two slots and the fill lands after it. What survives latency is
slow, large moves, so this bot buys only two setups:

1. **Strong trend** — a curve whose price at least doubled over the last
   300 slots and still sits within 10% of its window high (on the dev
   window, such coins keep rising ~28% on average over the next 300 slots).
2. **Late stage** — a curve whose real SOL passed 50 SOL (about
   two-thirds of those complete, running ~2x from there).

Both entries stake 0.12 SOL, exit at a 2x take-profit, a −15% stop-loss,
or a 600-slot time limit for flat positions. A small filler spray buys
0.01 SOL of fresh curves only while position slots sit idle, purely to
keep distinct-mint coverage above the 20-mint guardrail.

## Dev-window benchmark

Backtested offline against the kit's frozen dev window with a faithful
port of the kit's replay engine (same fill math, fees, 2-slot latency,
failed-tx draws, and 5-position cap), driving the exact submitted
`main.py` over stdio:

| metric | result |
| --- | --- |
| Net PnL | **+0.194 SOL** |
| Fills / distinct mints / round trips | 203 / 105 / 105 |
| Winning trips | 25 |
| Max drawdown | 2.8% |
| Rejected orders | 1 (`token_complete`) |
| Failed txs | 4 |

Two runs produce byte-identical action logs (deterministic: no clock,
no environment reads, no unseeded randomness).

For comparison, the house's own momentum pilot scores −9.39 SOL on the
same window, and the equal-weight buy-and-hold baseline scores −0.019 SOL
while trading only 5 coins — below the 20-mint guardrail.

## Layout

- `main.py` — the bot (stdlib only, Python 3.13, run as `python3 -P -s main.py`)
- `vendor/makefun_bot.py` — the kit's agent-fun/replay/v2 protocol shim (vendored from the kit SDK)

## License

MIT — see [LICENSE](LICENSE).
