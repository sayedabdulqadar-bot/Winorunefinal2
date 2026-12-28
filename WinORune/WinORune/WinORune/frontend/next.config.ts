import type { NextConfig } from 'next';

// In local development the browser talks to the backend directly on :8000, so
// the origin must be allowed by connect-src (otherwise fetch is blocked and
// pages silently show "no data"). In production the frontend is same-origin and
// nginx proxies /api, so 'self' suffices.
const apiOrigin = (() => {
  try {
    return new URL(process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000').origin;
  } catch {
    return 'http://localhost:8000';
  }
})();

const cspHeader = `
    default-src 'self';
    script-src 'self' 'unsafe-inline';
    style-src 'self' 'unsafe-inline';
    img-src 'self' data: blob:;
    font-src 'self' data:;
    connect-src 'self' ${apiOrigin} http://127.0.0.1:8000 ws://localhost:3000 ws://127.0.0.1:3000;
    object-src 'none';
    base-uri 'self';
    form-action 'self';
    frame-ancestors 'none';
`;

const nextConfig: NextConfig = {
  // Enable standalone output for Docker
  output: 'standalone',

  // Hide the X-Powered-By header
  poweredByHeader: false,

  experimental: {
    // ppr: true, // Requires Next.js canary version
    clientSegmentCache: true,
    // nodeMiddleware: true  // Disabled due to Next.js version compatibility
  },
  async headers() {
    return [
      {
        // Apply security headers to all routes
        source: '/(.*)',
        headers: [
          {
            key: 'Content-Security-Policy',
            value: cspHeader.replace(/\s{2,}/g, ' ').trim(),
          },
          {
            key: 'X-Content-Type-Options',
            value: 'nosniff',
          },
          {
            key: 'X-Frame-Options',
            value: 'DENY',
          },
          {
            key: 'Referrer-Policy',
            value: 'strict-origin-when-cross-origin',
          },
          {
            key: 'Permissions-Policy',
            value: 'camera=(), microphone=(), geolocation=()',
          },
        ],
      },
    ];
  },
  async rewrites() {
    return [
      {
        source: '/api/v1/:path*',
        destination: 'http://localhost:8000/api/v1/:path*',
      },
      {
        source: '/webhook/:path*',
        destination: 'http://localhost:8000/webhook/:path*',
      },
    ];
  },
};

export default nextConfig;