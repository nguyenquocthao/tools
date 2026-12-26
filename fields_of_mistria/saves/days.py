# SPDX-License-Identifier: AGPL-3.0-only
"""Read the saved farm date and weather, and verify that a night was saved."""

import time

from ..checks import RouteError, SaveError, polls
from .files import SaveFile, existing_save

DAY_SECONDS = 86400
DAYS_PER_SEASON = 28
RAIN = frozenset({"inclement", "heavy_inclement"})


def save_integer(value):
    # GameMaker serializes some otherwise integral counters as JSON floats.
    if type(value) is int or (type(value) is float and value.is_integer()):
        return int(value)
    return None


def day_number(date):
    """Saved dates count seconds from Spring 1, which is day 1."""
    return date // DAY_SECONDS + 1


def save_date(save, records=None):
    data = (save.read() if records is None else records).get("gamedata")
    date = save_integer(data.get("date")) if isinstance(data, dict) else None
    if date is None or date < 0 or date % DAY_SECONDS:
        raise RouteError(f"Unrecognized save date in {save.path}")
    return date


def saved_weather(save, date):
    """Read today's forecast from the same overnight save used to check the date."""
    data = save.read().get("gamedata")
    weather = data.get("weather") if isinstance(data, dict) else None
    forecast = weather.get("forecast") if isinstance(weather, dict) else None
    if not isinstance(forecast, list) or len(forecast) != DAYS_PER_SEASON:
        return None
    value = forecast[(date // DAY_SECONDS) % DAYS_PER_SEASON]
    return value if isinstance(value, str) else None


def require_autosave(save, configured):
    path = save if save is not None else configured
    if path is None:
        raise RouteError("go-to-sleep needs an existing .sav file from this session (set autosave or use --save)")
    baseline = existing_save(path, kind="autosave", note="no input sent")
    return baseline, save_date(baseline)


def check_bedtime(records, date, *, normal_sleep, empty_stamina):
    """Require the night that ended on this date to have finished as planned."""
    if normal_sleep:
        status = records.get("player", {}).get("stats", {}).get("end_of_day_status")
        if status != "normal":
            raise RouteError(f"Next day saved, but normal sleep was not verified ({status or 'unknown'})")
    if empty_stamina:
        days = records.get("game_stats", {}).get("end_of_day_stats")
        slept = date // DAY_SECONDS
        end = days[slept - 1] if isinstance(days, list) and len(days) >= slept else None
        stamina = end.get("stamina") if isinstance(end, dict) else None
        if type(stamina) not in (int, float) or stamina != 0:
            raise RouteError(f"Next day saved, but zero bedtime stamina was not verified (stamina: {stamina})")


def wait_for_next_date(baseline, date, timeout, *, clock=time.monotonic, sleep=time.sleep,
                       normal_sleep=False, empty_stamina=False, on_wait=None):
    def pause(interval):
        if on_wait is not None:
            on_wait()
        sleep(interval)

    for _ in polls(timeout, clock=clock, sleep=pause):
        current = SaveFile.scan(baseline.path)
        if current is None or current == baseline:
            continue
        try:
            records = current.read()
            latest = save_date(current, records)
        except (OSError, SaveError):
            continue  # The game may still be writing the save.
        if latest == date + DAY_SECONDS:
            check_bedtime(records, latest, normal_sleep=normal_sleep, empty_stamina=empty_stamina)
            return latest
        if latest != date:
            raise RouteError(f"Expected the next morning, but the save date changed from {date} to {latest}")
    raise RouteError(f"No next-morning save verified at {baseline.path}; check before retrying")
