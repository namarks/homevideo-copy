"""Writing down what was said in the videos (homevideo.transcribe)."""

import json
import sqlite3
import subprocess
import sys
from datetime import datetime

import pytest

from homevideo import transcribe as tr
from homevideo.site.store import Store
from homevideo.site.words import import_words, read_records
from test_site import _tape


def _seg(a, b, text, p=0.9):
    return {"offsets": {"from": a, "to": b}, "text": f" {text}",
            "tokens": [{"text": "[_BEG_]", "p": 0.1}, {"text": text, "p": p}]}


def test_keys_and_window():
    k = tr.key_of("scene:VHS 1:3")
    assert k.startswith("scene_VHS_1_3-") and k != tr.key_of("scene:VHS_1:3")
    assert tr.key_of("scene:#1:3") != tr.key_of("scene:1:3")
    w = tr.parse_window("09:00-19:00")
    assert w == (540, 1140)
    assert tr.in_window(w, datetime(2026, 12, 16, 9, 0)) and not tr.in_window(w, datetime(2026, 12, 16, 19, 0))
    night = tr.parse_window("22:00-06:00")
    assert tr.in_window(night, datetime(2026, 1, 1, 23)) and tr.in_window(night, datetime(2026, 1, 1, 5))
    assert not tr.in_window(night, datetime(2026, 1, 1, 12)) and tr.in_window(None)
    with pytest.raises(ValueError):
        tr.parse_window("9-19")


def test_segments_and_what_is_left_out():
    data = {"transcription": [
        _seg(0, 2000, "Okay everybody, gather round."),
        _seg(2500, 4000, "[Music]"),
        _seg(4000, 5000, "♪ ♪"),
        _seg(5000, 7000, "Thank you for watching!"),
        _seg(7000, 9000, "Blow out the candles", p=0.2),  # unsure
        _seg(9000, 11000, "Happy birthday Ben"),
        _seg(11000, 12000, "Happy birthday Ben."),
        _seg(12000, 13000, "Happy birthday Ben"),  # third in a row
        _seg(13000, 14000, "(laughing)"),
        _seg(14000, 15000, "It is quite windy *laughter*"),
        _seg(15000, 16000, "Music."),
        _seg(16000, 17000, "Oh."),
        _seg(17000, 18000, "What a shit day", p=0.6),  # a mishearing, likely
        _seg(18000, 19000, "Ben!"),
        _seg(19000, 20000, "Thank you."),  # over silence, mostly
        _seg(20000, 21000, "Yeah. Okay."),
        _seg(21000, 22000, "Thank you for the cake"),
    ]}
    rows = tr.segment_rows(data)
    assert rows[0] == {"at": 0.0, "end": 2.0, "text": "Okay everybody, gather round.", "p": 0.9}
    kept = tr.clean_segments(rows)
    assert [r["text"] for r in kept] == ["Okay everybody, gather round.",
                                         "Happy birthday Ben", "Happy birthday Ben.",
                                         "It is quite windy", "Ben!",
                                         "Thank you for the cake"]
    assert kept[1] == {"at": 9.0, "end": 11.0, "text": "Happy birthday Ben"}
    # A line it got stuck on, here and there through a quiet video, goes altogether.
    loop = [{"at": i, "end": i + 1, "text": "Here comes the next one", "p": 0.9}
            for i in range(0, 40, 5)]
    assert tr.clean_segments(loop + [{"at": 50, "end": 51, "text": "Hi Grandma", "p": 0.9}]) == [
        {"at": 50, "end": 51, "text": "Hi Grandma"}]
    # Nearly the same line, again and again (game music), goes too.
    drift = [{"at": i, "end": i + 1, "text": t, "p": 0.9} for i, t in enumerate(
        ["This is the best day yet."] * 5 + ["This is the best day yet!", "It is the best day yet."])]
    assert tr.clean_segments(drift) == []
    rec = tr.words_record("scene:13:1", data)
    assert rec["item"] == "scene:13:1" and rec["kind"] == "said"


def _video(path, seconds=3, sound=True):
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi",
           "-i", f"testsrc2=size=160x120:rate=10:duration={seconds}"]
    if sound:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac"]
    cmd += ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-shortest", str(path)]
    subprocess.run(cmd, check=True)


@pytest.fixture
def fake_whisper(tmp_path):
    """A whisper-cli stand-in: writes <-of>.json saying how long the wav was."""
    script = tmp_path / "whisper-cli"
    script.write_text(f"""#!{sys.executable}
import json, os, sys
a = sys.argv
wav, base = a[a.index('-f') + 1], a[a.index('-of') + 1]
assert '-ojf' in a and a[a.index('-l') + 1] == 'en'
secs = (os.path.getsize(wav) - 44) / 32000
if 'fail' in wav:
    sys.exit(3)
with open(base + '.json', 'w') as f:
    json.dump({{"result": {{"language": "en"}}, "vad": '--vad' in a, "transcription": [
        {{"offsets": {{"from": 0, "to": int(secs * 1000)}}, "text": " Happy birthday to you",
         "tokens": [{{"text": " Happy", "p": 0.95}}]}},
        {{"offsets": {{"from": 1000, "to": 2000}}, "text": " Thanks for watching!", "tokens": []}}]}}, f)
""")
    script.chmod(0o755)
    return str(script)


def test_run_lists_reads_listens_and_writes_words(tmp_path, fake_whisper, capsys):
    out, media = tmp_path / "out", tmp_path / "media"
    _tape(out, "13", [
        {"event": 1, "first_clip": 1, "last_clip": 2, "title": "Birthday cake"},
        {"event": 2, "first_clip": 3, "last_clip": 3, "title": "Blank or noise"},
    ], [
        {"scene": 1, "file": "13_scene001.mp4", "first_clip": 1, "last_clip": 2},
        {"scene": 2, "file": "13_scene002.mp4", "first_clip": 3, "last_clip": 3},
    ], media)
    _video(media / "13" / "13_scene001.mp4", 3)
    # Phone videos in faces.db: one with sound, one silent, a Live Photo motion half
    # (hidden) and a picture; plus the tape scene itself, which is no phone video.
    phones = tmp_path / "phones"
    phones.mkdir()
    _video(phones / "a.mov", 2)
    _video(phones / "quiet.mov", 2, sound=False)
    db = sqlite3.connect(tmp_path / "faces.db")
    db.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT, kind TEXT, hidden INT, taken_at TEXT)")
    db.executemany("INSERT INTO media VALUES (?, ?, ?, ?, ?)", [
        (5, str(phones / "a.mov"), "video", 0, "2020-01-01"),
        (6, str(phones / "quiet.mov"), "video", 0, "2020-01-02"),
        (7, str(phones / "live.mov"), "video", 1, "2020-01-03"),
        (8, str(phones / "p.jpg"), "image", 0, "2020-01-04"),
        (9, str(media / "13" / "13_scene001.mp4"), "video", 0, "1996-01-01"),
        (10, str(phones / "gone.mov"), "video", 0, "2020-01-05"),
    ])
    db.commit()
    db.close()

    vids = tr.all_videos(out, tmp_path / "faces.db")
    assert [v.item for v in vids] == ["scene:13:1", "photo:5", "photo:6", "photo:10"]
    assert vids[0].seconds == 20.0 and vids[0].title == "Birthday cake"
    assert [v.item for v in tr.all_videos(out, tmp_path / "faces.db", only="photo")] == [
        "photo:5", "photo:6", "photo:10"]
    # A tape left out stays out: its scenes are not taken for phone videos.
    assert [v.item for v in tr.all_videos(out, tmp_path / "faces.db", exclude=["13"])] == [
        "photo:5", "photo:6", "photo:10"]

    work = tmp_path / "work"
    args = ["run", "--out", str(out), "--faces", str(tmp_path / "faces.db"), "-w", str(work),
            "--model", str(tmp_path / "m.bin"), "--vad-model", str(tmp_path / "v.bin"),
            "--whisper-cli", fake_whisper, "--drop-audio"]
    assert tr.main(args) == 1  # gone.mov failed
    status = json.loads((work / "status.json").read_text())
    assert status["text"] == 2 and status["no_sound"] == 1 and list(status["failed"]) == ["photo:10"]
    assert not list((work / "audio").glob("*.wav"))  # wavs go once written down
    kept = json.loads((work / "text" / f"{tr.key_of('scene:13:1')}.json").read_text())
    assert kept["vad"] is True and kept["homevideo"]["item"] == "scene:13:1"
    assert 2.5 < kept["homevideo"]["seconds"] < 3.5
    assert (work / "text" / f"{tr.key_of('photo:6')}.none").is_file()
    assert not (work / "run.lock").exists()

    # Again: what failed is tried again; the rest is looked at and left alone.
    log = capsys.readouterr().out
    assert "4 videos: 4 to write down, 0 written down before" in log
    tr.main(args)
    assert "4 videos: 1 to write down, 3 written down before" in capsys.readouterr().out
    status = json.loads((work / "status.json").read_text())
    assert status["unchanged"] == 3 and status["text"] == 0 and list(status["failed"]) == ["photo:10"]

    # A scene joined again (a clip moved in) is written down afresh; a silent
    # video that gains sound gets words.
    scene_text = work / "text" / f"{tr.key_of('scene:13:1')}.json"
    _video(media / "13" / "13_scene001.mp4", 4)
    _video(phones / "quiet.mov", 2)
    tr.main(args)
    assert "the video changed since" in capsys.readouterr().out
    status = json.loads((work / "status.json").read_text())
    assert status["changed"] == 2 and status["text"] == 2 and status["unchanged"] == 1
    assert 3.5 < json.loads(scene_text.read_text())["homevideo"]["seconds"] < 4.5
    assert not (work / "text" / f"{tr.key_of('photo:6')}.none").exists()
    assert (work / "text" / f"{tr.key_of('photo:6')}.json").is_file()

    # The words file, for import-words.
    words = tmp_path / "said.jsonl"
    assert tr.main(["words", "-w", str(work), "-o", str(words)]) == 0
    recs = read_records(words)
    assert {r["item"] for r in recs} == {"scene:13:1", "photo:5", "photo:6"}
    assert all(r["segments"] == [{"at": 0.0, "end": r["segments"][0]["end"],
                                  "text": "Happy birthday to you"}] for r in recs)
    store = Store(tmp_path / "site.db")
    assert import_words(store, recs)["kept"] == 3
    assert store.item_words()["scene:13:1"][0][2] == "Happy birthday to you"
    # Items no longer in the library are left out when the library is given.
    (media / "13" / "13_scene001.mp4").unlink()
    tr.main(["words", "-w", str(work), "-o", str(words), "--faces", str(tmp_path / "faces.db"),
             "--only", "photo"])
    assert sorted(r["item"] for r in read_records(words)) == ["photo:5", "photo:6"]


def test_outside_the_window_it_waits_and_reads_nothing(tmp_path, fake_whisper):
    src = tmp_path / "a.mov"
    _video(src, 2)
    slept = []
    times = iter([datetime(2026, 1, 1, 20, 0)] * 3 + [datetime(2026, 1, 2, 9, 1)] * 50)
    run = tr.Run(tmp_path / "w", cli=fake_whisper, model=tmp_path / "m", vad_model=None,
                 window=(540, 1140), log=lambda m: None, sleep=slept.append,
                 clock=lambda: next(times))
    status = run.run([tr.Video("photo:1", src)])
    assert slept and status["text"] == 1


def test_a_run_already_going_is_not_started_twice(tmp_path, fake_whisper):
    work = tmp_path / "w"
    work.mkdir()
    (work / "run.lock").write_text("123")
    assert tr.main(["run", "--faces", str(tmp_path / "f.db"), "-w", str(work),
                    "--model", "m", "--whisper-cli", fake_whisper]) == 2


def test_a_file_ffprobe_cannot_read_is_tried_again_not_called_silent(tmp_path, fake_whisper,
                                                                     monkeypatch):
    src = tmp_path / "a.mov"
    _video(src, 2)
    real = tr.audio_tracks
    monkeypatch.setattr(tr, "audio_tracks", lambda p: (_ for _ in ()).throw(
        subprocess.CalledProcessError(1, "ffprobe")))
    run = tr.Run(tmp_path / "w", cli=fake_whisper, model=tmp_path / "m", vad_model=None,
                 log=lambda m: None)
    status = run.run([tr.Video("photo:1", src)])
    assert list(status["failed"]) == ["photo:1"] and status["no_sound"] == 0
    assert run.kept(tr.Video("photo:1", src)) is None
    monkeypatch.setattr(tr, "audio_tracks", real)
    with pytest.raises(subprocess.CalledProcessError):
        tr.audio_tracks(tmp_path / "missing.mov")
    status = tr.Run(tmp_path / "w", cli=fake_whisper, model=tmp_path / "m", vad_model=None,
                    log=lambda m: None).run([tr.Video("photo:1", src)])
    assert status["text"] == 1 and not status["failed"]


def test_a_video_without_sound_clears_words_kept_before(tmp_path):
    work = tmp_path / "w"
    (work / "text").mkdir(parents=True)
    (work / "text" / "x.none").write_text(json.dumps({"item": "scene:13:4", "why": "too short"}))
    (work / "text" / "y.part.json").write_text('{"transcription": [')  # cut short
    (work / "text" / "z.json").write_text('{"transcr')  # broken
    out = tmp_path / "said.jsonl"
    report = tr.write_words(work, out)
    assert report["no_sound"] == 1 and report["unreadable"] == 1
    assert read_records(out) == [{"item": "scene:13:4", "kind": "said", "segments": []}]
    store = Store(tmp_path / "site.db")
    store.set_item_words("scene:13:4", "said", [(1.0, "old words")])
    import_words(store, read_records(out))
    assert "scene:13:4" not in store.item_words()


def test_status_is_written_safely_from_both_threads(tmp_path):
    import threading
    run = tr.Run(tmp_path / "w", cli="x", model=tmp_path / "m", vad_model=None, log=lambda m: None)
    run.work.mkdir()

    def hammer(n):
        for i in range(200):
            run._fail(tr.Video(f"photo:{n}{i}", tmp_path), "x")
            run._save_status(last=i)
    threads = [threading.Thread(target=hammer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(json.loads((run.work / "status.json").read_text())["failed"]) == 800


def test_both_tape_tracks_are_heard(tmp_path):
    """A tape keeps left and right as two mono tracks; speech on the second
    must not be lost (ffmpeg alone takes the first)."""
    src = tmp_path / "two.mov"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10:duration=2",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2:sample_rate=48000",
                    "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-t", "2", str(src)], check=True)
    assert tr.audio_tracks(src) == 2
    wav = tmp_path / "two.wav"
    assert 1.9 < tr.extract_audio(src, wav, 2) < 2.1

    def level(path):
        r = subprocess.run(["ffmpeg", "-nostdin", "-i", str(path), "-af", "volumedetect",
                            "-f", "null", "-"], capture_output=True, text=True)
        return float(r.stderr.split("max_volume:")[1].split("dB")[0])
    assert level(wav) > -40  # the sine on track 2 is there
    tr.extract_audio(src, tmp_path / "first.wav", 1)
    assert level(tmp_path / "first.wav") < -80  # (the first track alone is silent)


def test_sound_read_before_a_rebuild_is_read_again(tmp_path, fake_whisper):
    src = tmp_path / "a.mov"
    _video(src, 2)
    work = tmp_path / "w"
    run = tr.Run(work, cli=fake_whisper, model=tmp_path / "m", vad_model=None, keep_audio=True,
                 log=lambda m: None)
    v = tr.Video("photo:1", src)
    run.audio_dir.mkdir(parents=True)
    tr.extract_audio(src, run.wav_path(v))
    run.mark_path(v).write_text(json.dumps({"file": tr.file_mark(src)}))
    _video(src, 4)  # rebuilt before it was written down
    run.run([v])
    assert 3.5 < json.loads(run.text_path(v).read_text())["homevideo"]["seconds"] < 4.5


def test_sound_already_read_is_written_down_while_the_nas_waits(tmp_path, fake_whisper):
    a, b = tmp_path / "a.mov", tmp_path / "b.mov"
    _video(a, 2)
    _video(b, 2)
    run = tr.Run(tmp_path / "w", cli=fake_whisper, model=tmp_path / "m", vad_model=None,
                 window=(540, 1140), log=lambda m: None, sleep=lambda s: run.stop.set(),
                 clock=lambda: datetime(2026, 1, 1, 23, 0))
    vb = tr.Video("photo:2", b)
    run.audio_dir.mkdir(parents=True)
    tr.extract_audio(b, run.wav_path(vb))  # read on an earlier day
    run.run([tr.Video("photo:1", a), vb])  # photo:1 needs the NAS: it is night
    assert run.text_path(vb).is_file() and run.kept(tr.Video("photo:1", a)) is None


def test_a_second_track_ffmpeg_cannot_read_falls_back_to_the_first(tmp_path, monkeypatch):
    src = tmp_path / "a.mov"
    _video(src, 2)
    real = subprocess.run

    def run(cmd, *a, **k):
        if "-filter_complex" in cmd:  # as with an iPhone's spatial-audio track
            raise subprocess.CalledProcessError(234, cmd)
        return real(cmd, *a, **k)
    monkeypatch.setattr(tr.subprocess, "run", run)
    assert 1.9 < tr.extract_audio(src, tmp_path / "a.wav", 2) < 2.1
