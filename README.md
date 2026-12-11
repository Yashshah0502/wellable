# Wellable logger

Logs your **workouts** and **meals** on [Wellable](https://app.wellable.co/dashboard) for you. It runs on your
own computer in a browser window you can watch. There's nothing to host and no API keys.

## Quick start with Claude Code (easiest)

```bash
git clone https://github.com/Yashshah0502/wellable.git
cd wellable
claude
```

Then tell Claude:

> **Set this up and run it for me.**

Claude reads [AGENTS.md](AGENTS.md), installs everything, opens a browser window and backfills your entries
from **Oct 21** to today. Your only job is to **sign in to Wellable in that browser window** with your email
and password. Claude never sees your password.

After that, each day open Claude in the folder and say **"run my Wellable daily"**.

## What gets logged

- **One workout a day at most**, picked from the routine in `config.json`: Weight Lifting, Cricket,
  Pickleball, Badminton, Basketball and Hiking. If you usually do two, set `"max_activities_per_day": 2` in
  `config.local.json`.
- **Breakfast, lunch, dinner and snack**, picked from the vegetarian options in `meals.json`. The same dish
  doesn't come up twice in 7 days.
- **Nothing twice.** Before submitting, it reads your Wellable Activity Log and skips anything already
  there, including entries you added by hand. Rerunning is always safe.

## Quick start by hand

```bash
./setup.sh                                    # one time: Python packages + browser
.venv/bin/python wellable.py login            # one time: sign in in the window that opens
.venv/bin/python wellable.py bulk --dry-run   # preview the Oct 21 → today backfill
.venv/bin/python wellable.py bulk --yes       # submit it (takes 30–60 min; you can watch)
.venv/bin/python wellable.py daily --yes      # every day after that
```

On Windows, use `py -m venv .venv`, `.venv\Scripts\python -m pip install -r requirements.txt` and
`.venv\Scripts\python -m playwright install chromium` instead of `./setup.sh`, then run the same commands
with `.venv\Scripts\python`.

## Your own settings: `config.local.json`

`setup.sh` creates `config.local.json`. Anything you put there overrides `config.json` and stays on your
computer; git ignores it. Examples:

```json
{
  "routine_seed": 48213,
  "max_activities_per_day": 2,
  "meals_per_day": ["breakfast", "lunch", "dinner"],
  "activity_routine": [
    {"activity": "Running (Time)", "minutes": 30, "per_week": 3},
    {"activity": "Yoga", "minutes": 45, "per_week": 2, "days": ["Sat", "Sun"]}
  ]
}
```

`routine_seed` decides which days each workout lands on. Each person gets their own from `setup.sh`.

## How it works

- **Entries go in through the web page itself.** For each entry the script opens the dashboard, switches to the
  Physical Activity or Nutrition tab, sets the date, picks the activity or meal type, fills in the
  minutes/distance or meal description, and clicks **ADD**, then waits for Wellable to confirm.
- **Your login is saved** in `.browser-profile/`. You sign in once, and later runs reuse that session. If the
  session expires, the browser waits for you to sign in again.
- A local record of everything submitted (`state/submitted.jsonl`) is a second guard against duplicates.

## Commands

| What | Command |
|---|---|
| See what's already logged | `python wellable.py status --days 30` |
| Preview the backfill (nothing submitted) | `python wellable.py bulk --dry-run` |
| Backfill from `backfill_from` (Oct 21) to today | `python wellable.py bulk --yes` |
| Backfill a specific range | `python wellable.py bulk --from 2026-11-01 --to 2026-11-30 --yes` |
| Log today | `python wellable.py daily --yes` |
| Log today with a specific workout | `python wellable.py daily --yes --activity "Cricket 150"` |
| Log a specific day | `python wellable.py daily --date 2026-12-01 --yes` |
| Import Apple Health workouts into `activities.csv` | `python wellable.py import-health ~/Downloads/export.zip` |

Use `.venv/bin/python` in place of `python`, or run `source .venv/bin/activate` first. Add `-v` for debug
output. Every run writes a full log to `logs/run-*.log`, and a screenshot is saved there when an entry fails.

## Your activities

Each day's activities come from one of three sources, in this order of priority:

1. **Your own records:** `activities.csv` rows or `--activity` for that date.
2. **Nothing**, if you already logged workouts on Wellable yourself that day.
3. **Your routine** (`activity_routine` in `config.json` or `config.local.json`). For each week or month, the
   script picks exactly N days for each item. The picks are seeded, so a dry run and the real run produce the
   same days. A day never gets more than `max_activities_per_day` activities (1 by default). Set
   `"use_routine": false`, or pass `--no-routine`, to turn the routine off.

```json
{"activity": "Weight Lifting", "minutes": 60, "per_week": 4, "days": ["Mon","Tue","Wed","Thu","Fri"]},
{"activity": "Hiking", "distance_km": 8, "per_month": 1, "days": ["Sat","Sun"]}
```

### `activities.csv`

There are two ways to fill it in:

1. **From Apple Health:** in the iPhone Health app, tap your profile picture → *Export All Health Data*, AirDrop
   the `export.zip` to your Mac, then run `python wellable.py import-health ~/Downloads/export.zip`. This adds
   your workouts from the last `bulk_days` days to `activities.csv` and lists any workout type it couldn't map.
   (The Apple Health sync already sends steps to Wellable as "Pedometer". This step covers workouts like
   cricket and tennis.)
2. **By hand:** add one line per workout: `date,activity,minutes,distance_km,steps,note`.

```csv
date,activity,minutes,distance_km,steps,note
2026-11-02,Cricket,120,,,evening match
2026-11-03,Hiking,,9.6,,
```

`activity` must match the Wellable dropdown name (for example `Cricket`, `Tennis`, `Walking (Time)`,
`Weight Lifting`). The script suggests the closest name if you make a typo. Wellable's rules are applied before
anything is submitted:

- Hiking, Running (Distance), Cycling (Distance), Walking (Distance) and Handcycling need `distance_km`.
- Walking (Steps) needs `steps`.
- Everything else needs `minutes`. Sessions over 300 minutes are split into separate entries, as Wellable
  requires.

For a one-off entry in daily mode, use `--activity "Tennis 45"`, `--activity "Hiking 9.6km"` or
`--activity "Yoga 1h"` (repeatable), or type `a` during review.

## Meals: `meals.json`

`meals.json` holds the vegetarian options for each meal type. A meal type can share another list:
`"lunch": "@mains"` and `"dinner": "@mains"` make lunch and dinner draw from the same `mains` list. The same
dish is never used for both on one day, or again within `avoid_repeat_days` days. Meal types already logged on
Wellable for a day are skipped.

To review each day before submitting, set `"review_each_day": true` in `config.json`. The review screen looks
like this:

```
━━━ Tue Nov 11, 2026 ━━━
   ✓ already on Wellable: Lunch: Chickpeas and rice
  [1] Activity   Hiking — 9.6 km
  [2] Breakfast  Vegetable poha with peanuts
  [3] Dinner     Dal makhani with roti
Correct? [Enter=yes, s/s#=shuffle, e#=edit, d#=drop, a=add activity, skip, q, ?] >
```

- `Enter` accepts the day.
- `s2` reshuffles item 2; `s` reshuffles all meals.
- `e2` lets you type what you actually ate for item 2.
- `d2` drops item 2.
- `skip` logs nothing for that day.
- `q` stops; nothing has been submitted at that point.

After reviewing, the script shows the full list and asks once more before submitting anything.

## Configuration: `config.json`

| Key | Meaning |
|---|---|
| `slow_mo_ms`, `typing_delay_ms` | Pause between browser actions and between typed characters |
| `review_each_day` | `true` = confirm or adjust each day's entries; `false` = submit the plan as shown |
| `use_routine`, `activity_routine`, `max_activities_per_day`, `routine_seed` | Activity routine (see above). Change `routine_seed` to get a different spread of days |
| `browser_channel` | Leave `""` for Playwright's Chromium, or set `"chrome"` to use your installed Google Chrome |
| `backfill_from` | Start date for `bulk` when no `--from`/`--days` is given (`2026-10-21`) |
| `bulk_days` | Backfill window when `backfill_from` is empty, and for `import-health` (90) |
| `meals_per_day` | Which meals to log each day, e.g. `["breakfast","lunch","dinner"]` |
| `avoid_repeat_days` | Don't suggest the same meal again within this many days |
| `delay_between_entries_sec` | Pause between submissions |
| `timeout_ms`, `login_timeout_sec` | How long to wait for page elements, and for a manual login |
| `apple_health_map` | Apple Health workout type → Wellable activity name |

## Files

```
wellable.py        the script
setup.sh           one-time setup
AGENTS.md          step-by-step instructions for Claude / AI agents (CLAUDE.md points here)
config.json        shared settings
config.local.json  your personal overrides (not committed)
meals.json         vegetarian meal options
activities.csv     your recorded workouts
.browser-profile/  saved browser session (private: contains your login)
state/             submitted-entry record, meal rotation history, last reviewed plan
logs/              run logs and error screenshots
```

## Troubleshooting

- **"Not logged in"**: log in to Wellable in the open window; the run continues on its own.
- **"browser profile is in use"**: close the other browser window the script opened.
- **An entry failed**: check the screenshot in `logs/` and rerun. Entries already logged are skipped, so a
  rerun only fills in what's missing.
- **Wellable changed its page**: the page selectors are in `SECTIONS` near the top of `wellable.py`.
