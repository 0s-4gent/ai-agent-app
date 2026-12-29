# Deploying AuraAI: primary host, backups, and failover

This is the runbook for running AuraAI on more than one free host. It records what
each host actually does, what breaks when you switch, and what is genuinely
automatic.

Verified on **2026-12-29** against the hosts' own documentation. Free plans change;
re-check before you rely on one.

## The setup this repository is configured for

| Order | Host | Address | Role | Always on? |
| --- | --- | --- | --- | --- |
| 1 | **blitz.cloud** (Free) | `https://0s-4gent.prod.page` | Existing, older deployment | No — sleeps after 30 quiet minutes, only a browser visit wakes it |
| 2 | **Render** (Free) | `https://<service>.onrender.com` | Backup (this file: `render.yaml`) | No — sleeps after 15 quiet minutes, any request wakes it (~1 min) |
| 3 | **Oracle Cloud Always Free** (VM) | your own domain | Long-term always-on target | Yes, while the VM runs |

Nothing in this repository deployed, verified, or paid for any of these hosts. The
Render and blitz.cloud limits below come from their public documentation; the Oracle
templates have never been executed.

## What each free host really does

### blitz.cloud Free

- 5 apps sharing 512 MB memory, 10 GB storage, one managed database; EU servers.
- An app with an address **sleeps after 30 minutes without a visit**. Only a person
  opening it in a browser wakes it; requests from scripts, monitors and webhooks
  **do not wake it** and are answered with an "asleep" response.
- Free-plan HTML pages get a blitz.cloud bar at the top.
- Builds run through the `blitz.cloud build` GitHub Actions workflow in
  `.github/workflows/blitz-cloud.yml`; each app follows one branch.
- Sources: [blitz.cloud FAQ](https://blitz.cloud/faq/),
  [hosting for developers](https://blitz.cloud/hosting-for-developers/).

**Consequence for AuraAI:** good for a link you open yourself, wrong for anything
that calls the API on a schedule, and wrong as the target of an automatic probe.

### Render Free

- Free web service: 0.1 CPU / 512 MB, one instance, no scaling, no shell.
- **Sleeps after 15 minutes without inbound traffic** and wakes on the *next HTTP
  request or WebSocket*, including a programmatic one, showing a loading page for
  about a minute.
- **Ephemeral filesystem.** Free services cannot attach a persistent disk, so
  `/data` (SQLite: users, conversations, plugin tokens, self-modifications) is lost
  on every deploy, restart and spin-down.
- 750 free instance hours per workspace per month (spun-down time is not counted),
  and a service that makes very heavy outbound calls can be suspended.
- Sources: [Deploy for Free](https://render.com/docs/free),
  [Blueprint spec](https://render.com/docs/blueprint-spec),
  [default environment variables](https://render.com/docs/environment-variables).
- Free Render Postgres exists but **expires 30 days after creation**, so this
  blueprint deliberately does not create one.

**Consequence for AuraAI:** the best of the free hosts for a *backup*, because any
request wakes it, and its cold-start behaviour is predictable. Treat its stored data
as disposable.

### Oracle Cloud Always Free

Follow [`deploy/oracle/README.md`](oracle/README.md). It is the only option here that
is always on and keeps data, but it needs real DNS, HTTPS and a VM, and the templates
have not been run yet.

## Configure Render (backup)

1. In the Render Dashboard: **New → Blueprint**, select this repository, keep the
   default branch and apply. `render.yaml` creates one Docker web service on the
   free plan in Singapore.
2. Fill the values Render prompts for. Leave `PUBLIC_BASE_URL` **blank** — AuraAI
   uses Render's own `RENDER_EXTERNAL_URL` automatically, so OAuth redirects and
   secure cookies point at the right HTTPS address from the first boot.
3. Add only the credentials you use (Google, Groq, OpenRouter, Dropbox, Notion,
   Linear, Supabase). You can apply the blueprint with these left blank — a blank
   value leaves that route unconfigured, and nothing breaks — then fill them in on
   the service's Environment page. They are marked `sync: false` so a later
   blueprint sync will not overwrite values you entered in the dashboard.
4. Confirm the first deploy with `GET https://<service>.onrender.com/api/health`.
   It should report `"platform": "render"`, `"deploy_role": "backup"` and
   `"ok": true`.
5. Register the host's callback URLs with each provider you enabled:
   - `https://<service>.onrender.com/api/auth/google/callback`
   - `https://<service>.onrender.com/api/plugins/oauth/callback`
6. Keep `ENABLE_DEV_LOGIN=false`. The blueprint already sets it.

Optional: set `SECRET_KEY` by hand to the *same* value you use on the other hosts if
you want one session cookie accepted by more than one host. `generateValue: true`
creates a separate key per service, which is the safer default.

## Configure blitz.cloud (existing primary)

1. Dashboard → the existing app → confirm it builds from this repository and the
   branch you want.
2. The included `Dockerfile` listens on `$PORT` with an 8000 default, and the image
   health check uses the same variable, so no port configuration is needed.
3. Set the app's environment values (never commit them): `SECRET_KEY`,
   `PUBLIC_BASE_URL=https://0s-4gent.prod.page`, `ENABLE_DEV_LOGIN=false`, and the
   provider/plugin keys you use.
4. Register `https://0s-4gent.prod.page/api/auth/google/callback` and
   `https://0s-4gent.prod.page/api/plugins/oauth/callback` with your providers.
5. Push to the configured branch to redeploy. A free app sleeps after 30 quiet
   minutes; open it in a browser to wake it before you share the link.

## Automatic failover: what is actually automatic

There are three separate things people call "failover". Only the first is automatic
today, by design and without extra services.

### 1. Model-provider failover (automatic, inside the app)

`backend/app/providers.py` tries the next real route after a quota, rate-limit,
authentication, server or network failure, orders routes by task weights, and keeps
short cooldowns so an exhausted route is not retried immediately. Manual selection in
**Settings → Agents & models** wins when fallback is switched off.

Review notes and the fixes made on 2026-12-29 are in
[Provider failover review](#provider-failover-review) below. The behaviour is
covered by offline tests:

```sh
.venv/bin/python -m unittest discover -s backend/tests -t backend -v
```

### 2. Manual host switch (documented, not automatic)

If the primary host is down or asleep and you do not want to wait:

1. Open the backup address directly (`https://<service>.onrender.com`).
2. Wake it first if it is cold: the first request shows Render's loading page for
   about a minute.
3. Sign in again if the hosts use different `SECRET_KEY` values.

**Each host has its own SQLite database.** Conversations, connected plugins, saved
skills and self-modifications do **not** move between hosts, and plugin OAuth was
granted to a specific callback URL. Switching hosts means re-authorising plugins
there. That is the main reason a backup is not a drop-in replacement.

### 3. Automatic host failover (optional, needs an edge proxy)

Neither free host offers DNS-level failover, and blitz.cloud will not wake for a
probe. To get real automatic switching for browser users you need a tiny proxy in
front. [`deploy/failover/`](failover/) contains an untested Cloudflare Worker template
that sends each request to the primary host and retries the backup on a connection
error, `502`, `503`, `504` or timeout.

If you do not want that dependency, keep hosts 2 and 3 as documented manual backups —
do not describe them to users as automatic.

### Health checks

`GET /api/health` is the probe for every host. It does no database or network work,
so it answers as soon as a cold instance is up, and it reports which host it is:

```json
{
  "ok": true,
  "platform": "render",
  "deploy_role": "backup",
  "public_base_url": "https://auraai.onrender.com",
  "real_provider_routing": true,
  "offline_demo": false,
  "android_assetlinks": false
}
```

- Render uses it as the service health check (`healthCheckPath` in `render.yaml`).
- `AURAAI_DEPLOY_ROLE=primary|backup` is your own label; it changes no behaviour and
  only makes hosts distinguishable in the output.
- `.github/workflows/deploy-check.yml` can probe any list of addresses on demand
  (manual dispatch, no secrets) and prints each host's role and platform.

### Keep-alive: don't

A cron that pings Render every 10 minutes keeps it awake and consumes the entire
750-hour monthly free allowance, and it cannot wake a sleeping blitz.cloud app at
all. This repository therefore ships no always-on keep-alive. Wake a backup
deliberately, right before you share the link.

## Provider failover review

Findings from the 2026-12-29 review of `backend/app/providers.py`, and what changed:

| Finding | Effect | Change |
| --- | --- | --- |
| A total failure raised only "No configured model provider is currently available." | Users (and logs) could not tell which routes were tried or why each failed | `ProviderUnavailable` now lists up to three routes with a short reason, e.g. `Tried 2 route(s): free_ai: upstream error 429; kilo: …` |
| When every route was in a cooldown, the message was the same generic one | No hint that waiting helps | The router reports each cooling route with `retry in Ns`; the chat reply now says so |
| Candidate ordering used `self.providers.index(provider)` | `Provider` is a dataclass with value equality, so two identical routes could be ordered wrongly | Ordering uses each route's declaration position, and the manual pick is moved by identity, not equality |
| `_apply_env` used `next(...)` without a default | A renamed built-in route would raise `StopIteration` at startup instead of ignoring an unused variable | Missing routes are ignored |
| Cooldowns are process-wide and in memory | A restart forgets them; two workers would each keep their own | Unchanged by design and documented; run one worker on a free host |
| Streaming is simulated, not token-level | `/api/chat/stream` streams activity events and then the finished text in chunks, so nothing can fail halfway through a partial answer | Unchanged and labelled: it is honest about not being a partial-output stream |

Failover stays deliberately conservative: it never invents a model answer, never
retries a route inside its cooldown, and stops the chain on a non-retryable error.
