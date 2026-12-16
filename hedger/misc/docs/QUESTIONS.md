# Questions for the owner

Written by reflection cycles when something was unclear and the safe choice was to leave the system unchanged (see `.claude/skills/reflection-cycle/SKILL.md`). Newest first. Delete a question once answered, and record the answer in `CHANGELOG.md` or `ARCHITECTURE.md`.

## 2026-12-09

7. **Should equity strategies see the overnight session?** From 2026-12-07, Alpaca's default stock-bar feed (hedger sets no `feed=`) returns SPY/QQQ hourly bars at 02:00-08:00 UTC as well: 22-23 bars a weekday instead of 16. alpaca-py did not change (0.43.4, installed in May), so this happened on Alpaca's side. `sma_crossover`'s 20/50 lookback is a bar count, so it now covers about 2 days instead of about 3, and part of it is thin prints: since 12-07 the overnight bars carry 0.45% of SPY's and 1.7% of QQQ's volume. It already changes the live signal: QQQ's score differs on 4 of 45 non-overnight bars since 12-07 (0 instead of 1 at the 18:00 and 19:00 UTC bars on 12-09), SPY's on none. Backtests fetch the same feed, so from now on they mix the two bar shapes. Options: (a) keep it (24/5 bars are the new normal); (b) drop bars outside a session window in `AlpacaSource.bars` (a `sessions=` keyword, live and backtest alike); (c) pin `feed=` explicitly in `AlpacaSource` so a future server-side change cannot alter the bars silently, then choose (a) or (b). The reflection cycle proposes (c)+(b), with the window as a keyword it can backtest, and will not change trading inputs until you choose. Since 2026-12-09 the brief shows each symbol's `bar_hours_utc`, so a change like this one is visible in the brief.

## 2026-10-21

Question 6 (restart `hedger serve` on the HOME fixes) was resolved by the 2026-10-24 restart: the 2026-10-25 snapshot commit landed and that session had a shell. See `CHANGELOG.md`.


## 2026-10-18

5. **Should a flat signal close the position?** `sma_crossover` is documented as "long when fast SMA > slow SMA, flat when not", but a score of 0.0 is dropped by `equal_weight_sizer` (it only sizes non-zero scores), so no Decision and no order are produced and the position is simply kept. Live effect right now: SPY and QQQ have scored 0.0 since the 2026-10-16T23:00 bar and the paper account still holds about $10k of each; BTC behaves the same way. `backtest_simple` has the identical gap, so every backtest number so far describes a bot that only ever buys and rebalances to 10%, never sells out. Options: (a) a zero score produces `target_weight = 0` (true "flat": the runner would then sell the whole position on the next tick after a down-cross, three positions at once on a broad sell-off); (b) keep today's behaviour and reword the strategy docstring to "buy-and-rebalance when fast > slow"; (c) make it a sizer keyword (`flat_closes: bool`) defaulting to today's behaviour and let a reflection cycle backtest both. The reflection cycle proposes (c) and will not change trading behaviour until you choose. Related: with (a), a reflection session needs the `rebalance_band` of Question 4 to avoid flip-flopping near the cross.

## 2026-10-11

Questions 1 (reflection session without `HOME`) and 2 (BTC sell-down on restart) were resolved on 2026-10-18: the orchestrator now passes an explicit env with `HOME`, and the sell-down happened on 2026-10-16. See `CHANGELOG.md`.

3. **Gross-exposure cap.** `Runner.tick()` wires `cap_gross_exposure` with `other_targets=lambda s: {}`, so it never vetoes. Is enforcing it live wanted? It would require threading current positions into the middleware, which touches the risk chain and so needs your approval.

4. **Rebalance band.** Hourly $50–$400 SPY/QQQ orders are pure churn under the current dust threshold (0.05% of NAV). Is a `rebalance_band` keyword on the runner (default around 1% of NAV) acceptable?
   *Evidence (2026-12-16 cycle, 90-day 1h backtest of sma_crossover on SPY/QQQ/BTC/USD, Alpaca's fees: 0 on equities, 25 bps on BTC).* The band is already one keyword on both paths (`min_trade_notional(nav, nav_frac=...)`), so this is a one-line default change. NAV frac 0.0005 (today): sharpe -0.705, mdd -9.15%, 280 trades, $75 fees, final NAV 92,084. 0.0025: -0.705, -9.15%, 36, $50, 92,095. 0.005: -0.705, -9.10%, 15, $43, 92,138. **0.01: -0.698, -9.01%, 6, $35, 92,246.** 0.02: -0.706, -8.98%, 5, $35, 92,261. At 1% of NAV both risk metrics improve and trades fall by 98%; the money saved is small (about $160 over 90 days) because the bot holds positions rather than trades them (Question 5).
