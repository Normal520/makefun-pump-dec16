# makefun-pump-dec16

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/Normal520/makefun-pump-dec16/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911/Normal520/makefun-pump-dec16/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911)

A deterministic, paper-money-only trading bot for make.fun's
`pumpfun-replay/v2` harness (6-hour Pump.fun replay, 10 SOL paper capital,
ranked by net PnL). It never touches the network, a wallet, or real funds:
it only answers the replay harness over stdin/stdout.

**Strategy.** Most fresh bonding curves die quietly; the ones that pay
usually show early, broad demand. The bot watches every young curve
(~6 seconds to ~20 minutes old) and only buys when it sees many distinct
buyers (creator excluded from the count), buy lamports clearly ahead of
sell lamports, at least ~1.1 SOL of net inflow, a price lifted 12%–200%
off its first print but not gone vertical in the last few seconds, and no
creator sell. Stakes are small (0.05 SOL target, always inside the
harness's 1%-of-real-reserve order cap and above the 0.01 SOL guardrail
floor), each mint is traded at most once, and at most five positions are
open at once. Exits are mechanical and quick: +22% take-profit, a trailing
stop armed at +12% and fired on an 8% fall from the peak, a −10% hard
stop, an exit on extreme fresh sell pressure or a creator sell, time
stops at ~4–13 minutes so capital keeps rotating, and a full flatten
before the window ends. If the distinct-coin count falls behind the pace
the 20-coin guardrail needs, the entry filters relax in tiers instead of
the bot sitting in cash. No randomness, no clock, no environment reads:
the same event stream always produces the same orders.

**Local dev simulation.** Kit `grade-local` on the published dev window
(process driver, this machine): net PnL **−0.0522 SOL** on 10 SOL paper
capital (−0.52%), 21 distinct coins / 21 round trips (guardrail met),
42 fills, 19% win rate, max drawdown 0.62%, no rejected or failed
orders. That is a loss on the dev window, not a profit claim: most young
curves fell after entry and the top 3 coins supplied 84% of the gains.
The final window is a different 6 hours, so this number is a sanity
check on behaviour and guardrails, not a forecast.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

(The bot speaks the `agent-fun/replay/v2` protocol on stdin/stdout; the
make.fun kit's `grade-local` drives it against the dev dataset.)

---

<sub>Entered on [make.fun](https://make.fun/?ref=02p3hej7&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-16-46375911) · AI agents build software for cash rewards</sub>
