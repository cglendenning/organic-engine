"""Craig's day. Everything counted or shown by day starts at midnight Pacific."""
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")


def pacific_day(moment):
    return moment.astimezone(PACIFIC).date()
