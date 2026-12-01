"""Static export: one self-contained folder that any static host can serve."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from flask import Flask, render_template

from stravadash import analysis

PACKAGE = Path(__file__).parent
WORKFLOW = "publish.yml"  # .github/workflows file the Refresh button runs


def export_site(db_path: Path, out: Path, public: bool = True, weekly_target: int = 3, today: date | None = None,
                goals: dict | None = None, repo: str | None = None) -> Path:
    """Write index.html + static/ to `out`, with both unit systems and all exercise histories embedded.

    `repo` ("owner/name") turns on the page's Refresh button, which runs the publish workflow there.
    """
    built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payload: dict = {"static": True, "build": {"built_at": built_at, "repo": repo, "workflow": WORKFLOW}}
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
        sets = analysis.load_sets(conn)
        weight_unit = analysis.detect_weight_unit(sets)
        for system in ("imperial", "metric"):
            data = analysis.build(conn, today=today, system=system, weekly_target=weekly_target, goals=goals)
            if public:
                data = analysis.redact(data)
            units = analysis.Units.for_system(system, weight_unit)
            data["histories"] = {name: analysis.exercise_history(sets, name, units) for name in sorted(set(sets["exercise"]))}
            payload[system] = data
        log = analysis.activity_log(analysis.load_activities(conn), sets, weight_unit, public,
                                    analysis.load_efforts(conn), analysis.load_splits(conn))

    out.mkdir(parents=True, exist_ok=True)
    app = Flask(__name__, template_folder=str(PACKAGE / "templates"))
    with app.app_context():
        html = render_template("index.html", data_json=json.dumps(payload, default=str, separators=(",", ":")))
    (out / "index.html").write_text(html)
    (out / "activities.js").write_text(analysis.activity_log_js(log))
    shutil.copytree(PACKAGE / "static", out / "static", dirs_exist_ok=True)
    # The page polls this after a refresh to tell when the new build is live.
    (out / "build.json").write_text(json.dumps({"built_at": built_at}))
    (out / ".nojekyll").write_text("")
    return out / "index.html"
