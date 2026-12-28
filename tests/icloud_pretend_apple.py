"""Runs site/icloud_helper.py with the real library but a pretend Apple: every request it
would send is answered here, and nothing leaves the computer. Started by
test_site_icloud_helper.py as ``python -I icloud_pretend_apple.py <what kind of account>``."""

import base64
import hashlib
import json
import re
import runpy
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
import srp._pysrp as srp

KIND = sys.argv[1]
NAME, PASSWORD, CODE = "walt@example.com", "correct horse", "123456"
SALT, ROUNDS = b"\0" + b"saltsaltsalt", 1200  # (a salt that begins with a zero: #1583)
HERE = Path(sys.argv[2])  # what it was asked, one line each

srp.rfc5054_enable()
srp.no_username_in_x()
N, G = srp.get_ng(srp.NG_2048, None, None)
_key = hashlib.pbkdf2_hmac("sha256", hashlib.sha256(PASSWORD.encode()).digest(), SALT, ROUNDS, 32)
KNOWN = srp.long_to_bytes(pow(G, srp.gen_x(hashlib.sha256, SALT, NAME, _key), N))
FILES = {"p1": b"a picture" * 40, "m1": b"its moving half" * 40, "p2": b"v" * (9 * 1024 ** 2)}
now = {"check": None, "trusted": "--trusted" in sys.argv, "allowed": KIND != "protected", "asked": 0,
       "refused": KIND != "again"}


def account(trusted):
    return {"dsInfo": {"dsid": "1", "hsaVersion": 1 if KIND == "plain" else 2, "hasICloudQualifyingDevice": True},
            "hsaTrustedBrowser": trusted, "hsaChallengeRequired": not trusted,
            "webservices": {"ckdatabasews": {"url": "https://ck.icloud.com", "status": "active"}}}


def res(name, kind):
    return {"value": {"size": len(FILES[name]) + (name == "p2" and KIND == "short"), "fileChecksum": name,
                      "downloadURL": f"https://cvws.icloud-content.com/{name}"}}, {"value": kind}


def asset(n, name, *parts):
    fields = {"filenameEnc": {"type": "ENCRYPTED_BYTES", "value": base64.b64encode(name.encode()).decode()},
              "itemType": {"value": parts[0][2]}}
    for prefix, file, kind in parts:
        fields[f"{prefix}Res"], fields[f"{prefix}FileType"] = res(file, kind)
    return [{"recordType": "CPLMaster", "recordName": f"M{n}", "fields": fields},
            {"recordType": "CPLAsset", "recordName": f"A{n}", "fields": {
                "masterRef": {"value": {"recordName": f"M{n}"}}, "assetDate": {"value": 1546300800000 + n}}}]


ODD = asset(8, "x.jpg", ("resOriginal", "p1", "public.jpeg")) + asset(9, "y.jpg", ("resOriginal", "p1", "public.jpeg"))
del ODD[0]["fields"]["resOriginalRes"]["value"]["downloadURL"]
ODD[2]["fields"]["filenameEnc"]["value"] = base64.b64encode(b"caf\xe9.jpg").decode()
LIBRARY = (ODD if KIND == "odd" else []) + asset(1, "IMG_1.HEIC", ("resOriginal", "p1", "public.heic"),
                ("resOriginalVidCompl", "m1", "com.apple.quicktime-movie")) \
    + asset(2, "IMG_2.MOV", ("resOriginal", "p2", "com.apple.quicktime-movie"))


def apple(method, url, headers, body):
    """(status, JSON, headers) or bytes."""
    path = url.path
    said = json.loads(body) if body and body not in (b"null", "null") else {}
    if path.endswith("/signin/init"):
        if not now["refused"]:
            now["refused"] = True
            return 400, {"serviceErrors": [{"code": "-900007"}]}, {"scnt": "from the refusal"}
        assert KIND != "again" or headers.get("scnt") == "from the refusal"
        now["check"] = srp.Verifier(said["accountName"], SALT, KNOWN, base64.b64decode(said["a"]),
                                    hash_alg=srp.SHA256, ng_type=srp.NG_2048)
        return 200, {"salt": base64.b64encode(SALT).decode(), "c": "c", "iteration": ROUNDS, "protocol": "s2k",
                     "b": base64.b64encode(now["check"].get_challenge()[1]).decode()}, {}
    if path.endswith("/signin/complete"):
        proof = now["check"].verify_session(base64.b64decode(said["m1"]))
        if KIND == "locked":
            return 403, {"serviceErrors": [{"code": "-20209"}], "hasError": True}, {}
        if not proof or base64.b64encode(proof).decode() != said["m2"]:
            return 401, {"serviceErrors": [{"code": "-20101"}], "hasError": True}, {"X-Apple-I-Rscd": "401"}
        return 409, {}, {"X-Apple-Session-Token": "tok", "X-Apple-ID-Session-Id": "sid", "scnt": "scnt"}
    if path.endswith("/accountLogin"):
        return 200, account(now["trusted"]), {}
    if path.endswith("/validate"):
        if KIND == "expired":
            return 421, {"error": 1, "reason": "Missing X-APPLE-WEBAUTH-TOKEN cookie"}, {}
        return (500, {"error": 1, "reason": "busy"}, {}) if KIND == "busy" else (200, account(True), {})
    if path.endswith("/verify/trusteddevice/securitycode"):
        if method == "PUT":
            return 202, {}, {}
        good = said["securityCode"]["code"] == CODE
        return (204, {}, {}) if good else (400, {"service_errors": [{"code": "-21669", "message": "wrong"}], "hasError": True}, {})
    if path.endswith("/2sv/trust"):
        now["trusted"] = True
        return 204, {}, {"X-Apple-TwoSV-Trust-Token": "trust"}
    if path.endswith("/logout"):
        return 200, {"success": True}, {}
    if path.endswith("/requestWebAccessState"):
        now["asked"] += 1
        return 200, {"isWebAccessAllowed": KIND != "off", "isDeviceConsentedForPCS": now["asked"] > 1 and KIND == "protected"
                     and "photos" not in sys.argv}, {}
    if path.endswith(("/enableDeviceConsentForPCS", "/generateSessionIdToken")):
        return 200, {}, {}
    if path.endswith("/requestPCS"):
        now["allowed"] = True
        return 200, {"status": "success"}, {}
    if url.netloc == "ck.icloud.com":
        if not now["allowed"]:
            return 200, {"serverErrorCode": "ACCESS_DENIED", "reason": "private db access disabled for this account"}, {}
        if "batch" in path:
            return 200, {"batch": [{"records": [{"fields": {"itemCount": {"value": 2}}}]}]}, {}
        if "CheckIndexingState" in str(body):
            return 200, {"records": [{"fields": {"state": {"value": "FINISHED"}}}]}, {}
        start = next((f["fieldValue"]["value"] for f in said["query"]["filterBy"] if f["fieldName"] == "startRank"), 0)
        return 200, {"records": LIBRARY if not start else []}, {}
    if url.netloc == "cvws.icloud-content.com":
        return FILES[path[1:]]
    if path.endswith("/appleauth/auth"):
        if KIND == "key" and "json" in headers.get("Accept", ""):
            return 200, {"fsaChallenge": {"challenge": "x", "keyHandles": ["y"], "rpId": "apple.com"}}, {}
        numbers = [] if KIND == "key" else [{"id": 3, "obfuscatedNumber": "(•••) •••-••12"}]
        return ('<script type="application/json" class="boot_args">' + json.dumps(
            {"direct": {"twoSV": {"phoneNumberVerification": {"trustedPhoneNumbers": numbers}}}}) + "</script>").encode()
    if path.endswith("/verify/phone"):
        return 200, {}, {}
    if path.endswith("/verify/phone/securitycode"):
        return 200, {"securityCode": {"valid": said["securityCode"]["code"] == CODE}}, {}
    raise AssertionError(f"nobody expected {method} {url.geturl()}")


def send(self, request, **_more):
    url = urlsplit(request.url)
    with open(HERE, "a", encoding="utf-8") as f:
        f.write(json.dumps([request.method, f"{url.netloc}{url.path}", str(request.body)]) + "\n")
    out = requests.Response()
    out.url, out.request = request.url, request
    said = apple(request.method, url, request.headers, request.body)
    if isinstance(said, bytes):
        out.status_code, out._content = 200, said
        out.headers["Content-Type"] = "text/html"
    else:
        out.status_code, out._content = said[0], json.dumps(said[1]).encode()
        out.headers.update({"Content-Type": "application/json", **said[2]})
    out._content_consumed = True
    return out


time.sleep = lambda secs: None
requests.adapters.HTTPAdapter.send = send
assert re.search(r"icloud_helper\.py$", sys.argv[3])
runpy.run_path(sys.argv[3], run_name="__main__")
