# Automatic host failover (optional edge proxy)

The app cannot move itself between hosts: a browser that loaded the primary stays
on the primary. Real automatic switching therefore needs one small piece in front
of both hosts. This folder contains a template for it.

**Status: template only.** It has been syntax-checked, never deployed, and never
tested against the real hosts. Treat it as a starting point you review and run
yourself, not as a working service.

## How it behaves

- Every request goes to the primary host.
- A connection error, timeout, `502`, `503` or `504` triggers one retry against the
  backup host. Any other answer (`200`, `401`, `404`, `429`, …) is returned as-is,
  because it is a real answer.
- Approved external writes (`POST /api/plugins/confirmations/…`) are never retried,
  so a failover cannot send an email or create a Linear issue twice. Chat and other
  POSTs are retried, where the worst case is a duplicated message.
- WebSocket upgrades (the in-app call channel) pass through untouched.
- Every response carries `x-auraai-host: primary | backup | primary-failed` so you
  can see which host answered (browser DevTools → Network → Headers).

## What it cannot fix

- **It cannot wake blitz.cloud's free plan.** A Worker request is programmatic;
  blitz.cloud answers a sleeping app with "asleep" and stays down. That response is
  what pushes the request to the backup, which is why Render (wakes on any request)
  is the more useful second host.
- **It does not merge data.** Each host keeps its own SQLite database, so a
  failover lands the user on a host with different conversations, plugin
  connections and skills. Nothing here can change that; only a shared database
  would.
- **It does not help a cold backup.** Render can spend about a minute starting. The
  Worker gives up after 25 seconds and reports a timeout, so open the backup in a
  browser a minute before a demo.

## Steps

1. Put the hostname you want users to visit on a Cloudflare zone you control (free
   plan is enough), for example `app.example.com`.
2. Create a Worker, paste `cloudflare-worker.js`, and set `PRIMARY` and `BACKUP`.
   Prefer Worker variables over editing the file, then read them from `env` (the
   template already does this when they exist).
3. Attach a route: `app.example.com/*` → this Worker.
4. On **both** hosts set `PUBLIC_BASE_URL=https://app.example.com`, and register
   these callback URLs with each provider you use:
   - `https://app.example.com/api/auth/google/callback`
   - `https://app.example.com/api/plugins/oauth/callback`
5. Set the **same** `SECRET_KEY` on both hosts so a session cookie issued by one is
   accepted by the other. Different keys mean a failover also logs everyone out.
6. Verify:
   - `https://app.example.com/api/health` returns 200 with `"ok": true`.
   - The response header shows `x-auraai-host: primary`.
   - Stop the primary (or wait for it to sleep) and repeat: the header shows
     `backup` and the page still loads, after the backup's cold start.
7. Load-test the cost. Cloudflare's free Workers plan allows 100,000 requests per
   day; re-check the current limit before you rely on it.

## If you would rather not run a proxy

Keep the hosts as **manual backups** and say so plainly: "if this link does not
load, open this other one." That is honest, costs nothing, and needs no extra
account. The runbook is in [`../README.md`](../README.md).
