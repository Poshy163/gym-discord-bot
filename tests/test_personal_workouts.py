"""Cross-source matching never drops a recording or rewrites its data."""

from copy import deepcopy

from app.personal_workouts import groups

START = "2025-04-01T08:00:00+00:00"
WATCH = {
    "activity": "Mixed Cardio", "started_at": START, "ended_at": "2025-04-01T08:10:00Z",
    "duration_s": 570, "distance_m": 1220, "source_name": "Watch",
}
HEVY = {"title": "Legs", "started_at": "2025-04-01T18:30:01+10:30", "lifts_linked": 0}
STRAVA = {"activity": "Workout", "title": "Morning workout", "started_at": START,
          "duration_s": 570, "distance_m": 0, "cardio_session_id": 55}


def _check(*, apple=(), hevy=(), strava=(), cardio=()):
    data = {"apple": apple, "hevy": {"workouts": hevy},
            "strava": {"workouts": strava}, "cardio": cardio}
    before = deepcopy(data)
    history = groups(data)
    assert data == before
    for source, recordings in (("apple", apple), ("hevy", hevy), ("strava", strava), ("cardio", cardio)):
        indices = sorted(row[source] for row in history if source in row)
        assert indices == list(range(len(recordings)))
    return history


def test_hevy_rounding_offset_and_zero_lifts():
    apple = dict(WATCH, source_name="Hevy", activity="Traditional Strength Training")
    assert _check(apple=[apple], hevy=[HEVY]) == [{"apple": 0, "hevy": 0}]
    later = dict(HEVY, started_at="2025-04-01T08:00:04Z")
    assert len(_check(apple=[apple], hevy=[later])) == 2
    assert len(_check(apple=[WATCH], hevy=[HEVY])) == 2


def test_watch_strava_and_linked_cardio_are_one_but_an_unlinked_log_stays_separate():
    cardio = [{"id": 4, "logged_at": START}, {"id": 55, "logged_at": START}]
    assert _check(apple=[WATCH], strava=[STRAVA], cardio=cardio) == [
        {"apple": 0, "strava": 0, "cardio": 1}, {"cardio": 0}]
    assert _check(strava=[STRAVA], cardio=cardio) == [
        {"strava": 0, "cardio": 1}, {"cardio": 0}]


def test_match_paused_activity_by_elapsed_time_and_reject_conflicts():
    run = dict(WATCH, activity="Running")
    strava = dict(STRAVA, activity="Run", duration_s=562, elapsed_time_s=600, distance_m=1219)
    assert _check(apple=[run], strava=[strava]) == [{"apple": 0, "strava": 0}]
    for conflict in ({"activity": "Walk"}, {"elapsed_time_s": 630}, {"distance_m": 3500},
                     {"started_at": None}, {"started_at": "invalid"}):
        assert len(_check(apple=[run], strava=[dict(strava, **conflict)])) == 2
    assert len(_check(apple=[run], strava=[dict(STRAVA, duration_s=540)])) == 2


def test_legacy_healthkit_and_shortcut_sport_names_group_consistently():
    for name in ("HKWorkoutActivityTypeRunning", "Outdoor Run", "Indoor Running"):
        watch = dict(WATCH, activity=name)
        run = dict(STRAVA, activity="Run")
        assert _check(apple=[watch], strava=[run]) == [{"apple": 0, "strava": 0}]
        assert len(_check(apple=[watch], strava=[dict(run, activity="Walk")], hevy=[HEVY])) == 3
    weights = dict(WATCH, activity="Strength Training")
    assert _check(apple=[weights], hevy=[HEVY]) == [{"apple": 0, "hevy": 0}]


def test_same_start_different_durations_and_ambiguous_matches():
    shorter = dict(WATCH, ended_at="2025-04-01T08:00:10Z", duration_s=10)
    assert _check(apple=[shorter, WATCH], strava=[STRAVA]) == [
        {"apple": 0}, {"apple": 1, "strava": 0}]
    assert len(_check(apple=[WATCH, dict(WATCH, duration_s=569)], strava=[STRAVA])) == 3
    assert len(_check(apple=[WATCH], strava=[STRAVA, STRAVA])) == 3


def test_hevy_strava_pair_and_three_recordings():
    weights = dict(STRAVA, activity="WeightTraining")
    strength = dict(WATCH, activity="Traditional Strength Training")
    assert _check(hevy=[HEVY], strava=[weights]) == [{"hevy": 0, "strava": 0}]
    assert _check(apple=[strength], hevy=[HEVY], strava=[weights]) == [
        {"apple": 0, "hevy": 0, "strava": 0}]
    assert len(_check(hevy=[HEVY], strava=[STRAVA])) == 2
