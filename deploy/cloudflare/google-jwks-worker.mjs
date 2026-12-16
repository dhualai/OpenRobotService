const UPSTREAM = 'https://www.googleapis.com/oauth2/v3/certs';

export default {
  async fetch(request) {
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return new Response('Method Not Allowed', {
        status: 405,
        headers: {
          Allow: 'GET, HEAD',
          'Cache-Control': 'no-store',
        },
      });
    }

    try {
      const upstream = await fetch(UPSTREAM, {
        headers: { Accept: 'application/json' },
      });

      if (!upstream.ok) {
        return new Response('Upstream error', {
          status: 502,
          headers: { 'Cache-Control': 'no-store' },
        });
      }

      const body = await upstream.text();
      return new Response(request.method === 'HEAD' ? null : body, {
        status: 200,
        headers: {
          'Content-Type': 'application/json; charset=utf-8',
          'Cache-Control': 'public, max-age=300',
        },
      });
    } catch {
      return new Response('Bad Gateway', {
        status: 502,
        headers: { 'Cache-Control': 'no-store' },
      });
    }
  },
};
