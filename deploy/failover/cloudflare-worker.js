/**
 * AuraAI edge failover — OPTIONAL TEMPLATE, NOT DEPLOYED OR TESTED.
 *
 * Put this Worker in front of two AuraAI hosts so a browser always reaches a
 * working instance: every request goes to PRIMARY, and only a connection error,
 * timeout, 502, 503 or 504 is retried once against BACKUP. Anything else (a 401,
 * a 404, a 429) is returned unchanged, because those are real answers.
 *
 * What it cannot do:
 *   - It cannot wake blitz.cloud's free plan. A Worker request is a programmatic
 *     request, so a sleeping blitz.cloud app answers "asleep". That is exactly the
 *     case this Worker falls back on, and why Render is the more useful backup.
 *   - It does not merge databases. The hosts keep separate SQLite files, so a
 *     failover lands the user on a host with different conversations and plugin
 *     connections. Use the same SECRET_KEY on both hosts so at least the session
 *     cookie validates on either one.
 *   - It is not a queue: a request that fails on both hosts is reported as an
 *     outage, never retried a third time.
 *
 * Setup, in outline:
 *   1. Own the front door on a Cloudflare zone (free plan is enough), e.g.
 *      app.example.com → Workers route.
 *   2. Set PRIMARY and BACKUP below, or better, define them as Worker variables
 *      (Settings → Variables) and read them from `env`.
 *   3. Set PUBLIC_BASE_URL=https://app.example.com on BOTH hosts, and add
 *      https://app.example.com/api/auth/google/callback and
 *      .../api/plugins/oauth/callback to every provider you use.
 *   4. Deploy the Worker, then check GET https://app.example.com/api/health.
 *
 * Cloudflare's free Workers plan allows 100,000 requests per day, which is not a
 * promise of unlimited use; re-check the current limits before relying on it.
 */

const PRIMARY = 'https://0s-4gent.prod.page';
const BACKUP = 'https://auraai.onrender.com'; // replace with your Render address
const TIMEOUT_MS = 25000; // Render can spend ~60s cold-starting; the Worker returns
                          // 504 before that, so wake the backup before a demo.

const RETRY_STATUSES = new Set([502, 503, 504]);

// A retried POST can run twice when the first attempt actually succeeded but the
// response was lost. Reads are always safe to retry. Chat is retried because the
// worst case is a duplicated message. An approved external write (email, sheet
// row, Linear issue) is never retried: a duplicate send is worse than an error.
function isRetryable(request) {
  if (['GET', 'HEAD', 'OPTIONS'].includes(request.method)) return true;
  if (request.method !== 'POST') return false;
  return !new URL(request.url).pathname.startsWith('/api/plugins/confirmations/');
}

async function attempt(request, origin) {
  const url = new URL(request.url);
  const target = new URL(url.pathname + url.search, origin);
  const init = {
    method: request.method,
    headers: request.headers,
    redirect: 'manual', // never follow a provider redirect to somewhere unexpected
    body: ['GET', 'HEAD'].includes(request.method) ? undefined : request.clone().body,
  };
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    return await fetch(target.toString(), { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

export default {
  async fetch(request, env) {
    const primary = env?.PRIMARY || PRIMARY;
    const backup = env?.BACKUP || BACKUP;
    const retryAllowed = isRetryable(request);
    let response;
    try {
      response = await attempt(request, primary);
    } catch (error) {
      if (!retryAllowed) return gatewayError('The primary AuraAI host did not answer.');
      // Network failure or timeout on the primary: try the backup once.
      return withHeader(await safeAttempt(request, backup), 'x-auraai-host', 'backup');
    }
    if (!RETRY_STATUSES.has(response.status) || !retryAllowed) {
      return withHeader(response, 'x-auraai-host', 'primary');
    }
    // The primary answered, but with "try again elsewhere".
    const retried = await safeAttempt(request, backup);
    if (retried && !RETRY_STATUSES.has(retried.status)) {
      return withHeader(retried, 'x-auraai-host', 'backup');
    }
    // Both hosts are unusable: keep the primary's answer, it is more truthful.
    return withHeader(response, 'x-auraai-host', 'primary-failed');
  },
};

async function safeAttempt(request, origin) {
  try {
    return await attempt(request, origin);
  } catch (error) {
    return new Response('Both AuraAI hosts are unreachable right now.', {
      status: 503,
      headers: { 'content-type': 'text/plain; charset=utf-8' },
    });
  }
}

function withHeader(response, name, value) {
  // A WebSocket upgrade must be returned untouched, or the socket breaks.
  if (response.status === 101 || response.webSocket) return response;
  // Responses from fetch have immutable headers, so copy to a new one.
  const copy = new Response(response.body, response);
  copy.headers.set(name, value);
  return copy;
}

function gatewayError(message) {
  return new Response(message, {
    status: 504,
    headers: { 'content-type': 'text/plain; charset=utf-8' },
  });
}
