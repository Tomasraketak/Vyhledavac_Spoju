"""Odolnost HTTP klienta – retry, detekce blokace, přestávky po odmítnutí."""

import asyncio

import httpx
import pytest

from vyhledavac.errors import BlockedError, RateLimitedError, TransientProviderError
from vyhledavac.http import (
    CoolDown, HttpClient, RetryPolicy, build_headers, looks_blocked, shared_limiter,
)


def test_detects_cloudflare_page_behind_http_200():
    body = "<html><title>Just a moment...</title><div id='cf-browser-verification'></div></html>"
    assert looks_blocked(200, body)


def test_detects_403():
    assert looks_blocked(403, "")


def test_normal_json_is_not_blocked():
    assert not looks_blocked(200, '{"routes": []}')


def test_headers_are_internally_consistent():
    """Chrome UA musí mít i sec-ch-ua; Firefox naopak ne."""
    chrome = build_headers({
        "user_agent": "Mozilla/5.0 Chrome/131.0.0.0",
        "sec_ch_ua": '"Chrome";v="131"', "platform": '"Windows"'})
    assert "sec-ch-ua" in chrome and chrome["sec-ch-ua-mobile"] == "?0"

    firefox = build_headers({
        "user_agent": "Mozilla/5.0 Firefox/133.0", "sec_ch_ua": "", "platform": '"Windows"'})
    assert "sec-ch-ua" not in firefox


def test_retry_backoff_grows_and_is_capped():
    policy = RetryPolicy(base_delay=1.0, max_delay=8.0, jitter=0.0)
    assert policy.delay_for(0) == 1.0
    assert policy.delay_for(1) == 2.0
    assert policy.delay_for(10) == 8.0


@pytest.mark.asyncio
async def test_retries_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="upstream down")
        return httpx.Response(200, json={"ok": True})

    client = HttpClient("test", retry=RetryPolicy(attempts=4, base_delay=0.01, jitter=0))
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        assert await client.get_json("https://example.test/api") == {"ok": True}
        assert calls["n"] == 3
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_refusal_is_not_repeated_and_leads_to_a_pause():
    """Odmítnutí se neopakuje; po druhém v řadě hostitel nedostane žádný dotaz."""
    calls = []

    def handler(request):
        calls.append(request.headers.get("user-agent"))
        return httpx.Response(403, text="Access denied")

    client = HttpClient("test", retry=RetryPolicy(attempts=3, base_delay=0.01, jitter=0))
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        for expected in (1, 2, 2, 2):
            with pytest.raises(BlockedError):
                await client.get_json("https://example.test/api")
            assert len(calls) == expected
        assert 0 < client.cool_down.paused()["test"] <= CoolDown.BASE
        with pytest.raises(BlockedError):
            await client.get_json("https://other.test/api")      # jiný hostitel pauzu nemá
        assert len(calls) == 3
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_success_clears_strikes_and_long_retry_after_is_respected():
    answers = [httpx.Response(403), httpx.Response(200, json={}), httpx.Response(403),
               httpx.Response(200, json={}), httpx.Response(429, headers={"Retry-After": "120"})]
    client = HttpClient("test", retry=RetryPolicy(attempts=3, base_delay=0.01, jitter=0))
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: answers.pop(0)))
    try:
        for _ in range(2):
            with pytest.raises(BlockedError):
                await client.get_json("https://example.test/api")
            await client.get_json("https://example.test/api")
        with pytest.raises(RateLimitedError):
            await client.get_json("https://example.test/api")
        assert client.cool_down.remaining("test", "example.test") > 100
    finally:
        await client.close()


def test_limits_are_shared_between_searches():
    async def run():
        a = shared_limiter("Dopravce", min_interval=0.1, concurrency=2)
        return a is shared_limiter("Dopravce", min_interval=0.1, concurrency=2), \
            a is shared_limiter("Jiný", min_interval=0.1, concurrency=2)

    assert asyncio.run(run()) == (True, False)


def test_plain_client_does_not_pretend_to_be_a_browser():
    headers = build_headers({"user_agent": "Mozilla/5.0 Chrome"}, plain=True)
    assert "User-Agent" not in headers and not any(k.lower().startswith("sec-") for k in headers)


@pytest.mark.asyncio
async def test_html_instead_of_json_is_reported_as_block():
    def handler(request):
        return httpx.Response(200, text="<html><body>captcha required</body></html>")

    client = HttpClient("test", retry=RetryPolicy(attempts=1, base_delay=0.01, jitter=0))
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(BlockedError):
            await client.get_json("https://example.test/api")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_timeout_is_retried_then_reported():
    def handler(request):
        raise httpx.ConnectTimeout("too slow")

    client = HttpClient("test", retry=RetryPolicy(attempts=2, base_delay=0.01, jitter=0))
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(TransientProviderError):
            await client.get_json("https://example.test/api")
    finally:
        await client.close()
