// Browser smoke test of the family site, on the made-up demo library
// (`python -m homevideo.site demo DIR`). It walks the paths the family uses most
// (sign in, Home, a video, search, People, a person, the trees, Help label, a
// document, a phone video, favorites and albums, a photo caption, the search by what was said, the map, Back and reload) on a desktop and a phone, as an admin and as a
// view-only login, and fails on any page error.
//
//   node tests/browser/smoke.js http://127.0.0.1:8811 family-demo
//
// tests/test_site_browser.py builds the demo, serves it and runs this.
const { chromium, devices } = require("playwright");

const [base, password] = process.argv.slice(2);
if (!base || !password) { console.error("usage: smoke.js URL PASSWORD"); process.exit(2); }

const WAIT = 15000;
let step = "start";
const errors = [];

async function open(browser, login, options = {}) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, ...options });
  const page = await context.newPage();
  page.setDefaultTimeout(WAIT);
  page.on("pageerror", e => errors.push(`${login}: ${e}`));
  page.on("console", m => {
    // (A picture or page the login may not see answers 404 on purpose. ERR_CACHE_MISS: the
    // page looks for the lists the browser kept, and `page.route` below turns that off.)
    if (m.type() === "error" && !/status of 40[134]|ERR_CACHE_MISS/.test(m.text())) errors.push(`${login}: ${m.text()}`);
  });
  await page.goto(base + "/");
  await page.fill("input[name=username]", login);
  await page.fill("input[name=password]", password);
  await page.click("#login-form button");
  await page.waitForSelector("#homepage:not([hidden])");
  // (Home is drawn a moment before the page's own address is read: nobody taps that soon.)
  await page.waitForLoadState("networkidle");
  return page;
}

const shown = (page, sel) => page.waitForSelector(sel, { state: "visible" });
const gone = (page, sel) => page.waitForSelector(sel, { state: "hidden" });
// One search box at a time: the top bar's, saying what it finds in the place shown (finder.js).
async function oneBox(page, says) {
  const seen = await page.evaluate(() => ["#q", "#find", "#movies-find", "#people-q", "#dc-find", "#tree-find"]
    .map(id => document.querySelector(id)).filter(el => el && el.getClientRects().length).map(el => el.placeholder).join());
  check(seen === says, `the search boxes in sight are "${seen}", not "${says}"`);
}
function check(ok, what) { if (!ok) throw new Error(what); }
// What kind of thing: the tabs over the library's page. From anywhere else the menu's
// Library leads there first ("" = All).
async function kind(page, label) {
  const tab = `#nav-kinds [data-kind-tab="${label}"]`;
  if (!await page.locator(tab).isVisible()) await page.click("#library-open");
  await page.click(tab);
}
// A box can be drawn only on a picture that has come in (the viewer ignores a
// press on one still loading): on a slow runner the drag could come first.
// (In full: the small one stands there first, and must not change places with it meanwhile.)
const pictureIn = page => page.waitForFunction(() => {
  const img = document.querySelector("#pv-img");
  return img && img.complete && img.naturalWidth > 0 && img.getAttribute("src") === img.dataset.want;
});
// The address follows a tap a moment later: wait for it. ``want`` is the whole
// hash, or a pattern it must match.
async function at(page, want, what) {
  const test = want instanceof RegExp ? { re: want.source } : { is: want };
  try {
    await page.waitForFunction(t => t.re ? new RegExp(t.re).test(location.hash) : location.hash === t.is, test);
  } catch (e) {
    throw new Error(`${what} (the address is "${await page.evaluate(() => location.hash)}")`);
  }
}

async function desktop(browser) {
  step = "sign in as the admin: Home";
  const page = await open(browser, "ben");
  // What the page asks to have changed about people: each such request says who it
  // means by id, beside the name (checked in the steps that make one).
  const asked = [];
  page.on("request", r => {
    if (r.method() === "POST" && /\/api\/(people\/|person-visibility|faces\/)/.test(r.url()))
      try { asked.push([new URL(r.url()).pathname, r.postDataJSON() || {}]); } catch (e) { /* not JSON */ }
  });
  const byId = (path, field = "name_id") => asked.some(([p, b]) => p === path && Number.isInteger(b[field]));
  // (Home is drawn again once photos and people arrive: wait for what is found in them.)
  await page.waitForFunction(() => document.querySelector("#homepage .htrip") && document.querySelector("#homepage .hface"))
    .catch(() => { throw new Error("Home has no trips or faces"); });
  await at(page, "", "Home should be the bare address");

  step = "Home opens on one large picture: its button opens it, the bar over it turns solid below it";
  // (Which one depends on the day the test runs: this day in past years, or a memory.)
  await shown(page, "#homepage .hero .hero-cap h2");
  const hero = await page.evaluate(() => {
    const h = document.querySelector("#homepage .hero").getBoundingClientRect(), t = document.querySelector("#top").getBoundingClientRect();
    return { top: h.top - t.top, right: t.right - h.right, when: document.querySelector(".hero-cap small").textContent };
  });
  check(Math.abs(hero.top) < 2 && Math.abs(hero.right) < 2, `the large picture does not fill the top of the page: ${JSON.stringify(hero)}`);
  check(/^(On this day|Around this time of year), \d+ years? ago$|^A memory from /.test(hero.when), `the large picture says "${hero.when}"`);
  const barLies = () => page.evaluate(() => getComputedStyle(document.querySelector("#top")).backgroundImage !== "none");
  check(await barLies(), "the top bar does not lie over the picture");
  await page.evaluate(() => window.scrollTo(0, 900));
  await page.waitForFunction(() => document.body.classList.contains("hero-past"));
  check(!await barLies(), "past the picture, the top bar is still see-through");
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForFunction(() => !document.body.classList.contains("hero-past"));
  await page.click("#homepage .hero-go");
  await at(page, /^#(scene|item)=/, "the large picture's button does not open it");
  await page.goBack();
  await shown(page, "#homepage .hero-go");

  step = "Home's rows: whole cards, and an arrow shows the next ones";
  const wideView = page.viewportSize();
  await page.setViewportSize({ width: 720, height: 800 });  // (the demo's few faces all fit on a wide page)
  const rowState = () => page.evaluate(() => {
    const wrap = document.querySelector("#homepage .hwrap-faces");
    const row = wrap.querySelector(".hfaces"), box = row.getBoundingClientRect();
    const cut = [...row.children].filter(c => {
      const b = c.getBoundingClientRect();
      return b.right > box.left + 1 && b.left < box.right - 1 && (b.left < box.left - 1 || b.right > box.right + 1);
    }).length;
    const home = document.querySelector("#homepage"), top = document.querySelector("#top");
    return { cut, left: Math.round(row.scrollLeft), prev: !wrap.querySelector(".hstep-prev").hidden,
      next: !wrap.querySelector(".hstep-next").hidden, bar: row.offsetHeight - row.clientHeight,
      gap: Math.round(top.getBoundingClientRect().right - home.getBoundingClientRect().right) };
  });
  await page.waitForFunction(() => !document.querySelector("#homepage .hwrap-faces .hstep-next").hidden);
  let rs = await rowState();
  check(rs.cut === 0 && rs.bar === 0, `a Home row cuts ${rs.cut} cards or shows a scroll bar (${rs.bar}px)`);
  check(rs.next && !rs.prev, "the faces row should offer more, and nothing before");
  check(rs.gap === 0, `Home stops ${rs.gap}px short of the page's right edge`);
  await page.click("#homepage .hwrap-faces .hstep-next");
  await page.waitForFunction(() => document.querySelector("#homepage .hfaces").scrollLeft > 100);
  await page.waitForTimeout(600);  // (the row glides to its place)
  rs = await rowState();
  check(rs.cut === 0 && rs.prev, "after the arrow, the row should show whole cards and a way back");
  await page.click("#homepage .hwrap-faces .hstep-prev");
  await page.waitForFunction(() => document.querySelector("#homepage .hfaces").scrollLeft === 0);
  await page.setViewportSize(wideView);

  step = "Home: a decade and a trip open the library at just that, and Back returns";
  await page.click('#homepage [data-home-decade="1990s"]');
  await shown(page, "main.results .card[data-open]");
  await at(page, /decades=1990s/, "a decade should be in the address");
  await page.goBack();
  await shown(page, "#homepage .htrip");
  await page.click('#homepage .htrip:has-text("Sample Cove")');
  await at(page, /days=2021-10-02/, "a trip's days should be in the address");
  await shown(page, '.chip[data-unpick="days"]:has-text("Oct 2 – 3, 2021")');
  const trip = await page.locator("main.results .card").count();
  check(trip === 16, `the trip shows ${trip} of its 16 photos`);
  await page.reload();
  await shown(page, '.chip[data-unpick="days"]');
  await page.goBack();
  await shown(page, "#homepage .htrip");

  step = "Home: one question, answered on the person's own page";
  await page.click("#homepage .hask button");
  await shown(page, "#people #p-name");
  await page.goBack();
  await shown(page, "#homepage");
  // With every face named it asks about a video, and Answer opens that very one
  // (not the family questions Help label starts with).
  await page.route("**/api/people*", async r => { const a = await r.fetch(), b = await a.json(); await r.fulfill({ response: a, json: { ...b, unknown: [] } }); });
  await page.reload();
  await shown(page, "#homepage .hask-pic");
  const asks = await page.getAttribute("#homepage .hask button", "data-home-label");
  await page.click("#homepage .hask button");
  await shown(page, "#labeler .label-frames img");
  const opened = await page.getAttribute("#labeler .label-frames img", "src");
  check(opened.includes(`/${encodeURIComponent(asks)}/`), `Home asked about ${asks}, Help label opened ${opened}`);
  await page.unroute("**/api/people*");
  await page.goBack();
  await shown(page, "#homepage");
  await page.reload();
  await shown(page, "#homepage .htrip");

  step = "the library, and Back to Home";
  await kind(page, "");
  await shown(page, "main.results .card[data-open]");
  await at(page, /lib=1/, "the library should be lib=1");
  const all = await page.locator("main.results .card").count();
  check(all >= 40, `the library shows ${all} cards`);
  await page.goBack();
  await shown(page, "#homepage");

  step = "search narrows the library";
  await page.fill("#q", "birthday");
  await shown(page, "main.results .card[data-open]");
  await page.waitForFunction(n => document.querySelectorAll("main.results .card").length < n, all);
  await at(page, /q=birthday/, "the search is not in the address");

  step = "the search helps from the first letters, and says so when nothing fits";
  await page.fill("#q", "gre");
  await shown(page, '#suggest .sg:has-text("Greta Example"):has-text("Person")');
  await page.click('#suggest .sg:has-text("Greta Example")');
  await at(page, /people=Greta(\+|%20)Example/, "a person from the search's suggestions is not what the library shows");
  check(await page.inputValue("#q") === "", "the letters typed stay in the search");
  await page.click('.chip[data-unpick="people"]');
  await page.fill("#q", "2021");
  await shown(page, '#suggest .sg:has-text("2021")');
  await page.fill("#q", "xqzvw");
  await shown(page, '#suggest .sg-none:has-text("Nothing fits")');
  check(await page.locator("#suggest .sg").count() > 1, "nothing is offered to someone who found nothing");
  await page.fill("#q", "birthday");
  await shown(page, "main.results .card[data-open]");
  await gone(page, "#suggest .sg-none");

  step = "a video opens at its own address, its file is served, and Back closes it";
  await page.click("main.results .card[data-open]");
  await shown(page, "#scene");
  await at(page, /scene=/, "the video is not in the address");
  // (Asked for by range, as a player does. Not played: a test browser may lack the codec.)
  const video = await page.evaluate(async () => {
    const r = await fetch(document.querySelector("#video").src, { headers: { Range: "bytes=0-99" } });
    return `${r.status} ${r.headers.get("content-type")} ${(await r.arrayBuffer()).byteLength}`;
  });
  check(video === "206 video/mp4 100", "the video's first bytes answered " + video);
  await page.goBack();
  await gone(page, "#scene");

  step = "Next and Keep playing go through the list the video was opened from, in its order";
  await page.fill("#q", "");
  await kind(page, "");
  await page.selectOption("#sort", "new");
  await page.waitForFunction(() => document.querySelectorAll("main.results .card[data-open]").length > 2);
  const ids = await page.$$eval("main.results .card[data-open]", els => els.map(e => e.dataset.open));
  await page.click(`main.results .card[data-open="${ids[0]}"]`);
  await shown(page, "#scene");
  const pos = await page.textContent("#scene-pos");
  check(/^Video 1 of \d+ in .+, newest first$/.test(pos), `the position says "${pos}"`);
  await page.click("#scene-next");
  await at(page, new RegExp(`scene=${encodeURIComponent(ids[1])}(&|$)`), "Next did not open the second card of the list");
  // (The end of a video, as the player tells it: Keep playing opens the one after.)
  await page.evaluate(() => {
    const box = document.querySelector("#play-on");
    if (!box.checked) box.click();
    document.querySelector("#video").dispatchEvent(new Event("ended"));
  });
  await at(page, new RegExp(`scene=${encodeURIComponent(ids[2])}(&|$)`), "Keep playing did not open the third card of the list");
  await page.evaluate(() => { const box = document.querySelector("#play-on"); if (box.checked) box.click(); });
  await page.keyboard.press("Escape");
  await gone(page, "#scene");
  await page.click(`main.results .card[data-open="${ids[ids.length - 1]}"]`);
  await shown(page, "#scene");
  check(await page.locator("#scene-next").isDisabled(), "Next is not off at the end of the list");
  await page.keyboard.press("Escape");
  await gone(page, "#scene");

  step = "Next up: what plays after this one, one tap away";
  await page.click(`main.results .card[data-open="${ids[0]}"]`);
  await shown(page, "#next-up .nu");
  const upNext = await page.$$eval("#next-up .nu", els => els.map(e => e.dataset.next));
  check(upNext.join() === ids.slice(1, 1 + upNext.length).join() && upNext.length > 1, `Next up shows ${upNext}, the list goes on with ${ids.slice(1, 4)}`);
  await page.click(`#next-up .nu[data-next="${ids[2]}"]`);
  await at(page, new RegExp(`scene=${encodeURIComponent(ids[2])}(&|$)`), "a video in Next up does not open");
  check(await page.getAttribute("#next-up .nu", "data-next") === ids[3], "Next up does not go on from the video that is open");
  await page.keyboard.press("Escape");
  await gone(page, "#scene");
  await page.selectOption("#sort", "old");

  step = "a video from a Home row: Next goes on through that row, not the video's tape";
  // Two videos half watched (one from the middle of the list) make a "Pick up where you left off" row.
  const half = [ids[ids.length - 1], ids[Math.floor(ids.length / 2)]];
  const saveAt = (sids, done) => page.evaluate(async ([list, done]) => {
    for (const sid of list) await fetch("/api/progress", { method: "POST", credentials: "same-origin",
      headers: { "X-Requested-With": "fetch", "Content-Type": "application/json" },
      body: JSON.stringify({ item: "scene:" + sid, position: done ? 600 : 30, duration: 600 }) });
  }, [sids, done]);
  await saveAt(half, false);
  await page.goto(base + "/");
  await shown(page, '#homepage [data-home-row="continue"] .hcard');
  const row = await page.$$eval('#homepage [data-home-row="continue"] [data-home-scene]', els => els.map(e => e.dataset.homeScene));
  check(row.length === 2, `"Pick up where you left off" has ${row.length} videos`);
  await page.click(`#homepage [data-home-row="continue"] [data-home-scene="${row[0]}"]`);
  await shown(page, "#scene");
  const rowPos = await page.textContent("#scene-pos");
  check(rowPos === "Video 1 of 2 in what you were watching", `the position says "${rowPos}"`);
  await page.click("#scene-next");
  await at(page, new RegExp(`scene=${encodeURIComponent(row[1])}(&|$)`), "Next did not open the row's second video");
  check(await page.locator("#scene-next").isDisabled(), "Next is not off at the end of the row");
  await page.keyboard.press("Escape");
  await gone(page, "#scene");
  // Back brings the video back with the list it came from, not by date.
  await page.goBack();
  await shown(page, "#scene");
  const backPos = await page.textContent("#scene-pos");
  check(backPos === "Video 2 of 2 in what you were watching", `after Back the position says "${backPos}"`);
  await page.keyboard.press("Escape");
  await gone(page, "#scene");
  await saveAt(half, true);
  await page.goto(base + "/");
  await shown(page, "#homepage");

  step = "a face named from a playing video: the video waits behind the Faces sheet, and goes on after";
  const withFaces = await page.evaluate(async list => {
    for (const sid of list) {
      const f = await (await fetch(`/api/scenes/${encodeURIComponent(sid)}/faces`, { credentials: "same-origin" })).json();
      if (f.stills.some(faces => faces.some(x => !x.name && !x.aside))) return sid;
    }
    return null;
  }, ids);
  check(withFaces, "the demo should have a video with a face nobody has named");
  await page.goto(base + "/#scene=" + encodeURIComponent(withFaces));
  // (The naming is behind one line: a video's page shows only who has a name.)
  await shown(page, '#scene .name-line:has-text("no name yet")');
  check(await page.locator("#scene .fcast.who").count() === 0, "a video's page asks about faces before anyone wants to help");
  await page.click("#scene .name-line");
  await shown(page, "#scene .fcast.who");
  // (A test browser may lack the codec, so the player's own answers are stood in for:
  // what counts is what the page asks of it.)
  await page.evaluate(() => {
    const v = document.querySelector("#video"), p = window.__player = { playing: true, asked: [] };
    Object.defineProperty(v, "paused", { configurable: true, get: () => !p.playing });
    v.pause = () => { p.playing = false; p.asked.push("pause"); };
    v.play = () => { p.playing = true; p.asked.push("play"); return Promise.resolve(); };
  });
  const playerAsked = () => page.evaluate(() => window.__player.asked.join());
  await page.click("#scene .fcast.who");
  await shown(page, "#faces-pop");
  check(await playerAsked() === "pause", "the video plays on behind the Faces sheet");
  await page.click("#faces-close");
  await gone(page, "#faces");
  check(await playerAsked() === "pause,play", "the video did not go on when the Faces sheet closed");
  // One that was paused stays paused.
  await page.evaluate(() => Object.assign(window.__player, { playing: false, asked: [] }));
  await page.click("#scene .fcast.who");
  await shown(page, "#faces-pop");
  await page.keyboard.press("Escape");
  await gone(page, "#faces");
  check(await playerAsked() === "", "the Faces sheet started a video that was paused");
  await page.evaluate(() => { const v = document.querySelector("#video"); delete v.paused; delete v.pause; delete v.play; });

  step = "faces named one by one: the picture large, names with pictures, a key each, on to the next";
  // (A video with a few faces to go through.)
  const manyFaces = await page.evaluate(async list => {
    for (const sid of list) {
      const f = await (await fetch(`/api/scenes/${encodeURIComponent(sid)}/faces`, { credentials: "same-origin" })).json();
      if ([...f.stills.flat(), ...f.video].filter(x => !x.name && !x.aside).length >= 3) return sid;
    }
    return null;
  }, ids);
  check(manyFaces, "the demo should have a video with three faces nobody has named");
  if (manyFaces !== withFaces) {
    await page.goto(base + "/#scene=" + encodeURIComponent(manyFaces));
    await shown(page, "#scene [data-face-queue]");
  }
  const facesLeft = () => page.evaluate(async sid => {
    const f = await (await fetch(`/api/scenes/${encodeURIComponent(sid)}/faces`, { credentials: "same-origin" })).json();
    return [...f.stills.flat(), ...f.video].filter(x => !x.name && !x.aside).length;
  }, manyFaces);
  const unnamedAtFirst = await facesLeft();
  await page.click("#scene [data-face-queue]");
  await shown(page, "#faces-pop .fpick");
  check((await page.textContent("#faces-left")).startsWith(String(unnamedAtFirst)),
    "the sheet does not say how many faces are without a name");
  // (The page waits for the picture before it sizes it.)
  await page.waitForFunction(() => {
    const img = document.querySelector("#faces-img");
    return img.naturalWidth > 0 && img.getBoundingClientRect().width > img.naturalWidth;
  }, null, { timeout: 10000 }).catch(() => check(false, "the picture is not shown larger than it was filmed"));
  await page.waitForFunction(() => !!document.querySelector("#faces-pop .pop-zoom").style.backgroundImage, null, { timeout: 10000 })
    .catch(() => check(false, "the face asked about is not shown again, larger"));
  check(await page.evaluate(() => document.querySelectorAll("#faces-boxes .fbox.on").length === 1),
    "the face asked about is not marked in the picture");
  const offered = await page.evaluate(() => [...document.querySelectorAll("#faces-pop .fpick")].map(b => ({
    name: b.dataset.faceName, pic: !!b.querySelector(".pimg").dataset.crop || !!b.querySelector(".pimg b"), key: b.querySelector("kbd").textContent })));
  check(offered.length > 1 && offered.length <= 9 && offered.every((o, i) => o.pic && o.key === String(i + 1)),
    "each name on offer should have a picture and a key: " + JSON.stringify(offered));
  // Skip passes a face over, and the next one is asked about.
  const askedFace = () => page.evaluate(() => document.querySelector("#faces-boxes .fbox.on").dataset.faceId);
  const firstAsked = await askedFace();
  await page.keyboard.press("s");
  await page.waitForFunction(was => { const on = document.querySelector("#faces-boxes .fbox.on"); return on && on.dataset.faceId !== was; },
    firstAsked, { timeout: 5000 }).catch(() => check(false, "Skip did not go on to another face"));
  // A key names the face, and the sheet goes on to the one after.
  const secondAsked = await askedFace();
  await page.keyboard.press("1");
  await page.waitForFunction(() => /^Saved: /.test(document.querySelector("#faces-msg").textContent), null, { timeout: 5000 })
    .catch(() => check(false, "the 1 key did not name the face"));
  check((await page.textContent("#faces-msg")).includes(offered[0].name), "the 1 key named someone other than the first on offer");
  check(byId(`/api/faces/${secondAsked}`), "a name picked for a face was sent without the id of the person");
  check(await facesLeft() === unnamedAtFirst - 1, "naming a face by its key did not save");
  await page.waitForFunction(was => {
    const on = document.querySelector("#faces-boxes .fbox.on");
    return on && !was.includes(on.dataset.faceId) && !!document.querySelector("#faces-pop:not([hidden]) .fpick");
  }, [firstAsked, secondAsked], { timeout: 5000 }).catch(() => check(false, "after a name the sheet did not go on to the next face"));
  // The few seconds around the picture can be played over it, and stopped.
  // (Asked and stopped in one go: a test browser may lack the codec to play it.)
  const moment = await page.evaluate(() => {
    const play = document.querySelector("#faces-play"), clip = document.querySelector("#faces-clip");
    play.click();
    const on = !clip.hidden && /Stop/.test(play.textContent);
    play.click();
    return { on, off: clip.hidden && /Play/.test(play.textContent) };
  });
  check(moment.on, "Play this moment did not put the video over the picture");
  check(moment.off, "the moment did not stop");
  // Undo takes the name off again.
  await page.keyboard.press("z");
  await page.waitForFunction(() => !/^Saved: /.test(document.querySelector("#faces-msg").textContent), null, { timeout: 5000 })
    .catch(() => check(false, "the Z key did not undo the name"));
  check(await facesLeft() === unnamedAtFirst, "Undo did not take the name off");
  await page.keyboard.press("Escape");
  await gone(page, "#faces");

  step = "a face named while the video plays: asked beside the player, which is not covered";
  // A moment with a face nobody has named on screen: just after a still that has one.
  const onScreenAt = await page.evaluate(async sid => {
    const get = async path => (await fetch(path, { credentials: "same-origin" })).json();
    const s = (await get("/api/library")).scenes.find(x => x.id === sid);
    const f = await get(`/api/scenes/${encodeURIComponent(sid)}/faces`);
    const i = f.stills.findIndex(faces => faces.some(x => !x.name && !x.aside));
    return i < 0 ? null : { t: s.frames[i][0] + 0.6, ids: f.stills[i].filter(x => !x.name && !x.aside).map(x => String(x.id)) };
  }, manyFaces);
  check(onScreenAt, "the demo video should have a still with a face nobody has named");
  await page.waitForSelector("#scene [data-nowtag]", { state: "attached", timeout: 15000 });
  check(await page.evaluate(() => document.querySelector("#scene .nowtag-row").hidden),
    "faces show as on screen before the video has played");
  // (The player's clock is stood in for: a test browser may lack the codec to play.)
  await page.evaluate(t => {
    const v = document.querySelector("#video");
    Object.defineProperty(v, "currentTime", { configurable: true, get: () => t, set: () => {} });
    v.dispatchEvent(new Event("timeupdate"));
  }, onScreenAt.t);
  await shown(page, "#scene .nowface");
  const nowIds = await page.$$eval("#scene .nowface", els => els.map(e => e.dataset.nowFace));
  check(nowIds.some(id => onScreenAt.ids.includes(id)), `the faces on screen (${onScreenAt.ids}) are not the ones shown (${nowIds})`);
  // Hide this folds all of it, also while someone is asked about.
  await page.click(`#scene .nowface[data-now-face="${nowIds[0]}"]`);
  await shown(page, "#scene .nowtag-panel .fpick");
  await page.click('#scene .face-row [data-naming=""]');
  await shown(page, "#scene .name-line");
  await gone(page, "#scene .nowtag-panel");
  await page.click("#scene .name-line");
  await shown(page, "#scene .nowface");
  await page.click(`#scene .nowface[data-now-face="${nowIds[0]}"]`);
  await shown(page, "#scene .nowtag-panel .fpick");
  check(await page.evaluate(() => document.querySelector("#faces").hidden), "naming beside the player opened the Faces sheet over the video");
  await page.waitForFunction(() => !!document.querySelector("#scene .nowtag-zoom").style.backgroundImage, null, { timeout: 10000 })
    .catch(() => check(false, "the face asked about beside the player is not shown larger"));
  const nowName = await page.getAttribute("#scene .nowtag-panel .fpick", "data-now-name");
  await page.click("#scene .nowtag-panel .fpick");
  await shown(page, "#scene .nowtag-panel [data-now-undo]");
  check((await page.textContent("#scene .nowtag-panel")).includes(`Saved: ${nowName}`), "the panel does not say what was saved");
  check(byId(`/api/faces/${nowIds[0]}`), "a name picked beside the player was sent without the id of the person");
  check(await facesLeft() === unnamedAtFirst - 1, "a name tapped beside the player did not save");
  check(await page.evaluate(() => document.querySelector("#faces").hidden && !document.querySelector("#scene").hidden),
    "the video page did not stay as it was after the save");
  check(!(await page.$(`#scene .nowface[data-now-face="${nowIds[0]}"]`)), "the named face is still asked about");
  await page.click("#scene .nowtag-panel [data-now-undo]");
  await page.waitForFunction(() => /Undone/.test(document.querySelector("#scene .nowtag-panel").textContent), null, { timeout: 5000 })
    .catch(() => check(false, "Undo beside the player did nothing"));
  check(await facesLeft() === unnamedAtFirst, "Undo beside the player did not take the name off");
  // With nothing more on offer the panel can still be closed (on a phone it holds the player's controls back).
  await page.click("#scene .nowtag-panel [data-now-close]");
  await page.waitForFunction(() => document.querySelector("#scene .nowtag-panel").hidden, null, { timeout: 5000 })
    .catch(() => check(false, "the panel beside the player cannot be closed once it has said what was saved"));
  // A save that is slow to answer does not take the panel back from someone who has
  // closed it meanwhile (or gone on to another face).
  let letSaveGo;
  const saveHeld = new Promise(done => { letSaveGo = done; });
  const slowSave = `**/api/faces/${nowIds[0]}`;
  await page.route(slowSave, async route => { await saveHeld; await route.continue(); });
  await page.click(`#scene .nowface[data-now-face="${nowIds[0]}"]`);
  await shown(page, "#scene .nowtag-panel .fpick");
  const slowAnswer = page.waitForResponse(r => r.url().endsWith(`/api/faces/${nowIds[0]}`) && r.request().method() === "POST");
  await page.click("#scene .nowtag-panel .fpick");
  await page.click("#scene .nowtag-panel [data-now-close]");
  letSaveGo();
  const slowBatch = (await (await slowAnswer).json()).batch;
  await page.waitForSelector(`#scene .nowface[data-now-face="${nowIds[0]}"]`, { state: "detached", timeout: 5000 })
    .catch(() => check(false, "a name saved after the panel was closed did not take the face off the row"));
  check(await page.evaluate(() => document.querySelector("#scene .nowtag-panel").hidden),
    "a save answered late opened the panel again after it was closed");
  await page.unroute(slowSave);
  await page.evaluate(async ([batch, scene]) => {
    await fetch("/api/faces/undo", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" }, body: JSON.stringify({ batch, scene }) });
  }, [slowBatch, manyFaces]);
  check(await facesLeft() === unnamedAtFirst, "the name saved late could not be undone");
  await page.evaluate(() => { delete document.querySelector("#video").currentTime; });

  await page.keyboard.press("Escape");
  await gone(page, "#scene");
  await page.goto(base + "/");
  await shown(page, "#homepage");

  step = "People, a person, their address after a reload";
  await page.fill("#q", "");
  await page.click("#people-open");
  await shown(page, "#people-body .pcard");
  await at(page, /(^#|&)view=people$/, "People should be view=people");
  // As an album: the closest first, large, in words; then each side of the family; nobody counted.
  const album = await page.evaluate(() => [...document.querySelectorAll("#people-body .pgroup")].map(g =>
    ({ title: g.querySelector("h2").textContent, large: !!g.querySelector(".large"), who: [...g.querySelectorAll(".pcard")].map(c => [c.dataset.pName, c.querySelector(".pmeta").textContent]) })));
  check(album[0].title === "Closest to you" && album[0].large, `People begins with "${album[0].title}"`);
  const closest = new Map(album[0].who);
  check(closest.get("Greta Example").startsWith("Your ") && closest.get("Gilbert Elder").startsWith("Your grand"), `what someone is to you: ${JSON.stringify(album[0].who)}`);
  check(album.slice(1).some(g => g.who.some(([n]) => n === "Meg Stone")), "a cousin is not on their side of the family");
  check(album[album.length - 1].title === "Friends and others" && album[album.length - 1].who.some(([n]) => n === "Clara Baker"), "who is no relative should come last");
  check(!album.some(g => g.who.some(([, says]) => /video|photo|face/.test(says))), "someone's pictures are counted");
  // The search box finds people here, also from someone's page, and is the library's again after.
  await oneBox(page, "Find a person");
  await page.fill("#find", "gilb");
  await page.waitForFunction(() => document.querySelectorAll("#people-body .pcard").length === 1);
  await page.click('#people-body .pcard:has-text("Gilbert Elder")');
  await shown(page, "#people-body .phead h2");
  await oneBox(page, "Find a person");
  check(await page.inputValue("#find") === "", "what was looked for stays in the box on someone's page");
  await page.locator("#find").pressSequentially("clara b");
  await shown(page, '#people-body .pcard:has-text("Clara Baker")');
  check(await page.inputValue("#find") === "clara b", "letters get lost on the way from someone's page to everyone");
  await at(page, /(^#|&)view=people$/, "looking for someone does not lead to everyone");
  await page.goBack();
  await shown(page, '#people-body .phead h2:has-text("Gilbert Elder")');
  await page.click("#home-open");
  await gone(page, "#people");
  await oneBox(page, "Search a name, a place or a year");
  check(await page.inputValue("#q") === "", "a person looked for is in the library's search");
  await page.click("#people-open");
  await page.click('#people-body .pcard:has-text("Gilbert Elder")');
  await shown(page, "#people-body .phead h2");
  await at(page, /(^#|&)person=Gilbert\+Elder&pid=\d+$/, "a person's page should be person=<name>&pid=<their id>");
  await page.reload();
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Gilbert Elder");
  // Their life in chapters: "See all" opens the library at them in those years, a
  // name beside "With" at the two of them together, and Back returns to the page.
  await shown(page, "#people-body .pch .pch-pic img");
  const seeAll = page.locator("#people-body .pch [data-p-years]").first(), years = await seeAll.getAttribute("data-p-years");
  const promised = +(await seeAll.textContent()).match(/(\d+) video/)[1];
  await seeAll.click();
  await shown(page, `.chip[data-unpick="days"][data-value="${years}"]`);
  await at(page, /days=/, "the years are not in the address");
  const inYears = await page.locator("main.results .card[data-open]").count();
  check(inYears === promised, `"See all: ${promised} videos" shows ${inYears}`);
  await page.goBack();
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Gilbert Elder");
  await page.click("#people-body [data-p-with]");
  await page.waitForFunction(() => document.querySelectorAll('.chip[data-unpick="people"]').length === 2);
  await at(page, /people=.*people=/, "the two people are not in the address");
  await page.goBack();
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Gilbert Elder");
  // The id says who: an address written with a name they no longer have (a
  // bookmark from before a rename) opens them, and is put right without a step
  // of its own, so Back leaves as it would have.
  const gilbertPid = (await page.evaluate(() => location.hash)).match(/pid=(\d+)/)[1];
  await page.goBack();
  await at(page, /(^#|&)view=people$/, "Back from a person should be People");
  await page.evaluate(pid => { location.hash = `person=Grandpa+Elder&pid=${pid}`; }, gilbertPid);
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Gilbert Elder");
  await at(page, new RegExp(`(^#|&)person=Gilbert\\+Elder&pid=${gilbertPid}$`), "an address by id should be rewritten with the name they have now");
  await page.goBack();
  await at(page, /(^#|&)view=people$/, "Back from an address by id should leave the person, not open them again");
  await shown(page, "#people-body .pcard");
  // Two addresses written with one name that mean two people (one kept from before
  // a rename, one since): the newer one wins, also while the first is still loading.
  const imogenPid = await page.evaluate(async () =>
    (await (await fetch("/api/people")).json()).named.find(p => p.name === "Imogen Elder").id);
  const slowly = async route => {
    if (route.request().url().includes(`id=${gilbertPid}&`)) await new Promise(r => setTimeout(r, 1200));
    await route.continue();
  };
  await page.route(/\/api\/person\?id=/, slowly);
  await page.evaluate(([first, second]) => {
    location.hash = `person=Grandma+Elder&pid=${first}`;
    setTimeout(() => { location.hash = `person=Grandma+Elder&pid=${second}`; }, 150);
  }, [gilbertPid, imogenPid]);
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Imogen Elder");
  await page.waitForTimeout(1500);  // (the first one's late answer changes nothing)
  check(await page.locator("#people-body .phead h2").textContent() === "Imogen Elder", "a slow answer for an older address replaced the person the newer address asked for");
  await at(page, new RegExp(`(^#|&)person=Imogen\\+Elder&pid=${imogenPid}$`), "the newer of two addresses with one name should be the one shown");
  await page.unroute(/\/api\/person\?id=/, slowly);
  await page.goBack();
  await page.goBack();
  await at(page, /(^#|&)view=people$/, "Back from two addresses by id should leave them");
  await shown(page, "#people-body .pcard");
  // Merged into someone since: the address opens that person, and from then on
  // names them (their name and their own id), also after a reload.
  const post = (path, body) => page.evaluate(async ([path, body]) => {
    const r = await fetch(path, { method: "POST", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" } });
    return { status: r.status, ...(await r.json()) };
  }, [path, body]);
  const temp = await post("/api/people/new", { name: "Nonno Elder" });
  const merged = await post("/api/people/rename", { name_id: temp.id, new_id: +gilbertPid });
  check(temp.status === 200 && merged.status === 200 && merged.name === "Gilbert Elder", "the demo could not merge a new person into Gilbert Elder");
  await page.evaluate(pid => { location.hash = `person=Nonno+Elder&pid=${pid}`; }, temp.id);
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Gilbert Elder");
  await at(page, new RegExp(`(^#|&)person=Gilbert\\+Elder&pid=${gilbertPid}$`), "the address of someone merged away should become the person they are now");
  await page.reload();
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Gilbert Elder");
  await page.goBack();
  await at(page, /(^#|&)view=people$/, "Back from a merged person's address should leave the person");
  await shown(page, "#people-body .pcard");
  for (const batch of [merged.batch, temp.batch])
    check((await post("/api/faces/undo", { batch })).status === 200, "the demo's merge could not be undone");
  // (An id that is nobody's: the name is asked, as before.)
  await page.evaluate(() => { location.hash = "person=Gilbert+Elder&pid=987654"; });
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Gilbert Elder");
  await at(page, new RegExp(`(^#|&)person=Gilbert\\+Elder&pid=${gilbertPid}$`), "an address with a wrong id should end up with the person's own");

  step = "picked faces get an answer: yes, these are them";
  await shown(page, "#people-body .pch .pch-pic");
  await page.click("#people-body .pfacesbox:has(.pbar) summary");
  await shown(page, "#people-body .pbar [data-p-all]");
  check(await page.locator("#people-body .pbar [data-p-confirm]").isHidden(), "nothing is picked, yet the Yes button shows");
  await page.click("#people-body .pbar [data-p-all]");
  await shown(page, "#people-body .pbar [data-p-confirm]:not([disabled])");
  const yesText = await page.locator("#people-body .pbar [data-p-confirm]").textContent();
  check(/^Yes, (this is|these are) Gilbert Elder$/.test(yesText), `the Yes button reads "${yesText}"`);
  const guessed = await page.locator("#people-body .pfacesbox .pguess").count();
  const toCheck = await page.locator("#people-body .pcheck .ptile").count();
  await page.click("#people-body .pbar [data-p-confirm]");
  // The answer shows right above the faces, and the faces leave "To check".
  await page.waitForFunction(() => /^(Confirmed: |All \d+ faces were already|That face was already)/.test((document.querySelector("#people-body .pdone > span") || { textContent: "" }).textContent));
  const answer = await page.locator("#people-body .pdone > span").textContent();
  await page.waitForFunction(() => !document.querySelector("#people-body .ptile.on, #people-body .ptile.part"));
  check(await page.locator("#people-body .pfacesbox .pguess").count() === 0, "a confirmed face still carries a ?");
  check(await page.locator("#people-body .pcheck .ptile").count() === 0, "confirmed faces are still listed under To check");
  check(await page.locator("#people-body .pallok").count() === 1, "with every face confirmed the page doesn't say nothing is left to check");
  check(await page.locator("#people-body .pdonebox[open] .pok").count() > 0, "the confirmed faces are not shown as confirmed");
  if (/^Confirmed/.test(answer)) {
    check(await page.locator("#people-body .pdonebox .ptile.fresh").count() > 0, "the faces just confirmed are not lit up under Confirmed");
    const undo = page.locator("#people-body .pdone [data-p-undo]");
    check(await undo.count() === 1, "confirming faces offers no Undo");
    await undo.click();
    await page.waitForFunction(() => /Undone/.test(document.querySelector("#people-msg").textContent));
    check(await page.locator("#people-body .pdone").count() === 0, "the answer stayed after Undo");
    try { await page.waitForFunction(n => document.querySelectorAll("#people-body .pfacesbox .pguess").length === n, guessed); }
    catch (e) { throw new Error("Undo did not bring the guesses back"); }
    check(await page.locator("#people-body .pcheck .ptile").count() === toCheck, "Undo did not put the faces back under To check");
  } else check(guessed === 0, `faces with a ? were picked, yet the page said "${answer}"`);
  check(guessed > 0, "the demo's Gilbert Elder should have faces that are a computer's guess");

  step = "an editor chooses a person's picture, and Undo puts it back";
  const picBefore = await page.locator("#people-body .phead .pimg.big").getAttribute("data-crop");
  await page.click("#people-body [data-p-pics]");
  await shown(page, "#people-body .ppics [data-p-pic]");
  const choice = page.locator("#people-body .ppics [data-p-pic]:not(.on)").last();
  const picFace = await choice.getAttribute("data-p-pic");
  await choice.click();
  await page.waitForFunction(() => /has a new picture/.test(document.querySelector("#people-msg").textContent));
  check(await page.locator("#people-body .ppics").count() === 0, "the pictures stayed open after choosing one");
  const picAfter = await page.locator("#people-body .phead .pimg.big").getAttribute("data-crop");
  check(picAfter !== picBefore, "the picture on their page did not change");
  check(byId("/api/people/picture"), "a change on a person's page should say who it means by id, not only by name");
  await page.click("#people-body [data-p-pics]");
  await shown(page, `#people-body .ppics [data-p-pic="${picFace}"].on`);
  await page.click("#people-body [data-p-pics]");
  await page.click("#people-msg [data-p-undo]");
  await page.waitForFunction(() => /Undone/.test(document.querySelector("#people-msg").textContent));
  try {
    await page.waitForFunction(c => document.querySelector("#people-body .phead .pimg.big").getAttribute("data-crop") === c, picBefore);
  } catch (e) { throw new Error("Undo did not bring their old picture back"); }

  await page.goBack();
  await at(page, /(^#|&)view=people$/, "Back from a person should be People");
  await shown(page, "#people-body .pcard");

  step = "People: someone else of a name a person already has";
  await page.click("#people-body .padd summary");
  await page.fill("#p-new-name", "Gilbert Elder");
  await page.waitForFunction(() => /There is Gilbert Elder already/.test(document.querySelector("#p-new-note").textContent));
  await page.fill("#p-new-born", "about 1990");
  await page.click("#people-body [data-p-new]");
  try {
    await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Gilbert Elder (b. 1990)");
  } catch (e) { throw new Error("the second Gilbert Elder did not open as \"Gilbert Elder (b. 1990)\": " + await page.locator("#people-msg").textContent()); }
  check(/Added Gilbert Elder \(b\. 1990\)/.test(await page.locator("#people-msg").textContent()), "adding someone of a taken name did not say so");
  check(/Born about 1990/.test(await page.locator("#people-body").textContent()), "a birth year typed as \"about 1990\" should stay a guess on the new person's page");
  // (Renaming someone to a name another person has asks which it is: the same person, or someone else.)
  await page.click("#people-body [data-p-manage]");
  await page.click("#people-body .prename summary");
  await page.fill("#p-rename", "Imogen Elder");
  await shown(page, "#people-body [data-p-rename-apart]");
  check(await page.locator("#people-body [data-p-rename-apart]").textContent() === "Someone else called Imogen Elder"
    && await page.locator("#people-body [data-p-rename]").textContent() === "Same person: merge into Imogen Elder",
    "a rename onto a name someone has should offer \"same person\" and \"someone else\"");
  // (The photos follow at once: none goes on under the bare name, which is nobody's now.)
  const bare = await page.evaluate(async () =>
    (await (await fetch("/api/people")).json()).named.filter(p => p.name === "Gilbert Elder").length);
  check(bare === 0, "with two Gilbert Elders nobody, and no photo, should still go by the bare name");
  await page.click("#people-msg [data-p-undo]");
  await page.waitForFunction(() => /Undone/.test(document.querySelector("#people-msg").textContent));
  await shown(page, "#people-body .pcard");
  check(await page.locator('#people-body .pcard .pname:text-is("Gilbert Elder")').count() === 1, "after Undo there should be one Gilbert Elder again, by the bare name");

  step = "People: someone only ever on photos is asked about (admins)";
  await page.click('#people-body [data-p-tab="unknown"]');
  const photoGroup = page.locator('#people-body .pcard.who:has(.pmeta:has-text("photo"))').first();
  await photoGroup.waitFor({ state: "visible" });
  await photoGroup.click();
  await page.waitForFunction(() => (document.querySelector("#people-body .phead h2") || {}).textContent === "Who is this?");
  await shown(page, '#people-body h3.ph3:has-text("On photos")');
  const onPhotos = page.locator('#people-body h3.ph3:has-text("On photos") + .pfaces .ptile');
  check(await onPhotos.count() >= 2, "a group on photos should list its faces under On photos");
  check(/"photo":\d+/.test(await onPhotos.first().locator(".pimg").getAttribute("data-crop") || ""),
    "a face on a photo should be cut from the photo");
  await onPhotos.first().locator("[data-p-look]").click();
  await shown(page, "#people .plook [data-p-item]");
  check(/\/media\/photo\/\d+\/large/.test(await page.locator("#people .plook img").getAttribute("src")),
    "looking closer at a face on a photo should show the photo");
  await page.click("#people .plook [data-p-look-close]");
  await page.goBack();
  await shown(page, "#people-body .pcard.who");
  await at(page, /(^#|&)view=faces$/, "the faces with no name have no address of their own");
  await page.reload();
  await shown(page, "#people-body .pcard.who");
  await page.click("#people-back");
  await shown(page, "#people-body .pgroup");
  await page.click("#help-open");
  await page.selectOption("#label-focus", "faces");
  await shown(page, "#people-body .pcard.who");
  await gone(page, "#labeler");

  step = "the family tree draws";
  await page.click("#tree-open");
  await shown(page, "#tree-canvas .tcard");
  check(await page.locator("#tree-canvas .tcard").count() >= 5, "the tree has too few people");
  await at(page, /(^#|&)tree=/, "the tree is not in the address");
  await oneBox(page, "Find someone in the tree");
  await page.fill("#find", "Gilbert Elder");
  await page.press("#find", "Enter");
  await at(page, /(^#|&)tree=Gilbert\+Elder/, "the search box does not lead to someone in the tree");
  await page.click("#tree-me");

  step = "a couple's mark: say they divorced, see it on the tree, undo";
  const mark = page.locator("#tree-canvas .tknot").first();
  check(await mark.count() === 1, "couples on the tree have no mark between them");
  const fam = await mark.getAttribute("data-t-couple");
  check(!(await mark.getAttribute("class")).includes("ended"), "the demo's first couple should not have ended yet");
  await mark.click();
  await shown(page, "#tree-pop #t-c-kind");
  await page.selectOption("#t-c-kind", "divorced");
  await page.fill("#t-c-until", "1991");
  await page.click("#tree-pop [data-t-couple-save]");
  await shown(page, `#tree-canvas .tknot.ended[data-t-couple="${fam}"] b`);
  check((await page.locator(`#tree-canvas .tknot[data-t-couple="${fam}"] b`).textContent()) === "div.", 'a divorce is not marked "div."');
  check(/divorced 1991/.test(await page.locator(`#tree-canvas .tknot[data-t-couple="${fam}"]`).getAttribute("title")), "the mark does not say when they divorced");
  check(await page.locator("#tree-canvas .tree-lines line.dash").count() >= 1, "a couple that ended has no broken line");
  await page.click("#tree-msg [data-t-undo]");
  await page.waitForFunction(f => { const k = document.querySelector(`#tree-canvas .tknot[data-t-couple="${f}"]`); return k && !k.classList.contains("ended"); }, fam);

  step = "tree gaps: someone is not family, and back";
  if (await page.locator("#tree-side").isHidden()) await page.click("#tree-side-btn");
  await shown(page, "#tree-side [data-t-notfamily]");
  const toAdd = await page.locator("#tree-side [data-t-notfamily]").count();
  const stranger = await page.locator("#tree-side [data-t-notfamily]").first().getAttribute("data-t-notfamily");
  await page.locator("#tree-side [data-t-notfamily]").first().click();
  await shown(page, '#tree-side [data-t-side-tab="aside"]');
  check(await page.locator("#tree-side [data-t-notfamily]").count() === toAdd - 1, "the person said not to be family is still offered");
  await page.click('#tree-side [data-t-side-tab="aside"]');
  check(await page.locator(`#tree-side [data-t-family="${stranger}"]`).count() === 1, "nobody is listed under Not family");
  await page.click("#tree-msg [data-t-undo]");
  await gone(page, '#tree-side [data-t-side-tab="aside"]');
  check(await page.locator("#tree-side [data-t-notfamily]").count() === toAdd, "Undo did not bring them back");

  step = "family trees: a friend and their wife get a tree of their own, and the list of trees";
  check(await page.locator("#tree-which").isHidden(), "with one family there is nothing to choose between");
  await page.locator(`#tree-side [data-t-notfamily="${stranger}"]`).click();
  await shown(page, '#tree-side [data-t-side-tab="aside"]');
  await page.click('#tree-side [data-t-side-tab="aside"]');
  await page.click(`#tree-side [data-t-place="${stranger}"]`);
  await shown(page, "#tree-pop #t-place-of");
  check(await page.inputValue("#t-place-rel") === "partner", "a friend is first offered a partner");
  check(await page.inputValue("#t-place-of") === "", "a friend should not be offered someone in your own tree");
  await page.fill("#t-place-of", "Robin Away");  // nobody the site knows
  await page.click("#tree-pop [data-t-place-add]");
  await shown(page, "#tree-which");
  await page.waitForFunction(who => document.querySelector("#tree-on").textContent.endsWith(who), stranger)
    .catch(() => { throw new Error("the friend's own tree is not shown after linking them"); });
  check(await page.locator("#tree-canvas .tcard").count() === 2, "a couple of friends should be a tree of two");
  const trees = await page.locator("#tree-which option").allTextContents();
  check(trees.length === 2 && /^My family \(\d+\)$/.test(trees[0]) && trees[1].includes("Robin Away") && trees[1].includes(stranger),
    `the trees should be "My family" and the couple, not ${JSON.stringify(trees)}`);
  check(await page.inputValue("#tree-which") === "1", "the list does not say which tree is drawn");
  await page.selectOption("#tree-which", "0");
  await page.waitForFunction(() => document.querySelectorAll("#tree-canvas .tcard").length >= 5)
    .catch(() => { throw new Error("choosing My family did not draw it"); });
  check(await page.inputValue("#tree-which") === "0", "the list should follow to My family");
  // (The trees are one place: the address says whom the drawn one is around.)
  const treeOf = () => page.evaluate(() => new URLSearchParams(location.hash.slice(1)).get("tree"));
  await page.waitForFunction(who => new URLSearchParams(location.hash.slice(1)).get("tree") !== who, stranger)
    .catch(() => { throw new Error("the address still names the friend's tree"); });
  await page.selectOption("#tree-which", "1");
  await page.waitForFunction(() => document.querySelectorAll("#tree-canvas .tcard").length === 2)
    .catch(() => { throw new Error("choosing the friends' tree did not draw it"); });
  check([stranger, "Robin Away"].includes(await treeOf()), "the address does not name the friends' tree");
  await page.click("#tree-msg [data-t-undo]");
  await gone(page, "#tree-which");
  check(await page.locator("#tree-canvas .tcard").count() >= 5, "with the couple unlinked the tree should be your own again");
  await page.click('#tree-side [data-t-side-tab="aside"]');
  await page.click(`#tree-side [data-t-family="${stranger}"]`);
  await gone(page, '#tree-side [data-t-side-tab="aside"]');
  check(await page.locator("#tree-side [data-t-notfamily]").count() === toAdd, "the friend is not offered for the tree again");

  step = "tree gaps: a birth date typed on the card";
  await page.click('#tree-side [data-t-side-tab="dates"]');
  const undated = await page.locator("#tree-side [data-t-gap]").count();
  check(undated > 0, "nobody without a birth date in the demo");
  await page.locator("#tree-side [data-t-gap]").first().click();
  await shown(page, "#tree-pop #t-born");
  await page.fill("#t-born", "one day");
  await page.click("#tree-pop [data-t-save-info]");
  check((await page.textContent("#tree-pop .tpop-info-msg")).includes("1967"), "an unreadable date was not asked for again");
  await page.fill("#t-born", "about May 17, 1967");
  await page.press("#t-born", "Enter");
  // (The message may still offer the last step's Undo: wait for the list itself.)
  await page.waitForFunction(n => document.querySelectorAll("#tree-side [data-t-gap]").length === n, undated - 1)
    .catch(() => { throw new Error("the dated person is still listed as undated"); });
  await shown(page, "#tree-msg [data-t-undo]");
  check(byId("/api/people/info"), "a date saved on the tree should say whose it is by id");
  await page.click("#tree-msg [data-t-undo]");
  await page.waitForFunction(n => document.querySelectorAll("#tree-side [data-t-gap]").length === n, undated);
  await page.click("#tree-side-btn");
  await gone(page, "#tree-side");

  step = "the tree: a relative added with one small form, and one Undo";
  await page.click("#tree-me");
  await page.locator("#tree-canvas .tcard.focus").click();
  await page.click('#tree-canvas [data-t-slot="child"]');
  await shown(page, "#tree-pop #t-word");
  await page.fill("#t-name", "Una Small");
  await page.selectOption("#t-word", "F");
  await page.fill("#t-new-born", "about 2019");
  await page.click("#tree-pop [data-t-add]");
  await shown(page, '#tree-canvas .tcard:has(.tname:text-is("Una Small")):has-text("c. 2019")');
  check(/Una Small as Ben Example's daughter/.test(await page.textContent("#tree-msg")), `after adding her the tree says "${await page.textContent("#tree-msg")}"`);
  check(await page.evaluate(async () => (await (await fetch("/api/family")).json()).people.find(p => p.name === "Una Small").sex) === "F", "a daughter is not kept as one");
  await page.click("#tree-msg [data-t-undo]");
  await gone(page, '#tree-canvas .tcard:has(.tname:text-is("Una Small"))');

  step = "the tree: someone added wrongly, their link said again, a wrong parent taken off";
  const cardOf = name => page.locator(`#tree-canvas .tcard:has(.tname:text-is("${name}"))`);
  const openCard = async name => { await page.click("#tree-fit"); await cardOf(name).click(); await shown(page, "#tree-pop [data-t-out]"); };
  const tree = () => page.evaluate(async () => (await (await fetch("/api/family")).json()));
  const parentsOf = async name => {
    const d = await tree(), who = new Map(d.people.map(p => [p.id, p.name]));
    return d.families.filter(f => f.children.some(([c]) => who.get(c) === name)).flatMap(f => f.parents.map(p => who.get(p))).sort().join(", ");
  };
  const says = async (re, what) => page.waitForFunction(t => new RegExp(t).test(document.querySelector("#tree-msg").textContent), re.source)
    .catch(async () => { throw new Error(`${what}: the tree says "${await page.textContent("#tree-msg")}"`); });
  const peopleBefore = (await tree()).people.length;
  await openCard("Ben Example");
  await page.selectOption("#t-rel", "sibling");
  await page.fill("#t-name", "Jon Typo");
  await page.click("#tree-pop [data-t-add]");
  await cardOf("Jon Typo").waitFor({ state: "visible" });
  await openCard("Ben Example");
  await page.click("#tree-pop .tpop-fix summary");
  const jon = page.locator('#tree-pop .tlink:has-text("Jon Typo")');
  check(await jon.locator("[data-t-unlink]").count() === 0, "a brother with known parents should not offer to take only that off");
  await jon.locator("[data-t-relink]").click();
  await page.selectOption("#t-ch-rel", "child");
  check(await page.inputValue("#t-ch-with") === "Rosa Finch", "Ben's partner is not offered as the child's other parent");
  await page.click("#tree-pop [data-t-change]");
  await says(/Jon Typo is now Ben Example's child/, "a link was not changed");
  check(await parentsOf("Jon Typo") === "Ben Example, Rosa Finch", `after the change Jon's parents are ${await parentsOf("Jon Typo")}`);
  await openCard("Jon Typo");
  await page.click("#tree-pop .tpop-fix summary");
  await page.locator('#tree-pop .tlink:has-text("Rosa Finch") [data-t-unlink]').click();
  await says(/no longer linked.*Rosa Finch is still Ben Example's partner/, "a wrong parent was not taken off");
  check(await parentsOf("Jon Typo") === "Ben Example", "the other parent went with the wrong one");

  step = "the tree: remove someone added by accident, Undo, and remove them again";
  for (const again of [false, true]) {
    await openCard("Jon Typo");
    await page.click("#tree-pop [data-t-out]");
    await shown(page, "#tree-pop [data-t-detach]");
    check(/on no video or photo here/.test(await page.textContent("#tree-pop")), "it is not said that the name goes too");
    if (!again) {
      await page.click("#tree-pop .tpop-btns [data-t-id]");  // Cancel: their card again
      await shown(page, "#tree-pop #t-born");
      await page.click("#tree-pop [data-t-out]");
    }
    await page.click("#tree-pop [data-t-detach]");
    await says(/Jon Typo is off the tree and off the site/, "someone added by accident was not removed");
    check(await cardOf("Jon Typo").count() === 0, "their card is still on the tree");
    if (again) break;
    await page.click("#tree-msg [data-t-undo]");
    await cardOf("Jon Typo").waitFor({ state: "visible" });
  }
  check((await tree()).people.length === peopleBefore, "the tree does not hold who it held before");
  // Someone on videos stays on the site, and whoever goes with them is named first.
  await openCard("Greta Example");
  await page.click("#tree-pop [data-t-out]");
  check(/stays on the site: \d+ videos? and every face keep the name/.test(await page.textContent("#tree-pop")), "it is not said that Greta's videos keep her name");
  check(/no longer joined to the rest/.test(await page.textContent("#tree-pop")), "it is not said that her parents are a tree apart then");
  await page.click("#tree-pop [data-t-close]");

  step = "Help label opens with something to answer";
  await page.click("#help-open");
  await shown(page, "#labeler");
  await shown(page, "#label-body h2, #label-body h3");
  await at(page, /(^#|&)view=help$/, "Help label should be view=help");

  step = "Help label: one town for the rest of a tape, taken back in one go";
  const areas = () => page.evaluate(async () =>
    (await (await fetch("/api/library")).json()).scenes.filter(s => s.area === "Smoketown, California").length);
  await page.selectOption("#label-focus", "places");
  await shown(page, "#label-form .tape-place");
  await page.fill("#label-form input[name=area]", "Smoketown, California");
  await page.check("#label-form input[name=tape_place]");
  await page.click("#label-form button[type=submit]");
  await page.waitForFunction(() => /saved this time/.test(document.querySelector("#label-progress").textContent));
  const given = await areas();
  check(given >= 3, `the town reached ${given} videos, not the rest of the tape`);
  const took = await page.evaluate(async () => {
    const list = (await (await fetch("/api/changes")).json()).changes;
    const many = list.find(c => /videos on tape/.test(c.what)), one = list.find(c => c !== many && /area/.test(c.what));
    const undo = c => fetch("/api/changes/undo", { method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" }, body: JSON.stringify(c.undo) });
    return many && one ? [(await undo(many)).status, (await undo(one)).status] : [];
  });
  check(took.join() === "200,200", `undoing the tape's town answered ${took}`);
  check(await areas() === 0, "the tape's town was not taken back");
  await page.selectOption("#label-focus", "all");

  step = "photos by the town they were taken in (admins)";
  await kind(page, "Photos");
  await shown(page, "main.results .card");
  const before = await page.locator("main.results .card").count();
  await page.click("#filters-toggle");
  await page.click('.fbtn:has-text("Where")');
  await page.click('.fpop:not([hidden]) >> text=Carmel, California');
  await page.click("#filters-done");
  await gone(page, "#fsheet");
  await at(page, /areas=Carmel/, "the photo town filter is not in the address");
  const near = await page.locator("main.results .card").count();
  check(near > 0 && near < before, `the town filter left ${near} of ${before} photos`);
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "each kind in its own form: photos whole, and the videos' years a tap away";
  await kind(page, "Photos");
  await shown(page, "#grid .tile");
  // Every tile has its photo's own shape, and the newest come first.
  check(await page.evaluate(() => [...document.querySelectorAll("#grid .tile .thumb")].every(el => {
    const r = +el.parentElement.dataset.r, box = el.getBoundingClientRect();
    return Math.abs(box.width / box.height - r) < 0.03;
  })), "a photo's tile is not in the photo's own shape");
  check(await page.inputValue("#sort") === "new", "photos should open with the newest first");

  step = "a photo grows from its tile, and its place has its own colour before it is there";
  // (The server has noted the colours of the thumbnails it has made by now.)
  await page.waitForFunction(async () => (await (await fetch("/api/items", { cache: "no-store" })).json()).items.filter(i => i.c).length > 5);
  await page.reload();
  await shown(page, "#grid .tile");
  check(await page.evaluate(() => {
    const with_ = [...document.querySelectorAll("#grid .tile img[data-c]")];
    return with_.length > 5 && with_.every(i => i.style.backgroundColor);
  }), "a photo's place has no colour of its own");
  const flies = () => page.evaluate(() => new Promise(done => {
    new MutationObserver((list, me) => { if (list.some(m => [...m.addedNodes].some(n => n.className === "fly"))) { me.disconnect(); done(true); } }).observe(document.body, { childList: true });
    setTimeout(() => done(false), 3000);
  }));
  let flew = flies();
  await page.locator("#grid .tile:not([data-at])").first().click();
  check(await flew, "a photo does not grow from its tile");
  await shown(page, "#pv-img");
  await page.waitForFunction(() => !document.querySelector(".fly") && getComputedStyle(document.querySelector("#pv-img")).opacity === "1");
  flew = flies();
  await page.click("#pv-close");
  check(await flew, "a photo does not go back to its tile");
  await gone(page, "#photo-view");
  await page.waitForFunction(() => !document.querySelector(".fly"));
  await kind(page, "Videos");
  check(await page.inputValue("#sort") === "old", "videos should open from the beginning");
  // (From Next up too, though its row is drawn afresh as the next video opens.)
  await page.click("main.results .card[data-open]");
  await shown(page, "#nu-list [data-next]");
  await page.waitForFunction(() => { const i = document.querySelector("#nu-list [data-next] img"); return i && i.naturalWidth && !document.querySelector(".fly"); });
  flew = flies();
  await page.click("#nu-list [data-next]");
  check(await flew, "a video does not grow from Next up");
  await page.click("#scene-close");
  await gone(page, "#scene");
  await kind(page, "Videos");
  await shown(page, "#rail [data-jump]");
  const last = page.locator("#rail [data-jump]").last();
  const to = await last.getAttribute("data-jump");
  await last.click();
  await page.waitForFunction(i => {
    const el = document.querySelector(`#grid > .gsec[data-g="${i}"]`);
    return el && el.getBoundingClientRect().top < window.innerHeight;
  }, to);
  await page.evaluate(() => window.scrollTo(0, 0));
  // The pointer moved across a video's picture goes through its stills, and away puts it back.
  const cover = '#grid .card[data-open] .thumb img[src^="/media/frame/"]';
  let went = false;
  for (const box of (await page.locator("#grid .card[data-open] .thumb").all()).slice(0, 12)) {
    const at = await box.boundingBox();
    await page.mouse.move(at.x + 10, at.y + 40);
    await page.waitForTimeout(250);
    await page.mouse.move(at.x + at.width - 10, at.y + 40);
    if ((went = await page.locator(cover).count() === 1)) break;  // (a video of one or two stills has nothing to go through)
  }
  check(went, "no video's stills showed under the pointer");
  check(await page.locator(cover).evaluate(img => img.decode().then(() => true, () => false)), "the still did not load");
  await page.mouse.move(5, 5);
  await page.waitForFunction(sel => !document.querySelector(sel), cover);

  step = "a video from a phone: listed with the videos, Play asks for the site's copy of it";
  await kind(page, "Videos");
  await shown(page, 'main.results .item-card:has(.kind-tag:has-text("Video"))');
  check(await page.locator('main.results .item-card:has(.kind-tag:has-text("Video"))').count() === 2,
    "the two phone videos are not listed under Videos");
  await kind(page, "Photos");
  await shown(page, "main.results .card");
  check(await page.locator('main.results .item-card:has(.kind-tag:has-text("Video"))').count() === 0,
    "a phone video is listed under Photos");
  await kind(page, "Videos");
  await page.locator('main.results .item-card:has(.kind-tag:has-text("Video"))').first().click();
  await shown(page, "#photo-view #pv-clip-btn");
  check(await page.locator("#pv-clip:visible").count() === 0, "the player shows before Play");
  // (Asked for, not watched: a test browser may lack the codec.)
  const copy = page.waitForResponse(r => /\/media\/photo\/\d+\/clip$/.test(r.url()), { timeout: 60000 });
  await page.click("#pv-clip-btn");
  const got = await copy;
  check([200, 206].includes(got.status()) && got.headers()["content-type"] === "video/mp4",
    `the copy to play answered ${got.status()} ${got.headers()["content-type"]}`);
  // Tagging someone is done on the video's picture (the frame a box is kept for):
  // the player and Play step aside, and come back when the tagging ends.
  await page.waitForFunction(() => !document.querySelector("#pv-clip").hidden);
  const closedInfo = !(await page.locator("#pv-panel [data-pv-tag-add]:visible").count());
  if (!closedInfo) await page.click("#pv-info");  // (read again, now that the copy is made)
  await page.click("#pv-info");
  // An admin sees what is kept of the video: its original and the copy just made.
  await shown(page, '#pv-panel [data-pv-version="original"]');
  check(/^Copy for any browser · H\.264 · \d+ × \d+ · [\d.]+ [KM]B$/.test(
    (await page.locator('#pv-panel [data-pv-version="play"]').textContent()).trim()),
    "the copy made for playing is not listed with the video's versions");
  await page.click("#pv-panel [data-pv-tag-add]");
  await page.waitForFunction(() => document.querySelector(".pv-stage").classList.contains("drawing"));
  check(await page.evaluate(() => document.querySelector("#pv-clip").hidden && document.querySelector("#pv-clip-btn").hidden
    && document.querySelector("#pv-clip").paused), "the player stays over the picture while someone is tagged");
  await page.click("#pv-tagbox [data-tag-cancel]");
  await shown(page, "#pv-clip-btn");
  // ... and when it is saved: a box drawn on the picture, a name, then Undo.
  await page.click("#pv-panel [data-pv-tag-add]");
  await gone(page, "#pv-clip-btn");
  await pictureIn(page);
  const pic = await page.locator("#pv-img").boundingBox();
  await page.mouse.move(pic.x + pic.width * 0.6, pic.y + pic.height * 0.55);
  await page.mouse.down();
  await page.mouse.move(pic.x + pic.width * 0.8, pic.y + pic.height * 0.85, { steps: 4 });
  await page.mouse.up();
  await page.fill("#pv-tag-name", "Sam Example");
  // (The details asked for after it is saved come late: later than the Undo.)
  const details = /\/api\/photo\/\d+$/, heldBack = async r => { const a = await r.fetch(); await page.waitForTimeout(1500); await r.fulfill({ response: a }); };
  await page.route(details, heldBack, { times: 1 });
  const [drawnTag] = await Promise.all([
    page.waitForRequest(r => /\/api\/photo\/\d+\/faces$/.test(r.url()) && r.method() === "POST"),
    page.press("#pv-tag-name", "Enter"),
  ]);
  // (The box goes with the time of the picture it was drawn on.)
  check(drawnTag.postDataJSON().at === 1000 && drawnTag.postDataJSON().box.length === 4,
    `a box drawn on a video is sent without its picture's time: ${drawnTag.postData()}`);
  await shown(page, "#pv-tagbox [data-tag-undo]");
  await shown(page, "#pv-clip-btn");
  check(await page.locator('#pv-meta [data-pv-person="Sam Example"]').count() === 1, "the person tagged on the video is not listed under it");
  await page.click("#pv-tagbox [data-tag-undo]");
  await page.waitForFunction(() => /Undone/.test(document.querySelector("#pv-tagbox").textContent));
  await shown(page, "#pv-clip-btn");
  check(await page.locator('#pv-meta [data-pv-person="Sam Example"]').count() === 0, "an undone tag on a video is still listed");
  if (closedInfo) await page.click("#pv-info");
  await page.click("#pv-close");
  await gone(page, "#photo-view");
  check(await page.getAttribute("#pv-clip", "src") === null, "a closed video keeps loading");
  // Its picture is asked for by the frame it is of, and its details are read at
  // each look: when they say the frame moved (faces found elsewhere), the viewer
  // and the card take the new picture, not the old one with the new boxes.
  const clipCard = page.locator('main.results .item-card:has(.kind-tag:has-text("Video"))').first();
  check(/\/thumb\?t=1000$/.test(await clipCard.locator("img").getAttribute("src")), "a video's card does not ask for its picture by its frame");
  const moved = /\/api\/photo\/\d+$/;
  let letGo;
  const held = new Promise(done => { letGo = done; });
  await page.route(moved, async route => {
    const answer = await route.fetch(), info = await answer.json();
    if (info.clip) { info.cover_ms = 2000; await held; }
    await route.fulfill({ response: answer, json: info });
  });
  await clipCard.click();
  await shown(page, "#photo-view #pv-clip-btn");
  // (Someone already drawing on the old picture when the news comes: the box was
  // for the picture that left, so the drawing ends and the page says why.)
  const reopenInfo = !(await page.locator("#pv-panel [data-pv-tag-add]:visible").count());
  if (reopenInfo) await page.click("#pv-info");
  await page.click("#pv-panel [data-pv-tag-add]");
  // (Draw only once drawing has begun: on a slow runner the drag came first.)
  await page.waitForFunction(() => document.querySelector(".pv-stage").classList.contains("drawing"));
  await gone(page, "#pv-clip-btn");
  await pictureIn(page);
  const old = await page.locator("#pv-img").boundingBox();
  await page.mouse.move(old.x + old.width * 0.2, old.y + old.height * 0.2);
  await page.mouse.down();
  await page.mouse.move(old.x + old.width * 0.4, old.y + old.height * 0.5, { steps: 4 });
  await page.mouse.up();
  await shown(page, "#pv-tag-name").catch(async e => {
    throw new Error(`a box drawn asks for no name: ${JSON.stringify(await page.evaluate(b => ({ drawnFrom: b, says: document.querySelector("#pv-tagbox")?.textContent,
      stage: document.querySelector(".pv-stage").className, src: document.querySelector("#pv-img").getAttribute("src"), now: document.querySelector("#pv-img").getBoundingClientRect() }), old))}\n${e.message}`);
  });
  // (The demo has no picture of that frame: the card asks for it by the new time
  // and, getting none, shows no picture rather than another frame's.)
  const cardAsked = page.waitForRequest(r => /\/thumb\?t=2000$/.test(r.url()));
  letGo();
  await page.waitForFunction(() => /\/large\?t=2000$/.test(document.querySelector("#pv-img").dataset.want));
  await page.waitForFunction(() => /picture has changed/.test(document.querySelector("#pv-tagbox").textContent));
  check(await page.evaluate(() => !document.querySelector("#pv-tag-name") && !document.querySelector(".pv-box.drawn")
    && !document.querySelector(".pv-stage").classList.contains("drawing")), "a box drawn on a video's old picture is still there to save");
  await shown(page, "#pv-clip-btn");
  if (reopenInfo) await page.click("#pv-info");
  await page.unroute(moved);
  await page.click("#pv-close");
  await gone(page, "#photo-view");
  check((await (await cardAsked).response()).status() === 404, "a picture asked for by a frame it is not of was answered with another");
  await clipCard.click();  // (read again, the details say where it really is)
  await page.waitForFunction(() => /\/large\?t=1000$/.test(document.querySelector("#pv-img").dataset.want));
  await clipCard.locator('img[src$="/thumb?t=1000"]').waitFor({ state: "attached" });
  await page.click("#pv-close");
  await gone(page, "#photo-view");
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "a document opens in the viewer and Back closes it";
  await kind(page, "Documents");
  await shown(page, "main.results [data-open-item]");
  await page.click("main.results [data-open-item]");
  await shown(page, "#photo-view");
  await at(page, /item=doc/, "the document is not in the address");
  await page.goBack();
  await gone(page, "#photo-view");

  step = "a letter is read: the translation beside each page of the scan, or by itself, or the original";
  await page.click('main.results .doc-card:has-text("Letter from Bruna")');
  await shown(page, "#doc-page .rd-words");
  const read = sel => page.locator(`#doc-page ${sel}`);
  check(await read(".rd-row").count() === 2 && await read(".rd-row:nth-child(2) .rd-page").count() === 1, "the letter's two pages do not each stand beside their words");
  check(/boat/.test(await read(".rd-row:nth-child(1) .rd-words").textContent()) && /lighthouse/.test(await read(".rd-row:nth-child(2) .rd-words").textContent()), "the words are not beside their page");
  await page.waitForFunction(() => document.querySelector("#doc-page .rd-page img").naturalWidth > 0);
  const [scanBox, wordsBox] = [await read(".rd-scan").first().boundingBox(), await read(".rd-words").first().boundingBox()];
  check(wordsBox.x >= scanBox.x + scanBox.width && wordsBox.y < 900, "the translation is not beside the letter, in sight at once");
  await page.click('#doc-page .rd-wide [data-rd-lang="Italian"]');
  check(/scacchi/.test(await read(".rd-words").first().textContent()), "Italian does not show the letter as it was written");
  await page.click('#doc-page .rd-wide [data-rd-words="1"]');
  check(await read(".rd-page").count() === 0 && /scalini/.test(await read(".rd-only").textContent()), "Just the words shows something else");
  await page.click('#doc-page .rd-wide [data-rd-words=""]');
  await page.click('#doc-page .rd-wide [data-rd-lang="English"]');
  await page.click("#doc-page [data-rd-look]");
  await shown(page, "#doc-look img");
  await page.keyboard.press("Escape");
  await gone(page, "#doc-look");
  check(await read(".rd-row").count() === 2, "Escape on the larger page closed the letter too");
  check(/harbor/.test(await read(".rd-foot").textContent()) && /Tullio/.test(await read(".rd-people").textContent()), "the translator's notes or the people are missing");
  // Its details, and correcting them, wait closed at the end.
  check(!await read("#doc-form").isVisible(), "the letter opens with its details in the way");
  await page.click("#doc-page .rd-about summary");
  await page.fill("#doc-form input[name=place]", "Lake Town");
  await page.click("#doc-form button[type=submit]");
  await shown(page, '#doc-page .rd-when:has-text("Lake Town")');
  // The menu stays in reach: Library is the way back to where it was opened.
  await page.click("#library-open");
  await gone(page, "#photo-view");
  await at(page, /^(?!.*item=).*kinds=Documents/, "Library, from a letter, did not go back to the documents");
  await page.reload();
  await page.click('main.results .doc-card:has-text("Letter from Bruna")');
  await shown(page, '#doc-page .rd-when:has-text("Lake Town")');
  // As narrow as a phone: the words alone, the pages one tap away, above the tab bar.
  const size = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 800 });
  await gone(page, "#doc-page .rd-scan");
  await gone(page, "#top");
  await page.click("#doc-page [data-rd-pages]");
  await page.waitForFunction(() => document.querySelector("#doc-page .rd-scan").offsetParent && !document.querySelector("#doc-page .rd-words").offsetParent);
  check(await page.evaluate(() => {
    const v = document.querySelector("#photo-view"), r = v.getBoundingClientRect();
    return v.scrollWidth <= v.clientWidth + 1 && r.top === 0 && r.bottom <= document.querySelector("#tabbar").getBoundingClientRect().top + 6;
  }), "the letter does not fit a phone above its tab bar");
  await page.click('#doc-page .rd-narrow [data-rd-lang="English"]');
  // Turned from wide (just the words) to narrow, the pages are still one tap away.
  await page.setViewportSize(size);
  await page.click('#doc-page .rd-wide [data-rd-words="1"]');
  await page.setViewportSize({ width: 390, height: 800 });
  await page.click("#doc-page [data-rd-pages]");
  await shown(page, "#doc-page .rd-scan img");
  await page.setViewportSize(size);
  // With only its typed file there are no pages, and both languages stay in reach.
  await page.evaluate(async () => {
    const js = document.querySelector('script[type="module"]').src;  // (the very modules the page runs)
    const { renderDocument } = await import(new URL("documents.js", js)), { ph } = await import(new URL("photos.js", js));
    const v = ph.view, d = v.list[v.index];
    renderDocument(v, { ...d, id: `${d.id}-typed`, files: d.files.filter(f => /^text/.test(f.mime)) });
  });
  await page.click('#doc-page [data-rd-lang="Italian"]');
  check(await read(".rd-page").count() === 0 && /scacchi/.test(await read(".rd-only").textContent()), "a letter that is only typed has no way to its other language");
  await page.click("#people-open");
  await gone(page, "#photo-view");
  await shown(page, "#people");
  await page.click("#library-open");

  step = "what somebody wrote for the papers is one stack in the list of documents: its best series first, topics, years";
  await kind(page, "Documents");
  await shown(page, '#grid .stack-card:has-text("63 stories, 1961 to 1965")');
  check(await page.locator("#grid .stack-links").count() === 0, "a stack has a link under the heading it stands under");
  check(await page.locator('main.results #grid .doc-card:has-text("Week 1")').count() === 0, "sixty articles stand among the other documents");
  await page.click("#grid .stack-card");
  await shown(page, "#album-head [data-topic]");
  await at(page, /albums=Clara/, "the stack is not in the address");
  check(await page.locator("#album-head .stack-lead [data-part]").count() === 4, "the series that won a prize does not come first");
  await page.click('#album-head .stack-years [data-jump="3"]');
  await page.waitForFunction(() => window.scrollY > 200);
  check(await page.locator('#nav-kinds .on:has-text("Letters and papers")').count() === 1, "a stack of documents is not in Documents");
  await page.click('#album-head [data-topic="Weather"]');
  await page.waitForFunction(() => document.querySelectorAll("#grid .card").length === 15);
  await page.fill("#q", "ferry");
  await page.waitForFunction(() => { const n = document.querySelectorAll("#grid .card").length; return n > 0 && n < 15; });
  await page.fill("#q", "");
  await page.click('#album-head [data-topic]:has-text("Harbor County Fair Ribbon")');
  await page.waitForFunction(() => document.querySelectorAll("#grid .card").length === 3);

  step = "an article: its headline and captions, the next of its series, a warning first, its page beside it";
  await page.click("#grid .card");
  await shown(page, "#doc-page .rd-only");
  check(/two hives by the fence/.test(await read(".rd-captions").textContent()) && !/by the fence/.test(await read(".rd-only").textContent()), "the captions are not apart from the story");
  check(/Part 1 of 3/.test(await read(".rd-says").textContent()), "an article does not say which series it is of");
  await page.click("#doc-page [data-rd-part]");
  await shown(page, "#doc-page .rd-warn");
  check(await read(".rd-body").count() === 0 && /Otto Pell/.test(await read(".rd-by").textContent()), "an article with a warning shows before it is asked for");
  await page.click("[data-rd-warned]");
  await shown(page, "#doc-page .rd-only");
  await page.click("#doc-page [data-rd-part]");
  await shown(page, "#doc-page .rd-scan img");
  check(await read(".rd-words").isVisible(), "an article's words are not beside the page it was on");
  await page.click("#doc-page .rd-about summary");
  await page.fill("#doc-form input[name=title]", "A Headline Put Right");
  await page.click("#doc-form button[type=submit]");
  await shown(page, '#doc-title:has-text("A Headline Put Right")');
  await page.goBack();  // (one step, however many were read)
  await gone(page, "#photo-view");
  await shown(page, '#grid .card:has-text("A Headline Put Right")');
  await page.goBack();
  await at(page, /^(?!.*albums=).*kinds=Documents/, "Back from a stack does not lead to the documents");
  // From the writer's own page too, and from an article opened by a link.
  await page.click("#people-open");
  await page.click('#people-body .pcard:has-text("Clara Baker")');
  await page.click("#people-body [data-to-stack]");
  await at(page, /albums=Clara/, "the stack, from the writer's own page, is not in the address");
  await shown(page, "#album-head [data-topic]");
  await page.click("#grid .card");
  await at(page, /item=doc/, "an article is not in the address");
  const story = await page.evaluate(() => new URLSearchParams(location.hash.slice(1)).get("item"));
  await page.evaluate(id => { location.hash = `kinds=Documents&item=${id}`; }, story);
  await page.reload();
  await shown(page, "#doc-page .rd-only");
  await page.click("#doc-page [data-to-stack]");
  await gone(page, "#photo-view");
  await shown(page, "#album-head [data-topic]");
  await page.click("[data-stack-back]");
  await at(page, /^(?!.*albums=).*kinds=Documents/, "Documents, from a stack, went somewhere else");
  // A search in the library finds articles as it finds anything else.
  await page.fill("#q", "lighthouse closes early");
  await shown(page, 'main.results .card:has-text("Lighthouse Closes Early")');
  // So does one that finds few and shows what comes near: each once, none in a stack.
  await page.fill("#q", "Clara lighthouse closes early week 5");
  await shown(page, '#grid .group:has-text("Best matches")');
  check(await page.evaluate(() => { const ids = [...document.querySelectorAll("#grid [data-open-item]")].map(x => x.dataset.openItem);
    return ids.length > 1 && new Set(ids).size === ids.length && !document.querySelector("#grid .stack-card"); }), "a search that shows what comes near has things twice, or in stacks");
  await page.fill("#q", "");

  step = "favorites and albums: a heart, a new album with a video and a document in it";
  await kind(page, "Videos");
  await shown(page, "main.results .card[data-open]");
  await page.click("main.results .card[data-open]");
  await shown(page, "#info [data-fav]");
  await page.click("#info [data-fav]");
  await page.waitForSelector('#info [data-fav][aria-pressed="true"]');
  await page.click("#info [data-album-add]");
  await shown(page, "#apick");
  await page.fill("#apick-new input[name=title]", "Smoke test album");
  await page.click("#apick-new button[type=submit]");
  await page.waitForSelector("#apick-list input:checked");
  // The sheet is a place of its own: Back closes it and leaves the video, Forward
  // and a reload open it again for the same video, and no key pressed in it
  // reaches the video under it.
  await at(page, /addto=scene.*scene=/, "the album sheet is not in the address");
  const under = await page.evaluate(() => location.hash.match(/scene=([^&]+)/)[1]);
  await page.goBack();
  await gone(page, "#apick");
  check(await page.locator("#scene").isVisible(), "Back from the album sheet closed the video under it");
  await at(page, new RegExp(`^(?!.*addto).*scene=${under}$`), "Back from the album sheet left the video's address");
  await page.goForward();
  await shown(page, "#apick");
  await page.reload();
  await shown(page, "#apick");
  await page.waitForSelector("#apick-list input:checked");
  check(await page.locator("#scene").isVisible(), "a reload with the album sheet open lost the video under it");
  await page.focus("#apick-done");
  await page.keyboard.press("PageDown");
  await page.keyboard.press("]");
  check(await page.evaluate(u => location.hash.includes(`scene=${u}&`) || location.hash.endsWith(`scene=${u}`), under),
    "a key pressed in the album sheet moved the video under it");
  await page.keyboard.press("Escape");
  await gone(page, "#apick");
  check(await page.locator("#scene").isVisible(), "Escape on the album sheet closed the video under it");
  await at(page, new RegExp(`^(?!.*addto).*scene=${under}$`), "the closed album sheet is still in the address");
  await page.keyboard.press("Escape");
  await gone(page, "#scene");
  await kind(page, "Documents");
  await shown(page, "main.results [data-open-item]");
  await page.click("main.results [data-open-item]");
  await shown(page, "#doc-page [data-album-add]");
  await page.click("#doc-page [data-album-add]");
  await page.check('#apick-list label:has-text("Smoke test album") input');
  await page.waitForFunction(() => /2/.test((document.querySelector('#nav-albums [data-album="Smoke test album"] small') || {}).textContent || ""));
  await page.click("#apick-done");
  await page.keyboard.press("Escape");
  await gone(page, "#photo-view");
  await page.click('#nav-albums [data-album="Smoke test album"]');
  await at(page, /albums=Smoke\+test\+album/, "the album is not in the address");
  await shown(page, "#album-head h2");
  await page.waitForFunction(() => document.querySelectorAll("main.results .card").length === 2);
  check(await page.locator("main.results .fav-mark").count() === 1, "the favorite has no heart on its card");
  await page.click('#nav-albums [data-album="Favorites"]');
  await page.waitForFunction(() => document.querySelectorAll("main.results .card").length === 1);
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "documents that belong together: an album of nothing but documents is a stack in the list by date";
  await kind(page, "Documents");
  await page.click('main.results .doc-card:has-text("Ferry pass")');
  await shown(page, "#doc-page [data-album-add]");
  await page.click("#doc-page [data-album-add]");
  await page.fill("#apick-new input[name=title]", "Summer on the ferry");
  await page.fill("#apick-new [name=description]", "What we kept from it");
  await page.click("#apick-new button[type=submit]");
  await page.waitForSelector("#apick-list input:checked");
  await page.click("#apick-done");
  await page.keyboard.press("Escape");
  await gone(page, "#photo-view");
  await shown(page, '#grid .stack-card:has-text("Summer on the ferry"):has-text("1 document, 1952"):has-text("What we kept from it")');
  check(await page.locator('#nav-albums [data-album="Summer on the ferry"]').count() === 0, "a stack of documents is among the albums too");
  // With a second, older paper it starts in 1941.
  await page.evaluate(async () => {
    const { api } = await import(new URL("session.js", document.querySelector('script[type="module"]').src));
    const rows = (await api("/api/items")).items, key = t => rows.find(r => r.title.startsWith(t)).key;
    const { albums } = await api("/api/collections");
    await api(`/api/albums/${albums.find(a => a.title === "Summer on the ferry").id}`, { method: "POST", body: { add: [key("Report card")] } });
    await api("/api/albums", { method: "POST", body: { title: "Letters from Bruna", description: "", items: [key("Letter from"), key("Letter 1958")] } });
  });
  await page.reload();
  await shown(page, '#grid .stack-card:has-text("Summer on the ferry"):has-text("2 documents, 1941 to 1952")');
  check(await page.locator('#grid .doc-card:has-text("Ferry pass")').count() === 0, "a paper in a stack stands in the list too");
  await page.click('#grid .stack-card:has-text("Summer on the ferry")');
  await shown(page, "#grid .papers .card");
  check(await page.locator("#grid .card").count() === 2, "a stack does not show its papers");
  await at(page, /albums=Summer/, "the stack is not in the address");
  await page.goBack();
  await page.click('#grid .stack-card:has-text("Letters from Bruna")');
  await shown(page, "#grid .letter-card .letter-sum");
  await page.click("[data-read-all]");
  await shown(page, '#doc-title:has-text("Letter from Bruna")');
  await page.click('#doc-page .rd-next [data-rd-step="1"]');
  await shown(page, '#doc-title:has-text("Letter 1958")');
  await page.goBack();
  await gone(page, "#photo-view");
  await shown(page, "#grid .letter-card");
  // Picking what to share, each document is there to tap.
  await page.click("[data-stack-back]");
  await at(page, /^(?!.*albums=).*kinds=Documents/, "Documents, from a stack, went somewhere else");
  await shown(page, "#grid .stack-card");
  await page.click("#share-pick");
  await page.waitForFunction(() => !document.querySelector("#grid .stack-card") && document.querySelectorAll("#grid .doc-card").length > 60);
  await page.click('#sharebar [data-sh="stop"]');
  await shown(page, "#grid .stack-card");
  // The same letter scanned twice stands once, and leads to the other scan.
  await page.evaluate(async () => {
    const { api } = await import(new URL("session.js", document.querySelector('script[type="module"]').src));
    const rows = (await api("/api/items")).items, id = t => rows.find(r => r.title.startsWith(t)).id;
    await api(`/api/items/${id("Report card")}`, { method: "PATCH", body: { scan_of: id("Ferry pass") } });
  });
  await page.reload();
  await page.click('#grid .stack-card:has-text("Summer on the ferry")');
  await page.waitForFunction(() => document.querySelectorAll("#grid .papers .card").length === 1);
  await page.click("#grid .papers .card");
  await at(page, /item=doc/, "the first scan is not in the address");
  const firstScan = await page.evaluate(() => location.hash);
  await page.click("#doc-page [data-rd-scan]");
  await shown(page, '#doc-title:has-text("Report card")');
  await page.waitForFunction(was => location.hash !== was, firstScan);
  await page.reload();  // (it stands in no list, yet its address opens it)
  await shown(page, '#doc-title:has-text("Report card")');
  await page.click("#doc-page [data-rd-close]");
  await gone(page, "#photo-view");
  await page.evaluate(async () => {
    const { api } = await import(new URL("session.js", document.querySelector('script[type="module"]').src));
    const rows = (await api("/api/items")).items, card = rows.find(r => r.title.startsWith("Report card"));
    await api(`/api/items/${card.id}`, { method: "PATCH", body: { scan_of: null } });
    for (const a of (await api("/api/collections")).albums) if (a.title === "Letters from Bruna") await api(`/api/albums/${a.id}`, { method: "POST", body: { deleted: true } });
  });
  await page.click("#album-head [data-album-del]");
  await page.waitForFunction(() => /taken apart/.test(document.querySelector("#album-msg").textContent));
  await page.evaluate(() => { location.hash = "lib=1"; });
  await page.reload();

  step = "a caption under a photo, on its card and in the search";
  await kind(page, "Photos");
  await shown(page, "main.results .card[data-open-item]");
  await page.click("main.results .card[data-open-item]");
  await shown(page, "[data-words-edit]");
  await page.click("[data-words-edit]");
  await page.keyboard.type("Dinner on the pier in Italy");  // (i and l are keys of the viewer)
  await page.keyboard.press("Enter");
  await shown(page, ".pv-caption");
  check(await page.locator("#photo-view").isVisible(), "typing a caption closed the photo");
  await page.keyboard.press("Escape");
  await gone(page, "#photo-view");
  await shown(page, "main.results .card .title.cap");
  await page.fill("#q", "pier italy");
  await page.waitForFunction(() => document.querySelectorAll("main.results .card").length === 1);
  await page.fill("#q", "");
  // Taken away again, it stays away: what the page had read about the photo
  // before (its details, kept for the next look) must not bring it back.
  await at(page, /^(?!.*q=)/, "the emptied search is still in the address");
  await page.reload();
  await kind(page, "Photos");
  await shown(page, "main.results .card .title.cap");
  await Promise.all([
    page.waitForResponse(r => /\/api\/photo\/\d+$/.test(new URL(r.url()).pathname)),
    page.click("main.results .card:has(.title.cap)"),
  ]);
  await shown(page, ".pv-caption");
  await page.click("[data-words-edit]");
  await page.fill("#pv-words-form input[name=caption]", "");
  await page.keyboard.press("Enter");
  await gone(page, "#pv-words-form");
  check(await page.locator(".pv-caption").count() === 0, "a caption taken away is still shown");
  const [away, back] = await page.locator("#pv-next").isEnabled() ? ["#pv-next", "#pv-prev"] : ["#pv-prev", "#pv-next"];
  await page.click(away);
  await page.click(back);
  await page.waitForTimeout(300);
  check(await page.locator(".pv-caption").count() === 0, "a caption taken away came back at the next look");
  await page.keyboard.press("Escape");
  await gone(page, "#photo-view");
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "the search finds what was said in a video and what a photo shows";
  await page.fill("#q", "lemon cake");
  await shown(page, "main.results .card .deep");
  const said = await page.locator("main.results .card[data-open][data-at]").count();
  check(said > 0, "no video was found by what was said in it");
  await page.click("main.results .card[data-open][data-at]");
  await shown(page, "#video");
  await page.waitForFunction(() => document.querySelector("#video").currentTime > 0);
  await page.keyboard.press("Escape");
  await gone(page, "#scene");
  await page.fill("#q", "brown dog");
  await page.waitForFunction(() => /In the picture/.test((document.querySelector("main.results .card .deep") || {}).textContent || ""));
  await page.fill("#q", "");
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "the search finds a letter by the words in it, after what has them in its title";
  await page.fill("#q", "parcel friday");
  await shown(page, '#grid .group:has-text("Written in letters and papers")');
  check(/“.*Your parcel came on Friday.*”/.test(await page.textContent('main.results .card:has-text("Letter from Bruna") .deep')), "the card doesn't say where the letter has it");
  await page.click('main.results .card:has-text("Letter from Bruna")');
  await shown(page, "#doc-page .rd-row");
  await page.click("#doc-page [data-rd-close]");
  await gone(page, "#photo-view");
  await page.fill("#q", 'parcel friday "ox"');  // (too short to be asked for: it has to be there all the same)
  await page.waitForFunction(() => /Nothing matches/.test(document.querySelector("#grid").textContent));
  await page.waitForResponse(r => /api.moments.*parcel/.test(r.url()), { timeout: 1500 }).catch(() => {});
  check(!(await page.locator("main.results .card").count()), "a letter was found that doesn't hold every word");
  await page.fill("#q", "lighthouse skipper");
  await page.waitForFunction(() => { const g = [...document.querySelectorAll("#grid h2.group")].map(x => x.textContent);
    return g.length && /^Written in letters/.test(g[g.length - 1]); });
  await page.fill("#q", "");
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "the search finds photos by what is in them: the nearest first, the others below";
  await page.fill("#q", "a kite at Christmas");
  await page.waitForFunction(() => /^Photos that look like it/.test((document.querySelector("#grid h2.group") || {}).textContent || "")
    && document.querySelector("#grid .gsec .tiles [data-open-item^='photo:']"));
  const kites = await page.evaluate(() => [...document.querySelectorAll("#grid h2.group")].map(x => x.textContent));
  check(/^Photos that look like it \d+ photos/.test(kites[0]) && !kites.some(x => /^More photos/.test(x)), `photos by what is in them stand as ${kites.join(", ")}`);
  await page.fill("#q", "silly antics kite");
  await page.waitForFunction(() => /^Best matches .* and 12 photos/.test((document.querySelector("#grid h2.group") || {}).textContent || ""));
  const below = await page.evaluate(() => [...document.querySelectorAll("#grid h2.group")].map(x => x.textContent));
  check(/^More photos that look like it/.test(below[below.length - 1]), `the other photos stand as ${below.join(", ")}`);
  await page.fill("#q", '"kite"');
  await page.waitForFunction(() => /Nothing matches/.test(document.querySelector("#grid").textContent));
  await page.fill("#q", "");
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "a search few things answer in full: the best matches first, then what fits the rest";
  const everyone = await page.evaluate(async () => (await (await fetch("/api/library")).json()).scenes.find(s => s.people.length && !s.blank).people[0]);
  await page.fill("#q", `${everyone} zeppelin`);
  await page.waitForFunction(() => /^Nothing found for “zeppelin”\. Showing everything for/.test(document.querySelector("#count").textContent));
  await shown(page, "main.results .card");
  await page.fill("#q", `${everyone} zeppelin lemon`);
  await page.waitForFunction(() => /^Best matches for/.test(document.querySelector("#count").textContent)
    && /^Best matches/.test((document.querySelector("#grid h2.group") || {}).textContent || ""));
  // What happens in a video, with the moment: the sentence, not the words it is found by.
  await page.fill("#q", "chasing dog");
  await page.waitForFunction(() => [...document.querySelectorAll("main.results .card[data-at] .deep, main.results .card .deep")]
    .some(el => /^Two children run across a lawn after a dog\. at 0:0\d$/.test(el.textContent.trim())));
  // (Once a video changed, a face on it named otherwise say, the moments are asked for again.)
  await Promise.all([page.waitForResponse(r => /\/api\/moments\?/.test(r.url())), page.evaluate(async () => {
    const file = name => import(document.querySelector("script[type=module]").src.replace("main.js", name));
    const { replaceScene, refresh } = await file("library.js"), { state } = await file("core.js");
    replaceScene(state.scenes[0]);
    refresh(false);
  })]);
  // What means about the same is found too, unless a word in quotes has to be there.
  await page.fill("#q", "silly antics");
  await page.waitForFunction(() => /^Best matches first: “silly” “antics”/.test(document.querySelector("#count").textContent)
    && /^Two children run across a lawn after a dog\./.test((document.querySelector("main.results .card .deep") || {}).textContent || ""));
  await page.fill("#q", '"silly" antics');
  await page.waitForFunction(() => /Nothing matches/.test(document.querySelector("#grid").textContent));
  await page.fill("#q", "zeppelin");
  await page.waitForFunction(() => /Nothing matches/.test(document.querySelector("#grid").textContent));
  await page.fill("#q", "");
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "a phone's video is found by what happens in it, and opens there";
  await page.fill("#q", "feeds geese");
  const geese = page.locator("main.results .item-card[data-at]");
  await geese.first().waitFor();
  check(await geese.count() === 1 && /^Someone in a red scarf feeds the geese\. at 0:03$/.test((await geese.locator(".deep").textContent()).trim()), "the phone's video doesn't say what happens in it");
  await geese.click();
  await page.waitForFunction(() => { const v = document.querySelector("#pv-clip"); return !v.hidden && v.played.length; });
  const from = await page.evaluate(() => document.querySelector("#pv-clip").played.start(0));
  check(from > 0.5 && from < 1, `the phone's video plays from ${from}, not from just before the moment`);
  await page.keyboard.press("Escape");
  await gone(page, "#photo-view");
  await page.fill("#q", "");
  await page.evaluate(() => { location.hash = "lib=1"; });

  step = "the library on a map: pins, a pin's list, a picture from it, Back to the grid";
  // (From a section, as from anywhere: the menu's Library closes it, and the map is the library shown another way.)
  await page.click("#people-open");
  await shown(page, "#people");
  await page.click("#library-open");
  await gone(page, "#people");
  check(await page.locator("#library-open.on").count() === 1 && await page.locator("#people-open.on").count() === 0, "the menu does not say the library is open");
  await page.click('.viewsw [data-libview="map"]');
  await at(page, /(^|[#&])map=1(&|$)/, "the map has no address");
  await shown(page, "#map .mpin");
  check(/on the map/.test(await page.textContent("#map-note")), "the map does not say how many it shows");
  // (The admin's photos carry the GPS point read from their files.)
  const pinned = await page.evaluate(() => [...document.querySelectorAll("#map .mpin")]
    .reduce((n, el) => n + (+(el.querySelector("b") || {}).textContent || 1), 0));
  check(pinned >= 2, "the map shows fewer than two photos");
  await page.reload();
  await shown(page, "#map .mpin");
  await page.click('.viewsw [data-libview="map"]');  // (already on: nothing changes)
  // (Zoomed out far enough, photos near each other share a pin.)
  const many = page.locator("#map .mpin:has(b)");
  for (let i = 0; i < 6 && !(await many.count()); i++) {
    await page.click("#map .leaflet-control-zoom-out");
    await page.waitForTimeout(300);
  }
  if (await many.count()) {
    await many.first().click();
    await shown(page, "#map-panel .card");
    await page.click("#map-panel .card[data-open-item]");
    await shown(page, "#photo-view");
    check(await page.evaluate(() =>  // (in front of the map: its pins and list too)
      [...document.querySelectorAll("#map .mpin, #map-panel:not([hidden])")].every(m => {
        const r = m.getBoundingClientRect();
        const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return !el || !!el.closest("#photo-view");
      })), "the picture opened behind the map");
    await page.keyboard.press("Escape");
    await gone(page, "#photo-view");
    await page.click("#map-panel [data-map-close]");
    await gone(page, "#map-panel");
  } else {
    await page.locator("#map .mpin").first().click();
    await shown(page, "#photo-view");
    check(await page.evaluate(() =>  // (in front of the map: its pins and list too)
      [...document.querySelectorAll("#map .mpin, #map-panel:not([hidden])")].every(m => {
        const r = m.getBoundingClientRect();
        const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return !el || !!el.closest("#photo-view");
      })), "the picture opened behind the map");
    await page.keyboard.press("Escape");
    await gone(page, "#photo-view");
  }
  await page.click('.viewsw [data-libview="grid"]');
  await shown(page, "main.results .card");
  await at(page, /^(?!.*map=1)/, "the grid still says map");
  await page.goBack();
  await shown(page, "#map-wrap");
  check(await page.locator("#photo-view").isHidden(), "Back from the grid opened a picture");
  await page.evaluate(() => { location.hash = "lib=1"; });
  await gone(page, "#map-wrap");
  await shown(page, "#grid");

  step = "a deploy while the tab is open offers a reload";
  check(!(await page.locator("#newver").isVisible()), "the reload offer shows with nothing new");
  const named = await page.evaluate(async () => {
    const mine = document.querySelector('meta[name="site-version"]').content;
    const server = (await (await fetch("/api/version")).json()).static;
    // (The scripts are modules under the version's path; each loaded one is listed.
    // The map's own code, Leaflet, is one plain file named by the version as ?v=.)
    const res = performance.getEntriesByType("resource").map(e => new URL(e.name));
    if (res.some(u => u.pathname === "/static/leaflet.js" && u.searchParams.get("v") !== mine)) return false;
    const scripts = res.map(u => u.pathname).filter(p => p.endsWith(".js") && p !== "/static/leaflet.js");
    return mine && mine === server && document.querySelector(`script[type=module][src="/static/v/${mine}/main.js"]`) !== null
      && scripts.length > 10 && scripts.every(p => p.startsWith(`/static/v/${mine}/`));
  });
  check(named, "the page does not name its files by the server's version");
  await page.route("**/api/version", route => route.fulfill({ json: { static: "newer", running: null, checkout: null, started: 1 } }));
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await shown(page, "#newver");
  await page.unroute("**/api/version");

  step = "recent changes: a change is listed and Undo takes it back";
  await page.evaluate(() => { location.hash = "lib=1"; });
  await shown(page, "#grid .card");
  const edited = await page.evaluate(async () => {
    const s = (await (await fetch("/api/library")).json()).scenes[0];
    const r = await fetch("/api/scenes/" + encodeURIComponent(s.id), { method: "PATCH",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify({ title: "A title typed by mistake" }) });
    return { ok: r.ok, title: s.title };
  });
  check(edited.ok, "the edit was refused");
  await page.click("#me-btn");
  await page.click("#changes-open");
  await at(page, /(^#|&)view=changes$/, "Recent changes is not in the address");
  const top = page.locator("#changes-body .change").first();
  await page.waitForFunction(() => /A title typed by mistake/.test((document.querySelector("#changes-body .change") || {}).textContent || ""));
  await top.locator("[data-ch-undo]").click();
  await page.waitForFunction(() => /Undone/.test((document.querySelector("#changes-body .change .change-do") || {}).textContent || ""));
  check((await top.textContent()).includes(edited.title), "Undo did not put the old title back");
  check(await page.locator("#changes-body .change.undone").count() >= 3, "the tree changes undone earlier are not listed as undone");

  step = "report a problem, and the admin reads it";
  await page.click("#changes-close");
  await gone(page, "#changes");
  await page.click("#me-btn");
  await page.click("#report-open");
  await page.fill("#report-form textarea", "The smoke test could not find the picnic.");
  await page.click("#report-form button[type=submit]");
  await shown(page, "#report-thanks");
  await page.click("#report-done");
  await gone(page, "#report");
  await page.click("#me-btn");
  await shown(page, "#changes-n");
  await page.click("#changes-open");
  await page.click('#changes-tabs [data-ch-tab="problems"]');
  await shown(page, '#changes-body .change:has-text("could not find the picnic")');
  await page.click("#changes-body [data-ch-done]");
  await page.waitForFunction(() => document.querySelector("#changes-n").hidden);
  await page.goBack();
  await gone(page, "#changes");

  step = "an admin names a movie disc's extras (the demo has no movies: the answers are made up)";
  const extra = (n, title, row, named) => ({ id: `x5-0000000${n}`, title, row, named, runtime: 65 * n, file: { playable: true } });
  let disc = { id: "m5", title: "The Long Picnic", year: 1950, to_name: 2,
    extras: [extra(1, "Outtakes", "bloopers", true), extra(2, "Extra 1", "more", false), extra(3, "Extra 2", "more", false)] };
  const sent = [];
  await page.route("**/api/library*", async route => {
    const r = await route.fetch();
    await route.fulfill({ response: r, json: { ...await r.json(), movies: true } });
  });
  await page.route("**/media/still/**", route => route.fulfill({ status: 404, body: "" }));
  await page.route("**/api/media/extras", route => {
    if (route.request().method() === "POST") {
      const changes = route.request().postDataJSON().extras;
      sent.push(changes);
      disc = { ...disc, to_name: 1, extras: disc.extras.map(x => {
        const c = changes.find(y => y.id === x.id);
        return c ? { ...x, title: c.title, row: c.row, named: true } : x;
      }) };
    }
    return route.fulfill({ json: { movies: [disc], to_name: disc.to_name } });
  });
  check(await page.locator("#extras-open").evaluate(b => b.hidden), "a site without movies offers to name extras");
  await page.reload();
  await shown(page, "#me-btn");
  await page.waitForFunction(() => !document.querySelector("#extras-open").hidden);
  await page.click("#me-btn");
  await page.click("#extras-open");
  await at(page, /(^#|&)view=extras$/, "Disc extras is not in the address");
  await shown(page, "[data-ex-movie] h3:has-text('2 extras to name')");
  check(await page.locator("[data-ex]").first().getAttribute("data-ex") === "x5-00000002", "the extras without a name are not first");
  await page.click("[data-ex-save]");
  await shown(page, "#extras-msg:has-text('Nothing to save')");
  await page.fill('[data-ex="x5-00000002"] input', "Packing the basket");
  await page.selectOption('[data-ex="x5-00000002"] select', "documentaries");
  await page.click("[data-ex-save]");
  await shown(page, "[data-ex-movie] h3:has-text('1 extra to name')");
  check(JSON.stringify(sent) === JSON.stringify([[{ id: "x5-00000002", title: "Packing the basket", row: "documentaries" }]]),
    "saving sent something else: " + JSON.stringify(sent));
  await page.goBack();
  await gone(page, "#extras");
  await page.goForward();
  await shown(page, "#extras");
  await page.click("#extras-close");
  await gone(page, "#extras");
  for (const path of ["**/api/library*", "**/media/still/**", "**/api/media/extras"]) await page.unroute(path);

  step = "Movies: the posters, a movie's page, the player and Back (made-up answers again)";
  const reel = await page.evaluate(async () => (await (await fetch("/api/library")).json()).scenes[0].id);
  const file = { playable: true, video: null, audio: null, resolution: "1920x1080", hdr: null, size: 9e9 };
  const film = { id: "m5", kind: "movie", title: "The Long Picnic", sort_title: "long picnic", year: 1950, runtime: 6120,
    overview: "Two friends and a basket.", genres: ["Comedy"], rating: 7.5, certification: "PG", art: [], file };
  const loud = { ...film, id: "m6", title: "Night Train", sort_title: "night train", file: { ...file, audio: "DTS", playable: false } };
  await page.route("**/api/library*", async route => {
    const r = await route.fetch();
    await route.fulfill({ response: r, json: { ...await r.json(), movies: true, movies_page: true } });
  });
  await page.route("**/api/media", route => route.fulfill({ json: { movies: [loud, film], series: [], continue: [], error: null } }));
  await page.route("**/api/media/movie/*", route => {
    const m = [film, loud].find(x => route.request().url().endsWith(x.id));
    return m ? route.fulfill({ json: { movie: m, stream: m === film ? broken : { state: "none" }, chapters: [{ n: 0, title: null, start: 0, end: 1 }, { n: 1, title: "The basket", start: 1, end: 2 }],
      extras: m === film ? [{ ...extra(1, "Outtakes", "bloopers", true), kind: "extra", movie: "m5", art: [], file, stream: { ...broken, src: "/media/stream/x5-00000001/0/master.m3u8" } }] : [] } })
      : route.fulfill({ status: 404, json: { error: "no such movie" } });
  });
  await page.route("**/media/still/**", route => route.fulfill({ status: 404, body: "" }));
  // (The Long Picnic has a stream whose list nobody can read: hls.js is fetched, gives up, and the file plays.)
  const broken = { state: "ready", src: "/media/stream/m5/0/master.m3u8", compatible_src: null, compatible: [], audio: [], subtitles: [],
    qualities: [{ quality: "720", label: "Smaller (720p)", width: 1280, height: 720, codecs: "vp09.00.40.08", kbps: 900 }] };
  const streamsAsked = [];
  await page.route("**/media/stream/**", route => { streamsAsked.push(route.request().url().split("/")[5]); return route.fulfill({ contentType: "application/vnd.apple.mpegurl", body: "nothing" }); });
  await page.route("**/media/file/**", route => route.continue({ url: `${base}/media/video/${encodeURIComponent(reel)}` }));
  await page.route("**/api/progress", route => route.request().method() === "POST" ? route.fulfill({ json: { ok: true, kept: true } }) : route.continue());
  check(await page.locator("#movies-group").evaluate(b => b.hidden), "a site without movies has a Movies section");
  await page.reload();
  await shown(page, "#movies-open");
  await page.click("#movies-open");
  await shown(page, '[data-mv="m5"]');
  await at(page, /(^#|&)view=movies$/, "Movies is not in the address");
  check((await page.locator(".mv-name").allTextContents()).join() === "The Long Picnic,Night Train", "the posters are not in order");
  await page.click('[data-mv="m5"]');
  await shown(page, '.mv-row h2:has-text("Bloopers")');
  await at(page, /(^#|&)movie=m5$/, "a movie's page is not in the address");
  await page.click(".mv-do .primary");
  await page.waitForFunction(() => { const v = document.querySelector("#mv-video"); return v && v.currentTime > 0; });
  check(streamsAsked.includes("m5") && await page.evaluate(() => !!window.Hls), "the movie's stream was not tried first");
  await at(page, /(^#|&)movie=m5&play=m5$/, "the player is not in the address");
  await page.click('.mv-still:has-text("Outtakes")');
  await page.waitForFunction(() => /x5-00000001$/.test((document.querySelector("#mv-video") || {}).src || ""));
  check(streamsAsked.includes("x5-00000001"), "the extra's own stream was not tried first");
  await page.goBack();
  await gone(page, "#mv-stage");
  check(await page.locator("#mv-video").count() === 0, "Back left the movie playing");
  await shown(page, ".mv-do .primary");
  await page.goBack();
  await shown(page, '[data-mv="m6"]');
  await page.click('[data-mv="m6"]');
  await page.click(".mv-do .primary");
  await shown(page, ".mv-say:has-text('This browser')");  // (sound it can't play: it says so)
  await page.click("[data-mv-stop]");
  await page.click("#people-open");
  await gone(page, "#movies");
  await page.goBack();
  await shown(page, '#movies .mv-about h1:has-text("Night Train")');
  await page.click("#home-open");
  await gone(page, "#movies");
  await shown(page, "#movies-open");

  step = "TV shows: beside Movies, a show's seasons, an episode, the one after it and Back (made-up answers)";
  const episode = (id, season, n, title, progress) => ({ id, kind: "episode", series: "s7", series_title: "Cove Lights", season, episode: n, title,
    overview: "Somebody knows more.", air_date: "1999-10-0" + n, runtime: 3000, file, ...(progress ? { progress } : {}) });
  const parts = [episode("e9", 0, 1, "How it was made"), episode("e1", 1, 1, "Low Tide", { position: 3000, duration: 3000, watched: true, updated_at: 5 }),
    episode("e2", 1, 2, "The Lamp"), episode("e3", 2, 1, "High Water"), { ...episode("e4", 2, 2, "The Pier"), shares: "e3" }];
  const show = { id: "s7", kind: "series", title: "Cove Lights", sort_title: "cove lights", year: 1999, overview: "A small port with many secrets.",
    genres: ["Mystery"], certification: null, rating: 8, art: [], seasons: [0, 1, 2], episode_count: 5 };
  await page.route("**/api/media", route => route.fulfill({ json: { movies: [film], continue: [], error: null,
    series: [{ ...show, progress: parts[1].progress, last_episode: "e1", next: parts[2] }] } }));
  await page.route("**/api/media/series/*", route => route.fulfill({ json: { series: { ...show, next: "e2" }, episodes: parts } }));
  await page.route("**/api/media/*/stream", route => { streamsAsked.push(route.request().url().split("/")[5]); return route.fulfill({ json: { state: "none" } }); });
  await page.click("#movies-open");
  await shown(page, '[data-mv="m5"]');
  // (One place in the menu; the tabs on its pages lead from Movies to TV shows and to Discs and requests.)
  check(await page.locator('#movies-tabs [data-watch="movies"].on').count() === 1, "the tabs do not say Movies is open");
  // The search box finds movies here, also from a movie's page, and shows under TV shows.
  await oneBox(page, "Find a movie");
  await page.fill("#find", "zz");
  await shown(page, '#movies-body :text("No movie by that name.")');
  await page.fill("#find", "PICNIC");
  await page.click('[data-mv="m5"]');
  await shown(page, '#movies .mv-about h1:has-text("The Long Picnic")');
  await oneBox(page, "Find a movie");
  check(await page.inputValue("#find") === "", "what was looked for stays in the box on a movie's page");
  await page.locator("#find").pressSequentially("pic");
  await shown(page, '[data-mv="m5"]');
  // (Turned to a phone's width, the page's own box has the same words.)
  const wide = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 800 });
  await oneBox(page, "Find a movie");
  check(await page.inputValue("#movies-find") === "pic", "what is looked for is gone when the window gets narrow");
  await page.setViewportSize(wide);
  check(await page.inputValue("#find") === "pic", "letters get lost on the way from a movie's page to all of them");
  await at(page, /(^#|&)view=movies$/, "looking for a movie does not lead to all of them");
  await page.goBack();
  await shown(page, '#movies .mv-about h1:has-text("The Long Picnic")');
  await page.goBack();
  await shown(page, '[data-mv="m5"]');
  await page.click('#movies-tabs [data-watch="shows"]');
  await shown(page, '[data-mv="s7"]');
  await oneBox(page, "Find a show");
  check(await page.inputValue("#find") === "", "a movie looked for is looked for in the shows too");
  await page.click('#movies-tabs [data-watch="movies"]');
  await shown(page, '[data-mv="m5"]');
  // (On a phone all three are in reach, with the search under them.)
  const roomy = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 800 });
  const cut = await page.evaluate(() => {
    const find = document.querySelector("#movies-find").getBoundingClientRect(), box = document.querySelector("#movies-tabs").getBoundingClientRect();
    return [...document.querySelectorAll("#movies-tabs button")].filter(b => {
      const r = b.getBoundingClientRect();
      return r.left < box.left || r.right > box.right + 1 || (find.height && r.bottom > find.top + 1);
    }).map(b => b.textContent.trim());
  });
  check(!cut.length, `on a phone these tabs are not in reach: ${cut}`);
  await page.setViewportSize(roomy);
  await page.click('#movies-tabs [data-watch="shows"]');
  await shown(page, '.mv-card:has-text("Next: S1 E2")');
  await at(page, /(^#|&)view=tv$/, "TV shows is not in the address");
  check(await page.locator('#movies-tabs [data-watch="shows"].on').count() === 1 && await page.locator('#movies-tabs [data-watch="movies"].on').count() === 0
    && await page.locator("#movies-open.on").count() === 1, "the menu and the tabs do not say TV shows is open");
  await page.click('[data-mv="s7"]');
  await shown(page, '.tv-ep:has-text("The Lamp")');
  await at(page, /(^#|&)show=s7$/, "a show's page is not in the address");
  check((await page.locator("[data-tv-season]").allTextContents()).join() === "Season 1,Season 2,Specials", "the seasons are not in order");
  await page.click('[data-tv-season="2"]');
  await at(page, /(^#|&)show=s7&season=2$/, "the season is not in the address");
  check((await page.locator(".tv-ep b").allTextContents()).join() === "1–2. High Water / The Pier", "two episodes in one file are not one line");
  await page.reload();
  await shown(page, '.tv-ep:has-text("High Water")');
  await page.click(".mv-do .primary");  // (S1 E2, the one after what was watched)
  await page.waitForFunction(() => { const v = document.querySelector("#mv-video"); return v && /e2$/.test(v.src) && v.currentTime > 0; });
  await at(page, /(^#|&)show=s7&play=e2$/, "the episode is not in the address");
  check(streamsAsked.includes("e2"), "the episode's lighter versions were not asked for");
  await shown(page, '.tv-ep.on:has-text("The Lamp")');
  await page.evaluate(() => { const v = document.querySelector("#mv-video"); v.currentTime = v.duration - 0.2; return v.play(); });
  await shown(page, '.mv-say:has-text("Next: S2 E1")');
  await page.click('[data-mv-todo="next"]');
  await page.waitForFunction(() => /e3$/.test((document.querySelector("#mv-video") || {}).src || ""));
  await shown(page, '.tv-ep.on:has-text("High Water")');
  await page.goBack();
  await gone(page, "#mv-stage");
  await at(page, /(^#|&)show=s7&season=2$/, "Back forgot the season");
  await page.evaluate(() => { location.hash = "#show=s7&season=0"; });
  await shown(page, '.tv-ep:has-text("How it was made")');
  await page.click('.tv-ep:has-text("How it was made")');
  await shown(page, "#mv-stage");
  await page.click('[data-tv-season="1"]');
  await page.click('.tv-ep:has-text("The Lamp")');
  await shown(page, '.tv-ep.on:has-text("The Lamp")');
  await page.goBack();
  await gone(page, "#mv-stage");
  await shown(page, '[data-tv-season="0"][aria-pressed="true"]');  // (the page as it was left, not S1)
  await page.goBack();
  await shown(page, '[data-tv-season="2"][aria-pressed="true"]');
  await page.goBack();
  await shown(page, '[data-mv="s7"]');
  await page.click("#home-open");
  await gone(page, "#movies");
  await shown(page, "#movies-open");
  for (const path of ["**/api/library*", "**/api/media", "**/api/media/movie/*", "**/api/media/series/*", "**/api/media/*/stream", "**/media/still/**", "**/media/stream/**", "**/media/file/**", "**/api/progress"])
    await page.unroute(path);

  step = "Uploads: a disc's folder is chosen, checked, sent in pieces and picked up again (made-up answers)";
  const arrived = [];
  let going = null, breaks = 1, age = 0;
  await page.route("**/api/library*", async route => {
    const r = await route.fetch();
    await route.fulfill({ response: r, json: { ...await r.json(), movies: true, movies_page: true, uploads: true } });
  });
  await page.route("**/api/uploads/search?*", route => route.fulfill({ json: { title: "The Long Picnic", year: 1950, sure: true,
    matches: [{ id: 77, title: "The Long Picnic", year: 1950, overview: "Two friends and a basket.", poster: false, item: null }] } }));
  await page.route("**/api/uploads", route => {
    if (route.request().method() === "POST") {
      const sent = route.request().postDataJSON();
      going = { ...sent, id: "20260101-120000-abcdef", stage: "sending", have: 0, size: sent.files.reduce((n, f) => n + f.size, 0), files: sent.files.map(f => ({ ...f, have: 0 })) };
      return route.fulfill({ json: { upload: going, piece: 4 } });
    }
    return route.fulfill({ json: { uploads: going ? [going] : [], there: true, importer: { there: true, note: null }, age } });
  });
  await page.route("**/api/uploads/*/files/*", route => {
    if (breaks && arrived.length === 1) { breaks--; return route.abort(); }  // (the connection drops once)
    const [, n, start] = /files\/(\d+)\?at=(\d+)/.exec(route.request().url()).map(Number);
    arrived.push(`${n}@${start}`);
    going.files[n].have = start + route.request().postDataBuffer().length;
    going.have = going.files.reduce((sum, f) => sum + f.have, 0);
    return route.fulfill({ json: { have: going.files[n].have } });
  });
  await page.route("**/api/uploads/*/finish", route => { going.stage = "ready"; return route.fulfill({ json: { upload: going } }); });
  check(await page.locator("#uploads-open").evaluate(b => b.hidden), "a site that takes no uploads offers them");
  await page.reload();
  await page.click("#me-btn");
  await page.click('#me-menu #uploads-open:has-text("Add movies and TV")');
  await shown(page, "#up-drop");
  await at(page, /(^#|&)view=uploads$/, "Uploads is not in the address");
  await page.setInputFiles("#up-files", [["The Long Picnic (1950).mkv", "0123456789"], ["Trailer.mkv", "abc"], ["notes.txt", "x"]]
    .map(([name, text]) => ({ name, mimeType: "video/x-matroska", buffer: Buffer.from(text) })));
  await shown(page, '.up-is h2:has-text("The Long Picnic (1950)")');
  check(await page.locator(".up-files > li").count() === 2, "a file that is no video is offered to be sent");
  await page.click('[data-up="send"]');
  await shown(page, '.up-item:has-text("Trying again")');
  await shown(page, '.up-item:has-text("All here")');
  const dropped = errors.findIndex(e => /ERR_FAILED/.test(e));  // (the browser notes the connection dropped above)
  if (dropped >= 0) errors.splice(dropped, 1);
  check(arrived.join() === "0@0,0@4,0@8,1@0", `the pieces came as ${arrived}`);
  check(going.files.map(f => f.row || f.part).join() === "movie,trailers", "the files are not said to be what they are");
  await page.click("#movies-open");
  await gone(page, "#uploads");
  await at(page, /(^#|&)view=movies$/, "Movies is not in the address");
  await page.goBack();
  await shown(page, "#up-drop");
  await page.route("**/api/uploads/episodes?id=9", route => route.fulfill({ json: { id: 9, title: "Picnic Street", year: 1990,
    episodes: [{ season: 3, episode: 2, title: "The Wrong Basket", have: false }] } }));
  going = { id: "20260101-130000-abcdef", stage: "ready", kind: "tv", match: { id: 9, title: "Picnic Street", year: 1990 }, source: "Slipcase", size: 5e9,
    files: [{ name: "a.mkv", size: 5e9, part: "episode", season: 3, episodes: [2] }] };
  await shown(page, '.up-item:has-text("Picnic Street (1990)") .up-episodes >> text="S3 E2 · The Wrong Basket"');
  await page.unroute("**/api/uploads/episodes?id=9");
  age = 130;
  await shown(page, '.up-says:has-text("This is how things were 2 minutes ago.")');
  for (const path of ["**/api/library*", "**/api/uploads/search?*", "**/api/uploads", "**/api/uploads/*/files/*", "**/api/uploads/*/finish"])
    await page.unroute(path);

  step = "Discs and requests: where each disc stands, and asking for a title (made-up answers)";
  const aDisc = { kind: "movie", what: "main", year: 1950, season: null, disc: "", format: "DVD", place: "", about: "", note: "", hand: null, picture: false, asked: null, item: null };
  const shelf = { title: "The top shelf", search: true, requests: [], discs: [
    { ...aDisc, id: 1, title: "Night Train", state: "library", item: "m1" }, { ...aDisc, id: 2, title: "The Long Picnic", state: "todo" },
    { ...aDisc, id: 3, title: "Paper Boats", state: "copied" }, { ...aDisc, id: 4, title: "Night Train", state: "copy" }] };
  const sentDiscs = [];
  await page.route("**/api/library*", async route => {
    const r = await route.fetch();
    await route.fulfill({ response: r, json: { ...await r.json(), movies: true, movies_page: true, requests_new: 2 } });
  });
  await page.route("**/api/discs**", route => {
    if (route.request().method() === "PATCH") { sentDiscs.push(route.request().postDataJSON()); shelf.discs[1] = { ...shelf.discs[1], state: "copied", hand: "copied" }; }
    return route.fulfill({ json: shelf });
  });
  await page.route("**/api/requests**", route => {
    const r = route.request();
    if (r.url().includes("/search")) return route.fulfill({ json: { title: "Lantern", year: null, sure: false,
      matches: [{ id: 77, title: "The Lantern Maker", year: 1967, overview: "He lights the harbor.", poster: false, item: null }] } });
    if (r.url().endsWith("/seen")) return route.fulfill({ json: { ok: true } });
    sentDiscs.push(r.postDataJSON());
    shelf.requests = [{ id: 5, kind: "movie", title: "The Lantern Maker", year: 1967, note: "", answer: "", created_at: 1.7e9, outcome: null, poster: false,
      state: "asked", item: null, disc: null, disc_picture: false, have: null, people: ["Rosa", "Ben"], mine: true }];
    return route.fulfill({ json: shelf });
  });
  await page.reload();
  await shown(page, '#movies-open .badge:has-text("2")');
  await page.click("#movies-open");
  await shown(page, '#movies-tabs [data-watch="discs"] .badge:has-text("2")');
  await page.click('#movies-tabs [data-watch="discs"]');
  await gone(page, "#movies");
  await at(page, /(^#|&)view=discs$/, "Discs and requests is not in the address");
  check(await page.locator("#movies-open.on").count() === 1 && await page.locator('#discs [data-watch="discs"].on').count() === 1, "the menu and the tabs do not say Discs and requests is open");
  await shown(page, '.dc-count:has-text("1 of 3")');  // (a second copy doesn't count)
  await shown(page, '#dc-requests:has-text("Nobody has asked")');
  await page.waitForFunction(() => !document.querySelector("#movies-open .badge").textContent);
  await page.click('[data-dc="filter"][data-id="todo"]');
  check(await page.locator(".dc-disc").count() === 1, "Not yet shows more than what is to do");
  await page.click('.dc-disc:has-text("The Long Picnic")');
  await page.click('.dc-more [data-dc="edit"]');
  await page.selectOption("[data-dc-form] [name=state]", "copied");
  await page.click("[data-dc-form] .primary");
  await gone(page, "[data-dc-form]");
  await page.click('[data-dc="filter"][data-id="coming"]');
  check(await page.locator(".dc-disc").count() === 2, "a disc that was copied is not on the way");
  check(sentDiscs[0].state === "copied" && sentDiscs[0].title === "The Long Picnic", "the disc is not saved as it was changed");
  // An answer that comes late leaves what is being typed alone.
  await page.click('.dc-disc:has-text("The Long Picnic")');
  await page.click('.dc-more [data-dc="edit"]');
  await page.fill("[data-dc-form] [name=note]", "scratched");
  await page.fill("[data-dc-search] [name=q]", "lan");
  const late = page.waitForResponse("**/api/discs");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await (await late).finished();
  await page.waitForTimeout(100);
  check(await page.inputValue("[data-dc-form] [name=note]") === "scratched" && await page.inputValue("[data-dc-search] [name=q]") === "lan",
    "a late answer wipes what was being typed");
  await page.click('.dc-more [data-dc="shut"]');
  await oneBox(page, "Find a disc");
  await page.fill("#find", "paper 1950");
  await page.waitForFunction(() => document.querySelectorAll(".dc-disc").length === 1);
  await page.fill("[data-dc-search] [name=q]", "lantern");
  await page.press("[data-dc-search] [name=q]", "Enter");
  await page.click('[data-dc="pick"]');
  await shown(page, '#dc-requests li:has-text("Asked for by Rosa and Ben")');
  check(sentDiscs[1].number === 77 && sentDiscs[1].title === "The Lantern Maker", "another title was asked for than the one picked");
  await gone(page, '[data-dc="pick"]');
  await page.click("#people-open");
  await gone(page, "#discs");
  for (const path of ["**/api/library*", "**/api/discs**", "**/api/requests**"]) await page.unroute(path);
  await page.goto(base + "/");
  await page.reload();
  await shown(page, "#homepage");

  step = "the admin sets the family's name and who to ask (the title follows)";
  await page.click("#me-btn");
  await page.click("#admin-open");
  await page.click("[data-mg-tab=logins]");
  await shown(page, "#site-name-form");
  check(await page.inputValue("#site-name-form [name=site_title]") === "", "the title field holds a name nobody typed");
  await page.fill("#site-name-form [name=site_family]", "Smith");
  await page.fill("#site-name-form [name=site_contact]", "Pat");
  await Promise.all([page.waitForEvent("load"), page.click("#site-name-form button[type=submit]")]);
  await page.waitForFunction(() => document.title === "Smith Family Library");
  await page.waitForSelector("#homepage [data-home-decade]", { state: "attached" });
  const words = await page.evaluate(() => [...document.querySelectorAll("#welcome .welcome-text")].map(p => p.textContent).join(" "));
  check(words.includes("the Smith family's home videos") && words.includes("Ask Pat for a new one"),
    "the welcome page does not say the family's name and who to ask: " + words);
  await shown(page, "#site-name-form");  // (saving loads the page again, on the same tab)
  check(await page.inputValue("#site-name-form [name=site_title]") === "", "saving the form froze the shown title");
  check(await page.inputValue("#site-name-form [name=site_family]") === "Smith", "the family's name is not in its field");
  await page.fill("#site-name-form [name=site_family]", "");
  await page.fill("#site-name-form [name=site_contact]", "");
  await Promise.all([page.waitForEvent("load"), page.click("#site-name-form button[type=submit]")]);
  await page.waitForFunction(() => document.title === "Family Library");
  await page.waitForSelector("#homepage [data-home-decade]", { state: "attached" });  // the library is in again
  await page.click("#admin-close");

  step = "Manage: what is shared, and from a number to the library";
  await page.evaluate(() => { location.hash = "view=sharing"; });
  await shown(page, ".mg-table");
  await page.waitForFunction(() => document.querySelector('[data-mg-kind="Photos"][data-mg-shared="Not shared"]'));
  const unshared = +await page.textContent('[data-mg-kind="Photos"][data-mg-shared="Not shared"]');
  check(await page.locator(".mg-people li").count() === 2, "the two other logins are not listed");
  const walt = await page.textContent('.mg-people li:has-text("Walt") span');
  await page.click('[data-mg-kind="Photos"][data-mg-shared="Not shared"]');
  await gone(page, "#admin");
  await at(page, /kinds=Photos&shared=Not/, "the filter for who can see it is not in the address");
  const cards = page.locator("#grid .card");
  check(await cards.count() === unshared, `${await cards.count()} photos shown, not ${unshared}`);

  step = "Manage: many shared at once, and taken back";
  await page.click("#share-pick");
  await cards.nth(0).click();
  check(await page.locator("#photo-view").isHidden(), "a tap while picking opened the photo");
  await cards.nth(2).click({ modifiers: ["Shift"] });
  await shown(page, '#sharebar :text("3 photos picked")');
  await page.click("#sharebar [data-sh=all]");
  await page.click("#sharebar [data-sh=logins]");
  await page.check('#sharebar input[value="walt"]');
  await page.click("#sharebar [data-sh=chosen]");
  await shown(page, `#sharebar :text("Only you and Walt will be able to see these ${unshared} photos.")`);
  const rules = () => page.evaluate(async () => (await (await fetch("/api/visibility")).json()).rules);
  const rulesWas = await rules();
  await page.click("#sharebar [data-sh=yes]");
  await shown(page, "#sharebar [data-sh=undo]");
  check(await cards.count() === 0, "photos shared now are still under Not shared");
  check(Object.values(await rules()).filter(r => r.level === "logins" && r.logins.includes("walt")).length === unshared, "the photos were not shared");
  await page.click("#sharebar [data-sh=undo]");
  await shown(page, '#sharebar :text("Undone")');
  check(await cards.count() === unshared, "Undo did not bring them back");
  const plain = r => JSON.stringify(Object.entries(r).map(([k, v]) => [k, v.level, v.logins]).sort());
  check(plain(await rules()) === plain(rulesWas), "Undo left other rules than before");
  await page.click("#sharebar [data-sh=stop]");
  await gone(page, "#sharebar");
  await cards.nth(0).click();
  await shown(page, "#photo-view");
  await page.keyboard.press("Escape");

  step = "Manage: the photos a login is in, shared by themselves";
  await page.evaluate(() => { location.hash = "view=sharing"; });
  await page.click('[data-mg-follow="walt"]');
  await page.fill("#mg-follow-name", "Nobody Known");
  await page.click("#mg-follow-form button[type=submit]");
  await shown(page, '.mg-follows :text("Nobody here has that name")');
  await page.fill("#mg-follow-name", "Sam Example");
  await page.click("#mg-follow-form button[type=submit]");
  await shown(page, "[data-mg-follow-yes]");
  const more = +/will see (\d+) more/.exec(await page.textContent(".mg-follow"))[1];
  check(more > 0, "no photos of Sam to share in the made-up library");
  check(plain(await rules()) === plain(rulesWas), "photos were shared before the answer");
  await page.click("[data-mg-follow-yes]");
  await shown(page, '.mg-follows :text("Sees photos of Sam Example")');
  const own = Object.entries(await rules()).filter(([k, r]) => !(k in rulesWas) && r.level === "logins" && r.logins.includes("walt"));
  check(own.length === more, `${own.length} photos of Sam shared, not ${more}`);
  await page.click('[data-mg-unfollow="walt"]');
  await shown(page, '[data-mg-follow="walt"]');
  check(plain(await rules()) === plain(rulesWas), "stopping did not take the site's own rules back");
  await page.click("#admin-close");

  step = "Manage: the server, and Back";
  await page.click("#me-btn");
  await page.click("#admin-open");
  check(await page.textContent('.mg-people li:has-text("Walt") span') === walt, "Walt sees something else after Undo");
  await page.click("[data-mg-tab=server]");
  await at(page, /view=server/, "the Server tab is not in the address");
  await shown(page, ".mg-disk");
  check(/42 of 42/.test(await page.textContent('.mg-readers tr:has-text("A description")')), "Server does not say what has been read");
  await page.reload();
  await shown(page, ".mg-disk");
  await page.goBack();
  await gone(page, "#admin");

  step = "the admin hides a person";
  await page.evaluate(() => { location.hash = "person=Imogen+Elder"; });
  await shown(page, "[data-p-manage]");
  await page.click("[data-p-manage]");
  await page.selectOption(".pwho [data-vis-level]", "private");
  await page.waitForFunction(() => /Only you/.test((document.querySelector(".pwho .vis-msg") || {}).textContent || ""));
  await page.context().close();
}

async function viewer(browser) {
  step = "a view-only login: no editing, no hidden person, no unshared documents";
  const page = await open(browser, "guest");
  check(await page.locator("#help-open:visible").count() === 0, "a view-only login is offered Help label");
  await page.click("#me-btn");
  check(await page.locator("#changes-open:visible").count() === 0, "a view-only login is offered Recent changes");
  check(await page.locator("#report-open:visible").count() === 1, "a view-only login cannot report a problem");
  await page.click("#me-btn");
  const seen = await page.evaluate(async () => {
    const get = async u => { const r = await fetch(u); return r.ok ? JSON.stringify(await r.json()) : String(r.status); };
    return { library: await get("/api/library"), people: await get("/api/people"),
      tree: await get("/api/family"), items: await get("/api/items"),
      page: (await fetch("/api/person?name=Imogen%20Elder")).status };
  });
  for (const k of ["library", "people", "tree", "items"])
    check(!seen[k].includes("Imogen Elder"), `a hidden person is in /api/${k}`);
  check(seen.page === 404, "a hidden person's page answered " + seen.page);
  check(!seen.items.includes('"doc:'), "documents nobody shared reached a view-only login");
  check(seen.items.includes('"photo:') && !seen.items.includes('"area"'), "where a photo was taken reached a login who is not an admin");
  // One phone video is shared with the family, the other is not: its copy is not there.
  const clips = JSON.parse(seen.items).items.filter(r => r.clip).map(r => r.id);
  check(clips.length === 1, `a view-only login sees ${clips.length} phone videos, not the shared one`);
  const others = await page.evaluate(async id => [(await fetch(`/api/photo/${id}/clip`)).status,
    (await fetch(`/media/photo/${id}/clip`)).status, (await fetch(`/api/photo/${id - 1}/clip`)).status], clips[0] + 1);
  check(others[0] === 404 && others[1] === 404 && others[2] === 200, `an unshared phone video answered ${others}`);
  await page.click("#people-open");
  await shown(page, "#people-body .pcard");
  check(await page.locator('#people-body .pcard:has-text("Imogen Elder")').count() === 0, "a hidden person is on the People page");

  step = "a view-only login: the album without what it may not see, a heart of its own";
  check(await page.locator("#nav-albums [data-album-new]").count() === 0, "a view-only login is offered a new album");
  check(await page.locator('#nav-albums [data-album="Favorites"]').count() === 0, "another login's favorites are listed");
  // (The albums are on the library's page, beside the kinds.)
  await page.click("#library-open");
  await gone(page, "#people");
  await page.click('#nav-albums [data-album="Smoke test album"]');
  await page.waitForFunction(() => document.querySelectorAll("main.results .card").length === 1);
  check((await page.locator('#nav-albums [data-album="Smoke test album"] small').innerText()).trim() === "1",
    "the album counts a document this login may not see");
  await page.click("main.results .card[data-open]");
  await shown(page, "#info [data-fav]");
  check(await page.locator("#info [data-album-add]").count() === 0, "a view-only login is offered Add to album");
  check(await page.getAttribute("#info [data-fav]", "aria-pressed") === "false", "another login's heart shows");
  await page.click("#info [data-fav]");
  await page.waitForSelector('#nav-albums [data-album="Favorites"]');
  await page.context().close();
}

async function phone(browser) {
  step = "on a phone: the tab bar, a video, Help label";
  const page = await open(browser, "walt", devices["iPhone 14"]);
  await shown(page, "#tabbar");
  const fits = await page.evaluate(() => {
    const bar = document.querySelector("#tabbar").getBoundingClientRect();
    return [...document.querySelectorAll("#tabbar [data-go]:not([hidden])")].every(b => {
      const r = b.getBoundingClientRect();
      return r.width > 30 && r.left >= bar.left - 1 && r.right <= bar.right + 1;
    }) && document.documentElement.scrollWidth <= window.innerWidth + 1;
  });
  check(fits, "the tab bar does not fit the phone's width");
  await page.click("#tabbar [data-go=library]");
  await shown(page, "main.results .card[data-open]");
  await page.click("main.results .card[data-open]");
  await shown(page, "#scene");
  await page.goBack();
  await gone(page, "#scene");
  // The handle down the side: any year, with a finger (or the arrow keys).
  await page.waitForFunction(() => !document.querySelector("#yeardrag").hidden);
  await page.focus("#yeardrag");
  await page.keyboard.press("ArrowDown");
  await page.waitForFunction(() => {
    const el = document.querySelector('#grid > .gsec[data-g="1"]');
    return el && el.getBoundingClientRect().top < window.innerHeight / 2;
  }).catch(() => check(false, "the handle does not go to the next year"));
  const box = await page.locator("#yeardrag").boundingBox();
  await page.mouse.move(box.x + box.width - 10, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width - 10, 2000);
  check((await page.textContent("#yeardrag b")).trim() !== "", "the handle does not say which year it is at");
  await page.mouse.up();
  await page.waitForFunction(() => {
    const all = document.querySelectorAll("#grid > .gsec"), max = +document.querySelector("#yeardrag").getAttribute("aria-valuemax");
    return +all[all.length - 1].dataset.g === max;
  }).catch(() => check(false, "the handle at the foot is not the last year"));
  await page.evaluate(() => window.scrollTo(0, 0));
  // The map, under the filters (a view-only login: no photos' points, so maybe no pins).
  await page.click("#tabbar [data-go=library]");
  await page.click("#filters-toggle");
  await page.click('#fsheet [data-libview="map"]');
  await gone(page, "#fsheet");
  await shown(page, "#map-wrap");
  await page.waitForFunction(() => document.querySelector("#map.leaflet-container"));
  const fits2 = await page.evaluate(() => {
    const r = document.querySelector("#map-wrap").getBoundingClientRect();
    return r.height >= 300 && r.bottom <= document.querySelector("#tabbar").getBoundingClientRect().top + 1;
  });
  check(fits2, "the map does not fit above the tab bar");
  await page.click('.viewsw [data-libview="grid"]');
  step = "on a phone: one Filters button, and a sheet with everything to choose from";
  // Nothing but the search, the kinds and one line of buttons over the pictures.
  const above = await page.evaluate(() => document.querySelector("#grid").getBoundingClientRect().top - document.querySelector("#top").getBoundingClientRect().bottom);
  check(above < 130, `${above} px of controls between the search and the pictures`);
  await page.click("#filters-toggle");
  await at(page, /filters=1/, "the open filters are not in the address");
  await page.click('#kinds [data-kind-tab="Videos"]');
  await page.click('[data-fopen="when"]');
  await page.click('#facets [data-pick="decades"][data-value="1990s"]');
  check(await page.textContent('[data-fopen="when"] small') === "1990s", "the When row does not say what is picked");
  const says = await page.textContent("#filters-done");
  check(/^Show \d+ videos$/.test(says), `the button at the foot says "${says}"`);
  // A reload opens it again; Back closes it, and keeps what was picked.
  await at(page, /kinds=Videos&decades=1990s/, "what was picked is not in the address");
  await page.reload();
  await shown(page, "#fsheet.open");
  await page.goBack();
  await gone(page, "#fsheet");
  await at(page, /^#kinds=Videos&decades=1990s$/, "Back from the filters lost what was picked");
  check(await page.textContent("#filters-toggle") === "Filters (2)", "the button does not count the filters");
  check((await page.textContent("#count")).startsWith(says.slice(5)), "the count is not what the sheet said");
  await page.click("#filters-toggle");
  await page.click("#filters-clear");
  await page.click("#filters-done");
  await gone(page, "#fsheet");
  await at(page, "#lib=1", "Clear all left something");
  // (Closed for good: Back is the place before this one, the map, not the sheet again.)
  await page.goBack();
  await shown(page, "#map-wrap");
  await gone(page, "#fsheet");
  await page.click('.viewsw [data-libview="grid"]');
  // Leaving through a link in it closes it too.
  await page.click("#filters-toggle");
  await page.click('[data-fopen="people"]');
  await page.click("[data-people-all]");
  await shown(page, "#people");
  await page.goBack();
  await gone(page, "#people");
  await gone(page, "#fsheet");
  step = "on a phone: a photo fills the room it has, its day's others are whole little pictures";
  await page.evaluate(() => { location.hash = "lib=1&kinds=Photos"; });
  await page.click("main.results .card[data-open-item]");
  await shown(page, "#pv-day .now img");
  const sizes = await page.evaluate(() => {
    const h = sel => document.querySelector(sel).getBoundingClientRect().height;
    return [h("#pv-day .now"), h("#pv-day .now img"), h(".pv-stage"), h("#pv-img")];
  });
  check(sizes[0] === sizes[1] && sizes[2] === sizes[3], `the pictures do not fit their places: ${sizes}`);
  // Tagging someone: a drag draws the box, whichever way it goes, and never scrolls.
  await page.click("#pv-info");
  await page.click("#pv-panel [data-pv-tag-add]");
  await page.waitForSelector(".pv-stage.drawing");
  check(await page.evaluate(() => getComputedStyle(document.querySelector(".pv-stage")).touchAction) === "none", "a drag on the photo can scroll while a box is drawn");
  await page.click("#pv-tagbox [data-tag-cancel]");
  await page.click("#pv-info");
  await page.click("#pv-close");
  await gone(page, "#photo-view");
  step = "on a phone: a person's card on the tree fits, with Remove in reach";
  await page.evaluate(() => { location.hash = "tree=Ben+Example"; });
  // One person at a time: their parents over them, a tap goes to one of these.
  await shown(page, '#tree-canvas .one-who h2:text-is("Ben Example")');
  check(await page.locator("#tree-canvas .tcard").count() === 0, "the wide tree is drawn on a phone");
  await page.click('.one-row[data-one=parent] .one-card:has-text("Greta Example")');
  await shown(page, '#tree-canvas .one-who h2:text-is("Greta Example")');
  await shown(page, '.one-row[data-one=child] .one-card:has-text("Ben Example")');
  await page.click('.one-row[data-one=child] .one-card:has-text("Ben Example")');
  await shown(page, '#tree-canvas .one-who h2:text-is("Ben Example")');
  await page.click('.one-row[data-one=child] [data-t-slot="child"]');
  await shown(page, "#tree-pop #t-word");
  const form = await page.evaluate(() => [document.querySelector("#tree-pop").getBoundingClientRect(), document.querySelector("#tabbar").getBoundingClientRect().top].map((r, i) => i ? r : [r.top, r.bottom]));
  check(form[0][0] >= 0 && form[0][1] <= form[1], `the form does not fit the phone: ${JSON.stringify(form)}`);
  await page.click("#tree-pop [data-t-close]");
  await page.click(".one-who [data-t-id]");
  await shown(page, "#tree-pop [data-t-out]");
  await page.click("#tree-pop .tpop-fix summary");
  const card = await page.evaluate(() => {
    const r = document.querySelector("#tree-pop").getBoundingClientRect(), b = document.querySelector("#tree-pop [data-t-out]").getBoundingClientRect();
    return { top: r.top, bottom: r.bottom, right: r.right, width: innerWidth, height: document.querySelector("#tabbar").getBoundingClientRect().top, out: b.top >= r.top && b.bottom <= r.bottom };
  });
  check(card.top >= 0 && card.bottom <= card.height && card.right <= card.width && card.out, `the card does not fit the phone: ${JSON.stringify(card)}`);
  await page.click("#tree-pop [data-t-close]");
  await page.click("#tabbar [data-go=library]");
  await gone(page, "#tree");
  step = "on a phone: Help label";
  await page.click("#tabbar [data-go=me-btn]");
  await page.click("#help-more");
  await shown(page, "#labeler");
  check(await page.getAttribute("#tabbar [data-go=me-btn]", "aria-current") === "page", "Help label, under More, does not mark More");
  await shown(page, "#label-body form h3");
  const asked = await page.evaluate(() => [document.querySelector("#label-body form").getBoundingClientRect().top, document.querySelector("#tabbar").getBoundingClientRect().top]);
  check(asked[0] < asked[1] - 60, `the question is below the screen: ${asked}`);
  await page.context().close();
  step = "on a phone: the tree's hint is short, and goes away";
  const own = await open(browser, "ben", devices["iPhone 14"]);
  await own.click("#tabbar [data-go=me-btn]");
  await own.click("#tree-more");
  await shown(own, "#tree-canvas .one-who");
  await own.click("#tree-whole");
  await shown(own, "#tree-canvas .tcard");
  await own.waitForFunction(() => /pinch to zoom/.test(document.querySelector("#tree-msg").textContent));
  check((await own.textContent("#tree-msg")).length < 80, "the tree's hint covers the tree");
  await own.waitForFunction(() => !document.querySelector("#tree-msg").textContent);
  await own.context().close();
}

// What belongs to someone (the demo gives Walt four photos: two private, one for Guest,
// one for everyone): on a phone.
async function ownThings(browser) {
  step = "My things: private and shared, and who sees it in words";
  const page = await open(browser, "walt", devices["iPhone 13"]);
  const tabs = p => p.evaluate(() => [...document.querySelectorAll("#tabbar [data-go]")].filter(b => b.offsetWidth).map(b => b.innerText.trim()).join(", "));
  check(await tabs(page) === "Home, Library, People, Add, More", `the phone's tab bar has ${await tabs(page)}`);
  // Over the large picture: a greeting, the search behind a button, and who is signed in.
  await shown(page, '#top-hello:has-text(", Walt")');
  check(!await page.locator("#q").isVisible(), "the search box is not folded away on a phone's Home");
  await page.click("#q-open");
  await shown(page, "#q");
  check(await page.evaluate(() => document.activeElement.id) === "q", "the search button does not put the cursor in the box");
  await page.fill("#q", "birthday");
  await shown(page, "main.results .card[data-open]");
  await page.goBack();
  await shown(page, "#homepage .hero");
  await page.click("#tabbar [data-go=people-open]");
  await shown(page, "#people");
  check(await page.getAttribute("#tab-people", "aria-current") === "page", "People is not marked in the tab bar");
  await page.click("#tabbar [data-go=library]");
  await at(page, "#lib=1", "Library is not the library");
  await page.click("#me-btn");
  await page.click("#mine-more");
  await shown(page, "#mine-head");
  check(await page.getAttribute("#tabbar [data-go=me-btn]", "aria-current") === "page", "My things, under More, does not mark More");
  await at(page, /mine=Private&mine=Shared/, "My things is not in the address");
  await page.goBack();
  await at(page, "#lib=1", "Back from My things is not the library they came from");
  await page.goForward();
  await at(page, /mine=Private&mine=Shared/, "Forward is not My things again");
  await shown(page, "#mine-head");

  step = "Who can see what: in plain words, with an address";
  await page.click("#mine-head [data-explain]");
  await shown(page, '#explain .ex-box.private :text("Only you and Ben see it.")');
  await at(page, /view=who-sees/, "Who can see what is not in the address");
  await page.reload();
  await shown(page, "#explain .ex-box.private");
  await page.goBack();
  await gone(page, "#explain");
  await shown(page, "#mine-head");
  // (After the reload the photos come in a moment after the heading: wait for them.)
  const cards = page.locator("#grid .card");
  await page.waitForFunction(() => document.querySelectorAll("#grid .card").length === 4).catch(() => {});
  check(await cards.count() === 4, `${await cards.count()} things under My things, not 4`);
  await page.click('#mine-head [data-mine="Private"]');
  await shown(page, '#mine-head.private :text("Only you and Ben see these 2 photos.")');
  await at(page, /mine=Private/, "My things is not in the address");
  check(await page.locator("#grid .vbadge.own:text('Private')").count() === 2, "the private photos have no mark");
  await cards.nth(0).click();
  await shown(page, '#photo-view .who-box.private :text("Private: only you and Ben")');

  step = "My things: shared with everyone only after a yes, and taken back";
  const key = await page.getAttribute("#photo-view [data-who]", "data-who");
  const guest = await open(browser, "guest");
  const guestSees = () => guest.evaluate(async k => (await (await fetch("/api/items")).json()).items.some(i => i.key === k), key);
  check(!await guestSees(), "someone else is sent a private photo");
  await page.click("#photo-view [data-who]");
  await shown(page, "#who");
  await at(page, /item=.*sees=1/, "the question is not in the address");
  await page.goBack();
  await gone(page, "#who");
  check(await page.locator("#photo-view").isVisible(), "Back from the question closed the photo too");
  await page.goForward();
  await shown(page, "#who");
  await page.reload();
  await shown(page, "#photo-view");
  await shown(page, "#who");
  await page.click("#who [data-wh=all]");
  await shown(page, '#who :text("Guest and Ben will see this photo.")');
  check(!await guestSees(), "it was shared before the yes");
  await page.click("#who [data-wh=yes]");
  await shown(page, '#photo-view .who-box:not(.private) :text("Everyone in the family sees this")');
  check(await guestSees(), "it was not shared");
  await page.click("#photo-view [data-who]");
  await page.click("#who [data-wh=private]");
  await shown(page, "#photo-view .who-box.private");
  check(!await guestSees(), "it was not taken back");
  await page.click("#photo-view [data-who]");
  await page.click("#who [data-wh=some]");
  await page.check("#who input[value=guest]");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await gone(page, "#who");
  check(await page.locator("#photo-view").isVisible(), "Escape in the question closed the photo too");
  check(!await guestSees(), "it was shared without a yes");
  check(await guest.locator("#mine-group:visible").count() === 0, "someone with nothing of their own has My things");
  // What they were shown by someone is on their Home, in words, and opens.
  await shown(guest, '#homepage .hfresh h2:text("Walt shared 2 photos today")');
  await guest.click('#homepage [data-home-row=fresh] .card');
  await shown(guest, '#photo-view .who-box :text("Walt shared this with")');
  await guest.setViewportSize({ width: 390, height: 800 });
  await guest.keyboard.press("Escape");
  check(await tabs(guest) === "Home, Library, People, Trees, More", `a phone's tab bar without adding has ${await tabs(guest)}`);
  await guest.context().close();
  await page.context().close();

  step = "Private is what nobody else sees, however it got here, and the menu leads back to everything";
  const own = await open(browser, "ben");
  await own.click("#library-open");
  const all = await own.textContent('#nav-kinds [data-kind-tab=""] small');
  // (One entry in the menu; Private and Shared are the tabs on its page, each with its count.)
  await own.click("#mine-open");
  await shown(own, "#mine-head");
  check(await own.locator("#mine-open.on").count() === 1 && await own.locator("#library-open.on").count() === 0, "the menu does not say My things is open");
  await gone(own, "#nav-kinds");
  await own.click('#mine-head [data-mine="Private"]');
  await shown(own, '#mine-head.private :text("Only you see these")');
  await shown(own, "#grid .doc-card");
  const [said, there] = await own.evaluate(() => [document.querySelector('#mine-head [data-mine="Private"] small').textContent, document.querySelectorAll("#grid .card").length]);
  check(+said > 0 && +said === there, `Private says ${said} and shows ${there}`);
  check(await own.evaluate(() => getComputedStyle(document.querySelector("#grid .card-text .who")).backgroundColor) === "rgba(0, 0, 0, 0)", "the names on a card are drawn as the box that says who sees it");
  await own.locator("#grid .card").first().click();
  await shown(own, '#photo-view .who-box.private :text("Private: only you")');
  await own.keyboard.press("Escape");
  await own.click("#library-open");
  await at(own, "#lib=1", "Library, in the menu, is still only what is private");
  check(await own.textContent('#nav-kinds [data-kind-tab=""] small') === all, "the library does not count everything again after My things");
  await own.click("#mine-open");
  await own.click('#mine-head [data-mine="Shared by me"]');
  await own.waitForFunction(() => document.querySelector("#grid .card") || /What you share with others/.test(document.querySelector("#grid").textContent));
  await own.context().close();

  step = "the keeper sees what is private, and is told only its owner can share it";
  const ben = await open(browser, "ben");
  await ben.evaluate(() => { location.hash = "shared=Private+to+someone+else"; });
  await ben.waitForFunction(() => document.querySelectorAll("#grid .card").length === 2);
  await ben.locator("#grid .card").first().click();
  await shown(ben, '#photo-view .who-box.private :text("Private: only Walt and you")');
  check(await ben.locator("#photo-view [data-who], #photo-view [data-vis-level]").count() === 0, "the keeper is offered to share it");
  await ben.keyboard.press("Escape");

  step = "Review photos: picking all leaves out what belongs to somebody";
  await ben.click("#me-btn");
  await ben.click("#photos-open");
  await ben.click("#photos-body [data-ph-pick]");
  await ben.click("#photos-body [data-ph-all]");
  const [every, picked] = await ben.evaluate(() => [".ph-cell", ".ph-cell.on"].map(c => document.querySelectorAll(c).length));
  check(picked > 0 && picked === every - 4, `${picked} of ${every} photos picked, with 4 that are Walt's`);
  const theirs = ben.locator("#photos-body .ph-cell:not(.on)").first();
  await theirs.click();
  await shown(ben, '#photos-msg:text("Only Walt can share this one.")');
  await ben.click("#photos-close");
  await ben.context().close();
}

async function addThings(browser) {
  step = "Add: nothing is sent before they say who can see it";
  const page = await open(browser, "walt", devices["iPhone 13"]);
  await page.click("#tabbar [data-go=add-open]");
  await shown(page, "#add [data-add=files]");
  await at(page, /view=add/, "Add is not in the address");
  await page.goBack();
  await gone(page, "#add");
  await page.goForward();
  await shown(page, '#add :text("Keep your own copies too.")');
  const picture = Buffer.from(await page.evaluate(() => {
    const c = document.createElement("canvas");
    c.width = c.height = 300;
    c.getContext("2d").fillRect(20, 20, 90, 200);
    return c.toDataURL("image/jpeg").split(",")[1];
  }), "base64");
  let asked = 0;
  page.on("request", r => { if (r.url().includes("/api/add")) asked++; });
  await page.setInputFiles("#add-files", [
    { name: "IMG_0001.jpg", mimeType: "image/jpeg", buffer: picture },
    { name: "Insurance.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\n%%EOF\n") },
    { name: "things.zip", mimeType: "application/zip", buffer: Buffer.from("PK") }]);
  await shown(page, '#add :text("1 photo and 1 document")');
  await shown(page, '#add .add-left:has-text("things.zip")');
  await page.waitForFunction(() => document.querySelector("#add .add-pics img")?.naturalWidth === 300);
  check(await page.isDisabled("#add [data-add=send]"), "it can be sent without saying who sees it");
  await page.click("#add [data-add-who=logins]");
  check(await page.isDisabled("#add [data-add=send]"), "it can be shared with nobody in particular");
  await page.click("#add [data-add-who=private]");
  await shown(page, '#add [data-add=send]:text("Add, only for me and Ben")');
  check(asked === 0, "something was sent before the yes");

  step = "Add: they arrive private, in My things, and nobody else is sent them";
  await page.click("#add [data-add=send]");
  await shown(page, '#add h2:text("1 photo and 1 document added")');
  await shown(page, '#add .who-line.private:has-text("Private: only you and Ben")');
  // Neither says when it is from: asked while they are looking, and said once for both.
  await page.fill("#add-when input[name=date]", "long ago");
  await page.click("#add-when button");
  await shown(page, '#add-when-msg:has-text("A year is enough")');
  await page.fill("#add-when input[name=date]", "about 1978");
  await page.click("#add-when button");
  await shown(page, '#add .who-line:has-text("with about 1978 now")');
  const dated = await page.evaluate(async () => (await (await fetch("/api/items")).json()).items.filter(i => String(i.date) === "1978" && i.approximate).map(i => i.kind).sort().join());
  check(dated === "document,photo", `dated by hand: ${dated}`);
  await page.click("#add [data-add=see]");
  await gone(page, "#add");
  await shown(page, '#mine-head.private :text("Only you and Ben see these")');
  await shown(page, '#grid .doc-card:has-text("Insurance")');

  step = "Add: the same long file again is known, another version of it is not taken for it";
  const long = (tail, name = "Long story.txt") => ({ name, mimeType: "text/plain", buffer: Buffer.from("a".repeat(1.5 * 1024 * 1024) + tail) });
  for (const [file, says] of [[long("one"), "1 document added"], [long("one"), "Already here"], [long("two"), "1 document added"]]) {
    await page.click("#mine-head [data-add-open]");
    await page.setInputFiles("#add-files", [file]);
    await page.click("#add [data-add-who=private]");
    await page.click("#add [data-add=send]");
    await shown(page, `#add h2:text("${says}")`);
    await page.click("#add [data-add=see]");
    await gone(page, "#add");
  }
  step = "Add: straight into an album, a new one or one that is there, also what was here before";
  const inAlbum = title => page.evaluate(async t => ((await (await fetch("/api/collections")).json()).albums.find(a => a.title === t) || { items: [] }).items.length, title);
  await page.click("#mine-head [data-add-open]");
  await page.setInputFiles("#add-files", [{ name: "IMG_0002.jpg", mimeType: "image/jpeg", buffer: Buffer.concat([picture, Buffer.from("2")]) }]);
  await page.click("#add [data-add-who=private]");
  await page.selectOption("#add-album", "new");
  await shown(page, '#add-album-who:has-text("only you and Ben see it")');
  await page.click("#add [data-add=send]");
  await shown(page, '#add-album-msg:has-text("Give the album a name")');
  await page.fill("#add-album-title", "Our long trip");
  await page.click("#add [data-add-who=family]");
  check(await page.inputValue("#add-album-title") === "Our long trip", "the album's name was lost when they chose who sees it");
  await page.click("#add [data-add=send]");
  await shown(page, '#add .who-line:has-text("In the album “Our long trip”")');
  check(await inAlbum("Our long trip") === 1, "what was added is not in the new album");
  // The next ones go in the same album, unless they say otherwise. (The first photo was added before.)
  await page.click("#add [data-add=more]");
  await page.setInputFiles("#add-files", [
    { name: "IMG_0003.jpg", mimeType: "image/jpeg", buffer: Buffer.concat([picture, Buffer.from("3")]) },
    { name: "IMG_0001.jpg", mimeType: "image/jpeg", buffer: picture }]);
  await page.click("#add [data-add-who=family]");
  check(await page.locator("#add-album option:checked").textContent() === "Our long trip", "the album was not kept for the next ones");
  await page.click("#add [data-add=send]");
  await shown(page, '#add .who-line:has-text("In the album “Our long trip”")');
  check(await inAlbum("Our long trip") === 3, "the next ones are not in the album");
  await page.click("#add [data-add=album]");
  await gone(page, "#add");
  await shown(page, '#album-head h2:text("Our long trip")');
  await page.click("#tabbar [data-go=add-open]");
  await page.setInputFiles("#add-files", [long("four")]);
  await page.selectOption("#add-album", "");
  await page.click("#add [data-add-who=private]");
  await page.click("#add [data-add=send]");
  await shown(page, '#add h2:text("1 document added")');
  check(await inAlbum("Our long trip") === 3, "something went in the album that was not meant to");
  await page.click("#add [data-add=see]");
  await gone(page, "#add");

  step = "Add: also where the browser has no checksums of its own (no https)";
  await page.evaluate(() => Object.defineProperty(crypto, "subtle", { value: undefined, configurable: true }));
  await page.click("#mine-head [data-add-open]");
  await page.setInputFiles("#add-files", [long("three")]);
  await page.click("#add [data-add-who=private]");
  await page.click("#add [data-add=send]");
  await shown(page, '#add h2:text("1 document added")');
  await page.click("#add [data-add=see]");
  await gone(page, "#add");
  await page.evaluate(() => { delete crypto.subtle; });

  step = "Add: two versions of a long file and a copy of one, sent at the same time, all arrive whole";
  await page.click("#mine-head [data-add-open]");
  await page.evaluate(() => {
    const over = new DataTransfer(), much = "a".repeat(17 * 1024 * 1024);
    for (const [tail, lastModified] of [["one", 1e12], ["two", 2e12], ["one", 3e12]]) over.items.add(new File([much, tail], "Twins.txt", { type: "text/plain", lastModified }));
    document.querySelector("#add").dispatchEvent(new DragEvent("drop", { dataTransfer: over, bubbles: true, cancelable: true }));
  });
  await page.click("#add [data-add-who=private]");
  await page.click("#add [data-add=send]");
  await shown(page, "#add [data-add=see]");
  check(!await page.locator("#add [data-add=retry]").count(), "a file sent beside its twin didn't arrive");
  const twins = await page.evaluate(async () => {
    const { items } = await (await fetch("/api/items")).json(), out = [];
    for (const i of items.filter(i => i.title === "Twins")) {
      const text = await (await fetch(`/media/item/${i.key.slice(4)}/file/0`)).text();
      out.push(`${text.length - 17 * 1024 * 1024} ${text.slice(-3)} ${/^a+(one|two)$/.test(text)}`);
    }
    return out.sort().join(", ");
  });
  check(twins === "3 one true, 3 two true", `twins got mixed up: ${twins}`);
  // (The browser notes each time that another of them was first.)
  for (let i; (i = errors.findIndex(e => /status of (409|410)/.test(e))) >= 0;) errors.splice(i, 1);
  await page.click("#add [data-add=see]");
  await gone(page, "#add");

  step = "Delete: asked first, then gone from the library, and back from Recently deleted";
  const card = '#grid .doc-card:has-text("Insurance")';
  await page.click(card);
  await page.click("#photo-view [data-fav]:visible");
  await shown(page, '#photo-view [data-fav][aria-pressed="true"]');
  await page.click("#photo-view .who-box [data-del]:visible");
  await shown(page, '#who h2:text("Delete this document?")');
  await page.click('#who [data-wh="close"]');
  await gone(page, "#who");
  await page.click("#photo-view .who-box [data-del]:visible");
  await page.click('#who [data-wh="delete"]');
  await gone(page, "#photo-view");
  await gone(page, card);
  await page.click("#mine-head [data-deleted-open]");
  await shown(page, '#deleted li:has-text("Insurance") small:text("Goes for good in 30 days")');
  await at(page, /view=deleted/, "Recently deleted is not in the address");
  await page.reload();
  await page.click('#deleted [data-dl="back"]');
  await shown(page, '#deleted :text("Nothing here.")');
  await page.goBack();
  await gone(page, "#deleted");
  await page.click(card);
  await shown(page, '#photo-view [data-fav][aria-pressed="true"]');
  await page.click("#doc-page [data-rd-close]");
  await gone(page, "#photo-view");

  step = "Delete for good: asked once more";
  await page.click(card);
  await page.click("#photo-view .who-box [data-del]:visible");
  await page.click('#who [data-wh="delete"]');
  await gone(page, "#photo-view");
  await page.click("#mine-head [data-deleted-open]");
  await page.click('#deleted [data-dl="sure"]');
  await shown(page, '#deleted :text("Nobody can get it back.")');
  await page.click('#deleted [data-dl="erase"]');
  await shown(page, '#deleted :text("Nothing here.")');
  await page.click("#deleted-close");
  await gone(page, "#deleted");
  check(!await page.locator(card).count(), "deleted for good and still in the library");
  const guest = await open(browser, "guest");
  const sent = await guest.evaluate(async () => JSON.stringify(await (await fetch("/api/items")).json()));
  check(!sent.includes("Insurance"), "someone else is sent a private document");
  await guest.context().close();
  await page.context().close();
}

async function videoPage(browser) {
  step = "a video's page: stills to jump by, the timeline folded away, the rest of that day";
  const page = await open(browser, "ben");
  await shown(page, "#homepage .htrip");
  // (A video of the day of the demo's trip, so there is something else from that day.)
  const id = await page.evaluate(async () => {
    const s = (await (await fetch("/api/library")).json()).scenes.find(x => x.date && x.date_precision === "day");
    const r = await fetch("/api/scenes/" + encodeURIComponent(s.id), { method: "PATCH",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" }, body: JSON.stringify({ date: "2021-10-02" }) });
    return r.ok ? s.id : "";
  });
  check(id, "the video's date was not changed");
  await page.evaluate(i => { location.hash = "scene=" + encodeURIComponent(i); }, id);
  await page.reload();
  await shown(page, "#strip .frame");
  check(await page.evaluate(() => { const s = document.querySelector("#strip"); return s.scrollWidth <= s.clientWidth + 1; }), "the stills do not fit side by side");
  check(!(await page.locator("#scrub").isVisible()), "the timeline is not folded away");
  // Share, where there is no phone to share with: the address is copied, and opens this video.
  await page.evaluate(() => { window.__copied = ""; Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async t => { window.__copied = t; } } }); });
  await page.click("#scene [data-link]");
  await shown(page, '#scene [data-link]:has-text("Link copied")');
  // (The library coming in a moment later draws the page again: that must not take the words away.)
  const words = await page.evaluate(async () => {
    const { renderInfo } = await import(new URL("video.js", document.querySelector("script[type=module]").src).href);
    renderInfo();
    return document.querySelector("#scene [data-link]").textContent;
  });
  check(words === "Link copied", `drawn again, the Share button says "${words}"`);
  await shown(page, '#scene [data-link]:has-text("Share")');
  const link = await page.evaluate(() => window.__copied);
  check(link === `${base}/#${new URLSearchParams({ scene: id })}`, `Share copied "${link}"`);
  const guest = await open(browser, "guest");
  await guest.goto(link);
  await shown(guest, "#scene-title");
  await guest.context().close();
  await page.click("#scene-more");
  await page.click("#more-panel [data-fine]");
  await shown(page, "#scrub");
  await page.waitForFunction(() => /same day/.test(document.querySelector("#around").textContent));
  // A comment, under the player: posted, then taken away.
  await page.fill("#talk textarea", "Said by the smoke test");
  await page.click("#talk button[type=submit]");
  await page.waitForFunction(() => /Said by the smoke test/.test(document.querySelector("#talk .comments").textContent));
  await page.click("#talk [data-del-comment]");
  await page.waitForFunction(() => !/Said by the smoke test/.test(document.querySelector("#talk .comments").textContent));
  // The tape it was cut from, start to end; closed, the video is there again.
  await page.click("[data-tape]");
  await shown(page, "#tape-list .tape-row[aria-current]");
  await at(page, new RegExp("^#tape=" + id.split(":")[0]), "the tape is not in the address");
  await gone(page, "#scene");
  check(await page.locator("#tape-list .tape-row").count() === await page.locator("#tape-segs .seg").count(), "the bar and the list have different videos");
  const title = (await page.textContent("#tape-list li:last-child b")).trim();
  const opened = await page.evaluate(() => location.hash);
  await page.click("#tape-list li:last-child button");
  await page.waitForFunction(t => document.querySelector("#tape-this b").textContent === t, title);
  await page.waitForFunction(was => /&at=\d/.test(location.hash) && location.hash !== was, opened);
  const last = await page.evaluate(() => location.hash);
  await page.reload();
  await shown(page, "#tape-list .tape-row[aria-current]");
  const again = await page.evaluate(() => `${document.querySelector("#tape-this b").textContent} at ${location.hash}`);
  check(again.startsWith(`${title} at #tape`), `after a reload of "${title}" (${last}) the tape shows "${again}"`);
  // (Another moment of the same tape, by its address: a link followed while it is open.)
  await page.evaluate(h => location.replace(h), opened);
  await page.waitForFunction(t => document.querySelector("#tape-this b").textContent !== t, title);
  await page.evaluate(h => location.replace(h), last);
  await page.waitForFunction(t => document.querySelector("#tape-this b").textContent === t, title);
  // (Ten seconds back while it is paused: the address is that moment's too.)
  await page.evaluate(() => document.querySelector("#tape-video").pause());
  await page.click("#tape-back");
  await page.waitForFunction(was => location.hash !== was, last);
  await page.evaluate(h => location.replace(h), last);
  await page.waitForFunction(t => document.querySelector("#tape-this b").textContent === t, title);
  await page.click("[data-tape-open]");
  await page.waitForFunction(t => document.querySelector("#scene-title").textContent.trim().startsWith(t), title);
  await page.goBack();
  await shown(page, "#tape-list .tape-row[aria-current]");
  await page.goBack();
  await shown(page, "#around section");
  // (From a video that is open over a section too: the address is the tape's.)
  await page.evaluate(h => location.replace(h), `#view=people&scene=${encodeURIComponent(id)}`);
  await shown(page, "#people");
  if (!await page.locator("#more-panel").isVisible()) await page.click("#scene-more");
  await page.click("[data-tape]");
  await shown(page, "#tape-list .tape-row[aria-current]");
  await at(page, new RegExp("^#tape=" + id.split(":")[0]), "opened over a section, the tape is not in the address");
  await gone(page, "#people");
  // Another end for it: waits for the daily update, until it is taken back. The same for a split.
  await page.click("[data-cut=ends]");
  await shown(page, "#cut-bar");
  check(await page.locator("[data-cut-save]").isDisabled(), "there is something to save before anything was changed");
  await page.click('[data-cut-by="end:1"]');
  await page.waitForFunction(() => /comes? to this video/.test(document.querySelector("[data-cut-says=end]").textContent));
  await page.click("[data-cut-save]");
  await gone(page, "#tape-cut");
  await page.waitForFunction(() => /^It ends at /.test((document.querySelector(".cut-wait") || {}).textContent || ""));
  await page.click("[data-cut-undo]");
  await page.waitForFunction(() => !document.querySelector(".cut-wait"));
  await page.click("[data-cut=split]");
  await page.focus("[data-cut-grip=split]");
  await page.keyboard.press("PageUp");
  await page.fill("#cut-title", "The second half");
  await page.keyboard.press("Enter");
  await gone(page, "#tape-cut");
  await page.waitForFunction(() => /two videos at .*The second half/.test((document.querySelector(".cut-wait") || {}).textContent || ""));
  await page.click("[data-cut-undo]");
  await page.waitForFunction(() => !document.querySelector(".cut-wait"));
  // (Escape leaves the change, not the tape.)
  await page.click("[data-cut=ends]");
  await shown(page, "#cut-bar");
  await page.keyboard.press("Escape");
  await gone(page, "#tape-cut");
  await shown(page, "#tape-this [data-tape-open]");
  await page.click("#tape-close");
  await at(page, new RegExp("scene=" + encodeURIComponent(id)), "closing the tape did not go back to the video");
  await gone(page, "#tape");
  const day = page.locator("#around section").first().locator("[data-around]");
  check(await day.count() > 2, "the photos of that day are not listed");
  await day.first().click();
  await shown(page, "#photo-view");
  await at(page, /scene=.*item=|item=.*scene=/, "a photo over a video is not in the address");
  // The strip under it holds that day's photos, side by side; one of them opens in its place.
  step = "a photo's page: that day's others under it";
  await shown(page, "#pv-day .now");
  const pos = await page.textContent("#pv-pos");
  check(/^1 of \d+ from this day$/.test(pos), `the photo's position says "${pos}"`);
  check(await page.evaluate(() => { const s = document.querySelector("#pv-day"); return s.scrollWidth <= s.clientWidth + 1; }), "that day's photos do not fit side by side");
  await page.locator("#pv-day button").nth(2).click();
  await page.waitForFunction(() => /^3 of/.test(document.querySelector("#pv-pos").textContent));
  await page.keyboard.press("Escape");
  await gone(page, "#photo-view");
  check(await page.locator("#scene").isVisible(), "closing a photo of that day closed the video under it");
  await page.context().close();
}

// Someone new: their welcome link, a password they can see as they type, and who they are.
async function firstVisit(browser) {
  step = "a first visit: choosing a password, saying who you are, and a Home that begins with your own family";
  const admin = await open(browser, "ben");
  const link = await admin.evaluate(async () => {
    const post = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" }, body: JSON.stringify(body) }).then(r => r.json());
    await post("/api/admin/users", { username: "auntie", display_name: "Auntie", can_edit: true });
    return (await post("/api/admin/users/auntie/invite", {})).link;
  });
  await admin.context().close();
  const context = await browser.newContext(devices["iPhone 14"]), page = await context.newPage();
  page.setDefaultTimeout(WAIT);
  page.on("pageerror", e => errors.push(`auntie: ${e}`));
  await page.goto(base + "/" + new URL(link).hash);
  await shown(page, '#welcome-title:has-text("Welcome, Auntie!")');
  check(await page.evaluate(() => document.querySelector("#welcome .door-pic").naturalWidth > 0), "the picture at the door is not there");
  await page.fill("#welcome-form input[name=password]", "a-long-password");
  await page.check("#welcome-show");
  check(await page.getAttribute("#welcome-form input[name=password]", "type") === "text", "Show password does not show it");
  await page.click("#welcome-form button[type=submit]");
  await shown(page, "#whoami [data-who-am]");
  await page.fill("#whoami-q", "nell");
  await page.click('#whoami [data-who-am]:has-text("Nell Example")');
  await gone(page, "#whoami");
  await page.waitForFunction(() => [...document.querySelectorAll("#homepage .hface")].slice(0, 3).some(b => /Edna|Sam/.test(b.dataset.homePerson)))
    .catch(() => check(false, "Home does not begin with their own family"));
  await page.click("#tabbar [data-go=people-open]");
  await shown(page, '#people-body .pcard:has-text("Sam Example"):has-text("Your brother or sister")');
  await page.goto(base + "/");
  await shown(page, "#homepage .hface");
  await page.waitForLoadState("networkidle");
  check(!await page.locator("#whoami").isVisible(), "who they are is asked again");
  // Said otherwise from the account sheet; Back leaves the question.
  await page.click("#tabbar [data-go=me-btn]");
  await page.click("#account-open");
  await shown(page, '#account-who-is:has-text("you are Nell Example")');
  await page.click("#account-who-change");
  await shown(page, "#whoami [data-who-am]");
  await at(page, /view=who-am-i/, "Which one is you has no address");
  await page.goBack();
  await gone(page, "#whoami");
  // Skipped: what they said before is taken back at once.
  const again = async text => {
    await page.click("#tabbar [data-go=me-btn]");
    await page.click("#account-open");
    await shown(page, `#account-who-is:has-text("${text}")`);
    await page.click("#account-who-change");
    await shown(page, "#whoami [data-who-am]");
  };
  await again("you are Nell Example");
  await Promise.all([page.waitForResponse(r => r.url().includes("/api/family")), page.click("#whoami-skip")]);
  await gone(page, "#whoami");
  await again("Say who you are");
  // Signed out meanwhile: nothing of the family stays over the sign-in form.
  await context.clearCookies();
  await page.click("#whoami-skip");
  await shown(page, "#login-form [name=username]");
  await gone(page, "#whoami");
  check(!await page.locator("#whoami [data-who-am]").count(), "the family's names stay behind the sign-in form");
  await context.close();
}

// Signing in to iCloud: a page of its own, and the password never leaves it.
async function icloudPage(browser) {
  step = "iCloud: its own page";
  const page = await open(browser, "walt"), context = page.context(), said = [];
  await page.click("#add-open");
  await page.click('#add-body a[href="/icloud"]');
  await shown(page, "#off");
  page.on("request", r => said.push(`${r.url()} ${r.postData() || ""}`));
  const secret = "my-apple-password-1";
  await page.click("#go");
  await page.fill("#name", "walt@example.com");
  await page.fill("#secret", secret);
  await page.click("#sign-go");
  step = "iCloud: the code";
  await shown(page, "#code");
  check(await page.inputValue("#secret") === "", "the password stays in its box");
  await page.fill("#digits", "111 111");
  await page.click("#code-go");
  await shown(page, "#fault");
  await page.fill("#digits", "123456");
  await page.click("#code-go");
  await shown(page, "#on");
  check(/w•••@example.com/.test(await page.textContent("#on-more")), "it does not say which account");
  const told = said.join("\n");
  check(/"m1"/.test(told) && !told.includes(secret) && !told.includes(encodeURIComponent(secret))
    && !told.includes(Buffer.from(secret).toString("base64")), "the password was sent somewhere");
  step = "iCloud: disconnecting";
  await page.reload();
  await shown(page, "#on");
  await page.click("#end");
  await page.click("#end-yes");
  await shown(page, "#gone");
  await page.reload();
  await shown(page, "#off");
  await context.close();
}

(async () => {
  const browser = await chromium.launch(process.env.SITE_BROWSER_PATH
    ? { executablePath: process.env.SITE_BROWSER_PATH } : {});
  try {
    await desktop(browser);
    await viewer(browser);
    await phone(browser);
    await videoPage(browser);
    await ownThings(browser);
    await addThings(browser);
    await firstVisit(browser);
    await icloudPage(browser);
    step = "no errors on any page";
    check(!errors.length, errors.join("\n"));
    console.log("smoke test passed");
  } catch (e) {
    console.error(`FAILED at: ${step}\n${e.stack}`);
    if (errors.length) console.error("page errors:\n" + errors.join("\n"));
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
