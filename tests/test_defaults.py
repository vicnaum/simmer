import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import actions
import defaults
import plan_value
from usage_ledger import Ledger

LOGIN = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max", "planTier": "max_20x"}


class DefaultsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = str(self.dir / "settings.json")

    def test_new_install_asks_for_permission(self):
        self.assertEqual(defaults.load(self.path)["new_session_permission"], "default")
        # Using sess later must not turn it into an old install.
        (self.dir / "state.json").write_text(json.dumps({"kept_seeded": 1}))
        self.assertEqual(defaults.load(self.path)["new_session_permission"], "default")

    def test_install_from_before_settings_keeps_skipping(self):
        (self.dir / "state.json").write_text(json.dumps({"kept_seeded": 1}))
        self.assertEqual(defaults.load(self.path)["new_session_permission"], "bypassPermissions")
        self.assertEqual(json.loads(Path(self.path).read_text())["new_session_permission"], "bypassPermissions")

    def test_unknown_permission_asks(self):
        Path(self.path).write_text(json.dumps({"new_session_permission": "yolo"}))
        self.assertEqual(defaults.load(self.path)["new_session_permission"], "default")


class PlanPriceTest(unittest.TestCase):
    def test_a_corrected_price_counts_at_once_and_can_be_taken_back(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(actions, "SESS", folder))
        path = os.path.join(folder, "plan-value-c.json")
        week = plan_value.week_price(LOGIN)
        with open(path, "w") as f:
            json.dump({"ratio": 40, "week": round(week, 2), "resets": time.time(), "ledger_version": plan_value.LEDGER_VERSION}, f)
        value = plan_value.PlanValue(Mock(), login=lambda: LOGIN, path=path, account="c")
        reported = plan_value.reported(LOGIN)[1]
        plan_value.choose_price("c", reported / 2)
        value.reprice()
        self.assertAlmostEqual(value.value["ratio"], 80, delta=0.1)
        self.assertAlmostEqual(value.value["week"], week / 2, delta=0.01)
        value.refresh()             # the next regular look keeps it
        self.assertAlmostEqual(value.value["ratio"], 80, delta=0.1)
        self.assertIsNone(plan_value.chosen_price("a"))
        plan_value.choose_price("c", None)
        value.reprice()
        self.assertAlmostEqual(value.value["ratio"], 40, delta=0.1)
        for wrong in (0, -5, "100", True, 10 ** 6):
            with self.assertRaises(ValueError):
                plan_value.choose_price("c", wrong)
        value.forget()
        self.assertIsNone(plan_value.PlanValue(Mock(), path=path, account="c").value)


class PlanValueTest(unittest.TestCase):
    period = {"used_pct": 100, "amount": 3174.5, "resets": 5}

    def value(self, login=LOGIN, period=period):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        ledger = Mock(read_finished_period=Mock(return_value=period))
        value = plan_value.PlanValue(ledger, login=lambda: login, path=os.path.join(folder, "plan.json"))
        with patch.object(actions.DIALOGS, "bump"):
            value.refresh()
        value.next = time.time() + 60
        return value.get()

    def test_pre_reconciliation_ratio_is_invalidated(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "plan.json"
        path.write_text(json.dumps({"ratio": 69, "week": 46, "resets": 5}))
        value = plan_value.PlanValue(Mock(), path=path)
        self.assertIsNone(value.value)

    def test_ratio_of_a_full_week(self):
        self.assertEqual(self.value(), {"ratio": 69.02, "week": 46.0})

    def test_second_account_is_measured_from_its_own_week(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        ledger = Mock(read_finished_period=Mock(return_value={**self.period, "amount": 1587.25}))
        value = plan_value.PlanValue(ledger, login=lambda: LOGIN, account="b")
        value.path = os.path.join(folder, "plan-b.json")
        with patch.object(actions.DIALOGS, "bump"):
            value.refresh()
        ledger.read_finished_period.assert_called_once_with("claude-b")
        self.assertEqual(value.value["ratio"], 34.51)

    def test_the_ledger_is_read_again_only_when_another_week_is_over(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        period = {**self.period, "resets": time.time() - 3600}
        ledger = Mock(read_finished_period=Mock(return_value=period))
        value = plan_value.PlanValue(ledger, login=lambda: LOGIN, path=os.path.join(folder, "plan.json"))
        with patch.object(actions.DIALOGS, "bump"):
            value.refresh()
            value.refresh()
            again = plan_value.PlanValue(ledger, login=lambda: LOGIN, path=value.path)      # Simmer restarted
            again.refresh()
            self.assertEqual((ledger.read_finished_period.call_count, again.value), (1, value.value))
            again.value["resets"] -= plan_value.WEEK_SECONDS
            again.refresh()
        self.assertEqual(ledger.read_finished_period.call_count, 2)

    def test_api_prices_without_a_measured_week_or_a_known_plan(self):
        self.assertIsNone(self.value(period=None))
        self.assertIsNone(self.value(period={**self.period, "used_pct": 5}))
        self.assertIsNone(self.value(login={**LOGIN, "planTier": "team_7x"}))
        self.assertIsNone(self.value(login={"loggedIn": True, "authMethod": "api_key"}))
        self.assertIsNone(self.value(login={"loggedIn": False}))

    def test_only_a_finished_week_counts(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with Ledger(root / "claude", root / "codex", root / "sess") as ledger:
            week = 7 * 86400
            for ts, used, resets in ((week - 10, 80, week), (week + 10, 3, 2 * week)):
                ledger.conn.execute("INSERT INTO meters VALUES ('claude','weekly','account',?,?,?)", (ts, used, resets))
            ledger.conn.commit()
            self.assertIsNone(ledger.read_finished_period("claude", now=week - 5))
            period = ledger.read_finished_period("claude", now=week + 20)
        self.assertEqual((period["used_pct"], period["resets"]), (80, week))

    def test_a_stray_reading_of_the_other_account_is_not_the_finished_week(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with Ledger(root / "claude", root / "codex", root / "sess") as ledger:
            week = 7 * 86400
            for ts, used, resets in ((week - 20, 98, week), (week - 10, 99, week), (week + 500, 66, week + 1000)):
                ledger.conn.execute("INSERT INTO meters VALUES ('claude','weekly','account',?,?,?)", (ts, used, resets))
            ledger.conn.commit()
            period = ledger.read_finished_period("claude", now=week + 2000)
        self.assertEqual((period["used_pct"], period["resets"]), (99, week))


class StatusLineTest(unittest.TestCase):
    sid = "7" * 8 + "-7777-7777-7777-777777777777"

    def run_line(self, home, data):
        script = Path(__file__).resolve().parent.parent / "server" / "hooks" / "status_line.py"
        return subprocess.run([sys.executable, str(script)], input=data, capture_output=True, text=True, timeout=20,
                              env={"HOME": str(home), "PATH": "/usr/bin:/bin"})

    def test_saves_the_numbers_and_keeps_the_users_own_line(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data = json.dumps({"session_id": self.sid, "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
                           "context_window": {"total_input_tokens": 5, "context_window_size": 10}, "effort": None,
                           "rate_limits": {"seven_day": {"used_percentage": 21}}})
        self.assertEqual(self.run_line(home, data).stdout, "")
        saved = json.loads((home / ".claude/sess/status" / f"{self.sid}.json").read_text())
        self.assertEqual((saved["used"], saved["size"], saved["model_id"], saved["rate_limits"]["seven_day"]),
                         (5, 10, "claude-opus-5-5", {"used_percentage": 21}))
        (home / ".claude/settings.json").write_text(json.dumps(
            {"statusLine": {"type": "command", "command": "grep -c session_id | sed 's/^/mine /'"}}))
        self.assertEqual(self.run_line(home, data).stdout, "mine 1\n")

    def test_bad_input_is_ignored(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        result = self.run_line(home, "not json")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
