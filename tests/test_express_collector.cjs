const assert = require('node:assert/strict');
const Module = require('node:module');
const { test } = require('node:test');

const jobs = [];
const load = Module._load;
Module._load = function mockVercel(name, ...args) {
  if (name === '@vercel/functions') return { waitUntil: (job) => jobs.push(job) };
  return load.call(this, name, ...args);
};
const { observeInteractionJson } = require('../integrations/express/apiImpact');
Module._load = load;

const config = {
  path: '/orders/{id}', method: 'POST', environment: 'production', accountId: () => 'actual-internal-id',
  requestFields: ['/cart/*/role', '/cart/0/role'], responseFields: ['/data/0/email', '/details/a~1b~0c'],
};

function invoke(collector, body, output) {
  const request = {
    method: 'POST',
    get: (name) => name === 'content-type' ? 'application/json' : undefined,
    body,
  };
  const response = { statusCode: 200, json: (value) => value };
  collector(request, response, () => {});
  assert.equal(response.json(output), output);
}

test('capture is field-only, bounded by pending requests, and retries preserve IDs', async (context) => {
  process.env.API_IMPACT_SERVICE_ID = 'orders';
  process.env.API_IMPACT_INGEST_TOKEN = 'express-test-collector-token';
  process.env.API_IMPACT_IDENTITY_KEY = 'express-test-pseudonym-secret';
  const requests = [];
  let release;
  const hold = new Promise((resolve) => { release = resolve; });
  context.mock.method(global, 'fetch', async (url, init) => {
    requests.push({ url, payload: JSON.parse(init.body) });
    await hold;
    return { ok: requests.length > 1, status: requests.length > 1 ? 200 : 503, body: null };
  });
  const collect = observeInteractionJson({ ...config, maxPending: 1 });
  const output = { data: [{ email: 'customer-email' }], details: { 'a/b~c': 'private-response' } };
  const request = { cart: [{ role: 'admin-value' }], password: 'private-password' };
  for (let index = 0; index < 30; index += 1) invoke(collect, request, output);
  assert.equal(jobs.length, 1);
  assert.equal(requests.length, 1);
  release();
  await Promise.all(jobs.splice(0));
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[0], requests[1]);
  assert.match(requests[0].url, /\/v2\/services\/orders\/evidence$/);
  const event = requests[0].payload.events[0];
  assert.deepEqual(event.request_fields, [
    { path: '/cart/*/role', array_positions: [1] }, { path: '/cart/0/role', array_positions: [1] },
  ]);
  assert.deepEqual(event.response_fields, [
    { path: '/data/0/email', array_positions: [1] }, { path: '/details/a~1b~0c', array_positions: [] },
  ]);
  assert.doesNotMatch(JSON.stringify(event), /actual-internal-id|customer-email|admin-value|private-response|private-password/);
  assert.throws(() => observeInteractionJson({ ...config, requestFields: ['/secret'] }), /credential/);
  invoke(observeInteractionJson({ ...config, sampleRate: 0 }), request, output);
  assert.equal(jobs.length, 0);
});

test('runtime batches template-only metadata, bounds pending work and drains retries', async (context) => {
  const { EventEmitter } = require('node:events');
  const { observeRuntime } = require('../integrations/express/apiImpact');
  process.env.API_IMPACT_SERVICE_ID = 'orders';
  process.env.API_IMPACT_INGEST_TOKEN = 'express-runtime-test-token';
  process.env.API_IMPACT_IDENTITY_KEY = 'express-runtime-pseudonym';
  const attempts = [];
  context.mock.method(global, 'fetch', async (url, init) => {
    assert.match(url, /orders\/telemetry$/);
    attempts.push(JSON.parse(init.body));
    return { ok: attempts.length > 1, status: attempts.length > 1 ? 200 : 503 };
  });
  const middleware = observeRuntime({ ...config, maxPending: 2 });
  for (const kind of ['finish', 'close', 'finish']) {
    const response = Object.assign(new EventEmitter(), { statusCode: 503 });
    middleware({ method: 'POST', url: '/orders/123?secret=private' }, response, () => {});
    response.emit(kind);
    response.emit('close');
  }
  await middleware.close();
  assert.deepEqual(attempts[0], attempts[1]);
  assert.equal(attempts[0].events[1].error, 'connection');
  assert.equal(attempts[0].events[0].status_code, 503);
  assert.deepEqual(middleware.stats(), { queued: 2, delivered: 2, dropped: 1, pending: 0 });
  assert.doesNotMatch(JSON.stringify(attempts), /actual-internal-id|private|123\?/);
});
