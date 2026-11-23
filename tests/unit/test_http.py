import json
from typing import TYPE_CHECKING

import pytest

from subako_function_sdk import http
from subako_function_sdk._host import current_host
from support.fake_host import FakeHost, ok

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def host() -> Iterator[FakeHost]:
    fake = FakeHost()
    token = current_host.set(fake)
    yield fake
    current_host.reset(token)


def test_get_sends_the_request_and_reads_the_inline_body(host: FakeHost) -> None:
    host.http_answers.append(ok('{"stargazers_count": 7}', headers={"content-type": "application/json"}))

    response = http.get("https://api.github.com/repos/a/b", headers={"accept": "application/json"})

    assert host.http_sent == [
        {
            "method": "GET",
            "url": "https://api.github.com/repos/a/b",
            "headers": {"accept": "application/json"},
            "output": {"type": "inline"},
        }
    ]
    assert response.status == 200
    assert response.headers == {"content-type": "application/json"}
    assert response.json() == {"stargazers_count": 7}


@pytest.mark.parametrize(
    ("body", "wire"),
    [
        ("hi", {"type": "text", "text": "hi"}),
        (http.JsonBody({"a": [1]}), {"type": "json", "json": {"a": [1]}}),
        (http.VolumeFile("/volume/tmp/in.bin"), {"type": "file", "path": "/volume/tmp/in.bin"}),
    ],
)
def test_bodies_go_as_text_json_or_a_volume_file(
    host: FakeHost, body: str | http.JsonBody | http.VolumeFile, wire: dict[str, object]
) -> None:
    host.http_answers.append(ok(""))
    http.request("https://example.com", method=http.Method.POST, body=body)
    assert host.http_sent[0]["body"] == wire


def test_save_to_redirects_and_timeout_are_sent_and_a_saved_body_is_a_file(host: FakeHost) -> None:
    saved = {"ok": {"status": 200, "headers": {}, "body": {"type": "file", "path": "/volume/tmp/x", "bytes": 5}}}
    host.http_answers.append(json.dumps(saved))

    response = http.request("https://example.com", save_to="/volume/tmp/x", follow_redirects=False, timeout=0.0001)

    assert host.http_sent[0] == {
        "method": "GET",
        "url": "https://example.com",
        "headers": {},
        "output": {"type": "file", "path": "/volume/tmp/x"},
        "follow_redirects": False,
        "timeout_ms": 1,
    }
    assert response.body == http.FileBody(path="/volume/tmp/x", size=5)
    with pytest.raises(TypeError, match="saved to /volume/tmp/x"):
        _ = response.text


@pytest.mark.parametrize(
    ("answer", "kind", "raw_kind"),
    [
        (
            '{"error":{"kind":"host_not_allowed","message":"no"}}',
            http.HttpErrorKind.HOST_NOT_ALLOWED,
            "host_not_allowed",
        ),
        ('{"error":{"kind":"brand_new","message":"no"}}', http.HttpErrorKind.UNKNOWN, "brand_new"),
        (OSError("subako_http.request returned -1"), http.HttpErrorKind.ABI, "abi"),
        ("not json", http.HttpErrorKind.ABI, "abi"),
        ('{"ok":{"status":"200","headers":{},"body":{"type":"inline","text":""}}}', http.HttpErrorKind.ABI, "abi"),
        ('{"ok":{"status":200,"headers":{},"body":{"type":"stream"}}}', http.HttpErrorKind.ABI, "abi"),
    ],
)
def test_failures_raise_http_error_with_their_kind(
    host: FakeHost, answer: str | OSError, kind: http.HttpErrorKind, raw_kind: str
) -> None:
    host.http_answers.append(answer)
    with pytest.raises(http.HttpError) as raised:
        http.get("https://example.com")
    assert (raised.value.kind, raised.value.raw_kind) == (kind, raw_kind)


def test_http_outside_serve_says_where_it_works() -> None:
    with pytest.raises(http.HttpError, match="only inside a tool"):
        http.get("https://example.com")


def test_a_request_over_the_worker_limit_is_refused_before_it_is_sent(host: FakeHost) -> None:
    with pytest.raises(http.HttpError) as raised:
        http.request("https://example.com", method=http.Method.POST, body="x" * http.REQUEST_MAX_BYTES)
    assert raised.value.kind is http.HttpErrorKind.TOO_LARGE
    assert host.http_sent == []
