import { createFileRoute } from '@tanstack/react-router'
import { AlertTriangle, Database } from 'lucide-react'
import { PageHeader } from '../../components/PageHeader'
import { PopiEconomicsPanel } from '../../components/PopiEconomicsPanel'
import {
  getPopiEconomics,
  getSn118InfraCosts,
} from '../../server/admin.functions'

export const Route = createFileRoute('/_authenticated/popi-economics')({
  loader: async () => {
    const [snapshot, infraCosts] = await Promise.all([
      getPopiEconomics({ data: { window: 'since_popi_enforce' } }),
      getSn118InfraCosts(),
    ])
    return { snapshot, infraCosts }
  },
  pendingComponent: PopiEconomicsPending,
  errorComponent: PopiEconomicsError,
  component: PopiEconomicsPage,
})

function PopiEconomicsPage() {
  const { snapshot, infraCosts } = Route.useLoaderData()
  const { user } = Route.useRouteContext()
  return (
    <div>
      <PageHeader
        label="SN118 unit economics"
        title="PoPI economics & cost meters"
        description="Authoritative Postgres-backed SN118 P&L: exact submission fees net of buyback-burn, 4-lane hosted inference, PoPI council LLM spend, Cathedral attestations, deferred scoring liability, and CAS-audited fixed infrastructure."
        aside={
          <div className="flex items-center gap-2 rounded-full border border-[var(--line)] bg-[var(--panel)] px-3 py-2 text-xs text-[var(--muted-strong)]">
            <Database className="h-3.5 w-3.5 text-[var(--acid)]" />
            Database backed
          </div>
        }
      />
      <div className="mt-6">
        <PopiEconomicsPanel
          initialSnapshot={snapshot}
          initialInfraCosts={infraCosts}
          readOnly={user.accessLevel === 'read'}
        />
      </div>
    </div>
  )
}

function PopiEconomicsPending() {
  return (
    <div className="mt-6 space-y-5" aria-label="Loading PoPI economics">
      <div className="h-24 animate-pulse rounded-xl bg-white/[0.035]" />
      <div className="h-36 animate-pulse rounded-xl bg-white/[0.035]" />
      <div className="h-56 animate-pulse rounded-xl bg-white/[0.035]" />
    </div>
  )
}

function PopiEconomicsError({ error }: { error: unknown }) {
  return (
    <div className="mx-auto mt-6 max-w-2xl rounded-xl border border-[var(--red)]/25 bg-[var(--red-dim)] p-6">
      <AlertTriangle className="h-6 w-6 text-[var(--red)]" />
      <h2 className="mt-4 text-lg font-semibold">PoPI economics is unavailable</h2>
      <p className="mt-2 text-sm leading-6 text-[var(--muted-strong)]">
        {error instanceof Error ? error.message : 'An unexpected error occurred'}
      </p>
      <p className="mt-3 text-xs text-[var(--muted)]">
        Confirm the platform PoPI economics and infra-cost endpoints are deployed and Backroom has its admin token.
      </p>
    </div>
  )
}
