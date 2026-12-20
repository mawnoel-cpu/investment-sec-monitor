"""Offline arithmetic and isolation checks; fixtures are not market evidence."""
import ast
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine import digest
from validation.etf_trend_replay import PROTOCOL, rebalance, replay


def fixture(count=600):
    rows, day = [], date(2006, 1, 3)
    while len(rows) < count:
        if day.weekday() < 5:
            rows.append({"session": str(day), "close": "100", "dividend": "0", "split_factor": "1"})
        day += timedelta(days=1)
    return {"schema_version": "M2_ETF_INPUT_1", "mode": "FIXTURE",
            "instrument": "ARCX:SPY", "currency": "USD",
            "source": {"label": "SYNTHETIC: weekdays are not a qualified exchange calendar",
                       "reference": "unit-test fixture", "retrieved_at": "2026-12-20T12:00:00+00:00"},
            "expected_sessions": [r["session"] for r in rows], "rows": rows}


def result(data, start=220, end=500):
    return replay(data, data["rows"][start]["session"], data["rows"][end]["session"])


class ReplayTests(unittest.TestCase):
    def test_flat_history_goes_to_cash_on_equality(self):
        out = result(fixture())
        trend = out["scenarios"]["0.10"]["TREND_FILTER"]
        self.assertEqual(trend["trades"], [])
        self.assertEqual(Decimal(trend["metrics"]["ending_nav_per_initial_unit"]), 1)
        self.assertEqual(trend["metrics"]["max_drawdown_percent"], "0")

    def test_signal_cannot_capture_next_close_gap(self):
        data = fixture()
        data["rows"][219]["close"] = "110"
        data["rows"][220]["close"] = "220"
        for row in data["rows"][221:]:
            row["close"] = "242"
        out = result(data, end=400)
        for arm in ("TREND_FILTER", "BUY_HOLD"):
            record = out["scenarios"]["0.10"][arm]
            expected = Decimal(242) / 220 / Decimal("1.001")
            self.assertLess(abs(Decimal(record["metrics"]["ending_nav_per_initial_unit"]) - expected), Decimal("1e-25"))
            self.assertEqual(len(record["trades"]), 1)
            self.assertEqual(record["trades"][0]["signal_session"], data["rows"][219]["session"])
            self.assertEqual(record["trades"][0]["execution_session"], data["rows"][220]["session"])

    def test_dividend_is_included_once(self):
        data = fixture()
        for row in data["rows"][250:]:
            row["close"] = "90"
        data["rows"][250]["dividend"] = "10"
        out = result(data)
        buy_hold = out["scenarios"]["0.10"]["BUY_HOLD"]
        expected = Decimal(1) / Decimal("1.001")
        self.assertLess(abs(Decimal(buy_hold["metrics"]["ending_nav_per_initial_unit"]) - expected), Decimal("1e-25"))

    def test_future_prices_do_not_change_earlier_nav(self):
        first = fixture()
        for i, row in enumerate(first["rows"]):
            row["close"] = str(100 + i)
        second = copy.deepcopy(first)
        for row in second["rows"][480:]:
            row["close"] = "10000"
        a, b = result(first), result(second)
        for cost in a["scenarios"]:
            for arm in a["scenarios"][cost]:
                self.assertEqual(a["scenarios"][cost][arm]["daily_nav"][:260], b["scenarios"][cost][arm]["daily_nav"][:260])

    def test_monthly_exit_is_delayed_and_marks_losses(self):
        data = fixture()
        for i, row in enumerate(data["rows"]):
            row["close"] = str(100 + i) if i < 300 else "50"
        out = result(data)
        trend = out["scenarios"]["0.10"]["TREND_FILTER"]
        sells = [r for r in trend["trades"] if r["side"] == "SELL"]
        self.assertEqual(len(sells), 1)
        self.assertGreater(Decimal(trend["metrics"]["max_drawdown_percent"]), 50)
        self.assertEqual(trend["metrics"]["completed_round_trips"], 1)
        position = data["expected_sessions"].index(sells[0]["signal_session"])
        self.assertEqual(sells[0]["execution_session"], data["expected_sessions"][position + 1])
        self.assertNotEqual(sells[0]["signal_session"][:7], sells[0]["execution_session"][:7])

    def test_cost_sensitivity_and_ending_open_position(self):
        data = fixture()
        for i, row in enumerate(data["rows"]):
            row["close"] = str(100 + i)
        out = result(data)
        base = out["scenarios"]["0.10"]["TREND_FILTER"]["metrics"]
        stressed = out["scenarios"]["0.25"]["TREND_FILTER"]["metrics"]
        self.assertLess(Decimal(stressed["ending_nav_per_initial_unit"]), Decimal(base["ending_nav_per_initial_unit"]))
        self.assertEqual(base["completed_round_trips"], 0)
        self.assertEqual(Decimal(base["ending_equity_weight"]), 1)
        self.assertFalse(base["terminal_liquidation_assumed"])

    def test_half_equity_rebalance_solves_cost_without_borrowing(self):
        cash, units, fee, turn = rebalance(Decimal(1), Decimal(0), Decimal(100), Decimal("0.5"), Decimal("0.001"))
        self.assertLess(abs(fee - Decimal("0.0005") / Decimal("1.0005")), Decimal("1e-25"))
        self.assertEqual(cash, units * 100)
        self.assertLess(abs(cash + units * 100 + fee - 1), Decimal("1e-25"))
        cash, units, fee, turn = rebalance(cash, units, Decimal(120), Decimal("0.5"), Decimal("0.001"))
        self.assertLess(abs(cash - units * 120), Decimal("1e-25"))
        self.assertGreaterEqual(cash, 0)
        self.assertGreaterEqual(units, 0)

    def test_bad_inputs_fail(self):
        changes = [lambda x: x["rows"].pop(240),
                   lambda x: x["rows"][240].update(close="NaN"),
                   lambda x: x["rows"][240].update(close="-1"),
                   lambda x: x["rows"][240].update(dividend="-1"),
                   lambda x: x["rows"][240].update(split_factor="2"),
                   lambda x: x.update(currency="CAD"),
                   lambda x: x.update(mode="SOURCE"),
                   lambda x: x.update(execution_authorized=True),
                   lambda x: x["rows"][240].update(close=100)]
        for change in changes:
            with self.subTest(change=changes.index(change)):
                data = fixture()
                change(data)
                with self.assertRaises(ValueError):
                    result(data)

    def test_missing_warmup_and_endpoint_fail(self):
        data = fixture()
        with self.assertRaises(ValueError):
            result(data, start=199)
        with self.assertRaises(ValueError):
            replay(data, "2006-01-01", data["rows"][500]["session"])

    def test_repeat_is_identical_and_input_unchanged(self):
        data = fixture()
        original = copy.deepcopy(data)
        a, b = result(data), result(data)
        self.assertEqual(a, b)
        self.assertEqual(data, original)
        self.assertEqual(a["id"], digest({k: v for k, v in a.items() if k != "id"}))

    def test_history_cannot_claim_qualification_or_execution(self):
        data = fixture()
        data["mode"] = "HISTORICAL_RESEARCH"
        out = result(data)
        self.assertEqual(out["status"], "UNQUALIFIED_HISTORICAL_RESEARCH")
        self.assertEqual(out["promotion"], "NOT_ASSESSED")
        for flag in ("decision_eligible", "paper_execution_authorized", "live_execution_authorized"):
            self.assertFalse(out[flag])

    def test_existing_cost_policy_matches_protocol(self):
        tree = ast.parse((ROOT / "decision_policy.py").read_text())
        rules = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "RULES" for t in n.targets))
        protocol = json.loads(PROTOCOL.read_text())
        for key in ("cost_per_side_percent", "sensitivity_cost_per_side_percent"):
            self.assertEqual(protocol[key], rules[key])

    def test_short_sample_does_not_annualize(self):
        metrics = result(fixture(), end=240)["scenarios"]["0.10"]["BUY_HOLD"]["metrics"]
        self.assertIsNone(metrics["cagr_percent"])
        self.assertIsNone(metrics["sharpe_vs_zero_cash"])

    def test_cli_requires_deliberate_holdout_unlock(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "result.json"
            process = subprocess.run([sys.executable, str(ROOT / "validation" / "etf_trend_replay.py"),
                                      "--input", str(Path(temp) / "missing.json"), "--output", str(output),
                                      "--period", "holdout"], capture_output=True, text=True)
            self.assertNotEqual(process.returncode, 0)
            self.assertIn("unlocking held-out", process.stderr)
            self.assertFalse(output.exists())

    def test_changed_protocol_mechanics_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            protocol = json.loads(PROTOCOL.read_text())
            protocol["lookback_sessions"] = 50
            path = Path(temp) / "changed.json"
            path.write_text(json.dumps(protocol))
            with patch("validation.etf_trend_replay.PROTOCOL", path):
                with self.assertRaises(ValueError):
                    result(fixture())

    def test_cli_preserves_input_and_existing_result(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "fixture.json"
            output = Path(temp) / "result.json"
            source.write_text(json.dumps(fixture(2400)))
            before = source.read_bytes()
            command = [sys.executable, str(ROOT / "validation" / "etf_trend_replay.py"),
                       "--input", str(source), "--output", str(output)]
            first = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stderr)
            saved = output.read_bytes()
            self.assertEqual(json.loads(saved)["status"], "FIXTURE_ARITHMETIC_ONLY")
            second = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(second.returncode, 0)
            self.assertEqual(output.read_bytes(), saved)
            self.assertEqual(source.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
