"""Tests for the deployment settings: the per-user daily query cap (usage.py) and the
synthesizer's page-text budget (planner.page_char_limit). No network, no Mongo, no LLM.
"""
import asyncio
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from planner import MIN_PAGE_CHARS, PAGE_CHARS, output_rules, page_char_limit
from usage import take_query_slot, utc_day


class FakeUsage:
    """Just enough of a Motor collection for take_query_slot: an upserting $inc."""

    def __init__(self):
        self.counts = {}

    async def find_one_and_update(self, filter, update, upsert, return_document):
        key = (filter["user_id"], filter["day"])
        self.counts[key] = self.counts.get(key, 0) + update["$inc"]["count"]
        return {**filter, "count": self.counts[key]}


DAY1 = datetime(2026, 12, 16, 23, 59, tzinfo=timezone.utc)
DAY2 = datetime(2026, 12, 17, 0, 1, tzinfo=timezone.utc)


def test_daily_cap_counts_per_user_per_utc_day():
    coll = FakeUsage()
    take = lambda user, now: asyncio.run(take_query_slot(coll, user, 3, now))
    assert [take("a@x.com", DAY1) for _ in range(4)] == [True, True, True, False]
    assert take("b@x.com", DAY1) is True              # another user has their own count
    assert take("a@x.com", DAY2) is True              # a new UTC day starts again
    assert utc_day(DAY1) == "2026-12-16" and utc_day(DAY2) == "2026-12-17"


def test_daily_cap_off_by_default():
    coll = FakeUsage()
    assert asyncio.run(take_query_slot(coll, "a@x.com", 0, DAY1)) is True
    assert asyncio.run(take_query_slot(None, "a@x.com", 5, DAY1)) is True   # no Mongo: never blocks
    assert coll.counts == {}


def _with_budget(value, n):
    old = os.environ.get("SYNTH_TEXT_BUDGET")
    try:
        if value is None:
            os.environ.pop("SYNTH_TEXT_BUDGET", None)
        else:
            os.environ["SYNTH_TEXT_BUDGET"] = value
        return page_char_limit(n)
    finally:
        if old is None:
            os.environ.pop("SYNTH_TEXT_BUDGET", None)
        else:
            os.environ["SYNTH_TEXT_BUDGET"] = old


def test_page_budget():
    assert _with_budget(None, 12) == PAGE_CHARS           # unset: today's behaviour
    assert _with_budget("0", 12) == PAGE_CHARS
    assert _with_budget("junk", 12) == PAGE_CHARS
    assert _with_budget("16000", 4) == PAGE_CHARS          # few pages: the per-page cap still applies
    assert _with_budget("16000", 10) == 1600               # shared evenly
    assert _with_budget("16000", 100) == MIN_PAGE_CHARS    # never below the floor


def test_output_rules():
    old = os.environ.pop("SYNTH_MAX_LEADS", None)
    try:
        text = output_rules()
        assert "at most 15 words" in text and "At most" not in text.split("15 words", 1)[1]
        os.environ["SYNTH_MAX_LEADS"] = "8"
        assert "At most 8 leads" in output_rules()
        os.environ["SYNTH_MAX_LEADS"] = "junk"
        assert "leads:" not in output_rules()
    finally:
        os.environ.pop("SYNTH_MAX_LEADS", None)
        if old is not None:
            os.environ["SYNTH_MAX_LEADS"] = old
