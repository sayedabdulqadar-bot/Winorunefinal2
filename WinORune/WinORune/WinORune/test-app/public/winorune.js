/*!
 * WinORune Client — v0.1.0
 *
 * Drop-in error reporter for WinORune. Install:
 *
 *   <script src="https://your-host/winorune.js"></script>
 *   <script>
 *     window.__WINORUNE__ = {
 *       key: 'YOUR_INGEST_KEY',
 *       endpoint: 'https://your-host/api/v1/client/events',
 *       service: 'my-app',
 *     };
 *   </script>
 *
 * Config may also be read from data-* attributes on the script tag:
 *   <script src="winorune.js" data-key="..." data-endpoint="..." data-service="my-app"></script>
 *
 * Captures: window.onerror, unhandledrejection, failed XHR/fetch responses.
 * Batches events, dedups by fingerprint, retries once, never throws.
 */
(function (global) {
  'use strict';

  var scriptTag = (document && document.currentScript) || null;
  function dataAttr(name) {
    return scriptTag && scriptTag.getAttribute ? scriptTag.getAttribute(name) : null;
  }

  var cfg = global.__WINORUNE__ || {};
  var config = {
    key: cfg.key || dataAttr('data-key') || 'winorune-dev-key',
    endpoint: cfg.endpoint || dataAttr('data-endpoint') || 'http://localhost:8000/api/v1/client/events',
    service: cfg.service || dataAttr('data-service') || 'default',
    maxBatch: cfg.maxBatch || 8,
    flushMs: cfg.flushMs || 2000,
    maxRetries: cfg.maxRetries || 1,
    disabled: cfg.disabled === true || dataAttr('data-disabled') === 'true',
  };

  var queue = [];
  var flushTimer = null;
  var inFlight = {}; // fingerprint -> true while a send for it is pending
  var lastResult = null;

  function hash(str) {
    var h = 0;
    if (!str) return '0';
    for (var i = 0; i < str.length; i++) {
      h = ((h << 5) - h + str.charCodeAt(i)) | 0;
    }
    return Math.abs(h).toString(36);
  }

  function fingerprintOf(evt) {
    return hash((evt.error_type || 'Error') + ':' + evt.message + ':' + (evt.url || '') + ':' + (evt.line || 0) + ':' + (evt.col || 0));
  }

  function pageUrl() {
    return global.location ? global.location.href : '';
  }

  function enqueue(evt) {
    if (config.disabled) return false;
    var fp = evt.fingerprint || fingerprintOf(evt);
    if (inFlight[fp]) return false;
    inFlight[fp] = true;
    queue.push({
      message: String(evt.message || 'Unknown error').slice(0, 2000),
      error_type: evt.error_type || 'Error',
      stack: evt.stack || null,
      url: evt.url || pageUrl(),
      service: evt.service || config.service,
      severity: evt.severity || 'error',
      fingerprint: fp,
      metadata: evt.metadata || {},
      timestamp: new Date().toISOString(),
    });
    if (queue.length >= config.maxBatch) {
      flush();
    } else if (!flushTimer) {
      flushTimer = setTimeout(flush, config.flushMs);
    }
    return true;
  }

  function takeBatch() {
    var batch = queue;
    queue = [];
    if (flushTimer) {
      clearTimeout(flushTimer);
      flushTimer = null;
    }
    return batch;
  }

  function post(batch, attempt) {
    var body = JSON.stringify(batch);
    try {
      global.fetch(config.endpoint, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-WinORune-Key': config.key,
        },
        body: body,
      })
        .then(function (res) {
          if (res.status === 401 || res.status === 403) {
            lastResult = { ok: false, status: res.status, error: 'Authentication failed - check your WinORune ingest key' };
            release(batch);
            return;
          }
          if (res.status >= 200 && res.status < 300) {
            lastResult = { ok: true, status: res.status };
            release(batch);
            return;
          }
          retryOrDrop(batch, attempt + 1, res.status);
        })
        .catch(function () {
          retryOrDrop(batch, attempt + 1, 0);
        });
    } catch (e) {
      release(batch);
      if (global.console && console.warn) console.warn('[WinORune] failed to send events:', e);
    }
  }

  function retryOrDrop(batch, attempt, status) {
    if (status === 0 && attempt <= config.maxRetries) {
      setTimeout(function () { post(batch, attempt); }, 1000 * attempt);
      return;
    }
    lastResult = { ok: false, status: status || 0, error: 'Send failed after ' + attempt + ' attempt(s)' };
    release(batch);
  }

  function release(batch) {
    for (var i = 0; i < batch.length; i++) delete inFlight[batch[i].fingerprint];
  }

  function flush() {
    if (!queue.length) return;
    if (!global.fetch) {
      release(takeBatch());
      return;
    }
    post(takeBatch(), 0);
  }

  function captureError(message, name, stack, extra) {
    enqueue({
      message: message,
      error_type: name || 'Error',
      stack: stack || null,
      severity: 'error',
      metadata: extra || {},
    });
  }

  // ----- window errors -----
  if (global.addEventListener) {
    global.addEventListener('error', function (e) {
      var target = e.target;
      if (target && target !== global && (target.src || target.href)) {
        // resource load failure (image/script/link) - no stack available
        enqueue({
          message: 'Resource load failed: ' + (target.src || target.href),
          error_type: 'ResourceError',
          severity: 'warning',
          metadata: { tag: target.tagName && target.tagName.toLowerCase() },
        });
        return;
      }
      captureError(e.message || 'Unknown error', e.error && e.error.name ? e.error.name : 'Error', e.error && e.error.stack);
    }, true);

    global.addEventListener('unhandledrejection', function (e) {
      var reason = e.reason;
      var message = reason && reason.message ? reason.message : String(reason);
      captureError('Unhandled promise rejection: ' + message, (reason && reason.name) || 'PromiseRejection', reason && reason.stack);
      if (e.preventDefault) e.preventDefault();
    }, true);
  }

  // ----- XHR failures -----
  function isIngestUrl(url) {
    return !!url && !!config.endpoint && url.indexOf(config.endpoint) === 0;
  }

  function wrapXHR() {
    var XHR = global.XMLHttpRequest;
    if (!XHR) return;
    var origOpen = XHR.prototype.open;
    XHR.prototype.open = function (method, url) {
      this.__winorune__ = { method: method, url: url };
      return origOpen.apply(this, arguments);
    };
    var origSend = XHR.prototype.send;
    XHR.prototype.send = function () {
      this.addEventListener('loadend', function () {
        var meta = this.__winorune__;
        if (meta && this.status >= 400 && !isIngestUrl(meta.url)) {
          enqueue({
            message: 'HTTP ' + this.status + ' — ' + meta.method + ' ' + meta.url,
            error_type: 'XHRError',
            url: meta.url,
            severity: this.status >= 500 ? 'critical' : 'warning',
            metadata: { status: this.status, method: meta.method },
          });
        }
      });
      return origSend.apply(this, arguments);
    };
  }

  // ----- fetch failures -----
  function wrapFetch() {
    if (!global.fetch) return;
    var origFetch = global.fetch;
    global.fetch = function (input, init) {
      return origFetch.apply(this, arguments).then(function (res) {
        if (res && res.status >= 400) {
          var url = typeof input === 'string' ? input : (input && input.url) || '';
          if (!isIngestUrl(url)) {
            enqueue({
              message: 'HTTP ' + res.status + ' — GET ' + url,
              error_type: 'FetchError',
              url: url,
              severity: res.status >= 500 ? 'critical' : 'warning',
              metadata: { status: res.status },
            });
          }
        }
        return res;
      });
    };
  }

  wrapXHR();
  wrapFetch();

  // ----- public API -----
  global.WinORune = {
    version: '0.1.0',
    sendError: function (message, opts) {
      opts = opts || {};
      return enqueue({
        message: String(message),
        error_type: opts.error_type || 'Error',
        stack: opts.stack || null,
        url: opts.url || pageUrl(),
        severity: opts.severity || 'error',
        metadata: opts.metadata || {},
      });
    },
    configure: function (next) {
      var k;
      for (k in next) {
        if (Object.prototype.hasOwnProperty.call(next, k)) config[k] = next[k];
      }
    },
    flush: flush,
    getQueueLength: function () { return queue.length; },
    getLastResult: function () { return lastResult; },
  };
})(typeof window !== 'undefined' ? window : self);