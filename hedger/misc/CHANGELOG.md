# Changelog

All notable changes to `hedger` are recorded here. Reflection-cycle commits append entries automatically; human commits should follow the same pattern.

The format is loosely based on [Keep a Changelog](https://keepachangelog.com/), but optimised for the reflection cycle to read and write.

---

## 2026-12-27 — Failed bar fetches are journalled and counted per symbol in the brief

**Scope:** observation (runner journal and reflection brief). No strategy, sizer, broker or risk-middleware change; nothing on the trading path reads the new store, and a failed journal write never fails the tick.

**Changed:** `hedger/data/stores.py` (new mall slot `fetch_failures`). `hedger/live/runner.py` (`_journal_fetch_failure`, called where `fetch_failed` was only logged). `hedger/reflection/monitor.py` (the brief gains `fetch_failures`: per symbol, the count, latest time and latest error; `{}` when there were none). `tests/test_runner_orders.py` (two tests: a failing source submits nothing and shows up in the brief; a mall without the slot still completes the tick).

**Why:** The oldest carried TODO. A failed fetch makes the strategy skip that symbol for the tick, but the brief never said so. Today's brief shows 23 BTC signals for 24 hours, and telling a harmless window edge from a missed fetch still meant grepping the service log, as in November when rate limiting dropped hourly signals. Now an empty `fetch_failures` answers it. This took three source files, not two: slot, writer, reader.

**Metrics (90-day backtest via the CLI, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source, Alpaca fees):**
- Before: sharpe=-0.500, mdd=-9.15%, n_trades=314, final NAV 94,168
- After:  identical (observation only)

`pytest` with doctests green (287 passed, 1 skipped). `grep risk_budget hedger/` unchanged.

**Learned today (from the brief):**
- **A weekend window, BTC alone:** 23 signals (hour 22 is the window edge; the service log has no `fetch_failed` since 12-23), 9 decisions, 3 fills. BTC crossed up at the 13:00 bar after scoring 0.0 all morning; it was held throughout (Question 5).
- **Churn around the cap again:** two trims near 50k, then a buy at 49.5k an hour after the second trim (Question 4).
- **The one drift is the in-kind fee** (implied rate 0.00250), `n_unexplained_drifts` = 0. No fee rows, news, unfilled orders or failed reflections.

**Watch tomorrow:**
- Needs a `serve` restart: until then the brief has no `fetch_failures` key. After it, expect `{}`; any count means that symbol was skipped for that many ticks.

**TODO (next cycles, in priority order):**
1. After Question 7: pin `feed=` and/or add a `sessions=` filter to `AlpacaSource.bars`, and backtest both shapes.
2. Runner: skip float-noise re-journalling of stale bars while the market is closed.
3. Carried over: Questions 3, 4, 5 and 7.

---

## 2026-12-23 — `hedger backtest --min-trade-frac` previews a rebalance band from the CLI

**Scope:** observation (backtest tooling). Nothing on the live path changes: the runner, sizer, strategies and risk middleware are untouched, and the CLI default keeps the live runner's dust threshold, so `hedger backtest` with no new flag gives the same numbers as before.

**Changed:** `hedger/tools.py` (`backtest` gains the keyword `min_trade_frac=None`; when set it passes `partial(min_trade_notional, nav_frac=...)` as `backtest_simple`'s `min_trade`). `tests/test_backtest.py` (one test: the default equals `--min-trade-frac=0.0005`, the live value, and a wide band trades less than no band; it fails on the old code).

**Why:** TODO 4 from 2026-12-20, and today's brief again: BTC alone made 10 fills (6 buys, 4 trims) churning around its 10% cap as the price moved between about 46.3k and 49.2k, each buy paying the 0.25% in-kind fee. Question 4 (a rebalance band) has had its evidence since 2026-12-16, but rechecking it needed Python. Now any cycle, or the owner, can run it from the CLI. (A `%` in a CLI docstring breaks argparse's `--help`; the CLI surface test caught it.)

**Metrics (90-day backtest via the CLI, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source, Alpaca fees, same window):**
- Before (default, the live threshold): sharpe=-0.565, mdd=-9.15%, n_trades=301, final NAV 93,455
- After (default): identical by construction
- Band sweep with the new flag: `0.0025` 36 trades, sharpe -0.566, mdd -9.16%; `0.005` 17, -0.563, -9.12%; **`0.01` 7, -0.561, -9.02%, NAV 93,627**; `0.02` 5, -0.565, -8.90%.

The 1%-of-NAV band again improves both risk metrics and removes 98% of trades, the same answer as the 2026-12-16 table on a later window. `pytest --doctest-modules hedger tests` green (284 passed, 1 skipped). `grep risk_budget hedger/` unchanged.

**Learned today (from the brief):**
- **A weekday, but only BTC traded:** 67 signals (22 SPY, 22 QQQ, 23 BTC), 24 decisions, 10 orders, 10 fills, all BTC. SPY and QQQ had no fills.
- **All six drifts are the in-kind fee** (implied rate 0.00250), `n_unexplained_drifts` = 0. Six fee rows were journalled (CFEE posting continues), no news, no unfilled orders, no failed reflections.

**Watch tomorrow:**
- Nothing on the live path changes. To recheck Question 4 on any window: `hedger backtest --strategy sma_crossover --symbols SPY,QQQ,BTC/USD --days 90 --timeframe 1h --min-trade-frac 0.01`.

**TODO (next cycles, in priority order):**
1. After Question 7: pin `feed=` and/or add a `sessions=` filter to `AlpacaSource.bars`, and backtest both shapes.
2. Runner: skip float-noise re-journalling of stale bars while the market is closed.
3. Journal `fetch_failed` in the runner, then count it per symbol in the brief.
4. Carried over: Questions 3, 4 (now one CLI flag to recheck), 5 and 7.

---

## 2026-12-20 — `hedger backtest` charges the configured broker's fees by default

**Scope:** observation (backtest/paper parity). Nothing on the live path changes: the runner, the sizer, the strategies and the risk middleware are untouched. `backtest_simple`'s own default (flat 5 bps) is unchanged, so library callers get the same numbers as before; only the CLI command's default moves.

**Changed:** `hedger/execution/brokers.py` (new `fee_schedule(spec, *, default_bps=5.0)`, with doctests: an `alpaca` or `alpaca:*` broker name gives `alpaca_fee_bps`, a number gives a flat rate, any other name gives the flat default). `hedger/tools.py` (`backtest` gains `fees="broker"` and `config=None`: by default it reads the broker from `config.toml` and passes its schedule as `fee_bps`; `--fees=5` restores the old flat rate). `tests/test_backtest.py` (one test: with `alpaca:paper` configured a crypto-only backtest ends below `--fees=5`, which ends below `--fees=0`; it fails on the old code).

**Why:** TODO 1 from 2026-12-16. The previous cycle added `alpaca_fee_bps` but `hedger backtest`, the command every cycle runs for its metrics block, still charged a flat 5 bps on everything. Alpaca charges SPY/QQQ nothing and BTC 0.25% in kind, which is exactly the drift the brief keeps labelling `in_kind_fee`. CLI numbers now describe the configured venue, and the flat rate is one flag away.

**Metrics (90-day backtest via the CLI, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source, same window):**
- Before (`--fees=5`, the old default): sharpe=-0.587, mdd=-9.13%, n_trades=292, final NAV 93,292
- After (default, `alpaca:paper` schedule): sharpe=-0.591, mdd=-9.15%, n_trades=292, final NAV 93,246

The after run is slightly worse because it is more honest, the same delta as on 2026-12-16 (the change from -0.705 then is the moving window). `pytest --doctest-modules hedger tests` green (283 passed, 1 skipped). `grep risk_budget hedger/` unchanged.

**Learned today (from the brief):**
- **A weekend window, BTC alone:** 23 signals (hour 22 is the window edge), 18 decisions, all at the 10% target with score 1.0. Six fills (four buys, two trims) as BTC moved between about 46.3k and 47.1k: round-the-cap churn, each buy paying the 0.25% in-kind fee. Question 4 again; its sweep table (2026-12-16) still says a 1%-of-NAV band would remove almost all of it.
- **All four drifts are the in-kind fee** (implied rate 0.00250), `n_unexplained_drifts` = 0. No fee rows journalled in the window (Alpaca's CFEE lag), no news, no unfilled orders, no failed reflections.

**Watch tomorrow:**
- Nothing on the live path changes. The next cycle's CLI backtest numbers use Alpaca's schedule by default; compare them with this entry's "after" row, not with older entries' flat-5-bps rows.

**TODO (next cycles, in priority order):**
1. After Question 7: pin `feed=` and/or add a `sessions=` filter to `AlpacaSource.bars`, and backtest both shapes.
2. Runner: skip float-noise re-journalling of stale bars while the market is closed.
3. Journal `fetch_failed` in the runner, then count it per symbol in the brief.
4. Let `hedger backtest` take `--min-trade-frac` so a Question 4 band can be checked from the CLI.
5. Carried over: Questions 3, 4, 5 and 7.

---

## 2026-12-16 — The backtest can charge Alpaca's fees per symbol, and Question 4 gets its sweep table

**Scope:** observation (backtest/paper parity). The default flat 5 bps is unchanged, so every existing backtest gives the same numbers. Nothing on the live path changes: the live broker is `alpaca:paper`, not `PaperBroker`. No strategy, sizer default or risk-middleware change.

**Changed:** `hedger/execution/brokers.py` (new `alpaca_fee_bps(symbol, *, crypto_bps=25.0, other_bps=0.0)`, with doctests; `PaperBroker.fee_bps` may now be a function of the symbol, with a doctest). `hedger/backtest/engine.py` (`backtest_simple`'s `fee_bps` accepts the same, documented). `tests/test_backtest.py` (one test: with `alpaca_fee_bps` the equity pays no fee and the crypto pair does; the flat default still charges both). `hedger/misc/docs/QUESTIONS.md` (Question 4 gains the sweep table).

**Why:** TODO 1 from 2026-12-13. The backtest charged 5 bps on every trade, but Alpaca charges SPY/QQQ nothing and BTC 0.25% in kind, so a rebalance-band sweep could not price the trades it removes. One seam, defaulting to the old flat rate.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source, same window):**
- Before (flat 5 bps): sharpe=-0.701, mdd=-9.13%, n_trades=280, fees $29, final NAV 92,128
- After (`fee_bps=alpaca_fee_bps`): sharpe=-0.705, mdd=-9.15%, n_trades=280, fees $75, final NAV 92,084

The after run is slightly worse because it is more honest, not because anything regressed. Sweep of `min_trade_notional(nav_frac=…)` with Alpaca fees: 0.0005 (today) 280 trades, sharpe -0.705; 0.0025 36, -0.705; 0.005 15, -0.705; **0.01 6, -0.698, mdd -9.01%**; 0.02 5, -0.706, mdd -8.98%. At 1% of NAV both risk metrics improve and trades fall by 98%. The money is small (about $160 over 90 days) because the bot mostly holds. The table is in Question 4. `pytest --doctest-modules` green (281 passed, 1 skipped). `grep risk_budget hedger/` unchanged.

**Learned today (from the brief):**
- **A quiet weekday:** 67 signals, 1 decision, 0 orders, 0 fills, no drifts, no fees, no news. SPY and BTC scored 0.0 all window.
- **QQQ crossed up at the 21:00 bar** (fast 634.28 vs slow 633.89). The decision was its 10% target, about $19 from the position already held, under today's ~$47 dust threshold, so no order. That is correct behaviour.
- **Unrealised losses keep growing on flat signals:** SPY ~693 against a 750 basis and QQQ ~634 against 705. A flat score still does not exit (Question 5).

**Watch tomorrow:**
- Nothing on the live path changes. If QQQ keeps scoring 1.0, expect no QQQ orders unless it drifts more than ~$47 from 10%.

**TODO (next cycles, in priority order):**
1. Have `hedger backtest` pick `alpaca_fee_bps` when the configured broker is Alpaca, so CLI numbers use the real fee schedule.
2. After Question 7: pin `feed=` and/or add a `sessions=` filter to `AlpacaSource.bars`, and backtest both shapes.
3. Runner: skip float-noise re-journalling of stale bars while the market is closed.
4. Journal `fetch_failed` in the runner, then count it per symbol in the brief.
5. Carried over: Questions 3, 4 (now with evidence), 5 and 7.

---

## 2026-12-13 — The backtest skips dust rebalances with the same threshold as the live runner

**Scope:** observation (backtest/paper parity). The live trading path is unchanged: the runner's threshold moved into a shared helper with identical values. No strategy, sizer default or risk-middleware change.

**Changed:** `hedger/execution/sizing.py` (new `min_trade_notional(nav, *, floor=1.0, nav_frac=0.0005)`, with doctests: the one dust threshold). `hedger/live/runner.py` (uses it instead of the inline `max(1.0, 0.0005 * nav)`). `hedger/backtest/engine.py` (`backtest_simple` gains the keyword-only `min_trade`, default `min_trade_notional`, and skips a rebalance whose notional is below it). `tests/test_backtest.py` (one test: the default skips sub-threshold rebalances that `min_trade=lambda nav: 0.0` would trade; it fails on the old code).

**Why:** Drift between backtest and paper. Live skips any order under max($1, 0.05% of NAV), about $48 today, but `backtest_simple` only skipped `|qty| < 1e-9`, so it re-traded every cent of drift around the 10% target. Every 90-day `n_trades` since May (2600+) described a bot paper never was: about nine in ten of those trades are ones live would drop. It also leaves one seam for Question 4: a rebalance band is now one keyword on both paths, which a cycle can sweep in the backtest before the owner decides anything for live.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source, same window):**
- Before: sharpe=-0.517, mdd=-8.64%, n_trades=2653, final NAV 94,214
- After:  sharpe=-0.516, mdd=-8.63%, n_trades=281, final NAV 94,229

Both risk metrics improve slightly; the trade count falls by 89%. The backtest still charges 5 bps, not BTC's 0.25% in-kind fee, so the gap would be larger with the real fee. `pytest` green (226 passed, 1 skipped, including the new test and doctests). `grep risk_budget hedger/` unchanged.

**Learned today (from the brief):**
- **A weekend window:** BTC alone, 23 signals (hour 22 is the window edge), all scoring 1.0, so every decision was the 10% target. Five fills (two buys, three trims) churned around the cap as the price moved between about 47.5k and 48.4k, each paying the 0.25% in-kind fee: Question 4 again.
- **Both drifts are the in-kind fee** (implied rate 0.00250), `n_unexplained_drifts` = 0. No fee rows journalled in the window and no news.
- **`serve` has been restarted since 12-09:** the brief carries `bar_hours_utc`, so PRs #28 and #30 are live.

**Watch tomorrow:**
- Nothing on the live path changes. The next cycle's 90-day `n_trades` should be in the hundreds, not thousands; compare it with the brief's daily fill counts (about 5 a day on BTC, a few on SPY/QQQ on weekdays) rather than with older entries.

**TODO (next cycles, in priority order):**
1. Sweep `min_trade` (e.g. `nav_frac` 0.0005, 0.0025, 0.005, 0.01) in the backtest, with `fee_bps` set to 25 for BTC, and put the table into Question 4.
2. After Question 7: pin `feed=` and/or add a `sessions=` filter to `AlpacaSource.bars`, and backtest both shapes.
3. Runner: skip float-noise re-journalling of stale bars while the market is closed.
4. Journal `fetch_failed` in the runner, then count it per symbol in the brief.
5. Carried over: Questions 3, 4, 5 and 7.

---

## 2026-12-09 — The brief lists the UTC hours of each symbol's bars, after Alpaca added the overnight session

**Scope:** observation (reflection brief). No strategy, sizer, broker or risk-middleware change; nothing on the trading path reads the brief.

**Changed:** `hedger/reflection/monitor.py` (new `_bar_hours_utc`, with a doctest; each `by_symbol` entry that has signals in the window gains `bar_hours_utc`, the sorted UTC hours of the bars it was scored on). `tests/test_brief.py` (one new test: an overnight bar shows up as hour 3, and a symbol with fills but no signals has no field). It fails on the old code. `hedger/misc/docs/QUESTIONS.md` (Question 7).

**Why:** Today's surprise. From 2026-12-07 Alpaca's default stock-bar feed returns SPY/QQQ bars for the overnight session (02:00-08:00 UTC), 22-23 bars a weekday instead of 16. hedger sets no `feed=`, and alpaca-py has not changed since May, so the change came from Alpaca's side and nothing in the brief showed it: a higher SPY/QQQ signal count looked like the stale-bar re-journalling of TODO 1. The 20/50 SMA is a bar count, so its lookback shrank from about 3 days to about 2, partly onto thin prints (0.45% of SPY's and 1.7% of QQQ's volume since 12-07). Recomputing the score without those bars changes QQQ on 4 of 45 non-overnight bars since 12-07, including the 18:00 and 19:00 UTC bars today (0 with them, 1 without). SPY is not affected. Whether to filter them changes trading inputs, so it is Question 7 for the owner; this change only makes the bar shape visible.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source):** sharpe=-0.469, mdd=-8.64%, n_trades=2617, final NAV 94,881. The brief is not on the backtest path, so before and after are identical by construction; the change from -0.574 on 2026-12-06 is the moving window. `pytest` green (224 passed, 1 skipped). Replaying `daily_brief` on the real journal at today's window gives today's counts, with SPY and QQQ at hours 0, 2-21 and 23, and BTC at 0-21 and 23. Hour 22 is missing for all three because that bar sits on the window's start edge.

**Learned today (from the brief and the journals):**
- **SPY scored 0.0 all window** (fast about 721.9 vs slow just above), so it had no decisions and no orders. The position is held (Question 5).
- **BTC churned around its 10% cap:** three trims (10:32, 13:32, 15:32) as the price rose from about 48.7k to 50.7k, one buy at 19:32 after a dip, and another trim at 21:32. That makes five round-the-cap trades, each paying the 0.25% in-kind fee. This is Question 4 (rebalance band) again, now at a larger scale.
- **Both drifts are the in-kind fee** (implied rate 0.00250), `n_unexplained_drifts` = 0. Two fee rows were journalled. No news (the SPY/QQQ news feed has been empty upstream since November).
- **`serve` still runs the 2026-12-04 tree**, so PR #28 (skip unchanged journal values) is not live. The duplicated SPY 00:00 signal row today is float noise that #28 would not catch either (TODO 1).

**Watch tomorrow:**
- Takes effect after a `serve` restart, together with #28. After the restart, SPY and QQQ should list hours 0, 2-21 and 23 on a weekday. If hours 2-8 disappear, Alpaca reverted the feed. If they shrink to 13-20, the feed went regular-session only. Either way, read Question 7.

**TODO (next cycles, in priority order):**
1. Once Question 7 is answered: pin `feed=` and/or add a `sessions=` filter keyword to `AlpacaSource.bars`, then backtest both shapes.
2. Runner: skip a signal or decision for a bar `ts` that is already journalled while the market is closed, or round the MA values in the signal `meta` (float-noise copies).
3. Journal `fetch_failed` in the runner, then count it per symbol in the brief.
4. Carried over: Questions 3, 4, 5, and now 7.

---

## 2026-12-06 — The JSON-lines journals stop appending a value that has not changed

**Scope:** observation (journal storage). No strategy, sizer, broker or risk-middleware change; every reader sees exactly the same mapping as before.

**Changed:** `hedger/data/stores.py` (`JsonlStore.__setitem__` skips the append when the key already holds a value equal in JSON form; new `_json_equal`; doctests for both). `tests/test_stores.py` (new: an identical rewrite, in the same process and after a reload, adds no line; a changed value is appended and wins on reload). The first test fails on the old code.

**Why:** TODO 3, plus part of TODO 2. Over this weekend each hourly tick re-wrote Friday's last SPY and QQQ signal: 46 rows for one bar each. Across the live journal, 3,788 of 15,285 signal rows and 2,753 of 7,216 decision rows re-write a value identical to the one already stored for that key. They carry no information but grow the files and the `serve` start-up load. Positions, fills, orders, drifts and fees have no such rows, so nothing else changes. One trade-off: a process whose in-memory copy is stale and re-writes the old value no longer overrides a newer row from another process. Only `serve` writes the trading slots, so this does not happen today.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source):** sharpe=-0.574, mdd=-8.64%, n_trades=2631, final NAV 93,970. The store is not on the backtest path, so before and after are identical by construction and the "before" run was not repeated. The drop from -0.385 on 2026-12-02 is the moving window (BTC fell from about 59k to 46k). `pytest` green (223 passed, 1 skipped).

**Learned today (from the brief and the journals):**
- **`serve` was restarted on 2026-12-04 06:32**, so PRs #24 to #27 are live. Today's brief carries `cause`, `fees`, `recent_reflections` (five `ok`) and `suspect_cost_basis` (BTC/USD alone, as expected).
- **A quiet weekend window.** 23 BTC signals, 4 decisions: BTC scored 1.0 from 18:00. A buy at 18:32 lifted BTC back to the 10% cap, and a small trim followed at 20:32 once the price rose. Two fees for one move is Question 4 again.
- **The one drift is the 0.25% in-kind fee** (implied rate 0.0025000), `n_unexplained_drifts` = 0. No `CFEE` was posted in the window; Alpaca posts it with a lag, as before.
- **The remaining stale-bar copies are not exact duplicates.** Of the 46 SPY rows, 5 distinct values remain: four differ only in the last float digits of `fast_ma`/`slow_ma` (summation order), and one reflects a revised bar. The exact skip cannot catch those, so TODO 2 still stands.

**Watch tomorrow:**
- Takes effect only after a `serve` restart. After it, a closed-market night should add at most a handful of SPY/QQQ signal rows per bar, not one per hour. `signals.jsonl` and `decisions.jsonl` should grow more slowly; the brief's counts should not change.

**TODO (next cycles, in priority order):**
1. Runner: skip a signal or decision for a bar `ts` that is already journalled while the market is closed, or round the MA values in the signal `meta`, to catch the float-noise copies.
2. Journal `fetch_failed` in the runner, then count it per symbol in the brief.
3. Optional owner chore, with `serve` stopped: compact `news.jsonl` (62,233 of 66,969 rows are redundant copies left over from before PR #20) and the signal/decision journals by loading each store and calling `_flush()`.
4. Carried over: Questions 3, 4 and 5.

---

## 2026-12-02 — The brief flags positions whose cost basis is zero or negative

**Scope:** observation (reflection brief). No strategy, sizer, broker or risk-middleware change; nothing on the trading path reads the brief.

**Changed:** `hedger/reflection/monitor.py` (new `_suspect_cost_basis`, with a doctest; the brief gains `suspect_cost_basis`, the held positions of the latest snapshot whose `avg_price <= 0`, each as `symbol`, `qty`, `avg_price`; flat positions and rows without a price are skipped). `tests/test_brief.py` (one new test, a later snapshot with a negative BTC basis flags BTC only; the empty-mall test also expects `[]`). Both fail on the old code.

**Why:** TODO 1 (second half), carried since 2026-10-18. Alpaca paper still reports a negative `avg_price` for BTC/USD, its own cost-basis artefact from the 2026-10-16 sell-down. Nothing on the live path reads it, but every cycle had to notice the sign by eye and re-explain it, and any per-position P&L built on it would be silently wrong. `<= 0` rather than `< 0` because the original `BTCUSD` position carried `0.0`, which is just as unusable.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source):** sharpe=-0.385, mdd=-7.14%, n_trades=2597. The brief is not on the backtest path, so before and after are identical by construction and the "before" run was not repeated; the change from -0.397 on 2026-11-29 is the moving window. `pytest` green (221 passed, 1 skipped). Replaying `daily_brief` on the real journal at today's window gives today's counts, flags BTC/USD only, labels both drifts `in_kind_fee` (`n_unexplained_drifts` = 0) and lists five `ok` sessions.

**Learned today (from the brief and the journals):**
- **A normal weekday, and nothing went wrong.** 53 signals, 45 decisions, 4 orders, 4 fills: three BTC rebalances and one SPY trim back to the 10% target at the 15:00 bar. All three symbols scored 1.0. No `fetch_failed`, no `submit_failed`, no news.
- **Both drifts are the crypto fee to the digit.** Unexplained / bought = 0.0025 exactly on both BTC buys (23:00 and 10:00), Alpaca's 0.25% in-kind fee. The journalled `CFEE` rows match the first one. Not a bug.
- **The SPY/QQQ signal counts (15 each, not 7) are TODO 2 again:** each closed-market hour re-journals the last session bar's signal and decision and logs `skip_equity_outside_hours`.
- **`serve` still runs the 2026-11-19 tree**, so today's brief again lacks the fields of PRs #24 and #26, and PR #25 is not live. This change waits for the same restart.

**Watch tomorrow:**
- After a `serve` restart: the brief should carry `suspect_cost_basis` with BTC/USD alone. A new symbol in it means a broker-side basis reset worth a look; an empty list means Alpaca repaired the basis.

**TODO (next cycles, in priority order):**
1. Brief: count `fetch_failed` per symbol. It is only logged today, so this needs the runner to journal it first (runner + monitor).
2. Runner: skip journalling a signal or decision whose bar `ts` was already journalled (stale bar while the market is closed).
3. Consider `JsonlStore.__setitem__` skip-unchanged.
4. Carried over: Questions 3, 4 and 5.

---

## 2026-11-29 — The brief lists the last reflection sessions and counts the failed ones

**Scope:** observation (reflection brief). No strategy, sizer, broker or risk-middleware change; nothing on the trading path reads the brief.

**Changed:** `hedger/reflection/monitor.py` (new `_recent_reflections`, with doctests; the brief gains `recent_reflections`, the last N sessions from `mall["reflections"]` oldest first, with `ts`, `tag`, `status`, `returncode`, `cost_usd`, `cost_over_cap`, plus a 300-char `summary_tail` only for non-`ok` rows, and `n_failed_reflections`; `daily_brief` gains the keyword-only `n_reflections`, default 5. The list is not windowed, because cycles run every 3–4 days. Legacy rows without `status` read as `ok`, since only passes were recorded before 2026-11-11.) `tests/test_brief.py` (two tests: a rolled-back cycle shows up with its tail and is counted, and a mall without a `reflections` slot gives an empty list). Both fail on the old code.

**Why:** TODO 1 (first part), carried since 2026-11-11. Since then every cycle writes a row with its outcome, but nothing read them back: a rolled-back or timed-out cycle, or a cost overrun, was visible only to someone who opened `reflections.jsonl` or `journalctl`. The next session now sees whether its predecessor's work was kept, and what it cost, in the brief it is handed.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC/USD, 1h, alpaca source):** sharpe=-0.397, mdd=-7.14%, n_trades=2697, final NAV 96,093. The brief is not on the backtest path, so these are identical by construction and the "before" run was not repeated; the change from -0.451 on 2026-11-25 is the moving window. `pytest` green (220 passed, 1 skipped). Replaying `daily_brief` on the real journal at today's window gives the same counts as today's brief, plus five `ok` sessions (11-11 to 11-25) and `n_failed_reflections` = 0.

**Learned today (from the brief and the journals):**
- **A quiet weekend window, and nothing went wrong.** 0 decisions, orders and fills. BTC scored 0.0 all window, by a hair (fast 59,487 vs slow 59,505 at 21:00), and is still held (Question 5). All 24 hourly BTC bars were journalled; 23 in the brief is the window edge again. No `fetch_failed`, no drifts, no news. One trading-stream websocket drop at 22:12 on 11-28, restarted by alpaca-py itself.
- **SPY and QQQ flipped back to 1.0 at Friday's 21:00 bar** (SPY fast 724.2 > slow 718.4; QQQ 642.8 > 637.8), so the positions held through the flat spell (Question 5) are in line with the signal again. The brief shows no SPY/QQQ signals only because the bar's `ts` is Friday's. Each closed-market hour still re-journals that bar's decisions and logs a `skip_equity_outside_hours` (TODO 2).
- **`serve` still runs the 2026-11-19 tree**, so today's brief again lacks PR #24's `cause`, `n_unexplained_drifts` and `fees`. PR #25 and this change wait for the same restart.
- **Alpaca posts `CFEE` again.** None was posted from 11-16 until 11-22, but since then BTC-denominated and USD `CFEE` rows arrive, on 11-22, 11-23, 11-24 and 11-27, some on the day of the trade. That answers the 2026-11-22 watch item: the fee journal can be used for crypto cost again, though the drift label by implied rate is still the faster signal.

**Watch tomorrow:**
- Takes effect only after a `serve` restart (together with PRs #24 and #25). After it, the brief should carry `recent_reflections` with this session as the last `ok` row. Any non-`ok` row means a cycle's work was discarded or never ran: read its `summary_tail`, then `journalctl -u hedger` around its `ts`.

**TODO (next cycles, in priority order):**
1. Brief: count `fetch_failed` per symbol (signals vs ticks); flag `avg_price < 0`.
2. Runner: skip journalling a signal or decision whose bar `ts` was already journalled (stale bar while the market is closed).
3. Consider `JsonlStore.__setitem__` skip-unchanged.
4. Carried over: Questions 3, 4 and 5.

---

## 2026-11-25 — Reconcile counts an order's final fill even when a partial row was journalled first

**Scope:** observation (fill-journal accounting in `reconcile`). No strategy, sizer, broker or risk-middleware change. Orders are submitted exactly as before.

**Changed:** `hedger/live/runner.py` (new `_one_row_per_order`, with a doctest: one journalled fill row per `order_id`, and a final row replaces an earlier `partial_fill` row; `_fill_qty_by_symbol` uses it instead of first-row-wins. Rows without an `order_id` are no longer collapsed into one.) `tests/test_reconcile.py` (one test: a partial row journalled under one run id, then the final row under another, now gives no drift; it fails on the old code with a false 4.5 drift).

**Why:** TODO 1, carried since 2026-11-18. Since PR #23 the live path no longer drops a final fill. But a restart between an order's `partial_fill` and its `fill` journals both rows under different run ids. The old dedupe kept whichever row came first, so it netted out only the partial qty and reported the rest as unexplained drift.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h, alpaca source):** sharpe=-0.451, mdd=-7.14%, n_trades=2614. Reconcile is not on the backtest path, so the numbers are identical by construction and the "before" run was not repeated. The change from -0.555 on 2026-11-22 comes from the moving window. `pytest -q` green.

**Learned today (from the brief and the journals):**
- **The brief is built inside `serve`**, which has run since 2026-11-19, so PR #24's `cause`, `n_unexplained_drifts` and `fees` fields are missing from today's brief. The 2026-11-22 note "needs no serve restart" was wrong: brief changes need a restart too.
- All three symbols turned flat: BTC (fast MA below slow) all day, QQQ from 12:00 and SPY from 17:00. All three are still held because a 0.0 score yields no Decision (Question 5). The window's only fill was a SPY buy at 15:00, a rebalance back to 10% two hours before SPY flipped flat. There were no losing round trips, but the positions are now unrealised losses that the strategy's documented "flat" would have closed.
- No drifts and no news in the window (no news is upstream, as before).
- While equities are closed, each hourly tick journals the last bar's (00:00) signal and decision again: 10 identical copies each overnight. This is journal noise only. The brief dedupes by key, and no orders follow because the market is closed.

**Watch tomorrow:**
- Needs a `serve` restart to take effect, together with PR #24. After the restart, the brief should carry `n_unexplained_drifts` and `fees`.
- If a partial and a final row for one order ever appear together, reconcile should show no drift for it.

**TODO (next cycles, in priority order):**
1. Brief: surface the last few non-`ok` `mall["reflections"]` rows; count `fetch_failed` per symbol; flag `avg_price < 0`.
2. Runner: skip journalling a signal or decision whose bar `ts` was already journalled (stale bar while the market is closed).
3. Consider `JsonlStore.__setitem__` skip-unchanged.
4. Carried over: Questions 3, 4 and 5 (Question 5 now covers all three held positions).

---

## 2026-11-22 — The brief labels drift caused by Alpaca's in-kind crypto fee, and totals journalled fees

**Scope:** observation (reflection brief). No strategy, sizer, broker or risk-middleware change; nothing on the trading path reads the brief.

**Changed:** `hedger/reflection/monitor.py` (new `_label_drift` and `_fee_summary`, with doctests; each `position_drifts` row gains `cause` (`"in_kind_fee"` or `"unexplained"`) and, for buys, `implied_fee_rate`; new top-level `n_unexplained_drifts` and `fees` (`n`, signed `usd`, in-kind `asset_qty` by symbol) for the window; `daily_brief` gains the keyword-only `fee_rate` (default 0.0025) and `fee_rate_rel_tol` (default 5%)), `tests/test_brief.py` (one test: a buy residual of -0.25% is labelled as the fee, a real drift stays unexplained, and only in-window fees are totalled). The test fails on the old code; the existing brief tests pass unchanged.

**Why:** TODO 1, carried since 2026-11-04. Today's brief lists three BTC `position_drifts`, each after a buy, and each with `unexplained_qty / explained_qty` = -0.2500, -0.2500 and -0.2501%. That is Alpaca's crypto fee, taken in the asset, and nothing else. Every session had to recompute that ratio by hand to rule out a real discrepancy. The planned fix was to match each residual to a `CFEE` row in `mall["fees"]`. A read-only check of the paper account ruled that out: Alpaca has posted **no `CFEE` activity since 2026-11-16**, though every BTC buy since then has been reduced by 0.25%. Earlier activities were also posted with up to a two-day lag. A match by activity would therefore miss on the day it is needed. So the label compares the implied rate with the fee rate, and the activity total is reported next to it as a separate field that lags.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h, alpaca source):** sharpe=-0.555, mdd=-7.14%, n_trades=2731. The brief is not on the backtest path, so the change cannot affect these numbers and the "before" run was not repeated. The drop from 2026-11-18's -0.381 is the moving window. `pytest -q` green (217 passed, 1 skipped). Replaying `daily_brief` on today's real journal labels all three drifts `in_kind_fee`, `n_unexplained_drifts` = 0, `fees.n` = 0 (nothing posted yet).

**Learned today (from the brief and the journals):**
- **`hedger serve` was restarted on 2026-11-19 11:59**, so PRs #22 and #23 are live. No `fetch_failed` in the window (the 429s are gone). All six BTC fills match the broker's position to the last digit apart from the fee, so the partial-fill fix holds. 23 signals instead of 24 is the window edge, not a missed tick.
- BTC scored 1.0 all day. With the price moving about 4%, the hourly rebalance back to the 10% cap produced 3 buys and 3 sells. Each round trip pays the 0.25% fee twice. That is Question 4 (rebalance band) costing money on crypto, not only on equities. SPY/QQQ still score 0.0 and are held (Question 5).
- No news in the window, as on 2026-11-18 (upstream: Alpaca carries no SPY/QQQ-tagged articles).

**Watch tomorrow:**
- Takes effect at the next brief; it needs no `serve` restart, because the orchestrator builds the brief. `n_unexplained_drifts` should be 0 on a normal day. Any drift labelled `unexplained` is real and worth a look.
- Whether Alpaca ever posts the `CFEE` activities for the BTC buys since 2026-11-19. If `fees.asset_qty` stays empty for a week, the fee journal can't be relied on for crypto cost, and fill rows should derive the in-kind fee from the reconcile residual instead.

**TODO (next cycles, in priority order):**
1. `_fill_qty_by_symbol` dedupes by `order_id`, first row wins (carried from 2026-11-18): prefer the non-partial row.
2. Brief: surface the last few non-`ok` `mall["reflections"]` rows; count `fetch_failed` per symbol; flag `avg_price < 0`.
3. Consider `JsonlStore.__setitem__` skip-unchanged.
4. Carried over: Questions 3, 4 (now visible as BTC fee churn) and 5.

---

## 2026-11-18 — A streamed partial fill no longer swallows the order's final fill

**Scope:** observation (fill-journal correctness). No strategy, sizer or risk-middleware change. Orders are submitted exactly as before; only what gets journalled after they fill changes.

**Changed:** `hedger/execution/brokers.py` (new `is_partial_fill`, with doctests; the stream drain in `AlpacaBroker.fills()` no longer adds an order to `_seen_fills` on a `partial_fill` event), `hedger/live/runner.py` (`_journalled_fill_ids` skips partial rows, so after a restart the order's completion can still be journalled), `tests/test_alpaca_unit.py` (one regression test, which fails on the old code).

**Why:** A surprise in the journals: a `position_drift` warning on 2026-11-16 21:23 for BTC/USD with `unexplained_qty` 0.0143. The tick submitted a market buy of 0.014484499 BTC. Alpaca reports that order `FILLED` for the full qty, 2 ms after a first partial fill (read-only check). `fills.jsonl` holds one row for the order: 0.000151122, `meta.event = "partial_fill"`. Streamed fills carry the order's *cumulative* `filled_qty`. The drain marked the order seen on the partial event, so the `fill` event that followed, which carried the full qty, was deduped away. The shortfall then counted as unexplained drift, and 99% of the buy was missing from fill-based P&L, tax records and the brief's notional. The fix leaves the journal key `(run_id, order_id)` unchanged, so the final event overwrites the partial row with the cumulative qty and average price.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h, alpaca source):** identical before and after, as expected, because the backtest uses `PaperBroker`: sharpe=-0.381, mdd=-5.15%, n_trades=2841. That is lower than on 2026-11-15 (-0.142) because the window has moved further into the down-cross. `pytest -q` green (216 passed, 1 skipped).

**Learned today (from the brief and the journals):**
- **`hedger serve` has not been restarted since 2026-11-14 06:23**, so PR #22 (authenticated crypto data client) is not live yet. One more `fetch_failed` "too many requests" for BTC/USD at 05:23. Combined with the window boundary, that explains 22 BTC signals instead of 24.
- **0 news since 2026-11-16 20:23 is upstream, not a hedger bug.** Probed read-only: Alpaca's news API returns no articles tagged SPY or QQQ over the last 5 days, while NVDA gets current ones, and none of the latest 50 articles in the last 24 hours carries either tag. `refresh_news` is working. No enabled strategy reads news (`llm_news` is not enabled), so nothing is lost today. If `llm_news` is ever enabled on an ETF-only universe, it will see nothing.
- 0 decisions: every signal scores 0.0 (all three symbols are below their slow MA). That is Question 5 again: positions are held against a flat signal.

**Watch tomorrow:**
- Live only after a `serve` restart, which also activates PR #22. A BTC buy that fills in parts should be journalled once, with the order's full qty. `position_drift` on such a tick should show `unexplained_qty` ≈ 0 apart from the `CFEE` asset fee.

**TODO (next cycles, in priority order):**
1. `_fill_qty_by_symbol` dedupes by `order_id`, first row wins. If a restart falls between a partial and a final fill, the two rows have different run ids, and the partial one could win. Prefer the non-partial row, or the larger qty.
2. Optional owner repair: the 2026-11-16 order `5776ae1f…` is under-journalled by 0.014333377 BTC. One overwrite of that row with the broker's figures would fix it, ideally with `serve` stopped.
3. Carried over: brief fee sum (`mall["fees"]`), non-`ok` reflections in the brief, `fetch_failed` per symbol in the brief, flag `avg_price < 0`, `JsonlStore` skip-unchanged, and Questions 3/4/5.

---

## 2026-11-15 — The crypto data client authenticates, so BTC fetches stop hitting the shared rate limit

**Scope:** observation (data-source reliability). No strategy, sizer, broker or risk-middleware change. The same bars are fetched, through an authenticated client.

**Changed:** `hedger/data/sources.py` (`AlpacaSource` passes the API keys to `CryptoHistoricalDataClient` when it has them, and still builds an unauthenticated client when it has none), `tests/test_alpaca_unit.py` (two tests: with keys, both data clients get them; without keys, the crypto client is built bare and there is no stock client). The keys test fails on the old code.

**Why:** A surprise in today's brief: 20 BTC signals in a 24-hour window, not 24. The journal shows `fetch_failed` for `BTC/USD` with `{"message": "too many requests."}` at 21:23 (Nov 14), and at 02:23, 10:23 and 20:23 (Nov 15), plus once on each of Nov 11 and 12. It was always BTC and never SPY/QQQ. The crypto client was built with no keys, so it shares Alpaca's per-IP limit for anonymous callers. The stock client authenticates and has never failed. Each failure lands 11s after the tick starts, which is alpaca-py's built-in 3 retries 3s apart running out. A failed fetch leaves `bars[s] = []`, so the strategy silently skips BTC for that hour. That costs nothing today, but it would skip a down-cross exit if Question 5 is ever answered with (a) or (c). Smoke test (read-only, paper keys): the authenticated client returns current BTC/USD hourly bars.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h, alpaca source):** identical before and after, as expected: sharpe=-0.142, mdd=-4.61%, n_trades=2915, final NAV 98,801. Down from 2026-11-11's 0.178 because the 90-day window moved into the current down-cross, not because of any code change. `pytest -q` green (216 passed, two new).

**Learned today (from the brief and the journals):**
- **`hedger serve` was restarted on 2026-11-14 06:23**, so PRs #16, #18, #19, #20 and #21 are now live. The brief windows orders correctly (`counts.orders` 0, `unfilled_orders` empty, `position_drifts` empty), and `fees.jsonl` exists (last row 2026-11-14 08:23).
- **0 decisions because every signal is flat.** SPY and QQQ crossed down on the 2026-11-14T00:00 bar, and BTC has scored 0.0 all window (fast 64,898 < slow 65,801 at 21:00). This is Question 5 in action: the bot holds about $10k each of SPY, QQQ and BTC against a flat signal, and NAV is 99,722 (QQQ avg 709 vs fast MA 683). No losing *trades*, but an unrealised loss the strategy's documented "flat" would have avoided. Owner decision still pending; no behaviour change made.
- BTC `avg_price` is still negative (-583,701, Alpaca's cost-basis artefact).

**Watch tomorrow:**
- Needs a `serve` restart to take effect. After that, `fetch_failed` with "too many requests" for `BTC/USD` should disappear, and the brief should show one BTC signal per hourly tick (24 a day).
- If 429s persist even when authenticated, something else on the host is spending the account's data quota: look for other Alpaca clients before blaming hedger.

**TODO (next cycles, in priority order):**
1. Brief: sum `mall["fees"]` over the window and treat a BTC-buy drift residual matching a `CFEE` asset fee as explained (data now exists).
2. Brief: surface the last few non-`ok` `mall["reflections"]` rows.
3. Brief: count `fetch_failed` per symbol, or flag symbols with fewer signals than ticks, so a missing hour is visible without reading the journal.
4. Brief: flag `avg_price < 0` positions.
5. Consider making `JsonlStore.__setitem__` skip the append when the value is unchanged.
6. Carried over: exit-on-flat (Question 5, now costing money while all three symbols are flat), gross-exposure cap (Question 3), rebalance band (Question 4).

---

## 2026-11-11 — Every reflection outcome is recorded, not only the passing ones

**Scope:** observation (reflection orchestrator). No strategy, sizer, broker or risk-middleware change; nothing on the trading path reads `mall["reflections"]`.

**Changed:** `hedger/reflection/orchestrator.py` (new `_record_session`, with doctest; `reflect()` now writes a row with a `status` field on every exit except `dry_run`: `ok`, `rolled_back`, `timeout`, `not_installed`, `snapshot_failed`. Rolled-back rows keep `returncode`, `cost_usd`, `cost_over_cap` and `summary_tail`. Recording is fail-soft, so a store error is logged and never masks a rollback.) `tests/test_reflect.py` (the rollback, timeout and snapshot-failure tests now assert their record, the passing test asserts `status == "ok"`, and one new test shows a broken `reflections` store does not change a rollback's outcome). Four of those assertions fail on the old code.

**Why:** TODO 2, carried since 2026-10-21. Only sessions that passed the pytest gate were ever recorded. The 2026-10-14 rollback left no trace in `reflections.jsonl` and had to be reconstructed from the git reflog. A cost overrun on a rolled-back session was also invisible, because the cost was parsed and then dropped. The key stays `(date, "session")`, so existing readers are unaffected; rows written before today have no `status`, and they were all passes.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h):** identical by construction (the orchestrator is not on the backtest path): sharpe=0.178, mdd=-3.57%, n_trades=2903. The change from 2026-11-08's 0.015 is due to the moving 90-day window, not to any code change. `pytest -q` is green (214 passed, one new).

**Learned today (from the brief and the journals):**
- **`hedger serve` still runs the 2026-10-24 tree** (same PID since 2026-10-24 06:34). PRs #16, #18, #19 and #20 are therefore still not live, and neither is this change. The brief again shows all-time `counts.orders` (281) and May orders as `unfilled_orders`. All 3 `position_drifts` are the bot's own fills, to the last digit (SPY sell 0.147402407; QQQ sells 0.329508898 and 0.089363697).
- 52 signals (all `sma_crossover`, all scoring 1.0), 30 decisions, 3 fills: one SPY trim and two QQQ trims back to the 10% weight as equities rose. The 22 BTC signals produced no fills because the rebalances fell under the dust threshold. No losing trades as such; the cash change is rebalancing flow.
- BTC `avg_price` is still negative (Alpaca's cost-basis artefact).

**Watch tomorrow:**
- Once `serve` is restarted on current code, `reflections.jsonl` gains one row per cycle whatever the outcome. A row with `status` other than `ok` means the cycle's work was discarded or never ran: read `journalctl -u hedger` around that time.

**TODO (next cycles, in priority order):**
1. Brief: sum `mall["fees"]` over the window and treat a BTC-buy drift residual matching a `CFEE` asset fee as explained (needs the restart first, for data).
2. Brief: surface the last few `mall["reflections"]` rows with non-`ok` status, so a failed cycle shows up in the next brief.
3. Brief: flag `avg_price < 0` positions.
4. Consider making `JsonlStore.__setitem__` skip the append when the value is unchanged.
5. Carried over: exit-on-flat (Question 5), gross-exposure cap (Question 3), rebalance band (Question 4).

---

## 2026-11-08 — The hourly news refresh no longer re-appends known articles

**Scope:** observation (data-integrity fix in the news journal). No strategy, sizer, broker or risk-middleware change; `news_context` reads the same keyed mapping as before.

**Changed:** `hedger/live/runner.py` (`Runner.refresh_news` skips keys already in `mall["news"]`, and its return value now counts only new articles), `tests/test_llm_news.py` (one test: three overlapping refreshes leave exactly one jsonl row per article id and count only new ids). The test fails on the old code.

**Why:** A surprise in the journals today, not a carried TODO. `news.jsonl` is 34 MB with 63,921 rows but only 4,300 distinct article ids; the most-repeated article is written 32 times. `refresh_news` runs every hour over a 24-hour lookback and wrote every item back. `JsonlStore.__setitem__` appends a line on every write, even when the key already exists. Reads dedupe by key, so `news_context`, `llm_news` and the brief saw correct data. But the file grew about 15× faster than the news itself, every process start re-parses all of it, and the tick summary's `n_news_ingested` reported re-fetched articles as new. Same pattern as `journal_fees`, which already checks `id in store`.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h):** identical by construction (the backtest does not refresh news), confirmed: before and after both sharpe=0.015, mdd=-3.57%, n_trades=2949. Lower than 2026-11-04's 0.240 because the 90-day window moved. `pytest -q` green (213 passed).

**Learned today (from the brief and the journals):**
- **`hedger serve` still runs the 2026-10-24 tree** (PID started 2026-10-24 06:34). So PR #16 (drift netting), #18 (brief windowing) and #19 (fee journal) are still not live, and there is no `fees.jsonl` yet. That is why `counts.orders` is 274 (all-time) and `unfilled_orders` again lists May orders. The restart is tracked in the owner's private tracker.
- A quiet weekend: 23 signals (all `sma_crossover`, all BTC, score 1.0), 1 decision (BTC to the 10% cap at 23:00), 0 fills. The rebalance fell under the dust threshold. Positions are unchanged since Friday. No news in the window: the last journalled article is from 2026-11-07 20:23.
- BTC `avg_price` is still negative (Alpaca's cost-basis artefact).

**Watch tomorrow:**
- After a restart, `news.jsonl` should grow by roughly the number of new articles per hour (tens of rows), not by about 50 rows per refresh regardless. `n_news_ingested` in the tick summary should often be 0 off-hours.
- The existing 59,600 duplicate rows stay in the file. Compacting is optional for the owner: `JsonlStore(path)._flush()` rewrites one row per key. Do it only while `serve` is stopped, so the rewrite doesn't race the hourly append.

**TODO (next cycles, in priority order):**
1. Brief: sum `mall["fees"]` over the window and treat a BTC-buy drift residual that matches a `CFEE` asset fee as explained (carried from 2026-11-04; needs the restart first to have data).
2. Record rolled-back and skipped sessions in `mall["reflections"]`.
3. Brief: flag `avg_price < 0` positions.
4. Consider making `JsonlStore.__setitem__` skip the append when the value is unchanged, so no caller can repeat this bug. That touches every store, so it needs its own session and tests.
5. Carried over: exit-on-flat (Question 5), gross-exposure cap (Question 3), rebalance band (Question 4).

---

## 2026-11-04 — Alpaca fees are journalled in `mall["fees"]`

**Scope:** observation (new fee journal). No strategy, sizer or risk-middleware change; nothing on the trading path reads `mall["fees"]`, and fill rows are unchanged.

**Changed:** `hedger/execution/brokers.py` (new `fee_record_from_activity`, with doctests; `AlpacaBroker.fees(*, lookback=2 days)` reads `GET /account/activities?activity_types=CFEE,FEE`), `hedger/live/runner.py` (`Runner.journal_fees()`, called after the fill drain in `tick()`; fail-soft; the tick summary gains `n_fees`), `hedger/data/stores.py` (new `fees` slot, `fees.jsonl`), `tests/test_fees.py` (three tests: request shape and normalisation from real paper-account activity shapes; overlapping windows journal each activity once; a failing fetch returns 0 and brokers without `fees()` are skipped). All three fail on the old code.

**Why:** TODO 1 of 2026-11-01, carried since 2026-10-28: every fill is journalled with `fee: 0.0`, so fill-based P&L and tax records understate crypto cost. A read-only look at the paper account settled how Alpaca reports fees, which the earlier sessions had only guessed at: fees are **account activities, never fields on the order**. A crypto buy pays in the asset (`CFEE`, `qty < 0`, `net_amount = 0`; this is the 0.25% drift residual seen since 2026-10-18). A crypto sell pays in USD (`CFEE`, `net_amount < 0`, no symbol). Equities pay small regulatory fees (`FEE`, sub-type `CAT`/`REG`), posted the next day. Activities carry **no `order_id`**, a single fill can have several of them, and their `created_at` is not always close to the fill. So matching them to fills would be a guess. They are journalled as their own stream, keyed by activity id, with `usd` as the signed USD value either way. On a matched two-day window, crypto fees came to about 0.22% of BTC fill notional, consistent with the 0.25% rate.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h):** identical by construction (the backtest drives `PaperBroker`, which has no `fees()`), confirmed: before and after both sharpe=0.240, mdd=-2.71%, n_trades=3000. `pytest -q` green (212 passed). Smoke test of `AlpacaBroker.fees()` against the paper account (read-only): 15 `CFEE` and 1 `FEE` rows over the 2-day lookback, all normalised.

**Learned today (from the brief and the journals):**
- **`hedger serve` still runs the 2026-10-24 tree.** The 2026-10-28 drift netting (PR #16) and the 2026-11-01 brief windowing are therefore not live. Today's brief again lists all-time `counts.orders` (266) and May orders as `unfilled_orders`, and each of the 7 `position_drifts` is the bot's own fill on that tick (same qty, to the last digit). Tonight's fee journal also needs that restart.
- 53 signals (all `sma_crossover`, all scoring 1.0), 26 decisions, 7 fills: BTC rebalances back to the 10% cap hourly, plus one SPY trim and one QQQ top-up during the session. No losing trades as such; the cash change is rebalancing flow.
- BTC `avg_price` is still negative (Alpaca's cost-basis artefact).

**Watch tomorrow:**
- After a restart, `fees.jsonl` should gain one row per new `CFEE`/`FEE` activity. Each tick summary's `n_fees` should be small, and 0 on ticks with no trades. A `fee_fetch_failed` warning in the logs means the activities endpoint is refusing the call; the tick still completes.
- The first tick after the restart backfills the last two days of fee activities. That is expected, and rows are never duplicated afterwards.

**TODO (next cycles, in priority order):**
1. Brief: sum `mall["fees"]` over the window (total `usd`, and asset `qty` by symbol), so the daily cost is visible, and let `position_drifts` treat a BTC-buy residual matching a `CFEE` asset fee as explained.
2. Record rolled-back and skipped sessions in `mall["reflections"]`.
3. Brief: flag `avg_price < 0` positions.
4. Carried over: exit-on-flat (Question 5), gross-exposure cap (Question 3), rebalance band (Question 4).

---

## 2026-11-01 — The brief counts only today's orders and fills

**Scope:** observation (reflection brief). No strategy, sizer, broker or risk-middleware change; nothing on the trading path reads the brief.

**Changed:** `hedger/reflection/monitor.py` (new `_order_tick_ts`, `_order_in_window`, `_dedupe_by_order_id`, each with doctests; `daily_brief` windows `orders` by the tick timestamp embedded in `client_order_id` and dedupes window fills by `order_id`), `tests/test_brief.py` (two tests: a May order is neither counted nor listed as unfilled; a fill journalled twice counts once in `counts`, `by_symbol` and the cash change). Both fail on the old code; the existing brief tests pass unchanged.

**Why:** TODO 2 of 2026-10-28, carried since 2026-10-11. Orders have no top-level `ts`, so `daily_brief` took every row of `orders.jsonl`: today's `counts.orders` was 257 (all-time) and `unfilled_orders` listed 312 orders, the first 20 of them from May, because any all-time order whose symbol and side had no fill today was flagged. Every session had to discount both fields by hand. The runner builds ids as `run_id:tick_ts:symbol`, so the last ISO timestamp in the id is the submit tick. Orders whose id has none are kept (fail-open), so an odd id can never hide an order. Fill dedupe guards against the pre-2026-10-25 restart duplicates, which inflated fill counts and cash change on restart days.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h):** identical by construction (the brief is not on the backtest path): sharpe=0.226, mdd=-2.59%, n_trades=3151. Lower than 2026-10-28's 0.374 because the 90-day window moved, not because of a code change. `pytest -q` green. Replaying today's brief: `counts.orders` 257 → 2, `unfilled_orders` 312 → 0 (both of today's orders filled); signals, decisions, fills and cash change unchanged (23 / 22 / 2 / -158.35).

**Learned today (from the brief and the journals):**
- **`hedger serve` has not restarted since 2026-10-24 06:34**, so the 2026-10-28 drift change (PR #16) is not running: today's two `drifts.jsonl` rows have no `explained_qty` and are again just the bot's own BTC fills. This change also only takes effect on restart, since `serve` writes the brief.
- The BTC in-kind fee is confirmed again: the 00:34 buy of 0.002776216 BTC grew the position by 0.002769274 (99.75%); the 17:34 sell of 0.000731542 matches exactly.
- 23 signals (all `sma_crossover`, all BTC), 22 decisions, 2 fills: hourly BTC rebalances to the 10% cap. SPY/QQQ produced no signals in the window (Sunday). `approx_realized_cash_change = -158` is net cash for those rebalances, not a loss. BTC `avg_price` is still negative (-620,254, Alpaca's cost-basis artefact).

**Watch tomorrow:**
- After a restart, `counts.orders` should be a small number close to `counts.fills`, and `unfilled_orders` should be empty or hold only today's orders. A non-empty list then means a real stuck order.
- After a restart, `position_drifts` should list only BTC buys with `unexplained_qty` around -0.25% of `explained_qty`.

**TODO (next cycles, in priority order):**
1. Journal the in-kind crypto fee in `AlpacaBroker` fills (carried from 2026-10-28 TODO 1). Alpaca's order object carries no fee; the source is account activities (`CFEE`), so this needs a mock-based test of that path in `tests/test_alpaca_unit.py`.
2. Record rolled-back and skipped sessions in `mall["reflections"]`.
3. Brief: flag `avg_price < 0` positions.
4. Carried over: exit-on-flat (Question 5), gross-exposure cap (Question 3), rebalance band (Question 4).

---

## 2026-10-28 — Position drift nets out the bot's own fills

**Scope:** observation (drift journal). No strategy, sizer, broker or risk-middleware change; nothing on the trading path reads `mall["drifts"]`.

**Changed:** `hedger/live/runner.py` (new `_fill_qty_by_symbol`, with doctest; `Runner.reconcile()` adds the signed qty of journalled fills since the previous snapshot to `prev_qty` before the epsilon check, records `explained_qty` and `unexplained_qty` on each drift, and stores a full-precision `fills_as_of` in every positions snapshot), `tests/test_reconcile.py` (three tests: own fills and a full sell-out are not drift; an in-kind residual is reported as the unexplained part only; a fill already in the previous snapshot, or journalled twice, counts once). All three fail on the old code.

**Why:** TODO 1 of 2026-10-25, unblocked by that day's fill dedupe. Both of today's `position_drifts` were the bot's own BTC fills, as every drift has been since 2026-10-21, so the journal could not show a genuine external change. The window uses a new `fills_as_of` rather than the snapshot `ts`: that `ts` is truncated to seconds, and today's 19:34 snapshot is stamped `19:34:55` while the fill it contains is `19:34:55.419`, so a `ts` filter would have counted that fill on the wrong tick. The first reconcile after the restart falls back to the old `ts`.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h):** identical by construction (the backtest drives `PaperBroker`), confirmed: before and after both sharpe=0.374, mdd=-1.84%, n_trades=3239. `pytest -q` green. Replaying today's snapshots and fills through `_fill_qty_by_symbol`: 2 drifts become 1.

**Learned today (from the brief and the journals):**
- **Alpaca takes its crypto fee in BTC on buys, and the fill journal records `fee: 0.0`.** On every BTC buy since 2026-10-18 the position grew by exactly 99.75% of the fill qty; sells match exactly (fee taken in USD). That 0.25% is the one drift left in today's replay, and it will now show up as a small negative `unexplained_qty` after each BTC buy. This is a true discrepancy, not noise: fill-based P&L and tax records understate crypto cost. The fix belongs in the broker adapter (TODO 1).
- 53 signals, 53 decisions, 2 fills (both BTC rebalances); SPY/QQQ decisions fell under the dust threshold. `counts.orders = 252` is still all-time and `unfilled_orders` still lists May orders.

**Watch tomorrow:**
- The change takes effect when `hedger serve` restarts (owner). After that, the brief's `position_drifts` should list only BTC buys, each with `unexplained_qty` around -0.25% of `explained_qty`. Any other drift is real and worth a look.
- A fill that Alpaca timestamps in the milliseconds between `fills_as_of` and the `positions()` read would show as a drift on that tick and the reverse on the next. This should be rare; a pair of equal and opposite drifts is that case.

**TODO (next cycles, in priority order):**
1. Journal the in-kind crypto fee: in `AlpacaBroker` fills, record the asset fee (qty filled minus qty credited, or Alpaca's fee activity) so `fee` is not 0.0 and the drift residual disappears. Needs a mock-based test in `tests/test_alpaca_unit.py`.
2. Brief: count fills by distinct `order_id` in `reflection.monitor.daily_brief`, and window `counts.orders` and `unfilled_orders`.
3. Record rolled-back and skipped sessions in `mall["reflections"]`.
4. Carried over: exit-on-flat (Question 5), gross-exposure cap (Question 3), rebalance band (Question 4).

---

## 2026-10-25 — A restart no longer journals the last fill a second time

**Scope:** observation (data-integrity fix in the fill journal). No strategy, sizer or risk-middleware change; nothing on the trading path reads `mall["fills"]`.

**Changed:** `hedger/execution/brokers.py` (`AlpacaBroker.seed_fill_watermark` takes a keyword-only `seen_order_ids`), `hedger/live/runner.py` (new `_journalled_fill_ids`, with doctest; `make_runner` passes the journalled ids when seeding), `tests/test_alpaca_unit.py` (restart regression test that reproduces the old duplicate and checks the seeded broker yields nothing).

**Why:** `fills.jsonl` holds 270 rows for 250 distinct orders: 20 orders are journalled twice, and every second copy is keyed by a run id that equals a service start time (most recently the 2026-10-24 06:34 restarts re-journalled two 2026-10-22 fills). On startup `make_runner` seeds the polling watermark with the latest journalled fill ts; `fills()` then polls one second behind it, and a fresh process has an empty `_seen_fills`, so the last journalled order(s) come back as new fills under the new run id. The brief's fill counts and notional are inflated on restart days, any fill-history export (tax records, see `MANUAL_CHECKLIST.md`) double-counts, and TODO 2 below (netting own fills out of drift) would subtract those duplicates and invent drift. That TODO depends on this fix, so it came first.

**Metrics (90-day backtest, sma_crossover, SPY/QQQ/BTC-USD, 1h):** identical by construction (the backtest drives `PaperBroker`), confirmed: before and after both sharpe=0.408, mdd=-1.82%, n_trades=3396. `pytest -q` green with the new test and doctest.

**Learned today (from the brief):**
- The 2026-10-21 orchestrator fix is live: the 22:00 snapshot commit exists, authored with the right identity, and this is the first session in four cycles with a working shell.
- 23 signals, 0 decisions, 0 fills: BTC's fast SMA stayed below the slow one all day (score 0.0), and SPY/QQQ signals carry Friday's last bar (Sunday). That is the no-exit behaviour of Question 5, not a stall; positions are unchanged since the 2026-10-22 fills.
- `counts.orders = 246` is still all-time and `unfilled_orders` still lists May orders (brief-observability TODO).
- The running service's tree predated PR #14 (merged upstream 2026-10-20); this session's commits are being landed on top of it.

**Watch tomorrow:**
- The fix takes effect when `hedger serve` restarts. On the next restart, `fills.jsonl` should gain no row whose `order_id` is already present.
- The existing 20 duplicate rows stay in the journal (append-only); readers that count fills should dedupe by `order_id` until a cleanup is decided.

**TODO (next cycles, in priority order):**
1. Drift that ignores own fills (carried from 2026-10-21 TODO 2): now unblocked; net the signed qty of `mall["fills"]` since the previous snapshot's `ts`, deduped by `order_id`, into `prev_qty` in `Runner.reconcile()`.
2. Brief: count fills by distinct `order_id` in `reflection.monitor.daily_brief`, and window `counts.orders`.
3. Record rolled-back and skipped sessions in `mall["reflections"]`.
4. Carried over: exit-on-flat (Question 5), gross-exposure cap (Question 3), rebalance band (Question 4).

---

## 2026-10-21 — Snapshot commits get a `HOME` too, and a failed snapshot stops the cycle instead of arming a destructive rollback

**Scope:** reflection-infrastructure fix (orchestrator only). No strategy, sizer, broker or risk-middleware change; the trading path is untouched.

**Changed:** `hedger/reflection/orchestrator.py` (`_git` passes `env=_child_env()`; `snapshot()` no longer swallows `CalledProcessError`; `reflect()` returns `status="snapshot_failed"` with an `error` notification and never spawns Claude Code when the snapshot commit fails), `tests/test_reflect.py` (two tests: every snapshot git call carries `HOME` and the snapshot commit lands with `HOME` removed from the parent; a failing commit yields `snapshot_failed`, no claude spawn, an `error` notification and no `reflect-*` tag). About 25 lines of code and 50 of tests.

**Why:** The git reflog shows that `hedger serve` has **never** made a snapshot commit. Every orchestrator git operation runs with the service's env, which has no `HOME`, so git cannot read the committer identity in `~/.gitconfig` (the repo has none of its own) and `git commit` fails. `snapshot()` caught that as "nothing to commit" (impossible with `--allow-empty`) and tagged the *previous* commit. The rollback tag therefore never covered the working tree, and a failed gate ran `git reset --hard` to the last human commit, discarding every uncommitted change in tracked files, including earlier sessions' work that had passed its own gate. This has already happened once: the reflog's last entry is `reset: moving to reflect-20261014T2200` at 2026-10-14 22:06:59 UTC by `root <root@thorwhalen.(none)>` (the identity git falls back to when it can't find one), and that cycle left no CHANGELOG entry and no `reflections.jsonl` record (only passing sessions are recorded). Right now the 2026-10-18 `HOME` fix is still only *staged* (the `git add -A` of tonight's snapshot ran; its commit did not), and `reflect-20261021T2200` points at `ae14386`, so if tonight's gate fails it takes the 10-18 fix with it. The 10-18 fix covered only the Claude Code spawn, not `_git`, so a restart alone would not have closed this. Refusing to run when the snapshot fails is the safe direction: a reflection that cannot be rolled back cleanly should not run.

**Metrics (90-day backtest, same universe):** not applicable and not run. There was no shell again this session (see the session note), and the change does not touch strategy, sizing or execution, so backtest results are identical by construction. Validation is the orchestrator's `pytest -q` gate.

**Learned today (from the brief):**
- All 53 signals scored 1.0 and produced 53 decisions: SPY and QQQ recrossed upward after the 2026-10-16 down-cross, and BTC stayed up. All three positions are at about 10.0% of the $103,207 NAV (SPY 13.36 at $772, QQQ 14.18 at $728, BTC 0.1222 at $84,346). No vetoes are visible and nothing was lost: `approx_realized_cash_change = +342` is net cash from rebalancing sells (BTC rose from about $82.6k to $84.3k).
- **Every `position_drift` in the brief is the bot's own fill**, matching to the last digit (BTC 0.12577928 → 0.12404754 is the 22:22 sell of 0.00173174). `Runner.reconcile()` compares broker positions with the *previous tick's* snapshot and never subtracts the tick's own fills (drained at `runner.py:451`, never passed to `reconcile`). The drift journal is therefore indistinguishable from fill history, and a genuine external change (a manual trade, a corporate action, the 2026-05 BTC symbol bug) would be buried in it. That 2026-05 BTC bug was only diagnosed from `drifts.jsonl` by reasoning about it by hand.
- Churn continues: eight fills, $61 to $170 each, all rebalances back to 10% (Question 4).
- `unfilled_orders` still lists May to July SPY buys (TODO 4c from 2026-10-11), and `counts.orders = 240` is all-time.

**Watch tomorrow:**
- **This fix and the 10-18 one only take effect after `hedger serve` restarts** (`systemctl restart hedger`, owner action). The next cycle's reflog should then show a `commit: snapshot before reflection …` entry by Thor Whalen before the session, and that session should have a working shell. If it shows `snapshot_failed` in `journalctl -u hedger` instead, the identity is still unreachable: check that `Path.home()` for the service user is `/root`.
- Snapshot commits will now land on local `master` ahead of `origin/master`. That is the original design, but nothing pushes them: land them with a PR (or squash) during the next shell-enabled session.
- If tonight's gate failed, the 10-18 and 10-21 changes are gone from the tree but their blobs are still in `.git/objects` (they were staged): `git fsck --lost-found` recovers them.

**TODO (next cycles, in priority order):**
1. **Restart `hedger serve`** on the current tree (owner; see QUESTIONS.md #6). Then a shell-enabled session should run `pytest -q`, commit the 10-18 and 10-21 changes properly and open a PR.
2. **Drift that ignores own fills** (observation, no behaviour change): pass the tick's drained fills (or `mall["fills"]` since the previous snapshot's `ts`) into `reconcile()` and add their signed qty to `prev_qty` before the epsilon check, so `drifts` holds only unexplained changes. Note that market fills can land after the tick's reconcile, so the "since prev snapshot ts" form is the robust one. One file plus a test in `tests/test_reconcile.py`.
3. Record rolled-back and skipped sessions in `mall["reflections"]` too (status, tag, cost), so a 10-14-style rollback is visible to the next session.
4. Carried over from 2026-10-18: exit-on-flat (Question 5), gross-exposure cap (Question 3), rebalance band (Question 4), brief observability (windowed `counts.orders`, journalled `submit_failed`, `avg_price < 0` flag, stale `unfilled_orders`), `Environment=HOME=%h` in the systemd unit template.

**Session note:** no shell for the third cycle (`HOME` unset; the service was not restarted after 2026-10-18, so `_child_env()` is not in the running process). File-level work only. Nothing was committed by this session: the orchestrator's pytest gate decides, and neither tonight's nor any earlier snapshot commit exists (see "Why").

---

## 2026-10-20 — Crypto follow-ups: unknown-quote warning, open orders counted, BTC sell-down test

**Scope:** execution adapter and runner; no risk-middleware or strategy change.

**Changed:** `hedger/execution/brokers.py` (warn on a crypto ticker whose quote currency is unknown; `open_orders()` on `AlpacaBroker` and `PaperBroker`), `hedger/live/runner.py` (`Runner.pending_qty()`; working orders count as already held when sizing), `tests/test_alpaca_unit.py`, `tests/test_runner_orders.py`.

**Why:** follow-ups from the review of the BTCUSD fix (issue 13). An unnormalised quote like `BTCEUR` would silently bring the symbol mismatch back; an unfilled sell was recomputed on every tick; and no runner-level test covered selling a held BTC position down to the per-asset cap.

---

## 2026-10-18 — Reflection sessions get a `HOME`: the orchestrator now spawns Claude Code with an explicit env

**Scope:** reflection-infrastructure fix (orchestrator only). No strategy, sizer, broker or risk-middleware change; the trading path is untouched.

**Changed:** `hedger/reflection/orchestrator.py` (new `_child_env()` and `_account_home()`; `reflect()` passes `env=_child_env()` to the Claude Code `subprocess.run`), `tests/test_reflect.py` (two tests: `_child_env` fills a missing or empty `HOME` from the passwd entry and never overrides one that is set; `reflect()` spawns claude with an explicit env that carries `HOME` and the parent's variables). About 45 lines of code plus one doctest.

**Why:** For the second cycle in a row this session started with `HOME` unset. The owner's `PreToolUse`/`PostToolUse` hooks are addressed as `$HOME/.claude/hooks/...`, which resolves to `/.claude/...`, so Claude Code refuses every Bash call and the session cannot run `pytest`, the backtest or `git`. `reflect()` called `subprocess.run(cmd, cwd=repo, ...)` with no `env`, so the child inherited the `hedger serve` environment, and a system `systemd` unit without `User=` has no `HOME` (systemd sets `HOME` only for units that set `User=`). The 2026-10-11 record in `reflections.jsonl` (returncode 0, validation passed, cost $8.06 against the $5 cap) shows the pytest gate itself works, so the fix belongs in the environment handed to the subprocess: `_child_env()` copies the parent env and fills `HOME` from `Path.home()` (the passwd entry when `HOME` is unset) only when it is missing or empty; secrets from `EnvironmentFile=` pass through unchanged.

**Metrics (90-day backtest, same universe):** not applicable and not run (no shell this session; the change does not touch strategy, sizing or execution, so backtest results are identical by construction). Validation is the orchestrator's `pytest -q` gate after this session; the new tests and the doctest live in files that roll back together with the code if the gate fails.

**Learned today (from the brief and the journals; the logs go to journald and were not readable):**
- The BTC fix from 2026-10-11 is live. The sell-down happened on 2026-10-16 (0.99507 BTC at $82,094 and 0.00118 BTC at $82,705); `latest_positions` shows `default:BTC/USD` at 0.1268 BTC, about 10.0% of the $102,401 NAV, and today's three fills (sell $79, buy $79, buy $70, zero paper fees) are hourly rebalances holding BTC at the 10% cap as the price moves. `approx_realized_cash_change = -70` is the net cash spent on those buys, not a loss.
- **The strategy never exits a position.** `sma_crossover` scores 0.0 when the fast SMA is below the slow one ("flat"), `equal_weight_sizer` drops zero-score signals, so there is no Decision, no order, and the position is kept. `signals.jsonl` shows SPY and QQQ at score 0.0 since the 2026-10-16T23:00 bar (fast 768.2 < slow 770.2; 719.1 < 725.9), yet the account still holds about $10k of each. Today's 23 signals against 11 decisions is the same mechanism for BTC: score 0.0 from 22:00 to 10:00 UTC, then 1.0 from the 11:00 bar (fast 81,626 > slow 81,531). `backtest_simple` has the identical gap (same sizer, same no-decision-on-zero), so backtest and paper agree with each other and both disagree with the strategy's docstring. Whether a flat signal should close the position is a trading-behaviour change and is now Question 5 in `hedger/misc/docs/QUESTIONS.md`.
- The negative `avg_price` on BTC/USD (-637,703) is Alpaca paper's own cost basis, passed through by `AlpacaBroker.positions()` from `avg_entry_price`. The old `BTCUSD` position carried `avg_price 0.0`; after the 2026-10-16 sell Alpaca recomputed the basis as (0 - proceeds) / remaining qty = -648,258, and the two buys since averaged it up to -637,703. Cosmetic for hedger today (nothing on the live path reads `avg_price`; `reconcile()` compares quantities only) but any per-position P&L report would be wrong. A guard in the brief (`avg_price < 0` flagged) is the right fix, not a broker-side correction.
- Weekend artefact, as predicted on 2026-10-11: 2026-10-18 is a Sunday, every SPY/QQQ signal carries Friday's last bar timestamp and falls outside the 24h window, hence 0 SPY/QQQ signals in the brief. Re-writing that same key on every hourly tick also appends a duplicate line to `signals.jsonl` each time (append-only store; only the in-memory cache dedups), which is why the file is 3.6 MB for a few thousand distinct signals.
- `scrap/_reflect_2026-10-11/` is gone (TODO 5 from 2026-10-11 is done).
- `hedger/util.py` logs to stdout/stderr only, so `submit_failed`, vetoes and `claude_code_done` are in `journalctl -u hedger` and invisible to a reflection session; the brief is the only in-band source.

**Watch tomorrow:**
- Tomorrow's reflection session should have a working shell. If Bash is still refused, either the service was not restarted on this code or the gate rolled it back: check `reflections.jsonl` and `journalctl -u hedger` for `validation_failed_rolling_back`.
- BTC's fast SMA was $1.50 above the slow one at the 21:00 bar (81,443.7 vs 81,442.2). If it crosses down, expect BTC signals with score 0.0, zero decisions, zero fills and an unchanged 0.1268 BTC position. That is the no-exit behaviour above, not a stall.
- SPY/QQQ on Monday: with score 0.0 there will be no orders at all until the fast SMA recrosses; the brief will show signals keyed by Monday's bars but no decisions.

**TODO (next cycles, in priority order):**
1. **Exit on flat** (after the owner answers Question 5): let a zero-score signal produce a `target_weight = 0` Decision, as a keyword switch on the sizer defaulting to the current behaviour, then backtest both variants on the 90-day window for SPY, QQQ and BTC/USD and compare Sharpe and max drawdown.
2. Gross-exposure cap is a no-op live (unchanged since 2026-10-11, Question 3).
3. Rebalance band on the runner (Question 4); today's three BTC fills were $70 to $79 each.
4. Brief observability: a windowed `counts.orders`, a journal entry for `submit_failed`, an `avg_price < 0` flag, and skipping the `signals.jsonl` append when the key already holds the same value.
5. Optional hardening: `Environment=HOME=%h` (or `User=`) in `_systemd_unit_text()` in `hedger/install.py`, so the service itself has a `HOME` for anything else that wants one.

**Session note:** no shell again (`HOME` unset, see "Why"); file-level work only, via Read/Edit/Write. Nothing was committed by this session: the orchestrator's pytest gate decides whether the working-tree change survives, and the next snapshot commit (or a PR) picks it up. Questions 1 and 2 of 2026-10-11 were removed from `QUESTIONS.md` as answered by evidence (this fix) and by events (the sell-down).

---

## 2026-10-11 — Alpaca crypto positions now use the universe symbol form (BTCUSD → BTC/USD)

**Scope:** bug fix in the Alpaca broker adapter (execution layer). No strategy, sizer or risk-middleware change.

**Changed:** `hedger/execution/brokers.py` (new `normalize_crypto_ticker` and `_symbol_from_alpaca`, used by `AlpacaBroker.positions()`, `fills()` and the fill stream), `tests/test_alpaca_unit.py` (three regression tests).

**Why:** Today's brief showed a 1.12 BTC position journalled as `default:BTCUSD` while every decision targets `default:BTC/USD` at 10% weight, with 23 decisions and 0 fills. Alpaca returns crypto *positions* in concatenated form (`BTCUSD`) but *orders and fills* in pair form (`BTC/USD`), as `fills.jsonl` and `drifts.jsonl` confirm. The runner's `positions.get(d.symbol)` therefore never found the BTC holding, treated it as zero, and submitted a fresh 10%-of-NAV buy on every hourly tick. `drifts.jsonl` shows exactly that on 2026-05-09: BTC grew by ~0.1246 BTC per hour from 08:34 to 15:34 UTC until buying power ran out, plus one more buy on 2026-05-20 after an equity sell freed cash. The paper account has held roughly 80% of NAV in BTC since then, so the `max_position_weight = 0.10` cap was effectively bypassed for crypto, and every hourly BTC buy since has been rejected by Alpaca (a stream of `submit_failed` warnings that the brief cannot see). With the fix the broker reports `Symbol("BTC/USD", CRYPTO)` and the existing sizing arithmetic produces the correct sell-down to 10%.

**Metrics (90-day backtest, same universe):** not run. This session had no command execution (see the session note below), and the change does not touch the backtest path (`backtest_simple` drives a `PaperBroker`), so before/after backtest metrics are identical by construction. Validation relies on the orchestrator's `pytest -q` gate.

**Watch tomorrow:**
- The fix takes effect when `hedger serve` restarts. On the first tick after that, expect one market **sell of about 0.98 BTC** (from ~1.12 to ~0.14 BTC, i.e. 10% of NAV) and a one-time pair of `position_drift` records (`default:BTCUSD` → 0 and `default:BTC/USD` → 1.12). If you would rather sell down by hand first, do it before restarting.
- The brief's `latest_positions` should then show `default:BTC/USD`, `fills` should be non-zero on the restart day, and the hourly BTC `submit_failed` warnings should stop.

**Session note:** the Claude Code process for this cycle was started without `HOME` in its environment, so the `PreToolUse` Bash hook configured as `$HOME/.claude/hooks/...` could not be found and Claude Code refused every Bash call; the Monitor tool needed an interactive approval. The session could not run pytest, the backtest, or git. The code change was kept minimal, with a doctest, and the tests were added to an existing test file so a gate rollback reverts code and tests together. Nothing was committed by this session; the orchestrator's pytest gate decides whether the working-tree change survives, and the next snapshot commit picks it up.

**TODO (next cycles, in priority order):**
1. **Make reflection sessions runnable again.** Ensure `HOME` (and `SHELL`) are present in the environment `reflect()` hands to the Claude Code subprocess, e.g. `env = {**os.environ}; env.setdefault("HOME", str(Path.home()))`, and consider `Environment=HOME=%h` in the systemd unit template. Needs a test in `tests/test_reflect.py` asserting the `env` kwarg. Open question in `hedger/misc/docs/QUESTIONS.md`.
2. **Gross-exposure cap is a no-op live.** `Runner.tick()` builds `default_risk_middleware` with the default `other_targets=lambda s: {}`, so `cap_gross_exposure` always sees gross = 0 and never vetoes. Wire current positions/targets in; needs owner approval since it touches the risk chain, and tests.
3. **Hourly rebalance churn on SPY/QQQ.** The dust threshold is `max($1, 0.05% of NAV)` ≈ $52, so the bot trades $50–$400 of SPY/QQQ almost every market hour (see `orders.jsonl`). Add a rebalance band as a keyword arg on the runner (e.g. skip when |target − current| < 1% of NAV).
4. **Brief observability.** (a) Signals and decisions are keyed by *bar* timestamp, so on weekends every SPY/QQQ record collapses onto Friday's last bar and falls outside the 24h window; today's zero SPY/QQQ signals are that artefact, not a silent strategy. (b) `counts.orders` is all-time (216), not windowed. (c) `unfilled_orders` matches on (symbol, side) only and lists May orders. (d) `submit_failed` is only logged, never journalled, so rejected orders are invisible to the brief. Fix in `hedger/reflection/monitor.py` and `Runner.tick()`.
5. Delete `scrap/_reflect_2026-10-11/` (scratch scripts this session could neither execute nor remove; untracked and harmless).

---

## 2026-06-06 — CLI guard: warn when ambient env shadows the envfile

**Why:** `load_envfile_into_environ()` is `override=False`, so an `ALPACA_API_KEY`
exported in the shell silently wins over `/etc/hedger.env`. In practice this made
`hedger status` report a *different* Alpaca paper account than the one `hedger serve`
actually trades (the shell's `ALPACA_*` pointed at a second account on the same box).

**Change:** added `install.warn_if_ambient_shadows_envfile()`, called from
`__main__.main()` before the envfile load. It prints a stderr warning (with last-4
fingerprints only — no secret leak) listing the mismatched keys and the
`env -u ... hedger <cmd>` fix. No behaviour change to the loader itself. Tests added
in `tests/test_install.py`; `pytest -q` green.

---

## 2026-05-07 — Public release: qbot → hedger v0.1.0

The codebase moved from the private `tt/p_fin/qbot/` sandbox into its own
public repo at `https://github.com/thorwhalen/hedger`. Module + CLI + env
vars + state directory all renamed `qbot` → `hedger` / `QBOT` → `HEDGER` /
`.qbot/` → `.hedger/`. No behavioural change. Version bumped to 0.1.0.

---

## 2026-05-06 — Research toolkit for reflection mode

Adds a `hedger.research` package with thin facades over the optional
research stack so the reflection cycle has standard tools for performance
analysis, pair selection, and signal-quality diagnostics — without coupling
hedger core to heavyweight libraries.

### Added

- **`hedger/research/`** package with four modules:
  - `metrics.performance_summary(nav)` — Sharpe / Sortino / Calmar / Omega /
    drawdown battery via `empyrical-reloaded`, with a pandas-only fallback
    when empyrical isn't installed so hedger core stays callable.
  - `metrics.compare_strategies({name: nav, ...})` — side-by-side scorecard
    sorted by Sharpe.
  - `cointegration.find_cointegrated_pairs(bars)` — Engle–Granger screen
    via `statsmodels`, returning `(a, b, β)` triples ready to drop into
    `pairs_zscore`'s `context['pairs']`.
  - `factors.signal_ic(signals, bars)` — Spearman rank IC of scores vs
    forward returns; the reflection cycle's first sanity check on a new
    signal before promoting to a strategy.
  - `factors.alphalens_clean_data(...)` — adapter into `alphalens-reloaded`
    for full IC / quantile-spread tear sheets when wanted.
  - `tearsheet.html_tearsheet(nav, path)` — self-contained HTML report
    via `quantstats`.
  - `tearsheet.pyfolio_full_tearsheet(nav)` — pyfolio panels for notebook
    review.
- `hedger/research/_optional.require(modname)` — single-source helper that
  raises a precise `ImportError` pointing at `pip install -e .[research]`
  when an optional dep is missing. Each facade goes through it.

### Changed

- **`pyproject.toml` `[research]` extras** now include `statsmodels`,
  `empyrical-reloaded`, `pyfolio-reloaded`, `alphalens-reloaded`, and
  `quantstats` alongside the existing matplotlib / plotly / seaborn /
  scikit-learn. Install with `pip install -e .[research]`.

### Tests

- `tests/test_research.py` — 10 tests covering `require`, fallback &
  empyrical paths of `performance_summary`, cointegration recovery on
  synthetic A/B/C universes, IC sign on perfectly predictive signals,
  and end-to-end HTML tearsheet write. All four facade modules also
  carry doctests.

### Notes

- `riskfolio-lib` (HRP / ERC / Black–Litterman) and `tsfresh` (auto
  features) are deliberately not pulled in yet — `riskfolio-lib` brings
  cvxpy and several solvers, and tsfresh is heavy. Add them when an HRP
  sizer or ML strategy actually lands.
- `pandas-ta` was dropped from the core dependencies on 2026-05-07: it is
  unused in the codebase (indicators are computed inline) and pinned to
  Python ≥ 3.12, which broke CI on 3.11. If indicator helpers are needed
  later, add `pandas-ta-classic` or TA-Lib as a deliberate change.
- Avoided per the strategies report: original Quantopian forks of pyfolio
  / empyrical / alphalens (abandoned) and `mlfinlab` / `arbitragelab`
  (restrictive licence).

---

## 2026-05-06 — Six new strategy plug-ins from the strategies report

Adds the price-only / context-light strategies recommended in
`misc/docs/Trading Strategies for the hedger Framework.md` §3.1–3.6 as
discrete plug-in modules under `hedger/strategies/`. Each is a pure callable
on `(bars, *, context, **kwargs)` and registers via the existing decorator,
so the runner, backtester, and reflection sweep pick them up automatically.

### Added

- `donchian_breakout` (§3.1) — univariate trend / time-series momentum;
  ATR-scaled `tanh` score on Donchian-channel breaks.
- `bollinger_meanrev` (§3.2) — univariate contrarian; fades z-score
  deviations beyond `n_std` from the rolling mean.
- `xs_momentum` (§3.3) — Jegadeesh–Titman cross-sectional momentum with
  `formation_bars` / `skip_bars` knobs and quantile cuts.
- `pairs_zscore` (§3.4) — cointegration-based pairs trading on
  `(sym_a, sym_b, beta)` triples injected via `context['pairs']`.
- `pca_residual_revert` (§3.5) — Avellaneda–Lee residual stat-arb on the
  supplied universe.
- `pead_drift` (§3.6) — post-earnings-announcement drift; gracefully
  no-ops when `context['earnings']` is absent (fundamentals feed not yet
  plumbed).

### Tests

- `tests/test_new_strategies.py` — registry check, fire-on-shape +
  silence-on-shape sanity per strategy, backtest-end-to-end smoke for the
  two univariate strategies, plus parametric scope checks. Each strategy
  also carries a doctest.

### Notes

- §3.7 (`news_sentiment`) and §3.8 (`llm_committee`) overlap with the
  existing `llm_news` plug-in; deferred until a FinBERT-or-equivalent local
  scorer is decided on, to avoid duplicating the LLM-call surface.
- `pead_drift` is a no-op until earnings events flow through `context`.
  Wiring an earnings feed is a follow-up under the data-pipeline skill.

---

## 2026-05-06 — Launch-and-walk-away defaults + reflection cost guardrails

`hedger serve` now does something useful out of the box, and the reflection
cycle has a real spending cap rather than just a wall-clock timeout.

### Changed

- **Default `universe`** is now `("SPY", "QQQ", "BTC/USD")` instead of empty,
  so a fresh install with no `config.toml` actually trades on the paper broker
  rather than ticking against nothing.
- **Default `reflection.enabled`** is now `false`. The overnight self-improvement
  loop is opt-in — flip it on once you trust the live runner and have `claude`
  (Claude Code) on PATH.

### Added

- **`reflection.max_turns`** (default `50`) — pre-emptive coarse cap on the
  Claude Code subprocess. Forwarded as `--max-turns`; each turn ≈ one model call.
  Set to `null` / omit to disable.
- **`reflection.max_usd`** (default `5.0`) — post-hoc soft cap. After the
  session, the orchestrator parses `total_cost_usd` from Claude Code's
  `--output-format json` envelope; if exceeded, it logs a warning, fires the
  configured notifier, and records `cost_over_cap=true` in the mall entry.
  The `reflect()` return dict now includes `cost_usd`.
- `hedger.reflection.orchestrator._extract_cost_usd` — tolerant parser that
  scans Claude Code stdout for the cost envelope, with a doctest.

### Notes

- True mid-run `$`-cap enforcement would require switching to
  `--output-format stream-json` and killing the subprocess on cumulative cost.
  Deferred: post-hoc + `--max-turns` is enough for current safety needs and
  keeps the orchestrator simple.

---

## 2026-05-06 — Safer secrets onboarding (`hedger install` + TOML guardrail + envfile auto-load)

Setting up a long-running deployment used to require hand-writing a systemd
unit and remembering to `chmod 600` an envfile. New CLI commands collapse
that to one step, the same envfile is auto-loaded for interactive CLI use,
and the config loader now refuses secrets that landed in `config.toml` by
mistake. README rewritten around the new flow.

### Added

- **`hedger install`** — idempotent setup. Creates the secrets envfile with
  mode 600 (`/etc/hedger.env` as root, `$XDG_CONFIG_HOME/hedger/hedger.env`
  otherwise) populated with placeholders for the known secrets. With
  `--systemd`, also writes a unit file (system or `--user` scope, picked
  by `geteuid`) that points at the envfile via `EnvironmentFile=` and
  resolves the hedger binary via `shutil.which`/`sys.executable` — no
  developer-machine paths baked in. Never overwrites existing files;
  re-runs report state and re-tighten permissions.
- **`hedger where-keys`** — prints the envfile path, current mode, which
  `KNOWN_SECRETS` are set vs. missing, and the exact `$EDITOR <path>`
  command (auto-prefixed with `sudo` when needed).
- **`hedger.install.is_secret_key_name`** — the predicate (`*_key`,
  `*_secret`, `*_token`, `*_password`, `anthropic_*`, `alpaca_*`) shared
  by the install machinery and the config-loader guardrail.
- **`hedger.install.load_envfile_into_environ`** — minimal `KEY=VALUE`
  parser, called from `hedger/__main__.py:main()` so every CLI invocation
  picks up the canonical envfile (path: argument → `HEDGER_ENVFILE` env var
  → `default_envfile()`). `override=False`: pre-existing env vars (incl.
  systemd `EnvironmentFile=`) always win. Warns once to stderr when the
  envfile mode is laxer than 600.

### Changed

- **`hedger.config.load_config`** now raises `ValueError` if any TOML key
  (top-level or in nested tables) matches the secret-shape predicate.
  Error message points the user at `hedger install` / `hedger where-keys`.
  Catches the foot-gun where someone pastes `anthropic_api_key = "..."`
  into `config.toml` and silently lands it in `Config.extras`.
- **`hedger doctor`** appends a hint about `hedger install` / `hedger where-keys`
  whenever the missing-things list contains an `*_API_KEY` / `*_SECRET_KEY`.
- **`hedger/__main__.py:main()`** auto-loads the canonical envfile before
  dispatch, so interactive `hedger tick` / `hedger doctor` work with the same
  secrets store as the systemd unit. Library imports (`import hedger`)
  unaffected.
- **README** rewritten around `hedger install` + `hedger where-keys`; the old
  "export ALPACA_API_KEY=..." quickstart is gone. Default editor in
  printed commands is `pico` (overridable via `$EDITOR`).

### Tests

- `tests/test_install.py` — envfile mode 600, idempotency on re-run,
  systemd unit content + non-clobber, `where-keys` reporting, predicate
  positives/negatives.
- `tests/test_config_secrets.py` — top-level and nested secret keys raise;
  clean configs still load; alpaca-prefixed keys refused.

---

## 2026-05-05 — Closing v0.1 known limitations (autonomous session)

This entry covers the work that follows the Alpaca-first refactor in the
same day, addressing six of the v0.1 known-limitations / pick-up items
in the original CHANGELOG, plus a few latent bugs surfaced along the way.

### Changed

- **`Runner.fetch_window`** is now cache-aware. Reads cached bars from
  `mall["bars"]` first, only fetches the gap from the last cached
  timestamp to now. Drops API usage from `lookback_bars` per tick to
  `new_bars_since_last_tick` after the first warm-up.
- **`BarStore.write_bars(bars, *, timeframe=...)`** — fixed a latent bug
  (the old impl read `b.__dict__.get('timeframe')` which doesn't exist
  on `slots=True` frozen dataclasses). The method was dormant; now it
  has callers.
- **`AlpacaBroker.fills()`** uses a watermark-based polling strategy
  (`GetOrdersRequest(after=watermark)`) instead of the prior
  scan-last-200 every call. Steady-state polls become O(new fills).
  Both streamed and polled fills advance the watermark so the two
  paths play nicely together. First call on a fresh broker falls back
  to a 24h lookback.
- **`make_runner`** seeds the watermark from `mall["fills"]` on
  startup, so a process restart doesn't re-emit every fill from the
  prior 24h.
- **`Runner` now persists today's open NAV across ticks** (was a TODO
  in the previous version of the runner).
- **`tools.py` adds `hedger status`** — one-screen ops snapshot: NAV,
  positions, today's signals/decisions/fills, approx realised cash
  change, unfilled-order count.
- **Reflection orchestrator** now notifies on rolled-back sessions
  (timeout or pytest failure) via the new notifier seam.

### Added

- **`hedger.notify`** — new module:
  - `Notifier` Protocol; `LogNotifier` (default), `WebhookNotifier`
    (Slack/Discord-compatible), `TelegramNotifier`, `MultiNotifier`.
  - `make_notifier('log' | 'webhook[:URL]' | 'telegram' | 'multi:a,b')`.
  - `Config.notify` (`NotifyConfig`) with `kind` and
    `drawdown_alert_pct` (default 1%).
  - Wired into `Runner` to fire notifications on **risk vetoes**, **tax
    vetoes**, **once-per-day intraday drawdown** crossing the threshold.
- **Position reconciliation** (`Runner.reconcile`):
  - `mall["positions"]` JsonlStore slot.
  - `positions_to_snapshot()` JSONable rendering helper.
  - Snapshot at `make_runner` startup (baseline) and after every
    `tick()` (audit trail). Drift between consecutive snapshots is
    logged as `position_drift` warnings.
- **News pipeline for `llm_news`**:
  - `Runner.refresh_news(symbols)` — pulls from a configured
    `news_source` (e.g. `AlpacaNews`), persists into `mall["news"]`
    keyed by news id (idempotent), throttled by
    `news_refresh_minutes` (default 60).
  - `Runner.news_context(symbols, hours=24)` — builds the
    `{symbol_str: [headlines]}` mapping `llm_news` consumes.
  - `Runner.tick` passes `context = {"news": ..., "tick_ts": ...}` to
    the strategy with a back-compat fallback for context-naive
    strategies. `make_runner` best-effort instantiates `AlpacaNews`.
- **Daily brief** (`reflection.monitor.daily_brief`) is now actionable:
  per-symbol activity rollup (`signals`, `fills`, `buy_qty`,
  `sell_qty`, `notional_traded`), unfilled-order anomalies, latest
  positions snapshot + NAV, and recent news samples. Mall reads are
  fail-soft so test malls don't crash.
- **France PFU tax policy** (`FrenchPFUPolicy`, name `fr_pfu`):
  rate=0.30 (12.8% IR + 17.2% CSG/CRDS), FIFO lots per symbol,
  bookkeeping-only, exposes `tax_owed(symbol|None)` (positive gains
  only). Registered in `hedger.tax`.
- **Parameter sweep** (`hedger.backtest.sweep.param_sweep`): cartesian
  product over a parameter grid, each combo runs `backtest_simple`,
  results returned as a DataFrame sorted by Sharpe descending.
  Optional thread parallelism. `backtest_vectorbt` remains a stub but
  its `NotImplementedError` now points users at `param_sweep`.
- **Tests** added: `test_runner_cache` (3), `test_reconcile` (4),
  `test_alpaca_unit` (additions for watermark + monotonic seed),
  `test_notify` (10), `test_llm_news` (7 incl. live Anthropic round
  trip), `test_brief` (6), `test_tax_fr_pfu` (8), `test_sweep` (4),
  `test_reflect` (5 — full snapshot/spawn/validate/rollback flow with
  the claude subprocess mocked but git ops real).

### Verified

- 95 tests pass (was 39 at start of session).
- `hedger status` against the live paper account: NAV $100,001.87, two
  positions visible.
- `hedger tick` end-to-end: drift detected and logged when the journal
  diverges from broker truth (it did, between test runs); per-tick
  positions snapshot persisted; fills consumed via the watermark path.
- `param_sweep` on real Alpaca data (400 days, SPY+QQQ): best
  (fast=30, slow=50) gives Sharpe 1.64.
- Live `llm_news` against real AlpacaNews + Anthropic Haiku: 8 SPY
  headlines pulled, score 0.35 with rationale "Strong uptrend
  momentum...".

### Pick-ups for the next reflection cycle

- A vectorbt-backed implementation of `backtest_vectorbt` (currently
  delegated to `param_sweep` which is correct but slow).
- IBKR broker (still listed in v0.1 known limitations).
- Hedge against `AlpacaBroker.fills()` watermark slip when a fill
  arrives with `filled_at < poll_start` (extremely rare race).
- Alert on accumulated `position_drift` events (currently each is just
  a log line; a digest in the brief would be more actionable).

---

## 2026-05-05 — Alpaca-first refactor (per ALPACA.md)

### Changed

- **`AlpacaSource`** now falls back to `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` env vars when no keys are passed (was: silently disabled the stock client). Crypto and stock paths now both go through the canonical `alpaca.data.historical` import. Iterates `res.data[ticker]` defensively.
- **`AlpacaBroker`** now silently coerces `time_in_force=DAY` → `GTC` for crypto orders (Alpaca crypto rejects DAY); supports fractional dollar-notional orders via `Order.meta['notional']`; carries the asset class through fills/positions; uses `_alpaca_to_asset_class()` to translate Alpaca's class strings.
- **`AlpacaBroker.fills()`** now drains the streaming queue first (when `start_fill_stream()` was called) before falling back to polling closed orders.
- **`Runner.tick()`** uses a *per-tick* `client_order_id` (`run_id:tick_ts:symbol`) — fixes the bug where the same Runner instance produced identical client_order_ids for every tick of the same symbol, causing duplicate-rejection on every tick after the first. Also: fetch failures are now per-symbol fail-soft, equity orders are skipped when the Alpaca clock reports the market closed (crypto continues 24/7), and the tick summary includes `tick_ts` / `market_open` / `n_orders_submitted` / `n_skipped_market_closed`.
- **`make_runner()`** auto-starts the fill stream on `AlpacaBroker` (best-effort).
- **`check_requirements()`** default broker is now `alpaca` (was `paper`); performs a live `TradingClient.get_account()` round-trip when keys are present, surfaces auth failures with a fix-it message, and warns on non-ACTIVE account status.
- **`make_source()` / `make_broker()`** defaults switched to `alpaca` / `alpaca:paper` respectively. `BrokerConfig.name` default is now `"alpaca:paper"`. `tools.fetch` / `tools.backtest` default `--source` is `alpaca`. `tools.tick` accepts `--broker` and `--symbols` overrides for ad-hoc smoke tests.

### Added

- **`AlpacaNews`** — thin wrapper over `alpaca-py`'s `NewsClient`. Yields plain dicts (id, headline, summary, symbols, created_at, url, author) ready for the `news` mall slot. The `llm_news` strategy reads from `context['news']`; the runner can populate that from this stream.
- **`mall["news"]`** — new JsonlStore slot for normalised news headlines.
- **`AlpacaBroker.start_fill_stream()`** — spins up a background `TradingStream` thread that pushes Fills into a thread-safe queue; transparently consumed by the next `fills()` call. Best-effort: a stream failure does not break polling.
- **`AlpacaBroker.is_market_open()`** — convenience over `TradingClient.get_clock().is_open`. Used by the runner to gate equity orders (crypto bypasses).
- **Tests:** `tests/test_alpaca_unit.py` (mock-based, no API), `tests/test_alpaca_integration.py` (skipped when Alpaca env vars missing). 39 tests, all green.

### Verified end-to-end

- `hedger doctor` (Alpaca round-trip): clean.
- `hedger fetch SPY --source alpaca --days 5 --timeframe 1h`: 48 hourly bars.
- `hedger backtest --strategy sma_crossover --symbols SPY,QQQ --days 200 --source alpaca --timeframe 1d`: Sharpe 1.12, max DD -2.1%, 88 trades.
- `hedger tick` against `alpaca:paper` with config `max_position_weight=0.05`: order placed for QQQ, sized to ~5% NAV (~$5k), filled, position visible in the actual paper account.

### Pick-ups for future reflection cycles

- Per-tick fill streaming is wired but not stress-tested; add a reconnect loop and surface stream-died telemetry.
- `fills()` polling still scans the last 200 closed orders every call. Switch to `after=<watermark>` once we trust the streamed path.
- Position reconciliation against the broker on startup (still listed in the v0.1 known limitations) — high value, low risk.

---

## 2026-05-05 — v0.1.0 — Initial scaffold

### Added

- Core dataclasses and Protocols in `hedger/base.py` (Symbol, Bar, Signal, Decision, Order, Fill, Position; DataSource, Strategy, Sizer, Broker, TaxPolicy).
- Config layer (`hedger/config.py`) with TOML loading and env-var override for secrets.
- Mall pattern (`hedger/data/stores.py`) — JsonlStore + BarStore exposed through `mall()` factory.
- Three data sources (yfinance, Alpaca, CCXT) behind a `make_source()` factory.
- Strategy plugin registry with two shipped strategies: `sma_crossover` and `llm_news`.
- Two brokers: `PaperBroker` (with configurable fees and slippage) and `AlpacaBroker` (paper-default).
- Risk middleware composition: `cap_position_weight`, `cap_gross_exposure`, `block_when_loss_exceeds`.
- Two sizers: `equal_weight_sizer`, `kelly_capped_sizer`.
- Three tax policies: `none`, `us_wash_sale`, `crypto_lifo`.
- Backtest engine (`backtest_simple`) sharing the PaperBroker code path with live.
- Live runner with idempotent `tick()` and APScheduler-based scheduler.
- Reflection orchestrator: snapshot → brief → spawn `claude` subprocess → pytest gate → commit-or-rollback.
- CLI (`hedger doctor`, `list-strategies`, `fetch`, `backtest`, `tick`, `serve`, `reflect`, `brief`).
- `.claude/skills/` for the reflection cycle: `reflection-cycle`, `strategy-development`, `data-pipeline`.
- Documentation: `README.md`, `ARCHITECTURE.md`, `RESEARCH.md` (Vancouver-cited), `MANUAL_CHECKLIST.md`, `CLAUDE.md`.
- Tests: `test_base.py`, `test_backtest.py`, `test_risk.py`.

### Known limitations (pick-up candidates for the reflection cycle)

- `backtest_vectorbt()` is a stub.
- No position reconciliation against the broker on startup.
- No alerting/webhook integration (Telegram, Discord).
- No `requirements.lock` — pyproject deps are unpinned.
- IBKR broker not yet implemented.
- EU jurisdiction-specific tax policies not yet implemented.

### Sacred (reflection cycle must not weaken)

- The risk middleware default stack and its caps.
- The pytest-gate-and-rollback in `reflect()`.
- The ban on funds-withdrawal API paths.
- The `MANUAL_CHECKLIST.md` and `CLAUDE.md` content.
