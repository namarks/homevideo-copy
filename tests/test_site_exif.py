"""Photo details read from the file: EXIF in JPEG, HEIC, PNG and TIFF, XMP captions
and keywords, and what the info panel shows (built by hand: no real photos)."""

import struct
import subprocess
from pathlib import Path

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site import exif

# ---- a small EXIF writer, just for these tests --------------------------------------


def _ifd(entries, start, bo):
    """IFD at ``start`` (offset in the TIFF), its data after it. entries: (tag, type, values)."""
    count = len(entries)
    data_at = start + 2 + 12 * count + 4
    head, data = struct.pack(bo + "H", count), b""
    for tag, kind, vals in sorted(entries):
        if kind == 2:
            raw = vals.encode() + b"\x00"
            n = len(raw)
        elif kind == 5:
            raw = b"".join(struct.pack(bo + "II", *v) for v in vals)
            n = len(vals)
        elif kind == 3:
            raw = struct.pack(bo + f"{len(vals)}H", *vals)
            n = len(vals)
        elif kind == 4:
            raw = struct.pack(bo + f"{len(vals)}I", *vals)
            n = len(vals)
        else:
            raw = bytes(vals)
            n = len(vals)
        if len(raw) <= 4:
            head += struct.pack(bo + "HHI", tag, kind, n) + raw.ljust(4, b"\x00")
        else:
            head += struct.pack(bo + "HHII", tag, kind, n, data_at + len(data))
            data += raw + (b"\x00" if len(raw) % 2 else b"")
    return head + b"\x00\x00\x00\x00" + data


def tiff(ifd0, exif_ifd=(), gps=(), bo="<"):
    """A TIFF block with IFD0, an Exif IFD and a GPS IFD."""
    magic = b"II*\x00" if bo == "<" else b"MM\x00*"
    ifd0 = list(ifd0)
    # sizes are worked out in two passes: pointers first as placeholders
    ifd0 += [(0x8769, 4, [0]), (0x8825, 4, [0])]
    first = _ifd(ifd0, 8, bo)
    e_at = 8 + len(first)
    e = _ifd(list(exif_ifd), e_at, bo)
    g_at = e_at + len(e)
    ifd0 = [x for x in ifd0 if x[0] not in (0x8769, 0x8825)] + [(0x8769, 4, [e_at]),
                                                                (0x8825, 4, [g_at])]
    first = _ifd(ifd0, 8, bo)
    assert 8 + len(first) == e_at
    return magic + struct.pack(bo + "I", 8) + first + e + _ifd(list(gps), g_at, bo)


IPHONE = {
    "ifd0": [(0x010F, 2, "Apple"), (0x0110, 2, "iPhone 15 Pro"), (0x0112, 3, [6]),
             (0x0131, 2, "18.1")],
    "exif_ifd": [(0x9003, 2, "2026:12:05 12:30:20"), (0x9011, 2, "-08:00"),
                 (0x9291, 2, "250"), (0x829A, 5, [(1, 120)]), (0x829D, 5, [(178, 100)]),
                 (0x8827, 3, [400]), (0x920A, 5, [(6765, 1000)]), (0xA405, 3, [24]),
                 (0x9209, 3, [16]), (0xA434, 2, "iPhone 15 Pro back triple camera 6.765mm f/1.78"),
                 (0xA002, 4, [4032]), (0xA003, 4, [3024])],
    "gps": [(1, 2, "N"), (2, 5, [(34, 1), (8, 1), (4567, 100)]), (3, 2, "W"),
            (4, 5, [(118, 1), (8, 1), (3456, 100)]), (5, 1, [0]), (6, 5, [(5012, 100)])],
}

XMP = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/'
       '22-rdf-syntax-ns#"><rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/">'
       '<dc:description><rdf:Alt><rdf:li xml:lang="x-default">Tree &amp; lights</rdf:li>'
       '</rdf:Alt></dc:description><dc:subject><rdf:Bag><rdf:li>Christmas</rdf:li>'
       '<rdf:li>Home</rdf:li></rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>')


def _jpeg_with(tmp_path, block: bytes, xmp: str | None = None):
    plain = tmp_path / "plain.jpg"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=red:s=32x24", "-frames:v", "1", str(plain)], check=True)
    body = plain.read_bytes()
    seg = b"Exif\x00\x00" + block
    app1 = b"\xff\xe1" + struct.pack(">H", len(seg) + 2) + seg
    if xmp:
        x = b"http://ns.adobe.com/xap/1.0/\x00" + xmp.encode()
        app1 += b"\xff\xe1" + struct.pack(">H", len(x) + 2) + x
    out = tmp_path / "photo.jpg"
    out.write_bytes(body[:2] + app1 + body[2:])
    return out


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _heic(path, block: bytes, xmp: str | None = None, iloc_version=1):
    """ftyp + meta (hdlr, iinf, iloc) + mdat holding the Exif item (and an XMP item)."""
    items = [(1, b"hvc1", b"", b"\x00" * 16), (2, b"Exif", b"",
                                               struct.pack(">I", 6) + b"Exif\x00\x00" + block)]
    if xmp:
        items.append((3, b"mime", b"application/rdf+xml\x00", xmp.encode()))
    ftyp = _box(b"ftyp", b"heic\x00\x00\x00\x00mif1heic")
    infes = b"".join(_box(b"infe", b"\x02\x00\x00\x00" + struct.pack(">HH", i, 0) + t + b"\x00" + extra)
                     for i, t, extra, _ in items)
    iinf = _box(b"iinf", b"\x00\x00\x00\x00" + struct.pack(">H", len(items)) + infes)
    hdlr = _box(b"hdlr", b"\x00" * 8 + b"pict" + b"\x00" * 13)

    def meta_with(offsets):
        body = struct.pack(">B3x", iloc_version) + struct.pack(">BB", 0x44, 0x00)
        body += struct.pack(">H", len(items))
        for (i, _, _, data), off in zip(items, offsets):
            body += struct.pack(">H", i)
            if iloc_version in (1, 2):
                body += struct.pack(">H", 0)  # construction method 0 = file
            body += struct.pack(">HH", 0, 1) + struct.pack(">II", off, len(data))
        return _box(b"meta", b"\x00\x00\x00\x00" + hdlr + iinf + _box(b"iloc", body))

    meta = meta_with([0] * len(items))
    start = len(ftyp) + len(meta) + 8
    offsets, at = [], start
    for *_, data in items:
        offsets.append(at)
        at += len(data)
    meta = meta_with(offsets)
    mdat = _box(b"mdat", b"".join(d for *_, d in items))
    path.write_bytes(ftyp + meta + mdat)
    return path


# ---- tests ---------------------------------------------------------------------------

def _check_iphone(s):
    assert s["taken"] == "2026-12-05T12:30:20.250-08:00"
    assert s["camera"] == "Apple iPhone 15 Pro"
    assert s["lens"].startswith("iPhone 15 Pro back")
    assert (s["aperture"], s["shutter"], s["iso"]) == ("f/1.8", "1/120 s", 400)
    assert s["focal"] == "6.8 mm (24 mm equivalent)"
    assert s["flash"] is False
    assert s["gps"] == {"lat": pytest.approx(34.146019, abs=1e-5),
                        "lon": pytest.approx(-118.142933, abs=1e-5), "alt": 50.1}
    assert (s["w"], s["h"]) == (3024, 4032)  # turned upright (orientation 6)
    assert s["software"] == "18.1"


@pytest.mark.parametrize("bo", ["<", ">"])
def test_jpeg_exif_and_xmp(tmp_path, bo):
    path = _jpeg_with(tmp_path, tiff(**IPHONE, bo=bo), XMP)
    s = exif.summary(exif.read(path))
    _check_iphone(s)
    assert s["caption"] == "Tree & lights" and s["keywords"] == ["Christmas", "Home"]


@pytest.mark.parametrize("version", [0, 1])
def test_heic_exif_and_xmp_items(tmp_path, version):
    path = _heic(tmp_path / "IMG_0589.HEIC", tiff(**IPHONE, bo=">"), XMP, iloc_version=version)
    s = exif.summary(exif.read(path))
    _check_iphone(s)
    assert s["keywords"] == ["Christmas", "Home"]


def test_png_and_tiff(tmp_path):
    block = tiff(**IPHONE)
    png = tmp_path / "shot.png"
    chunk = struct.pack(">I", len(block)) + b"eXIf" + block + b"\x00" * 4
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk + struct.pack(">I", 0) + b"IEND" + b"\x00" * 4)
    _check_iphone(exif.summary(exif.read(png)))
    raw = tmp_path / "scan.tif"
    raw.write_bytes(block)
    _check_iphone(exif.summary(exif.read(raw)))


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + b"\x00" * 4


def test_png_details_after_the_picture_data(tmp_path):
    # eXIf and the XMP iTXt may come after IDAT; hundreds of IDAT chunks are skipped
    itxt = b"XML:com.adobe.xmp\x00\x00\x00\x00\x00" + XMP.encode()
    png = tmp_path / "late.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", b"\x00" * 13)
                    + b"".join(_chunk(b"IDAT", b"\x55" * 64) for _ in range(500))
                    + _chunk(b"eXIf", tiff(**IPHONE)) + _chunk(b"iTXt", itxt)
                    + _chunk(b"IEND", b""))
    s = exif.summary(exif.read(png))
    _check_iphone(s)
    assert s["caption"] == "Tree & lights" and s["keywords"] == ["Christmas", "Home"]


def test_tiff_xmp_in_tag_700(tmp_path):
    ifd0 = [*IPHONE["ifd0"], (0x02BC, 1, XMP.encode())]
    for bo in ("<", ">"):
        dng = tmp_path / f"raw{bo == '<'}.dng"
        dng.write_bytes(tiff(ifd0, IPHONE["exif_ifd"], IPHONE["gps"], bo=bo))
        raw = exif.read(dng)
        assert "XMP" not in raw["exif"]
        s = exif.summary(raw)
        _check_iphone(s)
        assert s["caption"] == "Tree & lights" and s["keywords"] == ["Christmas", "Home"]


def test_little_or_nothing_is_fine(tmp_path):
    bare = _jpeg_with(tmp_path, tiff([(0x010F, 2, "Canon"), (0x0110, 2, "Canon EOS 5D"),
                                      (0x010E, 2, "OLYMPUS DIGITAL CAMERA")]))
    assert exif.summary(exif.read(bare)) == {"camera": "Canon EOS 5D"}  # no "Canon Canon"
    junk = tmp_path / "junk.heic"
    junk.write_bytes(b"\x00\x00\x00\x18ftypheic" + b"\xff" * 40)
    assert exif.read(junk) == {"exif": {}, "xmp": None}
    assert exif.read(tmp_path / "missing.jpg") == {"exif": {}, "xmp": None}
    zero = _jpeg_with(tmp_path, tiff([], gps=[(1, 2, "N"), (2, 5, [(0, 1), (0, 1), (0, 1)]),
                                              (3, 2, "E"), (4, 5, [(0, 1), (0, 1), (0, 1)])]))
    assert "gps" not in exif.summary(exif.read(zero))  # 0,0 = no fix


# ---- the info panel route ------------------------------------------------------------

def test_photo_info_shows_where_only_to_admins(site, tmp_path):  # noqa: F811
    base, app, ids = site
    photo = app.photos.catalog()[ids["josephine.jpg"]]
    with_exif = _jpeg_with(tmp_path, tiff(**IPHONE))
    Path(photo["path"]).write_bytes(with_exif.read_bytes())
    app.places._add("Pasadena, CA", (34.1478, -118.1445), 138000)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    status, info = _get(ben, f"{base}/api/photo/{ids['josephine.jpg']}")
    assert status == 200
    assert info["camera"] == "Apple iPhone 15 Pro" and info["file"] == "josephine.jpg"
    assert info["bytes"] > 0 and info["taken"].startswith("2026-12-05T12:30")
    assert info["gps"]["lat"] == pytest.approx(34.146019, abs=1e-5)
    assert info["place"]["name"] == "Pasadena, CA" and info["place"]["km"] < 2
    assert info["library"] == "iCloud originals (NAS)"
    names = {(f["name"], f["guess"]) for f in info["faces"]}
    assert names == {("Josephine Calloway", False), ("Some Friend", True)}
    # Walt: nothing until shared, then no place and only confirmed names.
    assert _get(walt, f"{base}/api/photo/{ids['josephine.jpg']}")[0] == 404
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{ids['josephine.jpg']}"],
                                           "level": "family"})
    ben(base + "/api/photo-settings", "POST", {"family": True})
    status, info = _get(walt, f"{base}/api/photo/{ids['josephine.jpg']}")
    assert status == 200 and info["camera"] == "Apple iPhone 15 Pro"
    assert "gps" not in info and "place" not in info and info["library"] is None
    assert [f["name"] for f in info["faces"]] == ["Josephine Calloway"]
    assert "guess" not in info["faces"][0]
    assert _get(ben, f"{base}/api/photo/999999")[0] == 404
