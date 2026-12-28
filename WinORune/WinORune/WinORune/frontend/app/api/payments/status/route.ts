import { NextRequest, NextResponse } from 'next/server';
import { getDb } from '@/lib/db/drizzle';
import { paymentTransactions, users } from '@/lib/db/schema';
import { eq } from 'drizzle-orm';

const PLAN_LIMITS: Record<string, { alertsLimit: number; accountTier: string }> = {
  starter: { alertsLimit: 50, accountTier: 'starter' },
  professional: { alertsLimit: 1000000, accountTier: 'professional' },
  enterprise: { alertsLimit: 1000000, accountTier: 'enterprise' },
};

export async function POST(request: NextRequest) {
  try {
    const body = await request.json();
    const merchantTransactionId = body.merchant_transaction_id || body.transaction_id;

    if (!merchantTransactionId) {
      return NextResponse.json({ error: 'Transaction ID is required' }, { status: 400 });
    }

    const db = await getDb();
    const [transaction] = await db
      .select()
      .from(paymentTransactions)
      .where(eq(paymentTransactions.transactionId, merchantTransactionId))
      .limit(1);

    if (!transaction) {
      return NextResponse.json({
        success: false,
        payment_status: 'FAILED',
        message: 'Transaction not found',
      });
    }

    if (transaction.status === 'SUCCESS') {
      return NextResponse.json({
        success: true,
        payment_status: 'SUCCESS',
        message: 'Payment already completed',
        transaction_id: transaction.transactionId,
      });
    }

    // Simulate the payment gateway approving the transaction
    const now = new Date();
    await db
      .update(paymentTransactions)
      .set({ status: 'SUCCESS', completedAt: now })
      .where(eq(paymentTransactions.transactionId, merchantTransactionId));

    // Upgrade the user's plan
    let planId: string | undefined;
    try {
      const metadata = transaction.metadata ? JSON.parse(transaction.metadata) : {};
      planId = metadata.planId;
    } catch {
      // Ignore malformed metadata
    }

    const planInfo = planId ? PLAN_LIMITS[planId] : undefined;
    if (planInfo) {
      await db
        .update(users)
        .set({
          accountTier: planInfo.accountTier,
          alertsLimit: planInfo.alertsLimit,
          planName: transaction.planName,
          subscriptionStatus: 'active',
          lastPaymentAt: now,
          stripeSubscriptionId: `mock_${merchantTransactionId}`,
        })
        .where(eq(users.id, transaction.userId));
    }

    return NextResponse.json({
      success: true,
      payment_status: 'SUCCESS',
      message: 'Payment completed successfully!',
      transaction_id: transaction.transactionId,
      plan_id: planId,
    });
  } catch (error) {
    console.error('Error checking payment status:', error);
    return NextResponse.json(
      { success: false, payment_status: 'FAILED', message: 'Failed to verify payment status' },
      { status: 500 }
    );
  }
}