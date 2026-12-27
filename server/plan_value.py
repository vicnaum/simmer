"""What usage costs this user: the price of their Claude plan against the API price of one full week of use,
measured for each Claude account on its own (a second account can have another plan).

Until a full weekly limit period has been measured, and for logins or plans without a known price, there is no
value and Simmer shows API prices."""
import json
import os
import subprocess
import threading
import time

import actions
import claude_profiles

PATH = os.path.join(actions.SESS, "plan-value.json")
MONTHLY = {"pro": 20, "max_5x": 100, "max_20x": 200}   # US dollars, by planTier (or subscriptionType for Pro)
LEDGER_VERSION = 2       # Receipt-corrected usage. Discard older saved ratios.
MIN_USED = 20           # below this, whole-percent meter steps make the ratio too rough
LOGIN_TTL = 86400
RETRY = 300             # after a failure, e.g. while the first usage scan still holds the ledger


def week_price(auth):
    if not isinstance(auth, dict) or not auth.get("loggedIn") or auth.get("authMethod") != "claude.ai":
        return None
    price = MONTHLY.get(auth.get("planTier") or auth.get("subscriptionType"))
    return price * 12 * 7 / 365.25 if price else None


WEEK_SECONDS = 7 * 86400


def read_login(account="a"):
    profile = claude_profiles.get(account)
    r = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True, timeout=30,
                       env=profile.env(launching=False))
    return json.loads(r.stdout)


def measure(period, week):
    """period: the last finished week from Ledger.read_finished_period"""
    if not period or not week or period["used_pct"] < MIN_USED or not period["amount"]:
        return None
    return {"ratio": round(period["amount"] / (period["used_pct"] / 100 * week), 2), "week": round(week, 2),
            "resets": period["resets"], "ledger_version": LEDGER_VERSION}


class PlanValue:
    def __init__(self, ledger, login=read_login, path=None, account="a"):
        self.ledger, self.account = ledger, account
        self.login = (lambda: read_login(account)) if login is read_login else login
        self.path = path or (PATH if account == "a" else os.path.join(actions.SESS, f"plan-value-{account}.json"))
        self.provider = "claude" if account == "a" else f"claude-{account}"
        self.lock = threading.Lock()
        self.next = 0
        try:
            with open(self.path) as f:
                saved = json.load(f)
            valid = saved.get("ledger_version") == LEDGER_VERSION and {"ratio", "week", "resets"} <= saved.keys()
            self.value = saved if valid else None
        except (OSError, ValueError, AttributeError):
            self.value = None

    def get(self):
        with self.lock:
            if time.time() >= self.next:
                self.next = time.time() + RETRY
                threading.Thread(target=self.refresh, daemon=True, name="plan-value").start()
            return self.value and {k: self.value[k] for k in ("ratio", "week")}

    def refresh(self):
        try:
            week = week_price(self.login())
            # A plan without a price has no value. A finished week that can't be measured keeps the last one.
            # Measuring reads the whole ledger. Until another week is over there is nothing new to measure.
            known = self.value
            if week and known and known["week"] == round(week, 2) and time.time() < known["resets"] + WEEK_SECONDS:
                value = known
            else:
                value = measure(self.ledger.read_finished_period(self.provider), week) if week else None
        except Exception as e:      # no Claude, no ledger yet, unreadable answer: keep what is known
            print(f"plan value ({self.account}) not refreshed: {e}", flush=True)
            return
        with self.lock:
            if week and value is None:
                value = self.value if self.value and self.value["week"] == round(week, 2) else None
            changed, self.value = value != self.value, value
            self.next = time.time() + (LOGIN_TTL / 4)
        if changed:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            actions.atomic_json(self.path, value or {})
            actions.DIALOGS.bump()
