/**
 * Google Home Task Relay v3.2.0 - Cloud Fulfillment Worker
 *
 * Minimal proxy for Smart Home cloud fulfillment.
 * Pi is single source of truth - this worker just proxies requests.
 *
 * Environment Variables (set via wrangler secret put):
 * - PI_TUNNEL_URL: Tailscale Funnel URL (e.g., https://task-relay.tail1234.ts.net)
 * - PI_TOKEN: Authentication token (must match Pi's PI_TOKEN)
 */

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    // Handle CORS preflight
    if (request.method === 'OPTIONS') {
      return new Response(null, {
        headers: {
          'Access-Control-Allow-Origin': '*',
          'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
          'Access-Control-Allow-Headers': 'Content-Type, Authorization',
        }
      });
    }

    // Health check
    if (url.pathname === '/health') {
      return jsonResponse({
        status: 'ok',
        service: 'task-relay-cloud-fallback',
        mode: 'proxy-to-pi'
      });
    }

    // OAuth endpoints for Google Smart Home account linking
    if (url.pathname === '/auth') {
      // Simplified OAuth - redirect back with auth code
      const redirectUri = url.searchParams.get('redirect_uri');
      const state = url.searchParams.get('state');
      if (redirectUri && state) {
        const authCode = 'task-relay-auth-code';
        return Response.redirect(`${redirectUri}?code=${authCode}&state=${state}`, 302);
      }
      return jsonResponse({ error: 'Missing redirect_uri or state' }, 400);
    }

    if (url.pathname === '/token') {
      // Simplified OAuth - return tokens
      return jsonResponse({
        token_type: 'Bearer',
        access_token: `task-relay-access-${Date.now()}`,
        refresh_token: 'task-relay-refresh-token',
        expires_in: 86400
      });
    }

    // Smart Home fulfillment - proxy to Pi
    if (url.pathname === '/smarthome') {
      return proxySmartHome(request, env);
    }

    // Proxy all other requests to Pi
    return proxyToPi(request, env);
  }
};

/**
 * Proxy Smart Home requests to Pi's /smarthome endpoint
 *
 * Pi handles all Smart Home logic (SYNC, EXECUTE, QUERY, DISCONNECT).
 * This ensures single source of truth for toggle config.
 */
async function proxySmartHome(request, env) {
  if (request.method !== 'POST') {
    return jsonResponse({ error: 'Method not allowed' }, 405);
  }

  try {
    const body = await request.text();
    const piResponse = await proxyToPi(null, env, '/smarthome', 'POST', body);

    // Return Pi's response directly (already in Google Smart Home format)
    return new Response(piResponse.body, {
      status: piResponse.status,
      headers: {
        'Content-Type': 'application/json',
        'Access-Control-Allow-Origin': '*'
      }
    });
  } catch (error) {
    // Parse intent from request body to return correct error format
    let parsed;
    try { parsed = JSON.parse(body); } catch { parsed = {}; }
    const intent = parsed?.inputs?.[0]?.intent;
    const requestId = parsed?.requestId || 'error';

    if (intent === 'action.devices.SYNC') {
      return jsonResponse({
        requestId,
        payload: { agentUserId: 'task-relay-user', devices: [] }
      });
    } else {
      return jsonResponse({
        requestId,
        payload: {
          commands: [{
            ids: ['task-commands', 'task-lists'],
            status: 'ERROR',
            errorCode: 'deviceOffline'
          }]
        }
      });
    }
  }
}

/**
 * Proxy request to Pi via Tailscale Funnel
 */
async function proxyToPi(request, env, pathOverride, methodOverride, bodyOverride) {
  const tunnelUrl = env.PI_TUNNEL_URL;
  const token = env.PI_TOKEN;

  if (!tunnelUrl) {
    return jsonResponse({ error: 'PI_TUNNEL_URL not configured' }, 500);
  }

  const path = pathOverride || new URL(request.url).pathname;
  const url = `${tunnelUrl}${path}?token=${token}`;

  try {
    const response = await fetch(url, {
      method: methodOverride || request?.method || 'GET',
      headers: {
        'Content-Type': 'application/json',
        'User-Agent': 'Cloudflare-Worker'
      },
      body: bodyOverride || request?.body
    });

    return new Response(response.body, {
      status: response.status,
      headers: {
        'Content-Type': 'application/json',
        'Access-Control-Allow-Origin': '*'
      }
    });
  } catch (error) {
    return jsonResponse({ error: 'Failed to reach Pi', details: error.message }, 502);
  }
}

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      'Content-Type': 'application/json',
      'Access-Control-Allow-Origin': '*'
    }
  });
}
