const { createHmac, randomUUID, timingSafeEqual } = require('node:crypto');
const { waitUntil } = require('@vercel/functions');

const evidenceOrigin = 'https://api-change-impact.vercel.app';

function containsField(body, segments) {
  let current = body;
  for (const segment of segments) {
    if (!current || typeof current !== 'object' || Array.isArray(current) || !Object.hasOwn(current, segment)) {
      return false;
    }
    current = current[segment];
  }
  return current !== undefined;
}

function observeJson(path, fields, identity) {
  const segments = fields.map((field) => field.slice(1).split('/'));
  return (request, response, next) => {
    const service = process.env.API_IMPACT_SERVICE_ID;
    const token = process.env.API_IMPACT_INGEST_TOKEN;
    if (!service || !/^[A-Za-z0-9_-]{1,64}$/.test(service) || !token || request.method !== 'GET') {
      return next();
    }
    const original = response.json.bind(response);
    response.json = (body) => {
      try {
        const consumer = identity(request);
        if (consumer && response.statusCode === 200) {
          const event = {
            event_id: randomUUID(),
            kind: 'response_seen',
            observed_at: new Date().toISOString(),
            consumer_id: consumer,
            method: 'GET',
            path_template: path,
            status_code: 200,
            fields: fields.filter((_field, index) => containsField(body, segments[index])),
          };
          const delivery = fetch(evidenceOrigin + '/v1/services/' + service + '/evidence', {
            method: 'POST',
            headers: { authorization: 'Bearer ' + token, 'content-type': 'application/json' },
            body: JSON.stringify({ events: [event] }),
            redirect: 'error',
            signal: AbortSignal.timeout(2500),
          }).then(async (result) => {
            if (!result.ok) console.warn('API impact delivery returned HTTP ' + result.status);
            await result.body?.cancel();
          }).catch(() => console.warn('API impact delivery failed'));
          waitUntil(delivery);
        }
      } catch {
        // Observation failures must leave customer responses intact.
      }
      return original(body);
    };
    return next();
  };
}

function observeAccountJson(path, fields, accountId) {
  return observeJson(path, fields, (request) => {
    const key = process.env.API_IMPACT_IDENTITY_KEY;
    const account = accountId(request);
    if (!key || !account) return undefined;
    return 'acct_' + createHmac('sha256', key).update(account).digest('hex').slice(0, 40);
  });
}

function observeProbeJson(path, fields) {
  return observeJson(path, fields, (request) => {
    const key = process.env.API_IMPACT_PROBE_TOKEN;
    const supplied = request.get('x-api-impact-probe');
    if (!key || !supplied || Buffer.byteLength(supplied) !== Buffer.byteLength(key)) return undefined;
    return timingSafeEqual(Buffer.from(supplied), Buffer.from(key)) ? 'integration-probe' : undefined;
  });
}

module.exports = { observeAccountJson, observeProbeJson };
