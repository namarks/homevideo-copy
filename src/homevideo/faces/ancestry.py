"""Bring a family tree exported from Ancestry (a GEDCOM file) into faces.db.

Ancestry: Trees > (tree) > More > Tree settings > Export tree > Export >
Download your GEDCOM file. The download is a zip holding one ``.ged`` file;
either can be given here.

What happens:

- Every Ancestry person is matched to a person already on the site, or added.
  Matching never trusts a name alone when it could be someone else: people
  are matched by first name (Walt = Walter, Ben = Benjamin), surname (birth
  or married), birth year, and above all by relationship: once Ben is
  matched, "the mother of Ben" on Ancestry and on the site must be the same
  person even if one says Josephine Ruth Ellsworth and the other Josephine Calloway.
  When an Ancestry person could be one of several site people, nobody is
  added for them: the dry run lists them and ``--match``/``--new`` decides.
- Details fill in only what the site leaves blank (full name, birth name,
  other names, sex, born, died). A site value that disagrees is kept and
  listed as a conflict. Other NAME lines (TYPE married/aka, _MARNM) become
  other names; the main Ancestry name becomes the birth (maiden) name when
  the site knows the person by a different surname that isn't a spouse's.
  First, middle and last name fill blank name parts and rebuild the full
  name; NICK or a quoted name fills the nickname. Birth
  and death places and the Ancestry sources go into the person's notes.
- Families: Ancestry's couples and children become family links, joined to
  the families the site already has (a missing second parent joins the
  existing family; nobody gets a third parent or becomes their own ancestor).
  Nothing on the site is removed.
- Everything is written in one batch, so ``FaceStore.undo(batch)`` (or
  ``--undo`` with the record file) takes it all back. New people are added
  with a ``person_history`` row whose "before" is unnamed and hidden, so
  undo hides them again.

The default is a dry run against a throwaway copy of the database (upgraded like the real one): it runs
the very same writes and reports what they would do, then throws the copy
away. ``apply`` backs up faces.db (SQLite backup API, safe with WAL) first.
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import tempfile
import time
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .family import ENDED_KINDS, NAME_PARTS, _row, full_name_of, split_names
from .labels import holders_of, plain_sql
from .store import FaceStore, name_key

# ------------------------------------------------------------------ GEDCOM reading

LINE = re.compile(r"^\s*(\d+)\s+(?:(@[^@]+@)\s+)?(\S+)(?:\s(.*))?$")
MONTHS = {m: i + 1 for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
APPROX = re.compile(r"\b(abt|about|est|estimated|cal|calculated|circa|ca|c|bef|before|aft|"
                    r"after|bet|between|from|to|around)\b\.?", re.I)


@dataclass
class Node:
    level: int
    tag: str
    value: str = ""
    xref: str = ""
    children: list["Node"] = field(default_factory=list)

    def first(self, tag: str) -> "Node | None":
        return next((c for c in self.children if c.tag == tag), None)

    def all(self, tag: str) -> list["Node"]:
        return [c for c in self.children if c.tag == tag]

    def get(self, tag: str) -> str:
        node = self.first(tag)
        return node.value if node else ""

    def walk(self):
        for c in self.children:
            yield c
            yield from c.walk()


def read_text(path: Path) -> str:
    """The GEDCOM text from a .ged file or the zip Ancestry downloads."""
    path = Path(path).expanduser()
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".ged")]
            if not names:
                raise ValueError(f"no .ged file inside {path}")
            raw = z.read(names[0])
    else:
        raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def parse(text: str) -> list[Node]:
    """Level-0 records, with CONC/CONT folded into their values."""
    roots: list[Node] = []
    stack: list[Node] = []
    for raw in text.splitlines():
        m = LINE.match(raw)
        if not m:
            continue
        level, xref, tag, value = int(m[1]), m[2] or "", m[3].upper(), m[4] or ""
        if tag in ("CONC", "CONT") and stack:
            parent = stack[-1] if stack[-1].level == level - 1 else None
            parent = parent or next((n for n in reversed(stack) if n.level == level - 1), None)
            if parent is not None:
                parent.value += ("\n" if tag == "CONT" else "") + value
            continue
        node = Node(level, tag, value, xref)
        while stack and stack[-1].level >= level:
            stack.pop()
        if stack:
            stack[-1].children.append(node)
        else:
            roots.append(node)
        stack.append(node)
    return roots


def gedcom_date(text: str) -> tuple[str, bool]:
    """('1880-08-05', approx) from GEDCOM/Ancestry dates: '5 Aug 1880',
    'abt 1870', 'About 1950', 'Feb 1860', 'BET 1900 AND 1905' (first year,
    approx). ('', False) when there is no year."""
    text = (text or "").strip()
    if not text or text.startswith("("):
        return "", False
    approx = bool(APPROX.search(text))
    if re.search(r"\b(and|-)\b", text, re.I) and approx is False:
        approx = True
    words = re.findall(r"[A-Za-z]+|\d+", text)
    day = month = year = None
    for i, w in enumerate(words):
        lw = w.lower()[:3]
        if w.isdigit() and len(w) == 4:
            year = int(w)
            # the month and day just before this year
            if i >= 1 and words[i - 1].lower()[:3] in MONTHS:
                month = MONTHS[words[i - 1].lower()[:3]]
                if i >= 2 and words[i - 2].isdigit() and len(words[i - 2]) <= 2:
                    day = int(words[i - 2])
            break
        if lw in MONTHS:
            continue
    if year is None:
        return "", False
    out = f"{year:04d}"
    if month:
        out += f"-{month:02d}"
        if day and 1 <= day <= 31:
            out += f"-{day:02d}"
    return out, approx


@dataclass
class Person:
    xref: str
    given: str = ""
    surname: str = ""
    sex: str = ""
    born: str = ""
    born_approx: bool = False
    born_place: str = ""
    died: str = ""
    died_approx: bool = False
    died_place: str = ""
    baptized: str = ""
    living: bool = False
    suffix: str = ""  # "Jr"
    nickname: str = ""
    birth_name: str = ""  # only from an explicit "2 TYPE birth"
    other_names: list[str] = field(default_factory=list)  # married names, aka
    famc: list[tuple[str, str]] = field(default_factory=list)  # (family, child kind)
    fams: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    media: list[str] = field(default_factory=list)

    @property
    def full(self) -> str:
        return " ".join(x for x in (self.given, self.surname, self.suffix) if x)

    @property
    def label(self) -> str:
        years = "-".join(x for x in (self.born[:4], self.died[:4] or (
            "Living" if self.living else "")) if x)
        return f"{self.full or '(no name)'}" + (f" ({years})" if years else "")


@dataclass
class Family:
    xref: str
    parents: list[str] = field(default_factory=list)
    children: list[tuple[str, str]] = field(default_factory=list)
    married: bool = False
    since: str = ""
    divorced: bool = False
    until: str = ""


@dataclass
class Media:
    xref: str
    title: str = ""
    url: str = ""
    form: str = ""
    date: str = ""
    people: list[str] = field(default_factory=list)


@dataclass
class Tree:
    people: dict[str, Person]
    families: dict[str, Family]
    media: dict[str, Media]
    source_id: str = ""  # which tree this is (Ancestry's tree id); '' = unknown


def _kind(value: str) -> str:
    v = (value or "").strip().lower()
    return {"adopted": "adopted", "step": "step", "foster": "foster"}.get(v, "")


def _clean_name(text: str) -> str:
    text = text.replace('"', " ").replace("“", " ").replace("”", " ")
    return " ".join(text.split())


QUOTED = re.compile(r'["“”]([^"“”]+)["“”]')


def _name_parts(name: Node) -> tuple[str, str, str, str]:
    """(given, surname, suffix, nickname). A nickname comes from NICK or from
    quotes in the name (Mary "Molly" Tolliver)."""
    given = name.get("GIVN")
    surname = name.get("SURN")
    suffix = name.get("NSFX")
    if not (given or surname):
        m = re.match(r"^(.*?)/(.*?)/(.*)$", name.value)
        if m:
            given, surname = m[1], m[2]
            suffix = suffix or m[3]
        else:
            given = name.value
    nick = name.get("NICK").strip()
    q = QUOTED.search(given)
    if q:
        nick = nick or q[1]
        given = QUOTED.sub(" ", given)
    return (_clean_name(given), _clean_name(surname), _clean_name(suffix),
            _clean_name(nick))


def _names(p: Person, nodes: list[Node]) -> None:
    """The person's name, plus birth/married/aka names. The main name is the
    first untyped (or TYPE birth) NAME; every other NAME, and each _MARNM
    (married surname), becomes another name."""
    typed = [(n, n.get("TYPE").strip().lower()) for n in nodes]
    main = next((n for n, t in typed if t in ("", "birth")), nodes[0] if nodes else None)
    others = []
    for n, t in typed:
        given, surname, suffix, nick = _name_parts(n)
        full = " ".join(x for x in (given, surname, suffix) if x)
        if n is main:
            p.given, p.surname, p.suffix, p.nickname = given, surname, suffix, nick
            if t == "birth":
                p.birth_name = full
        elif t == "birth" and not p.birth_name:
            p.birth_name = full
        elif full:
            others.append(full)
        for m in n.all("_MARNM"):
            sur = _clean_name(m.value)
            if sur:
                others.append(" ".join(x for x in (given, sur) if x))
    keys = {name_key(p.full), name_key(p.birth_name)}
    for o in others:
        if name_key(o) not in keys:
            keys.add(name_key(o))
            p.other_names.append(o)


def load(path: Path) -> Tree:
    roots = parse(read_text(path))
    sources = {r.xref: (r.get("TITL") or r.get("ABBR") or "").strip()
               for r in roots if r.tag == "SOUR" and r.xref}
    people: dict[str, Person] = {}
    families: dict[str, Family] = {}
    media: dict[str, Media] = {}
    for r in roots:
        if r.tag == "OBJE" and r.xref:
            f = r.first("FILE")
            title = r.get("TITL") or (f.get("TITL") if f else "")
            form = (f.get("FORM") if f else "") or r.get("FORM")
            media[r.xref] = Media(r.xref, _clean_name(title), (f.value if f else "").strip(),
                                  form.strip().lower(), r.get("DATE"))
    for r in roots:
        if r.tag == "INDI" and r.xref:
            p = Person(r.xref)
            _names(p, r.all("NAME"))
            p.sex = {"M": "M", "F": "F"}.get(r.get("SEX").strip().upper()[:1], "")
            for tag, attr in (("BIRT", "born"), ("DEAT", "died")):
                ev = r.first(tag)
                if ev is not None:
                    d, approx = gedcom_date(ev.get("DATE"))
                    setattr(p, attr, d)
                    setattr(p, f"{attr}_approx", approx)
                    setattr(p, f"{attr}_place", _clean_name(ev.get("PLAC")))
            bap = r.first("CHR") or r.first("BAPM")
            if bap is not None:  # a baptism is not a birth: notes only
                bits = [b for b in (bap.get("DATE").strip(), _clean_name(bap.get("PLAC")))
                        if b]
                p.baptized = " in ".join(bits) if bits else "yes"
            p.living = r.first("DEAT") is None and bool(p.born) and int(p.born[:4]) > 1915
            for c in r.all("FAMC"):
                kind = _kind(c.get("PEDI")) or _kind(c.get("_FREL")) or _kind(c.get("_MREL"))
                p.famc.append((c.value.strip(), kind))
            p.fams = [c.value.strip() for c in r.all("FAMS")]
            for n in r.walk():
                if n.tag == "SOUR" and n.value.startswith("@"):
                    title = sources.get(n.value.strip(), "")
                    if title and title not in p.sources:
                        p.sources.append(title)
                if n.tag == "OBJE" and n.value.startswith("@"):
                    x = n.value.strip()
                    if x not in p.media:
                        p.media.append(x)
                    if x in media and r.xref not in media[x].people:
                        media[x].people.append(r.xref)
            people[r.xref] = p
    for r in roots:
        if r.tag == "FAM" and r.xref:
            f = Family(r.xref)
            for tag in ("HUSB", "WIFE"):
                for n in r.all(tag):
                    if n.value.strip() in people:
                        f.parents.append(n.value.strip())
            for n in r.all("CHIL"):
                x = n.value.strip()
                if x not in people:
                    continue
                kind = _kind(n.get("_FREL")) or _kind(n.get("_MREL")) or next(
                    (k for fx, k in people[x].famc if fx == r.xref), "")
                f.children.append((x, kind))
            marr = r.first("MARR")
            if marr is not None:
                f.married = True
                f.since = gedcom_date(marr.get("DATE"))[0]
            div = r.first("DIV")
            if div is not None:
                f.divorced = True
                f.until = gedcom_date(div.get("DATE"))[0]
            families[r.xref] = f
    return Tree(people, families, media, _source_id(roots))


def _source_id(roots: list[Node]) -> str:
    """A stable name for the exported tree, so ids remembered from one tree are
    never used for another: Ancestry's HEAD carries the tree (``SOUR`` >
    ``_TREE`` with its ``RIN`` number). '' when the file doesn't say."""
    head = next((r for r in roots if r.tag == "HEAD"), None)
    if head is None:
        return ""
    # HEAD > SOUR > _TREE (Ancestry), or HEAD > _TREE.
    tree = next((n for n in head.walk() if n.tag == "_TREE"), None)
    if tree is not None:
        rin = tree.get("RIN") or tree.get("_ID")
        if rin or tree.value:
            return f"tree:{(rin or tree.value).strip()}"
    return ""


# ------------------------------------------------------------------ matching

NICKNAMES = [
    {"abigail", "abby", "gail"}, {"albert", "al", "bert"}, {"alexander", "alex", "sandy"},
    {"andrew", "andy", "drew"}, {"ann", "anna", "anne", "annie"},
    {"anthony", "tony"}, {"barbara", "barb", "babs"}, {"benjamin", "ben", "benny"},
    {"catherine", "katherine", "kathryn", "kate", "kathy", "cathy", "katie"},
    {"charles", "charlie", "chuck"}, {"christopher", "chris", "kit"}, {"daniel", "dan", "danny"},
    {"david", "dave", "davy"}, {"deborah", "debra", "deb", "debbie"},
    {"donald", "don", "donnie"}, {"dorothy", "dot", "dottie", "dolly"},
    {"edward", "ed", "eddie", "ted", "ned"}, {"eleanor", "ellie", "nell", "nora"},
    {"elizabeth", "liz", "beth", "betty", "eliza", "lisa"}, {"ellen", "ellie", "helen"},
    {"eugene", "gene"}, {"florence", "flo", "flossie"}, {"francis", "frank", "frankie"},
    {"frederick", "fred", "freddie"}, {"gerald", "gerard", "jerry"}, {"gertrude", "trudy"},
    {"harold", "hal", "harry"}, {"henry", "hank", "harry"},
    {"jacob", "jake"}, {"james", "jim", "jimmy", "jamie"}, {"john", "jack", "johnny", "jon"},
    {"joseph", "joe", "joey"}, {"judith", "judy"}, {"lawrence", "larry"},
    {"leonard", "len", "lenny"},
    {"margaret", "peggy", "maggie", "meg", "marge", "margie"},
    {"michael", "mike", "mikey", "mick"},
    {"nathaniel", "nathan", "nate", "nat"},
    {"nicholas", "nick", "nicky"},
    {"patricia", "pat", "patty", "trish"}, {"peter", "pete"}, {"raymond", "ray"},
    {"rebecca", "becky"}, {"richard", "rick", "dick", "rich"},
    {"robert", "bob", "rob", "bobby", "robbie"}, {"ronald", "ron", "ronnie"},
    {"samuel", "sam", "sammy"}, {"stanley", "stan"}, {"stephen", "steven", "steve", "stevie"},
    {"susan", "suzanne", "sue", "susie"}, {"theodore", "ted", "teddy"},
    {"thomas", "tom", "tommy"}, {"timothy", "tim"}, {"virginia", "ginny"},
    {"walter", "walt", "wally"}, {"william", "bill", "will", "billy", "willie"},
]
_NICK = {}
for group in NICKNAMES:
    for n in group:
        _NICK.setdefault(n, set()).update(group)


def _tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    return [t for t in re.split(r"[^a-z]+", text) if t]


def given_match(a: str, b: str) -> bool:
    """Same first name: equal, a known nickname, or one starting the other (3+ letters)."""
    if not a or not b:
        return False
    if a == b or b in _NICK.get(a, ()):
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 3 and long_.startswith(short)


@dataclass
class SitePerson:
    id: int
    name: str
    full_name: str
    nickname: str
    born: str
    born_approx: int
    in_tree: bool
    birth_name: str = ""
    other_names: list[str] = field(default_factory=list)

    def all_names(self) -> list[str]:
        return [self.name, self.full_name, self.birth_name, *self.other_names]

    def firsts(self) -> list[str]:
        out = []
        for text in (*self.all_names(), self.nickname):
            toks = _tokens(text)
            if toks and toks[0] not in out:
                out.append(toks[0])
        return out

    def surnames(self) -> list[str]:
        out = []
        for text in self.all_names():
            toks = _tokens(text)
            if len(toks) > 1 and toks[-1] not in out:
                out.append(toks[-1])
        return out


def _years_conflict(a: str, a_approx: bool, b: str, b_approx: int) -> bool:
    if not a or not b:
        return False
    slack = 2 if (a_approx or b_approx) else 1
    return abs(int(a[:4]) - int(b[:4])) > slack


def name_score(p: Person, s: SitePerson, married: list[str]) -> int:
    """How well an Ancestry person and a site person agree on name and birth year.
    0 = can't be them (first names differ, or birth years too far apart)."""
    given = _tokens(p.given)
    nick = _tokens(p.nickname)[:1]
    if not given or not any(given_match(g, f) for g in given[:1] + nick for f in s.firsts()):
        # A site person known by a middle name ("Lorna" for Imogen Lorna) is a weak match.
        if not given or not any(given_match(g, f) for g in given[1:] for f in s.firsts()):
            return 0
        score = 1
    else:
        score = 2
    if _years_conflict(p.born, p.born_approx, s.born, s.born_approx):
        return 0
    sur = _tokens(p.surname)
    sur = sur[-1] if sur else ""
    site_sur = s.surnames()
    if sur and sur in site_sur:
        score += 2
    elif any(m in site_sur for m in married):
        score += 2
    elif site_sur:
        score -= 1  # a different surname, birth or married
    if p.born and s.born:
        score += 2
    if {name_key(n) for n in (p.full, p.birth_name, *p.other_names) if n} & {
            name_key(n) for n in s.all_names() if n}:
        score += 1
    return max(score, 0)


# ------------------------------------------------------------------ the plan


@dataclass
class Plan:
    matches: dict[str, tuple[int, str]] = field(default_factory=dict)  # xref -> (id, how)
    held: dict[str, list[int]] = field(default_factory=dict)  # xref -> candidates
    new: list[str] = field(default_factory=list)


def _site_people(store: FaceStore, db) -> dict[int, SitePerson]:
    tree_ids = set()
    _fams, parents, children = store._graph(db)
    for f in parents:
        tree_ids |= set(parents[f]) | {c for c, _ in children[f]}
    out = {}
    # (By the name itself: someone told apart from a namesake by a birth year in
    # their label is still matched by what they are called.)
    for row in db.execute(f"""SELECT id, {plain_sql(db)} AS name FROM person WHERE name <> ''
                              AND merged_into IS NULL"""):
        info = store._info(db, row["id"])
        if info["kind"] == "pet":
            continue
        out[row["id"]] = SitePerson(row["id"], row["name"], info["full_name"],
                                    info["nickname"], info["born"], info["born_approx"],
                                    row["id"] in tree_ids, info.get("birth_name", ""),
                                    split_names(info.get("other_names", "")))
    return out


def _site_relatives(store: FaceStore, db) -> dict[int, dict[str, set[int]]]:
    _fams, parents, children = store._graph(db)
    rel: dict[int, dict[str, set[int]]] = {}

    def add(a, kind, b):
        rel.setdefault(a, {}).setdefault(kind, set()).add(b)

    for f in parents:
        kids = [c for c, _ in children[f]]
        for p in parents[f]:
            for q in parents[f]:
                if p != q:
                    add(p, "partner", q)
            for c in kids:
                add(p, "child", c)
                add(c, "parent", p)
        for c in kids:
            for d in kids:
                if c != d:
                    add(c, "sibling", d)
    return rel


def _anc_relatives(tree: Tree) -> dict[str, dict[str, set[str]]]:
    rel: dict[str, dict[str, set[str]]] = {}

    def add(a, kind, b):
        rel.setdefault(a, {}).setdefault(kind, set()).add(b)

    for f in tree.families.values():
        kids = [c for c, _ in f.children]
        for p in f.parents:
            for q in f.parents:
                if p != q:
                    add(p, "partner", q)
            for c in kids:
                add(p, "child", c)
                add(c, "parent", p)
        for c in kids:
            for d in kids:
                if c != d:
                    add(c, "sibling", d)
    return rel


def _married_surnames(tree: Tree, xref: str) -> list[str]:
    out = []
    for text in tree.people[xref].other_names:
        toks = _tokens(text)
        if len(toks) > 1:
            out.append(toks[-1])
    for f in tree.families.values():
        if xref in f.parents:
            for q in f.parents:
                if q != xref:
                    toks = _tokens(tree.people[q].surname)
                    if toks:
                        out.append(toks[-1])
    return out


def match(tree: Tree, site: dict[int, SitePerson], site_rel: dict, *,
          forced: dict[str, int] | None = None, force_new: set[str] | None = None,
          explicit: set[str] | None = None) -> Plan:
    plan = Plan()
    explicit = explicit if explicit is not None else set(forced or {})
    forced, force_new = forced or {}, force_new or set()
    anc_rel = _anc_relatives(tree)
    scores: dict[str, dict[int, int]] = {}
    for x, p in tree.people.items():
        married = _married_surnames(tree, x)
        scores[x] = {sid: sc for sid, s in site.items()
                     if (sc := name_score(p, s, married)) > 0}
    used: dict[int, str] = {}

    def accept(x, sid, how):
        plan.matches[x] = (sid, how)
        used[sid] = x

    for x, sid in forced.items():
        accept(x, sid, "you said so" if x in explicit else "earlier import")
    # 1. Anchors: a clear name match that nobody else shares, either way round.
    for x, cands in scores.items():
        if x in plan.matches or x in force_new:
            continue
        strong = {sid: sc for sid, sc in cands.items() if sc >= 4 and sid not in used}
        if len(strong) != 1:
            continue
        sid = next(iter(strong))
        rivals = [y for y, c in scores.items() if y != x and c.get(sid, 0) >= 4
                  and y not in plan.matches]
        if not rivals:
            accept(x, sid, "name" + (" and birth year" if tree.people[x].born and site[sid].born
                                     else ""))
    # 2. Relationships: relatives of matched people pair up when exactly one
    #    relative of that kind on each side shares the first name.
    changed = True
    while changed:
        changed = False
        for x, (sid, _how) in list(plan.matches.items()):
            for kind, axs in anc_rel.get(x, {}).items():
                sids = site_rel.get(sid, {}).get(kind, set())
                for ax in axs:
                    if ax in plan.matches or ax in force_new:
                        continue
                    fits = [s for s in sids if s not in used and s in site
                            and scores[ax].get(s, 0) > 0]
                    rivals = [y for y in axs if y != ax and y not in plan.matches
                              and any(scores[y].get(s, 0) > 0 for s in fits)]
                    if len(fits) == 1 and not rivals:
                        word = {"parent": "parent", "child": "child", "partner": "partner",
                                "sibling": "brother or sister"}[kind]
                        accept(ax, fits[0], f"{word} of {site[sid].name}")
                        changed = True
    # 3. Whoever is left: a possible site person means "ask"; none means "new".
    for x, cands in scores.items():
        if x in plan.matches:
            continue
        if x in force_new:
            plan.new.append(x)
            continue
        maybe = [sid for sid, sc in cands.items() if sid not in used
                 and (sc >= 4 or (site[sid].in_tree and sc >= 2)
                      or (len(_tokens(site[sid].name)) == 1 and sc >= 2))]
        if maybe:
            plan.held[x] = sorted(maybe, key=lambda s: -cands[s])
        else:
            plan.new.append(x)
    return plan


# ------------------------------------------------------------------ writing


def _notes_block(p: Person, have: str = "") -> str:
    """Places, baptism and sources for the notes: only what ``have`` (the
    notes already there) doesn't say yet."""
    bits = []
    if p.born_place:
        bits.append(f"born in {p.born_place}")
    if p.died_place:
        bits.append(f"died in {p.died_place}")
    if p.baptized:
        bits.append("baptized" + ("" if p.baptized == "yes" else f" {p.baptized}"))
    bits = [b for b in bits if b not in have]
    sources = [t for t in p.sources if t not in have]
    line = ""
    if bits:
        line = "From Ancestry: " + "; ".join(bits) + "."
    if sources:
        src = "Ancestry sources: " + "; ".join(sources[:12])
        if len(sources) > 12:
            src += f"; and {len(sources) - 12} more"
        line = (line + "\n" + src) if line else src
    return line


def _display_name(db, p: Person) -> str:
    base = p.full if p.given else (f"Unknown {p.surname}" if p.surname else "Unknown")
    names = [base]
    if p.born:
        names.append(f"{base} ({p.born[:4]})")
    names.append(f"{base} ({p.xref.strip('@')})")
    def free(n):
        # (Nobody's label, and nobody's name either: a second person of a name
        # is only ever made on purpose, see labels.py.)
        return not (db.execute("SELECT 1 FROM person WHERE name_key = ?",
                               (name_key(n),)).fetchone() or holders_of(db, n))

    for n in names:
        if free(n):
            return n
    i = 2
    while not free(f"{names[-1][:-1]} {i})"):  # "Unknown Smith (I1 2)", ...
        i += 1
    return f"{names[-1][:-1]} {i})"


def _add_person(store: FaceStore, db, batch: str, name: str, user: str) -> int:
    now = time.time()
    pid = db.execute("""INSERT INTO person (name, name_key, created_at, created_by)
                        VALUES (?, ?, ?, ?)""", (name, name_key(name), now, user)).lastrowid
    # Before = unnamed and hidden: FaceStore.undo puts that back, so the person goes away.
    db.execute("""INSERT INTO person_history (batch, person_id, old_name, new_name, old_hidden,
                  new_hidden, old_merged_into, new_merged_into, username, created_at)
                  VALUES (?, ?, '', ?, 1, 0, NULL, NULL, ?, ?)""",
               (batch, pid, name, user, now))
    return pid


def _spouse_surnames(tree: Tree, xref: str) -> set[str]:
    out = set()
    for f in tree.families.values():
        if xref in f.parents:
            for q in f.parents:
                toks = _tokens(tree.people[q].surname)
                if q != xref and toks:
                    out.add(toks[-1])
    return out


def _last(text: str) -> str:
    toks = _tokens(text)
    return toks[-1] if len(toks) > 1 else ""


def _fill_names(db, pid: int, p: Person, info: dict, clean: dict, spouses: set[str],
                conflicts: list, label: str) -> bool:
    """Birth (maiden) name and other names, blanks only. Ancestry often files a
    woman under her maiden name: when the site knows her by another surname
    that isn't a spouse's (Josephine Calloway, Ancestry "Josephine Ruth Ellsworth"), the
    Ancestry name is her birth name (and not her full name now). A surname
    shared with a spouse is taken to be a married name, not a birth name.
    Returns True when the main Ancestry name was taken as the birth name."""
    site_name = db.execute(f"SELECT {plain_sql(db)} AS name FROM person WHERE id = ?",
                           (pid,)).fetchone()["name"]
    site_sur = {x for x in (_last(site_name), _last(info["full_name"])) if x}
    birth = p.birth_name
    sur = (_tokens(p.surname) or [""])[-1] if p.given else ""
    if not birth and sur and site_sur and sur not in site_sur and sur not in spouses:
        birth = p.full
    # The main name is a birth name under another surname than the site's.
    maiden = bool(birth and name_key(birth) == name_key(p.full) and sur and site_sur
                  and sur not in site_sur)
    have = info.get("birth_name", "")
    if birth and name_key(birth) != name_key(site_name):
        if not have:
            clean["birth_name"] = birth
        elif name_key(have) != name_key(birth):
            conflicts.append(f"{label}: site says birth name {have!r}, Ancestry {birth!r} "
                             "(kept the site's)")
    taken = {name_key(x) for x in (site_name, info["full_name"], p.full,
                                   clean.get("birth_name") or have) if x}
    others = [o for o in p.other_names if name_key(o) not in taken]
    if not others:
        return maiden
    typed = split_names(info.get("other_names", ""))
    if not typed:
        clean["other_names"] = "; ".join(split_names(others))[:300]
        return maiden
    missing = [o for o in others if name_key(o) not in {name_key(t) for t in typed}]
    if missing:
        conflicts.append(f"{label}: site lists other names {'; '.join(typed)!r}, Ancestry "
                         f"also has {'; '.join(missing)!r} (kept the site's)")
    return maiden


def _fill_parts(db, pid: int, p: Person, info: dict, clean: dict, maiden: bool,
                conflicts: list, label: str) -> bool:
    """First, middle and last name, blanks only; the full name is rebuilt from
    them (as set_person_info does). For a maiden name the last name is the
    one the site already calls her by (Josephine Calloway -> Josephine Ruth Calloway).
    A full name typed on the site with no parts is never replaced by a
    different one. Returns True when parts were filled."""
    toks = p.given.split()
    surname = p.surname
    if maiden:
        site_name = db.execute(f"SELECT {plain_sql(db)} AS name FROM person WHERE id = ?",
                               (pid,)).fetchone()["name"]
        surname = site_name.split()[-1] if len(site_name.split()) > 1 else ""
    want = {"given_name": toks[0] if toks else "", "middle_name": " ".join(toks[1:]),
            "surname": surname}
    cur = {k: info.get(k, "") for k in NAME_PARTS}
    new = {k: v for k, v in want.items() if v and not cur[k]}
    if not new:
        return False
    full = full_name_of({**cur, **new})
    if info["full_name"] and not any(cur.values()) and name_key(full) != name_key(
            info["full_name"]):
        conflicts.append(f"{label}: site says full name {info['full_name']!r}, Ancestry "
                         f"{full!r} (kept the site's)")
        return True
    clean.update(new)
    if full:
        clean["full_name"] = full
    return True


def _fill(store: FaceStore, db, batch: str, pid: int, p: Person, user: str,
          report: dict, label: str, spouses: set[str] = frozenset()) -> None:
    info = store._info(db, pid)
    clean = {}
    maiden = _fill_names(db, pid, p, info, clean, set(spouses), report["conflicts"], label)
    parts = _fill_parts(db, pid, p, info, clean, maiden, report["conflicts"], label)
    if "other_names" in clean and clean.get("full_name"):
        rest = [o for o in split_names(clean["other_names"])
                if name_key(o) != name_key(clean["full_name"])]
        if rest:
            clean["other_names"] = "; ".join(rest)
        else:
            del clean["other_names"]
    # A maiden name is the birth name, not the full name she goes by now; with
    # name parts filled, the full name is built from them.
    want = {"full_name": "" if (maiden or parts) else p.full, "sex": p.sex,
            "born": p.born, "died": p.died, "nickname": p.nickname}
    for key, value in want.items():
        if not value:
            continue
        have = info[key]
        if not have:
            clean[key] = value
            if key in ("born", "died"):
                clean[f"{key}_approx"] = int(getattr(p, f"{key}_approx"))
        elif key in ("born", "died") and value.startswith(have) and value != have:
            clean[key] = value  # the same date, more precise (1967 -> 1967-05-17)
            clean[f"{key}_approx"] = int(getattr(p, f"{key}_approx"))
        elif key in ("born", "died") and have[:len(value)] == value:
            continue  # the site's is the more precise of the same date
        elif name_key(have) != name_key(value):
            report["conflicts"].append(f"{label}: site says {key.replace('_', ' ')} "
                                       f"{have!r}, Ancestry {value!r} (kept the site's)")
    block = _notes_block(p, info["notes"])
    if block:
        clean["notes"] = (info["notes"] + "\n" + block).strip() if info["notes"] else block
    if not clean:
        return
    own = _row(db, "person_info", pid)
    if own is None:
        db.execute("INSERT INTO person_info (person_id) VALUES (?)", (pid,))
    sets = ", ".join(f"{k} = ?" for k in clean)
    db.execute(f"UPDATE person_info SET {sets}, updated_by = ?, updated_at = ? "
               "WHERE person_id = ?", (*clean.values(), user, time.time(), pid))
    store._log(db, batch, "person_info", pid, own, user)
    shown = {k: v for k, v in clean.items() if not k.endswith("_approx") and k != "notes"}
    if shown or "notes" in clean:
        report["filled"].append({"person": label, **shown,
                                 **({"notes": "places/sources"} if "notes" in clean else {})})


def _link_family(store: FaceStore, db, batch: str, f: Family, ids: dict[str, int],
                 tree: Tree, user: str, report: dict) -> None:
    P = list(dict.fromkeys(ids[x] for x in f.parents if x in ids))
    C = [(ids[x], k) for x, k in f.children if x in ids]
    C = list({c: (c, k) for c, k in C}.values())
    names = {pid: tree.people[x].full or "(no name)" for x, pid in ids.items()}
    if not P and len(C) < 2:
        return
    added = []
    target = None
    if P:
        for fam in store._families(db, P[0], "parent"):
            if set(store._people(db, fam, "parent")) == set(P):
                target = fam
                break
    if target is None and P:
        for c, _k in C:
            for fam in store._families(db, c, "child"):
                ps = store._people(db, fam, "parent")
                kids = set(store._people(db, fam, "child"))
                # Adding a parent makes them every child's parent: only when all
                # the family's children are this Ancestry family's children too.
                if set(ps) < set(P) and kids <= {c for c, _ in C}:
                    target = fam
                    break
            if target:
                break
    if target is None and len(P) == 1:
        for fam in store._families(db, P[0], "parent"):
            if store._people(db, fam, "parent") == P:
                target = fam
                break
    if target is None and not P:
        # Brothers and sisters with no parents in this Ancestry family: never pull
        # one child into another's family that has parents (they'd get them too).
        kids = {c for c, _ in C}
        shared = None
        for c, _k in C:
            for fam in store._families(db, c, "child"):
                if kids <= set(store._people(db, fam, "child")):
                    shared = fam
        if shared is not None:
            return  # already brothers and sisters
        for c, _k in C:
            for fam in store._families(db, c, "child"):
                if not store._people(db, fam, "parent"):
                    target = fam
                    break
            if target is not None:
                break
    if target is None:
        target = store._new_family(db, batch, user)
    def parents_of(c: int) -> set[int]:
        return {q for fam in store._families(db, c, "child")
                for q in store._people(db, fam, "parent")}

    for p in P:
        if p in store._people(db, target, "parent"):
            continue
        crowded = [c for c in store._people(db, target, "child")
                   if len(parents_of(c) | {p}) > 2]
        if crowded:
            report["conflicts"].append(
                f"{names.get(p, p)} as a parent: {names.get(crowded[0], 'a child')} already "
                "has two other parents on the site (left as it is)")
            continue
        if len(store._people(db, target, "parent")) >= 2:
            report["conflicts"].append(f"{names[p]}: that family already has two parents "
                                       "on the site (left as it is)")
            continue
        try:
            # A new parent makes a new couple: an earlier couple's marriage and
            # dates (left after a parent was unlinked) don't carry over.
            store._join(db, batch, target, p, "parent", user)
            store._clear_couple(db, batch, target, user)
            added.append(f"{names[p]} as a parent")
        except ValueError as e:
            report["conflicts"].append(f"{names[p]} as a parent: {e}")
    for c, kind in C:
        if c in store._people(db, target, "child"):
            have = store._child_kind(db, target, c)
            if kind and not have:
                store._set_child_kind(db, batch, target, c, kind, user)
                added.append(f"{names[c]} as {kind} child")
            elif kind and have != kind:
                report["conflicts"].append(f"{names[c]}: site says {have} child, Ancestry "
                                           f"{kind} (kept the site's)")
            continue
        # Every parent the child has (in all their families) plus this family's
        # parents: never more than two.
        if len(parents_of(c) | set(store._people(db, target, "parent"))) > 2:
            report["conflicts"].append(f"{names[c]} already has other parents on the site "
                                       "(not linked to Ancestry's)")
            continue
        try:
            store._join(db, batch, target, c, "child", user, kind)
            added.append(f"{names[c]} as a child")
        except ValueError as e:
            report["conflicts"].append(f"{names[c]} as a child: {e}")
    fam = _row(db, "family", target)
    couple = fam and len(store._people(db, target, "parent")) == 2
    if couple and (f.married or f.divorced):
        # Blanks only: the kind when the site has none, then each missing date.
        want = "divorced" if f.divorced else "married"
        kind = fam["kind"]
        upd = {}
        if not kind:
            upd["kind"] = kind = want
        elif kind != want and not (kind in ENDED_KINDS and want == "married"):
            who = " + ".join(names[p] for p in P)
            report["conflicts"].append(f"{who}: site says {kind}, Ancestry {want} "
                                       "(kept the site's)")
        if f.since and not fam["since"] and kind in ("married", "divorced"):
            upd["since"] = f.since
        if f.until and not fam["until"] and kind in ENDED_KINDS:
            upd["until"] = f.until
        if upd:
            before = dict(fam)
            sets = ", ".join(f"{k} = ?" for k in upd)
            db.execute(f"UPDATE family SET {sets} WHERE id = ?", (*upd.values(), target))
            store._log(db, batch, "family", target, before, user)
            added.append(" ".join(x for x in (upd.get("kind", ""), upd.get("since") and
                                              f"since {upd['since']}", upd.get("until") and
                                              f"until {upd['until']}") if x))
    if added:
        who = " + ".join(names[p] for p in P) or "brothers and sisters"
        report["links"].append(f"{who}: " + ", ".join(added))


META_KEY = "ancestry_ids"


def _without(tree: Tree, skip: set[str]) -> Tree:
    """The tree with these people taken out of it entirely."""
    if not skip:
        return tree
    fams = {x: Family(x, [p for p in f.parents if p not in skip],
                      [(c, k) for c, k in f.children if c not in skip], f.married, f.since,
                      f.divorced, f.until)
            for x, f in tree.families.items()}
    media = {x: Media(m.xref, m.title, m.url, m.form, m.date,
                      [p for p in m.people if p not in skip]) for x, m in tree.media.items()}
    return Tree({x: p for x, p in tree.people.items() if x not in skip}, fams, media,
                tree.source_id)


def _same_surname(p: Person, s: SitePerson, married: list[str]) -> bool:
    """No surname on Ancestry, or the site person carries it (birth or married)."""
    sur = _tokens(p.surname)
    if not sur:
        return True
    return bool({sur[-1], *married} & set(s.surnames()))


def _earlier(store: FaceStore, db, tree: Tree, site: dict) -> dict[str, int]:
    """Ancestry people an earlier import of this same tree already placed
    (faces.db meta), by the person they are now (after merges), if that person
    is still named and still fits their name and birth year."""
    out = {}
    if not tree.source_id:
        return out
    for x, entries in _known(db, tree.source_id).items():
        for pid, batch in reversed(entries):  # the latest import not undone since
            if _undone(db, batch):
                continue
            pid = store._survivor(db, int(pid))
            q = tree.people.get(x)
            if q and pid in site and not _years_conflict(q.born, q.born_approx,
                                                         site[pid].born,
                                                         site[pid].born_approx) and (
                    (q.given and name_score(q, site[pid], _married_surnames(tree, x)) > 0)
                    or (_same_surname(q, site[pid], _married_surnames(tree, x))
                        and (not q.given
                             or site[pid].name.startswith(("Unknown ", q.full))))):
                out[x] = pid
            break
    return out


def _known(db, source_id: str) -> dict[str, list[list]]:
    """{xref: [[person id, batch], ...]} oldest first, for one source tree."""
    row = db.execute("SELECT value FROM meta WHERE key = ?",
                     (f"{META_KEY}:{source_id}",)).fetchone()
    known = json.loads(row[0]) if row else {}
    return {x: (v if isinstance(v, list) and v and isinstance(v[0], list) else [[v, ""]])
            for x, v in known.items()}


def _undone(db, batch: str) -> bool:
    """A batch whose every change was undone (one with no changes stays)."""
    if not batch:
        return False
    rows = db.execute("""SELECT undone_at FROM edit_history WHERE batch = ?
                         UNION ALL SELECT undone_at FROM person_history WHERE batch = ?""",
                      (batch, batch)).fetchall()
    return bool(rows) and all(r[0] is not None for r in rows)


def run(store: FaceStore, db, tree: Tree, user: str, batch: str, *,
        forced: dict[str, int] | None = None, force_new: set[str] | None = None,
        skip: set[str] | None = None, explicit: set[str] | None = None) -> dict:
    """Match and write into ``db`` (one open write transaction). Returns the report."""
    skip = skip or set()
    skipped_labels = sorted(tree.people[x].label for x in skip if x in tree.people)
    tree = _without(tree, skip)  # skipped people take no part in matching either
    site = _site_people(store, db)
    earlier = {x: pid for x, pid in _earlier(store, db, tree, site).items()
               if x not in (force_new or ())}
    forced = {**earlier, **(forced or {})}
    plan = match(tree, site, _site_relatives(store, db), forced=forced, force_new=force_new,
                 explicit=set(explicit or ()))
    report = {"batch": batch, "matched": [], "new": [], "held": [], "skipped": [],
              "filled": [], "conflicts": [], "links": [], "media": [], "ids": {}}
    ids: dict[str, int] = {}
    for x, (sid, how) in sorted(plan.matches.items(), key=lambda kv: tree.people[kv[0]].label):
        ids[x] = sid
        report["matched"].append({"ancestry": tree.people[x].label, "xref": x,
                                  "site": site[sid].name, "id": sid, "how": how})
    for x, cands in plan.held.items():
        report["held"].append({"ancestry": tree.people[x].label, "xref": x,
                               "could_be": [{"id": s, "name": site[s].name} for s in cands]})
    report["skipped"] = skipped_labels
    for x in sorted(plan.new, key=lambda x: tree.people[x].label):
        name = _display_name(db, tree.people[x])
        ids[x] = _add_person(store, db, batch, name, user)
        report["new"].append({"ancestry": tree.people[x].label, "xref": x, "name": name,
                              "id": ids[x], "living": tree.people[x].living})
    for x, pid in ids.items():
        _fill(store, db, batch, pid, tree.people[x], user, report, tree.people[x].label,
              _spouse_surnames(tree, x))
    for f in tree.families.values():
        _link_family(store, db, batch, f, ids, tree, user, report)
    try:
        store._check_tree(db)
    except RuntimeError as e:
        raise RuntimeError(f"the import would break the tree: {e}") from None
    for m in tree.media.values():
        report["media"].append({"xref": m.xref, "title": m.title, "url": m.url,
                                "form": m.form, "people": [tree.people[x].label
                                                           for x in m.people],
                                "person_ids": [ids[x] for x in m.people if x in ids]})
    report["ids"] = ids
    if not tree.source_id:
        report["remembered"] = False  # the file doesn't say which tree it is
        return report
    known = _known(db, tree.source_id)
    for x, pid in ids.items():
        known.setdefault(x, []).append([pid, batch])
    db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
               (f"{META_KEY}:{tree.source_id}", json.dumps(known, sort_keys=True)))
    return report


def _parse_overrides(tree: Tree, site_names: dict[str, int], pairs: list[str]) -> dict[str, int]:
    out = {}
    for pair in pairs:
        left, _, right = pair.partition("=")
        left, right = left.strip(), right.strip()
        x = _find_xref(tree, left)
        sid = int(right) if right.isdigit() else site_names.get(name_key(right))
        if sid is None:
            raise ValueError(f"--match {pair}: no site person {right!r}")
        out[x] = sid
    return out


def _find_xref(tree: Tree, text: str) -> str:
    t = text.strip()
    if t.startswith("@") or t.upper().startswith("I"):
        x = t if t.startswith("@") else f"@{t}@"
        if x in tree.people:
            return x
    hits = [x for x, p in tree.people.items() if name_key(p.full) == name_key(t)
            or name_key(p.label) == name_key(t)]
    if len(hits) != 1:
        raise ValueError(f"{text!r} names {len(hits)} Ancestry people; use the @I...@ id "
                         "from the dry run")
    return hits[0]


def import_tree(db_path: Path, ged: Path, *, user: str = "ancestry", apply: bool = False,
                match_pairs: list[str] | None = None, new: list[str] | None = None,
                skip: list[str] | None = None, backup_dir: Path | None = None) -> dict:
    """Dry run (default) or apply. Returns the report (with "backup" when applied)."""
    tree = load(ged)
    store = FaceStore(db_path, read_only=True)
    batch = uuid.uuid4().hex
    with store.connect() as ro:
        site_names = {name_key(r["name"]): r["id"] for r in ro.execute(
            "SELECT id, name FROM person WHERE name <> '' AND merged_into IS NULL")}
    forced = _parse_overrides(tree, site_names, match_pairs or [])
    force_new = {_find_xref(tree, t) for t in (new or [])}
    skipped = {_find_xref(tree, t) for t in (skip or [])}
    if not apply:
        # A throwaway copy, upgraded the way the real write would upgrade it
        # (FaceStore adds columns an older faces.db lacks), then thrown away.
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "faces.db"
            with store.connect() as ro:
                dst = sqlite3.connect(copy)
                ro.backup(dst)
                dst.close()
            scratch = FaceStore(copy)
            with scratch.connect(write=True) as db:
                report = run(scratch, db, tree, user, batch, forced=forced,
                             force_new=force_new, skip=skipped, explicit=set(forced))
        report["dry_run"] = True
        return report
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = Path(backup_dir or Path(db_path).expanduser().parent) / \
        f"{Path(db_path).name}.pre-ancestry-{stamp}"
    with store.connect() as ro:
        dst = sqlite3.connect(target)
        ro.backup(dst)
        dst.close()
    writer = FaceStore(db_path)
    with writer.connect(write=True) as db:
        report = run(writer, db, tree, user, batch, forced=forced, force_new=force_new,
                     skip=skipped, explicit=set(forced))
    report["dry_run"] = False
    report["backup"] = str(target)
    return report


def summary(report: dict) -> str:
    """The report as plain text."""
    out = io.StringIO()
    w = out.write
    w(("DRY RUN, nothing written\n" if report.get("dry_run") else
       f"WRITTEN as batch {report['batch']} (backup {report.get('backup')})\n"))
    w(f"\nMatched to people already on the site ({len(report['matched'])}):\n")
    for m in report["matched"]:
        w(f"  {m['ancestry']}  =  {m['site']}   [{m['how']}]\n")
    w(f"\nNew people ({len(report['new'])}):\n")
    for n in report["new"]:
        w(f"  {n['ancestry']}  ->  \"{n['name']}\"{'  (living)' if n['living'] else ''}\n")
    if report["held"]:
        w(f"\nNeed your call, not added ({len(report['held'])}):\n")
        for h in report["held"]:
            could = ", ".join(f"{c['name']} (#{c['id']})" for c in h["could_be"])
            w(f"  {h['ancestry']} {h['xref']}  could be: {could}\n")
    if report["skipped"]:
        w(f"\nSkipped as asked: {', '.join(report['skipped'])}\n")
    w(f"\nDetails filled in ({len(report['filled'])}):\n")
    for f in report["filled"]:
        bits = ", ".join(f"{k} {v}" for k, v in f.items() if k != "person")
        w(f"  {f['person']}: {bits}\n")
    w(f"\nFamily links added ({len(report['links'])}):\n")
    for line in report["links"]:
        w(f"  {line}\n")
    w(f"\nConflicts, site kept as it is ({len(report['conflicts'])}):\n")
    for c in report["conflicts"]:
        w(f"  {c}\n")
    w(f"\nAncestry media listed in the file ({len(report['media'])}), not downloaded here:\n")
    for m in report["media"]:
        w(f"  {m['title'] or m['xref']}  ({', '.join(m['people']) or 'no person'})\n")
    return out.getvalue()


def write_record(path: Path, report: dict) -> None:
    Path(path).expanduser().write_text(json.dumps(report, indent=2), encoding="utf-8")
