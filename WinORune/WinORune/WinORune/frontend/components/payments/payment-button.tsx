'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Zap, Loader2 } from 'lucide-react'
import { toast } from 'sonner'

interface PaymentButtonProps {
  planId?: string
  planName?: string
  amount?: number
  userId?: string
  currentPlan?: string
  className?: string
}

export function PaymentButton({
  planId,
  planName,
  amount,
  userId,
  currentPlan,
  className
}: PaymentButtonProps) {
  const [loading, setLoading] = useState(false)
  const router = useRouter()

  const handleUpgrade = async () => {
    if (!planId) return

    setLoading(true)
    try {
      const response = await fetch('/api/payments', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ planId, userId: userId || 1 }),
      })

      if (!response.ok) {
        const error = await response.json()
        throw new Error(error.error || 'Failed to start payment')
      }

      const data = await response.json()

      toast.success('Payment session created', {
        description: `Redirecting you to complete your ${planName || 'Pro'} upgrade...`,
      })

      router.push(`/payment/redirect?transaction_id=${data.transaction_id}&plan_id=${planId}`)
    } catch (error) {
      console.error('Payment error:', error)
      toast.error('Payment failed', {
        description: error instanceof Error ? error.message : 'Please try again',
      })
    } finally {
      setLoading(false)
    }
  }

  // If user is already on a paid plan
  if (currentPlan && currentPlan !== 'free') {
    return (
      <Button className={className} variant="outline" disabled>
        Current Plan: {currentPlan}
      </Button>
    )
  }

  return (
    <Button
      className={className}
      onClick={handleUpgrade}
      disabled={loading}
    >
      {loading ? (
        <>
          <Loader2 className="h-4 w-4 mr-2 animate-spin" />
          Processing...
        </>
      ) : (
        <>
          <Zap className="h-4 w-4 mr-2" />
          {planName ? `Upgrade to ${planName}` : 'Upgrade Plan'}
        </>
      )}
    </Button>
  )
}