import { NextRequest, NextResponse } from 'next/server';
import crypto from 'crypto';
import { getDb } from '@/lib/db/drizzle';
import { paymentTransactions } from '@/lib/db/schema';

const PLANS: Record<string, { amount: number; planName: string }> = {
  starter: { amount: 999, planName: 'Starter' },
  professional: { amount: 4999, planName: 'Professional' },
};

export async function POST(request: NextRequest) {
  try {
    const body = await request.json();
    const planId = body.planId as string;
    const userId = Number(body.userId || 1);

    const plan = PLANS[planId];
    if (!plan) {
      return NextResponse.json({ error: 'Invalid plan' }, { status: 400 });
    }

    const transactionId = crypto.randomBytes(16).toString('hex');

    const db = await getDb();
    const [transaction] = await db
      .insert(paymentTransactions)
      .values({
        userId,
        transactionId,
        amount: plan.amount,
        currency: 'INR',
        planName: plan.planName,
        status: 'PENDING',
        paymentMethod: 'mock',
        metadata: JSON.stringify({ planId }),
      })
      .returning();

    if (!transaction) {
      return NextResponse.json({ error: 'Failed to create payment session' }, { status: 500 });
    }

    const origin = request.headers.get('origin') || 'http://localhost:3000';

    return NextResponse.json({
      success: true,
      transaction_id: transactionId,
      merchant_transaction_id: transactionId,
      amount: plan.amount,
      currency: 'INR',
      plan_id: planId,
      redirect_url: `${origin}/payment/redirect?transaction_id=${transactionId}&plan_id=${planId}`,
    });
  } catch (error) {
    console.error('Error creating payment session:', error);
    return NextResponse.json({ error: 'Failed to create payment session' }, { status: 500 });
  }
}