"""Checksums where the browser has none of its own (static/js/sha256.js), run with Node."""
import hashlib
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js/sha256.js"


def test_same_as_everyone_elses(tmp_path):
    some = random.Random(1)
    parts = [some.randbytes(n) for n in (*range(0, 130), 1000, 65536, 3 << 20)]
    (tmp_path / "parts").write_bytes(b"".join(parts))
    res = subprocess.run(["node", "--input-type=module", "-e", """
        const { sha256 } = await import(process.argv[1]), fs = await import("node:fs");
        const all = new Uint8Array(fs.readFileSync(process.argv[2])).buffer;
        let at = 0;
        console.log(JSON.stringify(JSON.parse(process.argv[3]).map(n => sha256(all.slice(at, at += n)))));
        """, str(JS), str(tmp_path / "parts"), json.dumps([len(p) for p in parts])],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == [hashlib.sha256(p).hexdigest() for p in parts]
