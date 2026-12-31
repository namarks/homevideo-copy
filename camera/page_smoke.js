// Walks through the page in a real browser, with the pretend camera and site of the tests:
//   npm install --no-save playwright && npx playwright install chromium
//   node camera/page_smoke.js [folder for pictures]
const { spawn } = require("node:child_process");
const fs = require("node:fs"), os = require("node:os"), path = require("node:path"), assert = require("node:assert");
const { chromium } = require("playwright");

const pictures = process.argv[2] || fs.mkdtempSync(path.join(os.tmpdir(), "from-camera-"));
const about = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "from-camera-")), "about");
const PAGE = "http://127.0.0.1:48731/";
const until = async (what, test) => {
  for (let n = 0; n < 240; n++) { try { if (await test()) return; } catch (e) { /* not yet */ } await new Promise(r => setTimeout(r, 250)); }
  throw new Error(`never: ${what}`);
};

(async () => {
  fs.mkdirSync(pictures, { recursive: true });
  const go = spawn("go", ["test", "-count=1", "-run", "TestShow", "-timeout", "5m", "."],
    { cwd: __dirname, env: { ...process.env, FROM_CAMERA_SHOW: about }, stdio: "inherit", detached: true });
  let browser;
  try {
    await until("it runs", async () => (await fetch(`${PAGE}is-it-you`)).ok);
    const [site, , print] = fs.readFileSync(about, "utf8").split("\n");
    browser = await chromium.launch();
    const page = await browser.newPage({ viewport: { width: 760, height: 900 } });
    const wrong = [];
    page.on("console", m => { if (m.type() === "error" && !/status of 400/.test(m.text())) wrong.push(m.text()); });
    page.on("pageerror", e => wrong.push(String(e)));
    const head = () => page.textContent("#head");
    const shoot = name => page.screenshot({ path: path.join(pictures, `${name}.png`), fullPage: true });

    await page.goto(PAGE);
    await page.waitForSelector("#site-form");
    await shoot("1-site");
    await page.fill("#site-form [name=site]", site);
    await page.fill("#site-form [name=login]", "sam");
    await page.fill("#site-form [name=password]", "not this");
    await page.click("#site-form button");
    await page.waitForSelector("text=Your site says: wrong name or password");
    await page.fill("#site-form [name=password]", "secret words");
    await page.click("#site-form button");

    await page.waitForSelector("#find:visible");
    assert.equal(await page.textContent("#cam-set [data-who]"), "Private on your site: only you and Pat see them, until you share them.");
    await shoot("2-camera");
    await page.click("#find");
    await page.waitForSelector(`#found code:text-is("${print}")`);
    await shoot("3-found");
    await page.click("text=Yes, the same");
    await page.fill("#cam-form [name=user]", "cam");
    await page.fill("#cam-form [name=password]", "ab3!x=_9");
    await page.click("#cam-form button");
    await page.waitForSelector("text=Capital letters count. Look at them");
    await shoot("4-wrong");
    await page.fill("#cam-form [name=password]", "aB3!x=_9");
    await page.click("#cam-form button");

    await until("everything is there", async () => (await head()) === "Everything is on your server");
    assert.equal(await page.locator("#files li").count(), 8);
    assert.match(await page.textContent("#left"), /^1 file on the card isn't copied/);
    await shoot("5-done");
    await page.check("#video");
    await until("the video too", async () => (await page.locator("#files li").count()) === 9 && (await head()) === "Everything is on your server");
    await page.click("#pause");
    await until("paused", async () => (await head()) === "Paused");
    await page.click("#pause");
    await until("on again", async () => (await head()) !== "Paused");

    await page.emulateMedia({ colorScheme: "dark" });
    await page.setViewportSize({ width: 390, height: 800 });
    await page.click("summary");
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "wider than the window");
    await shoot("6-dark-narrow");
    assert.deepEqual(wrong, []);
    console.log(`fine; pictures in ${pictures}`);
  } finally {
    if (browser) await browser.close();
    try { process.kill(-go.pid); } catch (e) { /* it stopped by itself */ }
  }
})().catch(e => { console.error(e); process.exit(1); });
