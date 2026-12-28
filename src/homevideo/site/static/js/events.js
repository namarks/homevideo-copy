// events.js: the search box, the filters and the keys of the library and the video page.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { CLUTTER_KEYS, FACETS, itemKind } from "./search.js";
import { $, enc, state } from "./core.js";
import { api } from "./session.js";
import { onScreenTick } from "./cast.js";
import { clearAll, gridPlayList, load, refresh, setPlayList } from "./library.js";
import {
  addPersonChip, closeScene, openScene, renderInfo, saveEdit, seekTo, showHistory, step,
  stepClip, tl, updatePlayhead
} from "./video.js";
import { readHash, syncAddress } from "./address.js";
import { openMovies } from "./movies.js";
import { openSceneAt } from "./people.js";
import { openPhotoView, playClip } from "./photos.js";
import { closeSections } from "./nav.js";
import { saveProgress } from "./home.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- events ----

let typing;
setup.push(() => {
  $("#q").addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(refresh, 120); });
  $("#sort").addEventListener("change", ev => { state.sort = ev.target.value; refresh(); });
  for (const el of document.querySelectorAll("[data-home]")) el.addEventListener("click", ev => {
    ev.preventDefault(); closeSections(); $("#q").value = "";
    if (state.user.movies_only) { openMovies(); syncAddress(); return; }
    for (const [k] of FACETS) state.picked[k].clear();
    state.hideCls = new Set(CLUTTER_KEYS);
    state.home = true;
    closeScene(false); refresh(); window.scrollTo(0, 0);
  });

  document.addEventListener("click", ev => {
    const t = ev.target.closest("[data-clutter],[data-clutter-all],[data-blank],[data-pick],[data-unpick],[data-remove-parsed],[data-open],[data-open-item],[data-filter],[data-expand],[data-seek],[data-drop-person],[data-del-comment],#clear,#edit,#edit-cancel,#history,#person-add");
    if (!t) return;
    if (t.dataset.open) {
      ev.preventDefault();
      // Next and Keep playing go on through what was shown here, in its order.
      // (A map pin's list set its own, map.js.)
      if (t.closest("#grid")) gridPlayList(); else if (!t.closest("#map-panel")) setPlayList(null);
      // (Found by what was said: the video opens where it is said.)
      if (+t.dataset.at > 0) openSceneAt(t.dataset.open, Math.max(0, +t.dataset.at - 2)); else openScene(t.dataset.open);
      return;
    }
    if (t.dataset.openItem) {
      ev.preventDefault();
      // The items of that kind among the results, so the viewer steps through them in order.
      const kind = itemKind(state.results.find(x => x.id === t.dataset.openItem) || {});
      const same = state.results.filter(x => itemKind(x) === kind && !state.inside.has(x.id));  // (what stands there: not what is in the stacks)
      openPhotoView(same, same.findIndex(x => x.id === t.dataset.openItem));
      if (+t.dataset.at > 0) playClip(Math.max(0, +t.dataset.at - 2));  // (a phone's video: where it was found)
      return;
    }
    if (t.dataset.clutter) {
      const k = t.dataset.clutter;
      state.hideCls.has(k) ? state.hideCls.delete(k) : state.hideCls.add(k);
      refresh(); return;
    }
    if (t.dataset.clutterAll) {
      state.hideCls = new Set(t.dataset.clutterAll === "hide" ? CLUTTER_KEYS : []);
      refresh(); return;
    }
    if (t.dataset.blank !== undefined) { $("#blank").checked = !$("#blank").checked; refresh(); return; }
    if (t.dataset.pick) {
      const set = state.picked[t.dataset.pick];
      const v = t.dataset.value;
      const fromSearch = state.parsed.find(p => p.kind === t.dataset.pick && p.value === v);
      if (fromSearch) removeParsed(fromSearch.start, fromSearch.end);
      else if (set.has(v)) set.delete(v); else set.add(v);
      refresh(); return;
    }
    if (t.dataset.unpick) { state.picked[t.dataset.unpick].delete(t.dataset.value); refresh(); return; }
    if (t.dataset.removeParsed) {
      const [a, b] = t.dataset.removeParsed.split("-").map(Number);
      removeParsed(a, b); refresh(); return;
    }
    if (t.dataset.filter) {
      closeScene(true);
      state.picked[t.dataset.filter].add(t.dataset.value); refresh();
      window.scrollTo(0, 0); return;
    }
    if (t.dataset.expand) {
      const k = t.dataset.expand;
      state.expanded.has(k) ? state.expanded.delete(k) : state.expanded.add(k);
      refresh(); return;
    }
    if (t.dataset.seek !== undefined) {
      const v = $("#video"); v.currentTime = +t.dataset.seek; v.play().catch(() => {}); return;
    }
    if (t.dataset.dropPerson) { t.closest(".edit-chip").remove(); return; }
    if (t.dataset.delComment) {
      api(`/api/comments/${t.dataset.delComment}`, { method: "DELETE" }).then(() => load()).then(() => { refresh(); renderInfo(); });
      return;
    }
    if (t.id === "clear") { clearAll(); return; }
    if (t.id === "edit") { state.editing = true; renderInfo(); return; }
    if (t.id === "edit-cancel") { state.editing = false; renderInfo(); return; }
    if (t.id === "history") { showHistory(); return; }
    if (t.id === "person-add") { addPersonChip(); return; }
  });
});

function removeParsed(a, b) {
  const q = $("#q").value;
  $("#q").value = (q.slice(0, a) + q.slice(b)).replace(/\s+/g, " ").trim();
}

setup.push(() => {
  document.addEventListener("keydown", ev => {
    if (ev.target.id === "person-input" && ev.key === "Enter") { ev.preventDefault(); addPersonChip(); return; }
    if (!$("#faces").hidden) return;  // the faces sheet has its own keys
    // (So has a photo opened over the video, which its own Escape has just closed.)
    if (!$("#photo-view").hidden || (ev.target.closest && ev.target.closest("#photo-view"))) return;
    if (!state.open || /INPUT|TEXTAREA|SELECT/.test(ev.target.tagName)) return;
    const v = $("#video");
    if (ev.key === "Escape") closeScene();
    else if (ev.key === "[") stepClip(-1);
    else if (ev.key === "]") stepClip(1);
    else if (ev.key === "PageUp") step(-1);
    else if (ev.key === "PageDown") step(1);
    else if (ev.target.tagName === "VIDEO") return;  // the player's own keys
    else if (ev.key === "ArrowLeft") { ev.preventDefault(); seekTo(Math.max(0, v.currentTime - 10)); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); seekTo(v.currentTime + 10); }
    else if (ev.key === " " && ev.target.tagName !== "BUTTON") { ev.preventDefault(); v.paused ? v.play() : v.pause(); }
  });

  document.addEventListener("submit", async ev => {
    if (ev.target.id === "edit-form") { ev.preventDefault(); saveEdit(ev.target); }
    if (ev.target.id === "comment-form") {
      ev.preventDefault();
      const text = ev.target.text.value.trim();
      if (!text) return;
      const s = state.byId.get(state.open);
      try {
        const r = await api(`/api/scenes/${enc(s.id)}/comments`, { method: "POST", body: { text } });
        s.comments = r.comments; s._hay = null;
        renderInfo(); refresh();
      } catch (e) { alert(e.message); }
    }
  });

  $("#scene-close").addEventListener("click", () => closeScene());
  $("#scene-prev").addEventListener("click", () => step(-1));
  $("#scene-next").addEventListener("click", () => step(1));
  window.addEventListener("popstate", readHash);

  $("#video").addEventListener("timeupdate", () => {
    if (!tl.dragging && tl.pending === null) updatePlayhead($("#video").currentTime);
    onScreenTick("scene", $("#video").currentTime);
    onScreenTick("edit", $("#video").currentTime);
  });
  document.addEventListener("timeupdate", ev => {
    if (ev.target.id === "label-video") onScreenTick("label", ev.target.currentTime);
  }, true);
  $("#video").addEventListener("ended", () => {
    saveProgress(true);
    if ($("#play-on").checked) step(1, true);
  });
  $("#video").addEventListener("pause", () => saveProgress(true));
  $("#video").addEventListener("timeupdate", () => saveProgress(false));
  $("#play-on").addEventListener("change", ev => { try { localStorage.setItem("playOn", ev.target.checked ? "1" : ""); } catch (e) { /* private mode */ } });
  try { $("#play-on").checked = localStorage.getItem("playOn") !== ""; } catch (e) { $("#play-on").checked = true; /* private mode */ }
  $("#video").addEventListener("ratechange", () => { $("#speed").value = String($("#video").playbackRate); });
});
