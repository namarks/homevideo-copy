// core.js: what every file shares: finding an element, escaping text, the page's state.
// It may import search.js only (which needs owners.js, and that nothing), so it is always loaded before the files that use it.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { CLUTTER_KEYS, FACETS } from "./search.js";

export const $ = sel => document.querySelector(sel);
export const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g,
  c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
export const enc = encodeURIComponent;
/** Whether someone is writing there: in a text field now, or one has what is not sent yet. */
export const typingIn = sel => [...document.querySelectorAll(`${sel} input:not([type=checkbox], [type=radio], [type=range]), ${sel} textarea`)]
  .some(el => el === document.activeElement || el.value !== el.defaultValue);
/** What a history entry keeps besides its address: the play list of the video
 * open there, so Back and Forward bring back the list it was opened from; and, for
 * a phone's open filters, the address under them (filters.js). */
export const histState = () => {
  const under = state.filters ? state.filters.under : null;
  return state.playList || under !== null ? { ...(state.playList && { playList: state.playList }), ...(under !== null && { under }) } : null;
};

export const state = {
  user: null, scenes: [], items: [], byId: new Map(), vocab: {}, aliases: {}, shown: 0,
  picked: Object.fromEntries(FACETS.map(([k]) => [k, new Set()])),
  parsed: [], results: [], sections: [], inside: new Set(), open: null, editing: false, expanded: new Set(),
  hideCls: new Set(CLUTTER_KEYS),  // (inside: the ids of what stands in a stack of the grid, stacks.js)
  filters: null,  // {under} while a phone's Filters sheet is open (filters.js)
  playList: null,  // {ids, label}: the row or list the open video came from (library.js setPlayList)
};
