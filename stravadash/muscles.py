"""Map Hevy exercise names to a primary muscle group.

Hevy names look like "Bench Press (Barbell)" or "Lat Pulldown (Cable)".
The first matching rule wins, so more specific patterns come first.
"""

from __future__ import annotations

import re

RULES: list[tuple[str, str]] = [
    (r"farmer|carry|\bclean|snatch|thruster|burpee|kettlebell swing", "Full body"),
    (r"treadmill|bike|cycling|elliptical|rowing|row(er)? machine|stair|\brun|walk|jump rope|cardio|ski erg|assault", "Cardio"),
    (r"calf|calves", "Calves"),
    (r"wrist|forearm|grip strength|hand gripper|reverse curl", "Forearms"),
    (r"romanian|rdl|stiff[ -]?leg|good morning|hip thrust|glute|leg curl|hamstring|nordic", "Hamstrings & glutes"),
    (r"squat|leg press|lunge|leg extension|step[ -]?up|hack|split squat|adductor|abductor|sled", "Quads"),
    (r"deadlift|rack pull|back extension|hyperextension", "Back"),
    (r"crunch|plank|ab |abs|\bab\b|sit[ -]?up|leg raise|knee raise|russian twist|wood ?chop|pallof|hollow|v[ -]?up|oblique|core|dead bug|flutter|ab wheel|rollout|mountain climber", "Core"),
    (r"shrug", "Traps"),
    (r"face pull|rear delt|reverse fly|reverse pec", "Shoulders"),
    (r"overhead press|shoulder press|military|arnold|lateral raise|front raise|upright row|landmine press|push press", "Shoulders"),
    (r"tricep|pushdown|push down|skull|close grip bench|dip|kickback|overhead extension|jm press", "Triceps"),
    (r"curl", "Biceps"),
    (r"row|pull[ -]?up|chin[ -]?up|pulldown|pull down|lat |pullover|t-bar|straight arm", "Back"),
    (r"bench|chest|fly|flye|pec|push[ -]?up|press up|crossover", "Chest"),
]
_COMPILED = [(re.compile(p, re.I), g) for p, g in RULES]
GROUPS = list(dict.fromkeys(g for _, g in RULES)) + ["Other"]


def muscle_group(exercise: str) -> str:
    name = exercise.lower()
    # "Seated Leg Curl" is legs, not biceps: leg-specific rules come before curls.
    for pattern, group in _COMPILED:
        if pattern.search(name + " "):
            return group
    return "Other"


# Compound lifts also work other muscles. Each match adds half a set to these
# groups (the primary group always counts a full set), the usual way to count
# "fractional" sets. All matching rules apply, not just the first.
SECONDARY_RULES: list[tuple[str, tuple[str, ...]]] = [
    (r"bench|chest press|incline press|decline press|push[ -]?up|press up|\bdips?\b", ("Chest", "Triceps", "Shoulders")),
    (r"overhead press|shoulder press|military|arnold|push press|landmine press", ("Triceps",)),
    (r"(?<!upright )\brows?\b|pull[ -]?up|chin[ -]?up|pulldown|pull down|t-bar", ("Biceps",)),
    (r"squat|leg press|lunge|step[ -]?up|hack", ("Hamstrings & glutes",)),
    (r"deadlift|rack pull|good morning|romanian|rdl|stiff[ -]?leg", ("Back", "Hamstrings & glutes")),
    (r"upright row|shrug", ("Traps",)),
]
_SECONDARY = [(re.compile(p, re.I), gs) for p, gs in SECONDARY_RULES]
SECONDARY_SHARE = 0.5

# Weekly working-set targets used for the balance view. 10–20 hard sets a week
# per muscle is the common hypertrophy guideline for big groups; smaller ones
# that get lots of indirect work have lower floors.
WEEKLY_TARGETS: dict[str, tuple[int, int]] = {
    "Chest": (10, 20), "Back": (10, 20), "Shoulders": (10, 20), "Quads": (10, 20),
    "Hamstrings & glutes": (10, 20), "Biceps": (8, 16), "Triceps": (8, 16),
    "Core": (6, 16), "Calves": (6, 16), "Traps": (4, 12), "Forearms": (4, 12),
}

# Small groups that most programs train only indirectly: never flagged as missing.
MINOR_GROUPS = {"Traps", "Forearms"}


def muscle_shares(exercise: str) -> dict[str, float]:
    """How much one working set of `exercise` counts toward each muscle group."""
    primary = muscle_group(exercise)
    shares = {primary: 1.0}
    if primary in {"Cardio", "Full body", "Other"}:
        return shares
    name = exercise.lower() + " "
    if re.search(r"straight arm|pullover", name):  # lat isolation: no biceps
        return shares
    for pattern, groups in _SECONDARY:
        if pattern.search(name):
            for g in groups:
                shares.setdefault(g, SECONDARY_SHARE)
    return shares
