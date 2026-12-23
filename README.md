# Kinetic Lab

Kinetic Lab is a dashboard for everything you log on Strava: gym workouts, runs, hikes and
every other sport. It shows what you've improved, your streaks and personal
records, and what to train next.

If you log your lifting in [Hevy](https://www.hevyapp.com/) and let it post
workouts to Strava, every set (exercise, weight, reps) is read from the
workout description. No Hevy Pro subscription is needed.

![Overview tab](docs/overview.png)

## What you get

- **Overview:** this week's plan drawn as a barbell. Every gym session or run
  you log adds a plate, and dashed outlines show what's left. Below it, the last
  12 weeks sit in a row; pick one to load it onto the bar. Then the muscle groups
  that have waited longest, the year so far in one line, goals, wins and nudges
  ("New PR on Squat", "9 days since you trained legs"), a year of active days,
  this year vs last year, all-time bests to chase, hours per month by sport, and
  a year-by-year table.
- **Gym:** lifetime totals, weekly volume, PRs per month, a PR calculator (pick
  one of your main lifts and a weight, and it tells you how many reps beat your
  best), how much stronger you are on each lift since your first session,
  estimated one-rep max over time, muscle balance (weekly sets per muscle group against a
  target range, with under-trained groups called out), rep ranges and favourite training days.
- **Running, Hiking and Cycling** share one layout: this week / this year /
  all time, weekly streak, your goal, this year vs past years, weekly and
  monthly volume (switch between activities, distance, climb and time), a
  fitness trend (pace, climb speed, ride speed), records with how each one
  improved, and when and how far you usually go. Running adds real PRs from
  Strava's best efforts, hiking adds "Everests climbed", and cycling adds your
  Eddington number and power if you ride with a power meter.
- **Other sports:** cycling, skiing, swimming, tennis and anything else,
  broken down per sport.
- **Activities:** every activity, filterable by type, year and exercise. Open
  a gym session to see every set, which lifts were PRs, and how each compares
  to last time. Open a run to see its splits, best efforts, cadence, stops and
  how it ranks against runs of a similar distance.

Switch between miles and kilometres, and between light and dark mode, in the top corner. Dark mode follows your system setting until you pick one.

### Goals

Edit [`goals.toml`](goals.toml) to set weekly, yearly and monthly targets,
counted in activities (gym sessions, runs, hikes, rides, tennis or any Strava
sport type). Strava's API doesn't share the goals you set in the app, so they
live here. Progress shows on the Overview and on each sport's tab.

The `[weekly]` table is your weekly plan, for example 3 gym sessions and 1 run.
The top of the Overview shows how far through this week's plan you are and your
streak: weeks in a row (Monday to Sunday) where you hit every line of it.

| Gym | Activities |
| --- | --- |
| ![Gym tab](docs/gym.png) | ![Activities tab](docs/activities.png) |

## Try it without an account

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install .
stravadash serve --demo
```

Then open http://localhost:8050. The demo uses generated sample data.

## Run it with your own Strava data

You need Python 3.11 or newer and a Strava account.

1. **Create a Strava API app** at https://www.strava.com/settings/api. Any name
   and website will do. Set **Authorization Callback Domain** to `localhost`.
2. **Install and add your keys:**
   ```bash
   git clone https://github.com/gautama-bharadwaj/kinetic-lab.git
   cd kinetic-lab
   python3 -m venv .venv && source .venv/bin/activate
   pip install .
   cp .env.example .env
   ```
   Put the app's Client ID and Client Secret into `.env`.
3. **Connect your account and download your activities:**
   ```bash
   stravadash auth
   stravadash sync
   ```
   `auth` opens Strava in your browser once. Tick "View data about your
   private activities" so gym workouts can be read. The first `sync` can take
   a while if you have many gym sessions and runs (each needs one extra
   request for its sets or splits): Strava allows about 100 requests
   every 15 minutes, and the sync pauses and resumes on its own. Later syncs
   only fetch what's new.
4. **Open the dashboard:**
   ```bash
   stravadash serve
   ```
   and go to http://localhost:8050.

Run `stravadash sync` whenever you want fresh data.

Your data stays on your computer, in `data/` (ignored by git). GPS routes and
coordinates are never saved.

### Settings

Optional lines in `.env`:

| Setting | Default | What it does |
| --- | --- | --- |
| `STRAVADASH_WEEKLY_TARGET` | `3` | Gym sessions per week you're aiming for |
| `STRAVADASH_UNITS` | `imperial` | Default units, `imperial` or `metric` |

### Other commands

```bash
stravadash status     # activities per sport and gym totals
stravadash exercises  # exercises found in your Hevy workouts
stravadash unparsed   # gym sessions where no sets could be read
stravadash reparse    # re-read stored workouts after a parser update
stravadash export     # static copy of the dashboard in ./site
```

## How gym workouts are read

Hevy writes each workout into the Strava description like this:

```
Bench Press (Barbell)
Set 1: 135 lbs x 10 [Warm-up]
Set 2: 185 lbs x 6
Set 3: 165 lbs x 8 [Drop]
```

The parser handles lb and kg, weighted and assisted bodyweight sets (`+25 lbs`,
`-40 lbs`), timed and distance sets, and warm-up, drop and failure tags.
Warm-ups are left out of PRs and volume. One-rep maxes are estimated with the
Epley formula.

If `stravadash unparsed` lists workouts that should have sets, please open an
issue with an example description.

## Development

```bash
pip install -e '.[dev]'
pytest
```

- `stravadash/hevy_parser.py`: turns Hevy's text into sets
- `stravadash/sync.py`, `client.py`, `auth.py`: Strava login and incremental sync into SQLite
- `stravadash/analysis.py`: all the numbers the dashboard shows
- `stravadash/web.py`, `templates/index.html`: the dashboard
- `stravadash/export.py`: static export
