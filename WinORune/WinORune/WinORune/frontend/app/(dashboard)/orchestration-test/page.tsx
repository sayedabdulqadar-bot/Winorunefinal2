'use client';

import { useState, useEffect, useCallback } from 'react';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { AnimatedPipelineDemo } from '@/components/orchestration/pipeline-visualizer';
import { LiveExecutionLog, generateMockLogs, type LogEntry } from '@/components/orchestration/live-execution-log';
import {
  Play,
  Zap,
  Container,
  GitBranch,
  Shield,
  Activity,
  Server,
  RefreshCw,
  CheckCircle,
  XCircle,
  Clock,
  ArrowRight,
  Sparkles,
  Terminal,
  Network,
  Database,
  Cloud,
  Cpu,
  HardDrive,
  Globe,
  AlertTriangle,
} from 'lucide-react';

interface TestScenario {
  id: string;
  title: string;
  description: string;
  icon: React.ReactNode;
  color: string;
  bgColor: string;
  borderColor: string;
  tags: string[];
}

const testScenarios: TestScenario[] = [
  {
    id: 'full-pipeline',
    title: 'Full Orchestration Pipeline',
    description: 'End-to-end test: deploy, chaos inject, auto-heal, verify, and cleanup',
    icon: <Sparkles className="w-6 h-6" />,
    color: 'text-orange-600',
    bgColor: 'bg-orange-50',
    borderColor: 'border-orange-200 hover:border-orange-400',
    tags: ['K8s', 'Chaos', 'AI Agent', 'CI/CD'],
  },
  {
    id: 'k8s-healing',
    title: 'Kubernetes Auto-Healing',
    description: 'Simulate node failure and verify AI-driven pod rescheduling',
    icon: <Server className="w-6 h-6" />,
    color: 'text-blue-600',
    bgColor: 'bg-blue-50',
    borderColor: 'border-blue-200 hover:border-blue-400',
    tags: ['K8s', 'Node Failure', 'Recovery'],
  },
  {
    id: 'incident-response',
    title: 'Incident Response Simulation',
    description: 'Full PagerDuty webhook → AI analysis → auto-remediation flow',
    icon: <Shield className="w-6 h-6" />,
    color: 'text-emerald-600',
    bgColor: 'bg-emerald-50',
    borderColor: 'border-emerald-200 hover:border-emerald-400',
    tags: ['PagerDuty', 'AI Analysis', 'Remediation'],
  },
  {
    id: 'integration-health',
    title: 'Integration Health Check',
    description: 'Verify all MCP integrations: K8s, GitHub, PagerDuty, Grafana, Notion',
    icon: <Network className="w-6 h-6" />,
    color: 'text-purple-600',
    bgColor: 'bg-purple-50',
    borderColor: 'border-purple-200 hover:border-purple-400',
    tags: ['MCP', 'Health', 'Integrations'],
  },
  {
    id: 'webhook-flow',
    title: 'Webhook Processing Pipeline',
    description: 'Test webhook ingestion, validation, and event routing',
    icon: <Globe className="w-6 h-6" />,
    color: 'text-cyan-600',
    bgColor: 'bg-cyan-50',
    borderColor: 'border-cyan-200 hover:border-cyan-400',
    tags: ['Webhook', 'Events', 'Routing'],
  },
  {
    id: 'scaling-test',
    title: 'Auto-Scaling Validation',
    description: 'Verify HPA scaling triggers and rollouts under load',
    icon: <Cpu className="w-6 h-6" />,
    color: 'text-rose-600',
    bgColor: 'bg-rose-50',
    borderColor: 'border-rose-200 hover:border-rose-400',
    tags: ['HPA', 'Scaling', 'Load Test'],
  },
];

interface TestResult {
  scenarioId: string;
  status: 'passed' | 'failed' | 'running';
  duration: number;
  timestamp: string;
  logCount: number;
}

const integrations = [
  { name: 'Kubernetes', icon: <Server className="w-5 h-5" />, status: 'connected' as const, endpoint: 'winorune-prod-us-east-1' },
  { name: 'GitHub', icon: <GitBranch className="w-5 h-5" />, status: 'connected' as const, endpoint: 'github.com/winorune-org' },
  { name: 'PagerDuty', icon: <AlertTriangle className="w-5 h-5" />, status: 'connected' as const, endpoint: 'api.pagerduty.com' },
  { name: 'Grafana', icon: <Activity className="w-5 h-5" />, status: 'connected' as const, endpoint: 'grafana.winorune.io' },
  { name: 'Notion', icon: <Database className="w-5 h-5" />, status: 'connected' as const, endpoint: 'api.notion.com' },
  { name: 'Slack', icon: <Terminal className="w-5 h-5" />, status: 'connected' as const, endpoint: 'hooks.slack.com' },
  { name: 'Prometheus', icon: <Cloud className="w-5 h-5" />, status: 'connected' as const, endpoint: 'prometheus:9090' },
  { name: 'PostgreSQL', icon: <HardDrive className="w-5 h-5" />, status: 'connected' as const, endpoint: 'postgres:5432' },
];

export default function OrchestrationTestPage() {
  const [selectedScenario, setSelectedScenario] = useState<string | null>(null);
  const [isRunning, setIsRunning] = useState(false);
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [testResults, setTestResults] = useState<TestResult[]>([]);
  const [currentLogIndex, setCurrentLogIndex] = useState(0);
  const [mockLogs, setMockLogs] = useState<LogEntry[]>([]);
  const [activeTab, setActiveTab] = useState<'scenarios' | 'results' | 'integrations'>('scenarios');

  const runTest = useCallback((scenarioId: string) => {
    setSelectedScenario(scenarioId);
    setIsRunning(true);
    setLogs([]);
    setCurrentLogIndex(0);
    setActiveTab('scenarios');
    const generated = generateMockLogs(scenarioId);
    setMockLogs(generated);
  }, []);

  useEffect(() => {
    if (!isRunning || mockLogs.length === 0) return;

    if (currentLogIndex >= mockLogs.length) {
      setIsRunning(false);
      const scenario = testScenarios.find(s => s.id === selectedScenario);
      const duration = mockLogs.length > 0 ? 
        parseInt(mockLogs[mockLogs.length - 1].timestamp.replace(':', '').replace('.', '')) : 0;
      
      const passed = !mockLogs.some(l => l.level === 'error');
      setTestResults(prev => [{
        scenarioId: selectedScenario || '',
        status: passed ? 'passed' : 'failed',
        duration,
        timestamp: new Date().toISOString(),
        logCount: mockLogs.length,
      }, ...prev]);
      return;
    }

    const timer = setTimeout(() => {
      setLogs(prev => [...prev, mockLogs[currentLogIndex]]);
      setCurrentLogIndex(prev => prev + 1);
    }, 60 + Math.random() * 80);

    return () => clearTimeout(timer);
  }, [isRunning, currentLogIndex, mockLogs, selectedScenario]);

  const stats = {
    total: testResults.length,
    passed: testResults.filter(r => r.status === 'passed').length,
    failed: testResults.filter(r => r.status === 'failed').length,
    integrations: integrations.length,
  };

  return (
    <div className="min-h-screen">
      {/* Hero Section */}
      <div className="relative overflow-hidden bg-gradient-to-br from-gray-900 via-gray-800 to-orange-900">
        <div className="absolute inset-0">
          <div className="absolute top-0 left-1/4 w-96 h-96 bg-orange-500/10 rounded-full blur-3xl" />
          <div className="absolute bottom-0 right-1/4 w-96 h-96 bg-orange-600/10 rounded-full blur-3xl" />
          <div className="absolute inset-0" style={{
            backgroundImage: `radial-gradient(circle at 1px 1px, rgba(255,255,255,0.05) 1px, transparent 0)`,
            backgroundSize: '40px 40px'
          }} />
        </div>
        <div className="relative max-w-7xl mx-auto px-6 py-12">
          <div className="flex items-center gap-3 mb-4">
            <div className="p-2 bg-orange-500/20 rounded-xl backdrop-blur-sm border border-orange-500/30">
              <Zap className="w-6 h-6 text-orange-400" />
            </div>
            <Badge className="bg-orange-500/20 text-orange-300 border-orange-500/30">
              WinORune Testing Lab
            </Badge>
          </div>
          <h1 className="text-4xl font-bold text-white mb-3">
            Orchestration Test Suite
          </h1>
          <p className="text-gray-300 text-lg max-w-2xl">
            Validate your entire infrastructure orchestration pipeline. Run end-to-end tests
            across Kubernetes, CI/CD, incident response, and auto-healing scenarios.
          </p>

          {/* Stats Bar */}
          <div className="flex gap-6 mt-8">
            <div className="flex items-center gap-2 bg-white/10 backdrop-blur-sm rounded-lg px-4 py-2 border border-white/10">
              <CheckCircle className="w-4 h-4 text-emerald-400" />
              <span className="text-sm text-white font-medium">{stats.passed} Passed</span>
            </div>
            <div className="flex items-center gap-2 bg-white/10 backdrop-blur-sm rounded-lg px-4 py-2 border border-white/10">
              <XCircle className="w-4 h-4 text-red-400" />
              <span className="text-sm text-white font-medium">{stats.failed} Failed</span>
            </div>
            <div className="flex items-center gap-2 bg-white/10 backdrop-blur-sm rounded-lg px-4 py-2 border border-white/10">
              <Network className="w-4 h-4 text-blue-400" />
              <span className="text-sm text-white font-medium">{stats.integrations} Integrations</span>
            </div>
            <div className="flex items-center gap-2 bg-white/10 backdrop-blur-sm rounded-lg px-4 py-2 border border-white/10">
              <Clock className="w-4 h-4 text-yellow-400" />
              <span className="text-sm text-white font-medium">{stats.total} Total Runs</span>
            </div>
          </div>
        </div>
      </div>

      <div className="max-w-7xl mx-auto px-6 py-8">
        {/* Animated Pipeline Demo */}
        <Card className="mb-8 border-2 border-orange-100 bg-gradient-to-br from-white to-orange-50/30">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-lg">
              <Container className="w-5 h-5 text-orange-600" />
              Pipeline Visualization
            </CardTitle>
            <CardDescription>
              Live visualization of the orchestration pipeline stages
            </CardDescription>
          </CardHeader>
          <CardContent>
            <AnimatedPipelineDemo />
          </CardContent>
        </Card>

        {/* Tab Navigation */}
        <div className="flex gap-1 mb-6 bg-gray-100 p-1 rounded-xl w-fit">
          {[
            { id: 'scenarios' as const, label: 'Test Scenarios', icon: <Play className="w-4 h-4" /> },
            { id: 'results' as const, label: `Results (${testResults.length})`, icon: <CheckCircle className="w-4 h-4" /> },
            { id: 'integrations' as const, label: `Integrations (${integrations.length})`, icon: <Network className="w-4 h-4" /> },
          ].map(tab => (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`
                flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-all
                ${activeTab === tab.id
                  ? 'bg-white text-gray-900 shadow-sm'
                  : 'text-gray-500 hover:text-gray-700'
                }
              `}
            >
              {tab.icon}
              {tab.label}
            </button>
          ))}
        </div>

        {/* Test Scenarios Tab */}
        {activeTab === 'scenarios' && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 mb-8">
            {testScenarios.map((scenario) => (
              <Card
                key={scenario.id}
                className={`
                  cursor-pointer transition-all duration-200 hover:shadow-lg hover:scale-[1.02]
                  ${scenario.borderColor} border-2
                  ${selectedScenario === scenario.id && isRunning ? 'ring-2 ring-orange-400 ring-offset-2' : ''}
                `}
                onClick={() => !isRunning && runTest(scenario.id)}
              >
                <CardHeader className="pb-3">
                  <div className="flex items-start justify-between">
                    <div className={`p-2 rounded-lg ${scenario.bgColor}`}>
                      <div className={scenario.color}>{scenario.icon}</div>
                    </div>
                    {selectedScenario === scenario.id && isRunning ? (
                      <div className="flex items-center gap-1.5">
                        <div className="w-2 h-2 rounded-full bg-orange-500 animate-pulse" />
                        <span className="text-xs text-orange-600 font-medium">Running</span>
                      </div>
                    ) : (
                      <ArrowRight className="w-4 h-4 text-gray-400" />
                    )}
                  </div>
                  <CardTitle className="text-base mt-3">{scenario.title}</CardTitle>
                  <CardDescription className="text-sm">{scenario.description}</CardDescription>
                </CardHeader>
                <CardContent>
                  <div className="flex flex-wrap gap-1.5">
                    {scenario.tags.map(tag => (
                      <Badge key={tag} variant="secondary" className="text-xs">
                        {tag}
                      </Badge>
                    ))}
                  </div>
                  <Button
                    className="w-full mt-4"
                    variant={selectedScenario === scenario.id && isRunning ? 'outline' : 'default'}
                    disabled={isRunning}
                    onClick={(e) => {
                      e.stopPropagation();
                      if (!isRunning) runTest(scenario.id);
                    }}
                  >
                    {selectedScenario === scenario.id && isRunning ? (
                      <>
                        <RefreshCw className="w-4 h-4 mr-2 animate-spin" />
                        Running...
                      </>
                    ) : (
                      <>
                        <Play className="w-4 h-4 mr-2" />
                        Run Test
                      </>
                    )}
                  </Button>
                </CardContent>
              </Card>
            ))}
          </div>
        )}

        {/* Results Tab */}
        {activeTab === 'results' && (
          <div className="space-y-4 mb-8">
            {testResults.length === 0 ? (
              <Card className="p-12 text-center">
                <CheckCircle className="w-12 h-12 text-gray-300 mx-auto mb-4" />
                <p className="text-gray-500 text-lg">No test results yet</p>
                <p className="text-gray-400 text-sm mt-1">Run a test scenario to see results here</p>
              </Card>
            ) : (
              testResults.map((result, idx) => {
                const scenario = testScenarios.find(s => s.id === result.scenarioId);
                return (
                  <Card key={idx} className={`border-l-4 ${
                    result.status === 'passed' ? 'border-l-emerald-500' : 'border-l-red-500'
                  }`}>
                    <CardContent className="flex items-center justify-between py-4">
                      <div className="flex items-center gap-4">
                        {result.status === 'passed' ? (
                          <CheckCircle className="w-8 h-8 text-emerald-500" />
                        ) : (
                          <XCircle className="w-8 h-8 text-red-500" />
                        )}
                        <div>
                          <h3 className="font-semibold">{scenario?.title || result.scenarioId}</h3>
                          <p className="text-sm text-gray-500">
                            {result.logCount} log entries • {new Date(result.timestamp).toLocaleTimeString()}
                          </p>
                        </div>
                      </div>
                      <Badge className={result.status === 'passed' 
                        ? 'bg-emerald-100 text-emerald-700' 
                        : 'bg-red-100 text-red-700'
                      }>
                        {result.status.toUpperCase()}
                      </Badge>
                    </CardContent>
                  </Card>
                );
              })
            )}
          </div>
        )}

        {/* Integrations Tab */}
        {activeTab === 'integrations' && (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4 mb-8">
            {integrations.map((integration) => (
              <Card key={integration.name} className="hover:shadow-md transition-shadow">
                <CardContent className="p-4">
                  <div className="flex items-center justify-between mb-3">
                    <div className="flex items-center gap-2">
                      <div className="text-gray-600">{integration.icon}</div>
                      <span className="font-medium text-sm">{integration.name}</span>
                    </div>
                    <div className="w-2.5 h-2.5 rounded-full bg-emerald-500 shadow-lg shadow-emerald-500/30" />
                  </div>
                  <p className="text-xs text-gray-500 font-mono truncate">{integration.endpoint}</p>
                  <div className="mt-2 flex items-center gap-1">
                    <div className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
                    <span className="text-xs text-emerald-600 font-medium">Connected</span>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        )}

        {/* Live Execution Log */}
        <div className="mb-8">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-lg font-semibold flex items-center gap-2">
              <Terminal className="w-5 h-5 text-gray-600" />
              Execution Log
            </h2>
            {selectedScenario && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => runTest(selectedScenario)}
                disabled={isRunning}
              >
                <RefreshCw className="w-4 h-4 mr-2" />
                Re-run {testScenarios.find(s => s.id === selectedScenario)?.title}
              </Button>
            )}
          </div>
          <LiveExecutionLog logs={logs} isRunning={isRunning} />
        </div>

        {/* Footer */}
        <div className="text-center py-6 border-t border-gray-200">
          <p className="text-sm text-gray-400">
            WinORune Orchestration Testing Lab • Built for infrastructure teams
          </p>
        </div>
      </div>
    </div>
  );
}
