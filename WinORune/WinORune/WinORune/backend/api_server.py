"""FastAPI server for webhook endpoints and API."""

import json
import logging
import os
import signal
import sys
import time
import uuid
from contextlib import asynccontextmanager

# Set UTF-8 encoding for Windows console to handle emoji characters in logs
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        # Fallback for older Python versions
        import codecs
        sys.stdout = codecs.getwriter("utf-8")(sys.stdout.detach())
        sys.stderr = codecs.getwriter("utf-8")(sys.stderr.detach())

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.oncall_agent.api import webhooks
from src.oncall_agent.api.routers import (
    # admin_integrations,  # Temporarily disabled - requires auth
    agent_logs,
    agent_router,
    alert_crud,
    alert_tracking,
    alerts_ingestion,
    analytics_router,
    api_keys,
    chaos,
    client_ingest,
    dashboard_router,
    dev_config,
    incidents_router,
    insights,
    integrations_router,
    kubernetes_agno,
    # kubernetes_improved,  # Disabled - duplicate routes with integrations_router
    monitoring_router,
    notion_activity,
    security_router,
    settings_router,
    telegram_router,
    # user_integrations,  # Temporarily disabled - requires auth
)
from src.oncall_agent.config import get_config
from src.oncall_agent.utils import get_logger, setup_logging

# Setup logging FIRST before creating any loggers
config = get_config()
setup_logging(level=config.log_level)

logger = get_logger(__name__)

# Log configuration for debugging
logger.info(f"Configuration loaded - NODE_ENV: {config.node_env}, ENVIRONMENT: {getattr(config, 'environment', 'not set')}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Handle application lifecycle events."""
    # Startup
    logger.info("Starting WinORune API Server")
    logger.info(f"API Server running on {config.api_host}:{config.api_port}")
    logger.info(f"PagerDuty integration: {'enabled' if config.pagerduty_enabled else 'disabled'}")
    logger.info(f"PagerDuty webhook secret configured: {bool(config.pagerduty_webhook_secret)}")
    try:
        from src.oncall_agent.services.telegram_notifier import get_telegram_notifier
        _tg = get_telegram_notifier()
        logger.info(
            f"Telegram notifications: {'enabled' if _tg.enabled else 'disabled'} "
            f"(token={'set' if _tg.bot_token else 'missing'}, chat={'set' if _tg.chat_id else 'missing'})"
        )
    except Exception as _tg_err:
        logger.warning(f"Could not initialize Telegram notifier: {_tg_err}")
    logger.info(f"Log level: {config.log_level}")

    # Initialize database connection
    postgres_url = config.postgres_url or config.database_url or getattr(config, 'neon_database_url', None)
    if postgres_url:
        try:
            from src.oncall_agent.services.incident_service import get_pool
            await get_pool()
            logger.info("PostgreSQL database connection pool initialized")

            # Initialize agent settings table
            from src.oncall_agent.services.agent_settings_service import init_agent_settings_table
            await init_agent_settings_table()
            logger.info("Agent settings table initialized")

            # Initialize dashboard tables for frontend data
            from src.oncall_agent.services.dashboard_sync_service import init_dashboard_tables
            await init_dashboard_tables()
            logger.info("Dashboard tables initialized")
        except Exception as e:
            logger.error(f"Failed to initialize database: {e}")
            logger.warning("Continuing without database persistence - data will be lost on restart!")
    else:
        logger.warning("No PostgreSQL URL configured - incidents will not be persisted!")

    # Initialize webhook handler
    if config.pagerduty_enabled:
        from src.oncall_agent.api.webhooks import get_agent_trigger
        trigger = await get_agent_trigger()
        logger.info("WinORune agent initialized for webhook handling")

    # Start Kubernetes MCP server if enabled
    if config.k8s_enabled and config.k8s_use_mcp_server:
        logger.info("Starting Kubernetes MCP server...")
        try:
            import asyncio
            import subprocess

            # Extract port from MCP server URL
            mcp_port = '8080'
            if config.k8s_mcp_server_url:
                parts = config.k8s_mcp_server_url.split(':')
                if len(parts) >= 3:
                    mcp_port = parts[-1]

            # Start the official MCP Kubernetes server
            env = os.environ.copy()
            env['K8S_MCP_SERVER_PORT'] = mcp_port

            # Use the kubernetes-mcp-server by manusa with HTTP port
            mcp_process = subprocess.Popen(
                ['pnpm', 'exec', 'kubernetes-mcp-server', '--http-port', mcp_port],
                env=env
            )
            app.state.mcp_process = mcp_process

            # Wait for server to start
            await asyncio.sleep(2)
            logger.info(f"Kubernetes MCP server started on port {mcp_port}")
        except Exception as e:
            logger.error(f"Failed to start Kubernetes MCP server: {e}")
            app.state.mcp_process = None

    yield

    # Shutdown
    logger.info("Shutting down WinORune API Server")

    # Close database connection
    try:
        from src.oncall_agent.services.incident_service import close_pool
        await close_pool()
        logger.info("Database connection pool closed")
    except Exception as e:
        logger.error(f"Error closing database pool: {e}")

    if config.pagerduty_enabled:
        from src.oncall_agent.api.webhooks import agent_trigger
        if agent_trigger:
            await agent_trigger.shutdown()

    # Stop MCP server if running
    if hasattr(app.state, 'mcp_process') and app.state.mcp_process:
        logger.info("Stopping Kubernetes MCP server...")
        try:
            app.state.mcp_process.terminate()
            app.state.mcp_process.wait(timeout=5)
        except:
            app.state.mcp_process.kill()


# Create FastAPI app
# NOTE: redirect_slashes=False prevents 307 redirects that cause CORS issues
# When frontend calls /api/v1/agent/config/ FastAPI would redirect to /api/v1/agent/config
# but the redirect loses the port, going to port 80 (K3s ingress) instead of 8001
app = FastAPI(
    title="WinORune API",
    description="WinORune - AI-powered incident response platform with PagerDuty integration. Sleep easy while AI takes your on-call duty.",
    version="0.1.0",
    lifespan=lifespan,
    redirect_slashes=False
)

# Add CORS middleware
# NOTE: wildcard origin ("*") + allow_credentials=True is invalid per the CORS spec
# and a security risk. In production we never combine them.
cors_origin_list = config.cors_origins.split(",") if hasattr(config, 'cors_origins') else ["http://localhost:3000"]
origins = [origin.strip() for origin in cors_origin_list if origin.strip()]
allow_credentials = True
if not origins or "*" in origins:
    allow_credentials = False
    if config.node_env == "production":
        logger.warning("CORS wildcard or empty origin list detected in production - credentials disabled")
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins if origins else ["*"],
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Add request logging middleware - MUST be added BEFORE CORS to ensure proper order
async def log_requests(request: Request, call_next):
    """Log all incoming requests for debugging."""
    # Log request details
    request_id = getattr(request.state, "request_id", None)
    logger.info(f"Incoming request: {request.method} {request.url.path} (request_id={request_id})")

    # Skip body reading for OPTIONS requests to prevent interference with CORS
    if request.method == "OPTIONS":
        response = await call_next(request)
        return response

    # Note: Auth logging removed - auth is handled by authentik reverse proxy

    # Log webhook requests in detail
    if request.url.path == "/webhook/pagerduty":
        body = await request.body()
        logger.info(f"PagerDuty webhook received: {len(body)} bytes")
        try:
            payload = json.loads(body) if body else {}
            event_type = payload.get('event', {}).get('event_type', 'unknown')
            logger.info(f"PagerDuty webhook event type: {event_type}")
        except:
            logger.info(f"PagerDuty webhook raw body: {body[:200]}...")

        # Important: Create a new request with the body we read
        from starlette.requests import Request as StarletteRequest

        async def receive():
            return {"type": "http.request", "body": body}

        request = StarletteRequest(
            scope=request.scope,
            receive=receive
        )

    response = await call_next(request)
    return response


@app.get("/")
async def root():
    """Root endpoint."""
    return {
        "service": "WinORune API",
        "version": "0.1.0",
        "status": "healthy",
        "features": {
            "pagerduty_webhooks": config.pagerduty_enabled,
            "kubernetes_integration": config.k8s_enabled,
            "telegram_notifications": bool(getattr(config, "telegram_enabled", False) or (config.telegram_bot_token and config.telegram_chat_id)),
        }
    }


@app.get("/routes")
async def list_routes():
    """List all registered routes for debugging."""
    routes = []
    for route in app.routes:
        if hasattr(route, "path") and hasattr(route, "methods"):
            routes.append({
                "path": getattr(route, "path", ""),
                "methods": list(getattr(route, "methods", set())),
                "name": getattr(route, "name", "")
            })
    return {"routes": sorted(routes, key=lambda x: x["path"])}



@app.get("/health")
async def health_check():
    """Health check endpoint."""
    health_status = {
        "status": "healthy",
        "checks": {
            "api": "ok",
            "config": "ok",
            "pagerduty_enabled": config.pagerduty_enabled,
        }
    }

    # Check database connection
    try:
        from src.oncall_agent.services.incident_service import check_database_health
        db_health = await check_database_health()
        health_status["checks"]["database"] = db_health["status"]
        if db_health.get("connected"):
            health_status["checks"]["incident_count"] = db_health.get("incident_count", 0)
        elif db_health.get("error"):
            health_status["checks"]["database_error"] = db_health["error"]
            health_status["status"] = "degraded"
    except Exception as e:
        health_status["checks"]["database"] = f"error: {str(e)}"
        health_status["status"] = "degraded"

    # Check agent if initialized
    if config.pagerduty_enabled:
        try:
            from src.oncall_agent.api.webhooks import agent_trigger
            if agent_trigger:
                queue_status = agent_trigger.get_queue_status()
                health_status["checks"]["agent"] = "ok"
                health_status["checks"]["queue_size"] = queue_status["queue_size"]

                # Check K8s MCP integration status (with timeout to avoid blocking health checks)
                if agent_trigger.agent and hasattr(agent_trigger.agent, 'mcp_integrations'):
                    k8s_integration = agent_trigger.agent.mcp_integrations.get('kubernetes')
                    if k8s_integration:
                        try:
                            import asyncio
                            # Use 3 second timeout to avoid blocking health checks
                            k8s_healthy = await asyncio.wait_for(
                                k8s_integration.health_check(),
                                timeout=3.0
                            )
                            health_status["checks"]["k8s_mcp"] = "connected" if k8s_healthy else "disconnected"
                        except asyncio.TimeoutError:
                            health_status["checks"]["k8s_mcp"] = "timeout"
                        except Exception as k8s_err:
                            health_status["checks"]["k8s_mcp"] = f"error: {str(k8s_err)}"
                    else:
                        health_status["checks"]["k8s_mcp"] = "not_configured"
                else:
                    health_status["checks"]["k8s_mcp"] = "agent_not_ready"
            else:
                health_status["checks"]["agent"] = "not_initialized"
                health_status["checks"]["k8s_mcp"] = "agent_not_initialized"
        except Exception as e:
            health_status["checks"]["agent"] = f"error: {str(e)}"
            health_status["status"] = "degraded"

    return health_status


@app.get("/metrics")
async def prometheus_metrics():
    """Prometheus metrics endpoint."""
    from src.oncall_agent.metrics import get_metrics
    return get_metrics()


@app.get("/integrations")
async def get_mcp_integrations():
    """Get MCP integration status for frontend."""
    try:
        integrations = []

        # Define all available MCP integrations
        available_mcp_integrations = {
            "kubernetes_mcp": {
                "name": "kubernetes_mcp",
                "display_name": "Kubernetes MCP",
                "description": "Kubernetes cluster management and monitoring",
                "capabilities": {
                    "context_types": ["pods", "deployments", "services", "events", "logs"],
                    "actions": ["restart_pod", "scale_deployment", "rollback_deployment", "execute_kubectl"],
                    "features": ["risk_assessment", "dry_run", "auto_approval"],
                    "execution_modes": ["direct", "dry_run", "approval_required"],
                    "risk_assessment": ["low", "medium", "high"],
                    "command_types": ["get", "describe", "logs", "version", "cluster-info", "top", "api-resources", "explain", "scale", "rollout", "restart", "label", "annotate", "set", "expose", "delete", "apply", "create", "replace", "patch", "edit", "exec", "port-forward", "proxy", "drain", "cordon", "uncordon"]
                }
            },
            "notion": {
                "name": "notion",
                "display_name": "Notion MCP",
                "description": "Notion database integration for incident documentation",
                "capabilities": {
                    "context_types": ["pages", "databases", "blocks"],
                    "actions": ["create_page", "update_page", "query_database", "search_content"],
                    "features": ["documentation", "knowledge_base", "incident_logs"],
                    "content_types": ["text", "code", "tables", "lists", "media"]
                }
            },
            "github": {
                "name": "github",
                "display_name": "GitHub MCP",
                "description": "GitHub repository and issue management",
                "capabilities": {
                    "context_types": ["repositories", "issues", "pull_requests", "commits", "actions"],
                    "actions": ["create_issue", "update_issue", "create_pr", "merge_pr", "trigger_action"],
                    "features": ["code_review", "issue_tracking", "ci_cd", "version_control"],
                    "repository_operations": ["read", "write", "admin"]
                }
            },
            "grafana": {
                "name": "grafana",
                "display_name": "Grafana MCP",
                "description": "Grafana dashboards and alerting",
                "capabilities": {
                    "context_types": ["dashboards", "panels", "alerts", "datasources"],
                    "actions": ["create_dashboard", "update_panel", "create_alert", "query_metrics"],
                    "features": ["visualization", "alerting", "monitoring", "analytics"],
                    "data_sources": ["prometheus", "influxdb", "elasticsearch", "mysql", "postgres"]
                }
            },
            "pagerduty": {
                "name": "pagerduty",
                "display_name": "PagerDuty MCP",
                "description": "PagerDuty incident management and escalation",
                "capabilities": {
                    "context_types": ["incidents", "services", "users", "schedules"],
                    "actions": ["create_incident", "update_incident", "acknowledge", "resolve"],
                    "features": ["incident_management", "escalation", "on_call", "notifications"],
                    "incident_operations": ["create", "update", "acknowledge", "resolve", "escalate"]
                }
            },
            "datadog": {
                "name": "datadog",
                "display_name": "Datadog MCP",
                "description": "Datadog monitoring and APM",
                "capabilities": {
                    "context_types": ["metrics", "logs", "traces", "dashboards", "monitors"],
                    "actions": ["query_metrics", "search_logs", "create_monitor", "update_dashboard"],
                    "features": ["monitoring", "apm", "log_management", "alerting"],
                    "data_types": ["metrics", "logs", "traces", "events"]
                }
            }
        }

        # Try to get agent instance for real status
        try:
            from src.oncall_agent.api.webhooks import agent_trigger, get_agent_trigger
            if agent_trigger and hasattr(agent_trigger, 'agent') and agent_trigger.agent:
                agent = agent_trigger.agent
            else:
                # Initialize agent if not already done
                trigger = await get_agent_trigger()
                agent = trigger.agent

            # Get real status from agent if available
            for mcp_name, mcp_info in available_mcp_integrations.items():
                try:
                    if agent and mcp_name in agent.mcp_integrations:
                        integration = agent.mcp_integrations[mcp_name]
                        is_healthy = await integration.health_check()
                        real_capabilities = await integration.get_capabilities()
                        integrations.append({
                            "name": mcp_name,
                            "display_name": mcp_info["display_name"],
                            "description": mcp_info["description"],
                            "capabilities": real_capabilities if real_capabilities else mcp_info["capabilities"],
                            "connected": is_healthy,
                            "configured": True
                        })
                    else:
                        # Show as available but not configured
                        integrations.append({
                            "name": mcp_name,
                            "display_name": mcp_info["display_name"],
                            "description": mcp_info["description"],
                            "capabilities": mcp_info["capabilities"],
                            "connected": False,
                            "configured": False
                        })
                except Exception as e:
                    logger.error(f"Error checking integration {mcp_name}: {e}")
                    integrations.append({
                        "name": mcp_name,
                        "display_name": mcp_info["display_name"],
                        "description": mcp_info["description"],
                        "capabilities": mcp_info["capabilities"],
                        "connected": False,
                        "configured": False
                    })
        except Exception as e:
            logger.error(f"Error getting agent instance: {e}")
            # Fallback: return all available integrations as not configured
            for mcp_name, mcp_info in available_mcp_integrations.items():
                integrations.append({
                    "name": mcp_name,
                    "display_name": mcp_info["display_name"],
                    "description": mcp_info["description"],
                    "capabilities": mcp_info["capabilities"],
                    "connected": False,
                    "configured": False
                })

        return {"integrations": integrations}
    except Exception as e:
        logger.error(f"Error getting MCP integrations: {e}")
        return {"integrations": []}


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Structured handler for request validation errors."""
    request_id = getattr(request.state, "request_id", None)
    logger.warning(f"Validation error (request_id={request_id}): {exc.errors()}")
    return JSONResponse(
        status_code=422,
        content={
            "error": "validation_error",
            "message": "Request validation failed",
            "details": exc.errors(),
            "request_id": request_id,
        }
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Structured handler for HTTP exceptions without leaking internals."""
    request_id = getattr(request.state, "request_id", None)
    headers = getattr(exc, "headers", None)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": "http_error",
            "message": str(exc.detail),
            "request_id": request_id,
        },
        headers=headers,
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Global exception handler - never leaks internal error details."""
    request_id = getattr(request.state, "request_id", None)
    logger.error(f"Unhandled exception (request_id={request_id}): {exc}", exc_info=True)
    content = {
        "error": "internal_server_error",
        "message": "An error occurred processing your request",
        "request_id": request_id,
    }
    if config.log_level == "DEBUG":
        content["detail"] = f"{type(exc).__name__}: {exc}"
    return JSONResponse(status_code=500, content=content)


# Include routers
# Always include core routers
app.include_router(dashboard_router, prefix="/api/v1")
app.include_router(incidents_router, prefix="/api/v1")
app.include_router(agent_router, prefix="/api/v1")
app.include_router(agent_logs.router, prefix="/api/v1")
app.include_router(integrations_router, prefix="/api/v1")
app.include_router(insights.router, prefix="/api/v1")
app.include_router(notion_activity.router, prefix="/api/v1")
app.include_router(analytics_router, prefix="/api/v1")
app.include_router(security_router, prefix="/api/v1")
app.include_router(monitoring_router, prefix="/api/v1")
app.include_router(settings_router, prefix="/api/v1")
app.include_router(alert_tracking, prefix="/api/v1")
app.include_router(alerts_ingestion, prefix="/api/v1")
app.include_router(alert_crud, prefix="/api/v1")
app.include_router(client_ingest, prefix="/api/v1")
app.include_router(telegram_router, prefix="/api/v1")
app.include_router(api_keys.router)
# app.include_router(user_integrations.router)  # Already has /api/v1 prefix - Temporarily disabled (requires auth)
# app.include_router(admin_integrations.router)  # Admin integration verification routes - Temporarily disabled (requires auth)
app.include_router(kubernetes_agno.router)  # Kubernetes Agno MCP integration
# app.include_router(kubernetes_improved.router)  # Disabled - duplicate routes with integrations_router

# Include dev config router only in development mode
if config.node_env == "development" or config.environment == "development":
    app.include_router(dev_config.router)
    app.include_router(chaos.router, prefix="/api/v1")
    logger.info("Dev config and chaos routes registered (development mode)")
else:
    logger.info(f"Dev routes not registered (node_env={config.node_env}, environment={config.environment})")

# Conditionally include webhook router
if config.pagerduty_enabled:
    app.include_router(webhooks.router)
    logger.info("PagerDuty webhook routes registered")

logger.info("All API routes registered successfully")

# Add request logging middleware AFTER routes are registered
@app.middleware("http")
async def log_requests_middleware(request: Request, call_next):
    """Log all incoming requests for debugging."""
    return await log_requests(request, call_next)


# Maximum accepted request body size (bytes). Overridable via env.
MAX_REQUEST_BODY_SIZE = int(os.environ.get("MAX_REQUEST_BODY_SIZE", 10 * 1024 * 1024))


@app.middleware("http")
async def body_size_limit_middleware(request: Request, call_next):
    """Reject requests with an oversized body via Content-Length check."""
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_REQUEST_BODY_SIZE:
                request_id = getattr(request.state, "request_id", None)
                logger.warning(
                    f"Request body too large: {content_length} bytes > {MAX_REQUEST_BODY_SIZE} "
                    f"(request_id={request_id})"
                )
                return JSONResponse(
                    status_code=413,
                    content={
                        "error": "payload_too_large",
                        "message": f"Request body exceeds {MAX_REQUEST_BODY_SIZE} bytes limit",
                        "request_id": request_id,
                    },
                )
        except ValueError:
            pass
    return await call_next(request)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Add hardening security headers to all responses."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("X-XSS-Protection", "1; mode=block")
    return response


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    """Record request metrics (count, duration, in-progress) for Prometheus."""
    from src.oncall_agent.metrics import (
        http_requests_in_progress,
        http_requests_total,
        http_request_duration,
    )

    method = request.method
    route = request.scope.get("route")
    endpoint = getattr(route, "path", None) if route is not None else None
    if endpoint is None:
        endpoint = request.url.path

    http_requests_in_progress.labels(method=method).inc()
    start_time = time.time()
    try:
        response = await call_next(request)
        http_requests_total.labels(method=method, endpoint=endpoint, status=str(response.status_code)).inc()
        return response
    except Exception:
        http_requests_total.labels(method=method, endpoint=endpoint, status="500").inc()
        raise
    finally:
        http_request_duration.labels(method=method, endpoint=endpoint).observe(time.time() - start_time)
        http_requests_in_progress.labels(method=method).dec()


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    """Attach/read a request ID, expose it on state and response headers.

    Registered last so it runs outermost: every response (including CORS
    preflight and error responses) carries the X-Request-ID header.
    """
    request_id = (
        request.headers.get("X-Request-ID")
        or request.headers.get("X-Correlation-ID")
        or uuid.uuid4().hex
    )
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response

# Mount Socket.IO application - TEMPORARILY DISABLED
# app.mount("/socket.io", socket_app)
# logger.info("Socket.IO server mounted at /socket.io")


# Reference to the running uvicorn server so signals can trigger graceful exit
_server: uvicorn.Server | None = None


def signal_handler(sig, frame):
    """Handle shutdown signals gracefully - trigger uvicorn's lifecycle shutdown."""
    logger.info(f"Received signal {sig}, initiating graceful shutdown...")
    if _server is not None:
        _server.should_exit = True
        logger.info("Graceful shutdown requested (lifespan shutdown handlers will run)")
    else:
        sys.exit(0)


def main():
    """Run the API server."""
    # Filter out ONLY WebSocket connection logs
    class WebSocketFilter(logging.Filter):
        def filter(self, record):
            # Filter out WebSocket connection messages ONLY
            msg = record.getMessage()
            if "/socket.io/" in msg and ("WebSocket" in msg or "connection" in msg):
                return False
            # Allow all other logs including PagerDuty webhooks
            return True

    # Apply filter to uvicorn access logger
    uvicorn_access = logging.getLogger("uvicorn.access")
    uvicorn_access.addFilter(WebSocketFilter())

    # Get port from environment variable or use default
    port = int(os.environ.get("PORT", config.api_port))
    workers = config.api_workers if not config.api_reload else 1

    # Reload / multi-worker modes are managed by uvicorn itself (its own
    # signal handlers already perform graceful shutdown).
    if config.api_reload or workers > 1:
        uvicorn.run(
            "api_server:app",
            host="0.0.0.0",  # Bind to all interfaces for Render
            port=port,
            reload=config.api_reload,
            workers=workers,
            log_level=config.api_log_level.lower(),
        )
        return

    # Single worker: run our own uvicorn.Server so signals can set
    # should_exit=True and let the lifespan shutdown handlers run.
    global _server
    uvicorn_config = uvicorn.Config(
        "api_server:app",
        host="0.0.0.0",
        port=port,
        log_level=config.api_log_level.lower(),
    )
    _server = uvicorn.Server(uvicorn_config)
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    _server.run()


if __name__ == "__main__":
    main()
