/**
 * Smart notification's detail card in the REAL bell and sheet: the first card
 * opens by itself only on a measured wide pane; each item's card opens fresh
 * (no scroll offset carried from the last one); laid over a narrow pane the
 * card takes focus and the list under it leaves the tab order; the opaque
 * backing takes presses; and the open card counts as covering the page for the
 * cron notes read in view.
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { api } from '../api/client'
import { addNotification } from '../store/notificationsSlice'
import { sseConnected, sseSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { NotificationsBellButton } from '../shell/topbar/shellHeader'
import type { Notification } from '../types'
import { createTestStore, renderWithProviders } from './helpers'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

const cronView = vi.hoisted(() => ({ hidden: [] as boolean[] }))
vi.mock('../hooks/useAckCronNotesInView', () => ({
  useAckCronNotesInView: ({ hidden }: { hidden: boolean }) => { cronView.hidden.push(hidden) },
}))

const NOTES: Notification[] = [
  { kind: 'agent', title: 'Pick a branch', body: 'Which branch?\n\n'.repeat(40), ts: '1700000000.2', inbox: 'waiting' },
  { kind: 'agent', title: 'Renew the cert', body: 'It expires Friday.', ts: '1700000000.3', inbox: 'waiting' },
]

beforeAll(async () => {
  await import('../components/notifications/NotificationInbox')
}, 30_000)

/** A ResizeObserver that reports *width* for every element it observes. */
function measureAt(width: number) {
  vi.stubGlobal('ResizeObserver', class {
    constructor(private readonly cb: ResizeObserverCallback) {}
    observe() { this.cb([{ contentRect: { width } } as ResizeObserverEntry], this as unknown as ResizeObserver) }
    unobserve() {}
    disconnect() {}
  })
}

beforeEach(() => {
  cronView.hidden.length = 0
  vi.spyOn(api, 'pendingQuestions').mockResolvedValue([] as never)
  vi.spyOn(api, 'notificationInbox').mockResolvedValue({ enabled: true, items: [] })
  vi.spyOn(api, 'approvals').mockResolvedValue([])
})
afterEach(() => {
  localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function openBell(slots: ChatSlot[] = [], notes: Notification[] = NOTES) {
  localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
  const store = createTestStore()
  store.dispatch(sseConnected())
  store.dispatch(sseSlots(slots))
  for (const n of notes) store.dispatch(addNotification(n))
  renderWithProviders(<LocalOverlayRoot hidden={false}><NotificationsBellButton /></LocalOverlayRoot>, { store })
  const bell = screen.getByRole('button', { name: 'Notifications' })
  fireEvent.click(bell)
  await screen.findByTestId('notification-inbox-list', {}, LAZY_ROUTE_CHUNK)
  return { bell, store }
}
const rowToggle = (title: string) => screen.getAllByRole('button').find(b => b.hasAttribute('data-inbox-toggle') && b.textContent?.includes(title))!

describe('Smart notification card in the sheet', () => {
  it('opens the first card by itself only once the pane is measured wide', async () => {
    // No measure (the test DOM's observer never reports): the list shows, no card.
    await openBell()
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
  })

  it('opens the first card by itself on a measured wide pane', async () => {
    measureAt(1400)
    await openBell()
    expect(await screen.findByTestId('notification-inbox-card')).toBeInTheDocument()
  })

  it("opens the next item's card as a new card, not the last one's scrolled body", async () => {
    measureAt(1400)
    await openBell()
    await screen.findByTestId('notification-inbox-card')
    const firstBody = document.querySelector('[data-inbox-card-body]')!
    fireEvent.click(rowToggle('Renew the cert'))
    await waitFor(() => expect(screen.getByTestId('notification-inbox-card')).toHaveAttribute('data-inbox-card', expect.stringContaining('1700000000.3')))
    const nextBody = document.querySelector('[data-inbox-card-body]')!
    expect(nextBody).not.toBe(firstBody)
    expect(firstBody.isConnected).toBe(false)
  })

  it('the next wait in the same chat opens a new card, not the last one', async () => {
    measureAt(1400)
    const change: ChatSlot = { key: 's3', title: 'Config', messages: 2, running: false, needs_full_chat: true, last_activity_ts: '2026-12-22T10:00:00' }
    const { store } = await openBell([change], [])
    const first = await screen.findByTestId('notification-inbox-card')
    act(() => { store.dispatch(sseSlots([{ ...change, last_activity_ts: '2026-12-22T10:05:00' }])) })
    await waitFor(() => expect(first.isConnected).toBe(false))
    expect(screen.getByTestId('notification-inbox-card')).toBeInTheDocument()
  })

  it('laid over a narrow pane, the card takes focus and the list under it leaves the tab order', async () => {
    measureAt(700)
    await openBell()
    const list = screen.getByTestId('notification-inbox-list')
    const toggle = rowToggle('Pick a branch')
    toggle.focus()
    fireEvent.click(toggle)
    const card = await screen.findByTestId('notification-inbox-card')
    expect(screen.getByTestId('notification-inbox-card-back')).toBeInTheDocument()
    const wrapper = list.closest('[inert]')
    expect(wrapper).not.toBeNull()
    expect(wrapper).toHaveAttribute('aria-hidden', 'true')
    expect(card.contains(wrapper)).toBe(false)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { name: 'Pick a branch', level: 3 })))
    // Back: the list is reachable again.
    fireEvent.click(screen.getByTestId('notification-inbox-card-back'))
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-card')).toBeNull())
    expect(screen.getByTestId('notification-inbox-list').closest('[inert]')).toBeNull()
  })

  it('beside a wide pane the list stays in the tab order', async () => {
    measureAt(1400)
    await openBell()
    await screen.findByTestId('notification-inbox-card')
    expect(screen.getByTestId('notification-inbox-list').closest('[inert]')).toBeNull()
  })

  it('the backing takes presses: a press on it dismisses the sheet and reaches no page under it', async () => {
    measureAt(1400)
    const { bell } = await openBell()
    await screen.findByTestId('notification-inbox-card')
    const backing = screen.getByTestId('notification-inbox-backing')
    expect(backing.className.split(/\s+/)).toContain('pointer-events-auto')
    expect(backing.className.split(/\s+/)).not.toContain('pointer-events-none')
    fireEvent.pointerDown(backing); fireEvent.pointerUp(backing); fireEvent.click(backing)
    await waitFor(() => expect(bell).toHaveAttribute('aria-expanded', 'false'))
  })

  it('counts the open inbox card as covering the page for cron notes in view', async () => {
    measureAt(1400)
    await openBell()
    await screen.findByTestId('notification-inbox-card')
    expect(cronView.hidden.at(-1)).toBe(true)
  })
})
