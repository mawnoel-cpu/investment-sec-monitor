# M2 ETF research extension — version 1

Frozen: 20 December 2026. Experiment: `M2-ETF-TREND-001`.

## Purpose and authorization

Test one slow ETF trend rule as an additive research extension to the existing investment application. Keep the SEC/company-analysis work, price adapters, paper-account policies, risk checks, Neon artifacts, deployment, frontend and FT archive intact.

The user authorized proceeding with the proposed specification and historical testing while preserving the existing work. That authorizes this research addition. It does **not** establish that the ETF rule is profitable, amend a stored paper-account mandate, authorize new brokerage connections, or authorize paper/live order submission.

This document fixes the research design before any real-price performance is calculated. The parameters and acceptance thresholds below are explicit analyst design choices for a risk-reduction experiment. They are not optimal values established by literature and are not an adopted investor risk mandate.

## Verified starting point

Repository: `mawnoel-cpu/investment-sec-monitor`; base branch `m2-1a-sec-validation`; inspected head `faef182d1578c292f8de2333ecb4fe6969cf3599`.

| Existing component | Observed behavior | Treatment in this extension |
| --- | --- | --- |
| `engine.py` | Canonical records, digests and research calculations | Reuse canonicalization, decimal validation and record identity. |
| `decision_policy.py` | Versioned policies; 0.10% cost per side, 0.25% sensitivity; opening-account constraints | Carry the cost assumptions into research; retain all existing policies and limits. |
| `paper_account.py` | USD/common-stock scope; validates an opening all-cash snapshot; no fills | Do not install an ETF into this account or relabel an ETF as a common stock. |
| `price_adapter.py` | US/USD venue identities including SPY; at most 370 days per request; adjusted prices unvalidated | Reuse its identity conventions; no new collector or paid provider. Long history requires reviewed reuse/extension of this collection route. |
| `sector_strength.py` | Fixed 11-sector ranking restricted to complete synthetic runs | Retain it; a later sector-rotation experiment can use it after source qualification. |
| `return_verification.py` | Reviewed raw-close/dividend return reconstruction over bounded, split-free periods; expressly not a validated backtest | Use the same ex-date reinvestment convention for the research index; do not mislabel its short-window checks as long-history qualification. |
| `source_decision.py` | Source/issuer qualification and unchanged paper gates | The research replay does not bypass or publish through these gates. |

Public fixture settings are explicitly synthetic. They are not evidence of the user's private approved capital, holdings or allocation limits. This extension neither reads nor changes a private account balance.

## Hypothesis

When a broad equity ETF enters a persistent downward trend, a slow trend filter may reduce large portfolio declines sufficiently to justify some missed upside and trading costs. The competing explanation is that an apparently better result comes entirely from holding less equity. A fixed half-equity/half-cash comparator helps assess that explanation.

The initial experiment concerns trend filtering. Sector rotation, issuer valuation, news/NLP signals and macro classifications remain separate existing or future research components. They are not silently removed from M2 or added as extra parameters to this first experiment.

## Frozen strategy contract

The machine-readable source is `m2_validation/validation/etf_trend_protocol_v1.json`.

| Item | Exact rule |
| --- | --- |
| Instrument and currency | `ARCX:SPY`, USD, matching the existing M2 benchmark. No CAD, TSX or FX adapter expansion. |
| Research capital | Start each comparison at a normalized NAV of 1. This is an allocated research unit, not a user account or a recommendation to allocate 100% of a portfolio. |
| Cash | USD cash earning 0% in this version; no cash ETF with unavailable pre-inception history. Actual broker interest or a Treasury-bill comparator requires a separately specified follow-up. |
| Signal index | Forward-only total-return index: `I[t] = I[t-1] * (raw_close[t] + cash_dividend[t]) / raw_close[t-1]`. Dividends are on the ex-date. |
| Trend | Compare the current index with its simple average over the most recent 200 completed sessions, including the current session. Above: 100% of the research unit in the ETF index. Equal or below: cash. |
| Decision dates | Last completed exchange session of each month. One initial decision uses the session immediately before the evaluation period so all comparison arms share a start. |
| Execution | Following exchange session's close, with cost. The signal cannot receive the closing price that produced it. A signal at the final data point produces no fictitious fill. |
| Continuation | No trade when the target remains unchanged. No shorting, leverage, intraday stop, parameter search or automatic rule changes. |
| Holding period | Review monthly; report 3-, 6- and 12-month outcomes as data permits. The rule does not force an exit at 12 months and can hold longer. |
| Costs | 0.10% per side, repeated at 0.25% per side. Costs apply to actual traded value, including comparator rebalances. These reuse M2's existing model. |
| End of test | Mark open exposure to market. Do not discard open losing trades or pretend the account liquidated. Terminal liquidation costs may be reported separately in a later extension. |

Three paths use the same dates and inputs: **BUY_HOLD** (100% equity after initial entry), **FIXED_HALF_EQUITY** (50% equity and 50% cash at entry and each monthly rebalance), and **TREND_FILTER** (the candidate). The half-equity comparator's weights drift between rebalances, and its trades pay costs.

For each rebalance the tool solves transaction costs and target weights together. Costs cannot create a negative cash balance. Fractional total-return index units simplify research accounting. They are not actual ETF share quantities, dividend receivables or payable cash. A broker paper-fill ledger needs separate acceptance tests before implementation.

## Data and historical testing

Use an approved local export from the existing data route. Do not scrape a second feed or create a replacement collector simply to obtain a result. No current long-history export was available in the workspace or tracked repository inspected for this change; private Neon contents were not queried. This is a statement about inspected evidence, not proof that no private history exists elsewhere.

The input must identify source, retrieval time, instrument, currency, raw closes, explicit cash dividends (including zero), split factors and the expected exchange-session list. The replay checks internal ordering/completeness, valid numbers, exact evaluation endpoints and 200 prior observations. It rejects splits until split-aware reconstruction is independently implemented. It does not certify the provider's identity, data license, corporate-action completeness or the supplied calendar.

Before trusting historical results, independently match selected raw prices and every dividend/split event, confirm the calendar, document permitted private data use, and verify that adjustments were not counted twice. In particular, never feed dividend-adjusted closes into this raw-close-plus-dividend contract. Preserve each vintage; corrections produce new input IDs. Historical availability and revisions must be documented rather than inferred from a successful download.

| Period | Dates | Use |
| --- | --- | --- |
| Development | 2007-01-03 to 2014-12-31 | Validate implementation and inspect the original hypothesis, including 2008. |
| Validation | 2015-01-02 to 2020-12-31 | Evaluate fixed rules on a later period, including 2020. |
| Held out | 2021-01-04 to 2025-12-31 | Open only after development and validation decisions are recorded. Includes 2022. |
| Recent diagnostic | 2026-01-02 to 2026-12-18 | Open afterward; do not call retrospective 2026 results prospective performance. |

Every run includes at least 200 preceding sessions for warm-up, excluded from scored returns. Each period starts with the same normalized cash balance for all arms; these are separate segment tests, not a continuous portfolio track record. No performance-based parameter tuning is planned. The held-out label means withheld from this experiment's performance inspection; public historical events are already known. Record any earlier exposure to those results and stop calling a reused holdout unseen.

The command line defaults to development. Held-out/recent runs require `--unlock-held-out`; that flag records deliberate access, not data qualification or investment approval. No historical run has been performed in this change. Synthetic tests are not evidence of returns or a market edge.

## Performance scorecard and decision criteria

The replay reports total return, ending NAV including open positions, CAGR/volatility/Sharpe where there is at least a year of observations, maximum drawdown, time underwater, average equity exposure, actual one-way turnover, trading costs, trade count and completed trend round trips. Sharpe uses the protocol's explicit zero-return cash baseline. No short sample is annualized. The daily paths and signal/fill dates allow independent reconciliation.

The first implementation does not compute formal statistical confidence intervals, factor alpha, investor-specific tax/FX outcomes, software costs or dollar minimum commissions. Do not present a metric it does not calculate as verified. For small accounts, add annual software cost divided by intended capital and the actual broker fee schedule to the feasibility decision before any deployment. No account size has been inferred from the example amounts discussed in chat.

The following are **frozen screening choices**, not universal statistical significance thresholds. Apply them separately to validation and held-out periods, at both cost assumptions:

1. Data qualification and all accounting/execution tests pass.
2. Candidate total return is positive.
3. Candidate CAGR is no more than 2 percentage points per year below buy-and-hold.
4. Candidate maximum drawdown is at most 80% of buy-and-hold maximum drawdown.
5. Candidate Sharpe is at least that of buy-and-hold and of the fixed half-equity comparator.
6. At least five completed trend round trips exist in each evaluated segment. This is a minimum diagnostic floor, not proof of statistical independence or skill.

If a comparator has zero drawdown, volatility is zero, or the trade/sample floor is not met, the verdict is **CONDITIONAL / insufficient evidence**, not PASS. A hard accounting/data error is **BLOCKED**. A substantive failure of the economic thresholds is **REJECT** for this version; retain the result. Meeting all thresholds permits **review for prospective paper testing**, never automatic activation. No parameter adjustments are allowed merely to rescue a failed version.

Assess these gates within five trading days of completing each qualified segment. The replay deliberately outputs `promotion=NOT_ASSESSED`: qualification and a recorded reviewer decision are still required. A positive replay alone is not approval.

## Improvement register

Every experiment must retain: experiment/version ID, parent version, code commit, protocol digest, input digest/source vintage, economic rationale, change proposed before testing, parameters tried, data windows opened, all results including failures, costs, decision, reviewer and decision date. Normal bug fixes are distinguished from changes selected because of performance. If a fix changes outputs, preserve the earlier faulty result with a superseded reason and issue a corrected run; do not erase it.

Keep one incumbent version fixed. Evaluate a challenger on the same permitted data and costs, with a new experiment/version before opening new results. Reserve new unseen/forward data when a holdout has influenced a redesign. AI may explain results or propose changes, but may not silently edit the running policy. The first register entry is `M2-ETF-TREND-001`: no historical trials, synthetic arithmetic checks only, historical evidence pending.

## Integration sequence that preserves M2

1. **This change:** add the protocol, offline replay and focused tests. Reuse existing utilities and cost assumptions. Add no dependencies, database tables, scheduled jobs, broker integrations or subscriptions.
2. **Qualified history:** assemble the needed SPY history through an approved export/reuse of the current price route; extend bounded collection only if needed, keeping source metadata and request budgets. Review dividends and calendar. Keep licensed data and output files private.
3. **Historical acceptance:** run the frozen chronological tests and record ACT/HOLD/REJECT/CONDITIONAL research dispositions, with missing-data blocks distinguished from economic rejection.
4. **Paper-account integration:** after a qualified result, propose a versioned ETF instrument-scope extension and real position/fill/NAV accounting inside the existing paper components. Apply the actual approved position/sector/cash/stress limits. Do not use the research unit's 100% equity setting as an account target. An ETF requires fund identity, objective, fee and distribution verification; it must not be forced through a corporate-issuer identity exception.
5. **Prospective paper run:** use existing scheduling/publication infrastructure after acceptance. Verify missed runs, duplicate-order prevention, expiry, rejected orders, stale prices and accounting. At 30 days review reliability; at 90 days review early evidence. Continue evaluating across completed holding periods and market conditions. No elapsed-time rule enables real-money trading.

## How to run

From the repository root, the tests use only Python's standard library:

```sh
python -m unittest discover -s m2_validation/tests -p test_etf_trend_replay.py -v
```

For an approved private input file stored outside the repository:

```sh
python m2_validation/validation/etf_trend_replay.py \
  --input /private/research/spy_history.json \
  --output /private/research/etf_development_v1.json \
  --period development
```

The paths in this command are example operator locations, not files delivered or claimed to exist. Output uses exclusive creation and will not overwrite an earlier experiment. Never commit licensed market-data inputs or private historical results to this public repository.

The exact input keys are `schema_version` (`M2_ETF_INPUT_1`), `mode` (`FIXTURE` or `HISTORICAL_RESEARCH`), `instrument` (`ARCX:SPY`), `currency` (`USD`), `source` (`label`, `reference`, timezone-aware `retrieved_at`), `expected_sessions` (ordered ISO dates), and `rows`. Every row contains `session`, `close`, `dividend` and `split_factor`; numeric fields are decimal strings. The test fixture is an executable contract example and is conspicuously synthetic.

## Literature informing the design

- Robert Carver, [Systematic Trading](https://www.harriman-house.com/authors/robert-carver/systematic-trading/9780857195005): separate forecasts, sizing, diversification and costs.
- Meb Faber, [Relative Strength Strategies for Investing](https://mebfaber.com/wp-content/uploads/2018/12/SSRN-id1585517-Relative-Strength-Strategies-for-Investing.pdf): simple explicit trend/rotation hypotheses. Its historical assumptions are not adopted as evidence for this experiment.
- Robert Pardo, [The Evaluation and Optimization of Trading Strategies](https://onlinelibrary.wiley.com/doi/book/10.1002/9781119196969): specification and chronological evaluation.
- CFA Institute, [Portfolio Performance Evaluation](https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/portfolio-performance-evaluation): distinguish measurement, attribution and appraisal.
- Bailey, Borwein, Lopez de Prado and Zhu, [The Probability of Backtest Overfitting](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf): retain trial history and guard against selection bias.

These sources motivate the process; none certifies the chosen rule, thresholds, data or prospective profitability.
