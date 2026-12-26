// stream.js: a movie's lighter versions in the page's player: which address this browser
// gets, the code that plays it, and the soundtrack, subtitle and picture menus under it.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { esc } from "./core.js";
import { filmSound, isForced, streamFor, subtitlesFor } from "./search.js";

const PAGE_VERSION = (document.querySelector('meta[name="site-version"]') || {}).content || "";

// Safari plays a stream by itself, and its own controls have the soundtracks and
// subtitles. Others may say they play one, but have no way to choose a soundtrack: they
// get hls.js (static/hls.js, loaded the first time a stream plays).
const OWN = "audioTracks" in HTMLMediaElement.prototype
  && !!document.createElement("video").canPlayType("application/vnd.apple.mpegurl");
const plays = OWN ? type => !!document.createElement("video").canPlayType(type)
  : type => !!window.MediaSource && MediaSource.isTypeSupported(type);

/** How this browser plays a movie's ``stream`` (as /api/media/movie/<id> has it):
 * {src, how: "own" | "hls"}, or null when it can't or there is none. */
export function streamOf(stream) {
  const src = streamFor(stream, plays);
  return src ? { src, how: OWN ? "own" : "hls" } : null;
}

/** Where the browser plays a stream or a file by itself (Safari): start with the film's
 * own sound, and with subtitles when it is in another language than the browser's.
 * Safari picks a soundtrack in the viewer's language, which can be a commentary.
 * ``stream``: the server's description of it, null for a file. */
export function startWithFilm(v, stream) {
  // (Not earlier: before this Safari goes back to its own choice.)
  v.addEventListener("canplay", () => {
    const sounds = [...v.audioTracks || []];
    if (!sounds.length) return;
    const own = sounds[filmSound(sounds, ((stream && stream.audio || []).find(a => a.default) || {}).name)];
    if (!own.enabled) own.enabled = true;
    for (const other of sounds) if (other !== own && other.enabled) other.enabled = false;
    const words = [...v.textTracks].filter(t => t.kind === "subtitles" || t.kind === "captions" || t.kind === "forced");
    const n = subtitlesFor(own.language, words.map(t => ({ lang: t.language, forced: isForced(t, stream && stream.subtitles) })), navigator.language);
    if (n >= 0) words.forEach((t, i) => { t.mode = i === n ? "showing" : "disabled"; });
  }, { once: true });
}

let library = null, hls = null;
function loadHls() {
  if (window.Hls) return Promise.resolve(window.Hls);
  if (!library) library = new Promise((ok, fail) => {
    const js = document.createElement("script");
    js.src = `/static/hls.js?v=${PAGE_VERSION}`;
    js.addEventListener("load", () => ok(window.Hls));
    js.addEventListener("error", () => { library = null; js.remove(); fail(new Error("The player could not load.")); });
    document.head.append(js);
  });
  return library;
}

/** Play the stream at ``src`` in ``v`` with hls.js, from ``start`` seconds. ``menus``:
 * the element its choices go in; ``failed``: called once when it can't go on. */
export async function playHls(v, src, start, stream, menus, failed) {
  let Hls;
  try { Hls = await loadHls(); } catch { if (v.isConnected) failed(); return; }
  if (!v.isConnected) return;  // (closed meanwhile)
  dropHls();
  // (No worker: the page's rules allow no script made on the fly, and these files need
  // no repacking. A small player gets the small picture.)
  const h = hls = new Hls({ enableWorker: false, capLevelToPlayerSize: true, startPosition: start || -1 });
  // Each kind of trouble gets one more try: a connection that dropped (again once
  // something has arrived), a picture the browser stumbled over.
  let mended = false, asked = false;
  h.on(Hls.Events.FRAG_BUFFERED, () => { asked = false; });
  h.on(Hls.Events.ERROR, (_, e) => {
    if (!e.fatal || h !== hls) return;
    if (e.type === Hls.ErrorTypes.NETWORK_ERROR && h.levels.length && !asked) { asked = true; h.startLoad(); return; }
    if (e.type === Hls.ErrorTypes.MEDIA_ERROR && !mended) {
      const going = !v.paused;
      mended = true; h.recoverMediaError();
      if (going) v.play().catch(() => {});
      return;
    }
    failed();
  });
  const draw = () => { if (h === hls) drawMenus(h, stream, menus); };
  for (const event of ["MANIFEST_PARSED", "AUDIO_TRACKS_UPDATED", "AUDIO_TRACK_SWITCHED", "SUBTITLE_TRACKS_UPDATED", "SUBTITLE_TRACK_SWITCH"])
    h.on(Hls.Events[event], draw);
  // The film's own sound comes first (the stream says which); in another language than
  // the browser's it comes with subtitles, once: they stay as the viewer leaves them.
  // (A moment later: hls.js turns them off right after it says which there are.)
  h.once(Hls.Events.SUBTITLE_TRACKS_UPDATED, () => setTimeout(() => {
    if (h !== hls) return;
    const main = (stream.audio || []).find(a => a.default) || {};
    const n = subtitlesFor(main.language, h.subtitleTracks, navigator.language);
    if (n >= 0) h.subtitleTrack = n;
  }));
  menus.onchange = ev => {
    const n = +ev.target.value;
    if (ev.target.name === "sound") h.audioTrack = n;
    else if (ev.target.name === "words") h.subtitleTrack = n;
    else h.nextLevel = n;
  };
  h.loadSource(src);
  h.attachMedia(v);
  v.play().catch(() => { /* not without a tap (after a reload): the controls are there */ });
}

/** Let go of what plays (the player is going away). */
export function dropHls() {
  const h = hls;
  hls = null;
  if (h) h.destroy();
}

function drawMenus(h, stream, box) {
  const menu = (name, label, rows, now) => `<label>${label} <select name="${name}">${rows.map(([value, words]) =>
    `<option value="${value}"${value === now ? " selected" : ""}>${esc(words)}</option>`).join("")}</select></label>`;
  const picture = level => (stream.qualities.find(q => q.width === level.width) || {}).label || `${level.height}p`;
  const on = box.contains(document.activeElement) ? document.activeElement.name : null;
  box.innerHTML = [
    h.audioTracks.length > 1 ? menu("sound", "Soundtrack", h.audioTracks.map((t, i) => [i, t.name]), h.audioTrack) : "",
    h.subtitleTracks.length ? menu("words", "Subtitles", [[-1, "Off"], ...h.subtitleTracks.map((t, i) => [i, t.name])], h.subtitleTrack) : "",
    h.levels.length > 1 ? menu("picture", "Picture", [[-1, "Automatic"], ...h.levels.map((l, i) => [i, picture(l)]).reverse()],
      h.autoLevelEnabled ? -1 : h.nextLevel) : "",
  ].join("");
  if (on && box.querySelector(`[name="${on}"]`)) box.querySelector(`[name="${on}"]`).focus();
}
