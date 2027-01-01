"""Cross-source matching never drops a recording or rewrites its data."""

from copy import deepcopy
from datetime import UTC

from app.personal_training_audit import _overlaps
from app.personal_workouts import groups, hevy_review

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


def _review(apple, hevy):
    history = _check(apple=apple, hevy=hevy)
    data = {"apple": apple, "hevy": {"workouts": hevy}, "workout_groups": history}
    before = deepcopy(data)
    review = hevy_review(data)
    assert data == before
    return review


def test_bodyweight_workout_regroups_as_both_sources_and_saved_sets_arrive():
    phone = dict(WATCH, activity="Functional Strength Training", source_name=" Hevy ",
                 started_at="2025-04-02T00:00:06Z", ended_at="2025-04-02T00:10:06Z")
    hevy = dict(HEVY, started_at="2025-04-01T23:59:57Z", set_count=6, duration_s=600)
    pair = [{"apple": 0, "hevy": 0}]
    # Either source may arrive first, and a later sync may supply missing details.
    for first in ("apple", "hevy"):
        data = {"apple": [phone], "hevy": [hevy]}
        assert _check(**{first: data[first]}) == [{first: 0}]
        assert _check(**data) == pair
        assert _review(**data) == []
    for missing in ({"duration_s": None}, {"duration_s": 300}, {"set_count": 0}, {"set_count": None}):
        pending = dict(hevy, **missing)
        assert _check(apple=[phone], hevy=[pending]) == [{"apple": 0}, {"hevy": 0}]
        assert _review([phone], [pending]) == pair
    # The five-second exception without duration still requires linked lifts.
    assert _review([dict(phone, started_at="2025-04-02T00:00:01Z")],
                   [dict(hevy, duration_s=None)]) == pair


def test_hevy_review_matches_audit_window_rejecting_unrelated_walks_and_invalid_dates():
    hevy = dict(HEVY, started_at=START, lifts_linked=4)
    for offset, expected in (("07:58:00", True), ("08:02:00", True), ("08:02:00.100", False)):
        for activity, source, eligible in (("Strength", "Watch", True), ("Mixed Cardio", " HeVy ", True),
                                           ("Outdoor Walk", "Watch", False)):
            phone = dict(WATCH, started_at=f"2025-04-01T{offset}Z", activity=activity, source_name=source)
            sources = {"apple": [phone], "hevy": [hevy]}
            groups_to_check = _check(**sources)
            review = _review(**sources)
            assert review == ([{"apple": 0, "hevy": 0}] if eligible and expected else [])
            assert len(_overlaps(sources, groups_to_check, UTC)) == len(review)
    assert not _review([dict(WATCH, activity="Strength", started_at=None)], [hevy])
    assert not _review([dict(WATCH, activity="Strength")], [dict(hevy, started_at="invalid")])


def test_hevy_review_keeps_ambiguous_candidates_without_flagging_the_linked_pair():
    phone = dict(WATCH, source_name="Hevy", activity="Strength", started_at="2025-04-01T08:00:04Z")
    hevy = dict(HEVY, started_at=START, set_count=6, duration_s=596)
    assert _review([WATCH, phone], [hevy, hevy]) == [{"apple": 1, "hevy": 0}, {"apple": 1, "hevy": 1}]
    assert _review([phone, phone], [hevy]) == [{"apple": 0, "hevy": 0}, {"apple": 1, "hevy": 0}]
    exact = dict(hevy, started_at=phone["started_at"])
    assert _review([phone], [hevy, exact]) == [{"apple": 0, "hevy": 0}]
    assert _review([phone], [exact, hevy]) == [{"apple": 0, "hevy": 1}]
    assert _review([phone, dict(phone, started_at=START)], [hevy, exact]) == [{"apple": 0, "hevy": 0}]


def test_hevy_rounding_offset_and_zero_lifts():
    apple = dict(WATCH, source_name="Hevy", activity="Traditional Strength Training")
    assert _check(apple=[apple], hevy=[HEVY]) == [{"apple": 0, "hevy": 0}]
    later = dict(HEVY, started_at="2025-04-01T08:00:04Z")
    assert len(_check(apple=[apple], hevy=[later])) == 2
    assert len(_check(apple=[WATCH], hevy=[HEVY])) == 2


def test_hevy_export_with_clock_drift_needs_both_source_and_strength_evidence():
    phone = dict(WATCH, source_name=" HeVy ", activity="Traditional Strength Training",
                 started_at="2025-04-01T18:30:04+10:30", duration_s=596)
    hevy = dict(HEVY, started_at=START, lifts_linked=8, duration_s=584)
    pair = [{"apple": 0, "hevy": 0}]
    assert _check(apple=[phone], hevy=[hevy]) == pair
    assert _check(apple=[dict(phone, duration_s=300)], hevy=[hevy]) == pair  # paused
    assert _check(apple=[phone], hevy=[dict(hevy, duration_s=None)]) == pair
    for conflict in ({"duration_s": 320}, {"lifts_linked": 0}, {"lifts_linked": None},
                     {"started_at": "2025-04-01T07:59:53Z"}, {"started_at": None}):
        assert len(_check(apple=[phone], hevy=[dict(hevy, **conflict)])) == 2
    for conflict in ({"activity": "Walking"}, {"source_name": "Watch"}, {"source_name": None}):
        assert len(_check(apple=[dict(phone, **conflict)], hevy=[hevy])) == 2
    # A cached duration can corroborate either direction. Without it the
    # phone copy must start at most five seconds after the original.
    earlier = dict(phone, started_at="2025-04-01T07:59:56Z")
    assert _check(apple=[earlier], hevy=[hevy]) == pair
    assert len(_check(apple=[earlier], hevy=[dict(hevy, duration_s=None)])) == 2
    assert len(_check(apple=[dict(phone, started_at="2025-04-01T08:00:06Z")],
                      hevy=[dict(hevy, duration_s=None)])) == 2


def test_hevy_drift_preserves_unique_matches_and_existing_strava_links():
    phone = dict(WATCH, source_name="Hevy", activity="Strength", started_at="2025-04-01T08:00:04Z")
    hevy = dict(HEVY, started_at=START, lifts_linked=4, duration_s=596)
    assert len(_check(apple=[phone, phone], hevy=[hevy])) == 3
    assert len(_check(apple=[phone], hevy=[hevy, hevy])) == 3
    exact = dict(hevy, started_at=phone["started_at"])
    assert _check(apple=[phone], hevy=[hevy, exact]) == [{"apple": 0, "hevy": 1}, {"hevy": 0}]
    # A separate near-starting phone workout cannot displace the direct link.
    weights = dict(STRAVA, activity="WeightTraining")
    assert _check(apple=[phone], hevy=[hevy], strava=[weights], cardio=[{"id": 55}]) == [
        {"apple": 0, "hevy": 0, "strava": 0, "cardio": 0}]
    assert _check(apple=[phone], hevy=[hevy], strava=[dict(weights, duration_s=20)]) == [
        {"apple": 0}, {"hevy": 0, "strava": 0}]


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
