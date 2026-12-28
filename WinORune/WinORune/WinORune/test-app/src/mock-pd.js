// Local mock PagerDuty.
//
// Implements just enough of the PagerDuty Events API v2 to run the
// full WinORune loop WITHOUT a PagerDuty account:
//
//   test-app --(Events v2 /v2/enqueue)--> mock-pd --(V3 webhook)--> WinORune
//
// Run with:  npm run mock-pd
// The sample app then points PD_EVENTS_URL=http://localhost:9099/v2/enqueue

import 'dotenv/config';
import express from 'express';
import crypto from 'node:crypto';

const PORT = parseInt(process.env.MOCK_PD_PORT || '9099', 10);
const WINORUNE_WEBHOOK_URL = process.env.WINORUNE_WEBHOOK_URL || 'http://localhost:8000/webhook/pagerduty';
const SERVICE_NAME = process.env.APP_SERVICE_NAME || 'test-app';

const app = express();
app.use(express.json({ limit: '1mb' }));

const events = [];
let incidentCounter = 1;

function log(level, ...args) {
  console.log(`[mock-pd ${new Date().toISOString()}] ${level}:`, ...args);
}

function isoNow() {
  return new Date().toISOString();
}

async function forwardWebhook(eventType, incident) {
  const payload = {
    event: {
      id: `EVT-${crypto.randomUUID()}`,
      event_type: eventType,
      occurred_at: isoNow(),
      data: { incident },
    },
  };

  try {
    const response = await fetch(WINORUNE_WEBHOOK_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const body = await response.text().catch(() => '');
    log(response.ok ? 'success' : 'error',
      `forwarded ${eventType} to ${WINORUNE_WEBHOOK_URL} -> ${response.status} ${body.slice(0, 120)}`);
    return { ok: response.ok, status: response.status };
  } catch (err) {
    log('error', `failed to forward ${eventType} to ${WINORUNE_WEBHOOK_URL}: ${err.message}`);
    return { ok: false, error: err.message };
  }
}

function buildIncident(event, status, eventType) {
  const payload = event.payload || {};
  const dedup = event.dedup_key || `mock-${crypto.randomUUID()}`;
  return {
    id: `INC-${dedup}`,
    incident_number: incidentCounter++,
    title: payload.summary || `Incident for ${payload.source || SERVICE_NAME}`,
    description: payload.summary || '',
    status,
    service: { id: 'S-MOCK', name: payload.source || SERVICE_NAME, summary: payload.source || SERVICE_NAME },
    assignments: [],
    incident_key: dedup,
    dedup_key: dedup,
    severity: payload.severity || 'error',
    source: payload.source || SERVICE_NAME,
    html_url: `http://localhost:3000/incidents/INC-${dedup}`,
    created_at: isoNow(),
  };
}

// PagerDuty Events API v2 endpoint (mirrors events.pagerduty.com/v2/enqueue)
app.post('/v2/enqueue', async (req, res) => {
  const event = req.body || {};
  const routingKey = event.routing_key || '';
  const action = event.event_action || '';

  if (!routingKey || !action) {
    return res.status(400).json({
      status: 'invalid event',
      message: `Invalid event: routing_key and event_action are required (got action='${action}')`,
      errors: [{ message: 'routing_key and event_action are required' }],
    });
  }

  const entry = { ...event, received_at: isoNow() };
  events.unshift(entry);
  if (events.length > 200) events.pop();

  // Respond 202 immediately (like the real Events API), then forward asynchronously
  res.status(202).json({
    status: 'success',
    message: 'Event processed',
    dedup_key: event.dedup_key || 'mock-key',
  });

  let forwardedResult = null;
  if (action === 'trigger') {
    const incident = buildIncident(event, 'triggered', 'incident.triggered');
    forwardedResult = await forwardWebhook('incident.triggered', incident);
  } else if (action === 'resolve') {
    const incident = buildIncident(event, 'resolved', 'incident.resolved');
    forwardedResult = await forwardWebhook('incident.resolved', incident);
  } else {
    const incident = buildIncident(event, 'acknowledged', 'incident.acknowledged');
    forwardedResult = await forwardWebhook('incident.acknowledged', incident);
  }
  entry.forwarded_to = WINORUNE_WEBHOOK_URL;
  entry.forwarded_result = forwardedResult;
});

// Debug endpoints
app.get('/', (_req, res) => {
  res.type('html').send(`
    <html><body style="font-family:system-ui;background:#0f172a;color:#e2e8f0;padding:2rem">
      <h1>Mock PagerDuty</h1>
      <p>Events API: <code>POST ${reqBase()}/v2/enqueue</code></p>
      <p>Forwarding webhooks to: <code>${WINORUNE_WEBHOOK_URL}</code></p>
      <p>Events received: <strong>${events.length}</strong></p>
      <p><a href="/events" style="color:#38bdf8">View events</a></p>
    </body></html>`);
  function reqBase() {
    return `http://localhost:${PORT}`;
  }
});

app.get('/events', (_req, res) => {
  res.json({ total: events.length, webhook_url: WINORUNE_WEBHOOK_URL, events: events.slice(0, 50) });
});

app.listen(PORT, () => {
  console.log('');
  console.log('=== Mock PagerDuty ===');
  console.log(`  Events API v2 : http://localhost:${PORT}/v2/enqueue`);
  console.log(`  Future webhooks: ${WINORUNE_WEBHOOK_URL}`);
  console.log(`  Events log    : http://localhost:${PORT}/events`);
  console.log('');
  console.log('  Point the sample app at the mock in its .env:');
  console.log('    PD_EVENTS_URL=http://localhost:' + PORT + '/v2/enqueue');
  console.log('    PD_ROUTING_KEY= (any value is accepted by the mock)');
  console.log('');
});