"""Goals and the shared per-sport layout (Running, Hiking, Cycling, plus gym counts).

Every sport tab is built from the same blocks: headline tiles, goal progress,
this year vs past years, weekly and monthly volume, a fitness trend, records
and patterns. Distances use the display units; times are seconds.
"""

from __future__ import annotations

import calendar
import tomllib
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from stravadash.analysis import CYCLE_TYPES, GYM_TYPES, RUN_TYPES, Units, _pct, _week_start, sport_label

HIKE_TYPES = {"Hike"}
SPORTS = {"gym": GYM_TYPES, "run": RUN_TYPES, "hike": HIKE_TYPES, "ride": CYCLE_TYPES, "tennis": {"Tennis"}}
GOAL_LABELS = {"gym": "Gym", "run": "Runs", "hike": "Hikes", "ride": "Rides", "tennis": "Tennis"}
EVEREST_M = 8848.86


# --- goals ----------------------------------------------------------------------

def load_goals(path: Path | str | None) -> dict:
    """Read goals.toml: [weekly], [yearly] and [monthly] tables of activity counts per sport."""
    if not path or not Path(path).exists():
        return {}
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    return {period: {str(k): int(v) for k, v in (raw.get(period) or {}).items() if int(v) > 0}
            for period in ("weekly", "yearly", "monthly")}


def _types_for(key: str) -> set[str]:
    return SPORTS.get(key, {key})  # an unknown key is read as a Strava sport type, e.g. "Swim"


def goal_progress(acts: pd.DataFrame, goals: dict, today: date) -> list[dict]:
    """Done vs target for each goal, where you should be by today, and recent months against the monthly goal."""
    keys = list(dict.fromkeys([*goals.get("yearly", {}), *goals.get("monthly", {})]))
    ystart = today.replace(month=1, day=1)
    year_days = 366 if calendar.isleap(today.year) else 365
    year_frac = ((today - ystart).days + 1) / year_days
    mstart = today.replace(day=1)
    month_days = calendar.monthrange(today.year, today.month)[1]
    month_frac = today.day / month_days
    out = []
    for key in keys:
        a = acts[acts["sport_type"].isin(_types_for(key))]
        item = {"key": key, "label": GOAL_LABELS.get(key, sport_label(key))}
        yt = goals.get("yearly", {}).get(key)
        if yt:
            done = int((a["day"] >= ystart).sum())
            last_year = int(((a["day"] >= ystart.replace(year=today.year - 1)) & (a["day"] < ystart)).sum())
            expected = yt * year_frac
            item["yearly"] = {"target": yt, "done": done, "expected": round(expected, 1),
                              "ahead": round(done - expected, 1), "projected": round(done / year_frac),
                              "left": max(0, yt - done), "last_year": last_year,
                              "weeks_left": round((year_days - (today - ystart).days - 1) / 7, 1)}
        mt = goals.get("monthly", {}).get(key)
        if mt:
            months = pd.period_range(end=pd.Period(today, "M"), periods=12, freq="M")
            counts = a.assign(m=a["date"].dt.to_period("M")).groupby("m").size()
            hist = [int(counts.get(m, 0)) for m in months]
            streak = 0
            for n in reversed(hist[:-1]):  # completed months only
                if n < mt:
                    break
                streak += 1
            if hist[-1] >= mt:
                streak += 1
            item["monthly"] = {"target": mt, "done": int((a["day"] >= mstart).sum()), "expected": round(mt * month_frac, 1),
                               "left": max(0, mt - int((a["day"] >= mstart).sum())), "days_left": month_days - today.day,
                               "months": [str(m) for m in months], "history": hist, "streak": streak,
                               "hit_12": sum(n >= mt for n in hist[:-1])}
        out.append(item)
    return out


NOUNS = {"gym": ("gym session", "gym sessions"), "run": ("run", "runs"), "hike": ("hike", "hikes"),
         "ride": ("ride", "rides"), "tennis": ("tennis session", "tennis sessions")}


def _noun(key: str, n: int) -> str:
    one, many = NOUNS.get(key, (f"{sport_label(key).lower()} session", f"{sport_label(key).lower()} sessions"))
    return f"{n} {one if n == 1 else many}"


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def weekly_plan(acts: pd.DataFrame, weekly: dict, today: date, history: int = 12) -> dict | None:
    """The [weekly] goals as one plan: this week's progress and the streak of weeks where every target was hit.

    Weeks run Monday to Sunday. The current week joins the streak once it's done;
    until then the streak still stands on the weeks before it.
    """
    if not weekly:
        return None
    this_wk = _week_start(today)
    counts: dict[str, dict] = {}
    for key in weekly:
        a = acts[acts["sport_type"].isin(_types_for(key))]
        counts[key] = pd.Series([_week_start(d) for d in a["day"]], dtype=object).value_counts().to_dict()

    def hit(wk) -> bool:
        return all(counts[k].get(wk, 0) >= t for k, t in weekly.items())

    prev = 0
    wk = this_wk - timedelta(weeks=1)
    while hit(wk):
        prev += 1
        wk -= timedelta(weeks=1)
    done = hit(this_wk)
    current = prev + done

    first = min((w for c in counts.values() for w in c), default=this_wk)
    longest = run = 0
    wk = first
    while wk <= this_wk:
        run = run + 1 if hit(wk) else 0
        longest = max(longest, run)
        wk += timedelta(weeks=1)

    items = [{"key": k, "label": GOAL_LABELS.get(k, sport_label(k)), "target": t,
              "done": int(counts[k].get(this_wk, 0))} for k, t in weekly.items()]
    todo = [_noun(i["key"], i["target"] - i["done"]) for i in items if i["done"] < i["target"]]
    weeks = [this_wk - timedelta(weeks=i) for i in range(history - 1, -1, -1)]
    return {
        "items": items,
        "week_start": str(this_wk),
        "days_left": 7 - today.weekday(),  # today included
        "done": done,
        "todo": _join(todo) if todo else "",
        "streak": current,
        "streak_before": prev,  # what's at stake this week
        "longest": longest,
        "hit_weeks": sum(hit(w) for w in weeks[:-1]),
        "history": [{"week": str(w), "hit": hit(w), "counts": {k: int(counts[k].get(w, 0)) for k in weekly}} for w in weeks],
    }


# --- the shared sport block ----------------------------------------------------------------

def _frame(acts: pd.DataFrame, types: set[str], units: Units) -> pd.DataFrame:
    a = acts[acts["sport_type"].isin(types)].copy()
    a["dist"] = units.dist(a["distance_m"])
    a["elev"] = units.elev(a["elevation_gain_m"])
    a["hours"] = a["moving_time_s"] / 3600
    return a


def _totals(a: pd.DataFrame) -> dict:
    return {"n": int(len(a)), "dist": round(float(a["dist"].sum()), 1), "elev": round(float(a["elev"].sum())),
            "hours": round(float(a["hours"].sum()), 1)}


def _week_streaks(days, today: date) -> tuple[int, int]:
    """Weeks in a row with at least one activity (the current week counts once it has one)."""
    weeks = {_week_start(d) for d in days}
    cur, wk = 0, _week_start(today)
    if wk in weeks:
        cur = 1
    wk -= timedelta(weeks=1)
    while wk in weeks:
        cur += 1
        wk -= timedelta(weeks=1)
    longest = run = 0
    if weeks:
        wk = min(weeks)
        while wk <= _week_start(today):
            run = run + 1 if wk in weeks else 0
            longest = max(longest, run)
            wk += timedelta(weeks=1)
    return cur, longest


def _record(key, label, a, col, better, fmt, unit="", min_filter=None) -> dict | None:
    """Best value of `col`, every value over time, and the steps where the record improved."""
    g = a if min_filter is None else a[min_filter(a)]
    g = g[g[col].notna() & (g[col] > 0)].sort_values("date")
    if g.empty:
        return None
    vals = g[col].astype(float)
    best_so_far = vals.cummin() if better == "low" else vals.cummax()
    improved = (vals == best_so_far) & (vals != best_so_far.shift(1))
    idx = vals.idxmin() if better == "low" else vals.idxmax()
    rnd = 0 if fmt in ("time", "elev", "rate") else 1 if fmt in ("dist", "hours") else 2
    return {
        "key": key, "label": label, "fmt": fmt, "unit": unit, "better": better,
        "value": round(float(g.loc[idx, col]), rnd), "day": str(g.loc[idx, "day"]), "count": int(len(g)),
        "first": round(float(vals.iloc[0]), rnd), "prs": int(improved.sum()) - 1,
        "points": [[str(d), round(float(v), rnd)] for d, v in zip(g["day"], vals)],
        "progression": [[str(d), round(float(v), rnd)] for d, v in zip(g.loc[improved, "day"], vals[improved])],
    }


DIST_BUCKETS = {  # upper bounds in mi / km
    "run": ([3, 5, 8, 13], [5, 8, 13, 21]),
    "hike": ([4, 7, 10, 14], [6, 11, 16, 22]),
    "ride": ([10, 25, 50, 75], [15, 40, 80, 120]),
}


def sport_block(acts: pd.DataFrame, kind: str, units: Units, today: date, weeks: int = 26, months: int = 24) -> dict:
    a = _frame(acts, SPORTS[kind], units)
    if a.empty:
        return {"count": 0}
    ystart = today.replace(month=1, day=1)
    try:
        prev_cut = today.replace(year=today.year - 1)
    except ValueError:
        prev_cut = today.replace(year=today.year - 1, day=28)
    this_year = a[a["day"] >= ystart]
    prev = a[(a["day"] >= ystart.replace(year=today.year - 1)) & (a["day"] <= prev_cut)]
    cur_streak, best_streak = _week_streaks(a["day"], today)
    t_year, t_prev = _totals(this_year), _totals(prev)
    out: dict = {
        "count": int(len(a)),
        "first_day": str(a["day"].min()),
        "last_day": str(a["day"].max()),
        "days_since": (today - a["day"].max()).days,
        "week": _totals(a[a["day"] >= _week_start(today)]),
        "month": _totals(a[a["day"] >= today.replace(day=1)]),
        "year": t_year, "prev_year": t_prev,
        "year_change": {k: _pct(t_year[k], t_prev[k]) for k in t_year},
        "all": _totals(a),
        "streak": cur_streak, "longest_streak": best_streak,
    }

    # This year vs past years: running totals by day of year, one point per active day.
    yoy = {}
    for year in sorted(set(a["date"].dt.year))[-5:]:
        y = a[a["date"].dt.year == year].groupby("day").agg(n=("id", "count"), dist=("dist", "sum"), elev=("elev", "sum"),
                                                             hours=("hours", "sum")).cumsum()
        yoy[str(year)] = [[d.timetuple().tm_yday, int(r["n"]), round(float(r["dist"]), 1), round(float(r["elev"])),
                           round(float(r["hours"]), 1)] for d, r in y.iterrows()]
    out["yoy"] = yoy

    # Weekly and monthly volume.
    wstart = _week_start(today) - timedelta(weeks=weeks - 1)
    widx = [wstart + timedelta(weeks=i) for i in range(weeks)]
    w = a.assign(week=a["day"].map(_week_start)).groupby("week").agg(n=("id", "count"), dist=("dist", "sum"),
                                                                       elev=("elev", "sum"), hours=("hours", "sum")).reindex(widx, fill_value=0)
    midx = pd.period_range(end=pd.Period(today, "M"), periods=months, freq="M")
    m = a.assign(m=a["date"].dt.to_period("M")).groupby("m").agg(n=("id", "count"), dist=("dist", "sum"), elev=("elev", "sum"),
                                                                    hours=("hours", "sum")).reindex(midx, fill_value=0)
    vol = lambda df: {"n": [int(x) for x in df["n"]], "dist": [round(float(x), 1) for x in df["dist"]],
                      "elev": [round(float(x)) for x in df["elev"]], "hours": [round(float(x), 1) for x in df["hours"]]}
    out["weekly"] = {"labels": [str(x) for x in widx], **vol(w)}
    out["monthly"] = {"labels": [str(x) for x in midx], **vol(m)}

    # Patterns.
    lows = DIST_BUCKETS.get(kind, ([], []))[0 if units.distance == "mi" else 1]
    edges = [0, *lows, float("inf")]
    labels = [f"{edges[i]:g}–{edges[i + 1]:g}" if edges[i + 1] != float("inf") else f"{edges[i]:g}+" for i in range(len(edges) - 1)]
    has_dist = bool((a["dist"] > 0.05).any())
    out["patterns"] = {
        "weekday": [int(x) for x in a["date"].dt.day_of_week.value_counts().reindex(range(7), fill_value=0)],
        "month": [int(x) for x in a["date"].dt.month.value_counts().reindex(range(1, 13), fill_value=0)],
        "dist_buckets": {"labels": labels, "counts": [int(x) for x in pd.cut(a.loc[a["dist"] > 0.05, "dist"], edges, labels=labels, right=False).value_counts().reindex(labels, fill_value=0)]} if has_dist and lows else None,
    }

    # Kind-specific trend, records and extras.
    unit_h = f"{units.distance}/h"
    min_dist = 1.0 if units.distance == "mi" else 1.6
    if kind == "run":
        r = a[(a["dist"] >= min_dist) & (a["moving_time_s"] > 0)].assign(pace=lambda x: x["moving_time_s"] / x["dist"])
        out["trend"] = {"metric": "pace", "label": f"Pace (min/{units.distance})", "better": "low",
                        "points": [[str(d), round(float(v))] for d, v in zip(r["day"], r["pace"])]}
        recs = [_record("longest", "Longest run", a, "dist", "high", "dist", units.distance),
                _record("longest_time", "Longest time", a, "moving_time_s", "high", "time")]
    elif kind == "hike":
        h = a[(a["elevation_gain_m"] >= 100) & (a["moving_time_s"] >= 1800)].assign(rate=lambda x: x["elev"] / x["hours"])
        out["trend"] = {"metric": "rate", "label": f"Climb speed ({units.elevation}/h)", "better": "high",
                        "points": [[str(d), round(float(v))] for d, v in zip(h["day"], h["rate"])]}
        a = a.assign(rate=(a["elev"] / a["hours"]).where((a["elevation_gain_m"] >= 100) & (a["moving_time_s"] >= 1800)),
                     steep=(a["elev"] / a["dist"]).where(a["dist"] >= 1))
        recs = [_record("climb", "Biggest climb", a, "elev", "high", "elev", units.elevation),
                _record("longest", "Longest hike", a, "dist", "high", "dist", units.distance),
                _record("longest_time", "Longest time", a, "moving_time_s", "high", "time"),
                _record("rate", "Fastest climb", a, "rate", "high", "rate", f"{units.elevation}/h"),
                _record("steep", "Steepest hike", a, "steep", "high", "rate", f"{units.elevation}/{units.distance}")]
        out["everests"] = round(float(a["elevation_gain_m"].sum()) / EVEREST_M, 1)
        out["everests_year"] = round(float(this_year["elevation_gain_m"].sum()) / EVEREST_M, 2)
        steep = a["steep"].dropna()
        out["avg_steepness"] = round(float(a.loc[a["dist"] >= 1, "elev"].sum() / a.loc[a["dist"] >= 1, "dist"].sum())) if len(steep) else None
    elif kind == "ride":
        long_enough = 10 if units.distance == "mi" else 16
        r = a[(a["dist"] >= 3) & (a["moving_time_s"] > 0)].assign(speed=lambda x: x["dist"] / x["hours"])
        out["trend"] = {"metric": "speed", "label": f"Average speed ({unit_h})", "better": "high",
                        "points": [[str(d), round(float(v), 1)] for d, v in zip(r["day"], r["speed"])]}
        a = a.assign(speed=(a["dist"] / a["hours"]).where((a["dist"] >= long_enough) & (a["moving_time_s"] > 0)))
        recs = [_record("longest", "Longest ride", a, "dist", "high", "dist", units.distance),
                _record("climb", "Biggest climb", a, "elev", "high", "elev", units.elevation),
                _record("speed", f"Fastest ride ({long_enough}+ {units.distance})", a, "speed", "high", "speed", unit_h),
                _record("longest_time", "Longest time", a, "moving_time_s", "high", "time")]
        out["eddington"] = eddington(a.groupby("day")["dist"].sum())
        kinds = a.assign(kind=a["sport_type"].map(lambda s: "Indoor" if s == "VirtualRide" else "E-bike" if "EBike" in s or "EMountain" in s else "Outdoor"))
        out["types"] = [{"label": k, "n": int(len(g)), "dist": round(float(g["dist"].sum()), 1), "hours": round(float(g["hours"].sum()), 1)}
                        for k, g in kinds.groupby("kind")]
        if "average_watts" in a and a["average_watts"].notna().any():
            pw = a[a["average_watts"].notna() & (a["average_watts"] > 0)]
            out["power"] = {"rides": int(len(pw)), "avg_watts": round(float(pw["average_watts"].mean())),
                            "best_watts": round(float(pw["average_watts"].max())),
                            "kj": round(float(a["kilojoules"].fillna(0).sum())) if "kilojoules" in a else None}
    else:
        recs = []
    out["records"] = [r for r in recs if r]
    return out


def eddington(daily: pd.Series) -> dict:
    """Largest E such that you have ridden at least E (mi/km) on E different days, and what the next level needs."""
    v = sorted((float(x) for x in daily if x > 0), reverse=True)
    e = 0
    for i, d in enumerate(v, 1):
        if d >= i:
            e = i
        else:
            break
    nxt = e + 1
    have = sum(d >= nxt for d in v)
    return {"e": e, "next": nxt, "need": max(0, nxt - have)}
