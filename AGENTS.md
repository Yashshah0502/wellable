# Instructions for AI coding agents (Claude Code and others)

The person who cloned this repo wants you to set it up and run it for them. Do the work yourself and keep
questions to a minimum. The only thing they must do by hand is **sign in to Wellable in the browser window that
opens**.

## What this repo is

`wellable.py` uses Playwright to open a visible Chromium window and log **Physical Activity** and **Nutrition**
entries on https://app.wellable.co/dashboard, the same way a person would with the web form. It reads the
existing Activity Log first and never logs anything twice, so every command is safe to rerun.

- Workouts come from `activity_routine` in `config.json`, **at most one per day** (`max_activities_per_day`).
- Meals come from `meals.json` (breakfast, lunch, dinner and snack each day; no repeats within 7 days).
- `bulk` backfills from `backfill_from` in `config.json` (2026-10-21) up to today.
- `daily` logs today.

## Rules

- **Never ask for, read or type the person's password or email.** They type it into the browser window
  themselves. Don't put credentials in any file.
- **Don't answer interactive prompts.** Always use `--dry-run` (preview) or `--yes` (submit without prompts).
- **Long commands go in the background.** `login` waits up to 5 minutes for the person to sign in, and a
  full `bulk` backfill submits about 250 entries, which takes roughly 30 to 60 minutes. Run these with
  `run_in_background` (or a 10-minute timeout for `login`) and wait for them to finish. Don't kill them.
- Personal changes go in `config.local.json`, not `config.json`. It overrides `config.json` key by key and is
  not committed. Never commit `config.local.json`, `.browser-profile/`, `state/` or `logs/`.
- Use `.venv/bin/python` for every command (on Windows, `.venv\Scripts\python`).

## Steps

### 1. Set up (one time)

```bash
./setup.sh
```

It checks for Python 3.9+, creates `.venv`, installs Playwright and Chromium, and creates `config.local.json`
with a personal `routine_seed`. Success ends with `SETUP OK`. If Python is missing on a Mac, run
`brew install python` (if Homebrew is installed) and rerun the script; otherwise tell the person to install
Python from python.org.

On Windows, run these instead:
`py -m venv .venv`, `.venv\Scripts\python -m pip install -r requirements.txt`,
`.venv\Scripts\python -m playwright install chromium`.

### 2. Confirm the routine (one short question)

Show the person this summary and ask whether it matches what they usually do:

- Workouts, one per day at most: Weight Lifting 89 min (4×/week, weekdays), Cricket 150 min (1×/week,
  weekend), Pickleball 123 min (1×/week), Badminton 60 min (3×/month), Basketball 60 min (2×/month),
  Hiking 8 km (1×/month, weekend).
- Meals: vegetarian options from `meals.json`.

If they want changes, write them to `config.local.json`. For example, to replace the routine, add an
`"activity_routine": [...]` list in the same format as in `config.json`. To log fewer meals, set
`"meals_per_day": ["breakfast", "lunch", "dinner"]`. Activity names must match Wellable's dropdown exactly
(see `ACTIVITY_TYPES` in `wellable.py`). If they're happy, change nothing.

### 3. Sign in (one time)

Tell the person: *"A browser window is opening. Please sign in to Wellable there with your email and password.
I'll continue once you're on the dashboard."* Then run, in the background:

```bash
.venv/bin/python wellable.py login
```

It finishes on its own with `Session is active and saved` once they reach the dashboard. The session is saved
in `.browser-profile/`, so later runs don't need a sign-in.

### 4. Backfill from Oct 21 to today

Preview first. This opens the browser and reads what's already logged, but submits nothing:

```bash
.venv/bin/python wellable.py bulk --dry-run
```

Tell the person the totals from the last lines (e.g. "258 entries: 50 workouts, 208 meals across 52 days")
and ask once whether to submit. If yes, run in the background:

```bash
.venv/bin/python wellable.py bulk --yes
```

It prints `[n/total]` per entry and ends with `Done: X added, Y failed`. If it stops early or some entries
fail, just run the same command again; anything already logged is skipped.

### 5. Every day after that

```bash
.venv/bin/python wellable.py daily --yes
```

Tell the person that from now on they can open Claude in this folder and say **"run my Wellable daily"**.
If they did a different workout that day, add it with `--activity`, for example
`--activity "Tennis 45"` or `--activity "Hiking 9.6km"`. That replaces the routine's pick for the day.

## Other commands

| Purpose | Command |
|---|---|
| What's already logged in the last N days | `.venv/bin/python wellable.py status --days 14` |
| Backfill a specific range | `.venv/bin/python wellable.py bulk --from 2026-11-01 --to 2026-11-30 --yes` |
| Log a specific past day | `.venv/bin/python wellable.py daily --date 2026-12-01 --yes` |

## Troubleshooting

| Message | Fix |
|---|---|
| `Not logged in` / `Timed out waiting for login` | Rerun step 3 and ask the person to sign in within 5 minutes. |
| `browser profile is in use` | Another run's browser window is still open. Close it (or end that process) and rerun. |
| `Browser not installed` | `.venv/bin/python -m playwright install chromium` |
| `Playwright is not installed` | Rerun `./setup.sh`. |
| `Activity log was cut off` | Backfill in shorter ranges with `--from` / `--to`. |
| An entry failed | The screenshot path is in the error line (under `logs/`). Rerunning skips what's done. |
| Many failures in a row | Wellable may have changed its page; the selectors are in `SECTIONS` in `wellable.py`. Full logs are in `logs/run-*.log`. |
