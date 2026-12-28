import express from 'express'
import cors from 'cors'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import dotenv from 'dotenv'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

dotenv.config({ path: path.join(__dirname, '..', '.env') })

// The control room is a thin proxy in front of the WinORune backend. A backend
// outage (or any unexpected upstream rejection) must never take this process
// down — the UI should stay up and honestly report "unreachable". Log instead
// of exiting so the operator can still see the console and reconnect.
process.on('unhandledRejection', (reason) => {
  console.error('[error-trigger-app] unhandledRejection:', reason)
})
process.on('uncaughtException', (err) => {
  console.error('[error-trigger-app] uncaughtException:', err)
})

const app = express()
app.use(express.json({ limit: '2mb' }))

app.use(
  cors({
    origin: process.env.CORS_ORIGIN || '*',
    credentials: true,
  })
)

const WINORUNE_API_BASE = process.env.WINORUNE_API_BASE || 'http://localhost:8000'
const INGEST_KEY = process.env.WINORUNE_CLIENT_INGEST_KEY || 'winorune-dev-key'
const SERVICE_NAME = process.env.APP_SERVICE_NAME || 'error-trigger-app'

// Scenario catalogue. Every entry is a *controlled simulation*: clicking a
// button generates a realistic event payload and posts it to the WinORune
// ingestion API. Nothing here exhausts real CPU/memory, deletes data, crashes
// workloads or touches a live Kubernetes cluster. `simulated` is always true
// so downstream consumers can never confuse a simulated HTTP 500 with a real
// WinORune backend failure.
//
// Categories:
//   application    — Application / HTTP errors
//   database       — Database & dependency failures
//   infrastructure — Infrastructure & deployment incidents
const DEFAULT_ERRORS = [
  // ---------------------------------------------------------------- application
  { id: 'http_400', category: 'application', label: 'HTTP 400 — Bad Request', severity: 'medium', service: 'checkout-api',
    message: 'HTTP 400 Bad Request returned by POST /api/v1/orders (malformed payload)',
    error_type: 'HTTP_400', http_status: 400,
    stack: 'BadRequestError: invalid request body\n    at validate (/app/src/orders/controller.js:54:11)\n    at Layer.handle [as handle_request] (/app/node_modules/express/lib/router/layer.js:95:5)' },
  { id: 'http_401', category: 'application', label: 'HTTP 401 — Unauthorized', severity: 'high', service: 'checkout-api',
    message: 'HTTP 401 Unauthorized spike on GET /api/v1/account (missing/expired token)',
    error_type: 'HTTP_401', http_status: 401,
    stack: 'UnauthorizedError: no bearer token provided\n    at authenticate (/app/src/auth/middleware.js:33:9)\n    at Layer.handle [as handle_request] (/app/node_modules/express/lib/router/layer.js:95:5)' },
  { id: 'http_403', category: 'application', label: 'HTTP 403 — Forbidden', severity: 'high', service: 'admin-portal',
    message: 'HTTP 403 Forbidden on DELETE /api/v1/users/42 (insufficient role)',
    error_type: 'HTTP_403', http_status: 403,
    stack: 'ForbiddenError: role "viewer" may not perform delete\n    at authorize (/app/src/auth/rbac.js:71:14)' },
  { id: 'http_404', category: 'application', label: 'HTTP 404 — Not Found', severity: 'low', service: 'storefront-web',
    message: 'HTTP 404 Not Found spike on GET /assets/app.[hash].js (stale deploy reference)',
    error_type: 'HTTP_404', http_status: 404,
    stack: 'NotFoundError: no route matched GET /assets/app.9f2c.js\n    at router.dispatch (/app/src/gateway/router.js:118:13)' },
  { id: 'http_429', category: 'application', label: 'HTTP 429 — Too Many Requests', severity: 'medium', service: 'public-api',
    message: 'HTTP 429 Too Many Requests: rate limit exceeded for api-key 8f3a… (1,200 req/min)',
    error_type: 'HTTP_429', http_status: 429,
    stack: 'RateLimitError: quota exceeded\n    at RateLimiter.consume (/app/src/limits/limiter.js:64:11)\n    at /app/src/middleware/rate-limit.js:22:7' },
  { id: 'http_500', category: 'application', label: 'HTTP 500 — Internal Server Error', severity: 'critical', service: 'checkout-api',
    message: 'HTTP 500 Internal Server Error on POST /api/v1/payments (unhandled exception)',
    error_type: 'HTTP_500', http_status: 500,
    stack: 'TypeError: Cannot read properties of undefined (reading \'amount\')\n    at chargeCard (/app/src/payments/charge.js:88:23)\n    at processTicksAndRejections (internal/process/task_queues.js:95:5)' },
  { id: 'http_502', category: 'application', label: 'HTTP 502 — Bad Gateway', severity: 'critical', service: 'api-gateway',
    message: 'HTTP 502 Bad Gateway: upstream checkout-api returned an invalid response',
    error_type: 'HTTP_502', http_status: 502,
    stack: 'BadGatewayError: invalid response from upstream 10.0.3.21:8080\n    at Proxy.onError (/app/src/gateway/proxy.js:145:19)' },
  { id: 'http_503', category: 'application', label: 'HTTP 503 — Service Unavailable', severity: 'critical', service: 'checkout-api',
    message: 'HTTP 503 Service Unavailable: no healthy upstream instances for checkout-api',
    error_type: 'HTTP_503', http_status: 503,
    stack: 'ServiceUnavailableError: all upstreams failed health checks\n    at LoadBalancer.pick (/app/src/gateway/lb.js:97:11)' },
  { id: 'http_504', category: 'application', label: 'HTTP 504 — Gateway Timeout', severity: 'high', service: 'api-gateway',
    message: 'HTTP 504 Gateway Timeout: upstream did not respond within 30s',
    error_type: 'HTTP_504', http_status: 504,
    stack: 'GatewayTimeoutError: upstream timeout after 30000ms\n    at Proxy.setTimeout (/app/src/gateway/proxy.js:203:9)' },

  // ------------------------------------------------------------------- database
  { id: 'db_connection_failure', category: 'database', label: 'Database Connection Failure', severity: 'critical', service: 'orders-api',
    message: 'Database connection failure: could not connect to postgres primary at db-primary:5432',
    error_type: 'DB_CONNECTION_FAILURE',
    stack: 'Error: connect ECONNREFUSED 10.0.2.10:5432\n    at TCPConnectWrap.afterConnect [as oncomplete] (net.js:1141:16)\n    at Pool._connect (/app/node_modules/pg-pool/index.js:117:21)' },
  { id: 'db_pool_exhaustion', category: 'database', label: 'DB Connection Pool Exhaustion', severity: 'high', service: 'orders-api',
    message: 'Connection pool exhausted: 100/100 connections in use, 48 requests waiting > 5s',
    error_type: 'DB_POOL_EXHAUSTION',
    stack: 'Error: timeout exceeded when trying to connect\n    at Pool.connect (/app/node_modules/pg-pool/index.js:340:19)\n    at async query (/app/src/db/client.js:28:18)' },
  { id: 'db_query_timeout', category: 'database', label: 'Query Timeout', severity: 'high', service: 'analytics-worker',
    message: 'Query timeout after 30s: SELECT * FROM orders WHERE created_at > $1 (seq scan)',
    error_type: 'DB_QUERY_TIMEOUT',
    stack: 'Error: query timeout\n    at QueryTimeout (/app/node_modules/pg-pool/index.js:86:17)\n    at Client.query (/app/node_modules/pg/lib/client.js:323:11)' },
  { id: 'redis_unavailable', category: 'database', label: 'Redis / Cache Unavailable', severity: 'high', service: 'session-service',
    message: 'Redis/cache unavailable: session lookups failing, falling back to database',
    error_type: 'REDIS_UNAVAILABLE',
    stack: 'ReplyError: READONLY You can\'t write against a read only replica.\n    at parseError (/app/node_modules/ioredis/built/redis/parser.js:31:11)\n    at Socket.<anonymous> (/app/node_modules/ioredis/built/Redis.js:170:31)' },
  { id: 'external_api_unavailable', category: 'database', label: 'External API Unavailable', severity: 'high', service: 'payments-service',
    message: 'External API unavailable: payment-provider returned 502 for 12 consecutive calls',
    error_type: 'EXTERNAL_API_UNAVAILABLE',
    stack: 'Error: upstream payment-provider unavailable\n    at HttpClient.request (/app/src/http/payments-client.js:72:15)\n    at async PaymentGateway.charge (/app/src/payments/gateway.js:41:22)' },
  { id: 'message_queue_backlog', category: 'database', label: 'Message Queue Backlog', severity: 'medium', service: 'order-processor',
    message: 'Message queue backlog: 45,000 messages pending on queue "orders.created" (consumer lag 18m)',
    error_type: 'MQ_BACKLOG',
    stack: 'Warning: consumer lag exceeded threshold\n    at Consumer.monitor (/app/src/queue/consumer.js:88:13)' },
  { id: 'background_worker_failure', category: 'database', label: 'Background Worker Failure', severity: 'high', service: 'email-worker',
    message: 'Background worker crashed while processing job #88213 (attempt 3/3)',
    error_type: 'WORKER_FAILURE',
    stack: 'Error: job failed after 3 attempts\n    at Worker.process (/app/src/workers/email-worker.js:64:11)\n    at processTicksAndRejections (internal/process/task_queues.js:95:5)' },

  // ------------------------------------------------------------- infrastructure
  { id: 'high_cpu', category: 'infrastructure', label: 'High CPU Utilization', severity: 'high', service: 'checkout-api',
    message: 'High CPU utilization: checkout-api pod sustained 94% CPU for 10 minutes',
    error_type: 'HIGH_CPU', metric: 'cpu_utilization',
    stack: 'Metric: container_cpu_usage 0.94 cores / 1.0 limit\n    at AlertRule.evaluate (/app/src/monitor/rules/cpu.js:41:11)' },
  { id: 'high_memory', category: 'infrastructure', label: 'High Memory Utilization', severity: 'high', service: 'checkout-api',
    message: 'High memory utilization: 92% of limit used, OOMKill risk on checkout-api',
    error_type: 'HIGH_MEMORY', metric: 'memory_utilization',
    stack: 'Metric: container_memory_working_set 1.84GiB / 2.0GiB limit\n    at AlertRule.evaluate (/app/src/monitor/rules/memory.js:38:11)' },
  { id: 'increased_latency', category: 'infrastructure', label: 'Increased API Latency', severity: 'medium', service: 'api-gateway',
    message: 'Increased API latency: p99 rose from 320ms to 2,400ms over the last hour',
    error_type: 'HIGH_LATENCY', metric: 'latency_p99',
    stack: 'Metric: http_request_duration_seconds p99 = 2.4s\n    at AlertRule.evaluate (/app/src/monitor/rules/latency.js:52:11)' },
  { id: 'k8s_pod_crash', category: 'infrastructure', label: 'Kubernetes Pod Crash', severity: 'high', service: 'checkout-api',
    message: 'Kubernetes pod crash: checkout-api-7d9f8c4b6-x2k4p terminated unexpectedly (exit code 137)',
    error_type: 'K8S_POD_CRASH', k8s_kind: 'Pod', k8s_name: 'checkout-api-7d9f8c4b6-x2k4p', namespace: 'default',
    stack: 'Event: Pod checkout-api-7d9f8c4b6-x2k4p terminated, exit code 137 (OOMKilled)\n    at Kubelet.syncPod (/var/lib/kubelet/pod_workers.go:1)' },
  { id: 'k8s_crashloop', category: 'infrastructure', label: 'Kubernetes CrashLoopBackOff', severity: 'critical', service: 'checkout-api',
    message: 'Kubernetes CrashLoopBackOff: checkout-api restarting every 12s (7 restarts)',
    error_type: 'K8S_CRASHLOOP', k8s_kind: 'Pod', k8s_name: 'checkout-api-7d9f8c4b6-x2k4p', namespace: 'default',
    stack: 'Warning: Back-off restarting failed container checkout-api\n    at Kubelet.syncPod (/var/lib/kubelet/pod_workers.go:1)' },
  { id: 'unhealthy_container', category: 'infrastructure', label: 'Unhealthy Container', severity: 'high', service: 'checkout-api',
    message: 'Unhealthy container: liveness probe failing (3 consecutive failures) on checkout-api',
    error_type: 'CONTAINER_UNHEALTHY', k8s_kind: 'Pod', k8s_name: 'checkout-api-7d9f8c4b6-x2k4p', namespace: 'default',
    stack: 'Warning: Liveness probe failed: HTTP probe failed with statuscode: 500\n    at ProbeManager.probe (/app/src/health/probe.js:29:11)' },
  { id: 'failed_deployment', category: 'infrastructure', label: 'Failed Deployment', severity: 'critical', service: 'checkout-api',
    message: 'Failed deployment: rollout "checkout-api" exceeded progress deadline (revision 42)',
    error_type: 'DEPLOYMENT_FAILED', k8s_kind: 'Deployment', k8s_name: 'checkout-api', namespace: 'default',
    stack: 'Error: rollout status: deployment "checkout-api" exceeded its progress deadline\n    at RolloutController.sync (/app/src/deploy/rollout.js:97:11)' },
  { id: 'unhealthy_service', category: 'infrastructure', label: 'Unhealthy Service', severity: 'high', service: 'checkout-api',
    message: 'Unhealthy service: kubernetes Service checkout-api has 0/3 healthy endpoints',
    error_type: 'SERVICE_UNHEALTHY', k8s_kind: 'Service', k8s_name: 'checkout-api', namespace: 'default',
    stack: 'Warning: Endpoints for service checkout-api are empty\n    at EndpointController.sync (/app/src/k8s/endpoints.js:44:13)' },
  { id: 'disk_space_warning', category: 'infrastructure', label: 'Disk-Space Warning', severity: 'medium', service: 'logging-service',
    message: 'Disk-space warning: /var/log at 91% capacity on node worker-03 (2.1GiB free)',
    error_type: 'DISK_SPACE_WARNING', metric: 'disk_free',
    stack: 'Metric: node_filesystem_avail_bytes 2.1GiB / 24GiB (91% used)\n    at AlertRule.evaluate (/app/src/monitor/rules/disk.js:33:11)' },
].map((e) => ({ ...e, simulated: true }))

const CATEGORY_META = [
  { id: 'application', label: 'Application Errors', description: 'HTTP and application-layer failures' },
  { id: 'database', label: 'Database & Dependency Failures', description: 'Datastores, caches, queues and third-party dependencies' },
  { id: 'infrastructure', label: 'Infrastructure & Deployment Incidents', description: 'Resource pressure, Kubernetes and rollout failures' },
]

app.use(express.static(path.join(__dirname)))

app.get('/', (_req, res) => {
  res.sendFile(path.join(__dirname, 'index.html'))
})

app.get('/health', (_req, res) => {
  res.json({
    ok: true,
    service: SERVICE_NAME,
    winorune_api: WINORUNE_API_BASE,
    configured: Boolean(INGEST_KEY),
  })
})

app.get('/api/errors', (_req, res) => {
  res.json({ errors: DEFAULT_ERRORS, categories: CATEGORY_META })
})

async function fetchJson(url, options) {
  const res = await fetch(url, options)
  const data = await res.json().catch(() => ({}))
  return { status: res.status, ok: res.ok, data }
}

// Backend overview: health + ai mode + pagerduty status
app.get('/api/backend-status', async (_req, res) => {
  try {
    const [health, ai] = await Promise.allSettled([
      fetchJson(`${WINORUNE_API_BASE}/health`, { headers: { 'Content-Type': 'application/json' } }),
      fetchJson(`${WINORUNE_API_BASE}/api/v1/agent/config`, { headers: { 'Content-Type': 'application/json' } }),
    ])
    res.json({
      reachable: health.status === 'fulfilled' && health.value?.ok,
      health: health.status === 'fulfilled' ? health.value.data : null,
      aiConfig: ai.status === 'fulfilled' ? ai.value.data : null,
    })
  } catch (err) {
    res.json({ reachable: false, error: String(err) })
  }
})

function buildClientEvent(errDef) {
  // Map the trigger app's 4-level severity to WinORune's ingest severity enum
  // (critical -> critical, high -> error, medium -> warning, low -> info).
  const severityMap = { critical: 'critical', high: 'error', medium: 'warning', low: 'info' }
  const metadata = {
    source: 'error-trigger-app',
    kind: errDef.id,
    category: errDef.category,
    simulated: true,
  }
  if (errDef.http_status) metadata.http_status = errDef.http_status
  if (errDef.metric) metadata.metric = errDef.metric
  if (errDef.k8s_kind) {
    metadata.k8s_kind = errDef.k8s_kind
    metadata.k8s_name = errDef.k8s_name
    metadata.namespace = errDef.namespace || 'default'
  }
  return {
    message: errDef.message,
    service: errDef.service || SERVICE_NAME,
    error_type: errDef.error_type,
    severity: severityMap[errDef.severity] || 'error',
    stack: errDef.stack,
    fingerprint: errDef.id,
    timestamp: new Date().toISOString(),
    metadata,
  }
}

app.post('/api/incidents', async (req, res) => {
  const { error_id } = req.body || {}
  const errDef = DEFAULT_ERRORS.find((e) => e.id === error_id)
  if (!errDef) return res.status(400).json({ error: 'Unknown error_id' })

  const event = buildClientEvent(errDef)

  const url = `${WINORUNE_API_BASE}/api/v1/client/events`
  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-WinORune-Key': INGEST_KEY,
      },
      body: JSON.stringify(event),
    })

    const data = await response.json().catch(() => ({}))
    if (!response.ok) return res.status(response.status).json(data)

    res.json({ ok: true, incident_id: data?.incident_id, backend: data })
  } catch (err) {
    res.status(502).json({ error: 'WinORune backend unreachable', detail: String(err) })
  }
})

// Proxy incident list so the UI can show a live monitor
app.get('/api/incidents', async (_req, res) => {
  try {
    const { status, ok, data } = await fetchJson(`${WINORUNE_API_BASE}/api/v1/incidents/?page_size=50`, {
      headers: { 'Content-Type': 'application/json' },
    })
    if (!ok) return res.status(status).json({ error: 'backend list failed', detail: data })
    res.json({ incidents: data.incidents || [] })
  } catch (err) {
    res.status(502).json({ error: 'WinORune backend unreachable', detail: String(err) })
  }
})

// Proxy incident + analysis detail so the UI can show a live monitor
app.get('/api/incidents/:id', async (req, res) => {
  const { id } = req.params
  try {
    const [incident, analysis] = await Promise.allSettled([
      fetchJson(`${WINORUNE_API_BASE}/api/v1/incidents/${id}`, { headers: { 'Content-Type': 'application/json' } }),
      fetchJson(`${WINORUNE_API_BASE}/api/v1/incidents/${id}/analysis`, { headers: { 'Content-Type': 'application/json' } }),
    ])
    res.json({
      incident: incident.status === 'fulfilled' ? incident.value.data : null,
      analysis: analysis.status === 'fulfilled' ? analysis.value.data : null,
    })
  } catch (err) {
    res.status(502).json({ error: 'WinORune backend unreachable', detail: String(err) })
  }
})

// SSE proxy: browser -> this app -> WinORune agent-logs stream
app.get('/api/logs/stream', async (req, res) => {
  const target = new URL(`${WINORUNE_API_BASE}/api/v1/agent-logs/stream`)
  target.searchParams.set('client_id', req.query.client_id || `trigger-${Date.now()}`)

  res.setHeader('Content-Type', 'text/event-stream')
  res.setHeader('Cache-Control', 'no-cache')
  res.setHeader('Connection', 'keep-alive')
  res.setHeader('X-Accel-Buffering', 'no')
  res.flushHeaders()

  let upstream
  try {
    upstream = await fetch(target, { headers: { Accept: 'text/event-stream' } })
  } catch (err) {
    res.write(`event: error\ndata: ${JSON.stringify({ message: 'WinORune backend unreachable', detail: String(err) })}\n\n`)
    return res.end()
  }

  if (!upstream.ok || !upstream.body) {
    res.write(`event: error\ndata: ${JSON.stringify({ message: 'upstream SSE failed', status: upstream.status })}\n\n`)
    return res.end()
  }

  const reader = upstream.body.getReader()
  const decoder = new TextDecoder()

  const send = ({ done, value }) => {
    if (done) return systemEnd()
    try {
      res.write(decoder.decode(value, { stream: true }))
    } catch {
      /* ignore decode errors */
    }
    return reader.read().then(send).catch(systemEnd)
  }

  let closed = false
  const systemEnd = () => {
    if (closed) return
    closed = true
    try { res.end() } catch { /* noop */ }
  }
  req.on('close', () => {
    closed = true
    reader.cancel().catch(() => {})
  })

  reader.read().then(send).catch(systemEnd)
})

const PORT = parseInt(process.env.PORT || '4100', 10)
app.listen(PORT, () => {
  console.log(`error-trigger-app listening on http://localhost:${PORT}`)
  console.log(`  → WinORune API: ${WINORUNE_API_BASE}`)
  console.log(`  → Ingest key:   ${INGEST_KEY ? '(set)' : '(NOT SET)'}`)
})