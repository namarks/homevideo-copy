#!/usr/bin/env python3
"""Have Codex describe indexed tapes from their contact sheets.

    scripts/describe_tapes.py OUT [--tapes 03 04] [--effort medium] [--force]

For every tape folder under OUT whose index is done and that has no valid
events.json yet, this runs `codex exec` read-only with the tape's contact
sheets attached, checks the answer (every clip in exactly one event), writes
events.json and copies the events onto the clips (`homevideo events`).
Safe to stop and re-run. Needs the Codex CLI, logged in.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from homevideo.events import apply_events, validate

REPO = Path(__file__).resolve().parent.parent
PROMPT = (REPO / "prompts" / "describe-tape.md").read_text()
SCHEMA = REPO / "prompts" / "events.schema.json"


def log(message: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {message}", flush=True)


def extract_json(text: str) -> dict:
    """The answer should be bare JSON; tolerate a code fence around it."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    return json.loads(fenced.group(1) if fenced else text)


def describe(tape_dir: Path, manifest: dict, effort: str, timeout: int, note: str = "") -> dict:
    sheets = [tape_dir / s for s in manifest.get("sheets", [])]
    prompt = PROMPT.format(
        tape=manifest["source"]["file"],
        minutes=round(manifest["source"]["duration"] / 60),
        clip_count=len(manifest["clips"]),
        sheet_count=len(sheets),
        sheet_names=", ".join(s.name for s in sheets),
    ) + note
    answer = tape_dir / "events.answer.txt"
    answer.unlink(missing_ok=True)
    cmd = ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
           "-c", f'model_reasoning_effort="{effort}"', "-C", str(tape_dir),
           "--output-schema", str(SCHEMA)]
    for sheet in sheets:
        cmd += ["--image", str(sheet)]
    cmd += ["-o", str(answer), prompt]
    with (tape_dir / "events.codex.log").open("a") as fh:
        # stdin must be closed: codex exec otherwise waits on it forever.
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                       timeout=timeout, check=True)
    doc = extract_json(answer.read_text())
    answer.unlink(missing_ok=True)
    return doc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--tapes", nargs="*", help="tape folder names; default: all")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per tape")
    parser.add_argument("--force", action="store_true", help="redo tapes that have events.json")
    args = parser.parse_args()

    failures = 0
    folders = sorted(p.parent for p in args.out.glob("*/clips.json"))
    for tape_dir in folders:
        if args.tapes and tape_dir.name not in args.tapes:
            continue
        manifest = json.loads((tape_dir / "clips.json").read_text())
        if manifest.get("stages", {}).get("index") != "done" or not manifest.get("sheets"):
            log(f"[{tape_dir.name}] not indexed yet, skipping")
            continue
        count = len(manifest["clips"])
        events_path = tape_dir / "events.json"
        if events_path.exists() and not args.force:
            try:
                if not validate(json.loads(events_path.read_text()), count):
                    apply_events(tape_dir)
                    log(f"[{tape_dir.name}] already described")
                    continue
            except ValueError:
                pass
        started = time.monotonic()
        note = ""
        for attempt in (1, 2):
            try:
                doc = describe(tape_dir, manifest, args.effort, args.timeout, note)
            except (subprocess.SubprocessError, OSError, ValueError) as exc:
                log(f"[{tape_dir.name}] attempt {attempt} failed: {exc}")
                doc = None
                continue
            problems = validate(doc, count)
            if not problems:
                break
            log(f"[{tape_dir.name}] attempt {attempt} invalid: {'; '.join(problems)}")
            note = ("\n\nYour previous answer had these problems, fix them: "
                    + "; ".join(problems))
            doc = None
        if doc is None:
            failures += 1
            continue
        doc = {
            "tape": tape_dir.name,
            "described_by": "codex",
            "described_from": "contact sheets, one still per clip",
            "described_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            **doc,
        }
        tmp = tape_dir / "events.json.part"
        tmp.write_text(json.dumps(doc, indent=2) + "\n")
        tmp.replace(events_path)
        apply_events(tape_dir)
        log(f"[{tape_dir.name}] {len(doc['events'])} events from {count} clips "
            f"in {time.monotonic() - started:.0f}s")
    log(f"describe finished with {failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
