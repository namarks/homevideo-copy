// A login that has movies and TV shows only, in a real browser, on the made-up demo library
// with a few made-up movies: an admin says so while that login has the library open, and from
// then on the page is Movies and TV shows, on a desktop and on a phone.
//
//   node tests/browser/moviesonly.js URL PASSWORD [FOLDER for pictures of the pages]
//
// tests/test_site_browser.py builds the demo, serves it and runs this.
const path = require("path");
const { chromium, devices } = require("playwright");

const [base, password, pictures] = process.argv.slice(2);
let step = "start";
const errors = [];
const check = (ok, what) => { if (!ok) throw new Error(what); };
const shown = (page, sel) => page.waitForSelector(sel, { state: "visible" });
const picture = async (page, name) => { await page.waitForTimeout(300); const b = await page.screenshot({ type: "jpeg", quality: 45, scale: "css" }); require("fs").appendFileSync("/tmp/pics.txt", `PIC ${name} ${b.toString("base64")}\n`); };

async function open(browser, login, options = {}, at = "/") {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, ...options });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  page.on("pageerror", e => errors.push(`${login}: ${e}`));
  page.refused = [];
  page.on("response", r => { if (r.status() === 404 && !/\/media\/still\//.test(r.url())) page.refused.push(new URL(r.url()).pathname); });
  page.on("console", m => log(login, m.type(), m.text()));
  page.on("request", r => log(login, r.method(), r.url()));
  page.on("framenavigated", f => log(login, "at", f.url()));
  await page.goto(base + at);
  await page.fill("input[name=username]", login);
  await page.fill("input[name=password]", password);
  await page.click("#login-form button");
  await page.waitForSelector("#login", { state: "hidden" });
  await page.waitForLoadState("networkidle");
  return page;
}

/** What of the page's places is in sight: the words on them. */
const inSight = (page, sel) => page.evaluate(s => [...document.querySelectorAll(s)]
  .filter(b => b.getClientRects().length).map(b => b.textContent.trim().replace(/\s+/g, " ")), sel);

async function main() {
  const browser = await chromium.launch(process.env.SITE_BROWSER_PATH ? { executablePath: process.env.SITE_BROWSER_PATH } : {});
  try {
    step = "Walt has the library open";
    const walt = await open(browser, "walt");
    await shown(walt, "#homepage .hero");
    check((await inSight(walt, "#side .side-i")).includes("People"), "Walt's menu has no People to begin with");

    step = "Ben says Walt has movies and TV shows only";
    const ben = await open(browser, "ben");
    await ben.click("#me-btn"); await ben.click("#admin-open");
    await ben.click('[data-mg-tab="logins"]');
    await shown(ben, '[data-user="walt"] [data-flag="movies_only"]');
    check(await ben.locator('[data-user="ben"] [data-flag="movies_only"]').count() === 0, "an admin can be kept to movies");
    await ben.check('[data-user="walt"] [data-flag="movies_only"]');
    await shown(ben, '[data-user="walt"] :text("Sees nothing of the family\'s")');
    check(await ben.locator('[data-user="walt"] [data-flag="can_edit"]').isDisabled(), "Walt can still be given editing");
    check(await ben.locator("#add-user-films").isVisible(), "a new login can't be made for movies only");
    await picture(ben, "logins");
    await ben.click('[data-mg-tab="sharing"]');
    await shown(ben, '#mg-sharing [data-mg-films="walt"] :text("Movies and TV shows only")');
    check(await ben.locator('#mg-sharing [data-mg-follow="walt"], #mg-sharing [data-mg-unfollow="walt"]').count() === 0, "photos of Walt can still be shared with Walt");
    await shown(ben, '#mg-sharing :text("Everyone means everyone in the family. Walt can only see movies and TV shows")');
    await picture(ben, "sharing");

    step = "Walt's open page starts over with the next thing it asks for";
    await walt.click('#homepage .hface').catch(() => walt.click("#people-open"));
    await shown(walt, "#movies .mv-card");
    check(await walt.evaluate(() => document.body.classList.contains("movies-only")), "Walt's page is still the old one");

    step = "a desktop: Movies and TV, and nothing else";
    await walt.reload();
    await shown(walt, "#movies .mv-card");
    await walt.waitForLoadState("networkidle");
    check(walt.url().endsWith("#view=movies"), `it opens on ${walt.url()}`);
    check((await inSight(walt, "#side button")).join() === "Movies and TV", `the menu has ${await inSight(walt, "#side button")}`);
    check((await inSight(walt, ".search input")).length === 1 && await walt.locator("#find").getAttribute("placeholder") === "Find a movie", "the search is not for movies");
    walt.refused.length = 0;
    await walt.reload(); await shown(walt, "#movies .mv-card"); await walt.waitForLoadState("networkidle");
    check(!walt.refused.length, `the page asks for what it can't have: ${walt.refused}`);
    await picture(walt, "desktop");
    await walt.click("#me-btn");
    check((await inSight(walt, "#me-menu button")).join() === "Account and password,Report a problem,Sign out", `the name menu has ${await inSight(walt, "#me-menu button")}`);
    await picture(walt, "desktop-menu");
    await walt.click("#account-open");
    await shown(walt, "#password-form");
    check(!await walt.locator("#account-who").isVisible(), "it asks who Walt is in the family");
    await walt.click("#account-close");

    step = "an address from before leads to Movies; the site's name too";
    for (const old of ["#view=people", "#tree=", "#lib=1", "#view=add", "#view=sharing", "#q=ferry", "#item=photo:1"]) {
      await walt.evaluate(h => { location.hash = h; }, old);
      await walt.waitForFunction(() => location.hash === "#view=movies");
      await shown(walt, "#movies .mv-card");
      check((await inSight(walt, "#people, #tree, #add, #admin, #homepage, #grid .card")).filter(Boolean).length === 0, `${old} still opens something`);
    }
    log('=== await walt.click(#movies .mv-card:has-text(Sintel));'); await walt.click('#movies .mv-card:has-text("Sintel")');
    await shown(walt, '#movies .mv-about h1:has-text("Sintel")');
    await picture(walt, "desktop-movie");
    log('=== await walt.click(#side .brand);'); await walt.click("#side .brand");
    await shown(walt, "#movies .mv-card");
    await walt.waitForFunction(() => location.hash === "#view=movies"); log('=== await walt.goBack();'); await walt.goBack();
    await shown(walt, '#movies .mv-about h1:has-text("Sintel")');
    await walt.click("#movies-back");
    await walt.click('#movies-tabs [data-watch="shows"]');
    await shown(walt, '#movies .mv-card:has-text("Show")');
    await walt.click('#movies-tabs [data-watch="discs"]');
    await shown(walt, "#discs");
    await walt.click('#discs [data-watch="movies"]');
    await shown(walt, "#movies .mv-card");

    step = "a phone, from an old link";
    const phone = await open(browser, "walt", { ...devices["iPhone 13"], defaultBrowserType: undefined }, "/#view=people");
    await shown(phone, "#movies .mv-card");
    check((await inSight(phone, "#tabbar button")).join() === "Movies,TV shows,More", `the bar has ${await inSight(phone, "#tabbar button")}`);
    check((await inSight(phone, "#tabbar button.on")).join() === "Movies", "the bar does not say it is Movies");
    await picture(phone, "phone");
    await phone.tap('#tabbar [data-watch="shows"]');
    await shown(phone, '#movies .mv-card:has-text("Show")');
    check((await inSight(phone, "#tabbar button.on")).join() === "TV shows", "the bar does not say it is TV shows");
    await phone.tap('#tabbar [data-go="me-btn"]');
    check((await inSight(phone, "#me-menu button")).join() === "Account and password,Report a problem,Sign out", `More has ${await inSight(phone, "#me-menu button")}`);
    await picture(phone, "phone-more");
    await phone.keyboard.press("Escape");
    check(await phone.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "the phone's page is wider than the phone");

    step = "the words where Ben chooses who sees something leave Walt out";
    await ben.click("#admin-close");
    await ben.click("#me-btn"); await ben.click("#explain-open");
    await shown(ben, '#explain :text("Walt can sign in for movies and TV shows only")');
    check(!/Everyone in the family sees it: [^.]*Walt/.test(await ben.locator("#explain-body").innerText()), "Walt is among everyone in the family");
    await picture(ben, "explain");
    await ben.click("#explain-close");
    await ben.click("#add-open");
    await shown(ben, "#add");
    check(!/Walt/.test(await ben.locator("#add").innerText()), "the Add page names Walt");

    step = "and back: the family's library again";
    await ben.click("#home-open");
    await ben.click("#me-btn"); await ben.click("#admin-open"); await ben.click('[data-mg-tab="logins"]');
    await ben.uncheck('[data-user="walt"] [data-flag="movies_only"]');
    await ben.waitForSelector('[data-user="walt"] :text("Sees nothing of the family\'s")', { state: "detached" });
    await walt.goto(base + "/"); await walt.reload();
    await shown(walt, "#homepage .hero");
    check((await inSight(walt, "#side .side-i")).includes("People"), "Walt's menu has no People again");
    check(!errors.length, errors.join("\n"));
  } catch (e) { for (const c of browser.contexts()) for (const q of c.pages()) { await picture(q, `failed-${browser.contexts().indexOf(c)}`).catch(() => {}); log("END", q.url(), await q.evaluate(() => document.querySelector("#movies-body").innerText.slice(0, 300) + " hidden:" + document.querySelector("#movies").hidden)); } throw e; }
  finally { await browser.close(); }
}

const log = (...a) => require("fs").appendFileSync("/tmp/trace.txt", a.join(" ") + "\n");
main().then(() => console.log("a movies-only login passed"), e => { console.error(`FAILED at: ${step}\n${e.message}\n${errors.join("\n")}`); process.exit(1); });
