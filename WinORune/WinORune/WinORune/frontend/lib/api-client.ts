// API client for interacting with the WinORune backend

import { 
  Incident, 
  Integration, 
  DashboardMetrics, 
  AIAgentConfig, 
  APIResponse,
  AIAction
} from './types';
import {
  ApiError,
  ApiErrorCode,
  backoffDelay,
  codeForStatus,
} from './errors';

// Use relative URL in production (nginx proxies /api to backend).
// In local development the browser must talk to the backend directly — but note
// the Next dev server strips the trailing slash on proxied list routes
// (e.g. /api/v1/incidents/ -> /api/v1/incidents -> backend 404), so the
// same-origin rewrite is NOT a reliable dev fallback. Treat every loopback
// host (localhost / 127.0.0.1 / [::1]) as development.
const LOOPBACK_HOSTS = ['localhost', '127.0.0.1', '[::1]'];
const isBrowser = typeof window !== 'undefined';
const isLoopback = isBrowser && LOOPBACK_HOSTS.includes(window.location.hostname);
const API_BASE_URL = (!isBrowser || isLoopback)
  ? (process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000')
  : ''; // Non-loopback host (LAN/production behind nginx) → same-origin

export function getBackendBaseUrl(): string {
  const LOOPBACK_HOSTS = ['localhost', '127.0.0.1', '[::1]'];
  const isBrowser = typeof window !== 'undefined';
  const isLoopback = isBrowser && LOOPBACK_HOSTS.includes(window.location.hostname);
  if (!isBrowser || isLoopback) {
    return process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';
  }
  return '';
}


// Auth removed - handled by Authentik reverse proxy

class APIClient {
  private baseURL: string;

  constructor() {
    this.baseURL = API_BASE_URL;
  }

  private async request<T>(
    endpoint: string,
    options: RequestInit = {}
  ): Promise<APIResponse<T>> {
    // Transient failures (network, timeouts, 429, 5xx) are retried with
    // exponential backoff. Permanent failures are surfaced to the caller
    // via the APIResponse error shape, enriched with status/code/requestId.
    const MAX_ATTEMPTS = options.method === 'DELETE' ? 1 : 3;
    let lastError: ApiError | null = null;

    for (let attempt = 0; attempt < MAX_ATTEMPTS; attempt++) {
      try {
        const headers: Record<string, string> = {
          'Content-Type': 'application/json',
          ...(options.headers as Record<string, string> || {}),
        };

        // Endpoints are used exactly as provided. The backend runs with
        // redirect_slashes=False, so trailing slashes must match route definitions
        // exactly: list routes use "/", item routes use "/{id}".
        const requestOptions: RequestInit = {
          ...options,
          headers,
        };

        // Default request timeout unless the caller provided their own signal.
        // Timeouts count as transient failures and are retried.
        if (!requestOptions.signal && typeof AbortSignal !== 'undefined') {
          requestOptions.signal = AbortSignal.timeout(60000);
        }

        const response = await fetch(`${this.baseURL}${endpoint}`, requestOptions);

        // Check if response is JSON
        const contentType = response.headers.get('content-type');
        let data: unknown;

        if (contentType && contentType.includes('application/json')) {
          data = await response.json();
        } else {
          // If not JSON, get the text content for debugging
          const textContent = await response.text();
          console.error('Non-JSON response received:', {
            status: response.status,
            statusText: response.statusText,
            contentType,
            content: textContent.substring(0, 200) + '...'
          });
          throw new ApiError(
            `Expected JSON response but got ${contentType || 'unknown content type'}`,
            { status: response.status, code: 'unknown', retryable: false }
          );
        }

        if (!response.ok) {
          const apiError = this.parseErrorResponse(response, data);
          if (apiError.isRetryable() && attempt < MAX_ATTEMPTS - 1) {
            lastError = apiError;
            console.warn(`Request to ${endpoint} failed (${apiError.status}), retrying...`);
            await this.retryDelay(apiError, attempt);
            continue;
          }
          console.error(`API Error ${apiError.status}:`, data);
          return this.toErrorResult(apiError);
        }

        return {
          status: 'success',
          data: data as T,
          metadata: {
            timestamp: new Date().toISOString(),
            request_id: response.headers.get('x-request-id') ?? '',
          },
        };
      } catch (error) {
        const apiError = this.toApiError(error, endpoint);
        if (apiError.isRetryable() && attempt < MAX_ATTEMPTS - 1) {
          lastError = apiError;
          console.warn(`Request to ${endpoint} failed (${apiError.message}), retrying...`);
          await this.retryDelay(apiError, attempt);
          continue;
        }
        return this.toErrorResult(apiError);
      }
    }

    return this.toErrorResult(
      lastError ?? new ApiError('API request failed unexpectedly', { code: 'unknown' })
    );
  }

  /** Convert a non-OK response into a typed ApiError, honoring retry headers. */
  private parseErrorResponse(response: Response, data: unknown): ApiError {
    const status = response.status;
    const body = (data ?? {}) as Record<string, unknown>;
    const detail = body.detail;
    const message =
      (body.message as string) ||
      (typeof detail === 'string' ? detail : undefined) ||
      `Request failed with status ${status}`;
    const requestId = body.request_id as string | undefined;
    const details = Array.isArray(detail) ? detail : (body.details as unknown);

    const rawCode = body.error as string;
    const knownCodes: ApiErrorCode[] = [
      'validation_error', 'unauthorized', 'forbidden', 'not_found',
      'rate_limited', 'server_error', 'internal_server_error', 'http_error',
    ];
    const code: ApiErrorCode = knownCodes.includes(rawCode as ApiErrorCode)
      ? (rawCode as ApiErrorCode)
      : codeForStatus(status);

    const retryAfter = response.headers.get('retry-after');
    const retryAfterSeconds = retryAfter ? parseInt(retryAfter, 10) : undefined;

    return new ApiError(message, {
      status,
      code,
      requestId,
      details,
      retryAfterSeconds,
    });
  }

  /** Wrap a thrown fetch/network/timeout error into a typed ApiError. */
  private toApiError(error: unknown, endpoint: string): ApiError {
    if (error instanceof ApiError) return error;

    const err = error as Error;
    if (err?.name === 'TimeoutError' || err?.name === 'AbortError') {
      return new ApiError(
        err?.name === 'TimeoutError'
          ? `Request to ${endpoint} timed out`
          : `Request to ${endpoint} was aborted`,
        { code: 'timeout', retryable: err?.name === 'TimeoutError' }
      );
    }
    // TypeError is thrown by fetch for network failures / CORS blocks
    if (err instanceof TypeError) {
      return new ApiError(err.message || `Network error for ${endpoint}`, {
        code: 'network_error',
        retryable: true,
      });
    }
    return new ApiError(err?.message || 'Unknown error', { code: 'unknown' });
  }

  /** Sleep between retries: Retry-After header wins, else jittered backoff. */
  private async retryDelay(error: ApiError, attempt: number): Promise<void> {
    const ms = error.retryAfterSeconds
      ? error.retryAfterSeconds * 1000
      : backoffDelay(attempt);
    await new Promise((resolve) => setTimeout(resolve, ms));
  }

  private toErrorResult(error: ApiError): APIResponse<never> {
    return {
      status: 'error',
      error: {
        message: error.message,
        code: error.code,
        details: error.details,
        requestId: error.requestId,
      },
    };
  }

  // Convenience methods
  async get<T = any>(endpoint: string, options?: RequestInit): Promise<APIResponse<T>> {
    return this.request<T>(endpoint, { ...options, method: 'GET' });
  }

  async post<T = any>(endpoint: string, data?: any, options?: RequestInit): Promise<APIResponse<T>> {
    return this.request<T>(endpoint, {
      ...options,
      method: 'POST',
      body: data ? JSON.stringify(data) : undefined,
    });
  }

  async put<T = any>(endpoint: string, data?: any, options?: RequestInit): Promise<APIResponse<T>> {
    return this.request<T>(endpoint, {
      ...options,
      method: 'PUT',
      body: data ? JSON.stringify(data) : undefined,
    });
  }

  async delete<T = any>(endpoint: string, options?: RequestInit): Promise<APIResponse<T>> {
    return this.request<T>(endpoint, { ...options, method: 'DELETE' });
  }

  // Dashboard endpoints
  async getDashboardMetrics(): Promise<APIResponse<DashboardMetrics>> {
    return this.request<DashboardMetrics>('/api/v1/dashboard/metrics');
  }

  async getDashboardStats(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/dashboard/stats');
  }

  async getActivityFeed(limit: number = 10): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/dashboard/activity-feed?limit=${limit}`);
  }

  // Incident endpoints
  async getIncidents(params?: {
    status?: string;
    severity?: string;
    limit?: number;
    offset?: number;
  }): Promise<APIResponse<{ incidents: Incident[]; total: number }>> {
    const queryParams = new URLSearchParams(params as any).toString();
    return this.request<{ incidents: Incident[]; total: number }>(`/api/v1/incidents/${queryParams ? `?${queryParams}` : ''}`);
  }

  async getIncident(id: string): Promise<APIResponse<Incident>> {
    return this.request<Incident>(`/api/v1/incidents/${id}`);
  }

  async acknowledgeIncident(id: string, user: string = 'user'): Promise<APIResponse<Incident>> {
    return this.request<Incident>(`/api/v1/incidents/${id}/acknowledge?user=${encodeURIComponent(user)}`, {
      method: 'POST',
    });
  }

  async resolveIncident(id: string, resolution: string = 'Resolved by user', user: string = 'user'): Promise<APIResponse<Incident>> {
    return this.request<Incident>(`/api/v1/incidents/${id}/resolve?resolution=${encodeURIComponent(resolution)}&user=${encodeURIComponent(user)}`, {
      method: 'POST',
    });
  }

  async triggerMockIncident(type: string): Promise<APIResponse<Incident>> {
    return this.request<Incident>('/api/v1/incidents/', {
      method: 'POST',
      body: JSON.stringify({ 
        title: `Mock ${type} incident`,
        description: `This is a mock ${type} incident for testing`,
        severity: type.includes('critical') ? 'critical' : 'high',
        service_name: 'test-service',
        alert_source: 'manual'
      }),
    });
  }

  async getIncidentTimeline(id: string): Promise<APIResponse<any[]>> {
    return this.request<any[]>(`/api/v1/incidents/${id}/timeline`);
  }

  // Remediation handling mode + audit trail (manual vs autonomous)
  async getRemediationState(id: string): Promise<APIResponse<{
    incident_id: string;
    handling_mode: 'manual' | 'autonomous' | 'unassigned';
    status: string;
    assignee: string | null;
    audit: any[];
    rollbacks: any[];
  }>> {
    return this.request(`/api/v1/incidents/${id}/remediation`);
  }

  async setRemediationMode(
    id: string,
    mode: 'manual' | 'autonomous',
    user: string = 'user',
  ): Promise<APIResponse<{ success: boolean; message: string }>> {
    return this.request(
      `/api/v1/incidents/${id}/remediation/mode?mode=${encodeURIComponent(mode)}&user=${encodeURIComponent(user)}`,
      { method: 'POST' },
    );
  }

  // AI Agent endpoints
  async getAIConfig(): Promise<APIResponse<AIAgentConfig>> {
    return this.request<AIAgentConfig>('/api/v1/agent/config');
  }

  async updateAIConfig(config: Partial<AIAgentConfig>): Promise<APIResponse<AIAgentConfig>> {
    return this.request<AIAgentConfig>('/api/v1/agent/config', {
      method: 'PUT',
      body: JSON.stringify(config),
    });
  }

  async getAgentStatus(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/agent/status');
  }

  async triggerAnalysis(incidentId: string): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/agent/analyze`, {
      method: 'POST',
      body: JSON.stringify({ incident_id: incidentId }),
    });
  }

  async executeAIAction(
    incidentId: string,
    actionId: string,
    approved: boolean
  ): Promise<APIResponse<AIAction>> {
    return this.request<AIAction>(`/api/v1/incidents/${incidentId}/actions`, {
      method: 'POST',
      body: JSON.stringify({
        action_type: 'custom',
        parameters: { ai_action_id: actionId, approved },
        automated: true,
        user: 'operator',
      }),
    });
  }

  async rollbackAction(
    incidentId: string,
    actionId: string
  ): Promise<APIResponse<AIAction>> {
    return this.rollbackAgentAction(actionId);
  }

  async emergencyStop(): Promise<APIResponse<void>> {
    return this.request<void>('/api/v1/agent/emergency-stop', {
      method: 'POST',
    });
  }

  // AI Agent Toggle endpoints
  async getAIAgentToggle(): Promise<APIResponse<{ ai_agent_enabled: boolean; message: string }>> {
    return this.request<{ ai_agent_enabled: boolean; message: string }>('/api/v1/agent/toggle');
  }

  async setAIAgentToggle(enabled: boolean): Promise<APIResponse<{ success: boolean; ai_agent_enabled: boolean; message: string }>> {
    return this.request<{ success: boolean; ai_agent_enabled: boolean; message: string }>(`/api/v1/agent/toggle?enabled=${enabled}`, {
      method: 'POST',
    });
  }

  // Safety and Risk Management endpoints
  async getSafetyConfig(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/agent/safety-config');
  }

  async updateSafetyConfig(config: any): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/agent/safety-config', {
      method: 'PUT',
      body: JSON.stringify(config),
    });
  }

  async executeDryRun(actionPlan: any[]): Promise<APIResponse<any[]>> {
    return this.request<any[]>('/api/v1/agent/dry-run', {
      method: 'POST',
      body: JSON.stringify(actionPlan),
    });
  }

  async calculateConfidence(incidentData: any): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/agent/confidence-score', {
      method: 'POST',
      body: JSON.stringify(incidentData),
    });
  }

  async assessRisk(actionType: string, actionDetails: any = {}): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/agent/risk-assessment', {
      method: 'POST',
      body: JSON.stringify({ action_type: actionType, action_details: actionDetails }),
    });
  }

  async getPendingApprovals(): Promise<APIResponse<any[]>> {
    return this.request<any[]>('/api/v1/agent/approvals/pending');
  }

  async approveAction(approvalId: string, comments: string = ''): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/agent/approvals/${approvalId}/approve`, {
      method: 'POST',
      body: JSON.stringify({ comments }),
    });
  }

  async rejectAction(approvalId: string, comments: string = ''): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/agent/approvals/${approvalId}/reject`, {
      method: 'POST',
      body: JSON.stringify({ comments }),
    });
  }

  async getActionHistory(): Promise<APIResponse<any[]>> {
    return this.request<any[]>('/api/v1/agent/action-history');
  }

  async rollbackAgentAction(actionId: string): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/agent/rollback/${actionId}`, {
      method: 'POST',
    });
  }

  async rollbackLastAction(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/agent/rollback-last', {
      method: 'POST',
    });
  }

  async getConfidenceHistory(): Promise<APIResponse<any[]>> {
    return this.request<any[]>('/api/v1/agent/confidence-history');
  }

  // Integration endpoints
  async getIntegrations(): Promise<APIResponse<Integration[]>> {
    return this.request<Integration[]>('/api/v1/integrations/');
  }

  async getIntegration(id: string): Promise<APIResponse<Integration>> {
    return this.request<Integration>(`/api/v1/integrations/${id}`);
  }

  async testIntegration(id: string): Promise<APIResponse<{ success: boolean; message: string }>> {
    return this.request<{ success: boolean; message: string }>(`/api/v1/integrations/${id}/test`, {
      method: 'POST',
    });
  }

  async updateIntegrationConfig(
    id: string,
    config: Record<string, any>
  ): Promise<APIResponse<Integration>> {
    return this.request<Integration>(`/api/v1/integrations/${id}/config`, {
      method: 'PUT',
      body: JSON.stringify(config),
    });
  }

  async toggleIntegration(id: string, enabled: boolean): Promise<APIResponse<Integration>> {
    return this.request<Integration>(`/api/v1/integrations/${id}/config`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    });
  }

  async getAISettings(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/ai');
  }

  async updateAISettings(settings: any): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/ai', {
      method: 'PUT',
      body: JSON.stringify(settings),
    });
  }

  async getAlertSettings(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/alerts');
  }

  async updateAlertSettings(settings: any): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/alerts', {
      method: 'PUT',
      body: JSON.stringify(settings),
    });
  }

  async getSecuritySettings(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/security');
  }

  async updateSecuritySettings(settings: any): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/security', {
      method: 'PUT',
      body: JSON.stringify(settings),
    });
  }

  async getAPIKeySettings(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/api-keys');
  }

  async updateAPIKeySettings(settings: any): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/api-keys', {
      method: 'PUT',
      body: JSON.stringify(settings),
    });
  }

  async testIntegrationConnection(integrationName: string): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/settings/integrations/${integrationName}/test`, {
      method: 'POST',
    });
  }

  // Analytics endpoints
  async getServiceHealth(service?: string): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/analytics/services/health');
  }

  async getPatterns(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/analytics/patterns');
  }

  // Security endpoints
  async getAuditLogs(params?: {
    start_date?: string;
    end_date?: string;
    user_id?: string;
    action_type?: string;
    limit?: number;
    offset?: number;
  }): Promise<APIResponse<any>> {
    const queryParams = new URLSearchParams(params as any).toString();
    return this.request<any>(`/api/v1/security/audit-logs${queryParams ? `?${queryParams}` : ''}`);
  }

  async getPermissions(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/security/permissions');
  }

  async updatePermissions(userId: string, permissions: string[]): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/security/permissions/${userId}`, {
      method: 'PUT',
      body: JSON.stringify({ permissions }),
    });
  }

  async rotateAPIKey(keyId: string): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/security/rotate-api-key?service=${encodeURIComponent(keyId)}`, {
      method: 'POST',
    });
  }

  // Monitoring endpoints
  async getLogs(params?: {
    level?: string;
    source?: string;
    search?: string;
    limit?: number;
  }): Promise<APIResponse<any>> {
    const queryParams = new URLSearchParams(params as any).toString();
    return this.request<any>(`/api/v1/monitoring/logs${queryParams ? `?${queryParams}` : ''}`);
  }

  async getMetrics(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/monitoring/metrics');
  }

  async getAlerts(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/monitoring/alerts/active');
  }

  // Settings endpoints
  async getSettings(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/');
  }

  async updateSettings(settings: any): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/', {
      method: 'PUT',
      body: JSON.stringify(settings),
    });
  }

  async getNotificationPreferences(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/notifications');
  }

  async updateNotificationPreferences(preferences: any): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/settings/notifications', {
      method: 'PUT',
      body: JSON.stringify(preferences),
    });
  }

  // Health check
  async healthCheck(): Promise<APIResponse<{ status: string; checks: Record<string, any> }>> {
    return this.request<{ status: string; checks: Record<string, any> }>('/health');
  }

  // Kubernetes-specific endpoints
  async discoverKubernetesContexts(): Promise<APIResponse<{ contexts: any[] }>> {
    return this.request<{ contexts: any[] }>('/api/v1/integrations/kubernetes/discover');
  }

  async testKubernetesConnection(context_name: string, namespace: string = 'default'): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/integrations/kubernetes/test', {
      method: 'POST',
      body: JSON.stringify({ context_name, namespace }),
    });
  }

  async getKubernetesConfigs(): Promise<APIResponse<{ configs: any[] }>> {
    return this.request<{ configs: any[] }>('/api/v1/integrations/kubernetes/configs');
  }

  async saveKubernetesConfig(config: {
    name: string;
    context: string;
    namespace: string;
    enable_destructive: boolean;
    kubeconfig_path?: string;
  }): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/integrations/kubernetes/configs', {
      method: 'POST',
      body: JSON.stringify(config),
    });
  }

  async updateKubernetesConfig(
    config_id: string,
    updates: Partial<{
      name: string;
      context: string;
      namespace: string;
      enable_destructive: boolean;
      enabled: boolean;
    }>
  ): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/integrations/kubernetes/configs/${config_id}`, {
      method: 'PUT',
      body: JSON.stringify(updates),
    });
  }

  async deleteKubernetesConfig(config_id: string): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/integrations/kubernetes/configs/${config_id}`, {
      method: 'DELETE',
    });
  }

  async getKubernetesHealth(): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/integrations/kubernetes/health');
  }

  async verifyKubernetesPermissions(context_name: string): Promise<APIResponse<any>> {
    return this.request<any>('/api/v1/integrations/kubernetes/verify-permissions', {
      method: 'POST',
      body: JSON.stringify({ context_name }),
    });
  }

  async getKubernetesClusterInfo(context_name: string): Promise<APIResponse<any>> {
    return this.request<any>(`/api/v1/integrations/kubernetes/cluster-info?context_name=${context_name}`);
  }
}

// Export singleton instance
export const apiClient = new APIClient();

// Export hooks for React Query
export const queryKeys = {
  dashboard: ['dashboard', 'metrics'],
  dashboardStats: ['dashboard', 'stats'],
  activityFeed: ['dashboard', 'activity'],
  incidents: (params?: any) => ['incidents', params],
  incident: (id: string) => ['incident', id],
  incidentTimeline: (id: string) => ['incident', id, 'timeline'],
  integrations: ['integrations'],
  mcpIntegrations: ['mcp-integrations'],
  availableIntegrations: ['available-integrations'],
  integration: (id: string) => ['integration', id],
  aiConfig: ['ai-agent', 'config'],
  aiAgentToggle: ['ai-agent', 'toggle'],
  agentStatus: ['ai-agent', 'status'],
  safetyConfig: ['ai-agent', 'safety-config'],
  pendingApprovals: ['ai-agent', 'approvals', 'pending'],
  actionHistory: ['ai-agent', 'action-history'],
  confidenceHistory: ['ai-agent', 'confidence-history'],
  analytics: (params?: any) => ['analytics', params],
  serviceHealth: (service?: string) => ['analytics', 'services', service],
  patterns: ['analytics', 'patterns'],
  auditLogs: (params?: any) => ['security', 'audit', params],
  permissions: ['security', 'permissions'],
  logs: (params?: any) => ['monitoring', 'logs', params],
  metrics: ['monitoring', 'metrics'],
  alerts: ['monitoring', 'alerts'],
  settings: ['settings'],
  notifications: ['settings', 'notifications'],
} as const;