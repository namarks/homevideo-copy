import csv
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from homevideo.cli import main
from homevideo.people import people_by_clip
from homevideo.tagging import clip_tags

ASSETS = [
    {"originalPath": "/mnt/tape-keyframes/03/keyframes/03_clip001_1.jpg",
     "people": [{"id": "p1", "name": "Dana"}, {"id": "p9", "name": ""}]},
    {"originalPath": "/mnt/tape-keyframes/03/keyframes/03_clip001_2.jpg",
     "people": [{"id": "p2", "name": "Sam"}, {"id": "p1", "name": "Dana"}]},
    {"originalPath": "/mnt/tape-keyframes/03/keyframes/03_clip002_1.jpg", "people": []},
    {"originalPath": "/mnt/tape-keyframes/VHS 1/keyframes/VHS 1_clip010_1.jpg",
     "people": [{"id": "p9", "name": ""}]},
    {"originalPath": "/mnt/tape-keyframes/03/sheets/03_sheet01.jpg",
     "people": [{"id": "p1", "name": "Dana"}]},
]


def test_people_are_grouped_by_tape_and_clip():
    found, stills = people_by_clip(ASSETS)
    assert stills == 4  # the contact sheet is not a still
    assert found[("03", 1)] == {"names": {"Dana", "Sam"}, "unnamed": {"p9"}}
    assert found[("03", 2)] == {"names": set(), "unnamed": set()}
    assert found[("VHS 1", 10)] == {"names": set(), "unnamed": {"p9"}}


@pytest.fixture
def immich():
    seen = {"keys": [], "bodies": []}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, payload, code=200):
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            seen["keys"].append(self.headers.get("x-api-key"))
            if self.headers.get("x-api-key") != "secret-key":
                return self._send({"message": "no"}, 401)
            self._send([{"id": "lib-1", "name": "Tape keyframes"}])

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen["bodies"].append(body)
            first = body["page"] == 1
            self._send({"assets": {"items": ASSETS[:3] if first else ASSETS[3:],
                                   "nextPage": "2" if first else None}})

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()


def test_people_command_writes_names_and_never_prints_the_key(immich, tmp_path, capsys):
    url, seen = immich
    out = tmp_path / "out"
    (out / "03").mkdir(parents=True)
    clips = [{"index": i, "start": float(i), "end": float(i + 1),
              "start_timecode": "t", "end_timecode": "t"} for i in (1, 2)]
    (out / "03" / "clips.json").write_text(json.dumps({"clips": clips}))
    key_file = tmp_path / "key"
    key_file.write_text("secret-key\n")
    assert main(["people", str(out), "--immich", url, "--key-file", str(key_file)]) == 0
    printed = capsys.readouterr().out
    assert "secret-key" not in printed and "Dana, Sam" in printed
    assert seen["bodies"][0]["libraryId"] == "lib-1" and seen["bodies"][0]["withPeople"] is True
    assert [b["page"] for b in seen["bodies"]] == [1, 2]
    saved = json.loads((out / "03" / "clips.json").read_text())["clips"]
    assert saved[0]["people"] == ["Dana", "Sam"] and saved[0]["unnamed_faces"] == 1
    assert saved[1]["people"] == [] and saved[1]["unnamed_faces"] == 0
    rows = list(csv.DictReader((out / "03" / "clips.csv").open()))
    assert rows[0]["people"] == "Dana, Sam"
    assert "People: Dana, Sam." in clip_tags(saved[0], "03.mov")["description"]

    key_file.write_text("wrong")
    assert main(["people", str(out), "--immich", url, "--key-file", str(key_file)]) == 1
    assert "401" in capsys.readouterr().out


def test_excluded_names_are_left_off_and_stay_off(immich, tmp_path, capsys):
    """A name known to be a wrong match must not come back on the next run."""
    found, _ = people_by_clip(ASSETS, {"sam"})
    assert found[("03", 1)] == {"names": {"Dana"}, "unnamed": {"p9"}}

    url, _ = immich
    out = tmp_path / "out"
    (out / "03").mkdir(parents=True)
    clips = [{"index": i, "start": float(i), "end": float(i + 1),
              "start_timecode": "t", "end_timecode": "t"} for i in (1, 2)]
    (out / "03" / "clips.json").write_text(json.dumps({"clips": clips}))
    key_file = tmp_path / "key"
    key_file.write_text("secret-key\n")
    base = ["people", str(out), "--immich", url, "--key-file", str(key_file)]

    assert main([*base, "--exclude", "Sam"]) == 0
    assert json.loads((out / "03" / "clips.json").read_text())["clips"][0]["people"] == ["Dana"]
    assert "left off on request: sam" in capsys.readouterr().out

    # The file in OUT does the same without the flag, and ignores comments.
    (out / "people-exclude.txt").write_text("# wrong matches\nDANA  # a pet, not a person\n")
    assert main(base) == 0
    assert json.loads((out / "03" / "clips.json").read_text())["clips"][0]["people"] == ["Sam"]
