"""Between a disc's subtitle pictures and their text: what to show the Mac's text
recognition, and what to make of its answers.

    pages(pictures)                      a whole track's pictures -> what to read
                                         (a Sequence; it's gone over one picture at a time)
    texts(pages, firsts, seconds, lang)  two readings of each -> [(caption, still odd?)]

``pictures`` are what vobsub.py and pgs.py give: dark on white, with a margin. The
recognition doesn't know the note that stands before and after a song's words (it reads
"J", "&" or "¿"), so notes are cut out here and put back later. The end of a line and its
slant are read from the picture too. Everything here would rather leave a doubt than
change a right word.
"""
from __future__ import annotations

import math
import re
import statistics
import unicodedata
import zlib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from PIL import Image

NOTE = "♪"
UNSURE = "\ufffd"  # (stands where a mark couldn't be read)


# ---- the picture --------------------------------------------------------------


@dataclass
class Piece:
    """Ink that hangs together: a letter, a dot, a note."""
    x0: int
    y0: int
    x1: int  # (one past the last)
    y1: int
    runs: list[tuple[int, int, int]]  # (row, from, to)

    @property
    def w(self) -> int:
        return self.x1 - self.x0

    @property
    def h(self) -> int:
        return self.y1 - self.y0


@dataclass
class Line:
    top: int
    bottom: int
    pieces: list[Piece]  # from left to right, without the notes; [] once looked at
    count: int = 0  # how many there were
    before: int = 0  # notes in front of the words
    after: int = 0
    head: str | None = None  # "..." when the line surely begins with it
    tail: str | None = None  # ".", "...", "-" or "--", when it surely ends so


@dataclass
class Page:
    packed: bytes  # the picture without its notes
    size: tuple[int, int]
    small: bool  # letters as small as a DVD's
    lines: list[Line] = field(default_factory=list)
    slanted: bool = False  # all of it

    def _at(self, times: float, how: int) -> Image.Image:
        im = Image.frombytes("L", self.size, zlib.decompress(self.packed))
        return im if times == 1 else im.resize((round(im.width * times), round(im.height * times)), how)

    @property
    def big(self) -> Image.Image:
        """To read with the language's help."""
        return self._at(2 if self.small else 1, Image.BICUBIC)

    @property
    def bigger(self) -> Image.Image:
        """To read letter by letter."""
        return self._at(3 if self.small else 1.5, Image.LANCZOS)


class Again:
    """A page to read once more, at other sizes: "Sí." alone is nothing to the recognition at twice its
    size, but something as it is or with more paper around it."""

    def __init__(self, page: Page):
        self.page = page

    @property
    def big(self) -> Image.Image:
        return self.page._at(1, Image.BICUBIC)

    @property
    def bigger(self) -> Image.Image:
        im = self.page.big
        wide = Image.new("L", (im.width + 120, im.height + 120), im.getextrema()[1])
        wide.paste(im, (60, 60))
        return wide


def ink(im: Image.Image) -> Image.Image:
    """255 where the letters are. (Some discs have grey letters, some a pale box.)"""
    low = im.getextrema()[0]
    cut = min((low + 255) // 2, low + 110) if low < 200 else -1  # (else it's empty)
    return im.point(lambda v: 255 if v <= cut else 0)


def pieces(mask: Image.Image) -> list[Piece]:
    w, h = mask.size
    data = mask.tobytes()
    runs, parent, above = [], [], []

    def root(n: int) -> int:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for y in range(h):
        row, x, here = data[y * w:(y + 1) * w], 0, []
        while (a := row.find(b"\xff", x)) >= 0:
            b = row.find(b"\0", a)
            b = x = w if b < 0 else b
            n = len(runs)
            runs.append((y, a, b))
            parent.append(n)
            here.append(n)
            for m in above:  # (corners touch too)
                if runs[m][1] <= b and runs[m][2] >= a:
                    parent[root(n)] = root(m)
        above = here
    whole: dict[int, list] = {}
    for n, r in enumerate(runs):
        whole.setdefault(root(n), []).append(r)
    return [Piece(min(r[1] for r in p), p[0][0], max(r[2] for r in p), p[-1][0] + 1, p) for p in whole.values()]


def bands(mask: Image.Image) -> list[tuple[int, int]]:
    """The rows each line of text takes."""
    data, w, out, start = mask.tobytes(), mask.width, [], None
    for y in range(mask.height + 1):
        full = y < mask.height and data.find(b"\xff", y * w, (y + 1) * w) >= 0
        if full and start is None:
            start = y
        elif not full and start is not None:
            out.append((start, y))
            start = None
    return out


def amount(mask: Image.Image, y0: int, y1: int) -> list[int]:
    data, w = mask.tobytes(), mask.width
    return [data.count(b"\xff", y * w, (y + 1) * w) for y in range(y0, y1)]


def split(mask: Image.Image, found: list[tuple[int, int]], usual: float) -> list[tuple[int, int]]:
    """Bands as high as two lines are two; bits (an accent, a dot, a comma) belong to the nearest."""
    out: list[tuple[int, int]] = []
    for a, b in found:
        n = round((b - a) / (usual * 1.12)) if b - a > usual * 1.6 else 1
        while n > 1:
            each = (b - a) / n
            lo, hi = int(a + each * 0.7), int(a + each * 1.3)
            many = amount(mask, lo, hi)
            at = lo + min(range(len(many)), key=lambda k: (many[k], abs(lo + k - a - each)))
            out.append((a, at))
            a, n = at, n - 1
        out.append((a, b))
    done: list[tuple[int, int]] = []
    for a, b in out:
        if done and (b - a < usual * 0.45 or done[-1][1] - done[-1][0] < usual * 0.45) \
                and a - done[-1][1] < usual * 0.3 and b - done[-1][0] < usual * 1.6:
            done[-1] = (done[-1][0], b)
        else:
            done.append((a, b))
    return done


def upright(p: Piece, slope: float) -> Piece:
    runs = [(y, a - round((p.y1 - 1 - y) * slope), b - round((p.y1 - 1 - y) * slope)) for y, a, b in p.runs]
    return Piece(min(r[1] for r in runs), p.y0, max(r[2] for r in runs), p.y1, runs)


def note_like(p: Piece, usual: float) -> bool:
    """An eighth note: a solid head at the lower left, a thin stem up from the head's right
    side, and a flag to the right of the stem's top. No letter has all three."""
    if not (usual * 0.6 <= p.h <= usual * 1.35 and p.h * 0.35 <= p.w <= p.h * 1.3):
        return False
    return any(_note(upright(p, slope) if slope else p) for slope in (0, 0.27, 0.36)) or _pair(p)


def _note(p: Piece) -> bool:
    rows: list[list[tuple[int, int]]] = [[] for _ in range(p.h)]
    for y, a, b in p.runs:
        rows[y - p.y0].append((a - p.x0, b - p.x0))
    solid = [r[0] for r in rows[int(p.h * 0.6):] if len(r) == 1 and r[0][1] - r[0][0] >= p.h * 0.24]
    if len(solid) < max(3, p.h * 0.17):
        return False
    left, right = min(a for a, _ in solid), max(b for _, b in solid)
    middle = [min(r) for r in rows[int(p.h * 0.36):int(p.h * 0.6)] if r]  # the stem
    if len(middle) < p.h * 0.12 or any(b - a > (right - left) * 0.5 for a, b in middle):
        return False
    stem = statistics.median((a + b) / 2 for a, b in middle)
    top = [r for r in rows[:int(p.h * 0.55)] if r]
    return left <= p.w * 0.15 and stem > (left + right) / 2 and max(r[-1][1] for r in top) >= stem + p.h * 0.12 \
        and min(r[0][0] for r in top) > left + (right - left) * 0.4


def _pair(p: Piece) -> bool:
    """Two eighth notes under one beam that rises: a head at the lower left, another further up at the
    right, each to the left of its thin stem, and the stems joined only at the top."""
    rows: list[list[tuple[int, int]]] = [[] for _ in range(p.h)]
    for y, a, b in p.runs:
        rows[y - p.y0].append((a - p.x0, b - p.x0))
    if p.w < p.h * 0.8 or not all(rows):
        return False
    wide = lambda r: r[1] - r[0]  # noqa: E731
    apart = [n for n in range(p.h) if len(rows[n]) == 2]
    if not apart or len(apart) < p.h * 0.35 or apart != list(range(apart[0], apart[-1] + 1)) or apart[0] > p.h * 0.55:
        return False
    beam, below = rows[:apart[0]], rows[apart[-1] + 1:]
    if not beam or len(below) < p.h * 0.1 or any(len(r) != 1 for r in beam + below) or max(wide(r[0]) for r in beam) < p.w * 0.4:
        return False
    for side, seen in (0, [rows[n][0] for n in apart] + [r[0] for r in below]), (1, [rows[n][1] for n in apart]):
        thin = min(wide(r) for r in seen)
        stem = max((n for n, r in enumerate(seen) if wide(r) <= thin + p.h * 0.04))  # its lowest thin row
        head = seen[stem + 1:]
        if thin > p.h * 0.2 or len(head) < p.h * 0.12 or max(map(wide, head)) < max(thin * 2, p.h * 0.2) \
                or min(r[0] for r in head) > seen[stem][0] - p.h * 0.07 or max(r[1] for r in head) > seen[stem][1] + p.h * 0.1:
            return False
        if side == 0 and min(r[0] for r in head) > p.w * 0.15:
            return False
    return True


def marks(line: Line, usual: float) -> None:
    """Which dots or dashes the line begins and ends with, when that's certain."""
    ps = line.pieces
    tall = [p for p in ps if p.h >= usual * 0.35]
    if not tall:
        return
    base = statistics.median_low(p.y1 for p in tall)

    def alone(p: Piece) -> bool:  # nothing above it: not an i, a ! or a ?
        return not any(q is not p and q.x0 - usual * 0.12 < p.x1 and q.x1 + usual * 0.12 > p.x0 and q.y1 <= p.y0 + 1 for q in ps)

    def kind(p: Piece) -> str:
        if p.h <= usual * 0.26 and p.w <= usual * 0.26 and abs(p.y1 - base) <= max(1, usual * 0.06) and p.w <= p.h * 1.7 \
                and p.h <= p.w * 1.5 and alone(p):
            return "."
        if p.h <= usual * 0.2 and p.w >= p.h * 1.6 and usual * 0.12 < base - (p.y0 + p.y1) / 2 < usual * 0.5 and alone(p):
            return "-"
        return ""

    def many(seq: list[Piece]) -> str | None:
        first, n, at = kind(seq[0]), 1, seq[0]
        if not first:
            return None
        while n < len(seq) and kind(seq[n]) == first and max(seq[n].x0 - at.x1, at.x0 - seq[n].x1) < usual * 0.35:
            at = seq[n]
            n += 1
        if n == len(seq):
            return None
        return {(".", 1): ".", (".", 3): "...", ("-", 1): "-", ("-", 2): "--"}.get((first, n))

    line.tail = many(ps[::-1])
    if many(ps) == "...":
        line.head = "..."


def leaning(mask: Image.Image) -> tuple[int, float]:
    """(the slope at which the strokes stand upright, how much better than unslanted)."""
    room, best, plain = 40, (0, 0.0), 0.0
    for deg in (0, 6, 9, 12, 15, 18, 21):
        k = math.tan(math.radians(deg))
        up = mask.transform((mask.width + 2 * room, mask.height), Image.AFFINE,
                            (1, -k, k * mask.height / 2 - room, 0, 1, 0), Image.NEAREST)
        w, data = up.width, up.transpose(Image.TRANSPOSE).tobytes()
        h = up.height
        ink_in = [data.count(b"\xff", x * h, (x + 1) * h) for x in range(w)]
        sharp = sum((a - b) ** 2 for a, b in zip(ink_in, ink_in[1:]))
        if deg == 0:
            plain = float(sharp or 1)
        if sharp > best[1]:
            best = (deg, float(sharp))
    return best[0], best[1] / plain


def is_slanted(mask: Image.Image, lines: list[Line], usual: float) -> bool:
    """All of it, as far as can be told. (A word too short to tell doesn't decide.)"""
    sure = 0
    for line in lines:
        parts: list[list[Piece]] = []
        for p in line.pieces:  # stretches of a word or more
            if parts and (p.x0 - parts[-1][-1].x1 < usual * 0.22 or parts[-1][-1].x1 - parts[-1][0].x0 < usual * 2.2):
                parts[-1].append(p)
            else:
                parts.append([p])
        for part in parts:
            if len(part) < 3:
                continue
            box = (min(p.x0 for p in part), line.top, max(p.x1 for p in part), line.bottom)
            deg, gain = leaning(mask.crop(box))
            if deg >= 9 and gain >= 1.12:
                sure += 1
            elif deg <= 6 and gain < 1.05:
                return False
    return sure > 0


def look(im: Image.Image, usual: float, known: tuple[int, int] | None) -> tuple[Page, list[int]]:
    """One picture. ``known``: how high this disc's notes are (None: not known yet, take
    whatever looks like one). Gives the heights of the notes it took out, too."""
    im = im.convert("L")
    mask = ink(im)
    lines = [Line(a, b, []) for a, b in split(mask, bands(mask), usual)]
    for p in sorted(pieces(mask), key=lambda p: p.x0) if lines else []:
        mid = (p.y0 + p.y1) / 2
        min(lines, key=lambda x: max(x.top - mid, mid - x.bottom, 0)).pieces.append(p)

    def note(p: Piece) -> bool:
        return note_like(p, usual) and (known is None or known[0] <= p.h <= known[1])

    def at_edge(ps: list[Piece], step: int) -> tuple[int, Piece] | None:
        """A note at one end: how many of its pieces, and all of it. (A thin stem may be broken.)"""
        whole = found = None
        for n, p in enumerate(ps[::step][:7], 1):
            if whole and (max(p.x0 - whole.x1, whole.x0 - p.x1) > usual * 0.06 or max(p.y0 - whole.y1, whole.y0 - p.y1) > usual * 0.12):
                break
            whole = p if whole is None else Piece(min(p.x0, whole.x0), min(p.y0, whole.y0), max(p.x1, whole.x1),
                                                  max(p.y1, whole.y1), sorted(whole.runs + p.runs))
            if note(whole):
                found = n, whole
        return found

    heights = []
    for line in lines:
        ps, before, after, dash = line.pieces, [], [], []
        if len(ps) > 1 and ps[0].h <= usual * 0.2 and ps[0].w >= ps[0].h * 1.6 and at_edge(ps[1:], 1):
            dash, ps = ps[:1], ps[1:]  # (one of two speakers sings)
        while got := at_edge(ps, 1):
            ps, before = ps[got[0]:], before + [got[1]]
        while got := at_edge(ps, -1):
            ps, after = ps[:-got[0]], after + [got[1]]
        for p in before + after:
            heights.append(p.h)
            around = im.crop((max(0, p.x0 - 2), max(0, p.y0 - 2), min(im.width, p.x1 + 2), min(im.height, p.y1 + 2)))
            paper = around.getextrema()[1]
            for y, a, b in p.runs:  # (only the note itself: a letter may be close)
                im.paste(paper, (max(0, a - 2), max(0, y - 1), min(im.width, b + 2), min(im.height, y + 2)))
                mask.paste(0, (a, y, b, y + 1))
        line.before, line.after, line.pieces = len(before), len(after), dash + ps
        marks(line, usual)
    page = Page(zlib.compress(im.tobytes(), 6), im.size, usual < 40, lines, is_slanted(mask, lines, usual))
    for line in lines:
        line.count, line.pieces = len(line.pieces), []
    return page, heights


def pages(pictures: Sequence[Image.Image]) -> list[Page]:
    """What to read of a track's pictures. All of a track, because its lines are all as high
    and a disc's note looks alike everywhere."""
    heights = [b - a for im in pictures for a, b in bands(ink(im.convert("L"))) if b - a > 6]
    usual = statistics.median(heights) if heights else 30.0
    # (Where lines touch each other, two count as one. The low ones are right.)
    usual = statistics.median([h for h in heights if h < usual * 1.6] or [usual])

    out, notes = [], []
    for im in pictures:
        page, found = look(im, usual, None)
        out.append(page)
        notes.append(found)
    all_notes = [h for found in notes for h in found]
    known = (0, 0)  # (not seen again and again: not surely notes)
    if all_notes:
        mid, room = statistics.median(all_notes), max(2, usual * 0.12)
        if sum(abs(h - mid) <= room for h in all_notes) >= 3:
            known = (mid - room, mid + room)
    for n, found in enumerate(notes):
        if any(not known[0] <= h <= known[1] for h in found):
            out[n] = look(pictures[n], usual, known)[0]
    return out


# ---- the words ----------------------------------------------------------------


LETTERS = {  # besides a to z
    "eng": "éèêëàâäáçñóòôöîïíûüúæœ", "fre": "àâäçéèêëîïôöùûÿæœñ", "spa": "áéíóúüñç", "ita": "àáèéìíîòóùú",
    "por": "áàâãçéêíóôõúü", "ger": "äöüßéèà", "dut": "áàäéèëêíïóöôúüç"}
MARKS = " \n.,;:!?'\"-()[]/&%$£\u20ac#*+=@°ªº♪"
ALONE = {"eng": "aio", "fre": "aàyôojhm", "spa": "aeouyáéóú", "ita": "aeioèéòàì", "por": "aeoàéó", "ger": "o", "dut": "uoéán"}
SAME = {"fra": "fre", "deu": "ger", "nld": "dut"}
CAP = "A-ZÀ-ÖØ-Þ"
LOW = "a-zß-öø-ÿœ"

# A narrow f in slanted letters swallows the space after it. None of these is a word by itself.
AFTER_F = "you|he|she|it|we|they|the|this|that|there|these|those|my|your|his|her|him|our|us|me|them|their|anyone|course|all"


# Letters of other alphabets that look like ours. (Seen when a very short line is read.)
TWINS = str.maketrans("\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0423\u0425\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u043a\u043f\u0442\u0456\u0131\u0130", "ABEKMHOPCTYXaeopcyxknmiiI")


# Spanish: an accent on i is hard to see. These have it always; others when the film has the
# word with it at least as often, except the ones that are words without it, too.
ALWAYS = {bare: bare.translate(str.maketrans("i", "í")) for bare in
          "aqui asi alli ahi dia dias todavia tenia habia habian podia podria podrias queria tendria deberia mio mia pais Paris".split()}
BOTH = set("hacia seria serias varia varias sabia sabias rio rie si mi continua continuo secretaria ti".split())


def foreign(s: str, lang: str) -> int:
    ok = LETTERS.get(lang, "")
    return sum(not (c.isascii() and c.isalnum()) and c not in MARKS and c.lower() not in ok
               and not (c in "¿¡" and lang == "spa") and not (c in "«»" and lang in ("fre", "ita", "spa", "por")) for c in s)


def plain(s: str) -> str:
    """One way to write what can be written in several."""
    for a, b in (("\u201c\u201d\u201e\u201f\u2033\uff02", '"'), ("\u2018\u2019\u201a\u201b\u2032´`\u02bc\uff07", "'"), ("\u2014\u2015", "--"), ("\u2013\u2012\u2010\u2011\u2212", "-"), ("\u00a0\u2009\u202f\t", " "), ("|", "I")):
        for c in a:
            s = s.replace(c, b)
    s = s.replace("\u2026", "...").replace("''", '"')
    s = re.sub(r"\.\s?\.\s?\.(?:\s?\.)*", "...", s)
    s = re.sub(r"(?<!\.)\.\.(?!\.)", "...", s)
    s = re.sub(r"-{2,}", "--", s)
    s = re.sub(r"^\.\.\. (?=\w)", "...", s, flags=re.M)
    s = re.sub(r"^\([d&] (?=[\w\"])", f"({NOTE} ", s, flags=re.M)  # (d Spanish music)
    s = re.sub(r"^[.,] (?=\w)", "", s, flags=re.M)  # (a speck where a note was cut out)
    s = re.sub(r'(?<=")[\^®*_]+$', "", s)
    if s.count('"') % 2:
        s = re.sub(r""""([^"'\n]{1,30})(?<!s)(?<!in)'(?=[\s?.!,]|$)""", r'"\1"', s)  # "oui'
    s = re.sub(r"([\[(]) +| +([\])])", lambda m: m[1] or m[2], s)
    lines = [re.sub(r" {2,}", " ", x).strip() for x in s.split("\n")]
    return "\n".join(re.sub(r"^-(?=[^\s-])", "- ", x) for x in lines if x)


def i_and_l(s: str, lang: str) -> str:
    """In these discs' letters I and l look alike. Only where the other can't be meant."""
    up, lo = CAP, LOW
    s = re.sub(rf"(?<=[{up}])l(?=[{up}])", "I", s)  # KlLL
    s = re.sub(rf"\bl(?=[{up}]{{2}})", "I", s)  # lNSIDE
    s = re.sub(rf"\b(?!Mc|Mac|Fitz|De|Di|La|Le|Van)([{up}]?[{lo}]+)(I+)(?=[{lo}I]*\b)",
               lambda m: m[1] + "l" * len(m[2]), s)  # wiII, heIIo
    s = re.sub(rf"\b([{up}])(I+)(?=[{lo}])(?!i[{lo}]?\b)", lambda m: m[1] + "l" * len(m[2]), s)  # AIl, PIease
    s = re.sub(rf"(?<=[{lo}I])'(?:II|Il|lI)\b", "'ll", s)  # I'II
    s = re.sub(r"\bl(?=[bcdfghjkmnpqrstvwxz])(?!bs?\b)", "I", s)  # ln, ls, lt's
    if lang == "eng":
        s = re.sub(r"(?<!['\w])l(?='(?:m|ll|d|ve|II)\b|(?!['\w]))", "I", s)  # l'm, l
        s = re.sub(r"\bI(?=[aeouy])(?!an\b|ain|ago|o\b|on|owa|ola|os|an')", "l", s)  # Iike no; Iove, Iet
        s = re.sub(r"\bIi(?=[a-z])", "li", s)  # Iike
        s = re.sub(r"\bII(?=[aeiou])", "Il", s)  # IIlegal
    if lang in ("fre", "spa", "ger"):
        s = re.sub(r"\bI(?=[aeouyàâéèêíóúœ])(?!an\b|ain|ago|o\b|on|owa|éna|ouri|ason)", "l", s)  # Ies, Ia
        s = re.sub(r"\bIi(?=[a-z])", "li", s)
    if lang in ("fre", "ita"):
        s = re.sub(r"(?:^|(?<=[.?!\"\[] )|(?<=- )|(?<=\"))(?:II|ll|lI)(?=s? [a-zàéèêy'])", "Il", s, flags=re.M)  # II est
        s = re.sub(r"(?<=[a-zé,] )(?:II|lI|ll|Il)(?=s? [a-zàéèêy'])", "il", s)  # quand iI
    if lang == "fre":
        s = re.sub(rf"(?<![\w'])I'(?=[{lo}{up}])", "l'", s)  # I'ami
        s = re.sub(r"(?<=\bqu')(?:II|lI|ll|Il)(?=s?\b)", "il", s)
    if lang == "spa":
        s = re.sub(rf"(?<=[{lo},] )Il(?=[aeouáéóú])(?!us|eg|ic|eso)", "ll", s)  # me Ilamo
        s = re.sub(r"\b([Dd])e (?=(?:jar(?![dr])|jas|jaba|jad|jando|jam[eo]s?\b|jan\b|j[aeoéó]\b|j[ae]s\b|jen\b))", r"\1e", s)  # de jar
        s = re.sub(r"\b([Ss])i(?=[,.!?;](?!\.\.))", r"\1í", s)  # Si, señor (if is never followed by a mark)
        s = re.sub(rf"\b([EA])I\b(?! [{up}]{{2}})(?<![{up}] [EA]I)", r"\1l", s)  # EI hombre
    return s


def repair(s: str, lang: str) -> str:
    s = i_and_l(plain(s), lang)
    if lang == "eng":
        s = re.sub(rf"\b([Ii]f|of)({AFTER_F}|I(?=[ '])|a(?= ))\b", r"\1 \2", s)
        s = re.sub(r"\b((?:[Dd]o|[Ww]o|[Cc]a|[Dd]id|[Dd]oes|[Ii]s|[Ww]as|[Aa]re|[Ww]ere|[Hh]ave|[Hh]as|[Hh]ad|"
                   r"(?:[CcWw]|[Ss]h)ould|[Aa]i)n)it\b", r"\1't", s)  # donit
        s = re.sub(r"\bIII(?= [a-z])", "I'll", s)
        s = re.sub(r"(?<=[a-z])[iI ]+(?=\d0s\b)", " '", s) if re.search(r"[a-z][iI]+\d0s\b", s) else s
        s = re.sub(r"\A([Ii])t(?= you [a-z])", r"\1f", s)  # it you hurry
        s = re.sub(r"\bOn(?=, (?:no|my|God|yes|yeah|well)\b)", "Oh", s)
        s = re.sub(r"^/ (?=[a-z])", "I ", s, flags=re.M)  # / made
        s = re.sub(r'^" (?=(?:wanna|gotta|am|was|have|had|do|did|don\'t|didn\'t|can|can\'t|could|want|know|think|thought|love|need)\b)', '"I ', s, flags=re.M)
        s = re.sub(r"\b(Part|Volume|Vol\.|Chapter|Act) Il\b", r"\1 II", s)
    if lang == "fre":
        s = re.sub(r"(?<![\w'])l(?= y (?:a|avait|aura|eut)\b)", "Il", s)  # "l y a
        s = re.sub(r"\bEn bien(?=,)", "Eh bien", s)
    if lang == "spa":
        s = re.sub(r"\bOn(?=, )", "Oh", s)
        s = re.sub(r"^((?:- ?|<i>|\")*)gual(?=,? )", r"\1Igual", s, flags=re.M)
    s = re.sub(rf'^" (?=[¿¡]?[{CAP}])', '"', s, flags=re.M)  # " Before"
    s = re.sub(rf"(?<=[{LOW}][.?!])(?=[{CAP}][{LOW}])", " ", s)  # done.Now
    s = re.sub(rf"(?<=[{LOW}]),(?=[{CAP}{LOW}])", ", ", s)
    return s


def expected(line: str) -> int:
    """How many pieces of ink a line would have, if no letters touched."""
    s = line.replace(" ", "")
    return len(s) + sum(c in "ij!?:;=\"%¿¡äëïöüÿÄËÏÖÜáéíóúàèìòùâêîôûñãõÁÉÍÓÚÀÈÙÂÊÎÔÛÑ" for c in s) + sum(c in "äëöüÿÄËÏÖÜ%" for c in s)


def fits(page: Page, s: str, touching: float = 1.0) -> float:
    """How far a reading is from the amount of ink, as a share of it. ``touching``: how many
    pieces this film's letters make for each one they should (some touch each other)."""
    want, have = sum(line.count for line in page.lines), sum(expected(x) for x in s.replace(NOTE, "").split("\n")) * touching
    return abs(want - have) / max(want, 4)


def ends(page: Page, s: str) -> str:
    """The dots and dashes at a line's ends as they are in the picture, and the notes."""
    lines, real = s.split("\n") if s else [], [x for x in page.lines if x.count]
    if len(lines) != len(real):
        if len(page.lines) == 1 or not lines:
            real = page.lines[:1]
            lines = [" ".join(lines)] if lines else []
        else:
            first, last = page.lines[0], page.lines[-1]
            return (NOTE * first.before + " " if first.before else "") + s + (" " + NOTE * last.after if last.after else "")
    done = iter(lines)
    out = []
    for line in page.lines:
        x = next(done, "") if line.count else ""
        if x and line.tail and re.search(r"[\w\"')\]]\s?[.-]*$", x):
            x = re.sub(r"\s?[.-]*$", "", x) + line.tail
        if x and line.head and not x.startswith("..."):
            x = line.head + re.sub(r"^[.\s]+", "", x)
        dash = "- " if line.before and x.startswith("- ") else ""
        x = dash + " ".join(filter(None, (NOTE * line.before, x[len(dash):], NOTE * line.after)))
        if x:
            out.append(x)
    return "\n".join(out)


def odd(page: Page, s: str, other: str, lang: str, touching: float = 1.0) -> bool:
    """Does it still look wrong?"""
    if not s:
        return any(line.count for line in page.lines)
    if foreign(s, lang) or len([x for x in s.split("\n")]) != len(page.lines):
        return True
    if re.search(r"^[&#*] | [&#*]$", s, re.M):  # (a note of a kind that isn't known here)
        return True
    for w in re.findall(r"(?<![\w'-])[^\W_]+(?:'[^\W_]+)*", s):
        if re.search(rf"[{LOW}][{CAP}]", w) and not re.match(r"(?:Mc|Mac|De|Di|Du|La|Le|Van|Fitz|O'|D'|L')[A-Z]|[ldjmnstcLDJMNSTC]'|[Qq]u'|\w+'[A-Z]", w):
            return True
        if re.search(r"[A-Za-z]\d|\d[A-Za-z]", w) and not re.fullmatch(r"(?i)\d+[a-zªº]{1,3}|[A-Z]{1,3}\d+|\d+h\d+", w):
            return True
        if len(w) == 1 and w.isalpha() and w.islower() and w not in ALONE.get(lang, w):
            return True
        if len(w) > 1 and w.isalpha() and w.islower() and not re.search(r"[aeiouyàâäáéèêëíìîïóòôöõúùûüœæ]", w) and not re.fullmatch(r"[hmszrpftwgbckx]+|\w+'\w+|vs|mr|dr|ltd|km|cm|kg|ml|st|nd|rd|th", w):
            return True
    if s.count("[") != s.count("]") or s.count("(") != s.count(")"):
        return False if s.count("[") + s.count("(") > s.count("]") + s.count(")") else True
    return fits(page, s, touching) > 0.3 and letters(s) != letters(other)


def letters(s: str) -> str:
    return "".join(c for c in s.lower() if c.isalnum())


def word(s: str) -> str:
    return re.sub(r"^\W+|\W+$", "", s)


def bare(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))


class Words(Counter):
    """The words a film uses, as far as both readings agree on them."""

    def like(self, s: str) -> str | None:
        """The one that looks like this one where I, l, i and 1 look alike."""
        if not hasattr(self, "_like"):
            self._like: dict[str, str] = {}
            for w, _ in self.most_common():
                self._like.setdefault(self.shape(w), w)
        return self._like.get(self.shape(s))

    @staticmethod
    def shape(s: str) -> str:
        return re.sub("[Il1i]", "l", s)

    def with_accent(self, s: str) -> str | None:
        if len(s) < 4 or s.lower() in BOTH:
            return None
        ways = [s[:n] + "í" + s[n + 1:] for n, c in enumerate(s) if c == "i"]
        return next((w for w in ways if self[w] and self[w] >= self[s]), None)

    def accented(self, s: str) -> str | None:
        return next((w for w, _ in self.most_common() if bare(w) == bare(s)), None)

    def around(self, before: str, after: str) -> str | None:
        """The one with an apostrophe between these two, or almost."""
        for w, _ in self.most_common():
            x, mark, y = w.partition("'")
            if mark and y and before in (x, x + "i", x + "I") and (
                    after in (y, "i" + y, "I" + y) or after == {"t": "i", "ll": "l"}.get(y)):
                return w
        return None


def familiar(s: str, lang: str, known: Words) -> str:
    """A word that's strange here, made one that this film uses."""
    shouted = any(len(w) > 3 and w.isupper() for w in map(word, s.split()))

    def one(m: re.Match) -> str:
        whole, w = m[0], word(m[0])
        if lang == "eng" and re.match("[Il1]l", w) and known[w[1:]] > 1:
            return whole.replace(w, "I " + w[1:])  # llike
        if lang == "spa" and "i" in w and w.isascii():
            better = ALWAYS.get(w) or ALWAYS.get(w.lower(), "").capitalize() or known.with_accent(w)
            if better:
                return whole.replace(w, better)
        if not w or known[w]:
            return whole
        if re.fullmatch("[A-Z][OSCVWXZN]{1,2}", w) and known[w.capitalize()] and not shouted:
            return whole.replace(w, w.capitalize())  # NO (o and O have one shape)
        at = [n for n, c in enumerate(w) if foreign(c, lang)]
        if at:  # (an apostrophe is read as a letter with odd accents)
            better = bare(w) if known[bare(w)] and len(at) * 3 <= len(w) else known.around(w[:at[0]], w[at[-1] + 1:])
            if not better:  # at a word's end or beginning: a quotation mark, nearly always
                n = next(n for n, c in enumerate(whole) if foreign(c, lang))
                if all(foreign(c, lang) or c in "iI" for c in whole[n:]):
                    stem = whole[:n].rstrip("iI")
                    right = None if known[word(stem)] else known.accented(word(whole[:n]))  # (así)
                    return (stem.replace(word(stem), right) if right and word(stem) else stem) + '"' + UNSURE
                n = next((n for n, c in enumerate(whole) if not foreign(c, lang) and c not in "iI¿"), 0)
                if n and n >= at[0] and not foreign(whole[n:], lang):
                    return UNSURE + '"' + whole[n:]
        else:
            better = known.like(w) if re.search("[Il1]", w) else None
        return whole.replace(w, better) if better else whole
    s = re.sub(r"\S+", one, s).replace(' "' + UNSURE, '"' + UNSURE)
    return s


def settle(a: str, b: str, known: Words) -> tuple[str, bool]:
    """One caption out of two readings that differ, by the words the rest of the film uses.
    (caption, sure?)"""
    x, y = re.split(r"(\s+)", a), re.split(r"(\s+)", b)
    if x[1::2] == y[1::2] and [bool(word(s)) for s in x[::2]] == [bool(word(s)) for s in y[::2]]:
        sure = True
        for n in range(0, len(x), 2):
            v, w = word(x[n]), word(y[n])
            if v == w:
                continue
            begins = n == 0 or x[n - 1] == "\n" or x[n - 2][-1:] in tuple('.?!:"-')
            if begins and v[1:] == w[1:] and {v[0], w[0]} in ({"l", "J"}, {"l", "T"}):  # l'insiste, Te creo
                better = w[0] != "l"
            elif v.lower() == w.lower():  # (large or small: s and S have one shape)
                better = known[w] > 0 and not known[v] and v[1:] != w[1:]
            elif bare(v) == bare(w):  # an accent is overlooked more often than made up
                better = len([c for c in w if not c.isascii()]) > len([c for c in v if not c.isascii()])
            else:
                kv, kw = known[v], known[w]
                if not kv and not kw and v.isupper() and w.isupper():
                    kv, kw = known[v.capitalize()], known[w.capitalize()]
                better = kw > kv * 3
                sure = sure and (better or kv > kw * 3)
                if {v.lower(), w.lower()} == {"no", "on"} and v in a.split("\n")[-1][:3]:  # (a "No." by itself)
                    better, sure = w.lower() == "no", True
            if better:
                x[n] = y[n]
        return "".join(x), sure
    p, q = (sum(not known[word(w)] for w in s if word(w)) for s in (x[::2], y[::2]))
    return (b if q < p else a), p != q


def quoted(s: str, other: str) -> str:
    """A quotation mark that has no partner gets it back, when one of the readings has
    something like it at a word's edge."""
    if s.count('"') % 2 == 0:
        return s
    x, y = re.split(r"(\s+)", s), other.split()
    y = y if len(y) == len(x[::2]) else x[::2]
    opens = next(w for w in x[::2] if '"' in w).lstrip("-¿¡([").startswith('"')  # else it's the first one that's missing
    for n, w in reversed(list(enumerate(y))) if opens else enumerate(y):
        mine = x[2 * n]
        if not word(mine) or '"' in mine and (opens or mine[0] == '"'):
            continue
        for seen in (w, mine):
            if opens and (m := re.search(r"""\w([.,!?]*)["*'^]+([.,!?]*)$""", seen)) and not re.search(r"(?:s|in)'$", seen):
                x[2 * n] = re.sub(r"\W+$", "", mine) + m[1] + '"' + m[2]
                return "".join(x).replace("\"'", '"')
            if not opens and re.match(r"""["*'^]\w""", seen) and not re.match(r"'(?:\d|[a-z]{1,4}\b)", seen):
                x[2 * n] = '"' + re.sub(r"^\W+", "", mine)
                return "".join(x)
    return s


def within(few: list[str], many: list[str]) -> bool:
    rest = iter(many)
    return all(w in rest for w in few)


def text(page: Page, first: str, second: str, lang: str, known: Words | None = None,
         touching: float = 1.0) -> tuple[str, bool]:
    """The caption of a picture, from its two readings (``big`` and ``bigger``): lines with
    \\n between, "" for nothing. True if it still looks wrong."""
    lang, known = SAME.get(lang, lang), known if known is not None else Words()
    first, second = (familiar(plain(s).translate(TWINS), lang, known) for s in (first, second))
    strange = [foreign(plain(s), lang) for s in (first, second)]
    a, b = (ends(page, repair(s, lang)) for s in (first, second))
    has_ink = any(line.count for line in page.lines)
    real = sum(line.count > 0 for line in page.lines)
    strange = [n + 2 * (len(s.split("\n")) < real) for n, s in zip(strange, (first, second))]  # (a line left out)
    empty = [has_ink and not letters(s) for s in (a, b)]
    sure = True
    if (empty[1], strange[1]) < (empty[0], strange[0]):
        best, other = b, a
    elif (empty[0], strange[0]) < (empty[1], strange[1]):
        best, other = a, b
    else:
        best, other, sure = a, b, not strange[0]
        if [word(w) for w in a.split()] != [word(w) for w in b.split()]:
            p, q = ([w for x in s.split() if (w := word(x))] for s in (a, b))
            more = abs(expected(a) - expected(b))
            by_ink = [fits(page, s, touching) for s in (a, b)]
            if more >= 2 and abs(by_ink[0] - by_ink[1]) > 0.04 and min(by_ink) < 0.12:  # (words left out)
                best, other = (a, b) if by_ink[0] < by_ink[1] else (b, a)
            elif len(p) != len(q) and (within(p, q) or within(q, p)):
                best, other = (a, b) if len(p) > len(q) else (b, a)
            elif p != q:
                best, sure = settle(a, b, known)
    best = quoted(best, other)
    doubt = not sure or odd(page, best, other, lang, touching)
    best = best.replace(UNSURE, "")
    if best and page.slanted:
        best = f"<i>{best}</i>"
    return best, doubt


def texts(pages: list[Page], firsts: list[str], seconds: list[str], lang: str) -> list[tuple[str, bool]]:
    """A whole track's captions."""
    known = Words()  # the words both readings agree on
    shares = []
    for page, a, b in zip(pages, firsts, seconds):
        a, b = (repair(s, SAME.get(lang, lang)) for s in (a, b))
        if [word(w) for w in a.split()] == [word(w) for w in b.split()]:
            known.update(word(w) for w in a.split())
            if len(a) > 12:
                shares.append(sum(line.count for line in page.lines) / expected(a.replace("\n", "")))
    touching = statistics.median(shares) if shares else 1.0
    return [text(p, a, b, lang, known, touching) for p, a, b in zip(pages, firsts, seconds)]
