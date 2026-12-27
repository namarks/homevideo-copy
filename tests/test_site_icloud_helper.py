"""The program that talks to iCloud (site/icloud_helper.py), with the library it really uses
and a pretend Apple (icloud_pretend_apple.py). Runs where that library is installed:
``pip install --no-deps --require-hashes -r src/homevideo/site/icloud-requirements.txt``."""

import base64
import hashlib
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("pyicloud_ipd")
srp = pytest.importorskip("srp._pysrp")

HERE = Path(__file__).resolve().parent
HELPER = HERE.parent / "src" / "homevideo" / "site" / "icloud_helper.py"
NAME, PASSWORD = "walt@example.com", "correct horse"


class Talk:
    def __init__(self, tmp_path, kind="simple", *more):
        self.asked, self.folder = tmp_path / "asked", tmp_path / "session"
        self.run = subprocess.Popen([sys.executable, "-I", str(HERE / "icloud_pretend_apple.py"), kind,
                                     str(self.asked), str(HELPER), *more], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def __call__(self, **what):
        self.run.stdin.write(json.dumps(what) + "\n")
        self.run.stdin.flush()
        return self.hear()

    def hear(self):
        line = self.run.stdout.readline()
        assert line, self.run.stderr.read()
        return json.loads(line)

    def requests(self):
        return [json.loads(x) for x in self.asked.read_text().splitlines()]

    def end(self):
        out, err = self.run.communicate(timeout=20)
        assert self.run.returncode == 0 and not err, err
        return out


def _begin():
    srp.rfc5054_enable()
    srp.no_username_in_x()

    class Password:
        def encode(self):
            return self.key
    me = srp.User(NAME, Password(), hash_alg=srp.SHA256, ng_type=srp.NG_2048)
    return me, base64.b64encode(me.start_authentication()[1]).decode()


def _prove(me, said, password=PASSWORD):
    q = said["challenge"]
    salt = base64.b64decode(q["salt"])
    me.p.key = hashlib.pbkdf2_hmac("sha256", hashlib.sha256(password.encode()).digest(), salt, q["iterations"], 32)
    m1 = me.process_challenge(salt, base64.b64decode(q["b"]))
    return {"m1": base64.b64encode(m1).decode(), "m2": base64.b64encode(me.H_AMK).decode()}


def _to_code(talk, password=PASSWORD):
    me, a = _begin()
    said = talk(do="signin", folder=str(talk.folder), apple_id=NAME, a=a)
    if said.get("again"):
        me, a = _begin()
        said = talk(a=a)
    return talk(**_prove(me, said, password))


def test_signing_in_with_the_code_from_a_device(tmp_path):
    talk = Talk(tmp_path)
    said = _to_code(talk)
    assert said == {"need": "code", "phones": [{"id": 3, "number": "(***) ***-**12"}]}
    assert talk(code="999999")["wrong"] and talk(code="abc")["wrong"]
    assert talk(code="123456") == {"done": True, "photos": 2}
    assert talk.end() == ""
    # What is kept: two files that only this user can read, without the password.
    kept = list(talk.folder.iterdir())
    assert len(kept) == 2 and all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in kept)
    assert stat.S_IMODE(talk.folder.stat().st_mode) == 0o700
    everything = "".join(p.read_text() for p in kept) + talk.asked.read_text()
    assert "tok" in everything and PASSWORD not in everything and "no password is ever here" not in everything


def test_apple_wants_another_first_number_and_a_text(tmp_path):
    talk = Talk(tmp_path, "again")
    said = _to_code(talk)
    assert talk(text=7)["texted"] is False and talk(text=3)["texted"] is True
    assert said["need"] == "code" and talk(code="123456", phone=3) == {"done": True, "photos": 2}


@pytest.mark.parametrize("kind, why", [("simple", "wrong"), ("locked", "locked"), ("key", "key"), ("plain", "plain")])
def test_who_can_not_sign_in_is_told_why(tmp_path, kind, why):
    talk = Talk(tmp_path, kind)
    assert _to_code(talk, "wrong one" if why == "wrong" else PASSWORD) == {"failed": why}
    assert talk.end() == ""


def test_advanced_data_protection_asks_on_their_phone(tmp_path):
    talk = Talk(tmp_path, "protected")
    _to_code(talk)
    assert talk(code="123456") == {"need": "approve"}
    assert talk.hear() == {"done": True, "photos": 2}


def _signed_in(tmp_path):
    talk = Talk(tmp_path)
    _to_code(talk)
    assert talk(code="123456")["done"]
    talk.end()


def test_the_daily_copy_only_reads(tmp_path):
    _signed_in(tmp_path)
    (tmp_path / "asked").unlink()
    talk = Talk(tmp_path)
    assert talk(do="photos", folder=str(talk.folder), apple_id=NAME) == {"photos": 2}
    one = talk.hear()["photo"]
    assert (one["id"], one["name"], one["size"], one["motion"]) == ("M1", "IMG_1.HEIC", 360, 600)
    assert one["taken"] == pytest.approx(1546300800.001)
    got = talk(get="photo", to=str(tmp_path / "one"))["got"]
    assert (tmp_path / "one").read_bytes() == b"a picture" * 40
    assert got == {"size": 360, "head": hashlib.sha256(b"a picture" * 40).hexdigest(),
                   "pieces": [[360, hashlib.sha256(b"a picture" * 40).hexdigest()]]}
    assert talk(get="motion", to=str(tmp_path / "half"))["got"]["size"] == 600
    two = talk(next=True)["photo"]
    big = b"v" * (9 * 1024 ** 2)
    got = talk(get="photo", to=str(tmp_path / "two"))["got"]
    assert two["name"] == "IMG_2.MOV" and got["head"] == hashlib.sha256(big[:1 << 20]).hexdigest()
    assert got["pieces"] == [[n, hashlib.sha256(b"v" * n).hexdigest()] for n in (8 * 1024 ** 2, 1024 ** 2)]
    assert talk(get="photo", to=str(tmp_path / "nowhere" / "x")) == {"lost": "disk"}
    assert talk(next=True) == {"end": True}
    talk.end()
    # Nothing that writes: only questions and files.
    for method, where, _ in talk.requests():
        assert method == "GET" or where.endswith(("/validate", "/records/query", "/records/query/batch")), where


@pytest.mark.parametrize("kind, why", [("expired", "expired"), ("busy", "apple"), ("protected", "protected")])
def test_a_daily_copy_that_can_not_go_on(tmp_path, kind, why):
    _signed_in(tmp_path)
    (tmp_path / "asked").unlink()
    talk = Talk(tmp_path, kind, "photos")
    assert talk(do="photos", folder=str(talk.folder), apple_id=NAME) == {"failed": why}
    # (Nobody's phone is asked anything in the middle of a day.)
    assert not any(where.endswith(("enableDeviceConsentForPCS", "/signin/init")) for _, where, _ in talk.requests())


def test_a_file_that_comes_short_is_not_kept_as_whole(tmp_path):
    _signed_in(tmp_path)
    talk = Talk(tmp_path, "short")
    talk(do="photos", folder=str(talk.folder), apple_id=NAME)
    talk.hear()
    assert talk(next=True)["photo"]["name"] == "IMG_2.MOV"
    assert talk(get="photo", to=str(tmp_path / "two")) == {"lost": "size"}


def test_odd_photos_do_not_stop_the_others(tmp_path):
    _signed_in(tmp_path)
    talk = Talk(tmp_path, "odd")
    talk(do="photos", folder=str(talk.folder), apple_id=NAME)
    assert talk.hear()["photo"] == {"id": "M8", "odd": True}
    named = talk(next=True)["photo"]
    assert named["id"] == "M9" and named["name"].startswith("Photo ") and named["name"].lower().endswith((".jpg", ".jpeg"))
    assert talk(next=True)["photo"]["name"] == "IMG_1.HEIC"


def test_signing_out(tmp_path):
    _signed_in(tmp_path)
    talk = Talk(tmp_path)
    assert talk(do="out", folder=str(talk.folder), apple_id=NAME) == {"done": True}
    assert json.loads(next(b for _, w, b in talk.requests() if w.endswith("/logout"))) == \
        {"trustBrowser": False, "allBrowsers": False}
