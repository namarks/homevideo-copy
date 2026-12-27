// icloud.js: the page where someone signs in to iCloud, so that this server can copy their
// photos every day (homevideo.site.icloud). A page of its own: it loads nothing but this and
// srp.js, puts only plain text on itself, and keeps nothing.
//
// The password is read from its box, turned into two proofs by srp.js, and forgotten. It is
// never put in a request, an address, the page or the browser's storage. Keep it that way.

import { begin, prove, sent } from "./srp.js";

const $ = id => document.getElementById(id);
const PARTS = ["off", "sign", "code", "approve", "on", "gone"];
let signing = "", phone = null, round = 0;

function show(part, fault = "") {
  $("wait").hidden = true;
  for (const p of PARTS) $(p).hidden = p !== part;
  $("fault").hidden = !fault;
  $("fault").textContent = fault;
  if (part !== "sign") $("secret").value = "";
  if (part !== "code") $("digits").value = "";
}
function busy(on, says = "") {
  for (const b of document.querySelectorAll("button:not(.stop), input")) b.disabled = on;
  $("wait").hidden = !on || !says;
  $("wait").textContent = says;
}

async function api(path, body) {
  const answer = await fetch(`/api/icloud${path}`, {
    method: body ? "POST" : "GET", credentials: "same-origin", cache: "no-store", redirect: "error",
    headers: { "X-Requested-With": "fetch", ...(body ? { "Content-Type": "application/json" } : {}) },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const said = await answer.json().catch(() => ({}));
  if (!answer.ok) throw Object.assign(new Error(said.error || "The server can't be reached. Try again in a little while."), { status: answer.status });
  return said;
}

const day = seconds => new Date(seconds * 1000).toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
const many = (n, one, more) => `${n.toLocaleString()} ${n === 1 ? one : more}`;

function draw(me) {
  if (me.keeper) $("who").textContent = `${me.keeper}, who looks after the server`;
  if (me.state === "off") return show("off");
  const ended = me.state === "expired";
  $("on-title").textContent = ended ? "Your iCloud sign-in has run out" : me.state === "stuck" ? "Your photos are not being copied right now"
    : me.whole ? "Your iCloud photos are copied every day" : "Your iCloud photos are on their way";
  $("on-says").textContent = ended ? (me.protected ? "Apple needs your yes again before your photos can be read. Sign in again, and allow it on your iPhone." : "Apple ends it every two months or so. Sign in again and the copying goes on where it was.")
    : me.state === "stuck" ? (me.full ? "There is no room left on the server." : "The server keeps trying. If this stays, sign in again.")
    : me.whole ? `Last copied on ${day(me.last)}.`
    : `${me.done.toLocaleString()} of ${me.total.toLocaleString()} so far. A first copy can take a few days, and you don't need to keep anything open.`;
  $("on-more").textContent = [
    `Signed in as ${me.account}.`,
    me.kept ? `${many(me.kept, "photo or video is", "photos and videos are")} here.` : "",
    me.aside ? `${many(me.aside, "of them can't", "of them can't")} be shown on the site, but the file is kept.` : "",
    me.missing ? `${many(me.missing, "photo", "photos")} could not be copied yet.` : "",
  ].filter(Boolean).join(" ");
  $("renew").hidden = !ended && me.state !== "stuck";
  $("sure").hidden = true; $("end").hidden = false;
  show("on");
}

async function look() {
  busy(false);
  try { draw(await api("")); } catch (e) {
    if (e.status === 401) location.replace("/"); else { for (const p of PARTS) $(p).hidden = true; $("wait").hidden = true; $("fault").hidden = false; $("fault").textContent = e.message; }
  }
}

// What the server says next, until there is something for the person to do.
async function follow(mine, said, name, me, password) {
  while (mine === round) {
    if (said.id) signing = said.id;
    if (said.done) { signing = ""; await look(); return; }
    if (said.need === "a") { me = begin(); said = await api(`/${signing}`, { a: sent(me) }); }
    else if (said.need === "proof") {
      const proof = await prove(name, password, me, said.challenge);
      me = password = null;
      if (mine !== round) return;
      said = await api(`/${signing}`, proof);
    } else if (said.need === "code") {
      busy(false); show("code", said.wrong ? "Those weren't the right numbers. Try again." : said.texted === false ? "Apple couldn't send that text. Try another way." : "");
      $("code-says").textContent = said.texted ? "Apple has texted you six numbers." : "Your iPhone, iPad or Mac shows six numbers. Allow it there first if it asks.";
      if (!said.texted && !said.wrong) phone = null;
      $("phones").replaceChildren(...(said.phones || []).map(p => {
        const b = document.createElement("button");
        b.type = "button"; b.textContent = `Text the numbers to ${p.number}`;
        b.addEventListener("click", () => { phone = p.id; next({ text: p.id }, "Asking Apple…"); });
        return b;
      }));
      $("digits").value = ""; $("digits").focus();
      return;
    } else if (said.need === "approve") { busy(false); show("approve"); said = await api(`/${signing}`, {}); }
    else throw new Error("The server said something this page doesn't know. Load it again.");
  }
}
async function next(answer, says) {
  const mine = ++round;
  busy(true, says);
  try { await follow(mine, await api(`/${signing}`, answer)); } catch (e) { failed(e, mine); }
}
function failed(e, mine) {
  if (mine !== round) return;
  busy(false);
  if (e.status === 401) { location.replace("/"); return; }
  if (e.status === 400 || e.status === 409) { $("fault").hidden = false; $("fault").textContent = e.message; return; }
  signing = ""; show("sign", e.message);
}

async function signIn() {
  const name = $("name").value.trim(), password = $("secret").value;
  $("secret").value = "";
  if (!name || !password) { show("sign", "Type your email address and your password."); return; }
  // (Here, and not only on the server: a password typed in the wrong box goes nowhere either.)
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(name) || name === password) { show("sign", "Type the email address of your Apple Account in the first box."); return; }
  if (!window.isSecureContext || !crypto.subtle) { show("sign", "Open this site with its https address to sign in."); return; }
  const mine = ++round;
  busy(true, "Asking Apple…");
  try {
    const me = begin();
    await follow(mine, await api("/start", { apple_id: name, a: sent(me) }), name, me, password);
  } catch (e) { failed(e, mine); }
}
async function stop() {
  round++;
  busy(false);
  signing = "";
  try { await api("/cancel", {}); } catch (e) { /* (it ends by itself in ten minutes) */ }
  await look();
}

$("go").addEventListener("click", () => { show("sign"); $("name").focus(); });
$("renew").addEventListener("click", () => { show("sign"); $("name").focus(); });
$("sign-go").addEventListener("click", signIn);
$("secret").addEventListener("keydown", e => { if (e.key === "Enter") signIn(); });
$("code-go").addEventListener("click", () => next({ code: $("digits").value.replace(/\D/g, ""), phone }, "Asking Apple…"));
$("digits").addEventListener("keydown", e => { if (e.key === "Enter") $("code-go").click(); });
for (const b of document.querySelectorAll(".stop")) b.addEventListener("click", stop);
$("end").addEventListener("click", () => { $("end").hidden = true; $("sure").hidden = false; $("end-no").focus(); });
$("end-no").addEventListener("click", () => { $("end").hidden = false; $("sure").hidden = true; });
$("end-yes").addEventListener("click", async () => {
  busy(true, "Signing out…");
  try {
    const { told } = await api("/disconnect", {});
    busy(false); show("gone");
    $("gone-says").textContent = told ? "The sign-in is deleted from the server, and Apple has ended it."
      : "The sign-in is deleted from the server. Apple didn't confirm that it ended it. To be sure, go to icloud.com, open your account there and choose to sign out of all browsers.";
  } catch (e) { busy(false); $("fault").hidden = false; $("fault").textContent = e.message; }
});
window.addEventListener("pagehide", () => { $("secret").value = ""; });
look();
