"""The schedule: the worker starts the surveillance, the acquisition and the
backup itself.

The settings surveillance.day and surveillance.hour name the moments of the
surveillance: one a week, or one every day with the value `daily`. When a
moment has come, the worker queues a surveillance job and, behind it, an
acquisition job (texts for the items without extractions). The setting
backup.day names the day of the weekly backup, which is queued at the same
hour, behind the surveillance of that day. Each job carries the moment it
was queued for, and a moment that already has its job is not queued again.
A worker that was not running at the moment queues the jobs when it starts,
if no more than GRACE has passed; a moment missed by more waits for the
next one.
"""

import datetime

import psycopg

from scriptorium_server import jobs
from scriptorium_server.settings import DAYS, EVERY_DAY, Settings

GRACE = datetime.timedelta(hours=12)
# The two schedules and the jobs each queues, in this order, so that a
# backup of the same moment holds what the two before it brought in.
RUNS = {"surveillance": ("surveillance", "acquisition"), "backup": ("backup",)}


def moment(current: Settings, now: datetime.datetime, *, after: bool = False,
           of: str = "surveillance") -> datetime.datetime | None:
    """The moment of the schedule `of` (surveillance or backup) last reached
    at `now`, or with `after` the next one to come; None when that schedule
    is switched off."""
    day = str(current[f"{of}.day"])
    at = now.replace(hour=int(current["surveillance.hour"]), minute=0, second=0, microsecond=0)
    if day == EVERY_DAY:
        step = datetime.timedelta(days=1)
    elif day in DAYS:
        step = datetime.timedelta(days=7)
        at -= datetime.timedelta(days=(now.weekday() - DAYS.index(day)) % 7)
    else:
        return None
    if at > now:
        at -= step
    return at + step if after else at


def waiting(conn: psycopg.Connection, current: Settings,
            now: datetime.datetime | None = None, *, of: str = "surveillance"
            ) -> datetime.datetime | None:
    """The moment of the schedule `of` whose runs are due and not queued yet, if any."""
    now = now or datetime.datetime.now()
    at = moment(current, now, of=of)
    if at is None or now - at > GRACE:
        return None
    queued = conn.execute(
        "SELECT 1 FROM jobs WHERE kind = ANY(%s) AND payload->>'scheduled' = %s LIMIT 1",
        (list(RUNS[of]), at.isoformat(timespec="minutes"))).fetchone()
    return None if queued else at


def due(conn: psycopg.Connection, current: Settings,
        now: datetime.datetime | None = None) -> list[int]:
    """Queue the surveillance with its acquisition, and the backup, when their
    moments have come and they are not queued yet; returns the new jobs' ids."""
    ids = []
    for of, kinds in RUNS.items():
        at = waiting(conn, current, now, of=of)
        if at is not None:
            ids += [jobs.enqueue(conn, kind, {"scheduled": at.isoformat(timespec="minutes")})
                    for kind in kinds]
    conn.commit()
    return ids
