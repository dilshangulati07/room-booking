"""Pure scheduling helpers for the booking module.

Nothing in this file imports Odoo, so the core rules (overlap, opening hours,
next free slot) can be unit-tested on their own (see tests_pure/ at the repo
root) and reused by the models.

Conventions:
- Odoo stores Datetime fields as *naive UTC* datetimes. Every function here
  takes and returns naive UTC datetimes, plus the resource's timezone name
  when local opening hours matter.
- An opening window is (weekday, hour_from, hour_to): weekday 0 = Monday,
  hours as floats (8.5 = 08:30, 24.0 = midnight at the end of the day).
"""
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

UTC = ZoneInfo("UTC")


def overlaps(start_a, stop_a, start_b, stop_b):
    """True if the half-open intervals [start_a, stop_a) and [start_b, stop_b) share time.

    Touching intervals (one ends exactly when the next starts) do NOT overlap,
    so back-to-back bookings 9-10 and 10-11 are allowed.
    """
    return start_a < stop_b and stop_a > start_b


def to_local(dt_utc, tz_name):
    """Naive UTC datetime -> naive local datetime in tz_name."""
    return dt_utc.replace(tzinfo=UTC).astimezone(ZoneInfo(tz_name)).replace(tzinfo=None)


def to_utc(dt_local, tz_name):
    """Naive local datetime in tz_name -> naive UTC datetime."""
    return dt_local.replace(tzinfo=ZoneInfo(tz_name)).astimezone(UTC).replace(tzinfo=None)


def float_to_time_parts(hours):
    """8.5 -> (8, 30). 24.0 is handled by the caller as 'end of day'."""
    h = int(hours)
    m = int(round((hours - h) * 60))
    if m == 60:
        h, m = h + 1, 0
    return h, m


def window_bounds(day, hour_from, hour_to):
    """Local datetimes for a window on a given local date."""
    h, m = float_to_time_parts(hour_from)
    start = datetime.combine(day, time(h, m))
    if hour_to >= 24:
        stop = datetime.combine(day + timedelta(days=1), time(0, 0))
    else:
        h, m = float_to_time_parts(hour_to)
        stop = datetime.combine(day, time(h, m))
    return start, stop


def fits_windows(start_utc, stop_utc, windows, tz_name):
    """True if the booking lies entirely inside ONE opening window.

    A booking may not span two windows (e.g. across a lunch break) or two
    days; that keeps the rule easy to explain and covers normal meetings.
    """
    if not windows or stop_utc <= start_utc:
        return False
    start_l = to_local(start_utc, tz_name)
    stop_l = to_local(stop_utc, tz_name)
    for weekday, hour_from, hour_to in windows:
        if weekday != start_l.weekday():
            continue
        w_start, w_stop = window_bounds(start_l.date(), hour_from, hour_to)
        if w_start <= start_l and stop_l <= w_stop:
            return True
    return False


def describe_windows(windows):
    """Human text like 'Mon 08:00-18:00, Tue 08:00-18:00'."""
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    def fmt(x):
        if x >= 24:
            return "24:00"
        h, m = float_to_time_parts(x)
        return f"{h:02d}:{m:02d}"

    return ", ".join(f"{names[d]} {fmt(a)}-{fmt(b)}" for d, a, b in sorted(windows)) or "no opening hours"


def next_free_slot(duration, earliest_utc, windows, busy, tz_name, days_ahead=14, step_minutes=15):
    """First start time (naive UTC) at or after earliest_utc where a booking of
    `duration` fits inside an opening window without touching any busy interval.

    busy: iterable of (start_utc, stop_utc) for active bookings on the resource.
    Start times are rounded up to the next `step_minutes` so suggestions look
    like 10:15, not 10:07. Returns None if nothing fits within days_ahead.
    """
    if duration <= timedelta(0) or not windows:
        return None
    busy_local = sorted((to_local(a, tz_name), to_local(b, tz_name)) for a, b in busy)
    earliest_l = to_local(earliest_utc, tz_name)

    def round_up(dt):
        if dt.second or dt.microsecond:
            dt = dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
        return dt + timedelta(minutes=(-dt.minute) % step_minutes)

    for offset in range(days_ahead + 1):
        day = earliest_l.date() + timedelta(days=offset)
        day_windows = sorted((a, b) for d, a, b in windows if d == day.weekday())
        for hour_from, hour_to in day_windows:
            w_start, w_stop = window_bounds(day, hour_from, hour_to)
            candidate = round_up(max(w_start, earliest_l))
            for b_start, b_stop in busy_local:
                if b_stop <= candidate:
                    continue
                if candidate + duration <= b_start:
                    break  # fits before this busy block
                candidate = round_up(max(candidate, b_stop))
            if candidate + duration <= w_stop:
                return to_utc(candidate, tz_name)
    return None


# Allowed lifecycle moves. Anything not listed is refused by the model.
TRANSITIONS = {
    "requested": {"confirmed", "cancelled"},
    "confirmed": {"completed", "cancelled", "requested"},  # 'requested' = re-approval after a time change
    "cancelled": set(),
    "completed": set(),
}


def can_move(old_state, new_state):
    return new_state in TRANSITIONS.get(old_state, set())
