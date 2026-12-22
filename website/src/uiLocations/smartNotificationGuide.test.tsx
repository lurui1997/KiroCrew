/**
 * The guide's way to the bell's two bodies: Open inbox (Smart notification
 * off) and the inbox list (on) both keep a `ui.show` plan, whose bell step
 * carries the setting as a predicate the bell itself reports, so the guide
 * never opens the bell onto the other body.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { api } from '../api/client'
import { createTestStore } from '../test/helpers'
import { GUIDE_PLANS } from './guidePlans.gen'
import { UI_CONDITION_OPPOSITES } from './conditions'
import { GUIDE_PREDICATE_EVALUATORS } from '../guide/guidePredicates'
import { WithNotificationInbox } from '../components/notifications/useNotificationInbox'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'

vi.mock('../pages/chat/command-center/useCommandCenter', () => ({
  useCommandCenter: () => ({
    attention: [], connected: true, stale: false, loading: false,
    onQuestionDraftChange: () => {}, questionDraft: () => undefined,
    restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {},
  }),
}))

const bellStep = (id: string) => GUIDE_PLANS[id]?.placements[0]?.steps[0]

beforeEach(() => { vi.resetAllMocks() })
afterEach(() => {
  localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
  vi.restoreAllMocks()
})

describe('Smart notification in the guide', () => {
  it('keeps a plan to Open inbox and to the inbox list, each gated at the bell on the setting', () => {
    expect(GUIDE_PLANS['shell.notifications.open-inbox']).toBeDefined()
    expect(GUIDE_PLANS['notifications.inbox.list']).toBeDefined()
    expect(bellStep('shell.notifications.open-inbox')).toMatchObject({ location: 'shell.notifications', requires: ['smart_notification_off'] })
    expect(bellStep('notifications.inbox.list')).toMatchObject({ location: 'shell.notifications', requires: ['smart_notification_on'] })
    expect(UI_CONDITION_OPPOSITES).toContainEqual(['smart_notification_off', 'smart_notification_on'])
  })

  it.each([false, true])('the bell reports the setting (on: %s) to the guide', async on => {
    vi.spyOn(api, 'kirocrewConfig').mockImplementation(async () => ({ dashboard: { smart_notification: on } }) as never)
    expect(GUIDE_PREDICATE_EVALUATORS.smart_notification_on()).toBeNull()
    const view = render(<QueryClientProvider client={new QueryClient()}><Provider store={createTestStore()}>
      <WithNotificationInbox>{() => null}</WithNotificationInbox>
    </Provider></QueryClientProvider>)
    await waitFor(() => expect(GUIDE_PREDICATE_EVALUATORS.smart_notification_on()).toBe(on))
    expect(GUIDE_PREDICATE_EVALUATORS.smart_notification_off()).toBe(!on)
    view.unmount()
    expect(GUIDE_PREDICATE_EVALUATORS.smart_notification_on()).toBeNull()
  })
})
