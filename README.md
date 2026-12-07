# Wellable logger

A local Python + Playwright script that logs **Physical Activity** and **Nutrition** entries on
<https://app.wellable.co/dashboard>. It runs entirely on your Mac in a visible browser window. There is no
hosting, no cloud service and no LLM API.

## How it works

- **Entries go in through the web page itself.** For each entry the script opens the dashboard, switches to the
  Physical Activity or Nutrition tab, sets the date, picks the activity type or meal type, fills the
  minutes/distance/steps or meal description, and clicks **ADD**. Wellable's own validation and submit code run,
  exactly as when you do it by hand. The script then waits for Wellable's "added" response before moving on.
- **It checks for duplicates before submitting.** It first reads your Activity Log, the same data behind the
  "ACTIVITY LOG" list on the dashboard. It skips any meal type (Breakfast/Lunch/Dinner/Snack) or activity
  already logged for that date, and checks again just before submitting. A local record of everything it has
  submitted (`state/submitted.jsonl`) is a second safety net. If the Activity Log can't be read, the run stops.
- **Your login is saved.** The browser profile lives in `.browser-profile/`. You log in by hand once and later
  runs reuse that session. If the session expires, the browser waits for you to log in again.
- **The browser stays visible** and does everything a person would: it clicks the tab, opens the calendar and
  clicks back to the right month and day, opens the dropdown and clicks the option, types the minutes or meal,
  and clicks ADD. `slow_mo_ms` (250 ms) keeps it quick but easy to follow.

## Setup (once)

```bash
cd ~/Documents/Wellable
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
python wellable.py login          # log in to Wellable in the window that opens
```

Run `source .venv/bin/activate` again in any new terminal before using the commands below.

## Commands

| What | Command |
|---|---|
| See what's already logged (✓ per meal, plus manual activities) | `python wellable.py status --days 90` |
| Preview the backfill without submitting anything | `python wellable.py bulk --dry-run` |
| Backfill the last 90 days (review each day, then submit) | `python wellable.py bulk` |
| Backfill a specific range | `python wellable.py bulk --from 2026-09-01 --to 2026-11-30` |
| Log today, no questions asked | `python wellable.py daily --yes` |
| Log today with a specific workout | `python wellable.py daily --yes --activity "Cricket 150"` |
| Backfill without any prompts | `python wellable.py bulk --days 60 --yes` |
| Log a specific day | `python wellable.py daily --date 2026-12-01` |
| Import Apple Health workouts into `activities.csv` | `python wellable.py import-health ~/Downloads/export.zip` |

Add `-v` to any command for debug output. Every run writes a full log to `logs/run-*.log`. When an entry fails,
a screenshot is saved to `logs/`.

## Your activities

Each day's activities come from one of three sources, in this order of priority:

1. **Your own records:** `activities.csv` rows or `--activity` for that date.
2. **Nothing**, if you already logged workouts on Wellable yourself that day.
3. **Your routine** (`activity_routine` in `config.json`). For each week or month, the script picks exactly N
   days for each item. The picks are seeded, so a dry run and the real run produce the same days. A day never
   gets more than `max_activities_per_day` activities. Set `"use_routine": false`, or pass `--no-routine`, to
   turn the routine off.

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
| `bulk_days` | Default backfill window for `bulk` and `import-health` (90) |
| `meals_per_day` | Which meals to log each day, e.g. `["breakfast","lunch","dinner"]` |
| `avoid_repeat_days` | Don't suggest the same meal again within this many days |
| `delay_between_entries_sec` | Pause between submissions |
| `timeout_ms`, `login_timeout_sec` | How long to wait for page elements, and for a manual login |
| `apple_health_map` | Apple Health workout type → Wellable activity name |

## Files

```
wellable.py        the script
config.json        settings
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
