// Analytics queries sourced from real incident and AI action data
import { getDb } from './drizzle';
import { incidents, aiActions } from './schema';
import { and, gte, lte } from 'drizzle-orm';
import type { AnalyticsData } from '../types';

const SEVERITIES = ['critical', 'high', 'medium', 'low'] as const;

export function emptyAnalytics(): AnalyticsData {
  return {
    incidents_over_time: [],
    resolution_time_trend: [],
    success_rate_trend: [],
    incident_by_service: [],
    cost_savings: { total_saved: 0, breakdown: [] },
  };
}

export function formatDay(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

export async function getAnalyticsData(startDate: Date, endDate: Date): Promise<AnalyticsData> {
  try {
    const start = new Date(startDate);
    start.setHours(0, 0, 0, 0);
    const end = new Date(endDate);
    end.setHours(23, 59, 59, 999);

    const db = await getDb();

    const [incidentRows, actionRows] = await Promise.all([
      db
        .select({
          severity: incidents.severity,
          status: incidents.status,
          title: incidents.title,
          createdAt: incidents.createdAt,
          resolvedAt: incidents.resolvedAt,
          source: incidents.source,
        })
        .from(incidents)
        .where(and(gte(incidents.createdAt, start), lte(incidents.createdAt, end))),
      db
        .select({
          status: aiActions.status,
          createdAt: aiActions.createdAt,
        })
        .from(aiActions)
        .where(and(gte(aiActions.createdAt, start), lte(aiActions.createdAt, end))),
    ]);

    const dayCount = Math.max(1, Math.round((end.getTime() - start.getTime()) / 86400000) + 1);
    const days: Date[] = [];
    const dayIndex = new Map<string, number>();
    for (let i = 0; i < dayCount; i++) {
      const day = new Date(start);
      day.setDate(start.getDate() + i);
      days.push(day);
      dayIndex.set(formatDay(day), i);
    }

    const incidentBuckets = days.map(() => ({ critical: 0, high: 0, medium: 0, low: 0 }));
    const resolutionBuckets = days.map(() => ({ total: 0, count: 0 }));
    const successBuckets = days.map(() => ({ completed: 0, total: 0 }));
    const serviceCounts = new Map<string, number>();
    const monthlySavings = new Map<string, number>();
    const BASELINE_MINUTES = 60;
    const RATE_PER_MINUTE = 25;
    let totalSaved = 0;

    for (const row of incidentRows) {
      const idx = dayIndex.get(formatDay(new Date(row.createdAt)));
      if (idx === undefined) continue;

      const severity = row.severity;
      if ((SEVERITIES as readonly string[]).includes(severity)) {
        incidentBuckets[idx][severity as keyof (typeof incidentBuckets)[number]] += 1;
      }

      const service = row.source?.trim() || 'unknown';
      serviceCounts.set(service, (serviceCounts.get(service) || 0) + 1);

      if (row.resolvedAt && row.createdAt) {
        const minutes = (new Date(row.resolvedAt).getTime() - new Date(row.createdAt).getTime()) / 60000;
        if (minutes >= 0) {
          resolutionBuckets[idx].total += minutes;
          resolutionBuckets[idx].count += 1;
        }
        if (minutes >= 0 && minutes < BASELINE_MINUTES) {
          const saved = Math.round((BASELINE_MINUTES - minutes) * RATE_PER_MINUTE);
          const month = formatDay(new Date(row.createdAt)).slice(0, 7);
          monthlySavings.set(month, (monthlySavings.get(month) || 0) + saved);
          totalSaved += saved;
        }
      }
    }

    for (const row of actionRows) {
      const idx = dayIndex.get(formatDay(new Date(row.createdAt)));
      if (idx === undefined) continue;
      successBuckets[idx].total += 1;
      if (row.status === 'completed') {
        successBuckets[idx].completed += 1;
      }
    }

    const incidents_over_time = days.map((day, i) => ({
      date: formatDay(day),
      critical: incidentBuckets[i].critical,
      high: incidentBuckets[i].high,
      medium: incidentBuckets[i].medium,
      low: incidentBuckets[i].low,
    }));

    const resolution_time_trend = days.map((day, i) => ({
      date: formatDay(day),
      avg_minutes: resolutionBuckets[i].count > 0
        ? Math.round(resolutionBuckets[i].total / resolutionBuckets[i].count)
        : 0,
    }));

    const success_rate_trend = days.map((day, i) => ({
      date: formatDay(day),
      rate: successBuckets[i].total > 0
        ? Math.round((successBuckets[i].completed / successBuckets[i].total) * 100)
        : 0,
    }));

    const incident_by_service = [...serviceCounts.entries()]
      .map(([service, count]) => ({ service, count }))
      .sort((a, b) => b.count - a.count);

    const cost_savings = {
      total_saved: totalSaved,
      breakdown: [...monthlySavings.entries()]
        .map(([month, amount]) => ({ month, amount }))
        .sort((a, b) => a.month.localeCompare(b.month)),
    };

    return {
      incidents_over_time,
      resolution_time_trend,
      success_rate_trend,
      incident_by_service,
      cost_savings,
    };
  } catch (error) {
    console.error('Error fetching analytics data:', error);
    return emptyAnalytics();
  }
}