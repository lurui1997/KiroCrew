import { useQuery } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'

/** One line while the gateway drafts skill proposals, in the Skills tab and the bell.
 *  Reads the review queue's own query, which `skills.drafting_changed` refreshes.
 *  `reportsFailure`: the feed says a read failed (`askAgent` as in `ErrorNotice`); the Capabilities rail does so for the tab. */
export default function SkillDraftingStatus({ className = '', reportsFailure = false, askAgent = false }: { className?: string; reportsFailure?: boolean; askAgent?: boolean }) {
  const { data, error } = useQuery<{ drafting?: boolean }>({
    queryKey: ['skills-pending'],
    queryFn: () => api.skillsPending(),
    // As the review queue: the interval covers a frame missed while the socket was down.
    refetchInterval: 30000,
    staleTime: 0,
    refetchOnMount: 'always',
  })
  // A failed re-read keeps the old `data`, so the failure is answered first.
  if (error && reportsFailure) return <ErrorNotice askAgent={askAgent} variant="inline" impact="minor" className={className} title={i18nT('pages.capabilitiesPage.skills_awaiting_review_failed')} message={error.message} messagePlacement="below" />
  if (error || !data?.drafting) return null
  return (
    <div role="status" data-testid="skill-drafting-status" className={`flex items-center gap-2 text-[12px] text-muted ${className}`}>
      <Loader2 size={14} className="animate-spin shrink-0" aria-hidden="true" />
      <span className="min-w-0">{i18nT('pages.overview.skillsTab.drafting_status')}</span>
    </div>
  )
}
