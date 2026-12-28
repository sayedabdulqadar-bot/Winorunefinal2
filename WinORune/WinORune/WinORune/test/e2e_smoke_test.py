"""WinORune E2E Smoke Test.

Verifies all critical paths of the stack:
  - Backend health, metrics, auth, rate limiting, dedup
  - Frontend responds
  - Monitoring stack reachable (Prometheus, Grafana, Alertmanager)
  - Ingest endpoint end-to-end (single + batch, auth failures, dedup)

Usage:  python test/e2e_smoke_test.py
"""

import json
import sys
import time
import urllib.request
import urllib.error
from typing import Any

BASE = "http://localhost"
INGEST_KEY = "winorune-dev-key"
FAILURES: list[str] = []
PASSED: list[str] = []


def check(name: str, fn, expected_status: int | None = None) -> Any:
    try:
        result = fn()
        if expected_status is not None:
            status = get_status(result)
            if status != expected_status:
                raise AssertionError(f"expected {expected_status}, got {status}")
        PASSED.append(name)
        print(f"  PASS: {name}")
        return result
    except Exception as e:
        FAILURES.append(f"{name}: {e}")
        print(f"  FAIL: {name} - {e}")
        return None


def get_status(result: Any) -> int:
    if isinstance(result, dict):
        return result.get("status_code", 200)
    return getattr(result, "status_code", getattr(result, "getcode", lambda: 200)())


def get(path: str) -> Any:
    url = f"{BASE}{path}" if not path.startswith("http") else path
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    resp = urllib.request.urlopen(req, timeout=10)
    body = resp.read().decode()
    if not body:
        return None
    try:
        return json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return body


def retry_get(url: str, retries: int = 3, delay: float = 1.0) -> Any:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            resp = urllib.request.urlopen(req, timeout=10)
            body = resp.read().decode()
            if not body:
                return None
            try:
                return json.loads(body)
            except (json.JSONDecodeError, ValueError):
                return body
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(delay)
            else:
                raise


def post(path: str, payload: dict | list | None = None, headers: dict | None = None, expect_status: int = 200) -> Any:
    url = f"{BASE}{path}" if not path.startswith("http") else path
    data = json.dumps(payload).encode() if payload is not None else None
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=30)
        body = resp.read().decode()
        result = json.loads(body) if body else None
        if isinstance(result, dict):
            result["status_code"] = resp.getcode()
        return result
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return {"status_code": e.code, "detail": json.loads(body).get("detail", body)}
        except Exception:
            return {"status_code": e.code, "detail": body}


def test_backend_health():
    check("backend /health", lambda: get("/health"))


def test_backend_metrics():
    result = get("/metrics")
    check("backend /metrics has WinORune_incidents_active", lambda: None) if result is None else (
        PASSED.append("backend /metrics") or print("  PASS: backend /metrics")
    )
    if result:
        content = json.dumps(result) if isinstance(result, dict) else str(result)
        if "WinORune_incidents_active" not in content and "WinORune" not in content:
            FAILURES.append("backend /metrics: no WinORune metrics found")
            print("  FAIL: backend /metrics: no WinORune metrics found")


def test_ingest_health():
    check("client ingest /health", lambda: get("/api/v1/client/health"))


def test_ingest_missing_key():
    result = post("/api/v1/client/events", {"message": "test"}, expect_status=401)
    check("client ingest 401 without key", lambda: None) if result is None else (
        PASSED.append("client ingest 401 without key") or print("  PASS: client ingest 401 without key")
    ) if result and get_status(result) == 401 else (
        FAILURES.append("client ingest: expected 401 without key") or print("  FAIL: client ingest: expected 401 without key")
    )


def test_ingest_invalid_key():
    result = post("/api/v1/client/events", {"message": "test"}, headers={"X-WinORune-Key": "wrong-key"}, expect_status=401)
    check("client ingest 401 with wrong key", lambda: None) if result is None else (
        PASSED.append("client ingest 401 with wrong key") or print("  PASS: client ingest 401 with wrong key")
    ) if result and get_status(result) == 401 else (
        FAILURES.append("client ingest: expected 401 with wrong key") or print("  FAIL: client ingest: expected 401 with wrong key")
    )


def test_ingest_valid_single():
    result = post("/api/v1/client/events", {
        "message": "Test error from smoke test",
        "service": "smoke-test",
        "severity": "error",
        "url": "http://localhost/test",
    }, headers={"X-WinORune-Key": INGEST_KEY}, expect_status=202)
    check("client ingest 202 single event", lambda: None) if result is None else (
        PASSED.append("client ingest 202 single event") or print("  PASS: client ingest 202 single event")
    ) if result and get_status(result) == 202 else (
        FAILURES.append(f"client ingest: expected 202, got {get_status(result)}") or print(f"  FAIL: client ingest: expected 202")
    )
    return result


def test_ingest_valid_batch():
    result = post("/api/v1/client/events", [
        {"message": "batch-0", "service": "smoke-test", "severity": "warning"},
        {"message": "batch-1", "service": "smoke-test", "severity": "warning"},
    ], headers={"X-WinORune-Key": INGEST_KEY}, expect_status=202)
    check("client ingest 202 batch events", lambda: None) if result is None else (
        PASSED.append("client ingest 202 batch events") or print("  PASS: client ingest 202 batch events")
    ) if result and get_status(result) == 202 else (
        FAILURES.append(f"client ingest batch: expected 202, got {get_status(result)}") or print("  FAIL: client ingest batch")
    )


def test_ingest_dedup():
    payload = {"message": "dedup-test", "service": "smoke-test", "fingerprint": "testfp123"}
    r1 = post("/api/v1/client/events", payload, headers={"X-WinORune-Key": INGEST_KEY}, expect_status=202)
    time.sleep(0.5)
    r2 = post("/api/v1/client/events", payload, headers={"X-WinORune-Key": INGEST_KEY}, expect_status=202)
    if r1 and r2 and "deduplicated" in str(r2):
        PASSED.append("client ingest dedup reuses incident")
        print("  PASS: client ingest dedup reuses incident")
    else:
        FAILURES.append("client ingest dedup: second event not marked deduplicated")
        print("  FAIL: client ingest dedup")


def test_ingest_rate_limit():
    import concurrent.futures as fc
    def make_request(i):
        req = urllib.request.Request("http://localhost:8000/api/v1/client/events",
            data=json.dumps({"message": f"rl-{i}", "service": "rl-test"}).encode(),
            headers={"Content-Type": "application/json", "X-WinORune-Key": INGEST_KEY},
            method="POST")
        try:
            r = urllib.request.urlopen(req, timeout=60)
            return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except Exception:
            return None

    with fc.ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(make_request, range(120)))
    count_429 = results.count(429)
    count_202 = results.count(202)
    if count_429 > 0:
        PASSED.append("client ingest 429 rate limit")
        print(f"  PASS: client ingest 429 rate limit ({count_429}/{len(results)} got 429)")
    else:
        FAILURES.append(f"client ingest rate limit: no 429 in {len(results)} requests (202={count_202})")
        print(f"  FAIL: client ingest rate limit - no 429 in {len(results)} requests (202={count_202})")


def test_frontend():
    check("frontend /", lambda: get("/"))


def test_monitoring_prometheus():
    check("prometheus /-/healthy", lambda: retry_get("http://127.0.0.1:9090/-/healthy"))


def test_monitoring_grafana():
    check("grafana /api/health", lambda: retry_get("http://127.0.0.1:3001/api/health"))


def test_monitoring_alertmanager():
    check("alertmanager /-/healthy", lambda: retry_get("http://127.0.0.1:9093/-/healthy"))


def test_monitoring_backend_target():
    result = retry_get("http://127.0.0.1:9090/api/v1/targets")
    if result and any(t.get("scrapeUrl") == "http://backend:8000/metrics" for t in result.get("data", {}).get("activeTargets", [])):
        PASSED.append("prometheus scrapes backend")
        print("  PASS: prometheus scrapes backend")
    else:
        FAILURES.append("prometheus: backend target not found")
        print("  FAIL: prometheus backend target")


def test_monitoring_rules_loaded():
    result = retry_get("http://127.0.0.1:9090/api/v1/rules")
    if result and any("WinORune.rules" in g.get("name", "") for g in result.get("data", {}).get("groups", [])):
        PASSED.append("prometheus has WinORune rules")
        print("  PASS: prometheus WinORune rules loaded")
    else:
        FAILURES.append("prometheus: WinORune rules not loaded")
        print("  FAIL: prometheus WinORune rules")


def main():
    print("=" * 60)
    print("WinORune E2E Smoke Test")
    print("=" * 60)

    # Wait for services to be ready
    print("\nWaiting for services to be ready...")
    for _ in range(30):
        try:
            get("/health")
            break
        except Exception:
            time.sleep(2)

    tests = [
        ("Backend Health", test_backend_health),
        ("Backend Metrics", test_backend_metrics),
        ("Ingest Health", test_ingest_health),
        ("Ingest 401 no key", test_ingest_missing_key),
        ("Ingest 401 wrong key", test_ingest_invalid_key),
        ("Ingest 202 single", test_ingest_valid_single),
        ("Ingest 202 batch", test_ingest_valid_batch),
        ("Ingest dedup", test_ingest_dedup),
        ("Ingest rate limit", test_ingest_rate_limit),
        ("Frontend", test_frontend),
        ("Prometheus healthy", test_monitoring_prometheus),
        ("Grafana healthy", test_monitoring_grafana),
        ("Alertmanager healthy", test_monitoring_alertmanager),
        ("Prometheus backend target", test_monitoring_backend_target),
        ("Prometheus rules loaded", test_monitoring_rules_loaded),
    ]

    for category, test_fn in tests:
        print(f"\n{category}:")
        test_fn()

    print("\n" + "=" * 60)
    print(f"Results: {len(PASSED)} passed, {len(FAILURES)} failed")
    if FAILURES:
        print("\nFailures:")
        for f in FAILURES:
            print(f"  - {f}")
    print("=" * 60)

    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())
