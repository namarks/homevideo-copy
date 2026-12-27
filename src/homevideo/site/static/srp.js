// srp.js: Apple's sign-in (SRP-6a, RFC 5054's 2048-bit group, SHA-256), the half that needs
// the password. It runs in the browser of whoever is signing in, and gives two proofs made
// with the password; the password itself is never sent anywhere, not to this site either.
// Pure: no page needed. Checked against the library the server uses in
// tests/test_site_icloud.py.

const N = BigInt("0xAC6BDB41324A9A9BF166DE5E1389582FAF72B6651987EE07FC3192943DB56050A37329CBB4A099ED8193E0757767A13DD52312AB4B03310DCD7F48A9DA04FD50E8083969EDB767B0CF6095179A163AB3661A05FBD5FAAAE82918A9962F0B93B855F97993EC975EEAA80D740ADBF4FF747359D041D5C33EA71D281E446B14773BCA97B43A23FB801676BD207A436C6481F1D2B9078717461A5B9D32E688F87748544523B524B0D57D5EA77A2775D2ECFA032CFBDBF52FB3786160279004E57AE6AF874E7303CE53299CCC041C7BC308D82A5698F3A8D0C38271AE35F8E9DBFBB694B5C803D89F7AE435DE236D525F54759B65E372FCD68EF20FA7111F9E4AFF73");
const G = 2n, WIDTH = 256;
const utf8 = new TextEncoder();

function toBytes(n) {
  let hex = n.toString(16);
  if (hex.length % 2) hex = "0" + hex;
  return Uint8Array.from(hex.match(/../g), h => parseInt(h, 16));
}
const toNumber = bytes => BigInt("0x" + (Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("") || "0"));
const join = (...parts) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.length; }
  return out;
};
const wide = n => { const b = toBytes(n); return join(new Uint8Array(WIDTH - b.length), b); };
const H = async (...parts) => new Uint8Array(await crypto.subtle.digest("SHA-256", join(...parts)));
function power(base, exponent) {
  let out = 1n;
  base %= N;
  for (let e = exponent; e; e >>= 1n) {
    if (e & 1n) out = out * base % N;
    base = base * base % N;
  }
  return out;
}
export const fromBase64 = text => Uint8Array.from(atob(text), c => c.charCodeAt(0));
export const toBase64 = bytes => btoa(String.fromCharCode(...bytes));

// The first number: `a` is kept here (it is worth as much as the password while the sign-in
// goes on), `A` is sent.
export function begin(random = crypto.getRandomValues(new Uint8Array(32))) {
  const a = toNumber(random);
  return { a, A: power(G, a) };
}

// {m1, m2} for Apple's question {salt, b, iterations, protocol} (base64 where it is bytes).
export async function prove(name, password, { a, A }, question) {
  const salt = fromBase64(question.salt), B = toNumber(fromBase64(question.b));
  const rounds = Number(question.iterations);
  if (!["s2k", "s2k_fo"].includes(question.protocol) || !(rounds >= 1000 && rounds <= 5e6) || B % N === 0n) throw new Error("question");
  const hashed = await H(utf8.encode(password));
  const secret = question.protocol === "s2k_fo"
    ? utf8.encode(Array.from(hashed, b => b.toString(16).padStart(2, "0")).join("")) : hashed;
  const key = await crypto.subtle.importKey("raw", secret, "PBKDF2", false, ["deriveBits"]);
  const p = new Uint8Array(await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt, iterations: rounds }, key, 256));
  const x = toNumber(await H(salt, await H(utf8.encode(":"), p)));
  const u = toNumber(await H(wide(A), wide(B)));
  if (u === 0n) throw new Error("question");
  const k = toNumber(await H(toBytes(N), wide(G)));
  const base = ((B - k * power(G, x)) % N + N) % N;
  const K = await H(toBytes(power(base, a + u * x)));
  const hN = await H(toBytes(N)), hg = await H(wide(G));
  const m1 = await H(hN.map((b, i) => b ^ hg[i]), await H(utf8.encode(name)), salt, toBytes(A), toBytes(B), K);
  const m2 = await H(toBytes(A), m1, K);
  return { m1: toBase64(m1), m2: toBase64(m2) };
}

export const sent = ({ A }) => toBase64(toBytes(A));
