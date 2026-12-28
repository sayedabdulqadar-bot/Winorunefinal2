import './globals.css';
import type { Metadata, Viewport } from 'next';
import { Manrope } from 'next/font/google';
import { Providers } from '@/lib/providers';
import { DevModeIndicator } from '@/components/dev-mode-indicator';
import { GlobalErrorHandlers } from '@/components/global-error-handlers';

export const metadata: Metadata = {
  title: {
    default: 'WinORune - AI-Powered Incident Response',
    template: '%s | WinORune',
  },
  description: 'WinORune is an AI-powered incident response and infrastructure management platform. Automate on-call duties with intelligent PagerDuty analysis, Kubernetes remediation, and real-time monitoring.',
  keywords: ['incident response', 'on-call automation', 'PagerDuty', 'Kubernetes', 'AI agent', 'DevOps', 'infrastructure management'],
  authors: [{ name: 'WinORune Team' }],
  openGraph: {
    title: 'WinORune - AI-Powered Incident Response',
    description: 'Sleep easy while AI takes your on-call duty. Intelligent incident response and infrastructure management.',
    type: 'website',
  },
};

export const viewport: Viewport = {
  maximumScale: 1,
  themeColor: [
    { media: '(prefers-color-scheme: light)', color: '#ffffff' },
    { media: '(prefers-color-scheme: dark)', color: '#0f172a' },
  ],
};

const manrope = Manrope({ subsets: ['latin'] });

export default async function RootLayout({
  children
}: {
  children: React.ReactNode;
}) {
  return (
    <html
      lang="en"
      className={`bg-white dark:bg-gray-950 text-black dark:text-white ${manrope.className}`}
    >
      <body className="min-h-[100dvh] bg-gray-50" suppressHydrationWarning>
        <Providers>
          <GlobalErrorHandlers>
            {children}
            <DevModeIndicator />
          </GlobalErrorHandlers>
        </Providers>
      </body>
    </html>
  );
}
