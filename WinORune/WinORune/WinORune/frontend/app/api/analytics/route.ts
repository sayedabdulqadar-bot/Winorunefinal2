import { NextRequest, NextResponse } from 'next/server';
import { getUser } from '@/lib/db/queries';
import { getAnalyticsData, emptyAnalytics } from '@/lib/db/analytics-queries';

// Force dynamic rendering to prevent build-time database access
export const dynamic = 'force-dynamic';

export async function GET(request: NextRequest) {
  try {
    const user = await getUser();
    if (!user) {
      return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
    }

    const { searchParams } = new URL(request.url);
    const parsedStart = new Date(searchParams.get('start_date') || '');
    const parsedEnd = new Date(searchParams.get('end_date') || '');
    const now = new Date();
    const start = isNaN(parsedStart.getTime()) ? new Date(now.getTime() - 30 * 86400000) : parsedStart;
    const end = isNaN(parsedEnd.getTime()) ? now : parsedEnd;

    const data = await getAnalyticsData(start, end);

    return NextResponse.json(data);
  } catch (error) {
    console.error('Error fetching analytics:', error);
    return NextResponse.json(emptyAnalytics());
  }
}