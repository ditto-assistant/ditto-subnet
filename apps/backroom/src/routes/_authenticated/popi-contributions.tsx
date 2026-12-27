import { createFileRoute } from '@tanstack/react-router'
import { PageHeader } from '../../components/PageHeader'
import { PopiContributionsPanel } from '../../components/PopiContributionsPanel'
import { getPopiContributions } from '../../server/admin.functions'

export const Route = createFileRoute('/_authenticated/popi-contributions')({
  loader: () => getPopiContributions(),
  errorComponent: ({ error }) => (
    <div role="alert" className="mt-6 text-sm">
      <h2 className="text-lg font-semibold">Merged contributions are unavailable</h2>
      <p className="mt-2">{error instanceof Error ? error.message : 'An unexpected error occurred'}</p>
    </div>
  ),
  component: PopiContributionsPage,
})

function PopiContributionsPage() {
  return (
    <div>
      <PageHeader
        label="SN118 PoPI"
        title="Merged contributions"
        description="Published tasks, the pull requests offered for them, what GitHub says about each, and what each would have received. Preview, not paid."
      />
      <div className="mt-6">
        <PopiContributionsPanel {...Route.useLoaderData()} />
      </div>
    </div>
  )
}
