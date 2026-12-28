// PagerDuty Events API v2 client for the sample app.
// Reports incidents to a real PagerDuty account or to the bundled
// local mock (see mock-pd.js) depending on PD_EVENTS_URL.

import 'dotenv/config';
import os from 'node:os';

const EVENTS_URL = process.env.PD_EVENTS_URL || 'https://events.pagerduty.com/v2/enqueue';
const ROUTING_KEY = process.env.PD_ROUTING_KEY || '';
const SERVICE_NAME = process.env.APP_SERVICE_NAME || 'test-app';

// In-memory log of events sent by this process (exposed via GET /api/pd-events)
export const eventLog = [];

function record(entry) {
  eventLog.unshift({ ...entry, at: new Date().toISOString() });
  if (eventLog.length > 100) eventLog.pop();
}

function validate(routingKey) {
  if (!routingKey) {
    const err = new Error(
      'PD_ROUTING_KEY is not set. Add it to .env (real PagerDuty) or point PD_EVENTS_URL at the local mock (mock mode).'
    );
    err.code = 'NO_ROUTING_KEY';
    return err;
  }
  if (!/^[a-fA-F0-9]{32}$/.test(routingKey)) {
    const err = new Error(
      'PD_ROUTING_KEY does not look like a PagerDuty Events API v2 routing key (expected 32 hex chars).'
    );
    err.code = 'BAD_ROUTING_KEY';
    return err;
  }
  return null;
}

export function isConfigured() {
  return Boolean(ROUTING_KEY) || EVENTS_URL.includes('localhost');
}

async function sendEvent(event_action, { summary, severity = 'error', source = SERVICE_NAME, dedup_key, custom_details = {} }) {
  const payload = { routing_key: ROUTING_KEY, event_action, payload: { summary, source, severity } };
  if (dedup_key) payload.dedup_key = dedup_key;
  if (custom_details && Object.keys(custom_details).length > 0) payload.payload.custom_details = custom_details;

  const started = Date.now();
  const response = await fetch(EVENTS_URL, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const body = await response.json().catch(() => ({}));
  const latencyMs = Date.now() - started;

  if (response.status !== 202) {
    const error = body.error?.errors?.[0]?.message || body.error || `HTTP ${response.status}`;
    record({ type: 'error', event_action, summary, severity, dedup_key, latencyMs, error });
    throw new Error(`PagerDuty returned ${response.status}: ${error}`);
  }

  record({ type: 'sent', event_action, summary, severity, dedup_key, latencyMs, status: 202 });
  return { ...body, latencyMs };
}

/**
 * Trigger a new incident/alert for an error.
 */
export async function reportError({ summary, severity = 'error', dedup_key, method, path, statusCode, message, stack }) {
  const validation = validate(ROUTING_KEY);
  if (validation) {
    record({ type: 'skipped', event_action: 'trigger', summary, severity, dedup_key, error: validation.message });
    return { skipped: true, reason: validation.message };
  }

  const custom_details = {
    method: method || 'GET',
    path: path || '/',
    http_status: statusCode || null,
    error_message: (message || '').slice(0, 2000),
    host: os.hostname(),
    component: SERVICE_NAME,
  };
  if (stack) custom_details.stack_trace = String(stack).slice(0, 8000);

  return sendEvent('trigger', { summary, severity, dedup_key, custom_details });
}

/**
 * Resolve a previously triggered alert.
 */
export async function resolveError(dedup_key) {
  const validation = validate(ROUTING_KEY);
  if (validation) {
    record({ type: 'skipped', event_action: 'resolve', dedup_key, error: validation.message });
    return { skipped: true, reason: validation.message };
  }
  return sendEvent('resolve', { summary: 'Resolved', dedup_key });
}