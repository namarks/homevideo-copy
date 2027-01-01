"""Who is on a photo that was just added: a program of its own, which the site starts
(homevideo.site.newfaces) while there are photos to look at. It needs numpy, onnxruntime and
OpenCV, the site does not.

    python -I look.py --db faces.db --models DIR [--threads N]

One JSON object a line, in and out. First it says ``{"ready": true}``. Then, for
``{"n": 1, "path": ..., "kind": "image" | "video", "owner": a login, "leave": [media ids]}``
it answers ``{"n": 1, "faces": [{"box": [x1, y1, x2, y2], "score", "embedding": base64,
"person": id or null}]}``, or ``{"n": 1, "error": ...}``. It finds and compares the way
``faces add-photos`` does (``new_photos``); the faces that may say who someone is are those on
pictures that are nobody's own, and on ``owner``'s, without those on ``leave``
(``Matcher.helps``). It writes nothing: the site does, once it has made sure that the photo is
still there. It ends when its input does, so never outlives the site.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import sys
import time
from pathlib import Path

if not __package__:  # (started as a file, with nothing but the standard library to be found)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from homevideo.faces import engine as engine_mod
from homevideo.faces.new_photos import Matcher, look_for_faces
from homevideo.faces.store import FaceStore, pack

FRESH = 300.0  # seconds: who is who is read again after this, for names given meanwhile
NICE = 15


class Looker:
    def __init__(self, db: Path, engine):
        self.store, self.engine = FaceStore(db, read_only=True), engine
        self._known, self._read = None, 0.0

    def known(self) -> Matcher:
        if self._known is None or time.monotonic() - self._read > FRESH:
            self._known = None  # (not two of them at once)
            self._known, self._read = Matcher(self.store, added=True), time.monotonic()
        return self._known

    def look(self, asked: dict) -> list[dict]:
        found, _ = look_for_faces(self.engine, asked["path"], asked["kind"])
        if not found:
            return []
        known = self.known()
        among = known.helps(asked["owner"], asked.get("leave") or ())
        said = [known.match(vector, among) for _, _, vector in found]
        # (Nobody is on a picture twice: the face most like them is theirs.)
        best: dict[int, int] = {}
        for i, (person, near) in enumerate(said):
            if person is not None and (person not in best or near > said[best[person]][1]):
                best[person] = i
        out = []
        for i, (box, score, vector) in enumerate(found):
            person = said[i][0] if best.get(said[i][0]) == i else None
            out.append({"box": [round(v, 6) for v in box], "score": round(score, 4),
                        "embedding": base64.b64encode(pack(vector)).decode(), "person": person})
        return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--threads", type=int, default=2)
    args = p.parse_args(argv)
    os.nice(NICE)  # (whatever else this computer does comes first)
    engine_mod.THREADS = args.threads
    # (Whatever is missing here ends it before it is ready, so no picture is blamed for it.)
    engine_mod._cv2()
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg is not installed: a video's frame can't be read")
    looker = Looker(args.db, engine_mod.FaceEngine(args.models, "cpu"))
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        asked = json.loads(line)
        try:
            answer = {"faces": looker.look(asked)}
        except Exception as exc:  # (this picture's trouble, not the next one's)
            answer = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        print(json.dumps({"n": asked["n"], **answer}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
