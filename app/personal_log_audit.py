"""Read-only checks of the owner's saved logs and displayed weight sessions."""

from bisect import bisect_left
from datetime import datetime
from itertools import pairwise

from .db import _parse_iso

_SESSION = 30 * 60


def _stamp(value):
    return _parse_iso(value).timestamp()


def _count(n, noun):
    return f"{n:,} {noun}" + ("" if n == 1 else "s")


def _report(label, times, tz, detail, issues):
    def local(t):
        return datetime.fromtimestamp(t, tz)

    days = sorted({local(t).date() for t in times})
    if days:
        span = str(days[0]) if len(days) == 1 else f"{days[0]} to {days[-1]}"
        detail = f"{span} · {detail}"
        # These are optional logs, so an interval without entries is context,
        # never evidence of a failed import.
        gap = max(((b - a).days - 1 for a, b in pairwise(days)), default=0)
        if gap:
            detail += f" · Longest break was {_count(gap, 'day')}"
    else:
        detail = "No entries recorded"
    review = [f"{local(t):%Y-%m-%d %H:%M:%S} · {reason}" for t, reason in sorted(issues, reverse=True)]
    return {"label": label, "count": len(times), "detail": detail, "review": review}


def _weights(saved, tz):
    issues = set()
    for (a, first), (b, second) in pairwise(saved):
        if b - a > _SESSION:
            continue
        match = "same weight" if first == second else "different weights"
        when = "at the same time"
        if b > a:
            seconds = f"{b - a:.6f}".rstrip("0").rstrip(".")
            when = f"{seconds} second{'s' if seconds != '1' else ''} apart"
        issues.add((b, f"Two weigh-ins {when} · {match}"))
    return _report("Saved weigh-ins", [t for t, _ in saved], tz,
                   "Scale and manual entries · Checks for weigh-ins within 30 minutes", issues)


def _composition(rows, tz):
    times, previous, issues = [], {}, set()
    for row in rows:
        stamp = _parse_iso(row["recorded_at"])
        if stamp is None:
            continue
        t = stamp.timestamp()
        times.append(t)
        if not row["linked"]:
            issues.add((t, "Composition has no saved weigh-in at this timestamp"))
        key = row["metric"]
        if key in previous and t - previous[key] <= 60:
            issues.add((t, "Same composition field recorded twice within one minute"))
        previous[key] = t
    unlinked = sum(not r["linked"] for r in rows)
    detail = f"{_count(len(set(times)), 'measurement time')} · {_count(unlinked, 'unlinked reading')}"
    result = _report("Body composition", times, tz, detail, issues)
    if len(times) < len(rows):
        result["count"] = len(rows)
        result["review"].append(f"Undated · {_count(len(rows) - len(times), 'reading')} with invalid timestamps")
        if not times:
            result["detail"] = detail
    return result


def _phone(rows, saved, weights, tz):
    # The earliest phone sample opens each session, with the latest saved
    # correction winning exact ties. A local weigh-in has priority throughout.
    displayed = {-r["id"]: (_stamp(r["recorded_at"]), r["weight_kg"]) for r in weights if r.get("phone")}
    overlap = combined = 0
    prior = float("-inf")
    issues = set()
    for rowid, t, kg in rows:
        i = bisect_left(saved, t - _SESSION)
        visible = displayed.pop(rowid, None)
        if i < len(saved) and saved[i] <= t + _SESSION:
            overlap += 1
        elif t - prior <= _SESSION:
            combined += 1
        else:
            prior = t
            if visible is None:
                issues.add((t, "Phone session missing from weight history"))
            elif visible != (t, kg):
                issues.add((t, "Displayed phone weight differs from the stored sample"))
            continue
        if visible is not None:
            issues.add((t, "Overlapping phone reading shown separately"))
    issues.update((t, "Displayed phone weight has no stored sample") for t, _ in displayed.values())
    detail = (f"{_count(len(rows) - overlap - combined, 'phone-only session')} · "
              f"{overlap:,} matched saved weigh-ins · {combined:,} grouped with another phone reading")
    return _report("Phone weights", [r["started"] for r in rows], tz, detail, issues)


def _nutrition(meals, pairs, tz):
    # Use the same meal rows as the UI. Single-macro entries are valid, and
    # two unrelated notes or portions at the same time are not duplicates.
    times, previous, issues = [], {}, set()
    for meal in sorted(meals, key=lambda m: _stamp(m["logged_at"])):
        t = _stamp(meal["logged_at"])
        times.append(t)
        note = " ".join((meal["note"] or "").casefold().split())
        key = note, meal["kcal"], meal["protein_g"]
        if key in previous and t - previous[key] <= 60:
            when = "at the same time" if t == previous[key] else "within one minute"
            issues.add((t, f"Matching nutrition entries {when}"))
        previous[key] = t
    close_pairs = 0
    for calorie_time, protein_time, same_note in pairs:
        t = _stamp(calorie_time)
        if not same_note:
            issues.add((t, "Different labels prevent pairing entries from one source"))
        elif (protein := _parse_iso(protein_time)) is None:
            issues.add((t, "Paired protein has an invalid timestamp"))
        elif datetime.fromtimestamp(t, tz).date() != protein.astimezone(tz).date():
            issues.add((t, "Paired calories and protein fall on different local dates"))
        elif abs(t - protein.timestamp()) > 60:
            issues.add((t, "Paired calorie and protein timestamps differ by more than 60 seconds"))
        elif t != protein.timestamp():
            close_pairs += 1
    detail = "Paired calories and protein count once"
    if close_pairs:
        detail += f" · {_count(close_pairs, 'pair')} saved up to 60 seconds apart on the same day"
    return _report("Nutrition", times, tz, detail, issues)


def audit(db, uid, tz, data):
    """Return counts and dated review reasons, never measurements, notes or IDs."""
    weights = data["weights"]
    saved = [(_stamp(r["recorded_at"]), r["weight_kg"]) for r in weights if not r.get("phone")]
    saved.sort(key=lambda entry: entry[0])
    with db._read_snapshot() as conn:
        composition = conn.execute("""
            SELECT metric, recorded_at, EXISTS (
                SELECT 1 FROM bodyweights w WHERE w.user_id=m.user_id AND w.recorded_at=m.recorded_at
            ) AS linked FROM body_metrics m WHERE user_id=? ORDER BY recorded_at
        """, (uid,)).fetchall()
        phone = conn.execute("""
            SELECT rowid, started, quantity FROM phone_health_sample
            WHERE user_id=? AND kind='weight_body_mass' ORDER BY started, rowid DESC
        """, (uid,)).fetchall()
        pairs = conn.execute("""
            SELECT c.logged_at, p.logged_at, c.note IS p.note
            FROM calorie_entries c JOIN protein_entries p USING (user_id, message_id)
            WHERE c.user_id=? AND (c.note IS NOT p.note OR c.logged_at<>p.logged_at)
        """, (uid,)).fetchall()
    return [_weights(saved, tz), _composition(composition, tz),
            _phone(phone, [t for t, _ in saved], weights, tz), _nutrition(data["meals"], pairs, tz)]
