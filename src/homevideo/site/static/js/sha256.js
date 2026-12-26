/* Pure: the SHA-256 of some bytes, for pages opened without https (at home, by the server's
   own address): browsers only have theirs, which is faster, on https. */

const primes = [];
for (let n = 2; primes.length < 64; n++) if (primes.every(p => n % p)) primes.push(n);
const bits = x => ((x - Math.floor(x)) * 2 ** 32) | 0;
const K = Int32Array.from(primes, p => bits(Math.cbrt(p)));
const START = primes.slice(0, 8).map(p => bits(Math.sqrt(p)));

export function sha256(data) {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  const whole = bytes.length - bytes.length % 64, left = bytes.length - whole;
  const end = new Uint8Array(left < 56 ? 64 : 128), h = Int32Array.from(START), w = new Int32Array(64);
  end.set(bytes.subarray(whole));
  end[left] = 0x80;
  const size = new DataView(end.buffer);
  size.setUint32(end.length - 8, Math.floor(bytes.length / 2 ** 29));
  size.setUint32(end.length - 4, (bytes.length * 8) >>> 0);
  const blocks = (from, until) => {
    for (let at = 0; at < until; at += 64) {
      for (let i = 0, p = at; i < 16; i++, p += 4) w[i] = from[p] << 24 | from[p + 1] << 16 | from[p + 2] << 8 | from[p + 3];
      for (let i = 16; i < 64; i++) {
        const x = w[i - 15], y = w[i - 2];
        w[i] = w[i - 16] + w[i - 7] + ((x >>> 7 | x << 25) ^ (x >>> 18 | x << 14) ^ x >>> 3)
          + ((y >>> 17 | y << 15) ^ (y >>> 19 | y << 13) ^ y >>> 10);
      }
      let [a, b, c, d, e, f, g, k] = h;
      for (let i = 0; i < 64; i++) {
        const one = (k + ((e >>> 6 | e << 26) ^ (e >>> 11 | e << 21) ^ (e >>> 25 | e << 7)) + (e & f ^ ~e & g) + K[i] + w[i]) | 0;
        const two = (((a >>> 2 | a << 30) ^ (a >>> 13 | a << 19) ^ (a >>> 22 | a << 10)) + (a & b ^ a & c ^ b & c)) | 0;
        k = g; g = f; f = e; e = (d + one) | 0; d = c; c = b; b = a; a = (one + two) | 0;
      }
      h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += k;
    }
  };
  blocks(bytes, whole);
  blocks(end, end.length);
  return [...h].map(x => (x >>> 0).toString(16).padStart(8, "0")).join("");
}
