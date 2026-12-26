"""Offline camcorder-date OCR for an existing batch index.

Only sidecars are written. Source frames travel through an ffmpeg pipe, never
through the source folder. Vision is imported lazily so parsing works on Linux.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from .probe import require_tool
from .stills import STILL_FILTER

MONTHS = {name: i for i, name in enumerate(
    ('JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'), 1)}
MONTH = (r'JAN(?:UARY)?|FEB(?:RUARY)?|MAR(?:CH)?|APR(?:IL)?|MAY|JUN(?:E)?|'
         r'JUL(?:Y)?|AUG(?:UST)?|SEP(?:TEMBER)?|OCT(?:OBER)?|NOV(?:EMBER)?|DEC(?:EMBER)?')
DATE_PATTERNS = [
    re.compile(rf'\b(?P<m>{MONTH})\.?\s+(?P<d>\d{{1,2}})[\s,.]+(?P<y>\d{{4}})\b'),
    re.compile(rf'\b(?P<d>\d{{1,2}})\s+(?P<m>{MONTH})\.?[\s,.]+(?P<y>\d{{4}})\b'),
    re.compile(r'\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b'),
]
CLOCK = re.compile(r'\b(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)?\b')
PROTECTED = {'manual', 'dv-timestamp'}


def parse_date(text: str, max_year: int) -> str | None:
    """Parse an unambiguous English month-name or ISO date; never repair digits.

    Require a four-digit year, a valid calendar date, and 1980 <= year <=
    creation year. Conflicting dates in the same reading are rejected. An
    optional clock is local camcorder time, without an invented timezone.
    """
    normalized = text.upper()
    found = set()
    for pattern in DATE_PATTERNS:
        for match in pattern.finditer(normalized):
            parts = match.groupdict()
            month = MONTHS.get(parts['m'][:3]) if parts['m'].isalpha() else int(parts['m'])
            try:
                value = date(int(parts['y']), month, int(parts['d']))
            except ValueError:
                continue
            if 1980 <= value.year <= max_year:
                found.add(value.isoformat())
    if len(found) != 1:
        return None
    value = found.pop()
    clocks = list(CLOCK.finditer(normalized))
    if len(clocks) == 1:
        hour, minute, second, period = clocks[0].groups()
        h, m, s = int(hour), int(minute), int(second or 0)
        if period:
            if not 1 <= h <= 12:
                return value
            h = h % 12 + (12 if period == 'PM' else 0)
        if h < 24 and m < 60 and s < 60:
            return f'{value}T{h:02d}:{m:02d}' + (f':{s:02d}' if second else '')
    return value


@dataclass(frozen=True)
class Reading:
    recorded_at: str
    seconds: float
    ocr_text: str
    confidence: float


class VisionOCR:
    """Checked Apple Vision calls; a failed request is NOT an empty picture."""

    def __init__(self):
        if sys.platform != 'darwin':
            raise RuntimeError('on-screen OCR needs macOS and Apple Vision; install homevideo[ocr] on a Mac')
        try:
            import objc
            import Vision
        except ImportError as exc:
            raise RuntimeError('Apple Vision bindings missing; run pip install "homevideo[ocr]"') from exc
        self.objc, self.vision = objc, Vision

    def _recognize(self, image, level: int) -> tuple[str, float]:
        data = io.BytesIO()
        image.save(data, format='PNG')
        with self.objc.autorelease_pool():
            request = self.vision.VNRecognizeTextRequest.alloc().init()
            request.setRecognitionLevel_(level)
            request.setRecognitionLanguages_(['en-US'])
            request.setUsesLanguageCorrection_(False)
            handler = self.vision.VNImageRequestHandler.alloc().initWithData_options_(data.getvalue(), None)
            ok, error = handler.performRequests_error_([request], None)
            if not ok or error is not None:
                raise RuntimeError(f'Apple Vision request failed ({error or "no error detail"}); '
                                   'check macOS Vision access / sandbox restrictions')
            words = []
            for observation in request.results() or []:
                candidates = observation.topCandidates_(1)
                if candidates:
                    box = observation.boundingBox()
                    candidate = candidates[0]
                    words.append((box.origin.y + box.size.height / 2, box.origin.x,
                                  str(candidate.string()), float(candidate.confidence())))
        # Vision can split an overlay into month/day/year observations. Group
        # boxes on the same baseline before joining, preserving their raw text.
        rows = []
        for word in sorted(words, reverse=True):
            if not rows or abs(rows[-1][0][0] - word[0]) > 0.04:
                rows.append([word])
            else:
                rows[-1].append(word)
        text = '\n'.join(' '.join(w[2] for w in sorted(row, key=lambda w: w[1])) for row in rows)
        return text, min((w[3] for w in words), default=0.0)

    def read(self, image, max_year: int) -> tuple[str, str, float] | None:
        # Enlarged lower half helps outlined camcorder fonts. Full frame is a
        # fallback for cameras that place their date at the top of the picture.
        lower = image.crop((0, image.height // 2, image.width, image.height))
        lower = lower.resize((lower.width * 2, lower.height * 2))
        for picture, level in [(lower, 0), (lower, 1), (image, 0)]:
            text, confidence = self._recognize(picture, level)
            value = parse_date(text, max_year)
            if value and confidence >= 0.5:
                return value, text, confidence
        return None


def sample_times(start: float, end: float, interval: float) -> list[float]:
    if not all(math.isfinite(v) for v in (start, end, interval)) or interval <= 0 or end <= start:
        raise ValueError('clip bounds must be finite with end > start; interval must be positive')
    margin = min(0.5, (end - start) / 4)
    first, last = start + margin, end - margin
    count = math.floor((last - first) / interval) + 1
    return sorted({first + i * interval for i in range(count)} | {last})


def sampled_frames(source: Path, ticks: list[int]):
    """Seek to sparse runs of half-second samples, keeping frames in memory.

    Reduced probing and single-thread decoding avoid unnecessary read-ahead. Adjacent
    samples share one ffmpeg invocation; gaps do not force a full tape decode.
    """
    from itertools import groupby
    from PIL import Image

    for _, group in groupby(enumerate(ticks), key=lambda item: item[1] - item[0]):
        run = [tick for _, tick in group]
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                [require_tool('ffmpeg'), '-hide_banner', '-loglevel', 'error', '-nostdin',
                 '-threads', '1', '-analyzeduration', '0', '-probesize', '32768', '-fpsprobesize', '0',
                 '-ss', f'{run[0] / 2:.6f}', '-i', str(source), '-map', '0:v:0', '-an',
                 '-vf', f'{STILL_FILTER},fps=2:start_time=0', '-frames:v', str(len(run)),
                 '-threads:v', '1', '-fps_mode', 'vfr', '-f', 'image2pipe', '-c:v', 'png', 'pipe:1'],
                stdout=subprocess.PIPE, stderr=errors,
            )
            try:
                for tick in run:
                    data = bytearray(process.stdout.read(8))
                    if data != b'\x89PNG\r\n\x1a\n':
                        errors.seek(0)
                        raise RuntimeError(f'ffmpeg missing sample at {tick / 2:.1f}s: '
                                           f'{errors.read().decode(errors="replace")[-200:]}')
                    while True:
                        header = process.stdout.read(8)
                        if len(header) != 8:
                            raise RuntimeError('ffmpeg returned an incomplete PNG header')
                        size = int.from_bytes(header[:4], 'big')
                        chunk = process.stdout.read(size + 4)
                        if len(chunk) != size + 4:
                            raise RuntimeError('ffmpeg returned an incomplete PNG chunk')
                        data.extend(header)
                        data.extend(chunk)
                        if header[4:] == b'IEND':
                            break
                    with Image.open(io.BytesIO(data)) as image:
                        frame = image.convert('RGB')
                    try:
                        yield tick / 2, frame
                    finally:
                        frame.close()
                extra = process.stdout.read()
                if process.wait() or extra:
                    errors.seek(0)
                    raise RuntimeError('ffmpeg sampling failed: ' + errors.read().decode(errors='replace')[-200:])
            finally:
                # Close the reader before terminating: ffmpeg may otherwise
                # block flushing a full pipe when OCR fails or a caller stops.
                process.stdout.close()
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()


def scan_tape(source: Path, clips: list[dict], engine, max_year: int,
              interval: float) -> dict[int, list[Reading]]:
    schedule = {}
    for clip in clips:
        for at in sample_times(clip['start'], clip['end'], interval):
            tick = round(at * 2)
            for candidate in (tick, tick + 1):
                # Keep a frame margin away from cuts; fps rounding is <=1 frame.
                if clip['start'] + 0.05 <= candidate / 2 < clip['end'] - 0.05:
                    if candidate in schedule and schedule[candidate] != clip['index']:
                        raise ValueError('overlapping clip intervals')
                    schedule[candidate] = clip['index']
    readings = defaultdict(list)
    if not schedule:
        return readings
    previous_index = None
    with closing(sampled_frames(source, sorted(schedule))) as frames:
        for at, image in frames:
            index = schedule[round(at * 2)]
            if index != previous_index:
                print(f'[{source.stem}] scanning clip {index}', flush=True)
                previous_index = index
            result = engine.read(image, max_year)
            if result:
                value, raw, confidence = result
                readings[index].append(Reading(value, at, raw, confidence))
    return readings


def confirmed_readings(readings: list[Reading]) -> list[Reading]:
    """Require the same calendar date in two distinct frames, >= 0.25s apart."""
    groups = defaultdict(list)
    for reading in readings:
        groups[reading.recorded_at[:10]].append(reading)
    confirmed = []
    for group in groups.values():
        if max(r.seconds for r in group) - min(r.seconds for r in group) >= 0.25:
            confirmed.extend(group)
    return sorted(confirmed, key=lambda r: r.seconds)


def apply_readings(clips: list[dict], readings: dict[int, list[Reading]]) -> None:
    previous = None
    for clip in sorted(clips, key=lambda c: c['start']):
        matches = confirmed_readings(readings.get(clip['index'], []))
        if clip.get('recorded_at_source') not in PROTECTED:
            if matches:
                first = matches[0]
                clip.update(recorded_at=first.recorded_at, recorded_at_source='on-screen',
                            ocr_text=first.ocr_text,
                            recorded_at_confidence=round(min(r.confidence for r in matches), 3),
                            recorded_at_seconds=first.seconds,
                            date_readings=[asdict(r) for r in matches])
            elif previous and clip.get('recorded_at_source') in {
                    None, 'on-screen', 'on-screen-inherited'}:
                # Refresh OCR-owned dates only; event evidence outranks inheritance.
                # Inherit only the day, not a clock time from a different clip.
                clip.update(recorded_at=previous.recorded_at[:10],
                            recorded_at_source='on-screen-inherited', ocr_text=previous.ocr_text,
                            recorded_at_confidence=round(previous.confidence * 0.5, 3),
                            recorded_at_seconds=previous.seconds, date_readings=[])
            elif clip.get('recorded_at_source') in {None, 'on-screen', 'on-screen-inherited'}:
                # Clear stale OCR values, but preserve dates from other evidence.
                clip.update(recorded_at=None, recorded_at_source=None, ocr_text=None,
                            recorded_at_confidence=None, recorded_at_seconds=None, date_readings=[])
        if matches:
            previous = matches[-1]
        elif clip.get('recorded_at_source') in PROTECTED:
            # Don't carry stale OCR evidence across an authoritative date.
            previous = None


def write_sidecars(destination: Path, manifest: dict) -> None:
    """Stage both files before atomic per-file replacement (JSON is canonical)."""
    from .cli import CSV_FIELDS

    destination.mkdir(parents=True, exist_ok=True)
    staged = []
    try:
        for name in ['clips.csv', 'clips.json']:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='',
                                             dir=destination, prefix=f'.{name}.',
                                             suffix='.part', delete=False) as handle:
                staged.append((Path(handle.name), destination / name))
                if name.endswith('.json'):
                    json.dump(manifest, handle, indent=2)
                    handle.write('\n')
                else:
                    fields = CSV_FIELDS
                    writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
                    writer.writeheader()
                    for clip in manifest['clips']:
                        row = dict(clip)
                        row['date_readings'] = json.dumps(row.get('date_readings', []))
                        writer.writerow(row)
                handle.flush()
                os.fsync(handle.fileno())
        for temporary, target in staged:
            os.replace(temporary, target)
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)


def date_tape(folder: Path, out: Path | None = None, *, interval: float = 5.0, engine=None) -> dict:
    from .batch import check_out_root
    from .cli import check_output_owner

    started = time.monotonic()
    folder = folder.resolve()
    original = (folder / 'clips.json').read_bytes()
    manifest = json.loads(original)
    if manifest.get('stages', {}).get('index') != 'done':
        raise RuntimeError(f'{folder.name}: batch index is not complete')
    source = Path(manifest['source']['path']).resolve()
    destination = (out / folder.name if out is not None else folder).resolve()
    # Reject source-folder writes and symlinks into source storage before mkdir.
    check_out_root(destination, [source])
    if Path('/Volumes') in destination.parents or destination == Path('/Volumes'):
        raise RuntimeError('dates output must be outside /Volumes')
    for name in ['clips.json', 'clips.csv']:
        if (destination / name).is_symlink():
            raise RuntimeError(f'refusing to replace symlink: {destination / name}')
    check_output_owner(destination, source)
    try:
        max_year = datetime.fromisoformat(manifest['source']['creation_time'].replace('Z', '+00:00')).year
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise RuntimeError('a valid source.creation_time is required to bound OCR dates') from exc
    if not math.isfinite(interval) or interval < 0.5:
        raise ValueError('sample interval must be finite and at least 0.5 seconds')
    engine = engine if engine is not None else VisionOCR()
    readings = scan_tape(source, manifest['clips'], engine, max_year, interval)
    apply_readings(manifest['clips'], readings)
    elapsed = time.monotonic() - started
    manifest['date_scan'] = {'engine': 'apple-vision', 'sample_interval_seconds': interval,
                             'elapsed_seconds': round(elapsed, 3)}
    # In-place use must not clobber batch changes made while OCR was running.
    if destination == folder and (folder / 'clips.json').read_bytes() != original:
        raise RuntimeError('clips.json changed during OCR; rerun after batch finishes or use --out')
    write_sidecars(destination, manifest)
    print(f'[{folder.name}] wrote {destination}: {elapsed:.1f}s for '
          f'{manifest["source"]["duration"]:.1f}s of tape', flush=True)
    return manifest


def run(folders: list[Path], out: Path | None, interval: float) -> int:
    if out is not None and len({p.resolve().name for p in folders}) != len(folders):
        print('error: input folders have colliding tape names; use separate --out roots', file=sys.stderr)
        return 1
    failures = 0
    for folder in folders:
        try:
            date_tape(folder, out, interval=interval)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            failures += 1
            print(f'[{folder.name}] error: {exc}', file=sys.stderr)
    return int(bool(failures))
