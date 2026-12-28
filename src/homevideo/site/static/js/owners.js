// owners.js: whose a thing is and who sees it, in words (no page here, so node can test it).
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// What someone in the family added is theirs (``owner`` on its row): they alone choose who
// else sees it. The keeper, who looks after the server, sees all of it, so wherever the page
// says "private" it names them too. The server decides (site/access.py); this only says it.

// me: this login. keeper: the login that sees it all. logins: everyone who can sign in, but
// for those who have movies and TV shows only (``moviesOnly``: their names): they see none of it.
export const CIRCLE = { me: "", keeper: "", logins: [], moviesOnly: [] };
export function setCircle(d, me) {
  CIRCLE.me = me;
  CIRCLE.keeper = (d && d.keeper) || "";
  CIRCLE.logins = d ? d.logins : [];
  CIRCLE.moviesOnly = (d && d.movies_only) || [];
}

export const isMine = s => !!s.owner && s.owner.login === CIRCLE.me;
/** Whether this login may choose who sees it, of the things it is shown. */
export const mayShare = (s, admin) => (s.owner ? isMine(s) : !!admin);
export const MINE = ["Private", "Shared by me"];
/** Where something of this login's own is filed: one of MINE. */
export const mineAs = s => MINE[s.owner.level === "private" ? 0 : 1];

export const listed = l => (l.length > 1 ? `${l.slice(0, -1).join(", ")} and ${l[l.length - 1]}` : l[0] || "");
/** A name in a sentence: the first one, unless two logins share it. */
const nameOf = login => {
  const first = u => u.display_name.trim().split(/\s+/)[0] || u.display_name;
  const u = CIRCLE.logins.find(x => x.username === login);
  if (!u) return login;
  return CIRCLE.logins.filter(x => first(x) === first(u)).length > 1 ? u.display_name : first(u);
};
/** Whose it is, in a sentence. (Who can sign in is known only to those who may share.) */
export const ownerName = s => (CIRCLE.logins.some(u => u.username === s.owner.login) ? nameOf(s.owner.login) : s.owner.name);
/** The keeper's name, or "" when that is this login itself (or there is none). */
export const keeperName = () => (CIRCLE.keeper && CIRCLE.keeper !== CIRCLE.me ? nameOf(CIRCLE.keeper) : "");
/** The others something can be shared with (not the keeper, who sees it anyway). */
export const others = () => CIRCLE.logins.filter(u => u.username !== CIRCLE.me && u.username !== CIRCLE.keeper)
  .map(u => ({ login: u.username, name: nameOf(u.username) }));
const seers = logins => [...others().filter(u => logins.includes(u.login)).map(u => u.name), keeperName()].filter(Boolean);
/** "Vera, Flora and Ben": who sees it besides this login when it is shared with these. */
export const seenWith = logins => listed(seers(logins));
/** The same when it is shared with the whole family. */
export const everyone = () => seenWith(others().map(u => u.login));
/** Who sees what this login keeps private. */
export const onlyYou = () => `only ${listed(["you", ...seers([])])}`;

/** The same for these private things: the keeper sees of them what this login added, not
 * what is nobody's and only this login sees. */
export function onlySee(list) {
  const keep = keeperName(), own = list.filter(isMine).length;
  return !keep || own === list.length ? onlyYou() : own ? `only you (and ${keep}, for what you added yourself)` : "only you";
}

/** Whether someone chose this login to see a thing of theirs (the keeper sees the rest too). */
export function sharedWithMe(s) {
  if (!s.owner || isMine(s) || s.owner.level === "private") return false;
  const chosen = (s.owner.logins || []).filter(l => l !== s.owner.login);
  return s.owner.level === "family" || !chosen.length || chosen.includes(CIRCLE.me);
}

/** Who sees something that belongs to someone: {dark: whether it is private, title, note}. */
export function whoSees(s) {
  const o = { ...s.owner, name: ownerName(s) }, level = o.level;
  if (isMine(s)) {
    if (level === "private") return { dark: true, title: `Private: ${onlyYou()}`, note: "" };
    if (level === "family") return { dark: false, title: "Everyone in the family sees this", note: everyone() };
    return { dark: false, title: listed(["You", ...seers((s.visibility && s.visibility.logins) || [])]), note: "Nobody else sees this" };
  }
  const after = "You see it because you look after the server.";
  if (level === "private") return { dark: true, title: `Private: only ${o.name} and you`, note: `${after} Only ${o.name} can share it.` };
  if (level === "family") return { dark: false, title: `${o.name} shared this with everyone`, note: "" };
  // (The keeper and admins are told whom; anyone else only that it was shared with them.)
  // (Somebody chosen who has only movies and TV shows since then sees it no more.)
  const whom = (o.logins || []).filter(l => l !== o.login && l !== CIRCLE.me && CIRCLE.logins.some(u => u.username === l)).map(nameOf), me = sharedWithMe(s);
  if (!whom.length && !me) return { dark: false, title: `Only ${o.name} and you see this`, note: after };
  return { dark: false, title: `${o.name} shared this with ${listed([...(me ? ["you"] : []), ...whom])}`, note: me ? "" : after };
}

/** Many things at once (an admin's "Pick to share"; a: {level, logins}). The keeper's
 * name when they see some of these whatever is chosen: the ones this login added itself. */
export const keeperToo = (a, list) => (a.level !== "family" && !a.logins.includes(CIRCLE.keeper) && list.some(isMine) ? keeperName() : "");
/** Who will see them: "Only you and Walt". */
export function manySee(a, list) {
  if (a.level === "family") return "Everyone in the family";
  const keep = keeperToo(a, list), all = keep && list.every(isMine);
  const people = listed([...a.logins.map(nameOf), ...(all ? [keep] : [])]);
  return `Only you${people ? ` and ${people}`.replace(/ and (.*) and /, ", $1 and ") : ""}${keep && !all ? ` (and ${keep}, for what you added yourself)` : ""}`;
}
