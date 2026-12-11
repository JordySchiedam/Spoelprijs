# Spoelprijs alerts-API (Cloudflare Worker)

Vervangt de Brevo-formulierroute: meerdere alerts per e-mailadres, echte afmeldlinks
(per alert en "alles afmelden") en `List-Unsubscribe-Post` (one-click). Brevo blijft de mailverzender.

## Eenmalig instellen (door Jordy)
1. Gratis Cloudflare-account (dash.cloudflare.com). Optioneel: `npm i -g wrangler` of gebruik `npx wrangler`.
2. `cd cloudflare && npx wrangler login`
3. `npx wrangler kv namespace create ALERTS`, plak het getoonde `id` in `wrangler.toml`.
4. Geheimen (je typt ze zelf, ze komen nergens in git):
   - `npx wrangler secret put BREVO_API_KEY`  (zelfde sleutel als de GitHub-secret)
   - `npx wrangler secret put READ_TOKEN`     (verzin een lange willekeurige tekst)
   - `npx wrangler secret put SIGNING_KEY`    (nog een lange willekeurige tekst)
5. `npx wrangler deploy` — je krijgt een URL als `https://spoelprijs-alerts.<jouw-naam>.workers.dev`.
   (Mooier: koppel `alerts.spoelprijs.nl` aan de Worker in het Cloudflare-dashboard.)
6. GitHub (repo Spoelprijs, Settings > Secrets and variables > Actions):
   - variable `ALERTS_API_URL` = de Worker-URL
   - secret `ALERTS_READ_TOKEN` = dezelfde waarde als `READ_TOKEN`
7. In `index.html`: zet `ALERT_API` op de Worker-URL (of laat Claude dat doen) en push.

Daarna: aanmelden gaat via de Worker; de dagelijkse alertrun leest de alerts uit de Worker.
Bestaande aanmeldingen in Brevo-lijst 3 worden dan niet meer gelezen (nu alleen testadressen).

## Testen
`node cloudflare/test/worker.test.mjs`
