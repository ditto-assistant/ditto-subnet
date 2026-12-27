import { createFileRoute } from '@tanstack/react-router'
import { AlertTriangle } from 'lucide-react'
import { PageHeader } from '../../components/PageHeader'
import { PopiRewardsPanel } from '../../components/PopiRewardsPanel'
import { listPopiReadyToReward } from '../../server/admin.functions'

export const Route = createFileRoute('/_authenticated/popi-rewards')({
  loader: () => listPopiReadyToReward({ data: {} }),
  pendingComponent: PopiRewardsPending,
  errorComponent: PopiRewardsError,
  component: PopiRewardsPage,
})

function PopiRewardsPage() {
  const page = Route.useLoaderData()
  const { user } = Route.useRouteContext()
  return (
    <div>
      <PageHeader
        label="SN118 PoPI"
        title="Ready to reward"
        description="Accepted improvements whose on/off test qualifies and that have no receipt yet. Check the details, then confirm to mint. Nothing is minted automatically."
      />
      <PopiRewardsPanel initialPage={page} readOnly={user.accessLevel === 'read'} />
    </div>
  )
}

function PopiRewardsPending() {
  return (
    <div className="mt-6 space-y-5" aria-label="Loading improvements ready to reward">
      <div className="h-48 animate-pulse rounded-xl bg-white/[0.035]" />
    </div>
  )
}

function PopiRewardsError({ error }: { error: unknown }) {
  return (
    <div className="mx-auto mt-6 max-w-2xl rounded-xl border border-[var(--red)]/25 bg-[var(--red-dim)] p-6">
      <AlertTriangle className="h-6 w-6 text-[var(--red)]" />
      <h2 className="mt-4 text-lg font-semibold">Ready to reward is unavailable</h2>
      <p className="mt-2 text-sm leading-6 text-[var(--muted-strong)]">
        {error instanceof Error ? error.message : 'An unexpected error occurred'}
      </p>
    </div>
  )
}
