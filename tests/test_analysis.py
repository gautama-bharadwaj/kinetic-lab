from datetime import date

import pytest

from stravadash import analysis
from stravadash.demo import populate
from stravadash.hevy_parser import parse_description
from stravadash.store import Store

TODAY = date(2026, 11, 11)  # a Wednesday


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    store = Store(tmp_path_factory.mktemp("d") / "db.sqlite")
    populate(store, today=TODAY)
    return analysis.build(store.conn, today=TODAY)


def gym(store, i, day, desc):
    store.save_detail({"id": i, "name": "Gym", "sport_type": "WeightTraining", "start_date": f"{day}T18:00:00Z",
                       "start_date_local": f"{day}T18:00:00Z", "description": desc})
    store.replace_gym_sets(i, parse_description(desc))


def test_epley():
    assert analysis.epley_1rm(100, 1) == 100
    assert analysis.epley_1rm(100, 10) == pytest.approx(133.33, abs=0.01)


def test_build_shapes(demo):
    assert demo["units"]["weight"] == "lb"
    assert len(demo["weekly"]["weeks"]) == 26 == len(demo["weekly"]["sessions"])
    assert demo["exercises"][0]["sessions"] > 50
    assert demo["runs"]["count"] > 10 and demo["hikes"]["count"] > 10
    assert {h["kind"] for h in demo["highlights"]} <= {"win", "nudge", "info"}
    assert demo["highlights"]


def test_progress_and_prs(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    with store.transaction():
        gym(store, 1, "2026-06-01", "Bench Press (Barbell)\nSet 1: 95 lbs x 10 [Warm-up]\nSet 2: 135 lbs x 5\n")
        gym(store, 2, "2026-10-20", "Bench Press (Barbell)\nSet 1: 155 lbs x 5\nSet 2: 145 lbs x 8\n")
        gym(store, 3, "2026-11-10", "Bench Press (Barbell)\nSet 1: 150 lbs x 5\nPlank\nSet 1: 60s\n")
    data = analysis.build(store.conn, today=TODAY)
    bench = next(e for e in data["exercises"] if e["exercise"] == "Bench Press (Barbell)")
    assert bench["best_set"] == "145 lb x 8"  # 145x8 (e1RM 183.7) beats 155x5 (180.8)
    assert bench["change_pct"] > 0  # vs June
    prs = data["recent_prs"]
    assert [p["day"] for p in prs] == ["2026-10-20"]  # Nov 10 wasn't a PR; June is outside 30 days
    plank = next(e for e in data["exercises"] if e["exercise"] == "Plank")
    assert plank["best_duration_s"] == 60
    assert data["consistency"]["this_week"] == 1 and data["consistency"]["days_since_gym"] == 1


def test_streaks(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    days = ["2026-10-27", "2026-10-29", "2026-10-31", "2026-11-03", "2026-11-05", "2026-11-07", "2026-11-10"]
    with store.transaction():
        for i, d in enumerate(days):
            gym(store, i + 1, d, "Squat (Barbell)\nSet 1: 185 lbs x 5\n")
    c = analysis.build(store.conn, today=TODAY, weekly_target=3)["consistency"]
    assert c["current_streak_weeks"] == 2 and c["longest_streak_weeks"] == 2 and c["this_week"] == 1


def test_empty_database(tmp_path):
    data = analysis.build(Store(tmp_path / "db.sqlite").conn, today=TODAY)
    assert data["exercises"] == [] and data["runs"] == {"count": 0}


def test_metric_units(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    with store.transaction():
        store.upsert_summary({"id": 1, "name": "Run", "sport_type": "Run", "start_date": "2026-11-01T07:00:00Z",
                              "start_date_local": "2026-11-01T07:00:00Z", "distance": 10000, "moving_time": 3000})
    mi = analysis.build(store.conn, today=TODAY)["runs"]
    km = analysis.build(store.conn, today=TODAY, system="metric")["runs"]
    assert km["total_dist"] == 10.0 and mi["total_dist"] == 6.2
    assert km["runs"][0]["pace_s"] == 300  # 5:00 /km


def test_units_query_param(tmp_path):
    from stravadash.web import create_app
    db = tmp_path / "db.sqlite"
    populate(Store(db), today=TODAY)
    client = create_app(db, today=TODAY).test_client()
    assert client.get("/api/summary?units=metric").get_json()["units"]["distance"] == "km"
    assert client.get("/api/summary").get_json()["units"]["distance"] == "mi"
    assert client.get("/?units=metric").status_code == 200
    acts = client.get("/activities.js")
    assert acts.mimetype == "text/javascript" and b"Mission Peak" in acts.data  # local view keeps titles


def test_other_sports(demo):
    o = demo["other"]
    labels = {s["label"] for s in o["sports"]}
    assert "Tennis" in labels
    assert not labels & {"Running", "Run", "Hike", "Weight training", "Cycling", "Indoor cycling"}  # cycling has its own tab
    tennis = next(s for s in o["sports"] if s["label"] == "Tennis")
    assert tennis["dist"] is None and tennis["count"] == sum(y["count"] for y in tennis["yearly"])


def test_redact_removes_names(tmp_path):
    import json
    store = Store(tmp_path / "db.sqlite")
    populate(store, today=TODAY)
    data = analysis.redact(analysis.build(store.conn, today=TODAY))
    text = json.dumps(data, default=str)
    for place in ("Mission Peak", "Mt Tam", "Bay trail", "Tahoe", "Morning Run"):
        assert place not in text
    assert "heart" not in data and "heartrate" not in text


def test_gym_summary_and_gains(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    with store.transaction():
        for i, (day, w) in enumerate([("2026-01-05", 135), ("2026-02-02", 145), ("2026-03-02", 140),
                                       ("2026-06-01", 155), ("2026-11-09", 165)], 1):
            gym(store, i, day, f"Bench Press (Barbell)\nSet 1: 95 lbs x 10 [Warm-up]\nSet 2: {w} lbs x 5\nSet 3: {w} lbs x 5\n")
    data = analysis.build(store.conn, today=TODAY)
    g = data["gym"]
    assert g["sessions"] == 5 and g["total_sets"] == 10 and g["total_reps"] == 50
    assert g["total_volume"] == (135 + 145 + 140 + 155 + 165) * 10
    assert g["prs_total"] == 3 and g["prs_this_year"] == 3  # Feb, Jun, Nov; Mar was lighter
    assert sum(g["pr_months"]["prs"]) == 3 and g["pr_months"]["months"][-1] == "2026-11"
    assert g["rep_ranges"][0]["sets"] == 2  # only the Nov session is inside 90 days
    assert sum(g["weekdays"]["sessions"]) == 5 and g["weekdays"]["sessions"][0] == 5  # all Mondays
    gain = data["strength_gains"][0]
    assert gain["exercise"] == "Bench Press (Barbell)" and gain["pct"] == pytest.approx(22.2, abs=0.1)
    labels = {b["label"]: b for b in data["bests"]}
    assert labels["Most volume in one session"]["value"] == 1650


def test_years_and_monthly_hours(demo):
    years = demo["years"]
    assert years[0]["year"] == TODAY.year and years[0]["partial"] and not years[1]["partial"]
    assert sum(y["gym_sessions"] for y in years) == demo["gym"]["sessions"]
    mh = demo["monthly_hours"]
    assert len(mh["months"]) == 24 and set(mh["series"]) == {"Gym", "Running", "Hiking", "Cycling", "Other"}


def test_run_extras_and_climb_rate(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    with store.transaction():
        store.upsert_summary({"id": 1, "name": "Run", "sport_type": "Run", "start_date": "2026-11-10T07:00:00Z",
                              "start_date_local": "2026-11-10T07:00:00Z", "distance": 10000, "moving_time": 3000})
        store.upsert_summary({"id": 2, "name": "Run", "sport_type": "Run", "start_date": "2026-11-03T07:00:00Z",
                              "start_date_local": "2026-11-03T07:00:00Z", "distance": 5000, "moving_time": 1400})
        store.upsert_summary({"id": 3, "name": "Peak", "sport_type": "Hike", "start_date": "2026-10-03T09:00:00Z",
                              "start_date_local": "2026-10-03T09:00:00Z", "distance": 10000, "moving_time": 7200,
                              "total_elevation_gain": 800})
    data = analysis.build(store.conn, today=TODAY, system="metric")
    best = {b["label"]: b for b in data["runs"]["best_paces"]}
    assert best["5K"]["pace_s"] == 280 and best["5K"]["time_s"] == 1400
    assert best["10K"]["pace_s"] == 300 and "Half marathon" not in best
    assert data["runs"]["weekly"]["dist"][-1] == 10.0
    assert data["hikes"]["climb_rate"]["points"][0]["rate"] == 400


def test_activity_log(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    with store.transaction():
        gym(store, 1, "2026-10-01", "Bench Press (Barbell)\nSet 1: 95 lbs x 10 [Warm-up]\nSet 2: 135 lbs x 5\n")
        gym(store, 2, "2026-11-01", "Bench Press (Barbell)\nSet 1: 145 lbs x 5 [Failure]\nPull Up\nSet 1: 8 reps\n")
        store.upsert_summary({"id": 3, "name": "Mission Peak", "sport_type": "Hike", "start_date": "2026-11-05T09:00:00Z",
                              "start_date_local": "2026-11-05T09:00:00Z", "distance": 9000, "moving_time": 9000,
                              "total_elevation_gain": 650})
    acts, sets = analysis.load_activities(store.conn), analysis.load_sets(store.conn)
    log = analysis.activity_log(acts, sets, "lb", public=True)
    assert [a["day"] for a in log] == ["2026-11-05", "2026-11-01", "2026-10-01"]
    assert log[0]["name"] == "Hiking" and "id" not in log[0] and log[0]["e"] == 650
    session = log[1]
    bench, pull = session["ex"]
    assert bench["sets"] == [[145.0, 5, None, "F"]] and bench["pr"] and bench["prev"] == 157.5
    assert pull["sets"] == [[None, 8, None, ""]] and "e1rm" not in pull
    assert session["sets"] == 2 and session["vol"] == 725 and session["prs"] == 1
    assert log[2]["ex"][0]["sets"][0][3] == "W" and "pr" not in log[2]["ex"][0]
    private = analysis.activity_log(acts, sets, "lb", public=False)
    assert private[0]["name"] == "Mission Peak" and private[0]["id"] == 3
    assert "Mission Peak" not in analysis.activity_log_js(log)


def run(store, i, day, meters, secs, efforts=(), splits=()):
    store.save_detail({"id": i, "name": "Run", "sport_type": "Run", "start_date": f"{day}T07:00:00Z",
                       "start_date_local": f"{day}T07:00:00Z", "distance": meters, "moving_time": secs,
                       "elapsed_time": secs + 90, "average_cadence": 82,
                       "best_efforts": [{"name": n, "distance": d, "elapsed_time": t, "moving_time": t} for n, d, t in efforts],
                       "splits_metric": [{"split": k + 1, "distance": 1000, "moving_time": t, "elevation_difference": 2}
                                         for k, t in enumerate(splits)]})


def test_run_records_and_detail(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    with store.transaction():
        run(store, 1, "2026-03-01", 5000, 1650, [("1k", 1000, 320), ("5k", 5000, 1650)])
        run(store, 2, "2026-06-01", 5000, 1700, [("1k", 1000, 330), ("5k", 5000, 1700)])
        run(store, 3, "2026-11-05", 6000, 1800, [("1k", 1000, 290), ("5k", 5000, 1500)], splits=[310, 300, 290, 295, 305, 300])
    data = analysis.build(store.conn, today=TODAY, system="metric")
    rec = {r["label"]: r for r in data["runs"]["records"]["distances"]}
    assert list(rec) == ["1 km", "5K"]  # standard order
    five = rec["5K"]
    assert five["time_s"] == 1500 and five["day"] == "2026-11-05" and five["count"] == 3 and five["prs"] == 1
    assert five["progression"] == [["2026-03-01", 1650], ["2026-11-05", 1500]]
    assert [r["label"] for r in data["runs"]["records"]["recent"]] == ["1 km", "5K"]
    assert any("New 5K running PR: 25:00" in h["text"] for h in data["highlights"])

    efforts, splits = analysis.load_efforts(store.conn), analysis.load_splits(store.conn)
    log = analysis.activity_log(analysis.load_activities(store.conn), analysis.load_sets(store.conn), "lb", True, efforts, splits)
    newest, middle = log[0], log[1]
    assert newest["be"] == [["1 km", 290, 1, "pr"], ["5K", 1500, 1, "pr"]]
    assert middle["be"] == [["1 km", 330, 3, ""], ["5K", 1700, 3, ""]]
    assert log[2]["be"][0][3] == "first"
    assert newest["spl"]["km"][0] == [1000, 310, 2.0] and len(newest["spl"]["km"]) == 6
    assert newest["cad"] == 164 and newest["el"] == 1890


def test_goals_and_sport_blocks(tmp_path):
    from stravadash import sports
    goals_file = tmp_path / "goals.toml"
    goals_file.write_text("[yearly]\ngym = 100\nride = 10\n\n[monthly]\ngym = 2\nride = 1\nTennis = 1\n")
    goals = sports.load_goals(goals_file)
    assert goals == {"weekly": {}, "yearly": {"gym": 100, "ride": 10}, "monthly": {"gym": 2, "ride": 1, "Tennis": 1}}
    store = Store(tmp_path / "db.sqlite")
    with store.transaction():
        gym(store, 1, "2026-11-02", "Squat (Barbell)\nSet 1: 185 lbs x 5\n")
        gym(store, 2, "2026-11-09", "Squat (Barbell)\nSet 1: 185 lbs x 5\n")
        gym(store, 3, "2026-10-05", "Squat (Barbell)\nSet 1: 185 lbs x 5\n")
        for i, (day, km, sport) in enumerate([("2026-11-01", 30, "Ride"), ("2026-11-08", 25, "VirtualRide"),
                                               ("2026-06-01", 40, "Ride"), ("2025-06-01", 12, "EBikeRide")], 10):
            store.upsert_summary({"id": i, "name": "Ride", "sport_type": sport, "start_date": f"{day}T09:00:00Z",
                                  "start_date_local": f"{day}T09:00:00Z", "distance": km * 1000, "moving_time": km * 120,
                                  "total_elevation_gain": km * 10})
    data = analysis.build(store.conn, today=TODAY, system="metric", goals=goals)
    g = {x["key"]: x for x in data["goals"]}
    assert g["gym"]["yearly"]["done"] == 3 and g["gym"]["monthly"]["done"] == 2 and g["gym"]["monthly"]["left"] == 0
    assert g["gym"]["monthly"]["history"][-2:] == [1, 2] and g["gym"]["monthly"]["streak"] == 1
    assert g["ride"]["yearly"]["done"] == 3 and g["ride"]["yearly"]["last_year"] == 1
    assert g["Tennis"]["monthly"]["done"] == 0 and g["Tennis"]["label"] == "Tennis"
    assert any("To hit this month's goals: 1 more tennis" in h["text"] for h in data["highlights"])

    ride = data["sports"]["ride"]
    assert ride["count"] == 4 and ride["year"]["n"] == 3 and ride["year"]["dist"] == 95.0
    assert ride["eddington"] == {"e": 4, "next": 5, "need": 1}
    assert {t["label"]: t["n"] for t in ride["types"]} == {"Outdoor": 2, "Indoor": 1, "E-bike": 1}
    longest = next(r for r in ride["records"] if r["key"] == "longest")
    assert longest["value"] == 40.0 and longest["progression"] == [["2025-06-01", 12.0], ["2026-06-01", 40.0]]
    assert ride["yoy"]["2026"][-1][1:3] == [3, 95.0]
    assert sum(ride["patterns"]["weekday"]) == 4
    assert "Cycling" not in {s["label"] for s in data["other"]["sports"]}
    assert data["sports"]["gym"]["count"] == 3 and data["sports"]["hike"] == {"count": 0}


def test_weekly_plan_streak(tmp_path):
    from stravadash import sports
    goals_file = tmp_path / "goals.toml"
    goals_file.write_text("[weekly]\ngym = 2\nrun = 1\n")
    goals = sports.load_goals(goals_file)
    store = Store(tmp_path / "db.sqlite")

    def run(i, day):
        store.upsert_summary({"id": i, "name": "Run", "sport_type": "Run", "start_date": f"{day}T07:00:00Z",
                              "start_date_local": f"{day}T07:00:00Z", "distance": 5000, "moving_time": 1500,
                              "total_elevation_gain": 10})

    with store.transaction():
        # Oct 13 week: hit. Oct 20 week: gym only (miss). Oct 27, Nov 3: hit. This week (Nov 10): 1 gym so far.
        for i, d in enumerate(["2026-10-13", "2026-10-15", "2026-10-21", "2026-10-23", "2026-10-27", "2026-10-30",
                               "2026-11-03", "2026-11-04", "2026-11-10"], 1):
            gym(store, i, d, "Squat (Barbell)\nSet 1: 185 lbs x 5\n")
        for i, d in enumerate(["2026-10-14", "2026-10-29", "2026-11-08"], 50):
            run(i, d)
    data = analysis.build(store.conn, today=TODAY, goals=goals)
    p = data["plan"]
    assert p["done"] is False and p["streak"] == 2 and p["streak_before"] == 2 and p["longest"] == 2
    assert {i["key"]: (i["done"], i["target"]) for i in p["items"]} == {"gym": (1, 2), "run": (0, 1)}
    assert p["todo"] == "1 gym session and 1 run" and p["days_left"] == 5
    assert [w["hit"] for w in p["history"][-5:]] == [True, False, True, True, False]
    assert data["consistency"]["weekly_target"] == 2  # the weekly gym goal drives the gym chart too
    assert any("Keep your 2-week streak going: 1 gym session and 1 run to go" in h["text"] for h in data["highlights"])
    assert any(b["label"] == "Longest weekly streak" and b["value"] == 2 for b in data["bests"])

    with store.transaction():
        gym(store, 99, "2026-11-11", "Squat (Barbell)\nSet 1: 185 lbs x 5\n")
        run(98, "2026-11-11")
    p = analysis.build(store.conn, today=TODAY, goals=goals)["plan"]
    assert p["done"] is True and p["streak"] == 3 and p["longest"] == 3 and p["todo"] == ""


def test_no_weekly_plan(demo):
    assert demo["plan"] is None


def test_muscle_balance(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    bench = "Bench Press (Barbell)\nSet 1: 95 lbs x 10 [Warm-up]\n" + "".join(f"Set {i}: 135 lbs x 8\n" for i in range(2, 6))
    with store.transaction():
        # four full weeks before TODAY's week (Mon Nov 9): 4 bench sets + 3 pull-ups each
        for i, day in enumerate(["2026-10-12", "2026-10-19", "2026-10-26", "2026-11-02"]):
            gym(store, 10 + i, day, bench + "\nPull Up\nSet 1: 10 reps\nSet 2: 8 reps\nSet 3: 8 reps\n")
        gym(store, 20, "2026-11-10", "Squat (Barbell)\nSet 1: 185 lbs x 5\nSet 2: 185 lbs x 5\n")
    mb = analysis.build(store.conn, today=TODAY)["muscle_balance"]
    rows = {r["group"]: r for r in mb["groups"]}
    assert len(mb["weeks"]) == 12 and mb["weeks"][-1] == "2026-11-09"
    assert rows["Chest"]["avg"] == 4 and rows["Chest"]["status"] == "low"  # warm-up not counted
    assert rows["Triceps"]["avg"] == 2 and rows["Shoulders"]["avg"] == 2  # half sets from bench
    assert rows["Back"]["avg"] == 3 and rows["Biceps"]["avg"] == 1.5  # bodyweight sets count
    assert rows["Quads"]["avg"] == 0 and rows["Quads"]["this_week"] == 2  # this week isn't in the average
    assert rows["Hamstrings & glutes"]["this_week"] == 1 and rows["Hamstrings & glutes"]["days_since"] is None
    assert rows["Chest"]["days_since"] == 9 and rows["Quads"]["days_since"] == 1
    assert mb["groups"][-1]["minor"]  # untrained minor groups sort last
    assert any("under target" in h["text"] for h in analysis.build(store.conn, today=TODAY)["highlights"])


def test_lift_board_and_pr_flags(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    with store.transaction():
        # Bench: PR in Feb and Jun, March lighter, Nov just short of the June best
        for i, (day, w) in enumerate([("2026-01-05", 135), ("2026-02-02", 145), ("2026-03-02", 140),
                                       ("2026-06-01", 155), ("2026-11-09", 150)], 1):
            gym(store, i, day, f"Bench Press (Barbell)\nSet 1: 95 lbs x 10 [Warm-up]\nSet 2: {w} lbs x 5\n")
        # Squat: only 4 sessions, so it stays off the board
        for i, day in enumerate(["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"], 10):
            gym(store, i, day, "Squat (Barbell)\nSet 1: 185 lbs x 5\n")
        # Curl: 5 sessions but none in the last 180 days
        for i, day in enumerate(["2025-01-06", "2025-01-13", "2025-01-20", "2025-01-27", "2025-02-03"], 20):
            gym(store, i, day, "Bicep Curl (Dumbbell)\nSet 1: 30 lbs x 10\n")
    data = analysis.build(store.conn, today=TODAY)

    assert [l["exercise"] for l in data["lifts"]] == ["Bench Press (Barbell)"]
    b = data["lifts"][0]
    assert b["best"] == pytest.approx(155 * (1 + 5 / 30), abs=0.1) and b["best_day"] == "2026-06-01"
    assert b["best_set"] == "155 x 5" and b["last_day"] == "2026-11-09"
    assert b["last_set"] == "150 x 5" and b["last_weight"] == 150  # the warm-up never counts
    assert b["prs"] == 2 and b["last_pr"] == "2026-06-01" and b["days_since_pr"] == (TODAY - date(2026, 6, 1)).days
    assert b["to_pr"] == pytest.approx(5 * (1 + 5 / 30), abs=0.2)
    assert [t["pr"] for t in b["trend"]] == [False, True, False, True, False]

    bench = next(e for e in data["exercises"] if e["exercise"] == "Bench Press (Barbell)")
    assert bench["prs"] == 2 and bench["last_pr"] == "2026-06-01"
    squat = next(e for e in data["exercises"] if e["exercise"] == "Squat (Barbell)")
    assert squat["prs"] == 0 and squat["last_pr"] is None

    sets = analysis.load_sets(store.conn)
    hist = analysis.exercise_history(sets, "Bench Press (Barbell)", analysis.Units())
    assert [h["pr"] for h in hist] == [False, True, False, True, False]
    assert [round(h["best"]) for h in hist] == [158, 169, 169, 181, 181]


def test_lift_board_demo(demo):
    lifts = demo["lifts"]
    assert 0 < len(lifts) <= 8
    assert all(l["sessions"] >= 5 and len(l["trend"]) <= 24 and l["best"] >= l["last"] for l in lifts)
    assert any(l["prs"] for l in lifts)
