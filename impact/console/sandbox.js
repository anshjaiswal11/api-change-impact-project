// Configure only from validated same-origin credentials. Keep the original file format working.
export let tenant, runtime, service, scope, serviceId, environment;
export function selectEnvironment(value) {
  environment = value;
  scope = 'service_id=' + serviceId + '&environment=' + value;
}
export function configure(keys) {
  const legacy = keys.workspace === 'orders-sandbox' && !keys.tenant_id && !keys.service_id;
  if (!legacy && (!/^trial_[a-f0-9]{32}$/.test(keys.tenant_id) || !/^svc_[a-f0-9]{32}$/.test(keys.service_id) ||
      !/^[a-z0-9][a-z0-9_-]{2,39}$/.test(keys.workspace) || typeof keys.demo !== 'boolean')) {
    throw new Error('Choose a valid workspace backup for this site.');
  }
  serviceId = legacy ? 'orders' : keys.service_id;
  tenant = '/v3/tenants/' + (legacy ? 'sandbox' : keys.tenant_id);
  runtime = tenant + '/runtime';
  service = '/v2/services/' + serviceId;
  selectEnvironment(keys.demo === false ? 'production' : 'sandbox');
  return legacy;
}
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
  const data = await call('/v1/services/'+serviceId+'/telemetry', 'ingest', { events });
  const evaluation = await call(runtime + '/evaluate?' + scope, 'admin', {});
  return `${data.inserted} test requests added. ${evaluation.anomalies.length} anomalies detected in this evaluation.`;
}
