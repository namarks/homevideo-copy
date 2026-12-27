"""What an iPhone sends by itself while the app is closed: whole files, no cookies."""

import hashlib
import http.client
import json
from urllib.parse import urlsplit

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_added import adding  # noqa: F401  (fixture)
from test_site_visibility import site  # noqa: F401  (fixture)

HEADERS = {"X-Requested-With": "fetch"}


@pytest.fixture
def phone(adding):  # noqa: F811
    app, base, root = adding
    who = next(u["username"] for u in app.store.users() if u["can_edit"] and not u["is_admin"])
    line = http.client.HTTPConnection(urlsplit(base).netloc, timeout=20)
    yield app, line, {**HEADERS, "Authorization": f"Bearer {app.store.new_session(who)}"}, root
    line.close()


def _send(line, headers, body, path="/api/phone/check", method="POST", **more):
    line.request(method, path, body=body, headers=headers, **more)
    answer = line.getresponse()
    return answer, json.loads(answer.read() or b"{}")


def test_a_whole_file_arrives_and_nothing_is_kept(phone):
    app, line, headers, root = phone
    before = {p for p in root.rglob("*")}
    data = bytes(range(256)) * 12_000  # (more than is read at a time)
    for _ in range(2):  # (twice on one connection: all of the first was read)
        answer, said = _send(line, headers, data)
        assert answer.status == 200
        assert said == {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        assert answer.getheader("X-Received-Bytes") == str(len(data))
        assert answer.getheader("X-Received-SHA256") == said["sha256"]
    assert {p for p in root.rglob("*")} == before
    assert not app.store.owners()


def test_a_file_without_a_length_arrives_too(phone):
    _, line, headers, _ = phone
    parts = [b"a" * 70_000, b"b" * 3, b"c" * 1_500_000]
    for _ in range(2):
        answer, said = _send(line, headers, iter(parts), encode_chunked=True)
        assert answer.status == 200 and said["bytes"] == sum(map(len, parts))
        assert said["sha256"] == hashlib.sha256(b"".join(parts)).hexdigest()


def test_chunks_that_make_no_sense_are_refused(phone):
    _, line, headers, _ = phone
    line.putrequest("POST", "/api/phone/check")
    for name, value in {**headers, "Transfer-Encoding": "chunked"}.items():
        line.putheader(name, value)
    line.endheaders()
    line.send(b"-5\r\nhello\r\n0\r\n\r\n")
    answer = line.getresponse()
    assert answer.status == 400 and answer.getheader("Connection") == "close"


def test_only_for_who_may_add(phone):
    app, line, headers, _ = phone
    assert _send(line, HEADERS, b"x")[0].status == 401
    assert _send(line, {**headers, "Authorization": "Bearer nobody"}, b"x")[0].status == 401
    assert _send(line, {"Authorization": headers["Authorization"]}, b"x")[0].status == 403
    app.added.logins = set()
    assert _send(line, headers, b"x")[0].status == 404


def test_the_token_opens_nothing_else(phone):
    _, line, headers, _ = phone
    assert _send(line, headers, None, "/api/library", "GET")[0].status == 401
    assert _send(line, headers, b"{}", "/api/add")[0].status == 401


def test_a_phone_asking_about_carrying_on_is_told_no(phone):
    _, line, headers, _ = phone
    assert _send(line, headers, None, method="OPTIONS")[0].status == 501
