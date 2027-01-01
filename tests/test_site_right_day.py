"""A photo or video is of the day that it was where it was taken: whatever time zone the
server's computer is in, and whichever the computer is in that looks at it."""

import datetime as dt
import json
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path

import pytest
from conftest import needs_ffmpeg
from test_site import lib  # noqa: F401  (fixture)
from test_site_added import _add, adding  # noqa: F401  (fixture)
from test_site_exif import _jpeg_with, tiff
from test_site_phone_videos import _add_video
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo import tools
from homevideo.faces import new_photos
from homevideo.site import added as added_mod
from homevideo.site import videotags

JS = Path(__file__).parents[1] / "src/homevideo/site/static/js"
ZONES = ["America/Los_Angeles", "UTC", "Europe/Berlin", "Asia/Tokyo", "Pacific/Auckland"]
# Half past eight in the morning of March 3, nine hours ahead of UTC: March 2 in America.
MORNING = dt.datetime(2026, 3, 2, 23, 30, tzinfo=dt.timezone.utc)
SONY = """<?xml version="1.0" encoding="UTF-8"?>
<NonRealTimeMeta xmlns="urn:schemas-professionalDisc:nonRealTimeMeta:ver.2.20">
<Duration value="25"/><CreationDate value="2026-03-03T08:30:00+09:00"/>
<Device manufacturer="Sony" modelName="ILCE-0000" serialNo="1"/><Lens modelName="E 20mm F2.8"/>
<AcquisitionRecord><Group name="CameraUnitMetadataSet"><Item name="Latitude" value="1:1:1"/></Group>
<Group name="ExifGPS"><Item name="LatitudeRef" value="S"/><Item name="Latitude" value="10:30:00.000"/>
<Item name="LongitudeRef" value="E"/><Item name="Longitude" value="20:15:00.000"/><Item name="Status" value="A"/></Group>
</AcquisitionRecord></NonRealTimeMeta>"""


@pytest.fixture(params=ZONES)
def zone(request, monkeypatch):
    """The server's computer stands in another part of the world."""
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield request.param
    monkeypatch.undo()
    time.tzset()


@pytest.fixture(params=["with exiftool", "without"])
def reader(request, monkeypatch):
    if request.param == "without":
        find = tools.find_tool
        monkeypatch.setattr(new_photos, "find_tool", lambda name: None if name == "exiftool" else find(name))
    elif not tools.find_tool("exiftool"):
        pytest.skip("exiftool not installed")


def _movie(out: Path, *tags: str) -> Path:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=64x48:d=0.2:r=10",
                    "-pix_fmt", "yuv420p", "-metadata", f"creation_time={MORNING:%Y-%m-%dT%H:%M:%SZ}",
                    *tags, str(out)], check=True)
    return out


def _iphone(out: Path) -> Path:
    said = {"creationdate": "2026-03-03T08:30:00+0900", "make": "Apple", "model": "iPhone 0", "software": "1.0",
            "location.ISO6709": "-10.5000+020.2500+012.000/"}
    return _movie(out, "-movflags", "use_metadata_tags",
                  *(x for k, v in said.items() for x in ("-metadata", f"com.apple.quicktime.{k}={v}")))


def _sony(out: Path, xml: str = SONY) -> Path:
    def box(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I4s", len(body) + 8, kind) + body
    hdlr = box(b"hdlr", b"\0" * 8 + b"nrtm" + b"\0" * 12 + b"Non-Real Time Metadata\0")
    meta = box(b"meta", b"\0" * 4 + hdlr + box(b"xml ", b"\0" * 4 + xml.encode() + b"\0"))
    _movie(out)
    out.write_bytes(out.read_bytes() + meta)
    return out


def _photo(tmp_path: Path) -> Path:
    return _jpeg_with(tmp_path, tiff([(0x010F, 2, "SONY"), (0x0110, 2, "ILCE-0000")],
                                     [(0x9003, 2, "2026:03:03 08:30:00"), (0x9011, 2, "+09:00")]))


@needs_ffmpeg
def test_the_day_is_the_one_where_it_was_taken(tmp_path, zone, reader):
    files = [_photo(tmp_path), _iphone(tmp_path / "phone.mov"), _sony(tmp_path / "camera.mp4")]
    got = new_photos.dates_taken([str(f) for f in files])
    assert [got[str(f)] for f in files] == ["2026-03-03 08:30:00+00"] * 3


def test_exiftool_is_found_by_a_service_with_a_short_path(tmp_path, monkeypatch):
    """(It was not, and every photo that someone added went by its file's date, in the
    time of the computer that the site runs on.)"""
    there, photo = tmp_path / "bin", tmp_path / "a.jpg"
    there.mkdir()
    photo.write_bytes(b"a photo")
    tool = there / "exiftool"
    tool.write_text("#!/bin/sh\necho '" + json.dumps([{"SourceFile": str(photo),
                                                       "DateTimeOriginal": "2026:03:03 08:30:00"}]) + "'\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(tools.shutil, "which", lambda name: None)
    monkeypatch.setattr(tools, "ELSEWHERE", (str(there),))
    assert new_photos.dates_taken([str(photo)], guess=False) == {str(photo): "2026-03-03 08:30:00+00"}


@needs_ffmpeg
def test_what_someone_adds_is_of_its_own_day(adding, tmp_path, zone):  # noqa: F811
    app, base, _ = adding
    walt = _login(base, "walt")
    for name, data in (("DSC1.JPG", _photo(tmp_path).read_bytes()),
                       ("C1.MP4", _sony(tmp_path / "C1.MP4").read_bytes())):
        code, out = _add(walt, base, name, data)
        assert code == 200 and out["dated"] is True
        row = next(r for r in _get(walt, f"{base}/api/items")[1]["items"] if r["key"] == out["key"])
        assert row["date"] == "2026-03-03 08:30:00+00"
        info = _get(walt, f"{base}/api/photo/{out['key'][6:]}")[1]
        assert info["taken"] == "2026-03-03T08:30:00+09:00"


@needs_ffmpeg
def test_what_was_added_before_gets_its_own_day_once(adding, tmp_path, monkeypatch):  # noqa: F811
    """What came while exiftool wasn't found had its file's date, in the server's time."""
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        app, base, root = adding
        walt = _login(base, "walt")
        scan = _jpeg_with(tmp_path, tiff([(0x010F, 2, "Scanner")])).read_bytes()
        keys = {}
        for name, data in (("DSC1.JPG", _photo(tmp_path).read_bytes()), ("Scan.jpg", scan),
                           ("Said.jpg", _photo(tmp_path).read_bytes() + b"1"), ("Other.jpg", _photo(tmp_path).read_bytes() + b"2")):
            keys[name] = int(_add(walt, base, name, data)[1]["key"][6:])
        guess, moment = "2026-03-02 15:30:00+00", MORNING.timestamp()
        with app.faces.connect(write=True) as db:
            for name, mid in keys.items():
                path = db.execute("SELECT path FROM media WHERE id = ?", (mid,)).fetchone()["path"]
                os.utime(path, (moment, moment))
                db.execute("UPDATE media SET taken_at = ? WHERE id = ?",
                           ("2001-01-01 10:00:00+00" if name == "Other.jpg" else guess, mid))
        app.store.set_photo_date(keys["Said.jpg"], "1978", True, "walt")

        def days():
            app.photos._cache = None
            app.photos.catalog()
            return {r["id"]: r["date"] for r in _get(walt, f"{base}/api/items")[1]["items"] if r["id"] in keys.values()}
        # One file gives no answer: the other is put right, and that one is asked again later.
        real = added_mod.dates_taken
        monkeypatch.setattr(added_mod, "dates_taken", lambda paths, **how: real([p for p in paths if "Said" not in p], **how))
        assert app.added.right_days() == 1 and app.store.setting("right_days") is None
        monkeypatch.setattr(added_mod, "dates_taken", real)
        assert app.added.right_days() == 1 and app.store.setting("right_days") == "1"
        assert days() == {keys["DSC1.JPG"]: "2026-03-03 08:30:00+00", keys["Scan.jpg"]: guess,
                          keys["Said.jpg"]: "1978", keys["Other.jpg"]: "2001-01-01 10:00:00+00"}
        with app.faces.connect() as db:
            was = dict(db.execute("SELECT key, value FROM meta WHERE key LIKE 'day_was:%'").fetchall())
        assert was == {f"day_was:{keys[n]}": guess for n in ("DSC1.JPG", "Said.jpg")}
        assert app.added.right_days() == 0
    finally:
        monkeypatch.undo()
        time.tzset()


@needs_ffmpeg
def test_a_file_without_a_date_is_told_from_one_that_gives_no_answer(tmp_path, reader):
    plain, gone, read = _movie(tmp_path / "plain.mp4", "-metadata", "creation_time="), tmp_path / "gone.jpg", set()
    photo = _photo(tmp_path)
    said = new_photos.dates_taken([str(p) for p in (plain, gone, photo)], guess=False, read=read)
    assert set(said) == {str(photo)} and read == {str(plain), str(photo)}


@needs_ffmpeg
def test_a_video_that_was_not_told_the_time_is_not_from_1904(tmp_path, zone, reader):
    plain = _movie(tmp_path / "plain.mp4", "-metadata", "creation_time=")
    assert new_photos.dates_taken([str(plain)], guess=False) == {}


@needs_ffmpeg
def test_what_a_video_says_of_itself(tmp_path):
    at = {"lat": -10.5, "lon": 20.25}
    when = "2026-03-03T08:30:00+09:00"
    assert videotags.says(str(_iphone(tmp_path / "phone.mov"))) == {
        "taken": when, "camera": "Apple iPhone 0", "software": "1.0", "gps": at}
    assert videotags.says(str(_sony(tmp_path / "camera.mp4"))) == {
        "taken": when, "camera": "Sony ILCE-0000", "lens": "E 20mm F2.8", "gps": at}
    # A time in UTC alone doesn't say what day it was there.
    assert videotags.says(str(_movie(tmp_path / "plain.mp4"))) == {}
    # No fix; a text that isn't whole; one that brings its own words along; a file cut short.
    lost = videotags.says(str(_sony(tmp_path / "lost.mp4", SONY.replace('value="A"', 'value="V"'))))
    assert "gps" not in lost and lost["taken"] == when
    assert videotags.says(str(_sony(tmp_path / "half.mp4", SONY[:-30]))) == {}
    bomb = SONY.replace("<NonRealTimeMeta", '<!DOCTYPE a [<!ENTITY b "c">]><NonRealTimeMeta', 1)
    assert videotags.says(str(_sony(tmp_path / "bomb.mp4", bomb))) == {}
    for n in range(5):  # (a box with no room for a text)
        tiny = _movie(tmp_path / f"tiny{n}.mp4")
        inside = struct.pack(">I4s", 8 + n, b"xml ") + b"\0" * n
        tiny.write_bytes(tiny.read_bytes() + struct.pack(">I4s", 12 + len(inside), b"meta") + b"\0" * 4 + inside)
        assert videotags.says(str(tiny)) == {}
    short = tmp_path / "short.mp4"
    short.write_bytes((tmp_path / "camera.mp4").read_bytes()[:-100])
    assert videotags.says(str(short)) == {}
    with pytest.raises(OSError):
        videotags.says(str(tmp_path / "gone.mp4"))


@needs_ffmpeg
def test_a_videos_details_say_when_with_what_and_for_admins_where(site, tmp_path):  # noqa: F811
    base, app, _ = site
    mid = _add_video(app)
    video = app.photos.roots[0] / "2019/IMG_7.MOV"
    shutil.copyfile(_iphone(tmp_path / "phone.mov"), video)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{mid}"], "level": "family"})
    ben(base + "/api/photo-settings", "POST", {"family": True})
    info = _get(ben, f"{base}/api/photo/{mid}")[1]
    assert info["taken"] == "2026-03-03T08:30:00+09:00" and info["camera"] == "Apple iPhone 0"
    assert info["gps"] == {"lat": -10.5, "lon": 20.25}
    seen = _get(walt, f"{base}/api/photo/{mid}")[1]
    assert seen["camera"] == "Apple iPhone 0" and "gps" not in seen and "place" not in seen
    # Read once: the next look doesn't open the file.
    video.unlink()
    assert _get(ben, f"{base}/api/photo/{mid}")[1]["camera"] == "Apple iPhone 0"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("looking", ZONES)
def test_the_page_says_the_day_as_it_is_written(looking):
    script = f"""
      import {{ itemRow, writtenDay }} from {json.dumps((JS / "search.js").as_uri())};
      const how = {{ year: "numeric", month: "short", day: "numeric" }};
      const at = ["2026-03-03 00:10:00+00", "2026-03-03 08:30:00+00", "2026-03-03 23:50:00+00",
        "2026-03-03T08:30:00+09:00", "2026-03-29 02:30:00+00"];
      console.log(JSON.stringify([at.map(x => writtenDay(x, how)), at.map(x => itemRow({{ date: x }}).date_label),
        [writtenDay("1978", how), writtenDay(null, how)]]));"""
    run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True,
                         env={"PATH": str(Path(shutil.which("node")).parent), "TZ": looking, "LC_ALL": "en_US.UTF-8"})
    assert run.returncode == 0, run.stderr
    days = ["Mar 3, 2026"] * 4 + ["Mar 29, 2026"]
    assert json.loads(run.stdout) == [days, days, ["", ""]]
