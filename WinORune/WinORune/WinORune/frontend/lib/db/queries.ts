// Auth removed - handled by authentik reverse proxy
// User info will be passed via headers from authentik
import type { ActivityLog, User } from './schema';
import { getDb } from './drizzle';
import { users } from './schema';
import { eq } from 'drizzle-orm';

export async function getUser(): Promise<User | null> {
  const db = await getDb();
  const result = await db.select().from(users).limit(1);
  return result.length > 0 ? (result[0] as User) : null;
}

export async function getUserById(id: string): Promise<User | null> {
  const db = await getDb();
  const result = await db.select().from(users).where(eq(users.id, parseInt(id, 10))).limit(1);
  return result.length > 0 ? (result[0] as User) : null;
}

export async function getActivityLogs(): Promise<ActivityLog[]> {
  // Auth is handled by authentik reverse proxy
  return [];
}