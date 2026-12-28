import { NextRequest, NextResponse } from 'next/server';
import { getUser } from '@/lib/db/queries';
import {
  getAnalyticsData,
  formatDay,
} from '@/lib/db/analytics-queries';
import type { AnalyticsData } from '@/lib/types';

// Force dynamic rendering to prevent build-time database access
export const dynamic = 'force-dynamic';

function toCsv(data: AnalyticsData): string {
  const rows: string[][] = [];
  const push = (cells: (string | number)[]) => rows.push(cells.map((c) => `"${String(c).replace(/"/g, '""')}"`));

  push(['Date', 'Critical', 'High', 'Medium', 'Low']);
  for (const day of data.incidents_over_time) {
    push([day.date, day.critical, day.high, day.medium, day.low]);
  }

  push([]);
  push(['Date', 'Avg Resolution Minutes']);
  for (const day of data.resolution_time_trend) {
    push([day.date, day.avg_minutes]);
  }

  push([]);
  push(['Date', 'AI Success Rate %']);
  for (const day of data.success_rate_trend) {
    push([day.date, day.rate]);
  }

  push([]);
  push(['Service', 'Incident Count']);
  for (const entry of data.incident_by_service) {
    push([entry.service, entry.count]);
  }

  push([]);
  push(['Month', 'Cost Saved (USD)']);
  for (const entry of data.cost_savings.breakdown) {
    push([entry.month, entry.amount]);
  }

  return rows.map((r) => r.join(',')).join('\r\n');
}

export async function GET(request: NextRequest) {
  try {
    const user = await getUser();
    if (!user) {
      return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
    }

    const { searchParams } = new URL(request.url);
    const format = (searchParams.get('format') || 'csv').toLowerCase();
    const parsedStart = new Date(searchParams.get('start_date') || '');
    const parsedEnd = new Date(searchParams.get('end_date') || '');
    const now = new Date();
    const start = isNaN(parsedStart.getTime()) ? new Date(now.getTime() - 30 * 86400000) : parsedStart;
    const end = isNaN(parsedEnd.getTime()) ? now : parsedEnd;

    const data = await getAnalyticsData(start, end);

    if (format === 'json') {
      return new NextResponse(JSON.stringify(data, null, 2), {
        headers: { 'Content-Type': 'application/json' },
      });
    }

    if (format !== 'csv') {
      return NextResponse.json(
        { error: `Unsupported export format: ${format}. Supported formats: csv, json` },
        { status: 400 }
      );
    }

    const csv = toCsv(data);
    const filename = `oncall-analytics-${formatDay(now)}.csv`;
    return new NextResponse(csv, {
      headers: {
        'Content-Type': 'text/csv; charset=utf-8',
        'Content-Disposition': `attachment; filename="${filename}"`,
      },
    });
  } catch (error) {
    console.error('Error exporting analytics:', error);
    return NextResponse.json(
      { error: 'Failed to export analytics' },
      { status: 500 }
    );
  }
}