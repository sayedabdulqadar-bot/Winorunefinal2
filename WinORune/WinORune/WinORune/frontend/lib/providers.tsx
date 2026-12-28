'use client';

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ReactQueryDevtools } from '@tanstack/react-query-devtools';
import { Toaster } from 'sonner';
import { useState } from 'react';
import { DemoProvider } from './demo/DemoContext';
import { DemoOverlay } from '@/components/demo/DemoOverlay';
import { ApiError } from './errors';

export function Providers({ children }: { children: React.ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 60 * 1000, // 1 minute
            refetchOnWindowFocus: false,
            // Retry transient failures only (network, timeouts, 429, 5xx).
            // Permanent errors (4xx) are surfaced immediately.
            retry: (failureCount, error) => {
              if (error instanceof ApiError && !error.isRetryable()) return false;
              return failureCount < 3;
            },
          },
          mutations: {
            retry: (failureCount, error) => {
              if (error instanceof ApiError && !error.isRetryable()) return false;
              return failureCount < 2;
            },
          },
        },
      })
  );

  return (
    <QueryClientProvider client={queryClient}>
      <DemoProvider>
        {children}
        <DemoOverlay />
        <Toaster
          richColors
          position="top-right"
          toastOptions={{
            style: {
              background: 'var(--background)',
              color: 'var(--foreground)',
              border: '1px solid var(--border)',
            },
          }}
        />
        <ReactQueryDevtools initialIsOpen={false} />
      </DemoProvider>
    </QueryClientProvider>
  );
}