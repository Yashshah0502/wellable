#!/usr/bin/env python3
"""
Wellable logger — logs Physical Activity and Nutrition entries on
https://app.wellable.co/dashboard with a visible, locally-run Playwright browser.

Commands (see README.md):
    python wellable.py login                       # first run: log in manually, session is saved
    python wellable.py status  [--days 90]         # what is already logged, per day
    python wellable.py daily   [--date YYYY-MM-DD] [--activity "Cricket 45"] [--dry-run]
    python wellable.py bulk    [--days 90 | --from YYYY-MM-DD --to YYYY-MM-DD] [--dry-run]   # default: backfill_from → today
    python wellable.py import-health ~/Downloads/export.zip [--days 90]
"""
from __future__ import annotations

import argparse
import csv
import difflib
import json
import logging
import random
import re
import sys
import time
import zipfile
from collections import Counter, defaultdict
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent
STATE_DIR = ROOT / "state"
LOG_DIR = ROOT / "logs"

# Options of the Wellable "Physical Activity" dropdown (select#activities), captured from the live UI.
ACTIVITY_TYPES = [
    "Archery", "Badminton", "Barre", "Baseball/Softball", "Basketball", "Bootcamp", "Boxing",
    "Breathwork", "Canoeing/Kayaking", "Climbing", "Cricket", "Cross Country Skiing",
    "CrossFit/Cross Training", "Cycling (Distance)", "Cycling (Time)", "Dancing", "Disc Golf",
    "Elliptical", "Fencing", "Field Hockey", "Fishing", "Football", "Golf", "Handcycling", "HIIT",
    "Hiking", "Hockey", "Horseback Riding", "Housework", "Hunting", "Jump Rope", "Kite Boarding",
    "Martial Arts", "Meditation/Mindfulness", "Other Movement", "Paddleboarding", "Pickleball",
    "Pilates", "Rowing", "Rugby", "Running (Distance)", "Running (Time)", "Sailing", "Scuba Diving",
    "Skateboarding", "Skating", "Skiing/Snowboarding", "Snorkeling", "Snowshoeing", "Soccer",
    "Spinning", "Squash", "Stretching/Mobility", "Surfing", "Swimming", "Table Tennis", "Tai Chi",
    "Tennis", "Volleyball", "Walking (Distance)", "Walking (Steps)", "Walking (Time)", "Water Polo",
    "Weight Lifting", "Windsurfing", "Yard Work", "Yoga", "Zumba",
]
# Activities Wellable logs by distance (km) or steps instead of minutes (mirrors ValidatActivityFields()).
DISTANCE_ACTIVITIES = {"Cycling (Distance)", "Hiking", "Handcycling", "Running (Distance)", "Walking (Distance)"}
STEPS_ACTIVITIES = {"Walking (Steps)"}
MAX_MINUTES = 300          # Wellable rejects > 300 min per entry; longer sessions are split
MAX_DESCRIPTION = 199      # Wellable rejects descriptions of 200+ characters
MEAL_TYPES = {"breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snack"}

# UI wiring, per section of the dashboard.
SECTIONS = {
    "activity": dict(tab=r"^\s*physical activity\s*$", container="#physical",
                     date="#schedule-email-physical", select="#activities", button="#submitLogActivity",
                     endpoint="AjaxAddLogActivity", ok_message="ActivityAdded"),
    "nutrition": dict(tab=r"^\s*nutrition\s*$", container="#nutrition",
                      date="#schedule-email-nutrition", select="#Nactivities", button="#submitNutrition",
                      endpoint="AjaxAddNutrition", ok_message="NutritionLogAdded"),
}

DEFAULT_CONFIG = {
    "dashboard_url": "https://app.wellable.co/dashboard",
    "browser_profile_dir": ".browser-profile",
    "browser_channel": "",
    "slow_mo_ms": 250,
    "typing_delay_ms": 15,
    "review_each_day": True,
    "use_routine": False,
    "max_activities_per_day": 1,
    "routine_seed": 1,
    "activity_routine": [],
    "timeout_ms": 20000,
    "login_timeout_sec": 300,
    "delay_between_entries_sec": 1.0,
    "bulk_days": 90,
    "backfill_from": "",
    "meals_per_day": ["breakfast", "lunch", "dinner", "snack"],
    "avoid_repeat_days": 7,
    "activities_csv": "activities.csv",
    "meals_file": "meals.json",
    "apple_health_map": {},
}

log = logging.getLogger("wellable")


class WellableError(Exception):
    """A problem worth reporting to the user without a traceback."""


class QuitRequested(Exception):
    pass


# --------------------------------------------------------------------------------------------
# Config, logging, small helpers
# --------------------------------------------------------------------------------------------

def load_config(path: Path) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            cfg.update({k: v for k, v in json.loads(path.read_text()).items() if not k.startswith("_")})
        except json.JSONDecodeError as e:
            raise WellableError(f"{path.name} is not valid JSON: {e}") from e
    else:
        log.warning("Config %s not found, using defaults", path)
    # Personal overrides that are not committed to git (e.g. {"max_activities_per_day": 2}).
    local = path.with_name(path.stem + ".local.json")
    if local.exists():
        try:
            cfg.update({k: v for k, v in json.loads(local.read_text()).items() if not k.startswith("_")})
        except json.JSONDecodeError as e:
            raise WellableError(f"{local.name} is not valid JSON: {e}") from e
    return cfg


def setup_logging(verbose: bool) -> Path:
    LOG_DIR.mkdir(exist_ok=True)
    logfile = LOG_DIR / f"run-{datetime.now():%Y%m%d-%H%M%S}.log"
    log.setLevel(logging.DEBUG)
    fh = logging.FileHandler(logfile, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.DEBUG if verbose else logging.INFO)
    ch.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(fh)
    log.addHandler(ch)
    return logfile


def norm(name: str) -> str:
    """'Cycling (Time)' -> 'cycling'; used to compare against names shown in the activity log."""
    return re.sub(r"\s*\(.*?\)\s*", " ", name or "").strip().lower()


def resolve(path_str: str) -> Path:
    p = Path(path_str).expanduser()
    return p if p.is_absolute() else ROOT / p


def ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        raise QuitRequested()


# --------------------------------------------------------------------------------------------
# Entries
# --------------------------------------------------------------------------------------------

@dataclass
class Entry:
    kind: str                    # "activity" | "nutrition"
    day: date
    name: str                    # Wellable activity type, or meal type ("Breakfast")
    minutes: int | None = None
    distance_km: float | None = None
    steps: int | None = None
    description: str = ""        # meal description (nutrition only)

    def key(self) -> tuple:
        return (self.kind, self.day.isoformat(), norm(self.name))

    def amount(self) -> str:
        if self.distance_km is not None:
            return f"{self.distance_km:g} km"
        if self.steps is not None:
            return f"{self.steps} steps"
        if self.minutes is not None:
            return f"{self.minutes} min"
        return ""

    def label(self) -> str:
        if self.kind == "activity":
            return f"Activity   {self.name} — {self.amount()}"
        return f"{self.name:<10} {self.description}"

    def to_json(self) -> dict:
        return {"kind": self.kind, "day": self.day.isoformat(), "name": self.name, "minutes": self.minutes,
                "distance_km": self.distance_km, "steps": self.steps, "description": self.description}


def canonical_activity(name: str) -> str:
    lookup = {a.lower(): a for a in ACTIVITY_TYPES}
    found = lookup.get(name.strip().lower())
    if found:
        return found
    close = difflib.get_close_matches(name.strip(), ACTIVITY_TYPES, n=3, cutoff=0.5)
    hint = f" Did you mean: {', '.join(close)}?" if close else " See ACTIVITY_TYPES in README."
    raise ValueError(f"unknown activity '{name}'.{hint}")


def make_activity(day: date, name: str, minutes=None, distance_km=None, steps=None) -> list[Entry]:
    """Validate one recorded activity against Wellable's rules; returns 1+ entries (long sessions split)."""
    act = canonical_activity(name)
    if act in DISTANCE_ACTIVITIES:
        if distance_km in (None, ""):
            raise ValueError(f"{act} is logged by distance on Wellable — fill distance_km")
        d = round(float(distance_km), 2)
        if not 0 < d < 1000:
            raise ValueError(f"distance {d} km out of range (0–999.99)")
        return [Entry("activity", day, act, distance_km=d)]
    if act in STEPS_ACTIVITIES:
        if steps in (None, ""):
            raise ValueError(f"{act} is logged by steps — fill steps")
        s = int(float(steps))
        if not 0 < s <= 99999:
            raise ValueError(f"steps {s} out of range (1–99999)")
        return [Entry("activity", day, act, steps=s)]
    if minutes in (None, ""):
        raise ValueError(f"{act} is logged by time — fill minutes")
    total = int(round(float(minutes)))
    if total <= 0:
        raise ValueError("minutes must be positive")
    chunks = []
    while total > 0:
        chunks.append(Entry("activity", day, act, minutes=min(total, MAX_MINUTES)))
        total -= MAX_MINUTES
    return chunks


SPEC_RE = re.compile(
    r"^\s*(?P<name>.+?)\s*[=:]?\s*(?P<num>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>km|kms|kilometers?|mi|miles?|steps?|mins?|minutes?|m|h|hrs?|hours?)?\s*$", re.I)


def parse_activity_spec(text: str, day: date) -> list[Entry]:
    """'Cricket 120', 'Tennis=45min', 'Hiking 9.6km', 'Walking (Steps) 8000 steps', 'Yoga 1h'."""
    m = SPEC_RE.match(text)
    if not m:
        raise ValueError(f"can't read '{text}'. Use e.g. 'Cricket 45' or 'Hiking 9.6km'")
    act = canonical_activity(m["name"])
    num, unit = float(m["num"]), (m["unit"] or "").lower()
    if unit.startswith(("km", "kilo")):
        return make_activity(day, act, distance_km=num)
    if unit in ("mi", "mile", "miles"):
        return make_activity(day, act, distance_km=num * 1.60934)
    if unit.startswith("step"):
        return make_activity(day, act, steps=num)
    if unit.startswith("h"):
        return make_activity(day, act, minutes=num * 60)
    if not unit and act in DISTANCE_ACTIVITIES:
        return make_activity(day, act, distance_km=num)
    if not unit and act in STEPS_ACTIVITIES:
        return make_activity(day, act, steps=num)
    return make_activity(day, act, minutes=num)


def load_activity_csv(path: Path, start: date, end: date) -> dict[date, list[Entry]]:
    """activities.csv: date,activity,minutes,distance_km,steps,note  ('#' lines are comments)."""
    out: dict[date, list[Entry]] = defaultdict(list)
    if not path.exists():
        log.warning("No %s found — only meals will be planned.", path.name)
        return out
    lines = [(n, l) for n, l in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if l.strip() and not l.lstrip().startswith("#")]
    if not lines:
        return out
    reader = csv.DictReader([l for _, l in lines])
    errors = []
    for (lineno, _), row in zip(lines[1:], reader):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        try:
            day = date.fromisoformat(row.get("date", ""))
        except ValueError:
            errors.append(f"line {lineno}: bad date '{row.get('date')}' (use YYYY-MM-DD)")
            continue
        if not start <= day <= end:
            continue
        try:
            out[day].extend(make_activity(day, row.get("activity", ""), row.get("minutes"),
                                          row.get("distance_km"), row.get("steps")))
        except ValueError as e:
            errors.append(f"line {lineno}: {e}")
    if errors:
        raise WellableError(f"{path.name} has problems:\n  " + "\n  ".join(errors))
    return out


WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def routine_activities(routine: list[dict], days: list[date], max_per_day: int, seed) -> dict[date, list[Entry]]:
    """Spread routine activities over days, e.g. {"activity": "Weight Lifting", "minutes": 60, "per_week": 4}.

    For every week (per_week) or month (per_month) that `days` touches, exactly N eligible days are drawn with
    a random generator seeded by activity + period, so the result is the same on every run (the dry-run
    preview matches what gets submitted) and does not depend on the requested date range.
    """
    wanted = set(days)
    if not wanted or not routine:
        return {}
    first = min(days) - timedelta(days=31)
    last = max(days) + timedelta(days=31)
    all_days = date_range(first, last)
    load = Counter()
    out: dict[date, list[Entry]] = defaultdict(list)
    for item in routine:
        act = canonical_activity(item["activity"])
        allowed = {WEEKDAYS.index(d.strip().lower()[:3]) for d in item.get("days", WEEKDAYS)}
        if "per_week" in item:
            n, period_of = int(item["per_week"]), (lambda d: tuple(d.isocalendar())[:2])
        elif "per_month" in item:
            n, period_of = int(item["per_month"]), (lambda d: (d.year, d.month))
        else:
            raise WellableError(f"activity_routine '{act}': set per_week or per_month")
        periods = defaultdict(list)
        for d in all_days:
            periods[period_of(d)].append(d)
        touched = {period_of(d) for d in wanted}
        for period in sorted(periods):
            if period not in touched:
                continue
            eligible = [d for d in periods[period] if d.weekday() in allowed and load[d] < max_per_day]
            rng = random.Random(f"{seed}|{act}|{period}")
            for d in sorted(rng.sample(eligible, min(n, len(eligible)))):
                load[d] += 1
                if d in wanted:
                    out[d].extend(make_activity(d, act, item.get("minutes"), item.get("distance_km"), item.get("steps")))
    return out


# --------------------------------------------------------------------------------------------
# Meal suggestions
# --------------------------------------------------------------------------------------------

class MealPicker:
    """Random meal suggestions that avoid repeating an option within `avoid_days` of its last use."""

    def __init__(self, meals_path: Path, history_path: Path, avoid_days: int):
        if not meals_path.exists():
            raise WellableError(f"Meal options file {meals_path} not found")
        try:
            raw = json.loads(meals_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise WellableError(f"{meals_path.name} is not valid JSON: {e}") from e
        # Each meal type draws from a pool: its own list, or a shared one via "@name" (e.g. "lunch": "@mains").
        self.options = {k.lower(): [o.strip() for o in v if o.strip()]
                        for k, v in raw.items() if not k.startswith("_") and isinstance(v, list)}
        self.pool_of = {k: k for k in self.options}
        for k, v in raw.items():
            if not k.startswith("_") and isinstance(v, str) and v.startswith("@"):
                if v[1:].lower() not in self.options:
                    raise WellableError(f"meals.json: '{k}' points to missing list '{v[1:]}'")
                self.pool_of[k.lower()] = v[1:].lower()
        self.history_path = history_path
        self.avoid_days = avoid_days
        self.history: dict[str, dict[str, list[str]]] = (
            json.loads(history_path.read_text()) if history_path.exists() else {})
        self.tentative: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))

    def _gap(self, pool: str, meal: str, day: date) -> int:
        used = self.history.get(pool, {}).get(meal, []) + self.tentative[pool][meal]
        return min((abs((day - date.fromisoformat(d)).days) for d in used), default=10 ** 6)

    def suggest(self, cat: str, day: date, exclude: set[str] = frozenset()) -> str:
        cat = self.pool_of.get(cat, cat)
        opts = self.options.get(cat) or []
        if not opts:
            raise WellableError(f"meals.json has no options for '{cat}'")
        pool = [o for o in opts if o not in exclude] or opts
        gaps = {o: self._gap(cat, o, day) for o in pool}
        fresh = [o for o in pool if gaps[o] > self.avoid_days]
        if not fresh:  # everything used recently: fall back to the least recently used
            best = max(gaps.values())
            fresh = [o for o in pool if gaps[o] == best]
        return random.choice(fresh)

    def note(self, cat: str, meal: str, day: date):
        """Remember a pick for this run so later days avoid it."""
        self.tentative[self.pool_of.get(cat, cat)][meal].append(day.isoformat())

    def commit(self, cat: str, meal: str, day: date):
        dates = self.history.setdefault(self.pool_of.get(cat, cat), {}).setdefault(meal, [])
        if day.isoformat() not in dates:
            dates.append(day.isoformat())
            dates.sort()
            del dates[:-30]

    def save(self):
        self.history_path.parent.mkdir(exist_ok=True)
        self.history_path.write_text(json.dumps(self.history, indent=1, sort_keys=True))


# --------------------------------------------------------------------------------------------
# Local ledger of submitted entries (second line of defence against duplicates)
# --------------------------------------------------------------------------------------------

class Ledger:
    def __init__(self, path: Path):
        self.path = path
        self.entries = []
        if path.exists():
            for line in path.read_text().splitlines():
                if line.strip():
                    self.entries.append(json.loads(line))

    def counts(self) -> Counter:
        return Counter((e["kind"], e["day"], norm(e["name"])) for e in self.entries)

    def add(self, entry: Entry, points):
        rec = entry.to_json() | {"points": points, "submitted_at": datetime.now().isoformat(timespec="seconds")}
        self.entries.append(rec)
        self.path.parent.mkdir(exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(rec) + "\n")


# --------------------------------------------------------------------------------------------
# Browser automation
# --------------------------------------------------------------------------------------------

FETCH_EXISTING_JS = """
async ({startMs, maxBatches}) => {
  const out = [], seen = new Set();
  let idx = 0;
  for (let b = 0; b < maxBatches; b++) {
    const r = await fetch(`/User/GetRecentActivitiesAPI?currentIndex=${idx}&_=${Date.now()}`,
                          {credentials: 'same-origin', headers: {'X-Requested-With': 'XMLHttpRequest'}});
    if (!r.ok) throw new Error('GetRecentActivitiesAPI returned HTTP ' + r.status);
    const text = await r.text();
    if (!text.trim()) return {items: out, complete: true};   // past the end of the log
    let batch;
    try { batch = JSON.parse(text); } catch (e) { throw new Error('activity log is not JSON (session expired?)'); }
    if (!Array.isArray(batch) || batch.length === 0) return {items: out, complete: true};
    for (const e of batch) {
      const id = e.ActivityApplication + '|' + e.RecordId;
      if (seen.has(id)) continue;
      seen.add(id);
      out.push({display: e.DisplayDate, ms: String(e.ActivityDate), app: e.ActivityApplication,
                group: e.ActivityGroup, desc: e.ActivityDesc, food: e.foodentery, detail: e.distance});
    }
    idx += batch.length;                       // currentIndex is an item offset, not a page number
    const last = parseInt(String(batch[batch.length - 1].ActivityDate).replace(/\\D/g, ''));
    if (last < startMs) return {items: out, complete: true};
  }
  return {items: out, complete: false};
}
"""


@dataclass
class Existing:
    kind: str
    day: date
    name: str
    detail: str
    source: str

    def key(self):
        return (self.kind, self.day.isoformat(), norm(self.name))

    def label(self):
        if self.kind == "nutrition":
            return f"{self.name}: {self.detail or '(no description)'}"
        return f"{self.name} ({self.detail})" + (f" via {self.source}" if self.source not in ("ActivityLog", "") else "")


def _parse_existing(raw: dict) -> Existing:
    try:
        day = datetime.strptime(raw["display"].strip(), "%b %d, %Y").date()
    except (ValueError, AttributeError, KeyError):
        ms = int(re.sub(r"\D", "", raw.get("ms") or "0"))
        day = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()
    is_meal = raw.get("app") == "NutritionLog" or raw.get("group") == "NL"
    return Existing("nutrition" if is_meal else "activity", day, raw.get("desc") or "",
                    (raw.get("food") if is_meal else raw.get("detail")) or "", raw.get("app") or "")


class Wellable:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.url = cfg["dashboard_url"]

    def __enter__(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise WellableError("Playwright is not installed. Run: pip install -r requirements.txt "
                                "&& python -m playwright install chromium")
        profile = resolve(self.cfg["browser_profile_dir"])
        profile.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        kwargs = dict(headless=False, slow_mo=self.cfg["slow_mo_ms"], viewport=None, args=["--start-maximized"])
        if self.cfg.get("browser_channel"):
            kwargs["channel"] = self.cfg["browser_channel"]
        try:
            self.ctx = self._pw.chromium.launch_persistent_context(str(profile), **kwargs)
        except Exception as e:
            self._pw.stop()
            if "Executable doesn't exist" in str(e):
                raise WellableError("Browser not installed. Run: python -m playwright install chromium")
            if "ProcessSingleton" in str(e) or "already in use" in str(e):
                raise WellableError("The browser profile is in use — close the other Wellable browser window first.")
            raise
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.set_default_timeout(self.cfg["timeout_ms"])
        return self

    def __exit__(self, *exc):
        try:
            self.ctx.close()
        finally:
            self._pw.stop()

    # -- session ---------------------------------------------------------------------------
    def _dashboard_ready(self, timeout_ms: int) -> bool:
        try:
            self.page.wait_for_function(
                "() => window.jQuery && jQuery('#activities').data('select2')"
                " && jQuery('#schedule-email-physical').data('DateTimePicker')"
                " && jQuery('#schedule-email-nutrition').data('DateTimePicker')",
                timeout=timeout_ms)
            return True
        except Exception:
            return False

    def open_dashboard(self):
        """Go to the dashboard; if the session is gone, wait for a manual login in the visible browser."""
        for _ in range(2):  # the first load after launch sometimes bounces through a redirect
            self.page.goto(self.url, wait_until="domcontentloaded")
            if self._dashboard_ready(self.cfg["timeout_ms"] // 2):
                return
            path = urlparse(self.page.url).path.lower()
            if path in ("", "/") or "login" in path or "signin" in path:
                break  # genuinely on the sign-in page
        log.warning("\n>>> Not logged in. Please log in to Wellable in the browser window "
                    "(waiting up to %ss)...", self.cfg["login_timeout_sec"])
        deadline = time.time() + self.cfg["login_timeout_sec"]
        while time.time() < deadline:
            self.page.wait_for_timeout(3000)
            path = urlparse(self.page.url).path.lower()
            if path not in ("", "/") and "login" not in path and "signin" not in path:
                self.page.goto(self.url, wait_until="domcontentloaded")
                if self._dashboard_ready(self.cfg["timeout_ms"]):
                    log.info("Logged in — session saved in %s", self.cfg["browser_profile_dir"])
                    return
        raise WellableError("Timed out waiting for login.")

    # -- reading ---------------------------------------------------------------------------
    def fetch_existing(self, since: date) -> list[Existing]:
        start_ms = int(datetime(since.year, since.month, since.day, tzinfo=timezone.utc).timestamp() * 1000)
        start_ms -= 2 * 86400 * 1000  # slack for timezone differences
        try:
            res = self.page.evaluate(FETCH_EXISTING_JS, {"startMs": start_ms, "maxBatches": 300})
        except Exception as e:
            raise WellableError(f"Could not read existing Wellable entries ({e}). "
                                "Refusing to continue so nothing gets logged twice.") from e
        if not res.get("complete"):
            raise WellableError("Activity log was cut off before reaching the start date; "
                                "refusing to continue so nothing gets logged twice. Try a shorter range.")
        items = [_parse_existing(r) for r in res["items"]]
        log.debug("Fetched %d existing entries back to %s", len(items), min((i.day for i in items), default=None))
        return [i for i in items if i.day >= since]

    # -- writing ---------------------------------------------------------------------------
    def submit(self, e: Entry):
        s = SECTIONS[e.kind]
        page = self.page
        self.open_dashboard()
        page.get_by_role("link", name=re.compile(s["tab"], re.I)).first.click()
        page.locator(s["container"]).wait_for(state="visible")

        self._pick_date(s["date"], e.day)
        self._pick_option(s["select"], e.name)

        if e.kind == "activity":
            field, value = (("#lbldistance", f"{e.distance_km:.2f}".rstrip("0").rstrip(".")) if e.distance_km is not None
                            else ("#lblsteps", str(e.steps)) if e.steps is not None
                            else ("#lblminute", str(e.minutes)))
        else:
            field, value = "#nDescription", e.description[:MAX_DESCRIPTION]
        box = page.locator(field)
        box.wait_for(state="visible")
        box.click()
        box.fill("")
        box.press_sequentially(value, delay=self.cfg.get("typing_delay_ms", 15))  # visibly typed
        if box.input_value() != value:
            raise WellableError(f"{field} shows '{box.input_value()}' instead of '{value}'")

        from playwright.sync_api import TimeoutError as PWTimeout
        try:
            with page.expect_response(lambda r: s["endpoint"] in r.url and r.request.method == "POST") as info:
                page.locator(s["button"]).click()
        except PWTimeout:
            modal = page.locator("#activityInputMessage")
            msg = page.locator("#inputMessage").inner_text() if modal.is_visible() else "no response from Wellable"
            raise WellableError(f"Wellable rejected the entry: {msg.strip()}")
        try:
            data = info.value.json()
        except Exception:
            raise WellableError(f"unexpected response (HTTP {info.value.status})")
        if not (data.get("ok") and data.get("message") == s["ok_message"]):
            if data.get("message") == "TimeOut":
                raise WellableError("Wellable session timed out — rerun to log in again")
            raise WellableError(f"Wellable did not confirm the entry: {data}")
        try:
            page.locator("#modal-add-activity-success").wait_for(state="visible", timeout=5000)
        except Exception:
            pass
        return data.get("value")

    def _picker_date(self, sel: str) -> str:
        return self.page.evaluate("(sel) => jQuery(sel).data('DateTimePicker').date().format('YYYY-MM-DD')", sel)

    def _pick_date(self, sel: str, day: date):
        """Open the calendar, step back month by month and click the day, like a person would."""
        page, iso = self.page, day.isoformat()
        if self._picker_date(sel) == iso:
            return
        try:
            page.locator(sel).click()
            widget = page.locator(".bootstrap-datetimepicker-widget:visible")
            widget.wait_for(state="visible", timeout=5000)
            target = day.strftime("%B %Y")
            for _ in range(36):
                title = widget.locator("th.picker-switch").first.inner_text().strip()
                if title == target:
                    break
                shown = datetime.strptime(title, "%B %Y").date()
                widget.locator("th.next" if shown < day.replace(day=1) else "th.prev").first.click()
            widget.locator(f'td.day:not(.old):not(.new)[data-day="{day:%m/%d/%Y}"]').click(timeout=5000)
        except Exception as ex:  # calendar markup changed: fall back to the widget's own API
            log.debug("calendar click failed (%s); setting date via picker API", ex)
            page.evaluate("([sel, iso]) => jQuery(sel).data('DateTimePicker').date(moment(iso, 'YYYY-MM-DD'))",
                          [sel, iso])
        got = self._picker_date(sel)
        if got != iso:
            raise WellableError(f"date picker would not accept {iso} (shows {got})")

    def _pick_option(self, sel: str, value: str):
        """Open the Select2 dropdown and click the option."""
        page = self.page
        exists = page.evaluate("([sel, v]) => [...document.querySelector(sel).options].some(o => o.value === v)",
                               [sel, value])
        if not exists:
            raise WellableError(f"'{value}' is not an option in the Wellable dropdown")
        try:
            page.locator(f"{sel} + .select2-container .select2-selection").click()
            option = page.locator(".select2-container--open .select2-results__option").filter(
                has_text=re.compile(rf"^\s*{re.escape(value)}\s*$"))
            option.first.scroll_into_view_if_needed()
            option.first.click(timeout=5000)
        except Exception as ex:
            log.debug("dropdown click failed (%s); selecting via Select2 API", ex)
            page.keyboard.press("Escape")
            page.evaluate("([sel, v]) => jQuery(sel).val(v).trigger('change')", [sel, value])
        if page.evaluate("(sel) => jQuery(sel).val()", sel) != value:
            raise WellableError(f"could not select '{value}'")

    def screenshot(self, tag: str) -> Path | None:
        try:
            path = LOG_DIR / f"error-{datetime.now():%Y%m%d-%H%M%S}-{tag}.png"
            self.page.screenshot(path=str(path), full_page=True)
            return path
        except Exception:
            return None


# --------------------------------------------------------------------------------------------
# Planning & review
# --------------------------------------------------------------------------------------------

def only_new(entries: list[Entry], already: Counter) -> list[Entry]:
    """Drop as many planned entries per (kind, day, name) as are already logged."""
    seen = Counter()
    keep = []
    for e in entries:
        seen[e.key()] += 1
        if seen[e.key()] <= already[e.key()]:
            log.debug("skip (already logged): %s %s", e.day, e.label())
        else:
            keep.append(e)
    return keep


def existing_counts(existing: list[Existing], ledger: Ledger) -> Counter:
    api = Counter(x.key() for x in existing)
    local = ledger.counts()
    return Counter({k: max(api[k], local[k]) for k in set(api) | set(local)})


REVIEW_HELP = """
  Enter / y   accept this day as shown         s      reshuffle all meals
  s2          reshuffle item 2                 e2     type what you actually ate for item 2
  d2          drop item 2                      a      add an activity (e.g. 'Cricket 45', 'Hiking 9.6km')
  skip        log nothing for this day         q      stop reviewing (nothing after this is logged)
"""


def review_day(day: date, items: list[Entry], already: list[str], picker: MealPicker) -> list[Entry]:
    items = list(items)
    shown: dict[int, set[str]] = defaultdict(set)
    for e in items:
        if e.kind == "nutrition":
            shown[id(e)].add(e.description)
    while True:
        print(f"\n━━━ {day:%a %b %d, %Y} ━━━")
        for line in already:
            print(f"   ✓ already on Wellable: {line}")
        for i, e in enumerate(items, 1):
            print(f"  [{i}] {e.label()}")
        if not items:
            print("   (nothing new to log)")
        cmd = ask("Correct? [Enter=yes, s/s#=shuffle, e#=edit, d#=drop, a=add activity, skip, q, ?] > ").strip()
        low = cmd.lower()
        if low in ("", "y", "yes"):
            return items
        if low == "skip":
            return []
        if low in ("q", "quit"):
            raise QuitRequested()
        if low in ("?", "h", "help"):
            print(REVIEW_HELP)
            continue
        if low == "a" or low.startswith("a "):
            spec = cmd[1:].strip() or ask("  Activity and amount (e.g. 'Cricket 45', 'Hiking 9.6km'): ").strip()
            if spec:
                try:
                    items[0:0] = parse_activity_spec(spec, day)
                except ValueError as ex:
                    print(f"  ! {ex}")
            continue
        m = re.fullmatch(r"([sed])\s*(\d*)", low)
        if not m:
            print("  ? unknown command —", REVIEW_HELP)
            continue
        op, num = m[1], m[2]
        if op == "s" and not num:
            targets = [e for e in items if e.kind == "nutrition"]
        else:
            if not num or not 1 <= int(num) <= len(items):
                print("  ! give an item number, e.g. s2 / e2 / d2")
                continue
            targets = [items[int(num) - 1]]
        for t in targets:
            if op == "d":
                items.remove(t)
            elif t.kind != "nutrition":
                print("  ! only meals can be shuffled/edited — drop the activity (d#) and re-add it (a)")
            elif op == "s":
                t.description = picker.suggest(t.name.lower(), day, exclude=shown[id(t)] | {t.description})
                shown[id(t)].add(t.description)
            else:
                text = ask(f"  What did you have for {t.name.lower()}? ").strip()
                if text:
                    t.description = text[:MAX_DESCRIPTION]


def date_range(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def plan_days(days, activities, existing, counts, cfg, picker, interactive) -> list[Entry]:
    by_day = defaultdict(list)
    for x in existing:
        by_day[x.day].append(x)
    for x in existing:  # treat meals already logged that match an option as "recently used"
        if x.kind == "nutrition" and x.detail:
            for cat, opts in picker.options.items():
                if x.detail.strip().lower() in (o.lower() for o in opts):
                    picker.note(cat, next(o for o in opts if o.lower() == x.detail.strip().lower()), x.day)

    routine = {}
    if cfg.get("use_routine") and cfg.get("activity_routine"):
        routine = routine_activities(cfg["activity_routine"], days, cfg.get("max_activities_per_day", 2),
                                     cfg.get("routine_seed", 1))

    plan = []
    for day in days:
        manual_logged = any(x.kind == "activity" and x.source == "ActivityLog" for x in by_day.get(day, []))
        if day in activities:            # your own records (activities.csv / --activity) win
            acts = activities[day]
        elif manual_logged:              # you already logged that day's workouts yourself
            acts = []
        else:
            acts = routine.get(day, [])
        acts = only_new(acts, counts)
        meals = []
        same_day = set()
        for cat in cfg["meals_per_day"]:
            cat = cat.lower()
            if cat not in MEAL_TYPES:
                raise WellableError(f"config meals_per_day: unknown meal '{cat}'")
            e = Entry("nutrition", day, MEAL_TYPES[cat])
            if not only_new([e], counts):
                continue
            e.description = picker.suggest(cat, day, exclude=same_day)
            same_day.add(e.description)
            if not interactive:  # interactive runs record only what the user accepts (below)
                picker.note(cat, e.description, day)
            meals.append(e)
        already = [x.label() for x in by_day.get(day, [])]
        if not acts and not meals and not interactive == "always":
            log.info("✓ %s — everything already logged", day)
            continue
        if interactive:
            chosen = review_day(day, acts + meals, already, picker)
            for e in chosen:  # keep rotation in sync with what was actually accepted
                if e.kind == "nutrition":
                    picker.note(e.name.lower(), e.description, day)
        else:
            chosen = acts + meals
        plan.extend(chosen)
    return plan


def print_plan(plan: list[Entry]):
    if not plan:
        log.info("\nNothing to log.")
        return
    log.info("\n%-12s %s", "DATE", "ENTRY")
    for e in plan:
        log.info("%-12s %s", e.day.isoformat(), e.label())
    n_act = sum(e.kind == "activity" for e in plan)
    log.info("\n%d entries (%d activities, %d meals) across %d day(s)",
             len(plan), n_act, len(plan) - n_act, len({e.day for e in plan}))


# --------------------------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------------------------

def cmd_login(cfg, args):
    with Wellable(cfg) as w:
        w.open_dashboard()
        log.info("Session is active and saved. You can close this now; future runs will reuse it.")


def cmd_status(cfg, args):
    end = date.today()
    start = end - timedelta(days=args.days)
    with Wellable(cfg) as w:
        w.open_dashboard()
        existing = w.fetch_existing(start)
    by_day = defaultdict(list)
    for x in existing:
        by_day[x.day].append(x)
    print(f"\n{'DATE':<12}{'B':>3}{'L':>3}{'D':>3}{'S':>3}   ACTIVITIES (manual)")
    for day in reversed(date_range(start, end)):
        meals = Counter(x.name.lower() for x in by_day[day] if x.kind == "nutrition")
        acts = [f"{x.name} ({x.detail})" for x in by_day[day] if x.kind == "activity" and x.source == "ActivityLog"]
        marks = "".join(f"{('✓' if meals[m] else '·'):>3}" for m in MEAL_TYPES)
        print(f"{day.isoformat():<12}{marks}   {', '.join(acts)}")
    missing = sum(1 for d in date_range(start, end) if not any(x.kind == "nutrition" for x in by_day[d]))
    print(f"\n{missing} of {len(date_range(start, end))} days have no meals logged.")


def cmd_log(cfg, args, mode: str):
    today = date.today()
    if mode == "daily":
        day = date.fromisoformat(args.date) if args.date else today
        days = [day]
    else:
        if args.date_from:
            start = date.fromisoformat(args.date_from)
        elif not args.days and cfg.get("backfill_from"):
            start = date.fromisoformat(cfg["backfill_from"])
        else:
            start = today - timedelta(days=args.days or cfg["bulk_days"])
        end = date.fromisoformat(args.date_to) if args.date_to else today
        if start > end:
            raise WellableError("--from is after --to")
        days = date_range(start, end)
    if days[-1] > today:
        raise WellableError("Wellable does not accept future dates")

    activities = dict(load_activity_csv(resolve(cfg["activities_csv"]), days[0], days[-1]))
    for spec in args.activity or []:
        try:
            activities.setdefault(days[-1], []).extend(parse_activity_spec(spec, days[-1]))
        except ValueError as e:
            raise WellableError(f"--activity: {e}")
    if args.no_routine:
        cfg["use_routine"] = False
    if not any(activities.values()) and not cfg.get("use_routine"):
        log.warning("No activities found in %s for %s → %s and the routine is off; only meals will be logged.",
                    cfg["activities_csv"], days[0], days[-1])

    picker = MealPicker(resolve(cfg["meals_file"]), STATE_DIR / "meal_history.json", cfg["avoid_repeat_days"])
    ledger = Ledger(STATE_DIR / "submitted.jsonl")
    log.info("%s mode: %s → %s%s", mode.capitalize(), days[0], days[-1], "  [DRY RUN]" if args.dry_run else "")

    browser = None if args.no_browser else Wellable(cfg)
    with browser or nullcontext():
        if browser:
            browser.open_dashboard()
            existing = browser.fetch_existing(days[0])
            log.info("Found %d existing Wellable entries in range.", len(existing))
        else:
            log.warning("--no-browser: NOT checking Wellable for existing entries (preview only).")
            existing = []
        counts = existing_counts(existing, ledger)

        review = cfg.get("review_each_day", True) and not args.yes
        interactive = (not args.dry_run) and review and ("always" if mode == "daily" else True)
        if interactive:
            print("\nReview each day. Only confirm meals you actually ate — edit (e#) anything that's off."
                  "\nType ? for help.")
        try:
            plan = plan_days(days, activities, existing, counts, cfg, picker, interactive)
        except QuitRequested:
            log.info("\nStopped reviewing — nothing was submitted.")
            return 1
        print_plan(plan)

        if args.dry_run or not browser:
            log.info("Dry run: nothing was submitted.")
            return 0
        if not plan:
            return 0
        if not args.yes and ask(f"\nSubmit these {len(plan)} entries to Wellable? [y/N] ").strip().lower() not in ("y", "yes"):
            log.info("Cancelled — nothing was submitted.")
            return 1

        STATE_DIR.mkdir(exist_ok=True)
        (STATE_DIR / "last_plan.json").write_text(json.dumps([e.to_json() for e in plan], indent=1))
        # Re-check right before submitting: the review may have taken a while.
        plan = only_new(plan, existing_counts(browser.fetch_existing(days[0]), ledger))

        ok = failed = streak = 0
        for i, e in enumerate(plan, 1):
            log.info("[%d/%d] %s  %s", i, len(plan), e.day, e.label())
            try:
                points = browser.submit(e)
                ledger.add(e, points)
                if e.kind == "nutrition":
                    picker.commit(e.name.lower(), e.description, e.day)
                    picker.save()
                ok, streak = ok + 1, 0
                log.info("      ✓ added (%s points)", points if points not in (None, "") else 0)
            except Exception as ex:  # keep going; one bad entry shouldn't kill a bulk run
                failed, streak = failed + 1, streak + 1
                shot = browser.screenshot(e.kind)
                log.error("      ✗ failed: %s%s", ex, f"  (screenshot: {shot})" if shot else "")
                log.debug("traceback", exc_info=True)
                if streak >= 3:
                    log.error("3 failures in a row — stopping. Fix the issue and rerun; logged entries won't repeat.")
                    break
            time.sleep(cfg["delay_between_entries_sec"])
        log.info("\nDone: %d added, %d failed, %d not attempted.", ok, failed, len(plan) - ok - failed)
        return 0 if failed == 0 else 2


def cmd_import_health(cfg, args):
    """Turn Apple Health workouts (export.zip / export.xml) into activities.csv rows."""
    src = Path(args.export).expanduser()
    if not src.exists():
        raise WellableError(f"{src} not found")
    mapping = cfg.get("apple_health_map") or {}
    since = date.today() - timedelta(days=args.days or cfg["bulk_days"])
    out_path = resolve(cfg["activities_csv"])

    def to_km(value, unit):
        v, u = float(value), (unit or "km").lower()
        return v * {"km": 1, "mi": 1.60934, "m": 0.001, "ft": 0.0003048, "yd": 0.0009144}.get(u, 1)

    if zipfile.is_zipfile(src):
        z = zipfile.ZipFile(src)
        name = next((n for n in z.namelist() if n.endswith("/export.xml") or n == "export.xml"), None)
        if not name:
            raise WellableError("export.xml not found inside the zip")
        fh = z.open(name)
    else:
        fh = src.open("rb")

    rows, unmapped, missing_distance = [], Counter(), 0
    depth = 0
    with fh:
        context = ET.iterparse(fh, events=("start", "end"))
        _, root = next(context)
        for event, el in context:
            if event == "start":
                depth += 1
                continue
            depth -= 1
            if depth != 0:
                continue
            if el.tag == "Workout":
                day = date.fromisoformat((el.get("startDate") or "")[:10])
                if day >= since:
                    hk = (el.get("workoutActivityType") or "").replace("HKWorkoutActivityType", "")
                    act = mapping.get(hk)
                    if not act:
                        unmapped[hk] += 1
                    else:
                        dur, unit = float(el.get("duration") or 0), el.get("durationUnit") or "min"
                        minutes = round(dur * {"min": 1, "s": 1 / 60, "hr": 60, "h": 60}.get(unit, 1))
                        km = None
                        if el.get("totalDistance"):
                            km = to_km(el.get("totalDistance"), el.get("totalDistanceUnit"))
                        for st in el.iter("WorkoutStatistics"):
                            if "Distance" in (st.get("type") or "") and st.get("sum"):
                                km = to_km(st.get("sum"), st.get("unit"))
                        if act in DISTANCE_ACTIVITIES and not km:
                            missing_distance += 1
                        rows.append({"date": day.isoformat(), "activity": act, "minutes": minutes,
                                     "distance_km": f"{km:.2f}" if km else "", "steps": "",
                                     "note": f"Apple Health {hk}"})
            root.clear()

    existing_rows = set()
    if out_path.exists():
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                existing_rows.add(",".join(line.split(",")[:5]))
    new = [r for r in sorted(rows, key=lambda r: r["date"])
           if ",".join(str(r[k]) for k in ("date", "activity", "minutes", "distance_km", "steps")) not in existing_rows]
    write_header = not out_path.exists() or not any(
        l.strip() and not l.startswith("#") for l in out_path.read_text(encoding="utf-8").splitlines())
    with out_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["date", "activity", "minutes", "distance_km", "steps", "note"])
        if write_header:
            w.writeheader()
        w.writerows(new)
    log.info("Imported %d workout(s) since %s into %s (%d already there).",
             len(new), since, out_path.name, len(rows) - len(new))
    if unmapped:
        log.warning("Skipped unmapped Apple Health types (add them to apple_health_map in config.json): %s",
                    ", ".join(f"{k} ×{v}" for k, v in unmapped.most_common()))
    if missing_distance:
        log.warning("%d distance-based workout(s) had no distance — fill distance_km in %s before logging.",
                    missing_distance, out_path.name)
    log.info("Review %s, then run: python wellable.py bulk --dry-run", out_path.name)


# --------------------------------------------------------------------------------------------

def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Log Wellable Physical Activity & Nutrition entries.")
    p.add_argument("--config", default="config.json", help="config file (default: config.json)")
    p.add_argument("-v", "--verbose", action="store_true", help="show debug output on the console")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("login", help="open the browser and log in once; the session is saved")

    s = sub.add_parser("status", help="show what is already logged per day")
    s.add_argument("--days", type=int, default=90)

    for name, help_text in (("daily", "log today's (or --date) activities and meals"),
                            ("bulk", "backfill the past --days (default from config)")):
        s = sub.add_parser(name, help=help_text)
        s.add_argument("--dry-run", action="store_true", help="preview entries, submit nothing")
        s.add_argument("--no-browser", action="store_true", help="with --dry-run: skip Wellable entirely")
        s.add_argument("-y", "--yes", action="store_true", help="no prompts: skip per-day review and final confirm")
        s.add_argument("--no-routine", action="store_true", help="don't add activities from activity_routine")
        s.add_argument("--activity", action="append", metavar="SPEC",
                       help="add an activity, e.g. 'Cricket 45' or 'Hiking 9.6km' (repeatable)")
        if name == "daily":
            s.add_argument("--date", help="YYYY-MM-DD (default: today)")
        else:
            s.add_argument("--days", type=int, help="how many days back (default: backfill_from, else bulk_days)")
            s.add_argument("--from", dest="date_from", help="start date YYYY-MM-DD")
            s.add_argument("--to", dest="date_to", help="end date YYYY-MM-DD (default: today)")

    s = sub.add_parser("import-health", help="convert Apple Health workouts into activities.csv rows")
    s.add_argument("export", help="path to Apple Health export.zip or export.xml")
    s.add_argument("--days", type=int, help="how many days back (default: bulk_days in config)")

    args = p.parse_args(argv)
    logfile = setup_logging(args.verbose)
    try:
        cfg = load_config(resolve(args.config))
        if getattr(args, "no_browser", False) and not args.dry_run:
            raise WellableError("--no-browser only works together with --dry-run")
        if args.command == "login":
            return cmd_login(cfg, args) or 0
        if args.command == "status":
            return cmd_status(cfg, args) or 0
        if args.command == "import-health":
            return cmd_import_health(cfg, args) or 0
        return cmd_log(cfg, args, args.command)
    except WellableError as e:
        log.error("Error: %s", e)
        return 1
    except (KeyboardInterrupt, QuitRequested):
        log.info("\nInterrupted.")
        return 130
    except Exception:
        log.exception("Unexpected error (details in %s)", logfile)
        return 1
    finally:
        log.debug("log file: %s", logfile)


if __name__ == "__main__":
    sys.exit(main())
