import pytest

from stravadash.muscles import muscle_group


@pytest.mark.parametrize("name,group", [
    ("Triceps Rope Pushdown", "Triceps"), ("Lat Pulldown (Cable)", "Back"), ("Seated Row (Machine)", "Back"),
    ("Hammer Curl (Dumbbell)", "Biceps"), ("Bench Press (Dumbbell)", "Chest"), ("Seated Leg Curl (Machine)", "Hamstrings & glutes"),
    ("Leg Extension (Machine)", "Quads"), ("Hanging Leg Raise", "Core"), ("Single Arm Lateral Raise (Cable)", "Shoulders"),
    ("Cable Crunch", "Core"), ("Leg Press Horizontal (Machine)", "Quads"), ("Seated Calf Raise", "Calves"),
    ("Chest Press (Band)", "Chest"), ("Seated Palms Up Wrist Curl", "Forearms"), ("Cable Fly Crossovers", "Chest"),
    ("Pull Up", "Back"), ("Dumbbell Row", "Back"), ("Rack Pull", "Back"), ("Flutter Kicks", "Core"), ("Ab Wheel", "Core"),
    ("Arnold Press (Dumbbell)", "Shoulders"), ("Seated Cable Row - V Grip (Cable)", "Back"), ("Close Grip Bench Press", "Triceps"), ("Rope Cable Curl", "Biceps"), ("Calf Extension (Machine)", "Calves"),
])
def test_gb_exercises(name, group):
    assert muscle_group(name) == group


from stravadash.muscles import muscle_shares


@pytest.mark.parametrize("name,shares", [
    ("Bench Press (Barbell)", {"Chest": 1.0, "Triceps": 0.5, "Shoulders": 0.5}),
    ("Close Grip Bench Press", {"Triceps": 1.0, "Chest": 0.5, "Shoulders": 0.5}),
    ("Lat Pulldown (Cable)", {"Back": 1.0, "Biceps": 0.5}),
    ("Straight Arm Pulldown (Cable)", {"Back": 1.0}),
    ("Upright Row (Cable)", {"Shoulders": 1.0, "Traps": 0.5}),
    ("Squat (Barbell)", {"Quads": 1.0, "Hamstrings & glutes": 0.5}),
    ("Romanian Deadlift (Barbell)", {"Hamstrings & glutes": 1.0, "Back": 0.5}),
    ("Hammer Curl (Dumbbell)", {"Biceps": 1.0}),
    ("Rowing Machine", {"Cardio": 1.0}),
])
def test_muscle_shares(name, shares):
    assert muscle_shares(name) == shares
