const { createHmac, randomUUID, timingSafeEqual } = require('node:crypto');
// Keep the standalone middleware usable on ordinary Node servers.
let waitUntil = () => {};
try { ({ waitUntil } = require('@vercel/functions')); }
catch (error) {
  if (error.code !== 'MODULE_NOT_FOUND' || !error.message.startsWith("Cannot find module '@vercel/functions'")) throw error;
}

const evidenceOrigin = 'https://api-change-impact.vercel.app';
const blocked = new Set([
  'authorization', 'authentication', 'proxyauthorization', 'cookie', 'setcookie', 'password',
  'passwd', 'passphrase', 'secret', 'clientsecret', 'privatekey', 'apikey', 'token', 'accesstoken',
  'refreshtoken', 'idtoken', 'credentials', 'credential', 'sessiontoken',
]);

// Also works when the standalone kit and npm package are installed separately.
const registration = Symbol.for('specferry.collectors.v1');
function register(req, service, environment, signal) {
  const keys=req[registration]??=new Set();
  const key=JSON.stringify([service,environment,signal]);
  if (keys.has(key)) return false;
  keys.add(key);
  return true;
}

async function sendBatch(url, token, body, onLimit=()=>{}) {
  let retry=0;
  for (const delay of [0, 150, 500]) {
    if (delay) await new Promise(resolve=>setTimeout(resolve,Math.max(delay,retry)));
    retry=0;
    try {
      const result = await fetch(url, {
        method: 'POST',
        headers: { authorization: 'Bearer ' + token, 'content-type': 'application/json' },
        body,
        redirect: 'manual',
        signal: AbortSignal.timeout(2500),
      });
      await result.body?.cancel().catch(() => {});
      if (result.ok) return true;
      const header=result.headers?.get('Retry-After');
      if (header) {
        retry=/^[0-9]+$/.test(header)?Number(header)*1000:Math.max(0,Date.parse(header)-Date.now())||0;
        if (retry>2500) { onLimit(Date.now()+retry); return false; }
      }
      if (result.status < 500 && result.status !== 429 && result.status !== 408) break;
    } catch {
      // Transient delivery failures get a bounded retry with the original event ID.
    }
  }
  return false;
}

function deliver(maxPending) {
  let pending = 0;
  return (url, token, event) => {
    if (pending >= maxPending) return;
    pending += 1;
    const body = JSON.stringify({ events: [event] });
    const task = sendBatch(url, token, body).then((ok) => {
      if (!ok) console.warn('API impact delivery failed');
    }).finally(() => { pending -= 1; });
    waitUntil(task);
  };
}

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
  const send = deliver(64);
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
          send(evidenceOrigin + '/v1/services/' + service + '/evidence', token, event);
        }
      } catch {
        // Observation failures must leave customer responses intact.
      }
      return original(body);
    };
    return next();
  };
}

function pseudonymousAccount(request, accountId, bounded = false, key = process.env.API_IMPACT_IDENTITY_KEY) {
  const account = accountId(request);
  if (!key || !account || (bounded && (typeof account !== 'string' || account.length > 1024))) return undefined;
  return 'acct_' + createHmac('sha256', key).update(account).digest('hex').slice(0, 40);
}

function observeAccountJson(path, fields, accountId) {
  return observeJson(path, fields, (request) => pseudonymousAccount(request, accountId));
}

function observeProbeJson(path, fields) {
  return observeJson(path, fields, (request) => {
    const key = process.env.API_IMPACT_PROBE_TOKEN;
    const supplied = request.get('x-api-impact-probe');
    if (!key || !supplied || Buffer.byteLength(supplied) !== Buffer.byteLength(key)) return undefined;
    return timingSafeEqual(Buffer.from(supplied), Buffer.from(key)) ? 'integration-probe' : undefined;
  });
}

function compile(fields) {
  if (fields === undefined) return null;
  if (!Array.isArray(fields) || fields.length > 256) throw new Error('Configure up to 256 field pointers.');
  return [...new Set(fields)].map((path) => {
    if (typeof path !== 'string' || path.length > 512 || !/^\/(?:[^~\x00-\x1f]|~[01])*$/u.test(path)) {
      throw new Error('Fields must be JSON Pointers.');
    }
    const parts = path.slice(1).split('/').map((item) => item.replace(/~1/g, '/').replace(/~0/g, '~'));
    if (parts.length > 64 || parts.some((item) => blocked.has(item.toLowerCase().replace(/[^a-z0-9]/g, '')))) {
      throw new Error('A configured field is too deep or points to credential material.');
    }
    return { path, parts };
  });
}

function fieldMatches(body, rules) {
  if (rules === null || !body || typeof body !== 'object') return null;
  let budget = 8192;
  function walk(node, path, offset, arrays) {
    if (--budget < 0) throw new Error('Observation traversal budget exhausted.');
    if (offset === path.length) return arrays;
    if (!node || typeof node !== 'object') return null;
    const name = path[offset];
    const inspect = (key, positions) => {
      const property = Object.getOwnPropertyDescriptor(node, key);
      return property && Object.hasOwn(property, 'value') && property.value !== undefined
        ? walk(property.value, path, offset + 1, positions)
        : null;
    };
    if (!Array.isArray(node)) return name === '*' ? null : inspect(name, arrays);
    const positions = [...arrays, offset];
    if (name !== '*') return /^(0|[1-9][0-9]{0,8})$/.test(name) ? inspect(name, positions) : null;
    for (let index = 0; index < node.length; index += 1) {
      if (--budget < 0) throw new Error('Observation traversal budget exhausted.');
      const match = inspect(index, positions);
      if (match) return match;
    }
    return null;
  }
  try {
    const fields = [];
    for (const rule of rules) {
      const positions = walk(body, rule.parts, 0, []);
      if (positions) fields.push({ path: rule.path, array_positions: positions });
    }
    return fields;
  } catch {
    return null;
  }
}

function windowBound(value, fallback) {
  if (value === undefined) return fallback;
  if (value instanceof Date) return value.getTime();
  return typeof value === 'string' && /(?:Z|[+-]\d\d:\d\d)$/i.test(value) ? Date.parse(value) : NaN;
}

function observeInteractionJson({
  path, method = 'GET', status = 200, accountId, environment,
  requestFields, responseFields, sampleRate = 1, observeFrom, observeUntil,
  impactUrl = evidenceOrigin, maxPending = 64,
}) {
  const endpoint = new URL(impactUrl);
  const requestRules = compile(requestFields);
  const responseRules = compile(responseFields);
  const start = windowBound(observeFrom, -Infinity);
  const end = windowBound(observeUntil, Infinity);
  if ((endpoint.protocol !== 'https:' && !(
    endpoint.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(endpoint.hostname)
  )) || endpoint.username || endpoint.password || endpoint.search || endpoint.hash
      || typeof environment !== 'string' || !/^[a-z][a-z0-9_-]{0,31}$/.test(environment) || environment === 'legacy'
      || typeof path !== 'string' || !/^\/[^\s?#\x00-\x1f\x7f]*$/.test(path) || path.length > 512
      || !/^(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS|TRACE)$/.test(method)
      || !Number.isInteger(status) || status < 200 || status > 299 || typeof accountId !== 'function'
      || (requestRules === null && responseRules === null) || !Number.isFinite(sampleRate) || sampleRate < 0 || sampleRate > 1
      || !(start < end) || !Number.isInteger(maxPending) || maxPending < 1 || maxPending > 128) {
    throw new Error('Invalid API impact interaction configuration.');
  }
  const origin = endpoint.href.replace(/\/$/, '');
  const send = deliver(maxPending);
  return (request, response, next) => {
    const service = process.env.API_IMPACT_SERVICE_ID;
    const token = process.env.API_IMPACT_INGEST_TOKEN;
    const now = Date.now();
    if (!service || !/^[A-Za-z0-9_-]{1,64}$/.test(service) || !token || request.method !== method
        || now < start || now >= end || Math.random() >= sampleRate) return next();
    if (!register(request,service,environment,'fields:'+method+':'+path+':'+status)) return next();
    const original = response.json.bind(response);
    response.json = (body) => {
      try {
        const consumer = response.statusCode === status && pseudonymousAccount(request, accountId, true);
        if (consumer) {
          const isJson = request.get('content-type')?.split(';')[0].trim().toLowerCase() === 'application/json';
          const encoding = request.get('content-encoding')?.trim().toLowerCase() || 'identity';
          const sent = isJson && encoding === 'identity' ? fieldMatches(request.body, requestRules) : null;
          const received = fieldMatches(body, responseRules);
          if (sent !== null || received !== null) {
            send(origin + '/v2/services/' + service + '/evidence', token, {
              event_id: randomUUID(), kind: 'interaction_seen', observed_at: new Date(now).toISOString(),
              consumer_id: consumer, environment, identity_kind: 'pseudonymous', source: 'express',
              method, path_template: path, status_code: status, request_fields: sent, response_fields: received,
            });
          }
        }
      } catch {
        // Observation failures leave application behavior intact.
      }
      return original(body);
    };
    return next();
  };
}

function observeRuntime({
  path, method = 'GET', environment, apiVersion, accountId, sampleRate = 1,
  impactUrl = evidenceOrigin, maxPending = 1024,
}) {
  const endpoint = new URL(impactUrl);
  const service = process.env.API_IMPACT_SERVICE_ID;
  const token = process.env.API_IMPACT_INGEST_TOKEN;
  if ((endpoint.protocol !== 'https:' && !(endpoint.protocol === 'http:' &&
      ['localhost', '127.0.0.1', '[::1]'].includes(endpoint.hostname))) ||
      endpoint.username || endpoint.password || endpoint.hash || endpoint.search ||
      !service || !/^[A-Za-z0-9_-]{1,64}$/.test(service) || !token || !/^[!-~]{16,}$/.test(token) ||
      typeof environment !== 'string' || !/^[a-z][a-z0-9_-]{0,31}$/.test(environment) ||
      typeof path !== 'string' || !/^\/[^\s?#\x00-\x1f\x7f]*$/.test(path) || path.length > 512 ||
      !/^(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS|TRACE)$/.test(method) ||
      (apiVersion !== undefined && (typeof apiVersion !== 'string' || !/^[A-Za-z0-9_.+-]{1,80}$/.test(apiVersion))) ||
      !Number.isFinite(sampleRate) || sampleRate < 0 || sampleRate > 1 ||
      !Number.isInteger(maxPending) || maxPending < 1 || maxPending > 100000) {
    throw new Error('Invalid runtime collector configuration.');
  }
  const url = impactUrl.replace(/\/+$/, '') + '/v1/services/' + service + '/telemetry';
  const queue = [];
  const stats = { queued: 0, delivered: 0, dropped: 0 };
  let pending = 0;
  let task;
  let closed = false;

  async function drain() {
    while (queue.length) {
      const events = queue.splice(0, 50);
      const ok = await sendBatch(url, token, JSON.stringify({ events }));
      pending -= events.length;
      stats[ok ? 'delivered' : 'dropped'] += events.length;
    }
    task = undefined;
  }

  function collect(request, response, next) {
    if (closed || request.method !== method || Math.random() >= sampleRate) return next();
    if (!register(request,service,environment,'runtime')) return next();
    const start = performance.now();
    let recorded = false;
    function finish(error) {
      if (recorded) return;
      recorded = true;
      if (closed || pending >= maxPending) {
        stats.dropped += 1;
        return;
      }
      let consumer;
      try {
        if (accountId) consumer = pseudonymousAccount(request, accountId, true);
      } catch {
        // A missing account mapping still permits anonymous request counts.
      }
      try {
        const status = error && !response.headersSent ? null : response.statusCode;
        if (status !== null && (!Number.isInteger(status) || status < 100 || status > 599)) {
          stats.dropped += 1;
          return;
        }
        queue.push({
          event_id: randomUUID(), service_id: service, environment, api_version: apiVersion,
          consumer_id: consumer, method, path_template: path, observed_at: new Date().toISOString(),
          status_code: status, duration_ms: performance.now() - start, sample_rate: sampleRate,
          error,
        });
        stats.queued += 1;
        pending += 1;
        if (!task) {
          task = Promise.resolve().then(drain);
          waitUntil(task);
        }
      } catch {
        if (!task) stats.dropped += 1;
      }
    }
    response.once('finish', () => finish());
    response.once('close', () => finish('connection'));
    response.once('timeout', () => finish('timeout'));
    return next();
  }
  collect.stats = () => ({ ...stats, pending });
  collect.flush = async () => { await task; };
  collect.close = async () => {
    closed = true;
    await task;
  };
  return collect;
}

module.exports = { observeAccountJson, observeProbeJson, observeInteractionJson, observeRuntime };
// Shared implementation for the packaged automatic collector and the standalone kit.
Object.defineProperty(module.exports, 'internal', { value: {
  sendBatch, waitUntil, pseudonymousAccount, compile, fieldMatches, register,
} });
