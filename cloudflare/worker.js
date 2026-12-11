// Spoelprijs alerts-API (Cloudflare Worker + KV).
// Endpoints:
//   POST /subscribe        {email, product, type, max, taal}  -> bewaart als "wachtend", mailt bevestigingslink
//   GET  /confirm?t=<id>   -> activeert de alert
//   GET|POST /unsubscribe?t=<id>  -> verwijdert die ene alert (POST = one-click uit List-Unsubscribe-Post)
//   GET|POST /unsubscribe-all?e=<email>&s=<handtekening> -> verwijdert alle alerts van dit adres
//   GET  /list             (Authorization: Bearer READ_TOKEN) -> actieve alerts voor engine/alerts.py
// Geheimen (wrangler secret put): BREVO_API_KEY, READ_TOKEN, SIGNING_KEY. KV-binding: ALERTS.
const SITE = "https://spoelprijs.nl";
const MAX_PER_ADRES = 20;
const TYPES = ["prijs", "voorraad", "beide"];

const cors = (req) => {
  const o = req.headers.get("Origin") || "";
  const ok = o === SITE || o === "https://www.spoelprijs.nl";
  return { "Access-Control-Allow-Origin": ok ? o : SITE, "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "content-type", "Vary": "Origin" };
};
const json = (req, obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json", ...cors(req) } });
const page = (titel, tekst, status = 200) => new Response(
  `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${titel}</title>` +
  `<body style="font-family:Arial,sans-serif;max-width:480px;margin:12vh auto;padding:0 20px;color:#12161a"><h1 style="font-size:22px">${titel}</h1><p>${tekst}</p>` +
  `<p><a href="${SITE}" style="color:#ec5f1a">Naar Spoelprijs</a></p></body>`,
  { status, headers: { "content-type": "text/html;charset=utf-8" } });

const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
async function hmac(sleutel, tekst) {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(sleutel), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(tekst)));
}
const nieuwId = () => hex(crypto.getRandomValues(new Uint8Array(16)));
const emailOk = (e) => typeof e === "string" && e.length <= 254 && /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(e);

async function mail(env, aan, onderwerp, html, headers) {
  const r = await fetch("https://api.brevo.com/v3/smtp/email", {
    method: "POST", headers: { "api-key": env.BREVO_API_KEY, "content-type": "application/json", accept: "application/json" },
    body: JSON.stringify({ sender: { name: "Spoelprijs", email: "prijsalert@spoelprijs.nl" }, to: [{ email: aan }],
      replyTo: { email: "info@spoelprijs.nl" }, subject: onderwerp, htmlContent: html, tags: ["alert-bevestiging"], ...(headers ? { headers } : {}) }) });
  if (!r.ok) throw new Error("Brevo " + r.status);
}

async function alleVanAdres(env, email) {
  const lijst = await env.ALERTS.list({ prefix: "e:" + email.toLowerCase() + ":" });
  return lijst.keys.map((k) => k.name);
}

async function subscribe(req, env, base) {
  let d;
  try { d = await req.json(); } catch { return json(req, { ok: false, fout: "ongeldige invoer" }, 400); }
  const email = String(d.email || "").trim().toLowerCase();
  const type = String(d.type || "");
  const max = Number(String(d.max ?? "0").replace(",", "."));
  const taal = d.taal === "en" ? "en" : "nl";
  const product = String(d.product || "").slice(0, 120);
  if (!emailOk(email) || !product || !TYPES.includes(type)) return json(req, { ok: false, fout: "ongeldige invoer" }, 400);
  if (type !== "voorraad" && !(max > 0 && max < 10000)) return json(req, { ok: false, fout: "ongeldig maximum" }, 400);
  if ((await alleVanAdres(env, email)).length >= MAX_PER_ADRES) return json(req, { ok: false, fout: "te veel alerts voor dit adres" }, 429);
  const id = nieuwId();
  const rec = { id, email, product, type, max: type === "voorraad" ? 0 : max, taal, actief: false, gemaakt: new Date().toISOString() };
  // wachtende aanmeldingen verlopen na 3 dagen
  await env.ALERTS.put("a:" + id, JSON.stringify(rec), { expirationTtl: 3 * 86400 });
  await env.ALERTS.put("e:" + email + ":" + id, "1", { expirationTtl: 3 * 86400 });
  const link = `${base}/confirm?t=${id}`;
  const nl = taal === "nl";
  await mail(env, email, nl ? "Bevestig je Spoelprijs-alert" : "Confirm your Spoelprijs alert",
    `<div style="font-family:Arial,sans-serif;max-width:560px;font-size:16px;line-height:1.5;color:#12161a"><p style="font-size:20px;font-weight:bold">Spoelprijs</p>` +
    `<p>${nl ? "Bevestig je alert door op de knop te klikken. Heb je dit niet aangevraagd? Negeer deze mail, dan gebeurt er niets." : "Confirm your alert by clicking the button. Didn't ask for this? Ignore this email and nothing happens."}</p>` +
    `<p><a href="${link}" style="display:inline-block;background:#ec5f1a;color:#fff;text-decoration:none;font-weight:bold;padding:12px 22px;border-radius:999px">${nl ? "Alert bevestigen" : "Confirm alert"}</a></p>` +
    `<p style="font-size:12px;color:#5f6a72">Spoelprijs, The IT Assistant · <a href="${SITE}/privacy/">Privacy</a></p></div>`);
  return json(req, { ok: true });
}

async function confirm(url, env) {
  const id = url.searchParams.get("t") || "";
  if (!/^[0-9a-f]{32}$/.test(id)) return page("Link ongeldig", "Deze bevestigingslink klopt niet.", 400);
  const raw = await env.ALERTS.get("a:" + id);
  if (!raw) return page("Link verlopen", "Deze link is verlopen of de alert bestaat niet meer. Meld je opnieuw aan op Spoelprijs.", 404);
  const rec = JSON.parse(raw);
  rec.actief = true;
  await env.ALERTS.put("a:" + id, JSON.stringify(rec));            // zonder verloop
  await env.ALERTS.put("e:" + rec.email + ":" + id, "1");
  return page("Alert staat aan", "Bedankt! We mailen je zodra het filament aan je voorwaarden voldoet. In elke mail staat een link om je af te melden.");
}

async function unsubscribe(url, env) {
  const id = url.searchParams.get("t") || "";
  if (!/^[0-9a-f]{32}$/.test(id)) return page("Link ongeldig", "Deze afmeldlink klopt niet.", 400);
  const raw = await env.ALERTS.get("a:" + id);
  if (raw) {
    const rec = JSON.parse(raw);
    await env.ALERTS.delete("a:" + id);
    await env.ALERTS.delete("e:" + rec.email + ":" + id);
  }
  return page("Afgemeld", "Deze alert is verwijderd. Je krijgt hier geen mails meer over.");
}

async function unsubscribeAll(url, env) {
  const email = (url.searchParams.get("e") || "").toLowerCase();
  const sig = url.searchParams.get("s") || "";
  if (!emailOk(email) || sig !== (await hmac(env.SIGNING_KEY, "all:" + email))) return page("Link ongeldig", "Deze afmeldlink klopt niet.", 400);
  for (const k of await alleVanAdres(env, email)) {
    await env.ALERTS.delete("a:" + k.split(":").pop());
    await env.ALERTS.delete(k);
  }
  return page("Afgemeld", "Al je alerts voor dit adres zijn verwijderd.");
}

async function lijst(req, env) {
  if ((req.headers.get("Authorization") || "") !== "Bearer " + env.READ_TOKEN || !env.READ_TOKEN) return new Response("Forbidden", { status: 403 });
  const uit = [];
  let cursor;
  do {
    const r = await env.ALERTS.list({ prefix: "a:", cursor });
    for (const k of r.keys) {
      const raw = await env.ALERTS.get(k.name);
      if (!raw) continue;
      const rec = JSON.parse(raw);
      if (rec.actief) uit.push({ id: rec.id, email: rec.email, product: rec.product, type: rec.type, max: rec.max, taal: rec.taal,
        alle: await hmac(env.SIGNING_KEY, "all:" + rec.email) });
    }
    cursor = r.list_complete ? undefined : r.cursor;
  } while (cursor);
  return new Response(JSON.stringify(uit), { headers: { "content-type": "application/json" } });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const base = url.origin;
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors(req) });
    try {
      if (url.pathname === "/subscribe" && req.method === "POST") return await subscribe(req, env, base);
      if (url.pathname === "/confirm" && req.method === "GET") return await confirm(url, env);
      if (url.pathname === "/unsubscribe") return await unsubscribe(url, env);
      if (url.pathname === "/unsubscribe-all") return await unsubscribeAll(url, env);
      if (url.pathname === "/list" && req.method === "GET") return await lijst(req, env);
    } catch (e) {
      return json(req, { ok: false, fout: "serverfout" }, 500);
    }
    return new Response("Not found", { status: 404 });
  },
};
