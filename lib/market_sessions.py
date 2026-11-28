"""Regular exchange sessions for order, report, and performance attribution."""
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

_EXCHANGES = {"US": ("XNYS", "America/New_York"), "KR": ("XKRX", "Asia/Seoul")}
KST = ZoneInfo("Asia/Seoul")
# KRX published 10:00–16:30 KST for the 2027 CSAT; the installed XKRX data omits it.
# https://www.hanwhawm.com/main/bbs/indexView.cmd?cc_gubun=1&mode=center&nn_id=69155&pageVal=1&vc_bid=notice
_KR_SESSION_OVERRIDES = {date(2026, 11, 19): ((10, 0), (16, 30))}


@lru_cache(maxsize=2)
def market_calendar(market: str):
    from exchange_calendars import get_calendar

    return get_calendar(_EXCHANGES[market][0])


@lru_cache(maxsize=512)
def session_bounds(market: str, day: date) -> tuple[datetime, datetime] | None:
    cal = market_calendar(market)
    if not cal.is_session(day):
        return None
    zone = ZoneInfo(_EXCHANGES[market][1])
    if market == "KR" and (override := _KR_SESSION_OVERRIDES.get(day)):
        return tuple(datetime(day.year, day.month, day.day, *hm, tzinfo=zone) for hm in override)
    return (cal.session_open(day).to_pydatetime().astimezone(zone),
            cal.session_close(day).to_pydatetime().astimezone(zone))


def local_time(market: str, now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(_EXCHANGES[market][1]))


def order_session(market: str, now: datetime | None = None) -> tuple[datetime, datetime] | None:
    stamp = local_time(market, now)
    bounds = session_bounds(market, stamp.date())
    return bounds if bounds and bounds[0] <= stamp < bounds[1] else None


def scheduled_session(market: str, *, eod: bool = False) -> tuple[datetime, datetime] | None:
    """Wait on delayed KRX opens/closes, not on a holiday or past an order deadline."""
    from time import sleep

    stamp = local_time(market)
    bounds = session_bounds(market, stamp.date())
    if not bounds or (not eod and stamp >= bounds[1]):
        return None
    target = bounds[1] + timedelta(minutes=5) if eod else bounds[0]
    if stamp < target:
        delay = (target - stamp).total_seconds()
        if delay > 75 * 60:
            return None
        sleep(delay)
    return bounds


def snapshot_session(market: str, timestamp: str) -> tuple[date, bool] | None:
    """Legacy NAV timestamps are naive KST; date-only rows have no provable capture time."""
    if len(timestamp) <= 10:
        return None
    try:
        stamp = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    day = local_time(market, stamp if stamp.tzinfo else stamp.replace(tzinfo=KST)).date()
    return day, session_bounds(market, day) is not None
