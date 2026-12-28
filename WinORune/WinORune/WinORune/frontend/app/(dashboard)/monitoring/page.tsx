'use client';

import { useState, useEffect, useRef, useCallback } from 'react';
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  CardDescription,
} from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Progress } from '@/components/ui/progress';
import {
  Activity,
  AlertCircle,
  BarChart3,
  Bot,
  CheckCircle,
  Database,
  Download,
  Info,
  Loader2,
  Maximize2,
  Minimize2,
  Pause,
  Play,
  Plug,
  RefreshCw,
  Server,
  ShieldAlert,
  ShieldCheck,
  Terminal as TerminalIcon,
  Zap,
} from 'lucide-react';
import { format } from 'date-fns';
import { toast } from 'sonner';

type LogLevelName = 'info' | 'warning' | 'error' | 'debug' | 'critical';

interface MonitorLog {
  id: string;
  timestamp: string;
  level: LogLevelName;
  source: string;
  message: string;
  incidentId?: string | null;
  stage?: string | null;
  actionType?: string | null;
  progress?: number | null;
}

interface BackendMetric {
  name: string;
  value: number | string;
  unit: string;
}

interface SystemStatusData {
  status: 'healthy' | 'degraded' | 'critical';
  components: Record<string, string>;
  metrics?: Array<{ name: string; value: number; unit: string }>;
  alerts?: Array<{ id: string | number; severity: string; message: string; timestamp?: string }>;
}

interface ActiveAlert {
  id: string | number;
  name: string;
  severity: string;
  service?: string;
  status?: string;
  triggered_at?: string;
}

interface ActiveAlertsData {
  alerts: ActiveAlert[];
  total: number;
  by_severity: { critical: number; warning: number; info: number };
}

const LOG_LEVELS: Record<LogLevelName, { color: string; bgColor: string; icon: typeof Info }> = {
  info: { color: 'text-blue-600', bgColor: 'bg-blue-50', icon: Info },
  warning: { color: 'text-yellow-600', bgColor: 'bg-yellow-50', icon: AlertCircle },
  error: { color: 'text-red-600', bgColor: 'bg-red-50', icon: AlertCircle },
  critical: { color: 'text-red-700', bgColor: 'bg-red-100', icon: ShieldAlert },
  debug: { color: 'text-gray-600', bgColor: 'bg-gray-50', icon: Info },
};

const METRIC_LABELS: Record<string, string> = {
  active_incidents: 'Active Incidents',
  total_incidents: 'Total Incidents',
  resolved_today: 'Resolved Today',
  database_healthy: 'Database',
  integrations_configured: 'Integrations',
  agent_log_buffer_size: 'Log Buffer',
};

function getApiBase(): string {
  if (typeof window === 'undefined') return '';
  const host = window.location.hostname;
  if (host === 'localhost' || host === '127.0.0.1') {
    return process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';
  }
  return '';
}

function normalizeLog(raw: any, seq: number): MonitorLog | null {
  if (!raw || typeof raw.message !== 'string') return null;
  const rawLevel = String(raw.level || 'INFO').toUpperCase();
  let level: LogLevelName = 'info';
  if (rawLevel === 'ALERT' || rawLevel === 'CRITICAL') level = 'critical';
  else if (rawLevel === 'ERROR') level = 'error';
  else if (rawLevel === 'WARNING') level = 'warning';
  else if (rawLevel === 'DEBUG') level = 'debug';

  const source = (raw.source || raw.integration || raw.action_type || 'agent').replace(/^[-_]+$/, 'agent');

  return {
    id: raw.id || `${raw.timestamp || Date.now()}-${seq}`,
    timestamp: raw.timestamp || new Date().toISOString(),
    level,
    source,
    message: raw.message,
    incidentId: raw.incident_id || raw.context?.incident_id || null,
    stage: raw.stage || raw.context?.stage || null,
    actionType: raw.action_type || null,
    progress: typeof raw.progress === 'number' ? raw.progress : null,
  };
}

function humanize(value: string): string {
  return value
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

function metricStatus(name: string, value: number | string): 'healthy' | 'warning' | 'neutral' {
  if (name === 'database_healthy') return String(value) === 'true' ? 'healthy' : 'warning';
  if (name === 'active_incidents') return Number(value) > 0 ? 'warning' : 'healthy';
  return 'neutral';
}

function metricValue(name: string, value: number | string): string {
  if (name === 'database_healthy') return String(value) === 'true' ? 'Healthy' : 'Down';
  return String(value);
}

function metricPercent(name: string, value: number | string): number {
  if (name === 'database_healthy') return String(value) === 'true' ? 100 : 0;
  const num = Number(value);
  if (name === 'agent_log_buffer_size') return Math.min(100, Math.round((num / 1000) * 100));
  return Math.min(100, num);
}

function getMetricIcon(name: string) {
  switch (name) {
    case 'active_incidents':
      return AlertCircle;
    case 'total_incidents':
      return Server;
    case 'resolved_today':
      return CheckCircle;
    case 'database_healthy':
      return Database;
    case 'integrations_configured':
      return Plug;
    default:
      return Activity;
  }
}

const METRIC_SCALES: Record<string, number> = {
  active_incidents: 20,
  total_incidents: 100,
  resolved_today: 50,
  integrations_configured: 6,
  agent_log_buffer_size: 1000,
};

export default function MonitoringPage() {
  const [isLiveMode, setIsLiveMode] = useState(true);
  const [isConnected, setIsConnected] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [selectedLogLevel, setSelectedLogLevel] = useState<string>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [logs, setLogs] = useState<MonitorLog[]>([]);
  const [systemMetrics, setSystemMetrics] = useState<BackendMetric[]>([]);
  const [status, setStatus] = useState<SystemStatusData | null>(null);
  const [alerts, setAlerts] = useState<ActiveAlertsData | null>(null);
  const [activeTab, setActiveTab] = useState('logs');
  const [k8sStatus, setK8sStatus] = useState<any>(null);
  const [clusters, setClusters] = useState<any[]>([]);
  const [k8sLoading, setK8sLoading] = useState(false);
  const logsEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!isLiveMode) {
      setLogs([]);
      setSystemMetrics([]);
      setStatus(null);
      setAlerts(null);
      return;
    }

    let disposed = false;
    let eventSource: EventSource | null = null;
    let retryTimer: number | undefined;

    const connectStream = () => {
      if (disposed) return;
      const base = getApiBase();
      eventSource = new EventSource(`${base}/api/v1/monitoring/logs/stream`);

      eventSource.onopen = () => {
        if (!disposed) setIsConnected(true);
      };

      eventSource.onmessage = (event) => {
        if (disposed || !event.data) return;
        try {
          const payload = JSON.parse(event.data);
          if (payload?.type === 'heartbeat') return;
          const raw = payload?.data || payload;
          const log = normalizeLog(raw, Date.now());
          if (log) {
            setLogs((prev) => [...prev.slice(-399), log as MonitorLog]);
          }
        } catch { }
      };

      eventSource.onerror = () => {
        if (disposed) return;
        setIsConnected(false);
        eventSource?.close();
        retryTimer = window.setTimeout(connectStream, 5000);
      };
    };

    fetch(`${getApiBase()}/api/v1/monitoring/logs?limit=300`)
      .then((res) => (res.ok ? res.json() : { logs: [] }))
      .then((data) => {
        if (disposed) return;
        const history = (data.logs || [])
          .map((entry: any, index: number) => normalizeLog(entry, index))
          .filter(Boolean)
          .slice(-300);
        setLogs(history);
      })
      .catch(() => { });

    const loadSnapshots = async () => {
      if (disposed) return;
      try {
        const [metricsRes, statusRes, alertsRes] = await Promise.all([
          fetch(`${getApiBase()}/api/v1/monitoring/metrics`),
          fetch(`${getApiBase()}/api/v1/monitoring/status`),
          fetch(`${getApiBase()}/api/v1/monitoring/alerts/active`),
        ]);
        if (disposed) return;
        if (metricsRes.ok) {
          const data = await metricsRes.json();
          if (Array.isArray(data.metrics)) setSystemMetrics(data.metrics);
        }
        if (statusRes.ok) {
          const data = await statusRes.json();
          if (data.components) setStatus(data);
        }
        if (alertsRes.ok) {
          const data = await alertsRes.json();
          if (Array.isArray(data.alerts)) setAlerts(data);
        }
      } catch { }
    };

    loadSnapshots();
    const snapshotTimer = window.setInterval(loadSnapshots, 10000);
    connectStream();

    return () => {
      disposed = true;
      eventSource?.close();
      if (retryTimer) window.clearTimeout(retryTimer);
      window.clearInterval(snapshotTimer);
    };
  }, [isLiveMode]);

  useEffect(() => {
    if (isLiveMode && logsEndRef.current) {
      logsEndRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [logs, isLiveMode]);

  const loadK8s = useCallback(async () => {
    setK8sLoading(true);
    try {
      const base = getApiBase();
      const [statusRes, clustersRes] = await Promise.all([
        fetch(`${base}/api/v1/kubernetes/agno/agent-status`).then((res) => (res.ok ? res.json() : null)),
        fetch(`${base}/api/v1/kubernetes/agno/clusters`).then((res) => (res.ok ? res.json() : [])).catch(() => []),
      ]);
      setK8sStatus(statusRes);
      setClusters(Array.isArray(clustersRes) ? clustersRes : []);
    } catch { }
    setK8sLoading(false);
  }, []);

  useEffect(() => {
    if (activeTab === 'kubernetes') loadK8s();
  }, [activeTab, loadK8s]);

  const filteredLogs = logs.filter((log) => {
    if (selectedLogLevel !== 'all' && log.level !== selectedLogLevel) return false;
    if (searchQuery && !log.message.toLowerCase().includes(searchQuery.toLowerCase())) return false;
    return true;
  });

  const aiActivities = logs
    .filter((log) => log.stage || log.actionType)
    .slice()
    .reverse();

  const exportLogs = () => {
    const content = filteredLogs
      .map((log) => `[${log.timestamp}] [${log.level.toUpperCase()}] [${log.source}] ${log.message}`)
      .join('\n');
    const blob = new Blob([content], { type: 'text/plain' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `winorune-logs-${format(new Date(), 'yyyy-MM-dd-HHmmss')}.txt`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    toast.success('Logs exported', { description: `${filteredLogs.length} log entries` });
  };

  const totalAlerts = alerts?.total ?? 0;
  const componentNames = status ? Object.keys(status.components) : [];

  return (
    <section className={`flex-1 ${isFullscreen ? 'fixed inset-0 z-50 bg-white' : 'p-4 lg:p-8'}`}>
      <div className="space-y-6 h-full flex flex-col">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-2xl font-bold">Live Monitoring</h1>
            <p className="text-muted-foreground mt-1">
              Real-time system logs, metrics, and AI activity from the on-call agent
            </p>
          </div>
          <div className="flex items-center gap-4">
            <Badge variant={isConnected ? 'default' : 'destructive'}>
              <span className={`mr-2 h-2 w-2 rounded-full ${isConnected ? 'bg-white' : 'bg-red-200'}`}></span>
              {isConnected ? 'Streaming Live' : 'Reconnecting'}
            </Badge>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setIsLiveMode(!isLiveMode)}
              aria-label={isLiveMode ? 'Pause live monitoring' : 'Resume live monitoring'}
            >
              {isLiveMode ? (
                <>
                  <Pause className="h-4 w-4 mr-2" />
                  Pause
                </>
              ) : (
                <>
                  <Play className="h-4 w-4 mr-2" />
                  Resume
                </>
              )}
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setIsFullscreen(!isFullscreen)}
              aria-label={isFullscreen ? 'Exit fullscreen' : 'Enter fullscreen'}
            >
              {isFullscreen ? (
                <Minimize2 className="h-4 w-4" />
              ) : (
                <Maximize2 className="h-4 w-4" />
              )}
            </Button>
          </div>
        </div>

        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-6">
          {systemMetrics.length === 0 ? (
            Array.from({ length: 6 }).map((_, index) => (
              <Card key={index} className="p-4">
                <div className="space-y-3">
                  <div className="h-4 w-24 bg-gray-200 animate-pulse rounded" />
                  <div className="h-7 w-16 bg-gray-200 animate-pulse rounded" />
                </div>
              </Card>
            ))
          ) : (
            systemMetrics.slice(0, 6).map((metric) => {
              const statusKind = metricStatus(metric.name, metric.value);
              const Icon = getMetricIcon(metric.name);
              return (
                <Card key={metric.name} className="p-4">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <Icon className="h-4 w-4" />
                      <span className="text-sm font-medium">
                        {METRIC_LABELS[metric.name] || humanize(metric.name)}
                      </span>
                    </div>
                    <Badge
                      variant={statusKind === 'warning' ? 'destructive' : statusKind === 'healthy' ? 'default' : 'secondary'}
                      className="h-2 w-2 p-0"
                    />
                  </div>
                  <div className="mt-2">
                    <span className="text-2xl font-bold">{metricValue(metric.name, metric.value)}</span>
                    <span className="text-sm text-muted-foreground ml-1">
                      {metric.unit === 'status' ? '' : metric.unit}
                    </span>
                  </div>
                  <Progress
                    value={metric.unit === 'status'
                      ? metricPercent(metric.name, metric.value)
                      : Math.min(100, (Number(metric.value) / (METRIC_SCALES[metric.name] || 100)) * 100)}
                    className="mt-2 h-1"
                  />
                </Card>
              );
            })
          )}
        </div>

        <div className="grid gap-4 md:grid-cols-3">
          <Card>
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
              <CardTitle className="text-sm font-medium">System Status</CardTitle>
              <ShieldCheck className={`h-4 w-4 ${status?.status === 'healthy' ? 'text-green-600' : status?.status === 'degraded' ? 'text-yellow-600' : 'text-red-600'}`} />
            </CardHeader>
            <CardContent>
              <div className="flex items-center gap-2 mb-3">
                <Badge variant={status?.status === 'healthy' ? 'default' : status?.status === 'degraded' ? 'secondary' : 'destructive'}>
                  {status?.status ? status.status.toUpperCase() : 'CHECKING'}
                </Badge>
              </div>
              <div className="space-y-1">
                {componentNames.map((name) => {
                  const componentStatus = status?.components[name] || 'unknown';
                  return (
                    <div key={name} className="flex items-center justify-between text-sm">
                      <span className="text-gray-600">{humanize(name)}</span>
                      <Badge
                        variant={componentStatus === 'healthy' ? 'default' : componentStatus === 'degraded' ? 'secondary' : 'destructive'}
                        className="text-xs"
                      >
                        {componentStatus}
                      </Badge>
                    </div>
                  );
                })}
              </div>
            </CardContent>
          </Card>

          <Card className="md:col-span-2">
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
              <CardTitle className="text-sm font-medium">Active Alerts</CardTitle>
              <ShieldAlert className={`h-4 w-4 ${totalAlerts > 0 ? 'text-red-600' : 'text-green-600'}`} />
            </CardHeader>
            <CardContent>
              {totalAlerts === 0 ? (
                <div className="py-6 text-center">
                  <CheckCircle className="h-8 w-8 text-green-600 mx-auto mb-2" />
                  <p className="text-sm text-muted-foreground">No active alerts - all systems operational</p>
                </div>
              ) : (
                <>
                  <div className="flex gap-2 mb-3">
                    <Badge variant="destructive">Critical: {alerts?.by_severity?.critical || 0}</Badge>
                    <Badge variant="secondary">High: {alerts?.by_severity?.warning || 0}</Badge>
                    <Badge variant="outline">Info: {alerts?.by_severity?.info || 0}</Badge>
                  </div>
                  <div className="space-y-2 max-h-48 overflow-y-auto pr-1">
                    {(alerts?.alerts || []).slice(0, 8).map((alert) => (
                      <div key={String(alert.id)} className="flex items-start justify-between text-sm border-b border-gray-100 pb-2 last:border-b-0">
                        <span className="text-gray-700">{alert.name}</span>
                        <Badge variant={alert.severity === 'critical' ? 'destructive' : alert.severity === 'high' ? 'secondary' : 'outline'} className="text-xs ml-2 flex-shrink-0">
                          {alert.severity}
                        </Badge>
                      </div>
                    ))}
                  </div>
                </>
              )}
            </CardContent>
          </Card>
        </div>

        <Tabs value={activeTab} onValueChange={setActiveTab} className="flex-1 flex flex-col">
          <TabsList className="grid w-full grid-cols-5">
            <TabsTrigger value="logs">Live Logs</TabsTrigger>
            <TabsTrigger value="ai-analysis">AI Activity</TabsTrigger>
            <TabsTrigger value="kubernetes">Kubernetes</TabsTrigger>
            <TabsTrigger value="grafana">Metrics Dashboard</TabsTrigger>
            <TabsTrigger value="commands">Commands</TabsTrigger>
          </TabsList>

          <TabsContent value="logs" className="flex-1 flex flex-col">
            <Card className="flex-1 flex flex-col">
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between">
                  <CardTitle>Real-time Logs</CardTitle>
                  <div className="flex items-center gap-2">
                    <Input
                      placeholder="Search logs..."
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      className="w-64"
                      aria-label="Search logs"
                    />
                    <select
                      value={selectedLogLevel}
                      onChange={(e) => setSelectedLogLevel(e.target.value)}
                      className="px-3 py-1 border rounded-md"
                      aria-label="Filter log level"
                    >
                      <option value="all">All Levels</option>
                      <option value="info">Info</option>
                      <option value="warning">Warning</option>
                      <option value="error">Error</option>
                      <option value="critical">Critical</option>
                      <option value="debug">Debug</option>
                    </select>
                    <Button variant="outline" size="sm" onClick={exportLogs} aria-label="Export logs">
                      <Download className="h-4 w-4" />
                    </Button>
                  </div>
                </div>
              </CardHeader>
              <CardContent className="flex-1 overflow-hidden">
                {filteredLogs.length === 0 ? (
                  <div className="h-full flex items-center justify-center">
                    <div className="text-center text-muted-foreground">
                      <TerminalIcon className="h-10 w-10 mx-auto mb-3 text-gray-300" />
                      <p>Waiting for agent logs{isConnected ? '' : ' - reconnecting to backend...'}</p>
                    </div>
                  </div>
                ) : (
                  <div className="h-full overflow-y-auto font-mono text-sm space-y-1">
                    {filteredLogs.map((log) => {
                      const logConfig = LOG_LEVELS[log.level];
                      const Icon = logConfig.icon;
                      return (
                        <div
                          key={log.id}
                          className="flex items-start gap-2 p-2 rounded hover:bg-gray-50"
                        >
                          <span className="text-xs text-gray-500 whitespace-nowrap">
                            {format(new Date(log.timestamp), 'HH:mm:ss.SSS')}
                          </span>
                          <div className={`p-1 rounded ${logConfig.bgColor}`}>
                            <Icon className={`h-3 w-3 ${logConfig.color}`} />
                          </div>
                          <span className={`font-medium ${logConfig.color}`}>
                            [{log.source}]
                          </span>
                          <span className="flex-1 min-w-0 break-words">{log.message}</span>
                        </div>
                      );
                    })}
                    <div ref={logsEndRef} />
                  </div>
                )}
              </CardContent>
            </Card>
          </TabsContent>

          <TabsContent value="ai-analysis" className="flex-1">
            <Card className="h-full">
              <CardHeader>
                <CardTitle>AI Agent Activity</CardTitle>
                <CardDescription>
                  Real-time stages and progress from AI incident response runs
                </CardDescription>
              </CardHeader>
              <CardContent>
                {aiActivities.length === 0 ? (
                  <div className="text-center py-12 text-muted-foreground">
                    <Bot className="h-12 w-12 mx-auto mb-4" />
                    <p>Waiting for AI activity...</p>
                    <p className="text-sm mt-1">Trigger an incident or connect PagerDuty to see the agent in action</p>
                  </div>
                ) : (
                  <div className="space-y-4 max-h-[600px] overflow-y-auto">
                    {aiActivities.map((activity) => (
                      <Card key={activity.id} className="p-4">
                        <div className="flex items-start justify-between mb-2">
                          <div className="flex items-center gap-3">
                            <div className="p-2 bg-orange-100 rounded-lg">
                              <Bot className="h-5 w-5 text-orange-600" />
                            </div>
                            <div>
                              <h4 className="font-semibold">{activity.stage ? humanize(activity.stage) : humanize(activity.actionType || activity.source)}</h4>
                              <p className="text-xs text-muted-foreground">
                                {format(new Date(activity.timestamp), 'PPpp')}
                              </p>
                            </div>
                          </div>
                          {activity.incidentId && (
                            <Badge variant="outline">#{activity.incidentId}</Badge>
                          )}
                        </div>
                        <p className="text-sm mb-2">{activity.message}</p>
                        {typeof activity.progress === 'number' && (
                          <div className="flex items-center gap-2">
                            <Progress value={Math.round(activity.progress * 100)} className="h-1 flex-1" />
                            <span className="text-xs text-muted-foreground whitespace-nowrap">
                              {Math.round(activity.progress * 100)}%
                            </span>
                          </div>
                        )}
                      </Card>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          </TabsContent>

          <TabsContent value="kubernetes" className="flex-1">
            <div className="space-y-4">
              <div className="flex items-center justify-between">
                <div>
                  <h3 className="text-lg font-semibold flex items-center gap-2">
                    <TerminalIcon className="h-5 w-5 text-orange-600" />
                    Kubernetes Cluster Status
                  </h3>
                  <p className="text-sm text-muted-foreground">
                    Live connection state for the Agno Kubernetes MCP integration
                  </p>
                </div>
                <Button variant="outline" size="sm" onClick={loadK8s} disabled={k8sLoading}>
                  {k8sLoading ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <RefreshCw className="h-4 w-4 mr-2" />}
                  Refresh
                </Button>
              </div>

              {k8sLoading ? (
                <Card className="p-8 text-center text-muted-foreground">
                  <Loader2 className="h-8 w-8 mx-auto mb-3 animate-spin" />
                  Contacting Kubernetes agent...
                </Card>
              ) : k8sStatus ? (
                <>
                  <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
                    <Card className="p-4">
                      <div className="text-sm text-muted-foreground">Integration</div>
                      <div className="flex items-center gap-2 mt-1">
                        <Badge variant={k8sStatus.k8s_integration?.enabled ? 'default' : 'destructive'}>
                          {k8sStatus.k8s_integration?.enabled ? 'Enabled' : 'Disabled'}
                        </Badge>
                        <span className="text-xs text-muted-foreground">Agno {k8sStatus.agno_version || ''}</span>
                      </div>
                    </Card>
                    <Card className="p-4">
                      <div className="text-sm text-muted-foreground">MCP Server</div>
                      <div className="text-sm font-medium mt-1">{k8sStatus.k8s_integration?.mcp_server_url || 'local'}</div>
                    </Card>
                    <Card className="p-4">
                      <div className="text-sm text-muted-foreground">Namespace</div>
                      <div className="text-sm font-medium mt-1">{k8sStatus.k8s_integration?.namespace || 'default'}</div>
                    </Card>
                    <Card className="p-4">
                      <div className="text-sm text-muted-foreground">Context</div>
                      <div className="text-sm font-medium mt-1">{k8sStatus.k8s_integration?.context || 'default'}</div>
                    </Card>
                  </div>

                  {k8sStatus.features && (
                    <Card>
                      <CardHeader>
                        <CardTitle>Agent Features</CardTitle>
                      </CardHeader>
                      <CardContent className="flex flex-wrap gap-2">
                        {Object.entries(k8sStatus.features)
                          .filter(([, enabled]) => enabled)
                          .map(([feature]) => (
                            <Badge key={feature} variant="outline" className="gap-1">
                              <Zap className="h-3 w-3 text-orange-600" />
                              {humanize(feature)}
                            </Badge>
                          ))}
                      </CardContent>
                    </Card>
                  )}

                  <Card>
                    <CardHeader>
                      <CardTitle className="text-base">Available Clusters</CardTitle>
                      <CardDescription>
                        {clusters.length === 0
                          ? 'No clusters discovered yet - connect one from the Integrations page'
                          : `${clusters.length} cluster(s) discovered`}
                      </CardDescription>
                    </CardHeader>
                    <CardContent>
                      {clusters.length === 0 ? (
                        <div className="text-sm text-muted-foreground">No clusters available</div>
                      ) : (
                        <div className="space-y-2">
                          {clusters.map((cluster, index) => (
                            <div key={cluster.name || cluster.cluster_name || cluster.context || index} className="flex items-center justify-between border-b border-gray-100 pb-2 last:border-b-0">
                              <span className="text-sm font-medium">
                                {cluster.name || cluster.cluster_name || cluster.context || `Cluster ${index + 1}`}
                              </span>
                              <Badge variant={cluster.enabled === false ? 'secondary' : 'default'}>
                                {cluster.namespace || cluster.status || 'ready'}
                              </Badge>
                            </div>
                          ))}
                        </div>
                      )}
                    </CardContent>
                  </Card>
                </>
              ) : (
                <Alert>
                  <AlertCircle className="h-4 w-4" />
                  <AlertDescription>
                    The Kubernetes agent is not reachable. Start the backend server or configure Kubernetes in Integrations.
                  </AlertDescription>
                </Alert>
              )}
            </div>
          </TabsContent>

          <TabsContent value="grafana" className="flex-1">
            <Card className="h-full">
              <CardHeader>
                <CardTitle>Metrics Dashboard</CardTitle>
                <CardDescription>
                  Visualization status for the monitoring stack
                </CardDescription>
              </CardHeader>
              <CardContent className="flex-1">
                <div className="h-[500px] bg-gray-100 rounded-lg flex items-center justify-center">
                  <div className="text-center max-w-md px-6">
                    <BarChart3 className="h-12 w-12 text-gray-400 mx-auto mb-4" />
                    {status?.components?.grafana === 'healthy' ? (
                      <>
                        <p className="text-muted-foreground mb-4">
                          Grafana is connected and serving dashboards
                        </p>
                        <div className="flex gap-2 justify-center">
                          <Button onClick={() => window.open('http://localhost:9090', '_blank')}>Open Prometheus</Button>
                          <Button onClick={() => window.open('http://localhost:9093', '_blank')}>Open Alertmanager</Button>
                          <Button onClick={() => window.open('http://localhost:3001', '_blank')}>Open Grafana</Button>
                        </div>
                      </>
                    ) : (
                      <div>
                        <p className="text-muted-foreground mb-4">
                          Grafana is not configured for this environment.
                          System metrics are available in the cards above and via the /metrics endpoint.
                        </p>
                        <div className="flex gap-2 justify-center">
                          <Button onClick={() => window.open('http://localhost:9090', '_blank')}>Prometheus (9090)</Button>
                          <Button onClick={() => window.open('http://localhost:3001', '_blank')}>Grafana (3001)</Button>
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              </CardContent>
            </Card>
          </TabsContent>

          <TabsContent value="commands" className="flex-1">
            <Card className="h-full">
              <CardHeader>
                <CardTitle>Command Center</CardTitle>
                <CardDescription>
                  Quick actions that drive the on-call agent
                </CardDescription>
              </CardHeader>
              <CardContent>
                <div className="grid gap-4 md:grid-cols-2">
                  <Card className="p-4">
                    <div className="text-sm font-medium mb-1">Test Kubernetes Connection</div>
                    <p className="text-sm text-muted-foreground mb-3">
                      Verify the Agno agent can reach the Kubernetes MCP server
                    </p>
                    <div className="flex flex-wrap gap-2">
                      {clusters.length > 0 ? (
                        clusters.slice(0, 3).map((cluster) => (
                          <Button key={cluster.name || cluster.cluster_name || cluster.context} variant="outline" size="sm">
                            Connect {cluster.name || cluster.cluster_name || cluster.context}
                          </Button>
                        ))
                      ) : (
                        <Button variant="outline" size="sm">Test Connection</Button>
                      )}
                    </div>
                  </Card>
                  <Card className="p-4">
                    <div className="text-sm font-medium mb-1">Export Diagnostics</div>
                    <p className="text-sm text-muted-foreground mb-3">
                      Download the current log buffer as a text file for analysis
                    </p>
                    <Button variant="outline" size="sm" onClick={exportLogs}>
                      <Download className="h-4 w-4 mr-2" />
                      Export Logs
                    </Button>
                  </Card>
                </div>
              </CardContent>
            </Card>
          </TabsContent>
        </Tabs>
      </div>
    </section>
  );
}