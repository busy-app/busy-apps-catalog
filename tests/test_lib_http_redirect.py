"""Tests for following API redirects in the HTTP client (PD-710 #2)."""

import httpx2
import pytest

from tools.lib_http import HttpError, request

API = "https://api.github.com/"
TOKEN = "s3cret-token"
H = {"Authorization": f"Bearer {TOKEN}"}


def routed(table):
    """Handler answering by URL from `table` (value or list consumed in order)."""
    seen: list[tuple[str, str, str | None]] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        url = str(req.url)
        seen.append((req.method, url, req.headers.get("authorization")))
        answer = table[url]
        if isinstance(answer, list):
            answer = answer.pop(0)
        return answer

    return handler, seen


def redirect(location, status=301):
    return httpx2.Response(status, headers={"Location": location} if location else {})


def get(url="https://api.github.com/repos/Old/Name", **kw):
    return request("GET", url, headers=H, follow_to=API, **kw)


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_get_redirect_is_followed_with_headers(mock_http, status):
    handler, seen = routed(
        {
            "https://api.github.com/repos/Old/Name": redirect(
                "https://api.github.com/repositories/1", status
            ),
            "https://api.github.com/repositories/1": httpx2.Response(200, content=b"ok"),
        }
    )
    mock_http(handler)
    assert get().content == b"ok"
    assert [s[2] for s in seen] == [f"Bearer {TOKEN}"] * 2


def test_relative_location_is_followed(mock_http):
    handler, seen = routed(
        {
            "https://api.github.com/repos/Old/Name": redirect("/repositories/1"),
            "https://api.github.com/repositories/1": httpx2.Response(200, content=b"ok"),
        }
    )
    mock_http(handler)
    assert get().content == b"ok"


def test_three_hops_allowed_four_refused(mock_http):
    base = "https://api.github.com/r"
    table = {
        f"{base}0": redirect(f"{base}1"),
        f"{base}1": redirect(f"{base}2"),
        f"{base}2": redirect(f"{base}3"),
        f"{base}3": httpx2.Response(200, content=b"ok"),
    }
    handler, seen = routed(table)
    mock_http(handler)
    assert get(f"{base}0").content == b"ok"
    table[f"{base}3"] = redirect(f"{base}4")
    table[f"{base}4"] = httpx2.Response(200, content=b"ok")
    handler, seen = routed(table)
    mock_http(handler)
    with pytest.raises(HttpError) as error:
        get(f"{base}0")
    assert error.value.status == 301
    assert len(seen) == 4


def test_loop_is_refused(mock_http):
    a, b = "https://api.github.com/a", "https://api.github.com/b"
    handler, seen = routed({a: redirect(b), b: redirect(a)})
    mock_http(handler)
    with pytest.raises(HttpError) as error:
        get(a)
    assert error.value.status == 301 and len(seen) <= 4


def test_missing_location_is_refused(mock_http):
    handler, seen = routed({"https://api.github.com/x": redirect(None)})
    mock_http(handler)
    with pytest.raises(HttpError) as error:
        get("https://api.github.com/x")
    assert error.value.status == 301 and len(seen) == 1


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.test/steal",
        "https://api.github.com.evil.test/x",
        "http://api.github.com/x",
        "https://api.github.com@evil.test/x",
    ],
)
def test_foreign_location_is_refused_without_a_request(mock_http, target):
    handler, seen = routed({"https://api.github.com/x": redirect(target)})
    mock_http(handler)
    with pytest.raises(HttpError) as error:
        get("https://api.github.com/x")
    assert error.value.status == 301
    assert len(seen) == 1
    assert TOKEN not in str(error.value) and TOKEN not in repr(error.value)


@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE"])
def test_non_get_is_not_followed(mock_http, method):
    handler, seen = routed(
        {"https://api.github.com/x": redirect("https://api.github.com/y")}
    )
    mock_http(handler)
    with pytest.raises(HttpError) as error:
        request(method, "https://api.github.com/x", headers=H, follow_to=API)
    assert error.value.status == 301 and len(seen) == 1


def test_without_follow_to_nothing_changes(mock_http):
    handler, seen = routed(
        {"https://api.github.com/x": redirect("https://api.github.com/y")}
    )
    mock_http(handler)
    with pytest.raises(HttpError) as error:
        request("GET", "https://api.github.com/x", headers=H)
    assert error.value.status == 301 and len(seen) == 1


def test_retry_after_redirect_works(mock_http):
    handler, seen = routed(
        {
            "https://api.github.com/x": redirect("https://api.github.com/y"),
            "https://api.github.com/y": [
                httpx2.Response(503),
                httpx2.Response(200, content=b"ok"),
            ],
        }
    )
    sleeps = mock_http(handler)
    assert get("https://api.github.com/x").content == b"ok"
    assert sleeps and all(s[2] == f"Bearer {TOKEN}" for s in seen)
