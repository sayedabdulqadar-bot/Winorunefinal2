/**
 * API error types for the WinORune frontend.
 *
 * The rest of the app keeps receiving `APIResponse` objects (status
 * 'success' | 'error'), but the transport layer now distinguishes between
 * transient failures worth retrying (network, 429, 408, 5xx) and permanent
 * failures (4xx, auth) so callers and React Query can react appropriately.
 */

/** HTTP statuses that are worth retrying after a backoff. */
const RETRYABLE_STATUSES = new Set([408, 425, 429, 500, 502, 503, 504]);

/** Error codes mapped from backend structured error payloads. */
export type ApiErrorCode =
  | 'network_error'
  | 'timeout'
  | 'validation_error'
  | 'unauthorized'
  | 'forbidden'
  | 'not_found'
  | 'rate_limited'
  | 'server_error'
  | 'http_error'
  | 'internal_server_error'
  | 'unknown';

export class ApiError extends Error {
  readonly status?: number;
  readonly code: ApiErrorCode;
  readonly requestId?: string;
  readonly details?: unknown;
  readonly retryAfterSeconds?: number;
  readonly retryable: boolean;

  constructor(
    message: string,
    options: {
      status?: number;
      code?: ApiErrorCode;
      requestId?: string;
      details?: unknown;
      retryAfterSeconds?: number;
      retryable?: boolean;
    } = {}
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = options.status;
    this.code = options.code ?? 'unknown';
    this.requestId = options.requestId;
    this.details = options.details;
    this.retryAfterSeconds = options.retryAfterSeconds;
    this.retryable = options.retryable ?? (this.status !== undefined && RETRYABLE_STATUSES.has(this.status));
  }

  isRetryable(): boolean {
    return this.retryable;
  }
}

/** Deterministic classification of an HTTP status into an ApiErrorCode. */
export function codeForStatus(status: number): ApiErrorCode {
  switch (status) {
    case 400:
    case 422:
      return 'validation_error';
    case 401:
      return 'unauthorized';
    case 403:
      return 'forbidden';
    case 404:
      return 'not_found';
    case 429:
      return 'rate_limited';
    default:
      if (status >= 500) return 'server_error';
      return 'http_error';
  }
}

/** Delay helper with optional jitter for retry backoff. */
export function backoffDelay(attempt: number, baseMs = 500, maxMs = 5000): number {
  const delay = Math.min(baseMs * 2 ** attempt, maxMs);
  return Math.round(delay * (0.8 + Math.random() * 0.4));
}