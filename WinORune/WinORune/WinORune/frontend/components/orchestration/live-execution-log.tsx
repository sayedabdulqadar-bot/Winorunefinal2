'use client';

import { useEffect, useRef, useState } from 'react';

export interface LogEntry {
  id: number;
  timestamp: string;
  level: 'info' | 'warn' | 'error' | 'success' | 'debug';
  message: string;
  source?: string;
}

interface LiveExecutionLogProps {
  logs: LogEntry[];
  isRunning?: boolean;
}

export function LiveExecutionLog({ logs, isRunning }: LiveExecutionLogProps) {
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [logs]);

  const getLevelStyle = (level: LogEntry['level']) => {
    switch (level) {
      case 'success': return 'text-emerald-400 bg-emerald-500/10';
      case 'error': return 'text-red-400 bg-red-500/10';
      case 'warn': return 'text-yellow-400 bg-yellow-500/10';
      case 'debug': return 'text-gray-400 bg-gray-500/10';
      default: return 'text-blue-400 bg-blue-500/10';
    }
  };

  const getLevelBadge = (level: LogEntry['level']) => {
    switch (level) {
      case 'success': return 'bg-emerald-500/20 text-emerald-300';
      case 'error': return 'bg-red-500/20 text-red-300';
      case 'warn': return 'bg-yellow-500/20 text-yellow-300';
      case 'debug': return 'bg-gray-500/20 text-gray-300';
      default: return 'bg-blue-500/20 text-blue-300';
    }
  };

  return (
    <div className="bg-gray-950 rounded-xl border border-gray-800 overflow-hidden">
      <div className="flex items-center justify-between px-4 py-2 bg-gray-900 border-b border-gray-800">
        <div className="flex items-center gap-2">
          <div className="flex gap-1.5">
            <div className="w-3 h-3 rounded-full bg-red-500" />
            <div className="w-3 h-3 rounded-full bg-yellow-500" />
            <div className="w-3 h-3 rounded-full bg-emerald-500" />
          </div>
          <span className="text-xs text-gray-400 ml-2 font-mono">orchestration-test</span>
        </div>
        <div className="flex items-center gap-2">
          {isRunning && (
            <div className="flex items-center gap-1.5">
              <div className="w-2 h-2 rounded-full bg-orange-500 animate-pulse" />
              <span className="text-xs text-orange-400 font-mono">RUNNING</span>
            </div>
          )}
          <span className="text-xs text-gray-500 font-mono">{logs.length} lines</span>
        </div>
      </div>
      <div ref={scrollRef} className="h-80 overflow-y-auto p-3 font-mono text-xs space-y-1 custom-scrollbar">
        {logs.length === 0 && (
          <div className="text-gray-600 text-center py-8">
            No logs yet. Click &quot;Run Tests&quot; to start execution...
          </div>
        )}
        {logs.map((log) => (
          <div key={log.id} className={`flex gap-2 px-2 py-0.5 rounded ${getLevelStyle(log.level)}`}>
            <span className="text-gray-500 flex-shrink-0">{log.timestamp}</span>
            {log.source && (
              <span className="text-gray-600 flex-shrink-0">[{log.source}]</span>
            )}
            <span className={`px-1.5 py-0.5 rounded text-[10px] font-bold flex-shrink-0 ${getLevelBadge(log.level)}`}>
              {log.level.toUpperCase()}
            </span>
            <span className="flex-1 break-all">{log.message}</span>
          </div>
        ))}
        {isRunning && (
          <div className="flex items-center gap-2 text-orange-400">
            <div className="w-2 h-2 rounded-full bg-orange-500 animate-pulse" />
            <span className="animate-pulse">Executing...</span>
          </div>
        )}
      </div>
    </div>
  );
}

export function generateMockLogs(testType: string): LogEntry[] {
  const baseLogs: LogEntry[] = [];
  let id = 0;
  const now = new Date();
  
  const addLog = (level: LogEntry['level'], message: string, source?: string, offsetMs = 0) => {
    const ts = new Date(now.getTime() + offsetMs);
    baseLogs.push({
      id: id++,
      timestamp: ts.toISOString().slice(11, 23),
      level,
      message,
      source
    });
  };

  switch (testType) {
    case 'full-pipeline':
      addLog('info', 'Initializing orchestration pipeline...', 'system', 0);
      addLog('info', 'Loading test configuration from winorune.config.yaml', 'config', 100);
      addLog('success', 'Configuration loaded successfully', 'config', 200);
      addLog('info', 'Connecting to Kubernetes cluster...', 'k8s', 300);
      addLog('success', 'Connected to cluster: winorune-prod-us-east-1', 'k8s', 800);
      addLog('info', 'Deploying test workloads to namespace: winorune-test', 'k8s', 900);
      addLog('info', 'Creating deployment: nginx-test (replicas: 3)', 'k8s', 1100);
      addLog('success', 'Deployment nginx-test created', 'k8s', 1500);
      addLog('info', 'Creating service: nginx-test-svc', 'k8s', 1600);
      addLog('success', 'Service nginx-test-svc created', 'k8s', 1800);
      addLog('info', 'Waiting for pods to be ready...', 'k8s', 1900);
      addLog('success', '3/3 pods ready', 'k8s', 2500);
      addLog('info', 'Running health checks...', 'monitoring', 2600);
      addLog('success', 'Health check passed: HTTP 200', 'monitoring', 3000);
      addLog('info', 'Injecting failure scenario: pod-kill on nginx-test-0', 'chaos', 3100);
      addLog('warn', 'Pod nginx-test-0 killed', 'chaos', 3500);
      addLog('info', 'Waiting for auto-healing...', 'agent', 3600);
      addLog('success', 'New pod nginx-test-0-xxxxx scheduled', 'agent', 5000);
      addLog('success', 'Pod nginx-test-0-xxxxx running and ready', 'agent', 6000);
      addLog('info', 'Running integration checks...', 'integration', 6100);
      addLog('success', 'PagerDuty webhook reachable', 'integration', 6300);
      addLog('success', 'Slack notification sent', 'integration', 6500);
      addLog('success', 'GitHub issue created for incident INC-TEST-001', 'integration', 6700);
      addLog('info', 'Cleaning up test resources...', 'cleanup', 6800);
      addLog('success', 'Deployment nginx-test deleted', 'cleanup', 7000);
      addLog('success', 'Service nginx-test-svc deleted', 'cleanup', 7100);
      addLog('info', 'All tests completed. Generating report...', 'system', 7200);
      addLog('success', 'Pipeline finished: 7/7 steps passed', 'system', 7500);
      break;

    case 'k8s-healing':
      addLog('info', 'Starting Kubernetes auto-healing test...', 'k8s', 0);
      addLog('info', 'Verifying cluster connectivity...', 'k8s', 200);
      addLog('success', 'Cluster reachable', 'k8s', 500);
      addLog('info', 'Deploying test application...', 'k8s', 600);
      addLog('success', 'Application deployed: winorune-test-app', 'k8s', 1200);
      addLog('info', 'Simulating node failure...', 'chaos', 1300);
      addLog('warn', 'Node node-3 cordoned', 'chaos', 1700);
      addLog('info', 'Evicting pods from node-3...', 'chaos', 1800);
      addLog('warn', '5 pods evicted', 'chaos', 2100);
      addLog('info', 'Agent detecting disruption...', 'agent', 2200);
      addLog('info', 'Agent analyzing impact...', 'agent', 2500);
      addLog('success', 'Analysis complete: recovery plan generated', 'agent', 3000);
      addLog('info', 'Executing recovery: rescheduling pods...', 'agent', 3100);
      addLog('success', '5 pods rescheduled to healthy nodes', 'agent', 3800);
      addLog('success', 'All pods healthy and serving traffic', 'k8s', 4200);
      addLog('info', 'Uncordoning node-3...', 'k8s', 4300);
      addLog('success', 'Node-3 uncordoned', 'k8s', 4500);
      addLog('success', 'Auto-healing test PASSED', 'system', 4800);
      break;

    case 'incident-response':
      addLog('info', 'Starting incident response simulation...', 'system', 0);
      addLog('info', 'Simulating PagerDuty webhook payload...', 'pagerduty', 100);
      addLog('info', 'Incident INC-TEST-001 created', 'pagerduty', 400);
      addLog('info', 'AI agent analyzing incident...', 'agent', 500);
      addLog('info', 'Gathering context: logs, metrics, recent changes...', 'agent', 800);
      addLog('info', 'Querying Grafana dashboards for anomalies...', 'grafana', 1000);
      addLog('warn', 'CPU spike detected on service api-gateway', 'grafana', 1500);
      addLog('info', 'Checking recent deployments...', 'github', 1600);
      addLog('warn', 'Deployment api-gateway v2.3.1 occurred 15 min ago', 'github', 2000);
      addLog('info', 'AI generating root cause analysis...', 'agent', 2100);
      addLog('success', 'Root cause identified: memory leak in v2.3.1', 'agent', 2800);
      addLog('info', 'Generating remediation plan...', 'agent', 2900);
      addLog('info', 'Option 1: Rollback to v2.3.0 (recommended)', 'agent', 3200);
      addLog('info', 'Option 2: Apply hotfix patch', 'agent', 3300);
      addLog('info', 'Option 3: Scale up replicas as temporary fix', 'agent', 3400);
      addLog('info', 'Executing Option 1: Rolling back to v2.3.0...', 'agent', 3500);
      addLog('info', 'Updating deployment image tag...', 'k8s', 3700);
      addLog('success', 'Rollback initiated', 'k8s', 4000);
      addLog('info', 'Monitoring rollback progress...', 'monitoring', 4100);
      addLog('success', 'All pods running v2.3.0', 'monitoring', 5000);
      addLog('success', 'CPU usage normalized', 'monitoring', 5500);
      addLog('info', 'Creating Notion documentation...', 'notion', 5600);
      addLog('success', 'Incident report saved to Notion', 'notion', 6000);
      addLog('info', 'Resolving PagerDuty incident...', 'pagerduty', 6100);
      addLog('success', 'Incident INC-TEST-001 resolved', 'pagerduty', 6300);
      addLog('success', 'Incident response simulation PASSED', 'system', 6500);
      break;

    case 'integration-health':
      addLog('info', 'Running integration health checks...', 'system', 0);
      addLog('info', 'Checking Kubernetes connection...', 'k8s', 200);
      addLog('success', 'Kubernetes: Connected (cluster: winorune-prod)', 'k8s', 600);
      addLog('info', 'Checking GitHub API...', 'github', 700);
      addLog('success', 'GitHub: Connected (org: winorune-org)', 'github', 1100);
      addLog('info', 'Checking PagerDuty API...', 'pagerduty', 1200);
      addLog('success', 'PagerDuty: Connected (service: winorune-oncall)', 'pagerduty', 1600);
      addLog('info', 'Checking Grafana API...', 'grafana', 1700);
      addLog('success', 'Grafana: Connected (url: grafana.winorune.io)', 'grafana', 2100);
      addLog('info', 'Checking Notion API...', 'notion', 2200);
      addLog('success', 'Notion: Connected (workspace: WinORune Docs)', 'notion', 2600);
      addLog('info', 'Checking Slack webhook...', 'slack', 2700);
      addLog('success', 'Slack: Webhook reachable', 'slack', 3000);
      addLog('info', 'Checking Prometheus metrics...', 'monitoring', 3100);
      addLog('success', 'Prometheus: Scraping successfully', 'monitoring', 3500);
      addLog('info', 'Checking Database...', 'database', 3600);
      addLog('success', 'Database: Connected (postgres: winorune-prod)', 'database', 4000);
      addLog('success', 'All 8 integrations healthy', 'system', 4200);
      break;

    default:
      addLog('info', 'Running test scenario...', 'system', 0);
      addLog('success', 'Test completed', 'system', 1000);
  }

  return baseLogs;
}
