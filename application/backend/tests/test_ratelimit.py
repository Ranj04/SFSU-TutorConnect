import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.services.ratelimit import RateLimiter


def make_request(path, forwarded=None, client_host="127.0.0.1"):
    headers = []
    if forwarded is not None:
        headers.append((b"x-forwarded-for", forwarded.encode("ascii")))
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": (client_host, 12345),
            "server": ("testserver", 443),
        }
    )


def test_rate_limiter_uses_rightmost_forwarded_hop():
    limiter = RateLimiter(max_requests=1, window_seconds=60)
    first = make_request("/api/auth/login", "spoof-one, 10.0.0.9")
    second = make_request("/api/auth/login", "spoof-two, 10.0.0.9")

    assert limiter._client_key(first) == "10.0.0.9:/api/auth/login"
    limiter(first)
    with pytest.raises(HTTPException) as exc_info:
        limiter(second)
    assert exc_info.value.status_code == 429


def test_rate_limiter_falls_back_to_peer_address():
    limiter = RateLimiter(max_requests=1, window_seconds=60)
    request = make_request("/api/auth/register", client_host="192.0.2.10")

    assert limiter._client_key(request) == "192.0.2.10:/api/auth/register"


def test_rate_limiter_evicts_expired_buckets(monkeypatch):
    limiter = RateLimiter(max_requests=2, window_seconds=10)
    old_request = make_request("/api/auth/login", "client, proxy-one")
    new_request = make_request("/api/auth/register", "client, proxy-two")

    monkeypatch.setattr("app.services.ratelimit.time.time", lambda: 100.0)
    limiter(old_request)
    assert "proxy-one:/api/auth/login" in limiter._hits

    monkeypatch.setattr("app.services.ratelimit.time.time", lambda: 111.0)
    limiter(new_request)

    assert "proxy-one:/api/auth/login" not in limiter._hits
    assert list(limiter._hits) == ["proxy-two:/api/auth/register"]


def test_rate_limiter_sweeps_at_most_once_per_window(monkeypatch):
    limiter = RateLimiter(max_requests=2, window_seconds=10)
    first = make_request("/api/auth/login", "client, proxy-one")
    second = make_request("/api/auth/login", "client, proxy-two")

    monkeypatch.setattr("app.services.ratelimit.time.time", lambda: 100.0)
    limiter(first)
    # Within the same window no global sweep runs, but the bucket set is
    # still bounded by the next sweep.
    monkeypatch.setattr("app.services.ratelimit.time.time", lambda: 105.0)
    limiter(second)
    assert limiter._next_sweep == 110.0
    assert len(limiter._hits) == 2
