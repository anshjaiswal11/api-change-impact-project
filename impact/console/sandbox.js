// Fixed synthetic identities in an isolated workspace. Never derive a target from a URL.
export const tenant = '/v3/tenants/sandbox';
export const runtime = tenant + '/runtime';
export const service = '/v2/services/orders';
export const scope = 'service_id=orders&environment=sandbox';
export const route = '/orders/{id}';

export function spec(candidate) {
  const properties = { id: { type: 'string' } };
  if (!candidate) properties.tracking_code = { type: 'string' };
  const schema = { type: 'object', properties };
  return {
    openapi: '3.0.3', info: { title: 'Orders API', version: candidate ? '2.0' : '1.0' },
    paths: { [route]: {
      parameters: [{ name: 'id', in: 'path', required: true, schema: { type: 'string' } }],
      get: { responses: { 200: {
      description: 'Order', content: { 'application/json': { schema } }
    } } } } }
  };
}

export async function simulate(call, mode) {
  const now = Date.now();
  const events = [];
  const routes = [route, '/items', '/shipments'];
  // One stable baseline and one candidate. Spread observations across the ten minutes.
  for (let i = 0; i < 480; i++) {
    const slot = i % 6;
    const affected = i >= 240 && slot === 0;
    const slow = affected && mode !== 'healthy';
    events.push({
      event_id: crypto.randomUUID(), environment: 'sandbox', method: 'GET',
      consumer_id: ['atlas', 'nova', 'orbit', 'nova', 'atlas', 'orbit'][slot],
      path_template: routes[slot % 3], status_code: affected && mode === 'errors' && i % 12 === 0 ? 503 : 200,
      duration_ms: (slow ? 770 + (i * 13 % 260) : 60 + (i * 17 % 59)) + Math.floor(i / 24) % 5 * 6,
      api_version: i < 240 ? 'v1' : 'v2',
      observed_at: new Date(now - 599000 + i * 1245).toISOString()
    });
  }
  const data = await call('/v1/services/orders/telemetry', 'ingest', { events });
  const evaluation = await call(runtime + '/evaluate?' + scope, 'admin', {});
  return `${data.inserted} test requests added. ${evaluation.anomalies.length} anomalies detected in this evaluation.`;
}
