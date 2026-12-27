// main.js: the page's entry (index.html loads only this file). It loads every other file,
// runs their setup steps in page order, then signs in or opens a welcome link.

import { state } from "./core.js";
import { api, showLogin, start } from "./session.js";
import { showWelcome } from "./account.js";
import placesInit from "./places.js";
import sessionInit from "./session.js";
import facesInit from "./faces.js";
import castInit from "./cast.js";
import nowtagInit from "./nowtag.js";
import libraryInit from "./library.js";
import videoInit from "./video.js";
import addressInit from "./address.js";
import eventsInit from "./events.js";
import helpInit from "./help.js";
import accountInit from "./account.js";
import peopleInit from "./people.js";
import treeInit from "./tree.js";
import photosInit from "./photos.js";
import documentsInit from "./documents.js";
import navInit from "./nav.js";
import captionsInit from "./captions.js";
import albumsInit from "./albums.js";
import homeInit from "./home.js";
import mapInit from "./map.js";
import filtersInit from "./filters.js";
import extrasInit from "./extras.js";
import moviesInit from "./movies.js";
import showsInit from "./shows.js";
import uploadsInit from "./uploads.js";
import discsInit from "./discs.js";
import manageInit from "./manage.js";
import shareInit from "./share.js";
import mineInit from "./mine.js";
import addInit from "./add.js";
import deletedInit from "./deleted.js";
import explainInit from "./explain.js";
import tapeInit from "./tape.js";
import tapecutInit from "./tapecut.js";
import motionInit from "./motion.js";
import suggestInit from "./suggest.js";
import whoamiInit from "./whoami.js";
import whenInit from "./when.js";
import finderInit from "./finder.js";

// Every file is loaded: now each does its setup, in the order of the page.
for (const init of [
  placesInit, sessionInit, facesInit, castInit, nowtagInit, libraryInit, videoInit,
  addressInit, eventsInit, helpInit, accountInit, peopleInit, treeInit,
  photosInit, documentsInit, navInit, captionsInit, albumsInit, homeInit, mapInit, filtersInit,
  extrasInit, moviesInit, showsInit, uploadsInit, discsInit, manageInit, shareInit, mineInit, addInit, deletedInit, explainInit,
  tapeInit, tapecutInit, motionInit, suggestInit, whoamiInit, whenInit, finderInit,
]) init();

const welcome = new URLSearchParams(location.hash.slice(1)).get("welcome");
if (welcome) {
  // Keep the one-time token out of the address bar and history.
  history.replaceState(null, "", location.pathname + location.search);
  showWelcome(welcome);
} else {
  api("/api/me").then(r => {
    if (r.user) { state.user = r.user; start(); } else showLogin();
  }).catch(() => showLogin());
}
