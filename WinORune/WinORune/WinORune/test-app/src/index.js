// WinORune Test App.
//
// A deliberately fragile web app used to demo the full on-call loop:
//
//   error happens -> PagerDuty (real or mock) -> WinORune webhook
//   -> incident in dashboard -> AI analysis -> Slack notify -> YOLO remediate
//
// Run with:  npm install && npm run dev

import 'dotenv/config';
import express from 'express';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { reportError, resolveError, eventLog, isConfigured } from './pagerduty.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PORT = parseInt(process.env.APP_PORT || '4000', 10);
const SERVICE_NAME = process.env.APP_SERVICE_NAME || 'test-app';
const WINORUNE_URL = process.env.WINORUNE_URL || 'http://localhost:3000';

const app = express();
app.use(express.json());

const triggered = new Set();
const lastDedupKey = new Map();

const SUMMARY_TPL = `[${SERVICE_NAME}] %s`;

function dedupFor(type) {
  return `test-app-${type}`;
}

function severityFor(status) {
  if (status >= 500 || status === 429) return status >= 503 ? 'critical' : 'error';
  return 'warning';
}

async function notify(req, err, type) {
  const dedupKey = dedupFor(type);
  lastDedupKey.set(type, dedupKey);
  const result = await reportError({
    summary: SUMMARY_TPL.replace('%s', `${req.method} ${req.originalUrl} -> ${err.statusCode || 500} ${err.message}`),
    severity: severityFor(err.statusCode || 500),
    dedup_key: dedupKey,
    method: req.method,
    path: req.originalUrl,
    statusCode: err.statusCode || 500,
    message: err.message,
    stack: err.stack,
  });
  return { dedupKey, result };
}

app.use(express.static(path.join(__dirname, '..', 'public')));

// ------------------------------------------------ healthy routes
app.get('/health', (_req, res) => {
  res.json({ status: 'ok', service: SERVICE_NAME, uptime: process.uptime() });
});

app.get('/api/status', (_req, res) => {
  res.json({
    service: SERVICE_NAME,
    status: 'ok',
    version: '1.0.0',
    pd: { configured: isConfigured(), events_url: process.env.PD_EVENTS_URL || 'https://events.pagerduty.com/v2/enqueue' },
  });
});

let orderCount = 0;
app.get('/api/orders', (req, res) => {
  orderCount += 1;
  if (orderCount % 5 === 0) {
    const err = new Error('Database connection pool exhausted');
    err.statusCode = 504;
    throw err;
  }
  res.json({ orders: [`ORD-${1000 + orderCount}`], count: orderCount });
});

// ------------------------------------------------ events + resolve
app.get('/api/pd-events', (_req, res) => {
  res.json({ events: eventLog.slice(0, 50) });
});

app.post('/api/resolve', async (req, res) => {
  let dedupKey = req.body?.dedup_key;
  if (!dedupKey) {
    const last = [...lastDedupKey.values()].pop();
    if (!last) return res.status(400).json({ error: 'No triggered events yet' });
    dedupKey = last;
  }
  const result = await resolveError(dedupKey);
  res.json({ dedup_key: dedupKey, result });
});

// ------------------------------------------------ chaos / boom routes
const BOOM_TYPES = {
  server_down: { statusCode: 503, message: 'Server Down - instance unreachable' },
  db_timeout: { statusCode: 504, message: 'Database timeout after 30s' },
  high_error_rate: { statusCode: 500, message: 'High error rate detected (35% of requests failing)' },
  memory_leak: { statusCode: 500, message: 'Memory usage climbing - potential leak' },
  slow_response: { statusCode: 504, message: 'Slow response time - p99 at 12s' },
  suspicious_ip: { statusCode: 400, message: 'Suspicious traffic from an unknown IP' },
};

app.post('/boom', (req, res) => {
  const type = req.body?.type || 'server_down';
  const spec = BOOM_TYPES[type] || BOOM_TYPES.server_down;
  const err = new Error(spec.message);
  err.statusCode = spec.statusCode;
  err.chaosType = type;
  throw err;
});

app.get('/boom', (_req, res) => {
  res.type('html').send(`
    <html><body style="font-family:system-ui;background:#0f172a;color:#e2e8f0;padding:2rem">
      <h2>Trigger an error</h2>
      <p>Use <code>POST /boom</code> with JSON <code>{"type":"db_timeout"}</code>, or the dashboard buttons.</p>
      <p>Types: ${Object.keys(BOOM_TYPES).join(', ')}</p>
    </body></html>`);
});

app.get('/boom/:type', (req, res, next) => {
  const spec = BOOM_TYPES[req.params.type];
  if (!spec) return next();
  const err = new Error(spec.message);
  err.statusCode = spec.statusCode;
  err.chaosType = req.params.type;
  throw err;
});

// ------------------------------------------------ global error handler -> report to PagerDuty
app.use(async (err, req, res, _next) => {
  const type = err.chaosType || err.statusCode || 'generic';
  const { dedupKey, result } = await notify(req, err, type);

  if (!res.headersSent) {
    res.status(err.statusCode || 500).json({
      error: err.message,
      dedup_key: dedupKey,
      reported_to_pagerduty: Boolean(result.dedup_key),
      winorune: `${WINORUNE_URL}/incidents/INC-${dedupKey}`,
    });
  }
});

// ------------------------------------------------ 404 handler
app.use((req, res) => {
  res.status(404).json({ error: `Not found: ${req.method} ${req.originalUrl}` });
});

app.listen(PORT, () => {
  console.log('');
  console.log('=== WinORune Test App ===');
  console.log(`  App           : http://localhost:${PORT}`);
  console.log(`  Health        : http://localhost:${PORT}/health`);
  console.log(`  Error trigger : POST http://localhost:${PORT}/boom   {"type":"db_timeout"}`);
  console.log(`  Resolve       : POST http://localhost:${PORT}/api/resolve`);
  console.log(`  PD events log : http://localhost:${PORT}/api/pd-events`);
  console.log(`  PagerDuty URL : ${process.env.PD_EVENTS_URL || 'https://events.pagerduty.com/v2/enqueue'}`);
  console.log(`  Routing key   : ${process.env.PD_ROUTING_KEY ? '(set)' : '(NOT SET - mock mode expects PD_EVENTS_URL=http://localhost:9099/v2/enqueue)'}`);
  console.log('');
});