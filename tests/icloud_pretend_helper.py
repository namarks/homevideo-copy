"""Stands in for site/icloud_helper.py in test_site_icloud.py: the same words, no Apple. What
it is to say is in ``pretend.json`` beside the folder that the sign-ins are kept in."""

import hashlib
import json
import sys
import time
from pathlib import Path


def say(**what):
    print(json.dumps(what), flush=True)


def hear():
    line = sys.stdin.readline()
    if not line:
        raise SystemExit
    with open(root / "heard", "a") as f:
        f.write(line)
    return json.loads(line)


root = Path(sys.argv[0]).parent
ask = hear()
plan = json.loads((root / "pretend.json").read_text())
folder = Path(ask["folder"])
if ask["do"] == "signin":
    (folder / "session").write_text("signed in")
    if plan.get("again"):
        say(again=True)
        hear()
    say(challenge={"salt": "AAAA", "b": "AAAB", "iterations": 1000, "protocol": "s2k"})
    hear()
    if plan.get("refuse"):
        say(failed=plan["refuse"])
        raise SystemExit
    say(need="code", phones=[{"id": 3, "number": "***12"}])
    while hear().get("code") != "123456":
        say(need="code", phones=[], wrong=True)
    say(done=True, photos=len(plan["photos"]))
elif ask["do"] == "out":
    say(done=plan.get("out", True))
elif not (folder / "session").exists():
    say(failed="expired")
elif plan.get("failed"):
    say(failed=plan["failed"])
else:
    say(photos=len(plan["photos"]))
    for photo in plan["photos"]:
        if photo.get("odd"):
            say(photo=photo)
            hear()
            continue
        parts = {"photo": (root / photo["file"]).read_bytes(),
                 "motion": photo.get("half") and (root / photo["half"]).read_bytes()}
        say(photo={"id": photo["id"], "name": photo["name"], "taken": 1546300800, "size": len(parts["photo"]),
                   "motion": parts["motion"] and len(parts["motion"])})
        while "get" in (answer := hear()):
            if photo.get("slow"):
                time.sleep(photo["slow"])
            if photo.get("lost"):
                say(lost="away")
                continue
            data = parts[answer["get"]]
            Path(answer["to"]).write_bytes(b"x" * len(data) if photo.get("damaged") == answer["get"] else data)
            say(got={"size": len(data), "head": hashlib.sha256(data[:1 << 20]).hexdigest(),
                     "pieces": [[len(data), hashlib.sha256(data).hexdigest()]]})
    say(end=True)
