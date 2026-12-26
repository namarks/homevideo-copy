// tapetime.js: a whole tape played as its videos, one after the other: where a moment of the
// tape is in them, and the other way round. Pure: no page needed, so node tests it
// (tests/test_site_tape.py).
//
// ``clips`` is what GET /api/tape/<tape> says of a video: [start, seconds] on the tape for
// each clip in it. Nothing is moved around inside a video, but its clips can have a stretch
// of tape between them (a stray fragment that was left out).

/** Where each clip runs in its video's own file: [{tape, secs, at, rate}]. ``real``: how
 * long the file says it is. Each clip's sound ends a little after its picture, so a joined
 * file is a few hundredths longer per clip than its clips: that is spread over them. */
export function piecesOf(clips, real = 0) {
  const sum = clips.reduce((n, c) => n + c[1], 0) || 1;
  const each = real > 0 ? (real - sum) / clips.length : 0;
  const even = Math.abs(each) < 0.5;  // (else the file is something else: squeeze it all alike)
  let at = 0;
  return clips.map(([tape, secs]) => {
    const p = { tape, secs, at, rate: even ? 1 : real / sum };
    at += even ? Math.max(0, secs + each) : secs * p.rate;
    return p;
  });
}

const lastBefore = (list, key, t) => {
  let i = list.length - 1;
  while (i > 0 && list[i][key] > t + 1e-6) i--;
  return list[i];
};

/** The moment of the tape shown ``t`` seconds into the video. */
export function toTape(pieces, t) {
  const p = lastBefore(pieces, "at", t);
  return p.tape + Math.min(p.secs, Math.max(0, t - p.at) / p.rate);
}

/** How far into the video the tape's moment ``at`` is (the nearest it has). */
export function toVideo(pieces, at) {
  const p = lastBefore(pieces, "tape", at);
  return p.at + Math.min(p.secs, Math.max(0, at - p.tape)) * p.rate;
}

export const startOf = v => v.clips[0][0];
export const endOf = v => { const [at, secs] = v.clips[v.clips.length - 1]; return at + secs; };

/** Which of the tape's videos has the moment ``at``: the one after it where none does (a
 * stretch this login has no video of), -1 after the last. */
export function videoAt(videos, at) {
  return videos.findIndex(v => at < endOf(v) - 0.01);
}
