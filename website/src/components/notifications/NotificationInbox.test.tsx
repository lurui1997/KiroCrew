/**
 * The bell's inbox (Smart notification): the list is compact rows with no answer
 * control; a row opens its detail card (the first one opens by itself on a wide
 * sheet); answering moves the card to the next item while the answered row
 * leaves; the last answer closes the card and shows the empty state; Up and Down
 * move between rows; on a narrow sheet the card stands alone with Back; the
 * header offers no way to the notes that need nothing.
 */
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MotionGlobalConfig } from 'framer-motion'
import { shallowEqual } from 'react-redux'
import { api } from '../../api/client'
import { useState } from 'react'
import { useAppDispatch, useAppSelector } from '../../store'
import { ackNotification, addNotification, approvalDecisionBegan, approvalDecisionSettled, approvalMarks, endApprovalRow } from '../../store/notificationsSlice'
import type { ChatSlot, Notification } from '../../types'
import { createTestStore } from '../../test/helpers'
import { InboxWithCard } from './InboxWithCard.testHarness'
import { nextOpenAfterLeave, rowStep } from './NotificationInbox'
import { buildInboxItems } from './notificationInboxModel'
import type { NotificationInboxData } from './useNotificationInbox'
import type { AttentionItem } from '../../pages/chat/command-center/model'

const slot = (key: string, extra: Partial<ChatSlot> = {}): ChatSlot => ({ key, messages: 0, running: false, ...extra })
const ROW: Notification = {
  kind: 'approval', title: 'Tool approval: shell', body: 'git push origin HEAD', ts: '1700000000.5',
  _local: true, approval_id: 'a1', approval_instance: 'i1', slot: 's1',
}
const NOTE: Notification = { kind: 'agent', title: 'Pick a branch', body: 'Which branch?', ts: '1700000100.5', inbox: 'waiting', slot: 's1' }

/** The inbox as the bell builds it, from the store's notes alone. */
function Harness(props: { onOpenChat?: () => void; narrow?: boolean }) {
  const notes = useAppSelector(s => s.notifications.items)
  const marks = useAppSelector(s => approvalMarks(s.notifications), shallowEqual)
  const slots = useAppSelector(s => s.dashboard.slots)
  const dispatch = useAppDispatch()
  const items = buildInboxItems({ attention: [], notes, marks, slots })
  const inbox: NotificationInboxData = {
    items,
    // As the gateway's read answers the owner: every note may be marked done.
    loading: false, stale: false, onQuestionDraftChange: () => {}, questionDraft: () => undefined, extras: new Map(items.filter(i => i.kind === 'note').map(i => [i.id, { ackable: true }])), restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false,
    ackNote: ts => { void dispatch(ackNotification(ts)) }, ackFailed: {},
  }
  return <InboxWithCard inbox={inbox} narrow={props.narrow} onOpenChat={props.onOpenChat} />
}

function setup(notes: Notification[], props: Parameters<typeof Harness>[0] = {}) {
  const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
  for (const n of notes) store.dispatch(addNotification(n))
  render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
    <Harness {...props} />
  </MemoryRouter></Provider></QueryClientProvider>)
  return store
}
const toggles = () => Array.from(document.querySelectorAll<HTMLElement>('[data-inbox-toggle]'))

afterEach(() => vi.restoreAllMocks())
const list = () => screen.getByRole('list', { name: 'Waiting on you' })
const card = () => screen.getByTestId('notification-inbox-card')
const skipMotion = () => { MotionGlobalConfig.skipAnimations = true; onTestFinished(() => { MotionGlobalConfig.skipAnimations = false }) }

describe('NotificationInbox: the list', () => {
  it('lists compact rows with their chat and no answer control, the first card open and marked', () => {
    setup([ROW, NOTE])
    expect(screen.getByRole('heading', { name: 'Waiting on you' })).toBeInTheDocument()
    expect(screen.getByTestId('notification-inbox-count')).toHaveTextContent('2')
    expect(within(list()).getAllByRole('listitem')).toHaveLength(2)
    const [first, second] = toggles()
    expect(first).toHaveTextContent('Tool approval: shell')
    expect(first).toHaveTextContent('Runtime Fabric')
    expect(first).toHaveAttribute('aria-current', 'true')
    expect(second).not.toHaveAttribute('aria-current')
    // The rows answer nothing: every control in the list is a row's own opener.
    expect(within(list()).getAllByRole('button')).toEqual(toggles())
    expect(within(list()).queryByRole('button', { name: /^(Approve|Reject|Done)$/ })).toBeNull()
    expect(within(card()).getByRole('heading', { name: 'Tool approval: shell' })).toBeInTheDocument()
  })

  it('opens a row with Enter and moves between rows with Up and Down', () => {
    setup([ROW, NOTE])
    const [first, second] = toggles()
    first.focus()
    fireEvent.keyDown(first, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(second)
    fireEvent.keyDown(second, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(second)
    fireEvent.keyDown(second, { key: 'Enter' })
    expect(second).toHaveAttribute('aria-current', 'true')
    expect(within(card()).getByRole('heading', { name: 'Pick a branch' })).toBeInTheDocument()
    fireEvent.keyDown(second, { key: 'ArrowUp' })
    expect(document.activeElement).toBe(first)
  })

  it('opens the chat from the card, and the header offers no way to the notes that need nothing', () => {
    const onOpenChat = vi.fn()
    setup([NOTE], { onOpenChat })
    const header = screen.getByTestId('notification-inbox').firstElementChild as HTMLElement
    expect(header.querySelectorAll('button, a, [role="button"], [role="link"]')).toHaveLength(0)
    expect(header).toHaveTextContent(/^Waiting on you1$/)
    fireEvent.click(within(card()).getByRole('button', { name: /Open chat/ }))
    expect(onOpenChat).toHaveBeenCalledWith('s1', expect.objectContaining({ ts: NOTE.ts }))
  })

  it('says nothing waits when the list is empty, and ignores notes that do not wait', () => {
    setup([{ ...NOTE, inbox: 'held' }, { ...NOTE, ts: '2', inbox: undefined }])
    expect(screen.getByTestId('notification-inbox-empty')).toHaveTextContent('Nothing is waiting on you')
    expect(screen.queryByTestId('notification-inbox-count')).toBeNull()
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
  })
})

describe('NotificationInbox: the card', () => {
  it("draws an approval row's whole request as the feed does, with the decision in the footer", () => {
    setup([{ ...ROW, body: '**Source:** taskrunner\n\n```approval-command\ngit push origin HEAD\n```' }])
    const body = screen.getByTestId('notification-inbox-approval-body')
    expect(body).toHaveTextContent('Source: taskrunner')
    expect(body).not.toHaveTextContent('**')
    expect(body.querySelector('strong')).toHaveTextContent('Source:')
    expect(body).toHaveTextContent('git push origin HEAD')
    expect(body).toHaveAttribute('tabindex', '0')
    // The decision stays below the request it decides: not the body's sticky foot.
    expect(card().querySelector('[data-answer-actions]')).toBeNull()
    expect(within(card()).getByRole('button', { name: 'Approve' })).toBeInTheDocument()
    expect(within(card()).getByRole('button', { name: 'Reject' })).toBeInTheDocument()
  })

  it("counts what the closed bell counts: a note a mute silenced is listed but not counted", () => {
    setup([{ ...NOTE, silenced: true, priority: 'passive' } as Notification])
    expect(within(list()).getAllByRole('listitem')).toHaveLength(1)
    expect(screen.queryByTestId('notification-inbox-count')).toBeNull()
  })

  it('a local approval row says what Approve and Reject lead to, above its buttons, and recommends nothing', () => {
    setup([ROW])
    const consequences = card().querySelector('[data-brief-part="consequences"]') as HTMLElement
    expect(consequences).not.toBeNull()
    expect(consequences).toHaveTextContent('Approve: the request above runs now. A later request that needs approval asks again.')
    expect(consequences).toHaveTextContent('Reject: the request does not run, and what asked for it is told it was refused.')
    expect(consequences).not.toHaveTextContent('Approve once')
    const approve = within(card()).getByRole('button', { name: 'Approve' })
    expect(consequences.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(within(card()).queryByText('Recommended')).toBeNull()
  })

  it('a local approval row whose yes covers the session names that on its button and promises no one-call yes', () => {
    // `decideApprovalRow` sends `scope: 'session'` for this row (`asNamed`), so the
    // button and the sentences under it say the same.
    setup([{ ...ROW, session_allow: 'limit:Daily spend' }])
    expect(within(card()).queryByRole('button', { name: 'Approve' })).toBeNull()
    expect(within(card()).getByRole('button', { name: 'Allow for this session: Daily spend' })).toBeInTheDocument()
    const consequences = card().querySelector('[data-brief-part="consequences"]') as HTMLElement
    expect(consequences).toHaveTextContent('Reject: the request does not run')
    expect(consequences).not.toHaveTextContent('asks again')
    expect(within(card()).queryByTestId('high-risk-line')).toBeNull()
  })

  it('a local approval row whose session yes covers a command that cannot be undone says so beside the button', () => {
    setup([{ ...ROW, session_allow: 'aws ec2' }])
    expect(within(card()).getByTestId('high-risk-line')).toBeInTheDocument()
  })

  it.each([{ soft_confirm: 's3.rb' }, { aws_first_use: '1' }, { deny_override: true }])('a local approval row its chat alone decides offers no Approve (%o)', mark => {
    setup([{ ...ROW, ...mark }])
    expect(within(card()).queryByRole('button', { name: 'Approve' })).toBeNull()
    expect(within(card()).getByText('This view cannot verify the request. Open the session to review and respond.')).toBeInTheDocument()
  })

  it('a local approval row decided elsewhere, retired or already decided says no consequences', async () => {
    // Decided only in its chat (a Crew Mode worker's request): no buttons here, so nothing they lead to.
    setup([{ ...ROW, crew_member: 'scout' } as Notification])
    expect(card().querySelector('[data-brief-part="consequences"]')).toBeNull()
    expect(within(card()).queryByRole('button', { name: 'Approve' })).toBeNull()
  })

  it('a retired or already-decided row leaves, and its card with it', async () => {
    skipMotion()
    const store = setup([ROW, NOTE])
    act(() => {
      store.dispatch(approvalDecisionBegan(ROW.ts))
      store.dispatch(approvalDecisionSettled({ ts: ROW.ts, outcome: 'dismiss_failed' }))
    })
    await waitFor(() => expect(within(card()).getByRole('heading', { name: 'Pick a branch' })).toBeInTheDocument())
    expect(card().querySelector('[data-brief-part="consequences"]')).toBeNull()
    act(() => { store.dispatch(endApprovalRow(ROW.ts)) })
    expect(screen.getAllByTestId('notification-inbox-card')).toHaveLength(1)
  })

  it('an Approve refused because the request was decided elsewhere is said above the list after its card leaves', async () => {
    skipMotion()
    const store = setup([ROW, NOTE])
    act(() => {
      store.dispatch(approvalDecisionBegan(ROW.ts))
      store.dispatch(approvalDecisionSettled({ ts: ROW.ts, outcome: 'refused' }))
    })
    await waitFor(() => expect(within(list()).getAllByRole('listitem')).toHaveLength(1))
    // Status, not an error: nothing the person did failed.
    const notice = screen.getByTestId('notification-inbox-not-decided')
    expect(notice).toHaveTextContent('Your decision on “Tool approval: shell” did not take effect: the request was decided elsewhere or ended first.')
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.click(within(notice).getByRole('button'))
    await waitFor(() => expect(screen.queryByTestId('notification-inbox-not-decided')).toBeNull())
  })

  it("answering moves the card to the next item while the answered row leaves, and focus stays in the card", async () => {
    skipMotion()
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true } as never)
    setup([ROW, NOTE])
    const approve = within(card()).getByRole('button', { name: 'Approve' })
    approve.focus()
    await act(async () => { fireEvent.click(approve) })
    expect(decide).toHaveBeenCalledWith(expect.objectContaining({ origin: 'coordinator', id: 'a1', slot: 's1', instance: 'i1' }), 'approve')
    await waitFor(() => expect(within(list()).getAllByRole('listitem')).toHaveLength(1))
    await waitFor(() => expect(within(card()).getByRole('heading', { name: 'Pick a branch' })).toBeInTheDocument())
    expect(toggles()[0]).toHaveAttribute('aria-current', 'true')
    await waitFor(() => expect(document.activeElement).toBe(within(card()).getByRole('heading', { name: 'Pick a branch' })))
  })

  it('the last answer closes the card and shows the empty state, with focus in the list', async () => {
    skipMotion()
    vi.spyOn(api, 'ackNotification').mockResolvedValue(new Response('{}'))
    const store = setup([NOTE])
    await act(async () => { fireEvent.click(within(card()).getByRole('button', { name: 'Done' })) })
    expect(store.getState().notifications.items[0].acked).toBe(true)
    await waitFor(() => expect(screen.getByTestId('notification-inbox-empty')).toBeInTheDocument())
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
    await waitFor(() => expect(document.activeElement).not.toBe(document.body))
  })

  it('on a narrow sheet nothing opens by itself, and the card stands alone with Back', () => {
    setup([ROW, NOTE], { narrow: true })
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
    fireEvent.click(toggles()[1])
    expect(within(card()).getByRole('heading', { name: 'Pick a branch' })).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('notification-inbox-card-back'))
    expect(screen.queryByTestId('notification-inbox-card')).toBeNull()
    expect(toggles()[1]).not.toHaveAttribute('aria-current')
  })
})

describe('the navigation rules', () => {
  it('opens the item now at the answered one\'s place, else the one above, else none', () => {
    expect(nextOpenAfterLeave(['a', 'b', 'c'], ['a', 'c'], 'b')).toBe('c')
    expect(nextOpenAfterLeave(['a', 'b', 'c'], ['a', 'b'], 'c')).toBe('b')
    expect(nextOpenAfterLeave(['a'], [], 'a')).toBeNull()
    expect(nextOpenAfterLeave(['a', 'b'], ['a', 'b'], 'a')).toBeUndefined()
    expect(nextOpenAfterLeave(['a'], ['a'], null)).toBeUndefined()
  })

  it('steps between rows and stays inside the list', () => {
    expect(rowStep(0, 3, 'ArrowDown')).toBe(1)
    expect(rowStep(2, 3, 'ArrowDown')).toBe(2)
    expect(rowStep(0, 3, 'ArrowUp')).toBe(0)
    expect(rowStep(1, 3, 'Home')).toBe(0)
    expect(rowStep(0, 3, 'End')).toBe(2)
    expect(rowStep(0, 3, 'x')).toBeNull()
  })
})


describe('NotificationInbox: the card follows its item', () => {
  const approvalItem = (id: string): AttentionItem => ({ id: `approval:${id}`, slot: 's1', kind: 'approval', native: false,
    approval: { id, instance: `i-${id}`, slot: 's1', tool: 'shell', tool_input: `echo ${id}`, tool_purpose: `Run ${id}` } })
  let drop: (id: string) => void = () => {}
  function AttentionHarness({ extra = {} }: { extra?: Partial<NotificationInboxData> }) {
    const marks = useAppSelector(s => approvalMarks(s.notifications), shallowEqual)
    const slots = useAppSelector(s => s.dashboard.slots)
    const [attention, setAttention] = useState([approvalItem('one'), approvalItem('two')])
    drop = id => setAttention(a => a.filter(x => x.id !== id))
    const inbox: NotificationInboxData = {
      items: buildInboxItems({ attention, notes: [], marks, slots }),
      loading: false, stale: false, onQuestionDraftChange: () => {}, questionDraft: () => undefined, extras: new Map(), restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, ackNote: () => {}, ackFailed: {},
      ...extra,
    }
    return <InboxWithCard inbox={inbox} onOpenChat={() => {}} />
  }
  const mount = (extra?: Partial<NotificationInboxData>) => {
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <AttentionHarness extra={extra} />
    </MemoryRouter></Provider></QueryClientProvider>)
  }

  it('answering one of two approvals leaves the next one answerable', async () => {
    skipMotion()
    vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true } as never)
    mount()
    await act(async () => { fireEvent.click(within(card()).getByRole('button', { name: /^Approve/ })) })
    act(() => drop('approval:one'))
    await waitFor(() => expect(within(card()).getByText('echo two')).toBeInTheDocument())
    expect(within(card()).getByRole('button', { name: /^Approve/ })).toBeEnabled()
    expect(within(card()).queryByText('Recorded')).toBeNull()
  })

  it("opening a second chat's choice shows that chat's own choices", () => {
    const choice = (key: string, labels: string[]): AttentionItem => ({ id: `options:${key}:t:${labels.join('')}`, slot: key, kind: 'question',
      question: { slot: key, followUp: true, questions: [{ question: '', options: labels.map(label => ({ label })) }] } })
    const store = createTestStore({ dashboard: { slots: [slot('s1'), slot('s2')] } } as never)
    const items = buildInboxItems({ attention: [choice('s1', ['Red', 'Blue']), choice('s2', ['Ship', 'Hold'])], notes: [], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [] })
    const inbox: NotificationInboxData = { items, loading: false, stale: false, onQuestionDraftChange: () => {}, questionDraft: () => undefined,
      extras: new Map(), restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, ackNote: () => {}, ackFailed: {} }
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={inbox} onOpenChat={() => {}} /></MemoryRouter></Provider></QueryClientProvider>)
    expect(within(card()).getByRole('button', { name: /Red/ })).toBeInTheDocument()
    // A choice authorizes nothing that runs: its send row stays in view.
    expect(card().querySelector('[data-answer-actions]')).not.toBeNull()
    fireEvent.click(toggles()[1])
    expect(within(card()).getByRole('button', { name: /Ship/ })).toBeInTheDocument()
    expect(within(card()).queryByRole('button', { name: /Red/ })).toBeNull()
  })

  it("keeps a coordinator approval's buttons out of the card's sticky foot", () => {
    mount()
    expect(card().querySelector('[data-answer-actions]')).toBeNull()
    expect(within(card()).getByRole('button', { name: /^Approve/ })).toBeInTheDocument()
  })

  it('a failed brief read says so in the card and the answer still works', () => {
    mount({ extrasFailed: true })
    expect(within(card()).getByText("Couldn't load this item's background. You can still answer it.")).toBeInTheDocument()
    expect(within(card()).getByRole('button', { name: /^Approve/ })).toBeEnabled()
  })
})

describe('NotificationInbox: Done on a waiting note', () => {
  it('is offered only once the gateway says this caller may mark it done, and a failed Done says why', () => {
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    store.dispatch(addNotification(NOTE))
    const items = buildInboxItems({ attention: [], notes: [NOTE], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [slot('s1')] })
    const base: NotificationInboxData = { items, loading: false, stale: false, onQuestionDraftChange: () => {}, questionDraft: () => undefined,
      extras: new Map(), restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, ackNote: () => {}, ackFailed: {} }
    const view = (inbox: NotificationInboxData) => <QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={inbox} onOpenChat={() => {}} /></MemoryRouter></Provider></QueryClientProvider>
    // The gateway's read has not answered: unknown is not yes.
    const { rerender } = render(view(base))
    expect(within(card()).queryByRole('button', { name: 'Done' })).toBeNull()
    rerender(view({ ...base, extras: new Map([[items[0].id, { ackable: true }]]), ackFailed: { [NOTE.ts]: true } }))
    expect(within(card()).getByRole('button', { name: 'Done' })).toBeInTheDocument()
    // Named: by the time the refusal lands, the open card can be another item's.
    expect(screen.getByText("Couldn't mark “Pick a branch” done. Try again.")).toBeInTheDocument()
  })
})

describe('NotificationInbox: a restored-answer notice', () => {
  const notices = [{ id: 'n1', slot: 's1', question: 'Which scope?' }]
  const mountWith = (onOpenChat: (slot: string) => void, dismiss: (id: string) => void) => {
    const store = createTestStore({ dashboard: { slots: [slot('s1', { title: 'Runtime Fabric' })] } } as never)
    store.dispatch(addNotification(NOTE))
    const items = buildInboxItems({ attention: [], notes: [NOTE], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: [slot('s1')] })
    const inbox = { items, loading: false, stale: false, onQuestionDraftChange: () => {}, questionDraft: () => undefined,
      extras: new Map(), restoredQuestionNotices: notices, dismissRestoredQuestionNotice: dismiss, extrasFailed: false, ackNote: () => {}, ackFailed: {} } as unknown as NotificationInboxData
    render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
      <InboxWithCard inbox={inbox} onOpenChat={onOpenChat} /></MemoryRouter></Provider></QueryClientProvider>)
  }

  it("opens its session through the bell's guarded exit, not a bare link", () => {
    const onOpenChat = vi.fn()
    const dismiss = vi.fn()
    mountWith(onOpenChat, dismiss)
    expect(screen.queryByRole('link', { name: /Open session/ })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Open session/ }))
    expect(onOpenChat).toHaveBeenCalledWith('s1')
    expect(dismiss).toHaveBeenCalledWith('n1')
  })

  it('sits above the list, so the list owns only its items', () => {
    mountWith(() => {}, () => {})
    const notice = screen.getByRole('button', { name: /Open session/ })
    expect(list().contains(notice)).toBe(false)
    for (const child of Array.from(list().children)) expect(child.querySelector('[role="listitem"]') ?? child).toHaveAttribute('role', 'listitem')
  })
})
