"""Tests for how the API clients handle GitHub's rate limits."""

import json

import pytest
import requests

from copilot_usage_tracker import collector
from copilot_usage_tracker.config import Settings

NOW = 1_800_000_000
SECONDARY = "You have exceeded a secondary rate limit."


def answer(status, body="{}", **headers):
    resp = requests.Response()
    resp.status_code = status
    resp.url = "https://api.github.example/x"
    resp._content = body.encode()
    resp.headers.update({k.replace("_", "-"): v for k, v in headers.items()})
    return resp


OK = answer(200, json.dumps({"download_links": [], "report_day": "2026-12-01", "usageItems": []}))


@pytest.fixture(params=["reports", "billing"])
def call(request, monkeypatch):
    """Run one API call against prepared answers; returns (requests sent, waits)."""
    settings = Settings(github_token="made-up", enterprise="acme", db_path="unused")
    if request.param == "reports":
        client = collector.CopilotReportsClient(settings)
        send = lambda: client.report_links("users-1-day", "2026-12-01")
    else:
        client = collector.BillingClient(settings)
        send = lambda: client.ai_credit_usage(2026, 12)
    waits = []
    monkeypatch.setattr(collector.time, "sleep", waits.append)
    monkeypatch.setattr(collector.time, "time", lambda: NOW)

    def run(*answers):
        left = list(answers)
        monkeypatch.setattr(client.session, "get", lambda *a, **k: left.pop(0))
        try:
            send()
        finally:
            run.sent = len(answers) - len(left)
        return run.sent, waits

    run.waits = waits
    return run


def test_429_waits_for_retry_after(call):
    limited = answer(429, Retry_After="30", X_RateLimit_Reset=str(NOW + 500))
    assert call(limited, OK) == (2, [31])


def test_429_without_retry_after_waits_for_the_reset(call):
    assert call(answer(429, X_RateLimit_Reset=str(NOW + 120)), OK) == (2, [121])


@pytest.mark.parametrize("headers", [{}, {"Retry_After": "soon"}])
def test_429_without_a_usable_time_waits_a_minute(call, headers):
    assert call(answer(429, **headers), OK) == (2, [60])


def test_secondary_limit_with_403_respects_retry_after(call):
    assert call(answer(403, SECONDARY, Retry_After="5"), OK) == (2, [6])


def test_waiting_has_an_upper_limit(call):
    assert call(answer(429, Retry_After="999999"), OK) == (2, [collector.MAX_WAIT])


def test_a_reset_in_the_past_waits_a_second(call):
    assert call(answer(403, SECONDARY, X_RateLimit_Reset=str(NOW - 50)), OK) == (2, [1])


def test_gives_up_after_the_last_attempt(call):
    with pytest.raises(requests.HTTPError, match="429"):
        call(*[answer(429, Retry_After="1")] * 5)
    assert call.sent == collector.MAX_ATTEMPTS
    assert len(call.waits) == collector.MAX_ATTEMPTS - 1  # no wait before giving up


@pytest.mark.parametrize("status", [403, 404, 500])
def test_other_errors_are_not_retried(call, status):
    with pytest.raises(requests.HTTPError):
        call(answer(status, "Resource not accessible"), OK)
    assert (call.sent, call.waits) == (1, [])
