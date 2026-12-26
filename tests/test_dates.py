"""Parsing and data flow run everywhere; only Vision integration needs macOS."""
import csv
import importlib.util
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from homevideo import dates
from homevideo.cli import main
from homevideo.dates import Reading, apply_readings, confirmed_readings, parse_date, sample_times


@pytest.mark.parametrize(('text', 'expected'), [
    ('MAY 23 1991', '1991-05-23'),
    ('JUN. 21 1991', '1991-06-21'),
    ('JUN. 21.1991', '1991-06-21'),
    ('JUL\n8 1991', '1991-07-08'),
    ('23 May, 1991', '1991-05-23'),
    ('December 31 1999', '1999-12-31'),
    ('1991-07-08', '1991-07-08'),
    ('12:03 AM\nJUL 8 1991', '1991-07-08T00:03'),
    ('JUL 8 1991 12:03:04 PM', '1991-07-08T12:03:04'),
    ('JUL 8 1991 23:59', '1991-07-08T23:59'),
    ('JUL 8 1991 25:01', '1991-07-08'),
    ('JUL 8 1991 13:01 PM', '1991-07-08'),
    ('JUL 8 1991 12:61', '1991-07-08'),
    ('FEB 29 2000', '2000-02-29'),
    ('JAN 1 1980', '1980-01-01'),
    ('DEC 31 2020', '2020-12-31'),
    ('MAY 23 1991 MAY 23 1991', '1991-05-23'),
    ('MAY 23 1991 JUN 21 1991', None),
    ('FEB 29 1991', None),
    ('APR 31 1991', None),
    ('JAN 1 1979', None),
    ('JAN 1 2021', None),
    ('JUL 8 91', None),
    ('JUL 8 199I', None),
    ('23 1991', None),
    ('08/07/1991', None),  # ambiguous numeric locale: do not guess
    ('MAYBE 23 1991', None),
    ('', None),
])
def test_parse(text, expected):
    assert parse_date(text, max_year=2020) == expected


def clip(index, start, end, **extra):
    return dict(index=index, start=start, end=end, duration=end-start,
                recorded_at=None, recorded_at_source=None, **extra)


def reading(day='1991-05-23', at=1, text='MAY 23 1991', confidence=0.9):
    return Reading(day, at, text, confidence)


def test_agreement_is_across_distinct_frames():
    assert not confirmed_readings([reading()])
    assert not confirmed_readings([reading(), reading()])
    assert not confirmed_readings([reading(), reading(at=1.1)])
    assert not confirmed_readings([reading(), reading('1991-06-21', at=2)])
    assert len(confirmed_readings([reading(), reading(at=1.5)])) == 2


def test_inheritance_order_protection_and_latest_evidence():
    clips = [clip(i, (i-1)*10, i*10) for i in range(1, 7)]
    clips[3].update(recorded_at='1989-01-01', recorded_at_source='manual', title='Keep me')
    clips[5].update(recorded_at='1990-01-01', recorded_at_source='dv-timestamp')
    protected = [dict(clips[3]), dict(clips[5])]
    evidence = {2: [reading('1991-05-23T10:00', 11), reading('1991-05-23T10:00', 12),
                    reading('1991-06-21', 15, 'JUN 21 1991'),
                    reading('1991-06-21', 16, 'JUN 21 1991')]}
    apply_readings(list(reversed(clips)), evidence)
    assert clips[0]['recorded_at'] is None
    assert clips[1]['recorded_at'] == '1991-05-23T10:00'
    assert len(clips[1]['date_readings']) == 4
    assert clips[2]['recorded_at'] == '1991-06-21'
    assert clips[2]['recorded_at_source'] == 'on-screen-inherited'
    assert clips[2]['recorded_at_seconds'] == 16
    assert clips[2]['recorded_at_confidence'] == 0.45
    assert clips[3] == protected[0]
    assert clips[4]['recorded_at'] is None  # authoritative date breaks carry-forward
    assert clips[5] == protected[1]


@pytest.mark.parametrize('source', [None, 'on-screen', 'on-screen-inherited'])
def test_rerun_clears_unconfirmed_old_ocr(source):
    clips = [clip(1, 0, 10)]
    clips[0].update(recorded_at='1991-05-23', recorded_at_source=source)
    apply_readings(clips, {1: [reading()]})
    assert clips[0]['recorded_at'] is None
    assert clips[0]['ocr_text'] is None


@pytest.mark.parametrize('source', ['on-screen-described', 'on-screen-event',
                                    'manual', 'dv-timestamp'])
@pytest.mark.parametrize('evidence', [{}, {1: [reading()]}], ids=['empty', 'unconfirmed'])
def test_no_confirmed_ocr_preserves_existing_non_ocr_date(source, evidence):
    clips = [clip(1, 0, 10)]
    clips[0].update(recorded_at='1990-01-01', recorded_at_source=source)
    original = dict(clips[0])

    apply_readings(clips, evidence)

    assert clips[0] == original


@pytest.mark.parametrize('source', ['on-screen-described', 'on-screen-event'])
@pytest.mark.parametrize('own_readings', [[], [reading(at=11)]],
                         ids=['empty', 'unconfirmed'])
def test_carry_forward_preserves_event_date_and_continues(source, own_readings):
    clips = [clip(i, (i-1)*10, i*10) for i in range(1, 4)]
    clips[1].update(recorded_at='1990-01-01', recorded_at_source=source)
    original = dict(clips[1])

    apply_readings(clips, {1: [reading(at=1), reading(at=2)], 2: own_readings})

    assert clips[1] == original
    assert clips[2]['recorded_at'] == '1991-05-23'
    assert clips[2]['recorded_at_source'] == 'on-screen-inherited'
    assert clips[2]['recorded_at_seconds'] == 2


@pytest.mark.parametrize('source', ['manual', 'dv-timestamp', 'on-screen-event',
                                    'on-screen-described'])
def test_confirmed_ocr_respects_strength_and_tracks_latest_reading(source):
    clips = [clip(1, 0, 10), clip(2, 10, 20)]
    clips[0].update(recorded_at='1990-01-01', recorded_at_source=source)
    original = dict(clips[0])

    apply_readings(clips, {1: [reading(at=1), reading(at=2)]})

    if source in {'manual', 'dv-timestamp'}:
        assert clips[0] == original
    else:
        assert clips[0]['recorded_at'] == '1991-05-23'
        assert clips[0]['recorded_at_source'] == 'on-screen'
    assert clips[1]['recorded_at'] == '1991-05-23'
    assert clips[1]['recorded_at_source'] == 'on-screen-inherited'
    assert clips[1]['recorded_at_seconds'] == 2


@pytest.mark.parametrize('interval', [0, -1, math.inf, math.nan])
def test_bad_interval(interval):
    with pytest.raises(ValueError):
        sample_times(0, 10, interval)


def test_samples_inside_short_and_long_clips():
    assert sample_times(1, 1.2, 5) == pytest.approx([1.05, 1.15])
    times = sample_times(10, 100, 5)
    assert min(times) > 10 and max(times) < 100
    assert max(b-a for a,b in zip(times, times[1:])) <= 5


def make_index(tmp_path):
    source = tmp_path / 'raw' / 'tape.mov'
    source.parent.mkdir()
    source.touch()
    folder = tmp_path / 'index' / 'tape'
    folder.mkdir(parents=True)
    manifest = dict(source=dict(path=str(source), duration=20, creation_time='2020-01-01T00:00:00Z'),
                    stages={'index': 'done', 'clips': 'pending'},
                    settings={'keep': True}, sheets=['sheets/existing.jpg'],
                    clips=[clip(1, 0, 10), clip(2, 10, 20)])
    (folder / 'clips.json').write_text(json.dumps(manifest))
    (folder / 'clips.csv').write_text('original csv\n')
    return source, folder, manifest


def test_out_preserves_input_and_unknown_fields_and_syncs_csv(tmp_path, monkeypatch):
    source, folder, original = make_index(tmp_path)
    before = (folder / 'clips.json').read_bytes()
    monkeypatch.setattr(dates, 'scan_tape', lambda *args: {1: [reading(at=1), reading(at=2)]})
    result = dates.date_tape(folder, tmp_path / 'out', engine=object())
    assert (folder / 'clips.json').read_bytes() == before
    assert (folder / 'clips.csv').read_text() == 'original csv\n'
    assert source.read_bytes() == b''
    assert result['settings'] == original['settings']
    assert result['stages'] == original['stages']
    assert result['sheets'] == original['sheets']
    destination = tmp_path / 'out' / 'tape'
    persisted = json.loads((destination / 'clips.json').read_text())
    with (destination / 'clips.csv').open() as handle:
        rows = list(csv.DictReader(handle))
    for row, c in zip(rows, persisted['clips']):
        for key in ['recorded_at', 'recorded_at_source', 'ocr_text']:
            assert row[key] == c[key]
        assert float(row['recorded_at_confidence']) == c['recorded_at_confidence']
        assert json.loads(row['date_readings']) == c['date_readings']
    assert not list(destination.glob('*.part'))


def test_refuses_raw_output_even_via_symlink(tmp_path):
    source, folder, _ = make_index(tmp_path)
    alias = tmp_path / 'alias'
    alias.symlink_to(source.parent, target_is_directory=True)
    with pytest.raises(RuntimeError, match='inside the tape folder'):
        dates.date_tape(folder, alias, engine=object())
    assert not (source.parent / 'tape').exists()


def test_refuses_sidecar_symlink(tmp_path):
    _, folder, _ = make_index(tmp_path)
    dest = tmp_path / 'out' / 'tape'
    dest.mkdir(parents=True)
    (dest / 'clips.csv').symlink_to(folder / 'clips.csv')
    with pytest.raises(RuntimeError, match='symlink'):
        dates.date_tape(folder, dest.parent, engine=object())


def test_engine_failure_does_not_write(tmp_path, monkeypatch):
    _, folder, _ = make_index(tmp_path)
    before = (folder / 'clips.json').read_bytes()
    def fail(*args):
        raise RuntimeError('Vision request failed')
    monkeypatch.setattr(dates, 'scan_tape', fail)
    with pytest.raises(RuntimeError, match='Vision request failed'):
        dates.date_tape(folder, tmp_path / 'out', engine=object())
    assert (folder / 'clips.json').read_bytes() == before
    assert not (tmp_path / 'out').exists()


def test_concurrent_manifest_change_is_preserved(tmp_path, monkeypatch):
    _, folder, original = make_index(tmp_path)
    changed = dict(original, stages={'index': 'done', 'clips': 'done'})
    def scan(*args):
        (folder / 'clips.json').write_text(json.dumps(changed))
        return {}
    monkeypatch.setattr(dates, 'scan_tape', scan)
    with pytest.raises(RuntimeError, match='changed during OCR'):
        dates.date_tape(folder, engine=object())
    assert json.loads((folder / 'clips.json').read_text()) == changed


def test_missing_creation_time_fails_closed(tmp_path):
    _, folder, manifest = make_index(tmp_path)
    manifest['source']['creation_time'] = None
    (folder / 'clips.json').write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError, match='creation_time'):
        dates.date_tape(folder, engine=object())


def test_cli_multiple_folders_and_collision(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(dates, 'date_tape', lambda folder, out, **kw: calls.append((folder, out, kw)))
    assert main(['dates', 'index/a', 'index/b', '--out', str(tmp_path), '--sample-interval', '2']) == 0
    assert len(calls) == 2
    assert calls[0][2] == {'interval': 2.0}
    assert main(['dates', 'one/a', 'two/a', '--out', str(tmp_path)]) == 1
    assert len(calls) == 2


def test_missing_vision_clear_error(monkeypatch):
    monkeypatch.setattr(dates.sys, 'platform', 'linux')
    with pytest.raises(RuntimeError, match=r'macOS.*homevideo\[ocr\]'):
        dates.VisionOCR()


@pytest.fixture
def overlay_tape(tmp_path):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg not installed')
    overlay = tmp_path / 'overlay.png'
    image = Image.new('RGB', (720, 480), 'black')
    try:
        font = ImageFont.load_default(size=44)
    except TypeError:
        pytest.skip('synthetic overlay needs Pillow >=10.1')
    ImageDraw.Draw(image).text((100, 380), 'MAY 23 1991', font=font, fill='white')
    image.save(overlay)
    tape = tmp_path / 'synthetic.mov'
    subprocess.run([shutil.which('ffmpeg'), '-hide_banner', '-loglevel', 'error',
                    '-f', 'lavfi', '-i', 'color=black:s=720x480:r=30:d=3',
                    '-i', str(overlay), '-filter_complex', 'overlay', '-t', '3',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(tape)], check=True)
    return tape


def test_synthetic_video_frame_sampling_without_vision(overlay_tape):
    class FakeOCR:
        def read(self, image, max_year):
            assert image.size == (720, 480)
            assert image.crop((100, 380, 500, 440)).getbbox() is not None
            return '1991-05-23', 'MAY 23 1991', 0.9
    found = dates.scan_tape(overlay_tape, [clip(1, 0, 3)], FakeOCR(), 2020, 5)[1]
    assert len(confirmed_readings(found)) >= 2
    assert all(0 <= r.seconds < 3 for r in found)


@pytest.mark.skipif(sys.platform != 'darwin' or importlib.util.find_spec('Vision') is None,
                    reason='optional Apple Vision OCR requires macOS and homevideo[ocr]')
def test_vision_on_synthetic_overlay(overlay_tape):
    found = dates.scan_tape(overlay_tape, [clip(1, 0, 3)], dates.VisionOCR(), 2020, 5)[1]
    assert len(confirmed_readings(found)) >= 2
    assert {r.recorded_at for r in found} == {'1991-05-23'}


def test_sampler_streams_a_long_schedule_without_preloading(overlay_tape):
    frames = dates.sampled_frames(overlay_tape, list(range(2000)))
    try:
        at, image = next(frames)
        assert at == 0
        assert image.size == (720, 480)
    finally:
        frames.close()


def test_later_csv_rewrite_keeps_ocr_fields(tmp_path):
    from homevideo.cli import write_csv
    clips = [clip(1, 0, 10)]
    apply_readings(clips, {1: [reading(at=1), reading(at=2)]})
    write_csv(tmp_path, clips)
    with (tmp_path / 'clips.csv').open() as handle:
        row = next(csv.DictReader(handle))
    assert row['ocr_text'] == clips[0]['ocr_text']
    assert float(row['recorded_at_confidence']) == clips[0]['recorded_at_confidence']
    assert json.loads(row['date_readings']) == clips[0]['date_readings']


def test_sparse_seek_timestamps_match_source_scenes(dv_tape):
    expected = {0.5: 0, 1.0: 0, 4.5: 1, 5.0: 1, 8.5: 2, 9.0: 2}
    observed = []
    for at, image in dates.sampled_frames(dv_tape, [1, 2, 9, 10, 17, 18]):
        rgb = image.resize((1, 1)).getpixel((0, 0))
        assert max(range(3), key=lambda channel: rgb[channel]) == expected[at]
        observed.append(at)
    assert observed == list(expected)
