# AuraAI

A lightweight, free/open-source personal AI app with a clean PWA, Gmail sign-in, real-time browser voice, connected-app plugins, sub-agent routing, and guarded self-modification.

> **Current status:** the responsive app, real provider router, automatic/manual failover, and offline UI demo are implemented and smoke-tested. Keyless model gateways can rate-limit or change availability; real Gmail OAuth, external app writes, sub-agent services, and public deployment still require their genuine configuration. A demo response is never represented as a live model result.

## What is included

- **FastAPI + SQLite backend** — no paid database or heavy framework.
- **Vanilla JavaScript PWA** — works on low-end phones; no React build step or external CDN.
- **Main agent** — real OpenAI-compatible provider routing, tool calling, conversation history, automatic limit failover, manual selection, task-based provider ordering, and an explicitly labelled offline demo fallback.
- **Sub-agents** — configurable Open WebUI, OpenHands Agent Canvas, Hermes Agent, and Qwen-compatible endpoints.
- **Plugins** — Gmail, Drive, Docs, Sheets, Slides, Calendar, Dropbox, Notion, Linear, and Supabase.
- **Voice** — Chrome/Edge Web Speech recognition with `en-IN`, browser speech synthesis with the best available Indian English voice, and in-app incoming-call controls.
- **Self-modify** — Aura can edit its persona, small UI/voice preferences, and reusable skills through a restricted JSON/skills interface. App source changes use a separate review-only unified-diff workflow: Aura proposes, you approve, and nothing is applied automatically. It cannot run arbitrary shell commands.

## PWA, accessibility, and voice privacy

- The service worker uses a network-first strategy for the same-origin static shell and keeps an offline copy after the first visit. API requests, private data, and cross-origin requests are never cached; an offline shell is not an offline AI result.
- The interface includes compact mode, visible keyboard focus states, and a `prefers-reduced-motion` mode for users who request less animation.
- Browser speech recognition may use an on-device or remote browser service depending on the browser and language pack. AuraAI does not claim that voice recognition works offline. Speech synthesis uses the voices available on the device, with `en-IN` preferred.

## Quick start (beginner-friendly)

### Option A: local, no Docker

1. Install **Python 3.12 or newer** from [python.org](https://www.python.org/downloads/).
2. Open a terminal in this `ai-agent-app` folder and run:

   ```sh
   ./run.sh
   ```

   On Windows, use Git Bash or run the equivalent commands in this README. If `.env` exists, `run.sh` loads it automatically.
3. Open **http://localhost:8000** in Chrome or Edge.
4. Click **Explore the demo** to try the interface without an API key. Real chat automatically tries the built-in real provider routes when available; for Gmail and other external services, continue with the configuration below.

The first run creates `.venv`, installs the small backend dependencies, and creates `backend/data/app.db`.

### Option B: Docker

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and start it.
2. Copy the project-root `.env.example` to `.env` and fill in values (the same template is also in `backend/`).
3. Run:

   ```sh
   docker compose up --build
   ```

4. Open **http://localhost:8000**.

## Real Gmail sign-in

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create/select a project.
2. Enable the **Google Identity / People API** as needed and configure the **OAuth consent screen**.
3. Create **OAuth client ID → Web application**.
4. Add this **Authorized redirect URI** (replace the host with your deployed HTTPS address):

   ```text
   https://your-domain.example/api/auth/google/callback
   ```

5. Put the client ID and secret in `.env`:

   ```dotenv
   GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=your-secret
   PUBLIC_BASE_URL=https://your-domain.example
   SECRET_KEY=a-long-random-string-you-keep-private
   ```

6. Restart the app. **Continue with Google / Gmail** now uses the real sign-in flow.

For each plugin, enable its Google API and add the plugin OAuth redirect URI below. The plugin scopes are requested when you click Connect:

```text
https://your-domain.example/api/plugins/oauth/callback
```

Google APIs to enable for the requested plugins: Gmail API, Drive API, Docs API, Sheets API, Slides API, and Calendar API. You can connect them one at a time; you do not need to grant every scope if you do not want to.

## Real models and smart free routing

AuraAI uses real **OpenAI-compatible `/chat/completions`** APIs; it does not simulate a successful model response. Open **Settings → Agents & models** to see every configured route, test it, enable/disable it, or choose one manually.

- **Automatic:** Aura classifies the task (general, code, reasoning, voice, or plugin), orders routes by task suitability, and tries the next real route after a quota, rate-limit, authentication, or server failure. Short cooldowns are shared across requests.
- **Manual:** choose a provider in the routing panel. With fallback off, only that route is tried; with fallback on, another route can take over if it fails.
- **Best per task:** the built-in routes have different task weights. You can also add custom routes and use the same routing panel.
- **Test:** the **Test** button makes a real request and reports the provider's response or error. A configured route is not a guarantee of quota.

Built-in routes include Free.ai, Kilo Auto Free, Pollinations Classic, LLM7, OVH AI Endpoints, optional keyed Groq and OpenRouter free tiers, and local Ollama. On 2026-12-28, Free.ai returned a real `AURA_READY` test response. OVH returned an upstream `API rate limit exceeded` response, and LLM7 reported `insufficient_quota`; both were shown as cooling down with their real errors. These are point-in-time gateway behaviors, not contractual quotas. Ollama is disabled until its local server and model are ready.

For additional free or paid providers, click **Add provider** and enter any compatible endpoint. Groq and OpenRouter are included as optional keyed routes; set `GROQ_API_KEY`/`GROQ_MODEL` or `OPENROUTER_API_KEY`/`OPENROUTER_MODEL` in `.env`, or use **Add provider** for Cloudflare Workers AI, Together.ai, Fireworks, Hugging Face, and other compatible services. Check each provider's current free tier and terms; “free software” does not necessarily mean free tokens or hardware. You can also set `AURA_PROVIDERS_JSON` in `.env` for several keyed routes.

**Privacy:** anonymous public gateways may log or cache prompts. Do not send secrets or sensitive personal data through them. For sensitive work, use a local/private endpoint and your own credentials.

**Offline demo:** the demo is separate from real routing. It is used only if you explicitly enable the offline-demo fallback and no real route succeeds, or if no route is configured. Its responses are labelled as demo responses. Real external writes still require OAuth and your approval; AuraAI never invents a successful Gmail, Drive, or other app action.

Keys are stored server-side and are not returned by the API. For a local keyless server, enable the custom endpoint and leave the API key blank. For a provider that requires a key, paste it in the password field.

## Sub-agents

Open **Settings → Agents & models**. The default cards are templates, not running services. Edit one, add its endpoint and model, and enable it. Aura can then delegate a task with its `call_subagent` tool.

- **Open WebUI:** self-hosted SvelteKit/FastAPI AI interface with OpenAI-compatible APIs, RAG, plugins/MCP, and voice support. See [the official quick start](https://docs.openwebui.com/getting-started/quick-start/).
- **OpenHands Agent Canvas:** open-source coding agent; the current Docker image is `ghcr.io/openhands/agent-canvas`. It is a coding workspace rather than a plain chat completion endpoint, so use a compatible gateway/API if you want Aura to delegate through it. See [the official setup](https://docs.openhands.dev/openhands/usage/agent-canvas/setup).
- **Hermes Agent:** Nous Research's open-source agent/gateway with subagents, skills, MCP, and platform integrations. See [Hermes Docker docs](https://hermesagent.com/docs/user-guide/docker).
- **Qwen 3.8 27B / Qwen 3.5 9B:** add the exact model repository/endpoint you have downloaded or hosted. The app does not download multi-GB checkpoints or include abliterated weights. Model availability, licenses, and terms vary; use models responsibly.

Additional free/open-source building blocks worth trying: **Ollama**, **llama.cpp**, **vLLM**, **LocalAI**, **Open WebUI**, **OpenHands**, and **Hermes Agent**. For speech, **Kokoro TTS** is a small open-source option; browser speech is the zero-setup default.

## Plugins

Open **Settings → Plugins**. Click Connect and approve the requested permissions in the provider's window. Tokens stay in the server's SQLite database; the browser receives only connection status.

- Google plugins use the Google OAuth client above.
- Dropbox, Notion, and Linear need their own OAuth client IDs/secrets in `.env`.
- Supabase uses a project URL and API key entered directly in the plugin card. Use a least-privilege key and enable Row Level Security for real user data.
- Read actions are available immediately. External writes must be confirmed by the user before Aura should execute them.

The Arena connector apps enabled in a chat are separate from this standalone app's OAuth plugins. Connecting an Arena app does not automatically give the deployed AuraAI server its credentials.

## Voice and calls

The default voice path uses the browser, so it works without a paid TTS account:

1. Use Chrome or Edge on a device with a microphone.
2. Click **Voice** or the microphone button and allow microphone access.
3. Speak in Indian English (`en-IN`). Aura waits for a complete utterance instead of sending each pause as a separate message.
4. Aura's reply is read using the best available `en-IN` voice, with `en-GB`/`en` fallback. Emojis, symbols, URLs, and code blocks are removed from the spoken text.
5. Click **Stop voice** at any time to stop speech. After the reply, the microphone becomes available again; use **Stop mic** when you want to end voice input.

**Call me** and Aura's `call_user` tool ring the in-app call UI over a user-scoped WebSocket. Accept to start voice conversation. This is an **in-app voice call**, not a PSTN/SIP call to a telephone number. A real phone-number call requires an additional telephony provider and phone number; no such provider is hidden in this free app.

For server-side TTS, set `TTS_BASE_URL` to a Kokoro-compatible service exposing `POST /tts` with `{text, voice}`. The browser remains the default because it is lighter and free.

## Self-modification and safety

Aura can update its own **persona**, **accent/voice/compact preferences**, and **saved skills**. These changes are stored per user under `backend/data/profiles/` and in SQLite. Review **Settings → Skills & self-modify** to inspect or edit them.

### Request a reviewed app-code change

1. Open **Settings → Skills & self-modify**.
2. Under **Request an app code change**, describe the change in plain language, then click **Ask Aura for a reviewed diff**.
3. When Aura proposes a change, a **Proposed code change** dialog opens. Read the exact unified diff and the file path. **Nothing has changed yet.**
4. Click **Decline — keep current code** to cancel, or **Approve and apply** to authorize that exact edit. The server checks the path, diff context, and file hash again before writing.
5. Restart AuraAI after a backend edit, or refresh the browser after a frontend edit. If the file changed while you were reviewing, Aura must propose a fresh diff.

Only existing source files in the app's allowlist can be patched. New/deleted files, path traversal, symlinks, malformed hunks, shell commands, and secret changes are rejected. The model cannot write source files or execute commands itself. Source edits in Docker are inside the container; use a persistent source mount or rebuild if you want them to survive container replacement.

Do not expose the demo login or a keyless model endpoint publicly. Set `ENABLE_DEV_LOGIN=false` in production, use HTTPS, keep `SECRET_KEY` private, and put API keys in environment variables or a secret manager.

## Free cloud hosting

For an always-on `$0` host, **Oracle Cloud Infrastructure Always Free** is the selected hosting choice. Create an Always Free Arm VM only after checking the [official Oracle Always Free documentation](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) and your tenancy's current OCPU/memory/hour allowances; limits can change and account verification may be required. Do not assume that a large model can run on the VM.

For a simple managed deployment, Render or a similar service can run the included `Dockerfile`; free instances may sleep. A large Qwen model should run on separate hardware or a provider endpoint—not on a small free web VM.

### Render Free backup (configured)

[`render.yaml`](render.yaml) is a Render Blueprint for one free Docker web service with the health check at `/api/health` and every secret left to the dashboard. It is set to the `backup` role on purpose, because a free Render service has **no persistent disk**: its SQLite file is erased on every deploy, restart and sleep. The image now honours `$PORT`, and AuraAI falls back to Render's `RENDER_EXTERNAL_URL` when `PUBLIC_BASE_URL` is unset, so the first deploy gets correct OAuth redirects and secure cookies with no extra configuration. Free services sleep after 15 quiet minutes and wake on the next request, about a minute later.

### blitz.cloud (existing primary)

The existing deployment at `https://0s-4gent.prod.page` builds this repository through [`.github/workflows/blitz-cloud.yml`](.github/workflows/blitz-cloud.yml). The same `Dockerfile` works there unchanged (port 8000). A free blitz.cloud app sleeps after 30 minutes without a browser visit, and programmatic requests do **not** wake it.

### Backups and failover

[`deploy/README.md`](deploy/README.md) is the runbook: what each free host really does, how to configure Render and blitz.cloud, what breaks when you switch hosts (separate SQLite databases, per-host OAuth callbacks), and a review of the app's automatic model-provider failover.

Three different things are called "failover", and only the first is automatic without extra services:

1. **Model-provider failover** — inside the app: the next real route is tried after a quota, rate-limit, authentication or server failure, with short cooldowns per route.
2. **Manual host switch** — open the backup address directly. Each host has its own database, so conversations and plugin connections do not follow you.
3. **Automatic host failover** — needs an edge proxy in front of both hosts. [`deploy/failover/`](deploy/failover/README.md) contains an optional, untested Cloudflare Worker template for that.

`.github/workflows/deploy-check.yml` probes any list of hosts on demand and reports each one's platform, role and version from `GET /api/health`.

### Android wrapper

There is **no APK in this repository and no verified build**. [`deploy/android/README.md`](deploy/android/README.md) reviews the two options and recommends a Trusted Web Activity over a Capacitor WebView, because Android WebView has no Web Speech recognition and Google blocks sign-in inside embedded WebViews. The server side is now ready for it: PNG icons, a complete manifest, and `GET /.well-known/assetlinks.json` generated from `ANDROID_PACKAGE_NAME` and `ANDROID_SHA256_CERT_FINGERPRINT`.

### Oracle Always Free deployment

OCI-ready templates are included in [`deploy/oracle/`](deploy/oracle/README.md): a production environment example, a systemd service bound to `127.0.0.1:8000`, and a Caddy HTTPS reverse-proxy configuration. The guide covers OCI home-region quotas, DNS/security-list rules, persistent storage, Docker on Arm, and post-deployment checks.

1. Check the current [Oracle Always Free allowances](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) in your home region. The A1 Flex Arm allowance is a tenancy-wide pool, not a promise of a particular VM size or capacity.
2. Use an Always Free-eligible VM and a stable DNS name. Keep SSH restricted, allow HTTPS through the OCI security list/NSG, and do not expose app port 8000 publicly.
3. Copy `deploy/oracle/.env.production.example` to `.env`; set the exact `PUBLIC_BASE_URL=https://your-domain.example`, generate a strong `SECRET_KEY`, and keep `ENABLE_DEV_LOGIN=false` for the public deployment. Configure real Google OAuth before expecting a public sign-in path.
4. Use the included systemd/Caddy templates for a localhost-only app behind HTTPS, or build the included image for the VM architecture with `docker compose up --build`. Persist `/data` in Docker or `backend/data` in the systemd setup.
5. Verify `GET /api/health`, real Google sign-in, one real provider test/chat, one plugin read, and an in-app voice call. Docker/OCI execution remains unverified in this preparation sandbox; no large model should be expected to run on the free web VM.

### Deploy checklist

1. Push this folder to a Git repository without `.env` or `backend/data`.
2. Create the VM/service and set `PUBLIC_BASE_URL` to its public HTTPS URL.
3. Add `SECRET_KEY`, Google OAuth values, and only the model/plugin credentials you use.
4. Persist `/data` (or `backend/data` locally) so SQLite and self-modifications survive restarts.
5. Register `https://your-domain.example/api/auth/google/callback` and `https://your-domain.example/api/plugins/oauth/callback` with the relevant providers.
6. Deploy with the OCI templates or `docker compose up --build`.
7. Test `/api/health`, Gmail login, one plugin, one real model, and an in-app call.

## API overview

- `GET /api/health`, `GET /api/config`
- `POST /api/auth/demo`, `GET /api/auth/google/login`, `GET /api/auth/google/callback`
- `GET/POST /api/conversations`, `GET /api/conversations/{id}/messages`
- `POST /api/chat`, `POST /api/chat/stream` (SSE; route metadata is included)
- `GET /api/providers`, `PUT /api/providers/{key}`, `POST /api/providers/{key}/test`
- `GET /api/plugins`, `POST /api/plugins/{key}/connect`, `POST /api/plugins/{key}/disconnect`
- `POST /api/plugins/confirmations/{id}/approve`, `POST /api/plugins/confirmations/{id}/decline`
- `GET/POST /api/agents`, `PUT/DELETE /api/agents/{id}`
- `GET/PUT /api/settings`, `GET/POST /api/skills`
- `POST /api/agent/self-modify`, `POST /api/agent/call`
- `POST /api/agent/code-patch`, `POST /api/agent/code-patches/{id}/approve`, `POST /api/agent/code-patches/{id}/decline` (review-only source diffs)
- `GET /.well-known/assetlinks.json` (Android wrapper; empty until configured)
- `WS /api/ws/events`, `WS /api/ws/voice`

`GET /api/health` is the probe for every host. It does no database or network work, so a cold instance answers as soon as the process is up, and it reports `platform`, `deploy_role` (`AURAAI_DEPLOY_ROLE=primary|backup`), `public_base_url` and whether Android app links are configured.

## Project layout

```text
ai-agent-app/
├── backend/app/          # FastAPI, SQLite, auth, agent, plugins
├── backend/tests/        # offline failover and code-diff guard tests (stdlib unittest)
├── frontend/             # dependency-free PWA
├── Dockerfile            # honours $PORT; health check follows it
├── docker-compose.yml
├── render.yaml           # Render Free blueprint (backup host)
├── deploy/
│   ├── README.md         # hosts, backups, failover runbook, provider review
│   ├── oracle/           # OCI VM, systemd, and HTTPS deployment templates
│   ├── failover/         # optional Cloudflare Worker edge-failover template
│   └── android/          # Android wrapper review and TWA build path
├── .github/workflows/    # blitz.cloud build + on-demand host probe
├── run.sh
└── README.md
```

## Tests

The routing and diff-guard behaviour is covered by offline tests that need no
network, no key and no database:

```sh
.venv/bin/python -m unittest discover -s backend/tests -t backend -v
```

They script the provider calls to prove automatic failover (rate-limit, server
error, cooldown skip, manual mode, task ordering, non-retryable stop, error
reporting) and check that the review-only diff guard rejects traversal, disallowed
files, mismatched context, mismatched hunk counts and new or emptied files.
