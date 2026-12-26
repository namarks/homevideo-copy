"""python -m homevideo.recipes: keep family recipes as plain files.

  url   URL... --root DIR       save recipes from web pages (their schema.org JSON-LD)
  page  FILE.html --root DIR    the same from a saved page (--url gives its address)
  text  FILE.txt --root DIR     a typed or transcribed card (layout: see from_text)
        [--scan PICTURE ...]    pictures of the card or the dish, kept beside it
  list  --root DIR              every recipe: folder, name, who it came from
  check --root DIR              unreadable files, missing pictures, empty recipes

Every save writes ROOT/<name>/recipe.json + recipe.md (+ pictures). --dry-run
prints the recipe instead of writing it.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urljoin, urlparse

from . import (RecipeError, _image_urls, _names, from_html, from_text, load_all, problems,
               save)

USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.0 Safari/605.1.15")
MAX_PAGE = 8 * 1024 * 1024
MAX_PICTURE = 20 * 1024 * 1024


def fetch(url: str, limit: int) -> tuple[bytes, str]:
    if urlparse(url).scheme not in ("http", "https"):
        raise RecipeError(f"not a web address: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read(limit + 1)
        if len(data) > limit:
            raise RecipeError(f"{url}: larger than {limit // 1024 // 1024} MB")
        return data, resp.headers.get_content_charset() or "utf-8"


def _picture(recipe: dict, base: str | None) -> list[tuple[str, bytes]]:
    """Download the recipe's first web picture as photo.<ext> (best effort)."""
    for img in _image_urls(recipe.get("image")):
        url = urljoin(base or "", img)
        if urlparse(url).scheme not in ("http", "https"):
            continue
        try:
            data, _ = fetch(url, MAX_PICTURE)
        except Exception as e:  # a missing picture never stops the recipe
            print(f"  (picture not saved: {e})", file=sys.stderr)
            return []
        ext = Path(urlparse(url).path).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
            ext = ".png" if data[:4] == b"\x89PNG" else ".webp" if data[8:12] == b"WEBP" else ".jpg"
        recipe["image"] = [url]
        return [(f"photo{ext}", data)]
    return []


def _finish(args, recipe: dict, files: list[tuple[str, bytes]]) -> None:
    if args.dry_run:
        print(json.dumps(recipe, indent=2, ensure_ascii=False))
        for name, data in files:
            print(f"  + {name} ({len(data)} bytes)")
        return
    folder = save(Path(args.root), recipe, files=files)
    print(f"saved {recipe['name']!r} -> {folder}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m homevideo.recipes", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("url", "page", "text", "list", "check"):
        s = sub.add_parser(name)
        s.add_argument("--root", required=True, help="the Recipes folder")
        if name in ("url", "page", "text"):
            s.add_argument("--dry-run", action="store_true")
        if name == "url":
            s.add_argument("urls", nargs="+")
            s.add_argument("--no-picture", action="store_true")
        if name == "page":
            s.add_argument("file")
            s.add_argument("--url", help="the address the page came from")
        if name == "text":
            s.add_argument("file", help="text file, or - for stdin")
            s.add_argument("--scan", action="append", default=[],
                           help="a picture of the card or dish (repeatable)")
            s.add_argument("--author", help="who the recipe came from")
    args = p.parse_args(argv)
    failed = 0

    if args.cmd == "url":
        for url in args.urls:
            try:
                data, charset = fetch(url, MAX_PAGE)
                recipe = from_html(data.decode(charset, "replace"), url=url)
                files = [] if args.no_picture else _picture(recipe, url)
                _finish(args, recipe, files)
            except Exception as e:
                failed += 1
                print(f"FAILED {url}: {e}", file=sys.stderr)
    elif args.cmd == "page":
        page = Path(args.file).read_text(errors="replace")
        recipe = from_html(page, url=args.url)
        _finish(args, recipe, [])
    elif args.cmd == "text":
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text()
        recipe = from_text(text)
        if args.author:
            recipe["author"] = {"@type": "Person", "name": args.author}
        files, seen = [], set()
        for i, scan in enumerate(args.scan, 1):
            path = Path(scan)
            name = f"card-{i}{path.suffix.lower()}" if len(args.scan) > 1 else f"card{path.suffix.lower()}"
            if name in seen:
                raise RecipeError(f"two pictures named {name}")
            seen.add(name)
            files.append((name, path.read_bytes()))
        _finish(args, recipe, files)
    elif args.cmd == "list":
        for folder, r in load_all(Path(args.root)):
            who = ", ".join(_names(r.get("author"))) if r.get("author") else ""
            print(f"{folder.name}\t{r['name']}\t{who}")
    elif args.cmd == "check":
        issues = problems(Path(args.root))
        for line in issues:
            print(line)
        print(f"{len(issues)} problem(s)", file=sys.stderr)
        return 1 if issues else 0
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RecipeError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
