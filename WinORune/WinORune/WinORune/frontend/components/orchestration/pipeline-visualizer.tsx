'use client';

import { useEffect, useState } from 'react';

interface PipelineStep {
  id: string;
  label: string;
  icon: string;
  status: 'pending' | 'running' | 'success' | 'error' | 'skipped';
  duration?: number;
}

interface PipelineVisualizerProps {
  steps: PipelineStep[];
  activeStepId?: string | null;
}

export function PipelineVisualizer({ steps, activeStepId }: PipelineVisualizerProps) {
  return (
    <div className="flex items-center gap-0 w-full overflow-x-auto py-4 px-2">
      {steps.map((step, index) => (
        <div key={step.id} className="flex items-center flex-shrink-0">
          <div className="flex flex-col items-center">
            <div
              className={`
                relative flex items-center justify-center w-12 h-12 rounded-xl border-2 transition-all duration-500
                ${step.status === 'success' ? 'bg-emerald-500 border-emerald-500 shadow-lg shadow-emerald-500/30' : ''}
                ${step.status === 'error' ? 'bg-red-500 border-red-500 shadow-lg shadow-red-500/30 animate-pulse' : ''}
                ${step.status === 'running' ? 'bg-orange-500 border-orange-500 shadow-lg shadow-orange-500/30 animate-pulse' : ''}
                ${step.status === 'pending' ? 'bg-gray-100 border-gray-300 dark:bg-gray-800 dark:border-gray-600' : ''}
                ${step.status === 'skipped' ? 'bg-gray-200 border-gray-400 dark:bg-gray-700 dark:border-gray-500' : ''}
              `}
            >
              <span className="text-lg">{step.icon}</span>
              {step.status === 'running' && (
                <div className="absolute inset-0 rounded-xl border-2 border-orange-400 animate-ping opacity-30" />
              )}
            </div>
            <div className="mt-2 text-center max-w-[80px]">
              <p className={`text-xs font-medium ${
                step.status === 'success' ? 'text-emerald-600' :
                step.status === 'error' ? 'text-red-600' :
                step.status === 'running' ? 'text-orange-600' :
                'text-gray-500'
              }`}>
                {step.label}
              </p>
              {step.duration !== undefined && (
                <p className="text-[10px] text-gray-400 mt-0.5">
                  {step.duration < 1000 ? `${step.duration}ms` : `${(step.duration / 1000).toFixed(1)}s`}
                </p>
              )}
            </div>
          </div>
          {index < steps.length - 1 && (
            <div className="flex items-center mx-1 mt-[-28px]">
              <div className={`w-8 h-0.5 ${
                steps[index + 1].status === 'success' || steps[index + 1].status === 'running' || steps[index + 1].status === 'error'
                  ? 'bg-gradient-to-r from-emerald-500 to-emerald-400'
                  : 'bg-gray-300 dark:bg-gray-600'
              }`} />
              <div className={`w-0 h-0 border-t-[4px] border-t-transparent border-b-[4px] border-b-transparent border-l-[6px] ${
                steps[index + 1].status === 'success' || steps[index + 1].status === 'running'
                  ? 'border-l-emerald-400'
                  : 'border-l-gray-300 dark:border-l-gray-600'
              }`} />
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

export function AnimatedPipelineDemo() {
  const [currentStep, setCurrentStep] = useState(0);
  const [steps, setSteps] = useState<PipelineStep[]>([
    { id: 'trigger', label: 'Trigger', icon: '⚡', status: 'pending' },
    { id: 'validate', label: 'Validate', icon: '🔍', status: 'pending' },
    { id: 'build', label: 'Build', icon: '🔨', status: 'pending' },
    { id: 'test', label: 'Test', icon: '🧪', status: 'pending' },
    { id: 'deploy', label: 'Deploy', icon: '🚀', status: 'pending' },
    { id: 'verify', label: 'Verify', icon: '✅', status: 'pending' },
    { id: 'monitor', label: 'Monitor', icon: '📊', status: 'pending' },
  ]);

  useEffect(() => {
    const interval = setInterval(() => {
      setSteps(prev => {
        const newSteps = [...prev];
        const idx = currentStep;
        
        if (idx < newSteps.length) {
          if (newSteps[idx].status === 'pending') {
            newSteps[idx] = { ...newSteps[idx], status: 'running' };
          } else if (newSteps[idx].status === 'running') {
            const randomSuccess = Math.random() > 0.05;
            newSteps[idx] = { 
              ...newSteps[idx], 
              status: randomSuccess ? 'success' : 'error',
              duration: Math.floor(Math.random() * 2000) + 500
            };
            if (randomSuccess && idx < newSteps.length - 1) {
              setCurrentStep(idx + 1);
            }
          }
        }
        return newSteps;
      });
    }, 800);

    return () => clearInterval(interval);
  }, [currentStep]);

  const reset = () => {
    setCurrentStep(0);
    setSteps(prev => prev.map(s => ({ ...s, status: 'pending' as const, duration: undefined })));
  };

  const allDone = steps.every(s => s.status === 'success' || s.status === 'error');

  return (
    <div className="text-center">
      <PipelineVisualizer steps={steps} activeStepId={steps[currentStep]?.id} />
      {allDone && (
        <button
          onClick={reset}
          className="mt-4 px-4 py-2 text-sm bg-orange-600 text-white rounded-lg hover:bg-orange-700 transition-colors"
        >
          Run Again
        </button>
      )}
    </div>
  );
}
