'use client';

import { useEffect, type ReactNode } from 'react';
import { ErrorBoundary } from './error-boundary';

/**
 * Installs global error listeners (window.onerror / unhandledrejection) and
 * wraps children in an ErrorBoundary so an unexpected error never blanks out
 * the entire application.
 */
export function GlobalErrorHandlers({ children }: { children: ReactNode }) {
  useEffect(() => {
    function reportError(message: string, source?: string, stack?: string) {
      // Surface to the browser console for local debugging
      console.error(`[client-error] ${message}`, { source, stack });
    }

    function handleWindowError(event: ErrorEvent) {
      reportError(event.message, event.filename, event.error?.stack);
    }

    function handleUnhandledRejection(event: PromiseRejectionEvent) {
      const reason = event.reason;
      reportError(
        reason instanceof Error ? reason.message : 'Unhandled promise rejection',
        'unhandledrejection',
        reason instanceof Error ? reason.stack : undefined
      );
    }

    window.addEventListener('error', handleWindowError);
    window.addEventListener('unhandledrejection', handleUnhandledRejection);
    return () => {
      window.removeEventListener('error', handleWindowError);
      window.removeEventListener('unhandledrejection', handleUnhandledRejection);
    };
  }, []);

  return <ErrorBoundary>{children}</ErrorBoundary>;
}