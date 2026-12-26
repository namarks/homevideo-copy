"""Describing the moments of a video: what is cut, sent, kept and written out. (No real Claude.)"""

import json

import cv2
import numpy as np
import pytest

from homevideo import describe as d
from homevideo.site.words import rows_of


def _video(path, seconds=20, fps=10):
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (160, 120))
    for i in range(seconds * fps):
        out.write(np.full((120, 160, 3), i * 255 // (seconds * fps), np.uint8))
    out.release()
    return path


def _answer(numbers, text="A child runs over a lawn."):
    return json.dumps({"moments": [{"n": n, "text": text, "actions": ["running"], "words": ["chasing", "lawn", "tag"],
                                    "occasion": "", "sure": "high"} for n in numbers]})


def _asked(line):
    """The moments a question is about."""
    content = json.loads(line)["message"]["content"]
    return [int(c["text"].split()[1][:-1]) for c in content if c["type"] == "text" and c["text"].startswith("Moment")]


@pytest.fixture
def work(tmp_path):
    videos = [d.Video("scene:t:1", _video(tmp_path / "Gilbert 1994.mp4"), [0.0, 5.0], [5.0, 15.0]),
              d.Video("scene:t:2", _video(tmp_path / "two.mp4", 4), [0.0], [4.0])]
    report = d.make_pictures(tmp_path / "w", videos, log=lambda m: None)
    assert report == {"made": 2, "unchanged": 0, "moments": 3, "failed": 0}
    return tmp_path / "w", videos


def _asker(work, ask, **kw):
    slept = []
    def answer(line):
        return ask(line), {"model": "made-up", "tokens_in": 10}
    a = d.Asker(work, answer, log=lambda m: None, sleep=slept.append, now=lambda: 0.0, **kw)
    a.slept = slept
    return a


def test_moments_cover_every_shot():
    ms = d.moments_of([0, 3, 3.5, 100], [3, 0.5, 96.5, 0])
    assert [m["clip"] for m in ms] == [0, 1] + [2] * 8
    assert ms[0] == {"at": 0, "end": 3, "clip": 0, "times": [0.75, 2.25]} and len(ms[1]["times"]) == 1
    assert ms[-1]["end"] == 100 and all(a["end"] == b["at"] for a, b in zip(ms, ms[1:]))
    assert all(m["at"] < t < m["end"] for m in ms for t in m["times"])
    assert max(len(m["times"]) for m in d.moments_of([0], [14.9])) <= 8


def test_shots_start_where_they_do_in_the_video(tmp_path):
    """A clip whose first seconds were left out of the scene (trim) is shorter there."""
    tape = tmp_path / "out" / "13"
    tape.mkdir(parents=True)
    (tmp_path / "videos").mkdir()
    (tmp_path / "videos" / "one.mp4").write_bytes(b"x")
    (tape / "clips.json").write_text(json.dumps({
        "source": {"file": "13.mov"}, "scenes_dir": str(tmp_path / "videos"),
        "clips": [{"start": 0, "end": 10, "duration": 10, "keep": {"from": 5}},
                  {"start": 10, "end": 20, "duration": 10}],
        "events": [{"event": 1, "first_clip": 1, "last_clip": 2, "title": "Cake"}],
        "scenes": [{"scene": 1, "file": "one.mp4", "first_clip": 1, "last_clip": 2}]}))
    video, = d.tape_videos(tmp_path / "out", {"scene:13:1", "scene:13:9"})
    assert (video.offsets, video.durations) == ([0, 5], [5, 10])
    assert d.tape_videos(tmp_path / "out", {"scene:13:9"}) == []


def test_sheets_show_the_right_frames(work):
    folder = d.sheets_dir(work[0], work[1][0].key)
    sheet = cv2.imread(str(folder / "0002.jpg"))
    m = json.loads((folder / "moments.json").read_text())["moments"][1]
    assert m["at"] == 5.0 and sheet.shape == (3 * 360, 3 * 480, 3)
    for k, t in enumerate(m["times"][:6]):
        assert abs(int(sheet[k // 3 * 360 + 180, k % 3 * 480 + 240, 0]) - t / 20 * 255) < 8


def test_pictures_are_made_again_only_when_the_video_changed(work, tmp_path):
    w, videos = work
    assert d.make_pictures(w, videos, log=lambda m: None)["unchanged"] == 2
    _asker(w, lambda line: _answer(_asked(line))).run({"scene:t:2"})
    videos[1].offsets, videos[1].durations = [0.0], [3.9]
    assert d.make_pictures(w, videos, log=lambda m: None)["made"] == 0  # (the same start)
    videos[1].offsets, videos[1].durations = [0.5], [3.5]
    assert d.make_pictures(w, videos, log=lambda m: None)["made"] == 1
    _video(videos[1].path, 6)
    assert d.make_pictures(w, videos, log=lambda m: None)["made"] == 1
    d.write_words(w, w / "seen.jsonl")  # what was said of the old one goes
    assert json.loads((w / "seen.jsonl").read_text()) == {"item": "scene:t:2", "kind": "seen", "segments": []}
    again = _asker(w, lambda line: _answer(_asked(line)))
    again.run({"scene:t:2"})
    assert again.described == 1  # the old answer was about another video


def test_only_the_listed_videos_go_out_and_nothing_personal_with_them(work):
    w, _ = work
    sent = []
    a = _asker(w, lambda line: sent.append(line) or _answer(_asked(line)))
    a.run({"scene:t:1"})
    assert len(sent) == 1 and _asked(sent[0]) == [1, 2]
    assert "Gilbert" not in sent[0] and "1994" not in sent[0] and "scene:" not in sent[0]
    a.run({"scene:t:1"})
    kept = d._read(d.seen_path(w, d.key_of("scene:t:1")))
    first = kept["moments"]["1"]
    assert (first["model"], first["prompt"], first["actions"], first["sure"]) == ("made-up", d.PROMPT_VERSION, ["running"], "high")
    notes = [json.loads(x) for x in (w / "questions.jsonl").read_text().splitlines()]
    assert len(notes) == 1 and notes[0]["moments"] == [1, 2] and notes[0]["tokens_in"] == 10
    assert len(sent) == 1  # done: not asked again


def test_words_file_goes_into_the_site(work, tmp_path):
    w, _ = work
    _asker(w, lambda line: _answer(_asked(line))).run({"scene:t:1", "scene:t:2"})
    assert d.write_words(w, tmp_path / "seen.jsonl") == {"items": 2, "segments": 3}
    records = [json.loads(x) for x in (tmp_path / "seen.jsonl").read_text().splitlines()]
    item, kind, rows = rows_of(next(r for r in records if r["item"] == "scene:t:1"))
    assert kind == "seen" and rows == [(0.0, "A child runs over a lawn. (running, chasing, tag)"),
                                       (5.0, "A child runs over a lawn. (running, chasing, tag)")]


def test_no_guess_at_who_is_related_reaches_the_search():
    seen = {"item": "scene:t:1", "moments": {"1": {"at": 0, "end": 9, "text": "An older woman points.", "words": [
        "grandma", "Grandpa pointing", "moms", "person", "family dinner"], "place": "garden"}}}
    assert d.words_record(seen)["segments"][0]["text"] == "An older woman points. (person, family dinner, garden)"


def test_it_waits_its_turn_and_rests_at_a_limit(work):
    answers = iter([d.Limited("You've hit your limit"), None, None])

    def ask(line):
        if isinstance(x := next(answers), Exception):
            raise x
        return _answer(_asked(line))
    a = _asker(work[0], ask, per_hour=60)
    a.run({"scene:t:1", "scene:t:2"})
    assert a.described == 3 and a.slept == [d.REST, 60, 60]


def test_one_picture_it_will_not_describe_costs_only_itself(work):
    def ask(line):
        return "I can't help with that." if 2 in _asked(line) else _answer(_asked(line))
    a = _asker(work[0], ask)
    a.run({"scene:t:1"})
    assert (a.described, a.failed) == (1, 1)
    a.run({"scene:t:1"})
    assert (a.described, a.failed) == (1, 1)
    b = _asker(work[0], lambda line: _answer(_asked(line)))
    b.run({"scene:t:1"}, again=True)
    assert (b.described, b.failed) == (1, 0)


def test_limit_and_sign_in_stop_it(work):
    a = _asker(work[0], lambda line: _answer(_asked(line)))
    a.run({"scene:t:1"}, limit=1)
    assert a.described == 1

    def out(line):
        raise d.SignedOut("please run /login")
    with pytest.raises(d.SignedOut):
        _asker(work[0], out).run({"scene:t:1"})


def test_reading_what_claude_prints():
    def out(**result):
        return "\n".join(["not json", json.dumps({"type": "system"}), json.dumps({"type": "result", **result})])
    text, took = d.read_answer(out(is_error=False, result="hello", usage={"input_tokens": 3, "cache_read_input_tokens": 4}))
    assert text == "hello" and took["tokens_in"] == 7
    for text, kind in (("Authentication error · not signed in", d.SignedOut), ("Please run /login", d.SignedOut),
                       ("You've hit your limit · resets 3pm", d.Limited), ("API Error: 529 Overloaded", d.Limited),
                       ("Something else", d.BadAnswer)):
        with pytest.raises(kind):
            d.read_answer(out(is_error=True, result=text))
    with pytest.raises(d.BadAnswer):
        d.read_answer("")
    with pytest.raises(d.BadAnswer):
        d.parse_answer(_answer([1, 2]), [1, 2, 3])
    assert set(d.parse_answer(f"```json\n{_answer([1])}\n```", [1])) == {1}


def test_an_api_key_is_not_used(tmp_path, monkeypatch):
    fake = tmp_path / "claude"
    fake.write_text('#!/bin/sh\ncat > /dev/null\nprintf \'{"type":"result","is_error":false,"result":"key=%s"}\\n\' '
                    '"$ANTHROPIC_API_KEY"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up")
    assert d.ask_claude("{}\n", cli=str(fake))[0] == "key="
    with pytest.raises(d.SignedOut):
        d.ask_claude("{}\n", cli=str(tmp_path / "missing"))


def test_items_file(tmp_path):
    f = tmp_path / "items"
    f.write_text("# the first ones\nscene:03:4\n\nscene:VHS 1:2\n")
    assert d.read_items(f) == {"scene:03:4", "scene:VHS 1:2"}
    f.write_text("photo:3\n")
    with pytest.raises(ValueError):
        d.read_items(f)
