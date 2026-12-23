"""Turn the SQLite store into the numbers the dashboard shows.

Everything here is a pure function of the data plus a `today` date, so it is
easy to test and could later be exported to static JSON for hosting.
Weights are reported in the unit you log in (detected from Hevy, lb by
default); distances follow `units` ("imperial" -> mi/ft, "metric" -> km/m).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from stravadash.muscles import MINOR_GROUPS, WEEKLY_TARGETS, muscle_group, muscle_shares

KG_TO_LB = 2.2046226218
RUN_TYPES = {"Run", "TrailRun", "VirtualRun"}
HIKE_TYPES = {"Hike", "Walk"}
GYM_TYPES = {"WeightTraining", "Workout", "Crossfit", "HighIntensityIntervalTraining"}


@dataclass(frozen=True)
class Units:
    weight: str = "lb"
    distance: str = "mi"
    elevation: str = "ft"

    @classmethod
    def for_system(cls, system: str, weight: str = "lb") -> "Units":
        if system == "metric":
            return cls(weight=weight, distance="km", elevation="m")
        return cls(weight=weight, distance="mi", elevation="ft")

    def dist(self, meters):
        return meters / (1609.344 if self.distance == "mi" else 1000.0)

    def elev(self, meters):
        return meters * (3.28084 if self.elevation == "ft" else 1.0)

    def wt(self, kg):
        return kg * (KG_TO_LB if self.weight == "lb" else 1.0)


E1RM_MAX_REPS = 12  # reps past this don't raise the estimate; the page's PR calculator uses the same cap


def epley_1rm(weight: float, reps: int) -> float:
    """Estimated one-rep max. Only meaningful for sets of roughly 1-12 reps."""
    if reps <= 0:
        return 0.0
    return weight if reps == 1 else weight * (1 + reps / 30)


# --- loading ---------------------------------------------------------------

def load_activities(conn: sqlite3.Connection) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT id, name, sport_type, start_date_local, distance_m, moving_time_s, elapsed_time_s, "
        "elevation_gain_m, average_speed_mps, kilojoules, json_extract(summary_json, '$.average_cadence') AS cadence, "
        "json_extract(summary_json, '$.average_watts') AS average_watts FROM activities",
        conn,
    )
    df["date"] = pd.to_datetime(df["start_date_local"].str[:19], errors="coerce")
    df["day"] = df["date"].dt.date
    for c in ("distance_m", "moving_time_s", "elevation_gain_m"):
        df[c] = df[c].fillna(0)
    return df.sort_values("date").reset_index(drop=True)


EFFORT_LABELS = {"400m": "400 m", "1/2 mile": "½ mile", "1k": "1 km", "1 mile": "1 mile", "2 mile": "2 miles", "5k": "5K",
                 "10k": "10K", "15k": "15K", "10 mile": "10 miles", "20k": "20K", "Half-Marathon": "Half marathon",
                 "30k": "30K", "Marathon": "Marathon", "50k": "50K"}


def load_efforts(conn: sqlite3.Connection) -> pd.DataFrame:
    """Strava's best efforts within each run (fastest 1K, mile, 5K... inside that run)."""
    df = pd.read_sql_query(
        "SELECT e.activity_id, e.name, e.distance_m, e.elapsed_time_s, a.start_date_local FROM best_efforts e "
        "JOIN activities a ON a.id = e.activity_id WHERE e.elapsed_time_s > 0", conn)
    df["date"] = pd.to_datetime(df["start_date_local"].str[:19], errors="coerce")
    df["day"] = df["date"].dt.date
    df = df.sort_values(["date", "activity_id"]).reset_index(drop=True)
    # rank: 1 = fastest ever at this distance; pr: beat every earlier effort (first ever is not a PR).
    df["rank"] = df.groupby("name")["elapsed_time_s"].rank(method="min").astype(int)
    prev_best = df.groupby("name")["elapsed_time_s"].transform(lambda x: x.cummin().shift(1))
    df["pr"] = df["elapsed_time_s"] < prev_best
    df["first"] = prev_best.isna()
    return df


def load_splits(conn: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM run_splits ORDER BY activity_id, unit, split", conn)


def load_sets(conn: sqlite3.Connection) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT s.*, a.start_date_local, a.name AS workout FROM gym_sets s JOIN activities a ON a.id = s.activity_id",
        conn,
    )
    df["date"] = pd.to_datetime(df["start_date_local"].str[:19], errors="coerce")
    df["day"] = df["date"].dt.date
    df["muscle_group"] = df["exercise"].map(muscle_group)
    return df


def detect_weight_unit(sets: pd.DataFrame) -> str:
    units = sets["unit"].dropna()
    return "kg" if len(units) and (units == "kg").mean() > 0.5 else "lb"


# --- helpers -----------------------------------------------------------------

def _week_start(d) -> date:
    d = pd.Timestamp(d).date()
    return d - timedelta(days=d.weekday())


def _pct(new: float, old: float) -> float | None:
    if not old:
        return None
    return round(float((new - old) / old * 100), 1)


def _working_sets(sets: pd.DataFrame, units: Units) -> pd.DataFrame:
    """Non-warm-up sets with a positive load and reps, with weight/volume/e1RM in display units."""
    ws = sets[(sets["set_type"] != "warmup") & (sets["weight_kg"].fillna(0) > 0) & (sets["reps"].fillna(0) > 0)].copy()
    ws["w"] = units.wt(ws["weight_kg"]).round(1)
    ws["volume"] = ws["w"] * ws["reps"]
    capped = ws["reps"].clip(upper=E1RM_MAX_REPS)
    ws["e1rm"] = [round(epley_1rm(w, r), 1) for w, r in zip(ws["w"], capped)]
    return ws


# --- gym ---------------------------------------------------------------------

def _session_bests(ws: pd.DataFrame) -> pd.DataFrame:
    """Best estimated 1RM per exercise per day, with the best before that day and whether it was a PR.

    A PR is a session that beats every earlier session of that exercise; the first session never counts.
    """
    daily = ws.groupby(["exercise", "day"])["e1rm"].max().reset_index().sort_values(["exercise", "day"])
    if daily.empty:
        return daily.assign(best_before=pd.Series(dtype=float), pr=pd.Series(dtype=bool))
    daily["best_before"] = daily.groupby("exercise")["e1rm"].transform(lambda x: x.cummax().shift(1))
    daily["pr"] = daily["e1rm"] > daily["best_before"]  # NaN for the first session compares False
    return daily



def exercise_table(sets: pd.DataFrame, units: Units, today: date) -> list[dict]:
    """One row per exercise: sessions, bests, and progress over the last 90 days."""
    ws = _working_sets(sets, units)
    pr_days = _session_bests(ws).query("pr").groupby("exercise")["day"]
    pr_count, last_pr = pr_days.size(), pr_days.max()
    rows = []
    for name, g in ws.groupby("exercise"):
        per_session = g.groupby("day").agg(e1rm=("e1rm", "max"), top=("w", "max"), volume=("volume", "sum"))
        recent = per_session[per_session.index >= today - timedelta(days=90)]
        before = per_session[per_session.index < today - timedelta(days=90)]
        best_set = g.loc[g["e1rm"].idxmax()]
        rows.append({
            "exercise": name,
            "muscle_group": muscle_group(name),
            "sessions": int(sets.loc[sets["exercise"] == name, "day"].nunique()),
            "first": str(per_session.index.min()),
            "last": str(per_session.index.max()),
            "best_e1rm": float(per_session["e1rm"].max()),
            "best_weight": float(per_session["top"].max()),
            "best_set": f"{best_set['w']:g} {units.weight} x {int(best_set['reps'])}",
            "best_set_day": str(best_set["day"]),
            "recent_e1rm": float(recent["e1rm"].max()) if len(recent) else None,
            "change_pct": _pct(recent["e1rm"].max(), before["e1rm"].max()) if len(recent) and len(before) else None,
            "first_e1rm": float(per_session["e1rm"].iloc[0]),
            "all_time_change_pct": _pct(per_session["e1rm"].max(), per_session["e1rm"].iloc[0]),
            "prs": int(pr_count.get(name, 0)),
            "last_pr": str(last_pr[name]) if name in last_pr else None,
        })
    rows.sort(key=lambda r: (-r["sessions"], r["exercise"]))
    # Bodyweight / timed exercises still count as sessions.
    weighted = {r["exercise"] for r in rows}
    for name, g in sets[~sets["exercise"].isin(weighted)].groupby("exercise"):
        rows.append({
            "exercise": name, "muscle_group": muscle_group(name), "sessions": int(g["day"].nunique()),
            "first": str(g["day"].min()), "last": str(g["day"].max()),
            "best_reps": int(g["reps"].max()) if g["reps"].notna().any() else None,
            "best_duration_s": int(g["duration_s"].max()) if g["duration_s"].notna().any() else None,
        })
    return rows


def exercise_history(sets: pd.DataFrame, exercise: str, units: Units) -> list[dict]:
    ws = _working_sets(sets[sets["exercise"] == exercise], units)
    if ws.empty:
        g = sets[sets["exercise"] == exercise]
        return [{"day": str(d), "reps": int(x["reps"].sum()) if x["reps"].notna().any() else None,
                 "duration_s": int(x["duration_s"].sum()) if x["duration_s"].notna().any() else None}
                for d, x in g.groupby("day")]
    bests = _session_bests(ws).set_index("day")
    out = []
    for d, x in ws.groupby("day"):
        top = x.loc[x["e1rm"].idxmax()]
        before = bests.at[d, "best_before"]
        out.append({"day": str(d), "e1rm": float(x["e1rm"].max()), "top_weight": float(x["w"].max()),
                    "top_set": f"{top['w']:g} x {int(top['reps'])}", "volume": float(x["volume"].sum()),
                    "sets": int(len(x)), "pr": bool(bests.at[d, "pr"]),
                    "best": float(max(x["e1rm"].max(), 0 if pd.isna(before) else before))})
    return out


def personal_records(sets: pd.DataFrame, units: Units, since: date) -> list[dict]:
    """Sessions since `since` where an exercise beat its previous best estimated 1RM."""
    ws = _working_sets(sets, units)
    prs = []
    for name, g in ws.groupby("exercise"):
        daily = g.groupby("day")["e1rm"].max().sort_index()
        prev_best = daily.cummax().shift(1)
        hits = daily[(daily > prev_best) & (daily.index >= since)]
        for d, v in hits.items():
            prs.append({"day": str(d), "exercise": name, "e1rm": float(v), "previous": float(prev_best[d]),
                        "gain_pct": _pct(v, prev_best[d])})
    return sorted(prs, key=lambda p: p["day"], reverse=True)


def weekly_gym(acts: pd.DataFrame, sets: pd.DataFrame, units: Units, weeks: int, today: date) -> dict:
    start = _week_start(today) - timedelta(weeks=weeks - 1)
    week_index = [start + timedelta(weeks=i) for i in range(weeks)]
    gym = acts[acts["sport_type"].isin(GYM_TYPES)].copy()
    gym["week"] = gym["day"].map(_week_start)
    sessions = gym.groupby("week").size().reindex(week_index, fill_value=0)

    ws = _working_sets(sets, units)
    ws["week"] = ws["day"].map(_week_start)
    ws = ws[ws["week"] >= start]
    vol = ws.pivot_table(index="week", columns="muscle_group", values="volume", aggfunc="sum").reindex(week_index).fillna(0)
    hard_sets = ws.pivot_table(index="week", columns="muscle_group", values="reps", aggfunc="count").reindex(week_index).fillna(0)
    return {
        "weeks": [str(w) for w in week_index],
        "sessions": [int(x) for x in sessions],
        "volume_by_group": {c: [round(float(v)) for v in vol[c]] for c in vol.columns},
        "sets_by_group": {c: [int(v) for v in hard_sets[c]] for c in hard_sets.columns},
    }


def consistency(acts: pd.DataFrame, today: date, weekly_target: int) -> dict:
    gym_days = sorted(set(acts.loc[acts["sport_type"].isin(GYM_TYPES), "day"]))
    active_days = set(acts["day"])
    weeks = pd.Series([_week_start(d) for d in gym_days]).value_counts() if gym_days else pd.Series(dtype=int)

    def streak(ok) -> tuple[int, int]:
        # current streak counts back from last week (this week is still in progress)
        cur, wk = 0, _week_start(today)
        if ok(wk):
            cur += 1
        wk -= timedelta(weeks=1)
        while ok(wk):
            cur += 1
            wk -= timedelta(weeks=1)
        longest = run = 0
        if gym_days:
            wk, end = _week_start(gym_days[0]), _week_start(today)
            while wk <= end:
                run = run + 1 if ok(wk) else 0
                longest = max(longest, run)
                wk += timedelta(weeks=1)
        return cur, longest

    cur, longest = streak(lambda w: weeks.get(w, 0) >= weekly_target)
    this_week = int(weeks.get(_week_start(today), 0))
    last_gym = gym_days[-1] if gym_days else None

    # Daily activity heatmap for the past year (any sport).
    year_ago = today - timedelta(days=364)
    heat = acts[acts["day"] >= year_ago].groupby("day").agg(n=("id", "count"), minutes=("moving_time_s", "sum"))
    return {
        "weekly_target": weekly_target,
        "this_week": this_week,
        "current_streak_weeks": cur,
        "longest_streak_weeks": longest,
        "days_since_gym": (today - last_gym).days if last_gym else None,
        "active_days_30": len([d for d in active_days if d > today - timedelta(days=30)]),
        "heatmap": {str(d): round(float(r["minutes"]) / 60) for d, r in heat.iterrows()},
    }


def days_since_by_group(sets: pd.DataFrame, today: date) -> dict:
    last = sets.groupby("muscle_group")["day"].max()
    return {g: (today - d).days for g, d in last.sort_values().items() if g not in {"Other", "Cardio"}}


def muscle_balance(sets: pd.DataFrame, today: date, weeks: int = 12) -> dict:
    """Weekly working sets per muscle group, against a target range.

    Every non-warm-up set counts (bodyweight and timed sets too). A compound
    lift adds a full set to its main group and half a set to the muscles it
    also works, e.g. bench press -> chest 1, triceps 0.5, shoulders 0.5. The
    average uses the last 4 complete weeks so a half-done week doesn't drag it.
    """
    this_week = _week_start(today)
    start = this_week - timedelta(weeks=weeks - 1)
    week_index = [start + timedelta(weeks=i) for i in range(weeks)]
    groups = list(WEEKLY_TARGETS)
    grid = pd.DataFrame(0.0, index=week_index, columns=groups)
    last_day: dict[str, date] = {}
    if len(sets):
        work = sets[(sets["set_type"] != "warmup")
                    & ((sets["reps"].fillna(0) > 0) | (sets["duration_s"].fillna(0) > 0))]
        shares = {ex: muscle_shares(ex) for ex in work["exercise"].unique()}
        for (ex, day), n in work.groupby(["exercise", "day"]).size().items():
            wk = _week_start(day)
            for g, share in shares[ex].items():
                if g not in grid.columns:
                    continue
                if wk >= start:
                    grid.loc[wk, g] += n * share
                if share == 1.0 and (g not in last_day or day > last_day[g]):
                    last_day[g] = day
    full = grid.loc[[w for w in week_index if w < this_week][-4:]]
    rows = []
    for g in groups:
        low, high = WEEKLY_TARGETS[g]
        avg = float(full[g].mean()) if len(full) else 0.0
        status = "none" if avg == 0 else "low" if avg < low else "high" if avg > high else "good"
        rows.append({
            "group": g, "minor": g in MINOR_GROUPS, "avg": round(avg, 1), "this_week": round(float(grid.loc[this_week, g]), 1),
            "target": [low, high], "status": status, "gap": round(max(low - avg, 0), 1),
            "days_since": (today - last_day[g]).days if g in last_day else None,
            "weekly": [round(float(v), 1) for v in grid[g]],
        })
    # Most under target first (by share of the floor missed), then the rest by volume.
    rows.sort(key=lambda r: (r["minor"] and r["status"] == "none", -(r["gap"] / r["target"][0]), -r["avg"]))
    return {"weeks": [str(w) for w in week_index], "groups": rows}


# --- runs & hikes --------------------------------------------------------------

def run_stats(acts: pd.DataFrame, units: Units, today: date) -> dict:
    runs = acts[acts["sport_type"].isin(RUN_TYPES) & (acts["distance_m"] > 0)].copy()
    if runs.empty:
        return {"count": 0}
    runs["dist"] = units.dist(runs["distance_m"]).round(2)
    runs["pace_s"] = runs["moving_time_s"] / runs["dist"]  # seconds per mi/km
    runs["month"] = runs["date"].dt.to_period("M").astype(str)
    monthly = runs.groupby("month").agg(dist=("dist", "sum"), runs=("id", "count"), time=("moving_time_s", "sum"))
    monthly["pace_s"] = monthly["time"] / monthly["dist"]
    # Typical easy-ish runs: drop very short ones so pace trend isn't noise.
    min_dist = 1.0 if units.distance == "mi" else 1.6
    usable = runs[runs["dist"] >= min_dist]
    five_k = units.dist(5000)
    fastest_5k = usable[usable["dist"] >= five_k * 0.98].nsmallest(1, "pace_s")
    return {
        "count": int(len(runs)),
        "total_dist": round(float(runs["dist"].sum()), 1),
        "longest": {"dist": float(runs["dist"].max()), "day": str(runs.loc[runs["dist"].idxmax(), "day"])},
        "fastest_5k_plus": None if fastest_5k.empty else {
            "pace_s": float(fastest_5k["pace_s"].iloc[0]), "dist": float(fastest_5k["dist"].iloc[0]),
            "day": str(fastest_5k["day"].iloc[0])},
        "monthly": [{"month": m, "dist": round(float(r["dist"]), 1), "runs": int(r["runs"]),
                     "pace_s": round(float(r["pace_s"]))} for m, r in monthly.iterrows()],
        "runs": [{"day": str(r["day"]), "name": r["name"], "dist": float(r["dist"]), "pace_s": round(float(r["pace_s"]))}
                 for _, r in usable.iterrows()],
    }


def hike_stats(acts: pd.DataFrame, units: Units) -> dict:
    hikes = acts[acts["sport_type"] == "Hike"].copy()
    if hikes.empty:
        return {"count": 0}
    hikes["dist"] = units.dist(hikes["distance_m"])
    hikes["elev"] = units.elev(hikes["elevation_gain_m"])
    hikes["year"] = hikes["date"].dt.year
    yearly = hikes.groupby("year").agg(hikes=("id", "count"), dist=("dist", "sum"), elev=("elev", "sum"),
                                       hours=("moving_time_s", lambda s: s.sum() / 3600))
    top = hikes.nlargest(5, "elev")
    return {
        "count": int(len(hikes)),
        "total_dist": round(float(hikes["dist"].sum()), 1),
        "total_elev": round(float(hikes["elev"].sum())),
        "yearly": [{"year": int(y), "hikes": int(r["hikes"]), "dist": round(float(r["dist"]), 1),
                    "elev": round(float(r["elev"])), "hours": round(float(r["hours"]), 1)} for y, r in yearly.iterrows()],
        "biggest": [{"day": str(r["day"]), "name": r["name"], "dist": round(float(r["dist"]), 1),
                     "elev": round(float(r["elev"]))} for _, r in top.iterrows()],
    }


# --- everything else ------------------------------------------------------------

SPORT_NAMES = {"Run": "Running", "TrailRun": "Trail running", "Hike": "Hiking", "WeightTraining": "Strength training",
               "Workout": "Workout", "Ride": "Cycling", "VirtualRide": "Indoor cycling", "EBikeRide": "E-bike", "MountainBikeRide": "Mountain biking",
               "AlpineSki": "Skiing", "BackcountrySki": "Backcountry skiing", "NordicSki": "Cross-country skiing",
               "StandUpPaddling": "Stand-up paddling", "Swim": "Swimming", "Walk": "Walking", "Rowing": "Rowing",
               "Kayaking": "Kayaking", "RockClimbing": "Climbing", "Snowboard": "Snowboarding", "Yoga": "Yoga"}
CYCLE_TYPES = {"Ride", "VirtualRide", "EBikeRide", "MountainBikeRide", "GravelRide", "EMountainBikeRide",
               "Velomobile", "Handcycle"}
MAIN_TYPES = GYM_TYPES | RUN_TYPES | {"Hike"} | CYCLE_TYPES


def sport_label(sport_type: str) -> str:
    import re
    return SPORT_NAMES.get(sport_type) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", sport_type or "Other").capitalize()


def other_sports(acts: pd.DataFrame, units: Units) -> dict:
    """Per-sport breakdown for everything that isn't gym, running or hiking."""
    o = acts[~acts["sport_type"].isin(MAIN_TYPES)].copy()
    if o.empty:
        return {"count": 0, "sports": []}
    o["dist"] = units.dist(o["distance_m"])
    o["elev"] = units.elev(o["elevation_gain_m"])
    o["hours"] = o["moving_time_s"] / 3600
    o["year"] = o["date"].dt.year
    sports = []
    for sport, g in o.groupby("sport_type"):
        longest = g.loc[g["hours"].idxmax()]
        has_dist = bool((g["dist"] > 0.05).any())
        sports.append({
            "sport_type": sport,
            "label": sport_label(sport),
            "count": int(len(g)),
            "hours": round(float(g["hours"].sum()), 1),
            "dist": round(float(g["dist"].sum()), 1) if has_dist else None,
            "elev": round(float(g["elev"].sum())) if g["elev"].sum() > 0 else None,
            "first": str(g["day"].min()),
            "last": str(g["day"].max()),
            "longest": {"day": str(longest["day"]), "name": longest["name"], "hours": round(float(longest["hours"]), 1),
                        "dist": round(float(longest["dist"]), 1) if has_dist else None},
            "yearly": [{"year": int(y), "count": int(len(x)), "hours": round(float(x["hours"].sum()), 1),
                        "dist": round(float(x["dist"].sum()), 1) if has_dist else None}
                       for y, x in g.groupby("year")],
        })
    sports.sort(key=lambda x: (-x["count"], x["label"]))
    return {"count": int(len(o)), "hours": round(float(o["hours"].sum()), 1), "sports": sports}


# --- activity log ------------------------------------------------------------------

SET_TYPES = {"warmup": "W", "failure": "F", "dropset": "D"}


def activity_log(acts: pd.DataFrame, sets: pd.DataFrame, weight_unit: str, public: bool,
                 efforts: pd.DataFrame | None = None, splits: pd.DataFrame | None = None) -> list[dict]:
    """Every activity, newest first, with the full workout for gym sessions.

    Distances stay in metres and times in seconds so one file serves both unit
    systems; weights are in your lifting unit. Public builds drop titles and
    Strava ids (an id links to the activity page, which can show the route).
    """
    units = Units(weight=weight_unit)
    ws = _working_sets(sets, units)
    # Best e1RM per exercise per day, the previous session's best, and the best before that day.
    daily = ws.groupby(["exercise", "day"])["e1rm"].max().reset_index().sort_values(["exercise", "day"])
    daily["prev"] = daily.groupby("exercise")["e1rm"].shift(1)
    daily["best_before"] = daily.groupby("exercise")["e1rm"].transform(lambda x: x.cummax().shift(1))
    lookup = {(r.exercise, r.day): r for r in daily.itertuples()}

    by_activity = {aid: g.sort_values(["exercise_index", "set_index"]) for aid, g in sets.groupby("activity_id")}
    order = {n: i for i, n in enumerate(EFFORT_LABELS)}
    run_efforts = {} if efforts is None else {
        aid: [[EFFORT_LABELS.get(e.name, e.name), int(e.elapsed_time_s), int(e.rank), "pr" if e.pr else "first" if e.first else ""]
              for e in sorted(g.itertuples(), key=lambda e: (order.get(e.name, 99), e.distance_m or 0))]
        for aid, g in efforts.groupby("activity_id")}
    run_splits = {} if splits is None else {
        aid: {u: [[round(float(x.distance_m or 0)), int(x.moving_time_s or 0), round(float(x.elevation_diff_m or 0), 1)]
                  for x in gu.itertuples()] for u, gu in g.groupby("unit")}
        for aid, g in splits.groupby("activity_id")}
    wt = units.wt
    out = []
    for r in acts.sort_values("date", ascending=False).itertuples():
        item = {"day": str(r.day), "type": r.sport_type, "cat": _category(r.sport_type), "label": sport_label(r.sport_type),
                "name": sport_label(r.sport_type) if public else r.name, "m": round(float(r.distance_m)),
                "s": int(r.moving_time_s or 0), "e": round(float(r.elevation_gain_m), 1)}
        if not public:
            item["id"] = int(r.id)
        if r.sport_type in RUN_TYPES:
            item["el"] = int(r.elapsed_time_s or 0)
            if r.cadence is not None and not pd.isna(r.cadence) and r.cadence > 0:
                item["cad"] = round(float(r.cadence) * 2)  # Strava reports one foot; steps per minute is double
            if r.id in run_splits:
                item["spl"] = run_splits[r.id]
            if r.id in run_efforts:
                item["be"] = run_efforts[r.id]
        g = by_activity.get(r.id)
        if g is not None:
            exercises, volume, n_sets, prs = [], 0.0, 0, 0
            for (_, name), x in g.groupby(["exercise_index", "exercise"], sort=True):
                rows = []
                for st in x.itertuples():
                    w = None if pd.isna(st.weight_kg) or not st.weight_kg else round(float(wt(st.weight_kg)), 1)
                    reps = None if pd.isna(st.reps) else int(st.reps)
                    dur = None if pd.isna(st.duration_s) else int(st.duration_s)
                    rows.append([w, reps, dur, SET_TYPES.get(st.set_type, "")])
                    if st.set_type != "warmup":
                        n_sets += 1
                        if w and reps:
                            volume += w * reps
                ex = {"name": name, "group": muscle_group(name), "sets": rows}
                d = lookup.get((name, r.day))
                if d is not None:
                    ex["e1rm"] = float(d.e1rm)
                    if not pd.isna(d.prev):
                        ex["prev"] = float(d.prev)
                    if not pd.isna(d.best_before) and d.e1rm > d.best_before:
                        ex["pr"] = True
                        prs += 1
                exercises.append(ex)
            item.update(ex=exercises, vol=round(volume), sets=n_sets, prs=prs)
        out.append(item)
    return out


def activity_log_js(log: list[dict]) -> str:
    """The log as a script, so the page can load it on demand even when opened from disk."""
    return "window.ACTIVITIES=" + json.dumps(log, separators=(",", ":"), default=str).replace("</", "<\\/") + ";\n"


# --- comparisons & highlights ------------------------------------------------------

def period_totals(acts: pd.DataFrame, sets: pd.DataFrame, units: Units, start: date, end: date) -> dict:
    a = acts[(acts["day"] >= start) & (acts["day"] <= end)]
    s = _working_sets(sets[(sets["day"] >= start) & (sets["day"] <= end)], units)
    return {
        "gym_sessions": int(a["sport_type"].isin(GYM_TYPES).sum()),
        "gym_volume": round(float(s["volume"].sum())),
        "gym_sets": int(len(s)),
        "run_dist": round(float(units.dist(a.loc[a["sport_type"].isin(RUN_TYPES), "distance_m"].sum())), 1),
        "hike_elev": round(float(units.elev(a.loc[a["sport_type"] == "Hike", "elevation_gain_m"].sum()))),
        "active_hours": round(float(a["moving_time_s"].sum()) / 3600, 1),
        "active_days": int(a["day"].nunique()),
    }


def comparisons(acts, sets, units, today: date) -> dict:
    """Month-to-date vs the same days last month, and year-to-date vs the same span last year."""
    mstart = today.replace(day=1)
    prev_mend = mstart - timedelta(days=1)
    prev_mstart = prev_mend.replace(day=1)
    prev_mcut = min(prev_mstart + (today - mstart), prev_mend)
    ystart = today.replace(month=1, day=1)
    try:
        prev_ycut = today.replace(year=today.year - 1)
    except ValueError:  # Feb 29
        prev_ycut = today.replace(year=today.year - 1, day=28)
    out = {}
    for key, cur, prev in (
        ("month", (mstart, today), (prev_mstart, prev_mcut)),
        ("year", (ystart, today), (ystart.replace(year=today.year - 1), prev_ycut)),
    ):
        c, p = period_totals(acts, sets, units, *cur), period_totals(acts, sets, units, *prev)
        out[key] = {"current": c, "previous": p, "change_pct": {k: _pct(c[k], p[k]) for k in c}}
    return out


# --- lifetime gym stats ------------------------------------------------------------

REP_RANGES = (("Strength (1-5 reps)", 1, 5), ("Hypertrophy (6-12)", 6, 12), ("Endurance (13+)", 13, 10_000))
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def gym_summary(acts: pd.DataFrame, sets: pd.DataFrame, units: Units, today: date, months: int = 24) -> dict:
    """Lifetime totals, session length, PR momentum, rep ranges and favourite training days."""
    gym = acts[acts["sport_type"].isin(GYM_TYPES)].copy()
    if gym.empty:
        return {"sessions": 0}
    ws = _working_sets(sets, units)
    mins = gym["moving_time_s"].where(gym["moving_time_s"] > 0, gym["elapsed_time_s"]).fillna(0) / 60
    gym["minutes"] = mins
    timed = gym[(gym["minutes"] >= 10) & (gym["minutes"] <= 300)]
    recent = timed[timed["day"] > today - timedelta(days=90)]
    earlier = timed[timed["day"] <= today - timedelta(days=90)]

    prs = personal_records(sets, units, date.min)
    pr_months = pd.Series([p["day"][:7] for p in prs], dtype=object).value_counts()
    month_index = [str(p) for p in pd.period_range(end=pd.Period(today, "M"), periods=months, freq="M")]
    gym["month"] = gym["date"].dt.to_period("M").astype(str)
    sessions_by_month = gym.groupby("month").size()

    last_year = ws[ws["day"] > today - timedelta(days=90)]
    ranges = [{"label": label, "sets": int(((last_year["reps"] >= lo) & (last_year["reps"] <= hi)).sum())}
              for label, lo, hi in REP_RANGES]
    year_gym = gym[gym["day"] > today - timedelta(days=364)]
    weekday = year_gym["date"].dt.day_of_week.value_counts().reindex(range(7), fill_value=0)
    return {
        "sessions": int(len(gym)),
        "first_day": str(gym["day"].min()),
        "total_volume": round(float(ws["volume"].sum())),
        "total_sets": int(len(ws)),
        "total_reps": int(ws["reps"].sum()),
        "total_hours": round(float(timed["minutes"].sum()) / 60),
        "avg_minutes_recent": round(float(recent["minutes"].mean())) if len(recent) else None,
        "avg_minutes_before": round(float(earlier["minutes"].mean())) if len(earlier) else None,
        "sets_per_session_recent": round(len(ws[ws["day"] > today - timedelta(days=90)]) / max(1, len(recent)), 1) if len(recent) else None,
        "prs_total": len(prs),
        "prs_this_year": sum(p["day"] >= str(today.replace(month=1, day=1)) for p in prs),
        "pr_months": {"months": month_index, "prs": [int(pr_months.get(m, 0)) for m in month_index],
                      "sessions": [int(sessions_by_month.get(m, 0)) for m in month_index]},
        "rep_ranges": ranges,
        "weekdays": {"labels": list(WEEKDAYS), "sessions": [int(x) for x in weekday]},
    }


def strength_gains(exercises: list[dict], min_sessions: int = 5, limit: int = 10) -> list[dict]:
    """Exercises with the biggest rise in estimated 1RM from the first session to the best one."""
    rows = [{"exercise": e["exercise"], "first": e["first_e1rm"], "best": e["best_e1rm"], "pct": e["all_time_change_pct"],
             "sessions": e["sessions"], "since": e["first"]}
            for e in exercises if e.get("best_e1rm") and e.get("all_time_change_pct") is not None and e["sessions"] >= min_sessions]
    return sorted(rows, key=lambda r: -r["pct"])[:limit]



def lift_board(sets: pd.DataFrame, units: Units, today: date, limit: int = 8, min_sessions: int = 5,
               active_days: int = 180, spark: int = 24) -> list[dict]:
    """The lifts you train most right now: estimated 1RM, all-time best, latest PR and a short trend.

    Lifts need `min_sessions` sessions overall and at least one in the last `active_days`, so
    abandoned exercises drop off. Ranked by sessions in that window, then all time.
    """
    ws = _working_sets(sets, units)
    if ws.empty:
        return []
    bests = _session_bests(ws)
    cutoff = today - timedelta(days=active_days)
    rows = []
    for name, g in bests.groupby("exercise"):
        if len(g) < min_sessions or g["day"].max() < cutoff:
            continue
        top_day = g.loc[g["e1rm"].idxmax(), "day"]  # first day the best was reached
        sets_that_day = ws[(ws["exercise"] == name) & (ws["day"] == top_day)]
        best_set = sets_that_day.loc[sets_that_day["e1rm"].idxmax()]
        last, prs = g.iloc[-1], g[g["pr"]]
        last_pr = prs["day"].max() if len(prs) else None
        sets_last = ws[(ws["exercise"] == name) & (ws["day"] == last["day"])]
        last_set = sets_last.loc[sets_last["e1rm"].idxmax()]
        rows.append({
            "exercise": name,
            "muscle_group": muscle_group(name),
            "sessions": int(len(g)),
            "recent_sessions": int((g["day"] >= cutoff).sum()),
            "best": float(g["e1rm"].max()),
            "best_day": str(top_day),
            "best_set": f"{best_set['w']:g} x {int(best_set['reps'])}",
            "last": float(last["e1rm"]),
            "last_day": str(last["day"]),
            "last_set": f"{last_set['w']:g} x {int(last_set['reps'])}",
            "last_weight": float(last_set["w"]),
            "to_pr": round(float(g["e1rm"].max() - last["e1rm"]), 1),
            "prs": int(len(prs)),
            "last_pr": str(last_pr) if last_pr is not None else None,
            "days_since_pr": (today - last_pr).days if last_pr is not None else None,
            "trend": [{"day": str(d), "e1rm": float(v), "pr": bool(p)}
                      for d, v, p in g[["day", "e1rm", "pr"]].tail(spark).itertuples(index=False)],
        })
    rows.sort(key=lambda r: (-r["recent_sessions"], -r["sessions"], r["exercise"]))
    return rows[:limit]

# --- across all sports ------------------------------------------------------------

def _category(sport_type: str) -> str:
    if sport_type in GYM_TYPES:
        return "Gym"
    if sport_type in RUN_TYPES:
        return "Running"
    if sport_type == "Hike":
        return "Hiking"
    if sport_type in CYCLE_TYPES:
        return "Cycling"
    return "Other"


def monthly_hours(acts: pd.DataFrame, today: date, months: int = 24) -> dict:
    """Hours moving per month, split into gym / running / hiking / cycling / other."""
    index = [str(p) for p in pd.period_range(end=pd.Period(today, "M"), periods=months, freq="M")]
    a = acts.copy()
    a["cat"] = a["sport_type"].map(_category)
    a["month"] = a["date"].dt.to_period("M").astype(str)
    piv = (a.pivot_table(index="month", columns="cat", values="moving_time_s", aggfunc="sum") / 3600).reindex(index).fillna(0)
    return {"months": index, "series": {c: [round(float(v), 1) for v in piv[c]] if c in piv else [0.0] * len(index)
                                        for c in ("Gym", "Running", "Hiking", "Cycling", "Other")}}


def yearly_summary(acts: pd.DataFrame, sets: pd.DataFrame, units: Units, today: date) -> list[dict]:
    """Totals for every calendar year, newest first (the current year runs to today)."""
    if acts.empty:
        return []
    out = []
    for year in range(today.year, acts["date"].dt.year.min() - 1, -1):
        start, end = date(year, 1, 1), min(date(year, 12, 31), today)
        t = period_totals(acts, sets, units, start, end)
        a = acts[(acts["day"] >= start) & (acts["day"] <= end)]
        t.update(year=year, partial=end < date(year, 12, 31), runs=int(a["sport_type"].isin(RUN_TYPES).sum()),
                 hikes=int((a["sport_type"] == "Hike").sum()))
        out.append(t)
    return out


def all_time_bests(acts: pd.DataFrame, sets: pd.DataFrame, units: Units, longest_streak: int,
                   streak_when: str = "hitting your target") -> list[dict]:
    """Records worth chasing: best week and month in the gym, biggest volume week, longest run, biggest climb."""
    out: list[dict] = []
    gym = acts[acts["sport_type"].isin(GYM_TYPES)].copy()
    if len(gym):
        gym["week"] = gym["day"].map(_week_start)
        wk = gym.groupby("week").size()
        best_wk = wk[wk == wk.max()].index.max()  # most recent week that ties the record
        out.append({"label": "Most gym sessions in a week", "value": int(wk.max()), "unit": "sessions", "when": f"week of {best_wk}"})
        gym["month"] = gym["date"].dt.to_period("M").astype(str)
        mo = gym.groupby("month").size()
        best_mo = mo[mo == mo.max()].index.max()
        out.append({"label": "Most gym sessions in a month", "value": int(mo.max()), "unit": "sessions", "when": best_mo})
        out.append({"label": "Longest weekly streak", "value": int(longest_streak), "unit": "weeks", "when": streak_when})
    ws = _working_sets(sets, units)
    if len(ws):
        ws["week"] = ws["day"].map(_week_start)
        vol = ws.groupby("week")["volume"].sum()
        out.append({"label": "Most volume in a week", "value": round(float(vol.max())), "unit": units.weight, "when": f"week of {vol.idxmax()}"})
        per = ws.groupby("activity_id")["volume"].sum()
        day = ws.loc[ws["activity_id"] == per.idxmax(), "day"].iloc[0]
        out.append({"label": "Most volume in one session", "value": round(float(per.max())), "unit": units.weight, "when": str(day)})
    runs = acts[acts["sport_type"].isin(RUN_TYPES) & (acts["distance_m"] > 0)]
    if len(runs):
        r = runs.loc[runs["distance_m"].idxmax()]
        out.append({"label": "Longest run", "value": round(float(units.dist(r["distance_m"])), 1), "unit": units.distance, "when": str(r["day"])})
        runs = runs.assign(month=runs["date"].dt.to_period("M").astype(str))
        m = runs.groupby("month")["distance_m"].sum()
        out.append({"label": "Biggest running month", "value": round(float(units.dist(m.max())), 1), "unit": units.distance, "when": m.idxmax()})
    hikes = acts[acts["sport_type"] == "Hike"]
    if len(hikes):
        h = hikes.loc[hikes["elevation_gain_m"].idxmax()]
        out.append({"label": "Biggest climb in one hike", "value": round(float(units.elev(h["elevation_gain_m"]))), "unit": units.elevation, "when": str(h["day"])})
    a = acts.assign(month=acts["date"].dt.to_period("M").astype(str))
    if len(a):
        hrs = a.groupby("month")["moving_time_s"].sum() / 3600
        out.append({"label": "Most active month", "value": round(float(hrs.max()), 1), "unit": "hours", "when": hrs.idxmax()})
    return out


def run_extras(acts: pd.DataFrame, units: Units, today: date, weeks: int = 26) -> dict:
    """Weekly distance and the fastest average pace at standard distances (whole-run averages)."""
    runs = acts[acts["sport_type"].isin(RUN_TYPES) & (acts["distance_m"] > 0) & (acts["moving_time_s"] > 0)].copy()
    start = _week_start(today) - timedelta(weeks=weeks - 1)
    week_index = [start + timedelta(weeks=i) for i in range(weeks)]
    runs["week"] = runs["day"].map(_week_start)
    dist = units.dist(runs.groupby("week")["distance_m"].sum()).reindex(week_index, fill_value=0)
    best = []
    for label, meters in (("1 mile", 1609.344), ("5K", 5000), ("10K", 10000), ("Half marathon", 21097.5), ("Marathon", 42195)):
        ok = runs[runs["distance_m"] >= meters * 0.98]
        if ok.empty:
            continue
        ok = ok.assign(sec_per_m=ok["moving_time_s"] / ok["distance_m"])
        r = ok.loc[ok["sec_per_m"].idxmin()]
        per_unit = 1609.344 if units.distance == "mi" else 1000.0
        best.append({"label": label, "pace_s": round(float(r["sec_per_m"] * per_unit)), "time_s": round(float(r["sec_per_m"] * meters)),
                     "day": str(r["day"]), "dist": round(float(units.dist(r["distance_m"])), 2), "count": int(len(ok))})
    return {"weekly": {"weeks": [str(w) for w in week_index], "dist": [round(float(d), 1) for d in dist]}, "best_paces": best}


def run_records(efforts: pd.DataFrame, today: date) -> dict:
    """Personal records from Strava's best efforts, with how each one improved over time."""
    if efforts.empty:
        return {"distances": [], "recent": []}
    out = []
    for name in [n for n in EFFORT_LABELS if n in set(efforts["name"])]:
        g = efforts[efforts["name"] == name]
        best = g.loc[g["elapsed_time_s"].idxmin()]
        progression = g[g["pr"] | g["first"]]
        out.append({
            "key": name, "label": EFFORT_LABELS[name], "distance_m": float(best["distance_m"]),
            "time_s": int(best["elapsed_time_s"]), "day": str(best["day"]), "count": int(len(g)),
            "prs": int(g["pr"].sum()),
            "first_time_s": int(g["elapsed_time_s"].iloc[0]),
            "points": [[str(d), int(t)] for d, t in zip(g["day"], g["elapsed_time_s"])],
            "progression": [[str(d), int(t)] for d, t in zip(progression["day"], progression["elapsed_time_s"])],
        })
    recent = efforts[efforts["pr"] & (efforts["day"] > today - timedelta(days=30))]
    recent = recent.sort_values("date").drop_duplicates("name", keep="last")  # newest PR per distance
    return {"distances": out, "recent": [{"label": EFFORT_LABELS.get(r.name, r.name), "time_s": int(r.elapsed_time_s), "day": str(r.day)}
                                         for r in recent.sort_values("date", ascending=False).itertuples()]}


def hike_climb_rate(acts: pd.DataFrame, units: Units, today: date) -> dict:
    """Vertical speed on hikes (elevation per moving hour): a good uphill fitness signal."""
    h = acts[(acts["sport_type"] == "Hike") & (acts["elevation_gain_m"] >= 100) & (acts["moving_time_s"] >= 1800)].copy()
    if h.empty:
        return {"count": 0}
    h["rate"] = units.elev(h["elevation_gain_m"]) / (h["moving_time_s"] / 3600)
    recent = h[h["day"] > today - timedelta(days=365)]
    before = h[h["day"] <= today - timedelta(days=365)]
    return {
        "count": int(len(h)),
        "points": [{"day": str(r["day"]), "rate": round(float(r["rate"])), "elev": round(float(units.elev(r["elevation_gain_m"]))),
                    "dist": round(float(units.dist(r["distance_m"])), 1)} for _, r in h.iterrows()],
        "recent_median": round(float(recent["rate"].median())) if len(recent) else None,
        "before_median": round(float(before["rate"].median())) if len(before) else None,
        "change_pct": _pct(recent["rate"].median(), before["rate"].median()) if len(recent) and len(before) else None,
    }


def highlights(data: dict, units: Units) -> list[dict]:
    """Short, specific lines for the top of the dashboard. kind: win | nudge | info."""
    out: list[dict] = []
    goals = data.get("goals", [])
    year_done = [g["label"] for g in goals if g.get("yearly") and g["yearly"]["done"] >= g["yearly"]["target"]]
    month_done = [g["label"] for g in goals if g.get("monthly") and g["monthly"]["done"] >= g["monthly"]["target"]]
    month_todo = [g for g in goals if g.get("monthly") and g["monthly"]["done"] < g["monthly"]["target"]]
    if year_done:
        out.append({"kind": "win", "text": f"Yearly goal reached: {', '.join(year_done)}."})
    if month_done:
        out.append({"kind": "win", "text": f"This month's goal done: {', '.join(month_done)}."})
    if month_todo:
        days = month_todo[0]["monthly"]["days_left"]
        need = ", ".join(f"{g['monthly']['left']} more {g['label'].lower()}" for g in month_todo)
        out.append({"kind": "nudge", "text": f"To hit this month's goals: {need} ({days} day{'s' if days != 1 else ''} left)."})
    c, plan = data["consistency"], data.get("plan")
    if plan:
        if plan["done"]:
            out.append({"kind": "win", "text": f"Weekly goals done. That's {plan['streak']} week{'s' if plan['streak'] != 1 else ''} in a row."})
        else:
            days = f"{plan['days_left']} day{'s' if plan['days_left'] != 1 else ''} left"
            lead = f"Keep your {plan['streak_before']}-week streak going" if plan["streak_before"] else "To hit this week's goals"
            out.append({"kind": "nudge", "text": f"{lead}: {plan['todo']} to go ({days})."})
        if plan["streak"] and plan["streak"] == plan["longest"] and plan["streak"] >= 3:
            out.append({"kind": "win", "text": f"{plan['streak']} weeks in a row is your longest streak yet."})
    elif c["this_week"] >= c["weekly_target"]:
        out.append({"kind": "win", "text": f"Weekly goal hit: {c['this_week']} gym sessions this week."})
    else:
        left = c["weekly_target"] - c["this_week"]
        out.append({"kind": "nudge", "text": f"{c['this_week']} of {c['weekly_target']} gym sessions this week. {left} to go."})
    if not plan and c["current_streak_weeks"] >= 2:
        out.append({"kind": "win", "text": f"{c['current_streak_weeks']}-week streak of hitting your target (best: {c['longest_streak_weeks']})."})
    if c["days_since_gym"] is not None and c["days_since_gym"] >= 4:
        out.append({"kind": "nudge", "text": f"{c['days_since_gym']} days since your last gym session."})
    under = [r for r in data["muscle_balance"]["groups"] if not r["minor"] and r["status"] in ("low", "none")]
    if under:
        r = under[0]
        out.append({"kind": "nudge", "text": f"{r['group']} is under target: {r['avg']:g} sets a week lately, aim for {r['target'][0]}+."})
    elif any(r["status"] != "none" for r in data["muscle_balance"]["groups"]):
        out.append({"kind": "win", "text": "Every major muscle group hit its weekly set target over the last 4 weeks."})
    for g, days in data["days_since_group"].items():
        if 10 <= days <= 60:
            out.append({"kind": "nudge", "text": f"{days} days since you trained {g.lower()}."})
            break
    for pr in data["runs"].get("records", {}).get("recent", [])[:2]:
        t = pr["time_s"]
        clock = f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"
        out.append({"kind": "win", "text": f"New {pr['label']} running PR: {clock} on {pr['day']}."})
    for pr in data["recent_prs"][:3]:
        out.append({"kind": "win", "text": f"New PR on {pr['exercise']}: estimated 1RM {pr['e1rm']:g} {units.weight} (+{pr['gain_pct']:g}%) on {pr['day']}."})
    ytd = data["compare"]["year"]
    for key, label in (("gym_sessions", "gym sessions"), ("run_dist", f"{units.distance} run"), ("hike_elev", f"{units.elevation} climbed")):
        cur, chg = ytd["current"][key], ytd["change_pct"][key]
        if cur and chg is not None and chg > 0:
            out.append({"kind": "win", "text": f"{cur:,.0f} {label} this year, up {chg:g}% on where you were this time last year."})
    g = data["gym"]
    if g.get("sessions"):
        step = 100 if g["sessions"] >= 200 else 50
        nxt = (g["sessions"] // step + 1) * step
        if nxt - g["sessions"] <= 10:
            out.append({"kind": "nudge", "text": f"{nxt - g['sessions']} more sessions to reach {nxt:,} gym sessions."})
        if g["prs_this_year"]:
            out.append({"kind": "win", "text": f"{g['prs_this_year']} personal records set so far this year."})
        pm = g["pr_months"]["sessions"]
        if len(pm) > 1 and pm[-1] and pm[-1] >= max(pm[:-1]):
            out.append({"kind": "win", "text": f"{pm[-1]} gym sessions this month, your best month in the last two years."})
    hc = data["hikes"].get("climb_rate", {})
    if hc.get("change_pct") and hc["change_pct"] > 0:
        out.append({"kind": "win", "text": f"You climb faster on hikes: {hc['recent_median']:,} {units.elevation}/hour this year, up {hc['change_pct']:g}% on before."})
    improving = [e for e in data["exercises"] if e.get("change_pct") and e["change_pct"] > 0]
    improving.sort(key=lambda e: -e["change_pct"])
    if improving:
        e = improving[0]
        out.append({"kind": "win", "text": f"Biggest 90-day gain: {e['exercise']} est. 1RM up {e['change_pct']:g}%."})
    return out


def redact(data: dict) -> dict:
    """Strip what could identify places or health details before publishing.

    Activity titles often name the trail or neighbourhood ("Mission Peak"),
    so they become generic labels. Nothing else in the output carries GPS,
    times of day or account details.
    """
    for r in data["runs"].get("runs", []):
        r["name"] = "Run"
    for i, h in enumerate(data["hikes"].get("biggest", []), 1):
        h["name"] = f"Hike #{i}"
    for s in data["other"].get("sports", []):
        s["longest"]["name"] = s["label"]
    data["public"] = True
    return data


def build(conn: sqlite3.Connection, today: date | None = None, system: str = "imperial",
          weekly_target: int = 3, weeks: int = 26, goals: dict | None = None) -> dict:
    from stravadash import sports
    today = today or date.today()
    weekly_goals = (goals or {}).get("weekly", {})
    if weekly_goals.get("gym"):
        weekly_target = weekly_goals["gym"]  # one gym target for the whole dashboard
    acts = load_activities(conn)
    sets = load_sets(conn)
    units = Units.for_system(system, detect_weight_unit(sets))
    data = {
        "today": str(today),
        "units": units.__dict__,
        "totals": {
            "activities": int(len(acts)),
            "by_sport": {k: int(v) for k, v in acts["sport_type"].value_counts().items()},
            "first_day": str(acts["day"].min()) if len(acts) else None,
        },
        "consistency": consistency(acts, today, weekly_target),
        "weekly": weekly_gym(acts, sets, units, weeks, today),
        "exercises": exercise_table(sets, units, today),
        "recent_prs": personal_records(sets, units, today - timedelta(days=30)),
        "days_since_group": days_since_by_group(sets, today) if len(sets) else {},
        "muscle_balance": muscle_balance(sets, today),
        "runs": run_stats(acts, units, today),
        "hikes": hike_stats(acts, units),
        "other": other_sports(acts, units),
        "compare": comparisons(acts, sets, units, today),
    }
    data["gym"] = gym_summary(acts, sets, units, today)
    data["strength_gains"] = strength_gains(data["exercises"])
    data["lifts"] = lift_board(sets, units, today)
    data["years"] = yearly_summary(acts, sets, units, today)
    data["plan"] = sports.weekly_plan(acts, weekly_goals, today)
    if data["plan"]:
        data["bests"] = all_time_bests(acts, sets, units, data["plan"]["longest"], "hitting every weekly goal")
    else:
        data["bests"] = all_time_bests(acts, sets, units, data["consistency"]["longest_streak_weeks"])
    data["monthly_hours"] = monthly_hours(acts, today)
    data["runs"].update(run_extras(acts, units, today, weeks) if data["runs"]["count"] else {})
    if data["runs"]["count"]:
        data["runs"]["records"] = run_records(load_efforts(conn), today)
    if data["hikes"]["count"]:
        data["hikes"]["climb_rate"] = hike_climb_rate(acts, units, today)
    data["sports"] = {k: sports.sport_block(acts, k, units, today, weeks) for k in ("gym", "run", "hike", "ride")}
    data["goals"] = sports.goal_progress(acts, goals or {}, today)
    data["highlights"] = highlights(data, units)
    return data
