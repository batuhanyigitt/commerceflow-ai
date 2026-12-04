import random

import pytest

from commerceflow.http import TransportTimeout
from commerceflow.integrations.woo_client import WooApiError, WooClient
from commerceflow.jobs.retry import RetryPolicy, TransientError, call_with_retries, parse_retry_after
from commerceflow.testing import ScriptedTransport, json_response


def test_backoff_is_bounded_and_jittered():
    policy = RetryPolicy(base_delay=2, max_delay=30)
    rng = random.Random(1)
    for attempt in range(1, 12):
        ceiling = min(30, 2 * 2 ** (attempt - 1))
        delays = [policy.delay(attempt, rng) for _ in range(200)]
        assert all(0 <= d <= ceiling for d in delays)
        assert len({round(d, 6) for d in delays}) > 150  # spread out, not all the same


def test_retry_after_header_parsing():
    assert parse_retry_after("7") == 7.0
    assert parse_retry_after("99999") == 300.0  # capped
    assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
    assert parse_retry_after(None) is None


def test_call_with_retries_gives_up_after_max_attempts():
    calls = []

    def always_fails():
        calls.append(1)
        raise TransientError("boom")

    with pytest.raises(TransientError):
        call_with_retries(always_fails, RetryPolicy(max_attempts=3), sleep=lambda s: None)
    assert len(calls) == 3


def make_client(script, sleeps):
    return WooClient("http://shop.test", "u", "p", ScriptedTransport(script=script),
                     retry_policy=RetryPolicy(max_attempts=4, base_delay=1, max_delay=8),
                     sleep=sleeps.append)


def test_woo_client_recovers_from_429_using_retry_after():
    sleeps: list[float] = []
    client = make_client([json_response({}, status=429, headers={"Retry-After": "3"}),
                          json_response({"id": 9})], sleeps)
    assert client.get_order(9) == {"id": 9}
    assert sleeps == [3.0]


def test_woo_client_recovers_from_500_and_timeout():
    sleeps: list[float] = []
    client = make_client([json_response({}, status=500), TransportTimeout("read timeout"),
                          json_response({"id": 9})], sleeps)
    assert client.get_order(9)["id"] == 9
    assert len(sleeps) == 2


def test_woo_client_does_not_retry_permanent_errors():
    sleeps: list[float] = []
    client = make_client([json_response({"code": "woocommerce_rest_shop_order_invalid_id"}, status=404)], sleeps)
    with pytest.raises(WooApiError):
        client.get_order(9)
    assert sleeps == []


def test_woo_client_gives_up_when_outage_persists():
    sleeps: list[float] = []
    client = make_client([json_response({}, status=503)] * 4, sleeps)
    with pytest.raises(TransientError):
        client.get_order(9)
    assert len(sleeps) == 3  # 4 attempts -> 3 waits
