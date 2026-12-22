/**
 * The bell's inbox with its real hook: a half-picked answer survives closing
 * and reopening the sheet, a follow-up row says its sentence once, and a
 * `send_message` note offering the same choices as a live `[OPTIONS:]` reply is
 * listed once, and is never read by the client when that item leaves: only the
 * gateway's settle (its ack frame) reads it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useState } from 'react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../../api/client'
import { sseConnected, sseSlots } from '../../store/dashboardSlice'
import { ackNotificationByTs, addNotification } from '../../store/notificationsSlice'
import type { ChatSlot, Notification } from '../../types'
import { createTestStore } from '../../test/helpers'
import { InboxWithCard } from './InboxWithCard.testHarness'
import { useNotificationInbox } from './useNotificationInbox'

vi.mock('../../pages/chat/useJevAutoSend', () => ({ useJevAutoSend: () => false }))

const QUESTION = { slot: 's1', ask_id: 'q1', questions: [{ question: 'Which scope?', options: [{ label: 'Backend' }, { label: 'Frontend' }] }] }
const OPTIONS_ROW: ChatSlot = { key: 's2', title: 'PR fix', messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'], last_message: 'The Windows test timed out. Rerun or leave it?' }
const ASKS: Notification = { kind: 'agent', title: 'Rerun?', body: '1. Rerun\n2. Leave it', ts: '1700000000.1', inbox: 'waiting', asks_user: true, slot: 's2', asks_options: ['Rerun', 'Leave it'] }

function Harness() {
  const inbox = useNotificationInbox()
  const [shown, setShown] = useState(true)
  const noop = () => {}
  return <>
    <button type="button" onClick={() => setShown(v => !v)}>toggle sheet</button>
    {shown && <InboxWithCard inbox={inbox} onOpenChat={noop} onOpenUrl={noop} />}
  </>
}

function setup({ slots, notes = [], questions = [], inboxRead }: { slots: ChatSlot[]; notes?: Notification[]; questions?: unknown[]; inboxRead?: () => Promise<unknown> }) {
  const read = vi.spyOn(api, 'notificationInbox').mockImplementation((inboxRead ?? (async () => ({ enabled: true, items: [] }))) as never)
  vi.spyOn(api, 'pendingQuestions').mockResolvedValue(Object.assign(questions, { resolved: {} }) as never)
  vi.spyOn(api, 'approvals').mockResolvedValue([])
  const ack = vi.spyOn(api, 'ackNotification').mockResolvedValue(new Response('{}'))
  const store = createTestStore()
  store.dispatch(sseConnected())
  store.dispatch(sseSlots(slots))
  for (const n of notes) store.dispatch(addNotification(n))
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><Provider store={store}><MemoryRouter>
    <Harness />
  </MemoryRouter></Provider></QueryClientProvider>)
  return { store, ack, read }
}

beforeEach(() => vi.restoreAllMocks())
afterEach(() => vi.restoreAllMocks())

describe('useNotificationInbox', () => {
  it('keeps a half-picked answer across closing and reopening the sheet', async () => {
    setup({ slots: [{ key: 's1', title: 'Scope', messages: 1, running: false, needs_input: true }], questions: [QUESTION] })
    const frontend = await screen.findByRole('button', { name: 'Frontend' })
    fireEvent.click(frontend)
    expect(frontend).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'toggle sheet' }))
    expect(screen.queryByRole('button', { name: 'Frontend' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'toggle sheet' }))
    expect(await screen.findByRole('button', { name: 'Frontend' })).toHaveAttribute('aria-pressed', 'true')
  })

  it("titles a follow-up row with the reply, so the card's sentence shows once", async () => {
    setup({ slots: [OPTIONS_ROW] })
    expect((await screen.findAllByText('The Windows test timed out. Rerun or leave it?')).length).toBeGreaterThan(0)
    expect(within(screen.getByTestId('notification-inbox-card')).getAllByText('The session is waiting for your choice.')).toHaveLength(1)
  })

  it('lists an asks_user note once beside the live [OPTIONS:] item; the gateway, not the client, reads it once answered', async () => {
    const { store, ack } = setup({ slots: [OPTIONS_ROW], notes: [ASKS] })
    await screen.findAllByText('The Windows test timed out. Rerun or leave it?')
    expect(screen.getAllByRole('listitem')).toHaveLength(1)
    expect(screen.queryByText('Rerun?')).toBeNull()
    // The pick was sent: the session runs on, and the live item leaves.
    act(() => { store.dispatch(sseSlots([{ ...OPTIONS_ROW, running: true }])) })
    expect((await screen.findAllByText('Rerun?')).length).toBeGreaterThan(0)
    expect(ack).not.toHaveBeenCalled()
    // The gateway settled the note where the answer landed: its ack frame reads it.
    act(() => { store.dispatch(ackNotificationByTs(ASKS.ts)) })
    await waitFor(() => expect(screen.getByTestId('notification-inbox-empty')).toBeInTheDocument())
    expect(ack).not.toHaveBeenCalled()
  })

  it('a folded choice whose chat closes becomes the note on its own, unread, and the client sends no ack', async () => {
    const { store, ack } = setup({ slots: [OPTIONS_ROW], notes: [ASKS] })
    await screen.findAllByText('The Windows test timed out. Rerun or leave it?')
    expect(screen.getAllByRole('listitem')).toHaveLength(1)
    expect(screen.queryByText('Rerun?')).toBeNull()
    // The chat is closed without an answer: its live choice leaves the list.
    act(() => { store.dispatch(sseSlots([])) })
    expect((await screen.findAllByText('Rerun?')).length).toBeGreaterThan(0)
    // The live row collapses away; the note stays as the one row.
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(1))
    expect(store.getState().notifications.items.find(n => n.ts === ASKS.ts)?.acked).toBeFalsy()
    expect(ack).not.toHaveBeenCalled()
  })

  it("joins the gateway's context onto the live item", async () => {
    setup({ slots: [OPTIONS_ROW], inboxRead: async () => ({ enabled: true, items: [
      { id: 'options:s2:', slot: 's2', brief: { reply: { text: 'Two ways to go.\n\nRerun, or leave it.', truncated: false } }, context: { request: { text: 'Make the CI green', truncated: false } } },
    ] }) })
    expect(await screen.findByText('Make the CI green')).toBeInTheDocument()
    expect(await screen.findByText('Rerun, or leave it.')).toBeInTheDocument()
  })

  it("a second wait in the same chat never shows the first wait's context", async () => {
    const CHANGE: ChatSlot = { key: 's3', title: 'Config', messages: 2, running: false, needs_full_chat: true, last_activity_ts: '2026-12-22T10:00:00' }
    const reply = (request: string) => ({ enabled: true, items: [{ id: 'chat:s3', slot: 's3', context: { request: { text: request, truncated: false } } }] })
    let second: (v: unknown) => void = () => {}
    const reads = [async () => reply('Raise the cache size'), () => new Promise(resolve => { second = resolve })]
    const { store } = setup({ slots: [CHANGE], inboxRead: () => (reads.shift() ?? reads[0])() as Promise<unknown> })
    expect(await screen.findByText('Raise the cache size')).toBeInTheDocument()
    // The first change card was resolved and the person asked for another: the same
    // chat waits again, with newer activity.
    act(() => { store.dispatch(sseSlots([{ ...CHANGE, last_activity_ts: '2026-12-22T10:05:00' }])) })
    await waitFor(() => expect(screen.queryByText('Raise the cache size')).toBeNull())
    act(() => second(reply('Turn the cache off')))
    expect(await screen.findByText('Turn the cache off')).toBeInTheDocument()
  })

  it('a failed context read leaves the list and the answer working, with no notice of its own', async () => {
    const { read } = setup({ slots: [{ key: 's1', title: 'Scope', messages: 1, running: false, needs_input: true }], questions: [QUESTION],
      inboxRead: async () => { throw new Error('inbox read failed') } })
    const frontend = await screen.findByRole('button', { name: 'Frontend' })
    await waitFor(() => expect(read).toHaveBeenCalled())
    fireEvent.click(frontend)
    expect(frontend).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /Send answer/ })).toBeEnabled()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByTestId('notification-inbox-brief')).toBeNull()
  })

  it('a failed inbox read is retried on its own, so a recovered gateway still reaches the card', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let calls = 0
      const note: Notification = { kind: 'agent', title: 'Renew the cert', body: 'It expires Friday.', ts: '1700000000.9', inbox: 'waiting' }
      const { read } = setup({ slots: [], notes: [note],
        inboxRead: async () => { calls += 1; if (calls === 1) throw new Error('inbox read failed'); return { enabled: true, items: [] } } })
      await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
      // Settled: nothing else asks again before the retry interval.
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000) })
      expect(read).toHaveBeenCalledTimes(1)
      await act(async () => { await vi.advanceTimersByTimeAsync(26_000) })
      await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
    } finally {
      vi.useRealTimers()
    }
  })

  it("lists a Bot's reply note once as its live choice, and leaves reading it to the gateway when the choice is answered", async () => {
    const row: ChatSlot = { ...OPTIONS_ROW, options_ts: '2026-12-22T07:37:41.768396+00:00' }
    const reply: Notification = { kind: 'agent', channel: 'system.member', title: 'notifbot', body: 'Rerun or leave it?\n[OPTIONS: Rerun | Leave it]',
      ts: '1700000000.2', inbox: 'waiting', slot: 's2', reply_ts: '2026-12-22T07:37:41.768396+00:00' }
    const { store, ack } = setup({ slots: [row], notes: [reply] })
    await screen.findAllByText('The Windows test timed out. Rerun or leave it?')
    expect(screen.getAllByRole('listitem')).toHaveLength(1)
    act(() => { store.dispatch(sseSlots([{ ...row, running: true }])) })
    expect((await screen.findAllByText('notifbot')).length).toBeGreaterThan(0)
    expect(ack).not.toHaveBeenCalled()
    act(() => { store.dispatch(ackNotificationByTs(reply.ts)) })
    await waitFor(() => expect(screen.getByTestId('notification-inbox-empty')).toBeInTheDocument())
    expect(ack).not.toHaveBeenCalled()
  })

  it('keeps an asks_user note that asks other choices, and leaves it unread when the live item is answered', async () => {
    const other: Notification = { ...ASKS, title: 'Which branch?', body: '1. main\n2. release', asks_options: ['main', 'release'] }
    const { store, ack } = setup({ slots: [OPTIONS_ROW], notes: [other] })
    await screen.findAllByText('The Windows test timed out. Rerun or leave it?')
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    act(() => { store.dispatch(sseSlots([{ ...OPTIONS_ROW, running: true }])) })
    await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(1))
    expect((await screen.findAllByText('Which branch?')).length).toBeGreaterThan(0)
    expect(ack).not.toHaveBeenCalled()
  })

  it('a refused Done brings the note back with the reason', async () => {
    const lone: Notification = { kind: 'cron', title: 'Renew the cert', body: 'It expires Friday.', ts: '1700000000.9', inbox: 'waiting', slot: 's9' }
    const { ack } = setup({ slots: [], notes: [lone], inboxRead: async () => ({ enabled: true, items: [
      { id: `note:${lone.ts}`, slot: 's9', answer: [{ action: 'ack', method: 'POST', path: '/api/notifications/ack', body: { ts: lone.ts } }] },
    ] }) })
    ack.mockRejectedValueOnce(new Error('403'))
    const done = await within(screen.getByTestId('notification-inbox-card')).findByRole('button', { name: 'Done' })
    await act(async () => { fireEvent.click(done) })
    // It names the note: the card open by then can be another item's.
    expect(await screen.findByText("Couldn't mark “Renew the cert” done. Try again.")).toBeInTheDocument()
    expect(screen.getAllByText('Renew the cert').length).toBeGreaterThan(0)
  })

  it("a note's Done waits for the gateway's read, and a failed read says why it is missing", async () => {
    const lone: Notification = { kind: 'cron', title: 'Renew the cert', body: 'It expires Friday.', ts: '1700000000.9', inbox: 'waiting', slot: 's9' }
    setup({ slots: [], notes: [lone], inboxRead: async () => { throw new Error('inbox read failed') } })
    expect(await screen.findByText("Couldn't check whether you can mark this done here. Done shows once that check works.")).toBeInTheDocument()
    expect(within(screen.getByTestId('notification-inbox-card')).queryByRole('button', { name: 'Done' })).toBeNull()
  })

  it('a later choice in the same chat does not take the unsent pick made for the earlier one', async () => {
    const first: ChatSlot = { ...OPTIONS_ROW, options_ts: 'r1' }
    const { store } = setup({ slots: [first] })
    const rerun = await screen.findByRole('button', { name: 'Rerun' })
    fireEvent.click(rerun)
    expect(rerun).toHaveAttribute('aria-pressed', 'true')
    act(() => { store.dispatch(sseSlots([{ ...first, options_ts: 'r2' }])) })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Rerun' })).toHaveAttribute('aria-pressed', 'false'))
  })

  it('lists an asks_user note on its own when no live item offers its choices', async () => {
    const { ack } = setup({ slots: [{ ...OPTIONS_ROW, has_options: false, options: [] }], notes: [ASKS] })
    expect((await screen.findAllByText('Rerun?')).length).toBeGreaterThan(0)
    expect(ack).not.toHaveBeenCalled()
  })
})
