#!/usr/bin/env python3
"""Dashboard data correctness, token panel: usage windows (24h/7d) and the hourly chart buckets of a fixture project with known
ledger events, session-stats rows and run measurements. Asserted: exact values.
Usage: python3 test-kit-dash-data-tokens.py KIT_PROJECT_ROOT"""
import calendar
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf  # noqa: E402,F401  (the shared test helper comes first)
import dashfix as F  # noqa: E402

XFAIL = {}
STATS = os.path.join(F.STATE, "session-stats.jsonl")


def test_usage_windows_exact():
	"""24h window: the master + 3 agents started within a day (fresh 133000); 7d adds the 3-day-old agent (137000); older rows stay out."""
	w = F.snapshot()["usage_windows"]
	assert (w["daily"]["fresh"], w["daily"]["total_in"], w["daily"]["sessions"], w["daily"]["agents"]) == (133000, 519000, 1, 3), w["daily"]
	assert (w["weekly"]["fresh"], w["weekly"]["total_in"], w["weekly"]["sessions"], w["weekly"]["agents"]) == (137000, 527000, 1, 4), w["weekly"]
	assert 0 < w["daily"]["est_usd"] < w["weekly"]["est_usd"]


def test_hourly_chart_buckets():
	"""24 hourly buckets whose fresh tokens add up to the 24h window, each row in the bucket of its start hour; the 30-day series
	has 720 buckets and holds every row up to 30 days (144000)."""
	s = F.snapshot()
	hourly = s["hourly_tokens_24h"]
	assert len(hourly) == 24 and sum(b["fresh"] for b in hourly) == 133000, [b["fresh"] for b in hourly]
	by_epoch = {b["epoch"]: b for b in hourly}
	for r in F.stats_rows():
		start = calendar.timegm(time.strptime(r["start"], "%Y-%m-%dT%H:%M"))
		if time.time() - start <= 20 * 3600:
			assert by_epoch[start // 3600 * 3600]["fresh"] >= r["fresh"], (r["session"], by_epoch[start // 3600 * 3600])
	assert s["hourly_tokens_24h_by_provider"]["claude"] == hourly
	series = s["token_usage_30d_by_provider"]["claude"]
	assert len(series) == 720 and sum(b["fresh"] for b in series) == 144000, sum(b["fresh"] for b in series)
	assert [b["epoch"] for b in hourly] == sorted(b["epoch"] for b in hourly)


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), XFAIL))
