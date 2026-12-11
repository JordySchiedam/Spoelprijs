import assert from "node:assert/strict";
import worker from "../worker.js";

const kv = new Map();
const ALERTS = {
  async put(k, v) { kv.set(k, v); }, async get(k) { return kv.get(k) ?? null; }, async delete(k) { kv.delete(k); },
  async list({ prefix }) { return { keys: [...kv.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }; },
};
const env = { ALERTS, BREVO_API_KEY: "x", READ_TOKEN: "tok", SIGNING_KEY: "sig" };
const mails = [];
globalThis.fetch = async (u, o) => { mails.push(JSON.parse(o.body)); return new Response("{}", { status: 201 }); };
const call = (path, init) => worker.fetch(new Request("https://w.example" + path, init), env);
const post = (b) => call("/subscribe", { method: "POST", headers: { "content-type": "application/json", Origin: "https://spoelprijs.nl" }, body: JSON.stringify(b) });

// twee alerts voor één adres
assert.equal((await post({ email: "A@x.nl", product: "p1", type: "prijs", max: "20,5", taal: "nl" })).status, 200);
assert.equal((await post({ email: "a@x.nl", product: "p2", type: "voorraad", max: 0 })).status, 200);
assert.equal(mails.length, 2);
assert.equal((await post({ email: "kapot", product: "p", type: "prijs", max: 5 })).status, 400);
assert.equal((await post({ email: "b@x.nl", product: "p", type: "prijs", max: 0 })).status, 400);

// nog niet bevestigd: niet in de lijst
const lees = () => call("/list", { headers: { Authorization: "Bearer tok" } }).then((r) => r.json());
assert.equal((await lees()).length, 0);
assert.equal((await call("/list")).status, 403);

// bevestigen
const ids = mails.map((m) => /t=([0-9a-f]{32})/.exec(m.htmlContent)[1]);
for (const id of ids) assert.equal((await call("/confirm?t=" + id)).status, 200);
let l = await lees();
assert.equal(l.length, 2);
assert.equal(l[0].email, "a@x.nl");
assert.equal(l.find((x) => x.product === "p1").max, 20.5);

// één alert afmelden (GET én one-click POST)
assert.equal((await call("/unsubscribe?t=" + ids[0], { method: "POST" })).status, 200);
l = await lees();
assert.equal(l.length, 1);

// alles afmelden: alleen met geldige handtekening
assert.equal((await call("/unsubscribe-all?e=a@x.nl&s=fout")).status, 400);
assert.equal((await call(`/unsubscribe-all?e=a@x.nl&s=${l[0].alle}`)).status, 200);
assert.equal((await lees()).length, 0);
console.log("worker ok");
