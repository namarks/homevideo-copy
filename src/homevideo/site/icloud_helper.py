"""Talks to iCloud for homevideo.site.icloud. Not part of the site's own code: it runs as
its own program, in the Python that has icloudpd's library (``serve --icloud-python``), and
imports nothing of ours. One JSON object a line in, one a line out.

It knows two jobs, and nothing that writes to or deletes from anyone's iCloud:

``{"do": "signin", "folder", "apple_id", "a"}``: sign in, once. Apple's sign-in (SRP) never
needs the password itself, only two proofs made with it. The person's own browser makes
those (static/icloud.js), so the password is never sent here, or to Apple.

    -> {"challenge": {"salt", "b", "iterations", "protocol"}}   <- {"m1", "m2"}
    -> {"again": true}  (Apple wants another first number)      <- {"a"}
    -> {"need": "code", "phones": [{"id", "number"}]}           <- {"code"} | {"text": phone id}
                                                                   | {"code", "phone": phone id}
    -> {"need": "approve"}  (Advanced Data Protection: a question on the person's devices)
    -> {"done": true, "photos": how many}
    -> {"failed": wrong | locked | key | plain | protected | code | away | apple}

``{"do": "photos", "folder", "apple_id"}``: every photo of the library, one at a time.

    -> {"photos": how many}
    -> {"photo": {"id", "name", "taken" (seconds), "size", "motion" (its size) | null}
                 | {"id", "odd": true}}  (iCloud says too little of it to fetch it)
         <- {"get": "photo" | "motion", "to": path} -> {"got": {"size", "head", "pieces"}}
                                                       | {"lost": why}
         <- {"next": true}
    -> {"end": true} | {"failed": expired | away | apple}

``{"do": "out", "folder", "apple_id"}``: tell Apple that this sign-in is over.

    -> {"done": true | false}

What it is given is never printed, logged or put in a message: only the words above.
"""

import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import sys
import time
import uuid

PIECE = 8 * 1024 ** 2  # homevideo.site.added's
HEAD = 1024 ** 2
TRIES = 3
SITE = os.getppid()


class Failed(Exception):
    """Ends the job with one of the words above."""


def say(**what) -> None:
    sys.stdout.write(json.dumps(what) + "\n")
    sys.stdout.flush()


def hear() -> dict:
    line = sys.stdin.readline()
    if not line:  # (the site stopped, or the person went away)
        raise SystemExit(0)
    return json.loads(line)


def text(data: bytes) -> str:
    return base64.b64encode(data).decode()


class Seen:
    """What Apple last answered: its status and its error codes, nothing else."""

    def __init__(self):
        self.status, self.codes = 0, set()

    def __call__(self, response, *_args, **_more):
        self.status, self.codes = response.status_code, set()
        with contextlib.suppress(ValueError, AttributeError, TypeError):
            said = response.json()
            for name in ("serviceErrors", "service_errors"):
                self.codes |= {str(e.get("code")) for e in said.get(name) or []}
        return response


def service_class():
    from pyicloud_ipd.base import (PyiCloudService, _init_refused_once,
                                   origin_referer_headers)

    class Service(PyiCloudService):
        """icloudpd's sign-in, with the part that needs the password done elsewhere."""

        a = None  # the browser's first number
        seen = None

        def _authenticate_srp(self, password):
            if self.a is None:  # (a daily run: nobody is here to sign in)
                raise Failed("expired")
            self.session.hooks["response"].append(self.seen)
            for attempt in range(2):
                # (Anew each time: Apple wants to see again what its refusal came with.)
                headers = self._get_auth_headers(origin_referer_headers(self.AUTH_ROOT_ENDPOINT))
                response = self.session.post(
                    f"{self.AUTH_ENDPOINT}/signin/init", headers=headers,
                    data=json.dumps({"a": self.a, "accountName": self.apple_id,
                                     "protocols": ["s2k", "s2k_fo"]}))
                if attempt or not _init_refused_once(response):
                    break
                say(again=True)
                self.a = str(hear()["a"])
            if not response.ok:
                raise Failed(refusal(self.seen))
            body = response.json()
            say(challenge={"salt": body["salt"], "b": body["b"], "iterations": body["iteration"],
                           "protocol": body["protocol"]})
            proof = hear()
            try:
                response = self.session.post(
                    f"{self.AUTH_ENDPOINT}/signin/complete", params={"isRememberMeEnabled": "true"},
                    headers=headers,
                    data=json.dumps({"accountName": self.apple_id, "c": body["c"], "m1": str(proof["m1"]),
                                     "m2": str(proof["m2"]), "rememberMe": True, "trustTokens": []}))
            except Exception:
                if self.seen.status >= 400:  # (the library says a refusal in several ways)
                    raise Failed(refusal(self.seen)) from None
                raise
            if response.status_code == 412:  # (an account with no second step)
                raise Failed("plain")
            if response.status_code != 409 and not response.ok:
                raise Failed(refusal(self.seen))

        def _validate_token(self):
            try:
                return super()._validate_token()
            except Exception as exc:
                # Anything but a clear "sign in again" is Apple having a bad day: nobody
                # is told that their sign-in ran out because of that.
                if str(getattr(exc, "code", "")) in ("401", "403", "421", "450"):
                    raise Failed("expired") from None
                if "Connection" in type(exc).__name__ or "Unavailable" in type(exc).__name__:
                    raise
                raise Failed("apple") from None

    return Service


def refusal(seen: Seen) -> str:
    if seen.codes & {"-20209", "-20283"}:
        return "locked"
    if seen.codes & {"-20101"} or seen.status in (401, 403):
        return "wrong"
    return "apple"


def make(ask: dict, a: str | None = None):
    Service = service_class()

    class This(Service):
        pass

    This.a, This.seen = a, Seen()
    # (Never used and never sent: `_authenticate_srp` above doesn't look at it.)
    return This("com", ask["apple_id"], lambda: "no password is ever here",
                cookie_directory=ask["folder"])


def sign_in(ask: dict) -> None:
    api = make(ask, str(ask["a"]))
    if api.requires_2fa:
        phones = [{"id": p.id, "number": p.obfuscated_number} for p in api.get_trusted_phone_numbers()]
        if not phones and api.get_security_key_challenge():
            raise Failed("key")
        api.trigger_push_notification()  # (whether or not it worked: a code can come another way)
        say(need="code", phones=phones)
        for _ in range(12):
            answer = hear()
            known = {p["id"] for p in phones}
            if "text" in answer:
                sent = answer["text"] in known and api.send_2fa_code_sms(answer["text"])
                say(need="code", phones=phones, texted=bool(sent))
                continue
            code = str(answer.get("code", ""))
            if re.fullmatch(r"[0-9]{6}", code):
                right = api.validate_2fa_code_sms(answer["phone"], code) if answer.get("phone") in known \
                    else api.validate_2fa_code(code)
                if right:
                    break
            say(need="code", phones=phones, wrong=True)
        else:
            raise Failed("code")
    elif api.requires_2sa or api.data.get("dsInfo", {}).get("hsaVersion", 0) < 2:
        raise Failed("plain")
    say(done=True, photos=count(api, asking=True))


def protected(exc: Exception) -> bool:
    return "ACCESS_DENIED" in f"{getattr(exc, 'code', '')} {exc}"


def count(api, asking: bool = False) -> int:
    """How many photos there are: also whether they can be read at all."""
    from pyicloud_ipd.exceptions import PyiCloudFailedLoginException
    try:
        api.photos.ensure_indexing_checked()
        return len(api.photos.all)
    except Exception as exc:
        if not protected(exc):
            raise
    # Advanced Data Protection: Apple asks on the person's own device, once.
    if asking:
        say(need="approve")
    try:
        if not asking and not allowed(api):  # (nobody is there to be asked)
            raise Failed("protected")
        api.request_pcs_consent("photos", timeout_seconds=120)
        api._photos = None
        api.photos.ensure_indexing_checked()
        return len(api.photos.all)
    except PyiCloudFailedLoginException:
        raise Failed("protected") from None
    except Exception as exc:
        if protected(exc):
            raise Failed("protected") from None
        raise


def allowed(api) -> bool:
    """Whether the person's device said yes before, asked without putting the question there."""
    said = api.session.post(f"{api.SETUP_ENDPOINT}/requestWebAccessState", params=dict(api.params),
                            data=json.dumps({"workflowUuid": str(uuid.uuid4()).upper()}),
                            headers={"Content-Type": "text/plain;charset=UTF-8"}).json()
    return bool(said.get("isWebAccessAllowed") and said.get("isDeviceConsentedForPCS"))


def fetch(api, photo, version, to: str) -> dict:
    """One file, whole, onto the disk: its size and the sums of its pieces as they came."""
    why = "away"
    for attempt in range(TRIES):
        if attempt:
            time.sleep(5 * attempt)
        try:
            pieces, piece, size, inside = [], hashlib.sha256(), 0, 0
            head, first = hashlib.sha256(), HEAD
            with contextlib.closing(photo.download(api.session, version.url)) as response, \
                    open(to, "wb") as out:
                for data in response.iter_content(1024 ** 2):
                    if os.getppid() != SITE:  # (the site was restarted: its next one asks again)
                        raise SystemExit(0)
                    size += len(data)
                    if size > version.size:
                        break
                    out.write(data)
                    head.update(data[:first])
                    first -= min(first, len(data))
                    while data:
                        part = data[:PIECE - inside]
                        piece.update(part)
                        inside += len(part)
                        data = data[len(part):]
                        if inside == PIECE:
                            pieces.append([inside, piece.hexdigest()])
                            piece, inside = hashlib.sha256(), 0
            if inside:
                pieces.append([inside, piece.hexdigest()])
            if size == version.size:
                with contextlib.suppress(OSError):  # (like the family's other files; the sign-in isn't)
                    os.chmod(to, 0o644)
                return {"got": {"size": size, "head": head.hexdigest(), "pieces": pieces}}
            why = "size"
        except OSError as exc:
            if exc.errno is not None:  # (this computer's disk, not the network)
                return {"lost": "disk"}
            why = "away"
        except Exception:  # (Apple said no: the address of a file is good for an hour or so)
            why = "away"
    return {"lost": why}


def photos(ask: dict) -> None:
    from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize
    api = make(ask)
    if api.requires_2sa:
        raise Failed("expired")
    say(photos=count(api))
    for photo in api.photos.all:
        try:
            versions = photo.versions
            parts = {"photo": versions[AssetVersionSize.ORIGINAL],
                     "motion": versions.get(LivePhotoVersionSize.ORIGINAL)}
            said = {"id": photo.id, "name": name_of(photo), "size": int(parts["photo"].size),
                    "taken": photo.asset_date.timestamp() if photo.has_asset_date else None,
                    "motion": int(parts["motion"].size) if parts["motion"] else None}
        except Exception:  # (one odd photo is no reason to leave out all that come after it)
            parts, said = {}, {"id": photo.id, "odd": True}
        say(photo=said)
        while "get" in (answer := hear()):
            say(**fetch(api, photo, parts[answer["get"]], answer["to"]))
    say(end=True)


def name_of(photo) -> str:
    try:
        return photo.filename
    except Exception:  # (a name that can't be read)
        return f"Photo {hashlib.sha256(photo.id.encode()).hexdigest()[:8]}.{photo.item_type_extension}"


def out(ask: dict) -> None:
    """The way icloud.com's own "Sign Out" does it: this sign-in only, and not trusted any more."""
    api = make(ask)
    response = api.session.post(f"{api.SETUP_ENDPOINT}/logout", params=dict(api.params),
                                data=json.dumps({"trustBrowser": False, "allBrowsers": False}),
                                headers={"Content-Type": "text/plain;charset=UTF-8"})
    say(done=bool(response.json().get("success")))


def main() -> None:
    os.umask(0o077)  # (the library writes the sign-in with the usual rights: ours alone)
    logging.disable(logging.CRITICAL)
    ask = hear()
    try:
        {"signin": sign_in, "photos": photos, "out": out}[ask["do"]](ask)
    except Failed as exc:
        say(failed=str(exc))
    except Exception as exc:
        kind = type(exc).__name__
        say(failed="away" if "Connection" in kind or "Unavailable" in kind or "Timeout" in kind else "apple")


if __name__ == "__main__":
    main()
