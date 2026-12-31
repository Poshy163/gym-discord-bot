"""Local, owner-bound samples from Actually Free Health Data."""
from __future__ import annotations

import math
import threading
from bisect import bisect_left, insort
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from . import personal_apple, personal_phone

# Payload name -> title, incoming unit, daily field, upper sanity bound.
METRICS = {
    "heart_rate": ("Heart rate", "count/min", "heart_rate", 500),
    "resting_heart_rate": ("Resting heart rate", "count/min", "resting_hr", 500),
    "heart_rate_variability": ("Heart rate variability", "ms", "hrv_ms", 60000),
    "step_count": ("Steps", "count", "steps", 10000000),
    "active_energy": ("Active energy", "kcal", "active_kcal", 1000000),
    "apple_exercise_time": ("Exercise", "min", "exercise_minutes", 60000),
    "weight_body_mass": ("Body weight", "kg", "weight_kg", 2000),
}
STAGES = {"inBed": "in_bed", "awake": "awake", "core": "core", "deep": "deep",
          "rem": "rem", "asleep": "asleep"}
ADDITIVE = {"step_count", "active_energy", "apple_exercise_time"}
_MAX_INTERVAL = 7 * 86400
SLEEP = "sleep_analysis"
DAY_SIZE = 50


def _when(raw, latest):
    if not isinstance(raw, str) or len(raw) > 48:
        raise ValueError
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None or dt.year < 1900 or dt > latest:
        raise ValueError
    return dt.timestamp()


def _sample(uid, kind, item, latest):
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or len(item["id"]) > 40:
        raise ValueError
    key = UUID(item["id"]).bytes
    source = item.get("source", "")
    if not isinstance(source, str) or len(source) > 256 or "\0" in source:
        raise ValueError
    source.encode()
    start = _when(item["start" if kind == SLEEP else "date"], latest)
    end = _when(item["end"], latest) if "end" in item else None
    if end is not None and end < start:
        raise ValueError
    if kind in ADDITIVE and end is not None and end - start > _MAX_INTERVAL:
        raise ValueError
    if kind == SLEEP:
        stage = STAGES[item["stage"]]
        if end is None or not 0 < end - start <= 7 * 86400:
            raise ValueError
        # Keep a night's segments together on the morning's date.
        return uid, key, kind, start, end, end + 6 * 3600, None, stage, source
    qty = item["qty"]
    if type(qty) not in (int, float) or not 0 <= qty <= METRICS[kind][3]:
        raise ValueError
    if not qty and kind in ("weight_body_mass", "heart_rate", "resting_heart_rate"):
        raise ValueError
    return uid, key, kind, start, end, start, qty, None, source


def ingest(db, uid: int, payload: dict) -> dict:
    """Validate the envelope before writing any batches. Retry by HealthKit ID.

    The phone may include deletion notices. It has no permission to delete
    journal history, so never apply them.
    """
    if not isinstance(payload, dict) or payload.get("schema") != personal_phone.SCHEMA or "test" in payload:
        raise ValueError("Choose an Actually Free Health Data v1 export.")
    workouts, metrics, sleep = (payload.get(k, []) for k in ("workouts", "metrics", "sleep"))
    if not all(isinstance(v, list) for v in (workouts, metrics, sleep)) or len(metrics) > 100:
        raise ValueError("Invalid health data lists.")
    groups = [(SLEEP, sleep)]
    for series in metrics:
        if not isinstance(series, dict) or "data" not in series or not isinstance(series["data"], list):
            raise ValueError("Invalid metric series.")
        kind = series.get("name")
        if not isinstance(kind, str) or kind not in METRICS or series.get("units") != METRICS[kind][1]:
            raise ValueError("Unsupported metric or unit. Check the export settings.")
        groups.append((kind, series["data"]))
    if len(workouts) + sum(len(rows) for _, rows in groups) > 5000:
        raise ValueError("Reduce the batch size to 5,000 records or fewer.")

    latest = datetime.now(UTC) + timedelta(minutes=10)
    samples, invalid = [], 0
    for kind, entries in groups:
        for item in entries:
            try:
                samples.append(_sample(uid, kind, item, latest))
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                invalid += 1
    counts = personal_apple.import_phone(db, uid, {"schema": personal_phone.SCHEMA,
                                                  "workouts": workouts})
    added = 0
    if samples:
        with db._conn() as conn:
            added = conn.executemany("""
                INSERT INTO phone_health_sample
                (user_id, sample_id, kind, started, ended, anchor, quantity, stage, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, kind, sample_id) DO NOTHING
            """, samples).rowcount
    return {**counts, "routes": counts.get("routes", 0), "samples": added,
            "repeated_samples": len(samples) - added, "rejected_samples": invalid}


def _iso(stamp):
    return datetime.fromtimestamp(stamp, UTC).isoformat()


def merge_weights(db, uid, weights):
    """Overlay phone-only sessions. A later scale sync can still add composition.

    The scale already uses a 30-minute session. Keep its rows and manual
    corrections authoritative, leaving every raw sample visible under Health.
    Visit the last saved phone correction first when timestamps tie.
    """
    with db._conn() as conn:
        phone = conn.execute("""
            SELECT started, quantity, rowid FROM phone_health_sample
            WHERE user_id=? AND kind='weight_body_mass' ORDER BY started, rowid DESC
        """, (uid,)).fetchall()
    if not phone:
        return weights
    stamps = sorted(datetime.fromisoformat(w["recorded_at"]).timestamp() for w in weights)
    merged = list(weights)
    for stamp, kg, rowid in phone:
        i = bisect_left(stamps, stamp - 1800)
        if i < len(stamps) and stamps[i] <= stamp + 1800:
            continue
        insort(stamps, stamp)
        merged.append({"id": -rowid, "recorded_at": _iso(stamp), "weight_kg": kg, "phone": True})
    return sorted(merged, key=lambda w: datetime.fromisoformat(w["recorded_at"]))


def _priority(source):
    text = source.casefold()
    return (0 if "watch" in text else 1 if "iphone" in text else 2, text)


def _coverage(rows, *, sleep=False, bounds=None, sleep_spans=None):
    """Sweep intervals once. A second device contributes only uncovered time.

    For cumulative samples distribute the quantity evenly over its interval.
    Staged sleep wins over a less specific 'asleep' block. 'In bed' is a
    separate measurement and never counts as time asleep.
    """
    events = []
    instants = defaultdict(Counter)
    for r in rows:
        start, end = r["started"], r["ended"]
        key = _priority(r["source"])
        if end is None or end == start:
            if r["quantity"]:
                instants[start][key] += r["quantity"]
            continue
        if sleep:
            key = (r["stage"] == "asleep", key, r["stage"])
            rate = 1 / 60
        else:
            rate = r["quantity"] / (end - start)
            if bounds and (start < bounds[0] or end > bounds[1]):
                left, right = max(start, bounds[0]), min(end, bounds[1])
                if right <= left:
                    continue
                # Round cumulative steps at each boundary, not each day's
                # share independently. An odd step belongs to just one date.
                if r["kind"] == "step_count":
                    steps = round((right - start) * rate) - round((left - start) * rate)
                    rate = steps / (right - left)
                start, end = left, right
            # Zero readings stay in raw history without masking other devices.
            if not rate:
                continue
        events.extend([(start, key, 1, rate), (end, key, -1, -rate)])
    for start, values in instants.items():
        events.append((start, min(values), 0, values[min(values)]))
    active, rates, totals = Counter(), Counter(), Counter()
    last = None
    # Intervals are [start, end). At a shared timestamp, process ends (-1)
    # and starts (+1) before deciding whether an instant (0) is covered.
    for stamp, key, change, rate in sorted(events, key=lambda e: (e[0], e[2] == 0, e[2])):
        if active and stamp != last:
            best = min(active)
            totals[best[-1] if sleep else "value"] += (stamp - last) * (
                1 / 60 if sleep else rates[best])
            if sleep_spans is not None:
                sleep_spans.append((last, stamp, best[-1]))
        last = stamp
        if change == 0:
            if not active or key <= min(active):
                totals["value"] += rate
            continue
        active[key] += change
        rates[key] += rate
        if not active[key]:
            del active[key], rates[key]
    return totals


def _awake_between_sleep(spans):
    """Count only awake time bracketed by sleep in a continuous recording.

    Spans are already ordered and disjoint after device and stage selection.
    A gap ends the session. Never bridge unrecorded time between naps, or
    assume an isolated awake sample represents time spent in bed.
    """
    end = None
    sleeping = False
    pending = included = 0.0
    for start, stop, stage in spans:
        if start != end:
            sleeping = False
            pending = 0.0
        if stage == "awake":
            if sleeping:
                pending += stop - start
        else:
            included += pending
            pending = 0.0
            sleeping = True
        end = stop
    return included / 60


def _sleep_summary(rows):
    """Keep the estimator independent of any recorded in-bed samples.

    On paired dates return the held-out prediction separately. The regular
    chart still uses the recorded union, even if one source looks incomplete.
    """
    bed = [r for r in rows if r["stage"] == "in_bed"]
    stages = [r for r in rows if r["stage"] != "in_bed"]
    spans = []
    totals = _coverage(stages, sleep=True, sleep_spans=spans)
    result = {key: round(value, 2) for key, value in totals.items()}
    if bed:
        result["in_bed"] = round(_coverage(bed, sleep=True)["in_bed"], 2)
    asleep = ("core", "deep", "rem", "asleep")
    if not any(k in result for k in asleep):
        return result
    result["sleep_minutes"] = round(sum(result.get(k, 0) for k in asleep), 2)
    estimate = round(result["sleep_minutes"] + _awake_between_sleep(spans), 2)
    if not bed:
        result["estimated_in_bed"] = estimate
        return result

    # Group by device family only. Never include identifiers in the summary.
    comparison = {"estimate": estimate}
    for priority, label in enumerate(("watch", "phone")):
        device = [r for r in bed if _priority(r["source"])[0] == priority]
        if device:
            comparison[label] = round(_coverage(device, sleep=True)["in_bed"], 2)
    result["bed_comparison"] = comparison
    return result


def _daily(day, samples, bounds):
    grouped = defaultdict(list)
    for row in samples:
        grouped[row["kind"]].append(row)
    result = {"date": day.isoformat()}
    for kind, rows in grouped.items():
        if kind == SLEEP:
            result.update(_sleep_summary(rows))
            continue
        field = METRICS[kind][2]
        if kind == "weight_body_mass":
            result[field] = rows[-1]["quantity"]
            continue
        # A second UUID can repeat an observation exactly. Count it once
        # within this metric, before device selection or midnight rounding.
        unique = {(r["source"], r["started"], r["ended"], r["quantity"], r["stage"]): r
                  for r in rows}
        if kind in ADDITIVE:
            total = _coverage(unique.values(), bounds=bounds)["value"]
            result[field] = round(total) if field == "steps" else round(total, 2)
        else:
            values = [r["quantity"] for r in unique.values()]
            result[field] = round(math.fsum(values) / len(values), 2)
            if kind == "heart_rate":
                result.update(min_hr=min(values), max_hr=max(values))
    return result


def _bounds(day, tz):
    midnight = datetime.combine(day, time.min, tz)
    return midnight.timestamp(), (midnight + timedelta(days=1)).timestamp()


_RANGE = "FROM phone_health_sample WHERE user_id=? AND anchor>=? AND anchor<?"


class DailyHistory:
    """Cache just daily aggregates, updating affected dates as phone batches arrive."""

    _SELECT = "SELECT anchor, ended, kind, started, quantity, stage, source "

    def __init__(self):
        self.lock = threading.Lock()
        self.key = None

    @staticmethod
    def _following(day, tz, end):
        """Other local dates covered by a half-open cumulative interval."""
        last = datetime.fromtimestamp(end, tz).date()
        while day < last:
            day += timedelta(days=1)
            start, stop = _bounds(day, tz)
            if start >= end:
                break
            if start < stop:
                yield day

    def _load(self, conn, uid, tz):
        # The (user_id, anchor) index includes rowid as its tie-breaker.
        # Stream one local date at a time, retaining only spans still in use.
        stream = conn.execute(self._SELECT + """
            FROM phone_health_sample WHERE user_id=? ORDER BY anchor, rowid
        """, (uid,))
        days, carry_from = {}, {}
        pending = defaultdict(list)
        row = next(stream, None)
        while row is not None or pending:
            day = datetime.fromtimestamp(row["anchor"], tz).date() if row is not None else date.max
            if pending:
                day = min(day, min(pending))
            bounds = _bounds(day, tz)
            rows = []
            while row is not None and row["anchor"] < bounds[1]:
                rows.append(row)
                end = row["ended"]
                if end is not None and end > bounds[1] and row["kind"] in ADDITIVE:
                    for later in self._following(day, tz, end):
                        pending[later].append(row)
                        carry_from.setdefault(later, row["anchor"])
                row = next(stream, None)
            count = len(rows)
            rows.extend(pending.pop(day, ()))
            days[day] = _daily(day, rows, bounds), count
        return days, carry_from

    def _update(self, conn, uid, tz):
        # Appended samples can affect old dates as well as the newest one.
        dirty = set()
        changes = conn.execute("""
            SELECT anchor, kind, ended FROM phone_health_sample NOT INDEXED
            WHERE rowid>? AND user_id=?
        """, (self.latest, uid))
        for anchor, kind, end in changes:
            day = datetime.fromtimestamp(anchor, tz).date()
            dirty.add(day)
            if kind in ADDITIVE and end is not None:
                for later in self._following(day, tz, end):
                    self.carry_from[later] = min(anchor, self.carry_from.get(later, anchor))
                    dirty.add(later)
        for day in sorted(dirty):
            bounds = _bounds(day, tz)
            rows = conn.execute(self._SELECT + _RANGE + " ORDER BY anchor, rowid",
                                (uid, *bounds)).fetchall()
            count = len(rows)
            if day in self.carry_from:
                previous = conn.execute(self._SELECT + _RANGE + " AND ended>? ORDER BY anchor, rowid",
                                        (uid, self.carry_from[day], bounds[0], bounds[0]))
                rows.extend(r for r in previous if r["kind"] in ADDITIVE)
            self.days[day] = _daily(day, rows, bounds), count

    def read(self, db, uid, tz):
        with self.lock, db._read_snapshot() as conn:
            key = uid, str(tz)
            # SQLite can seek directly to the last rowid in this snapshot.
            # The ledger is append-only, so unchanged reads need no scan.
            latest = conn.execute("SELECT coalesce(max(rowid), 0) FROM phone_health_sample").fetchone()[0]
            if self.key != key or not self.days or latest < self.latest:
                self.days, self.carry_from = self._load(conn, uid, tz)
            elif latest > self.latest:
                self._update(conn, uid, tz)
            self.key, self.latest = key, latest
            return {"days": [self.days[d][0] for d in sorted(self.days)],
                    "samples": sum(n for _, n in self.days.values())}


def _detail(row):
    if row["kind"] == SLEEP:
        label = "Sleep · " + row["stage"].replace("_", " ").capitalize()
        qty, unit = round((row["ended"] - row["started"]) / 60, 2), "min"
    else:
        label, unit, _, _ = METRICS[row["kind"]]
        qty = row["quantity"]
    return {"type": label, "start": _iso(row["started"]),
            "end": _iso(row["ended"]) if row["ended"] is not None else None,
            "source": row["source"], "value": qty, "unit": "bpm" if unit == "count/min" else unit}


def day_detail(db, uid, tz, day, page):
    try:
        day, page = date.fromisoformat(day), int(page)
        if not 1899 <= day.year <= 9998 or not 1 <= page <= 1000000:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Choose a valid day and page.") from None
    args = (uid, *_bounds(day, tz))
    with db._conn() as conn:
        total = conn.execute("SELECT count(*) " + _RANGE, args).fetchone()[0]
        rows = conn.execute("SELECT * " + _RANGE + " ORDER BY anchor DESC, rowid DESC LIMIT ? OFFSET ?",
                            (*args, DAY_SIZE, (page - 1) * DAY_SIZE)).fetchall()
    return {"items": [_detail(r) for r in rows], "total": total, "page": page,
            "pages": max(1, math.ceil(total / DAY_SIZE))}
