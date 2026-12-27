"""The colour of each photo, for the place it is about to appear in.

The page lays every photo out before its picture is there. With one colour for each
(the average of its thumbnail, three hex digits) that place is already the picture's
own, so nothing blinks from black to a bright snow scene. It is worked out from the
thumbnails the site keeps, once each, and kept in ``colours.txt`` beside them: a line
``<media id> <colour>``. Losing the file costs nothing but working them out again."""

from __future__ import annotations

import threading
import time
from pathlib import Path


def colour_of(path: Path) -> str | None:
    """The average colour of a picture as three hex digits ("a86"); None if it can't be read."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            im.draft("RGB", (32, 32))  # (a JPEG is read small: quick, and all this needs)
            rgb = im.convert("RGB").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    except Exception:  # (a damaged thumbnail, or no Pillow: no colour, and the page does without)
        return None
    return "".join(f"{min(15, round(v / 17)):x}" for v in rgb)


class Colours:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._of: dict[int, str] = {}
        try:
            for line in self.path.read_text(encoding="ascii").splitlines():
                mid, _, colour = line.partition(" ")
                if mid.isdigit() and len(colour) == 3:
                    self._of[int(mid)] = colour
        except (OSError, UnicodeDecodeError):
            pass

    def get(self, media_id: int) -> str | None:
        return self._of.get(media_id)

    def note(self, found: dict[int, str]) -> None:
        """Keep these too (written after the ones there are)."""
        with self._lock:
            new = {m: c for m, c in found.items() if self._of.get(m) != c}
            if not new:
                return
            self._of.update(new)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="ascii") as fh:
                    fh.write("".join(f"{m} {c}\n" for m, c in new.items()))
            except OSError:
                pass  # (known until the server stops)

    def forget(self, media_id: int) -> None:
        """A photo that is gone for good leaves nothing here either."""
        with self._lock:
            if self._of.pop(media_id, None) is None:
                return
            try:
                if not self._of:
                    self.path.unlink(missing_ok=True)
                    return
                part = self.path.with_suffix(".part")
                part.write_text("".join(f"{m} {c}\n" for m, c in self._of.items()), encoding="ascii")
                part.replace(self.path)
            except OSError:
                pass  # (a line about a photo nobody has any more)

    def fill(self, photos, rest: float = 0.004, batch: int = 200) -> int:
        """Work out the ones not known yet, of every photo whose thumbnail is in the
        site's own cache (never a trip to the NAS), a little at a time. How many."""
        found: dict[int, str] = {}
        done = 0
        for photo in list(photos.catalog().values()):
            if self.get(photo["id"]) is not None:
                continue
            thumb = photos.cached(photo, "thumb")
            colour = colour_of(thumb) if thumb.exists() else None
            if colour is None:
                continue
            found[photo["id"]] = colour
            done += 1
            if len(found) >= batch:
                self.note(found)
                found = {}
            time.sleep(rest)
        self.note(found)
        return done
