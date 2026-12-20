"""Offline ETF research arithmetic; no collector, account writes or order API.

Inputs are explicitly unqualified unless reviewed outside this tool. Even a
positive replay cannot authorize a recommendation, paper fill or live order.
The total-return index follows the existing ex-date reinvestment convention;
its index units are not an executable ETF share/dividend-payment ledger.
"""
import argparse
import json
import math
import statistics
import sys
from collections import deque
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from engine import canonical, dec, digest, iso

PROTOCOL = ROOT / "validation" / "etf_trend_protocol_v1.json"
ZERO = Decimal(0)
ONE = Decimal(1)


def number(value):
    if not isinstance(value, str):
        raise ValueError("Numeric input fields require decimal strings")
    return dec(value)


def validate(data, protocol, start, end):
    keys = {"schema_version", "mode", "instrument", "currency", "source",
            "expected_sessions", "rows"}
    if not isinstance(data, dict) or set(data) != keys:
        raise ValueError("Unexpected input contract")
    if data["schema_version"] != "M2_ETF_INPUT_1":
        raise ValueError("Unsupported input version")
    if data["mode"] not in ("FIXTURE", "HISTORICAL_RESEARCH"):
        raise ValueError("Research or fixture input only")
    if data["instrument"] != protocol["instrument"] or data["currency"] != "USD":
        raise ValueError("Exact SPY/USD identity required")
    source = data["source"]
    if (not isinstance(source, dict) or set(source) != {"label", "reference", "retrieved_at"}
            or not source["label"] or not source["reference"]):
        raise ValueError("Source provenance required")
    captured = iso(source["retrieved_at"])
    begin, finish = date.fromisoformat(start), date.fromisoformat(end)
    if begin >= finish or finish > captured.date():
        raise ValueError("Invalid or future evaluation interval")
    rows = data["rows"]
    if not isinstance(rows, list) or not 201 <= len(rows) <= 30000:
        raise ValueError("Need bounded history and 200-session warm-up")
    days = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"session", "close", "dividend", "split_factor"}:
            raise ValueError("Explicit close, dividend and split fields required")
        day = date.fromisoformat(row["session"])
        if str(day) != row["session"] or day > captured.date():
            raise ValueError("Invalid session")
        if number(row["close"]) <= 0 or number(row["dividend"]) < 0:
            raise ValueError("Invalid price or dividend")
        if number(row["split_factor"]) != ONE:
            raise ValueError("Split requires a separately verified implementation")
        days.append(row["session"])
    if days != sorted(set(days)):
        raise ValueError("Sessions must be unique and strictly ordered")
    if data["expected_sessions"] != days:
        raise ValueError("Missing or extra session against supplied calendar manifest")
    if start not in days or end not in days or days.index(start) < 200:
        raise ValueError("Exact endpoints and 200 prior sessions required")
    # This checks internal completeness, not the manifest against an exchange.
    # Both the calendar and the values still require independent qualification.
    return days


def rebalance(cash, units, index, target, rate):
    equity = units * index
    nav = cash + equity
    gap = target * nav - equity
    if abs(gap) < Decimal("1e-24"):
        return cash, units, ZERO, ZERO
    fee = rate * abs(gap) / (ONE + rate * target if gap > 0 else ONE - rate * target)
    amount = target * (nav - fee) - equity
    new_cash, new_units = cash - amount - fee, units + amount / index
    if new_cash < Decimal("-1e-24") or new_units < Decimal("-1e-24"):
        raise ValueError("Research ledger would borrow or short")
    return max(ZERO, new_cash), max(ZERO, new_units), fee, abs(amount) / nav


def metrics(path, trades, cycles, costs, turnover):
    values = [ONE] + [dec(row["nav"]) for row in path]
    returns = [float(b / a - ONE) for a, b in zip(values, values[1:])]
    peak, drawdown, underwater, longest = ONE, ZERO, 0, 0
    for value in values[1:]:
        peak = max(peak, value)
        drawdown = max(drawdown, ONE - value / peak)
        underwater = underwater + 1 if value < peak else 0
        longest = max(longest, underwater)
    elapsed = (date.fromisoformat(path[-1]["session"]) - date.fromisoformat(path[0]["session"])).days
    vol = statistics.stdev(returns) if len(returns) > 1 else 0
    enough = len(returns) >= 252 and elapsed >= 365
    return {
        "total_return_percent": str((values[-1] - ONE) * 100),
        "cagr_percent": (100 * (float(values[-1]) ** (365.25 / elapsed) - 1)) if enough else None,
        "annualized_volatility_percent": vol * math.sqrt(252) * 100 if enough else None,
        "sharpe_vs_zero_cash": statistics.mean(returns) / vol * math.sqrt(252) if enough and vol else None,
        "max_drawdown_percent": str(drawdown * 100),
        "max_underwater_sessions": longest,
        "average_equity_exposure_percent": str(sum(dec(r["equity_weight"]) for r in path) / len(path) * 100),
        "one_way_turnover": str(turnover),
        "trade_count": len(trades),
        "completed_round_trips": cycles,
        "costs_paid_per_initial_unit": str(costs),
        "ending_nav_per_initial_unit": str(values[-1]),
        "ending_equity_weight": path[-1]["equity_weight"],
        "ending_position_marked_to_market": True,
        "terminal_liquidation_assumed": False,
    }


def replay(data, start, end):
    """Deterministic comparison with the frozen protocol and both cost cases."""
    protocol = json.loads(PROTOCOL.read_text())
    supported = {
        "schema_version": "M2_ETF_RESEARCH_1", "version": 1,
        "scope": "OFFLINE_RESEARCH_ONLY", "instrument": "ARCX:SPY", "currency": "USD",
        "cash_return_percent": "0", "lookback_sessions": 200, "minimum_prior_sessions": 200,
        "signal": "FORWARD_TOTAL_RETURN_INDEX_ABOVE_200_SESSION_SMA",
        "decision_frequency": "LAST_COMPLETED_SESSION_OF_EACH_MONTH",
        "execution": "FOLLOWING_SESSION_CLOSE", "equal_to_average": "CASH",
        "arms": ["BUY_HOLD", "FIXED_HALF_EQUITY", "TREND_FILTER"],
        "dividend_convention": "EX_DATE_CLOSE_REINVESTMENT_RESEARCH_INDEX",
        "splits": "REJECT_UNTIL_VERIFIED_SPLIT_SUPPORT_EXISTS",
        "paper_execution_authorized": False, "live_execution_authorized": False,
    }
    if any(protocol.get(key) != value for key, value in supported.items()):
        raise ValueError("Changed research mechanics require a new reviewed implementation")
    for key in ("cost_per_side_percent", "sensitivity_cost_per_side_percent"):
        if not ZERO < number(protocol[key]) < 100:
            raise ValueError("Invalid cost assumption")
    days = validate(data, protocol, start, end)
    lo, hi = days.index(start), days.index(end)
    rows = data["rows"][:hi + 1]
    with localcontext() as context:
        context.prec = 40
        index, rolling, total = ONE, deque(), ZERO
        indices, signals, reasons = [], {}, {}
        for i, row in enumerate(rows):
            if i:
                index *= (number(row["close"]) + number(row["dividend"])) / number(rows[i - 1]["close"])
            indices.append(index)
            rolling.append(index)
            total += index
            if len(rolling) > 200:
                total -= rolling.popleft()
            # Date-only calendar information schedules month-end reviews; a
            # later price or dividend is never read to form the current signal.
            is_month_end = i + 1 < len(days) and days[i][:7] != days[i + 1][:7]
            if len(rolling) == 200 and (i == lo - 1 or is_month_end):
                signals[i + 1] = ONE if index > total / 200 else ZERO
                reasons[i + 1] = row["session"]
        scenarios = {}
        for percent in (protocol["cost_per_side_percent"], protocol["sensitivity_cost_per_side_percent"]):
            rate, arms = dec(percent) / 100, {}
            for arm in protocol["arms"]:
                cash, units, costs, turnover = ONE, ZERO, ZERO, ZERO
                path, trades, cycles, was_in = [], [], 0, False
                for i in range(lo, hi + 1):
                    previous_target = None
                    if arm == "BUY_HOLD" and i == lo:
                        previous_target = ONE
                    elif arm == "FIXED_HALF_EQUITY" and (i == lo or i in signals):
                        previous_target = Decimal("0.5")
                    elif arm == "TREND_FILTER" and i in signals:
                        previous_target = signals[i]
                    if previous_target is not None:
                        old_units = units
                        cash, units, fee, traded = rebalance(cash, units, indices[i], previous_target, rate)
                        if traded:
                            costs += fee
                            turnover += traded
                            trades.append({"signal_session": reasons.get(i, days[lo - 1]),
                                           "execution_session": days[i],
                                           "side": "BUY" if units > old_units else "SELL",
                                           "target_weight": str(previous_target),
                                           "cost_per_initial_unit": str(fee)})
                            if arm == "TREND_FILTER":
                                if was_in and previous_target == 0:
                                    cycles += 1
                                was_in = previous_target == 1
                    equity = units * indices[i]
                    nav = cash + equity
                    path.append({"session": days[i], "nav": str(nav),
                                 "equity_weight": str(equity / nav)})
                arms[arm] = {"metrics": metrics(path, trades, cycles, costs, turnover),
                             "trades": trades, "daily_nav": path}
            scenarios[percent] = arms
    report = {
        "schema_version": "M2_ETF_REPLAY_1", "experiment_id": protocol["experiment_id"],
        "protocol_id": digest(protocol), "input_id": digest(data),
        "input_mode": data["mode"], "source": data["source"],
        "evaluation_start": start, "evaluation_end": end,
        "status": "FIXTURE_ARITHMETIC_ONLY" if data["mode"] == "FIXTURE" else "UNQUALIFIED_HISTORICAL_RESEARCH",
        "qualification": "NOT_ESTABLISHED_BY_THIS_TOOL",
        "paper_execution_authorized": False, "live_execution_authorized": False,
        "decision_eligible": False, "promotion": "NOT_ASSESSED",
        "initial_nav": "1", "currency": "USD", "scenarios": scenarios,
        "limitations": ["Caller calendar and raw data need independent qualification",
                        "Ex-date total-return index is not an executable ETF share ledger",
                        "Zero cash interest; no tax, FX or software subscription deduction",
                        "Close execution is a simulation with explicit one-way costs",
                        "Fractional index units; no minimum commission or whole-share constraints",
                        "The research unit is not an existing account allocation"],
    }
    return {"id": digest(report), **report}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--period", choices=("development", "validation", "holdout", "recent_diagnostic"), default="development")
    parser.add_argument("--unlock-held-out", action="store_true")
    args = parser.parse_args()
    if args.period in ("holdout", "recent_diagnostic") and not args.unlock_held_out:
        parser.error("Record prior acceptance results before explicitly unlocking held-out history")
    if args.input.stat().st_size > 25_000_000:
        parser.error("Input exceeds the 25 MB local research limit")
    protocol = json.loads(PROTOCOL.read_text())
    report = replay(json.loads(args.input.read_text()), *protocol["periods"][args.period])
    # Never replace a previous experimental result or change source data.
    with args.output.open("x") as output:
        output.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(canonical({"id": report["id"], "status": report["status"],
                     "decision_eligible": False, "output": str(args.output)}))


if __name__ == "__main__":
    main()
