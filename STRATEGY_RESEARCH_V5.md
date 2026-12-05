# V5 Strategy Research Protocol — Shadow Only

Date: 2026-12-05

## Production finding that triggered the review

V4 delivered cohort (latest production audit): 30 closed entries, 21 stops, 70% stop rate, -0.2796R mean. The live safety breaker remains active. No V5 rule is authorized for live delivery from this in-sample evidence.

## Evidence reviewed

1. Scikit-learn probability-calibration guidance: score outputs cannot be interpreted as probabilities without independent calibration data; use reliability diagrams and proper scoring rules.  
   https://scikit-learn.org/stable/modules/calibration.html
2. Walk-forward crypto research: short-horizon results are highly sensitive to costs and window selection; validation and test windows must be separate, and the final test should be used once.  
   https://arxiv.org/abs/2602.10785
3. Cost-aware Bitcoin forecasting: naive short-horizon direction conversion can fail after costs; execution selectivity can matter more than forecast architecture.  
   https://arxiv.org/abs/2606.00060
4. Trend-following crypto evidence: volatility scaling, multi-horizon confirmation, and cost-aware evaluation are necessary, but optimized backtests are not live proof.  
   https://papers.ssrn.com/sol3/Delivery.cfm/5821842.pdf?abstractid=5821842&mirid=1
5. Backtest-overfitting safeguards already adopted: purged/embargoed validation, trial registry, PBO/deflated Sharpe principles, and no repeated tuning on the same holdout.

## Diagnosed design problem

MA20/MA60 alignment is a regime state, not an entry trigger. V4 often entered after price had already extended away from MA20. Correlated OHLC-derived agents also inflated apparent agreement. Very distant structural targets produced attractive displayed R:R without a corresponding hit rate.

## Shadow features added

These are recorded but do not alter live sending:

- confirmed 5m pullback/rejection around MA20;
- 5m distance from MA20 normalized by ATR;
- 15m RSI at decision time;
- selected structural target R multiple;
- existing 15m/5m MA alignment and confirmed 4H regime.

## Promotion requirements

A proposed V5 may only replace V4 after:

1. frozen rule definition and trial registration;
2. chronological walk-forward validation with purging/embargo;
3. estimated fees, spread, slippage, and funding sensitivity;
4. symbol and regime breakdowns;
5. independent-event de-duplication;
6. positive out-of-sample expectancy with acceptable drawdown;
7. shadow forward results before live release.

The self-evaluation agent reports a 24-hour signal silence to Telegram, diagnoses exact blockers, checks eight-agent completeness, and never weakens live filters automatically.
