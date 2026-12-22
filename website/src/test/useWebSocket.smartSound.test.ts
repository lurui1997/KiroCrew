/**
 * Smart sound (Smart notification) through the real socket handlers:
 * with Smart notification on only what waits on the person rings, a turn rings only
 * when it ended waiting, nothing rings for the chat on screen, items arriving
 * together ring once, and a held or unstamped note never rings. With the
 * preview off every trigger plays as it always did.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { renderHook, act, cleanup } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { store as globalStore } from '../store'
import { setActiveSlot } from '../store/chatSlice'
import { useWebSocket } from '../hooks/useWebSocket'
import { MC_NOTIFICATION_EVENT, type McNotificationDetail } from '../hooks/notificationEvent'
import { SMART_SOUND_COALESCE_MS } from '../hooks/smartSound'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { MC_THEME_SOUND_EVENT, type ThemeSoundDetail } from '../hooks/themeSound'
import { postNativeNotification } from '../lib/nativeNotify'

// The chat-complete toast's own gate (opt-in, permission, window away) is held
// open, so these tests read only what Smart notification adds to it.
const toastGate = vi.hoisted(() => ({ open: true }))
vi.mock('../hooks/chatCompleteNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/chatCompleteNotify')>()),
  shouldNotifyOnChatComplete: () => toastGate.open,
}))
vi.mock('../lib/nativeNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/nativeNotify')>()),
  postNativeNotification: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: true, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: true, monitors: [] }),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
    pendingQuestions: vi.fn().mockResolvedValue([]),
  },
}))

const sockets: MockWebSocket[] = []
class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn()
  constructor() { sockets.push(this) }
  open() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }
  frame(type: string, data: unknown) {
    act(() => this.onmessage?.(new MessageEvent('message', { data: JSON.stringify({ type, data }) })))
  }
}

const SLOT = 'chat-a'
const OTHER = 'chat-b'
const QUESTIONS = [{ question: 'Which branch?', options: [{ label: 'main' }, { label: 'dev' }] }]
let seq = 0
const note = (extra: Record<string, unknown>) => ({ kind: 'agent', title: 'n', body: '', ts: `1700000000.${++seq}`, ...extra })

describe.each([false, true])('smart sound, Smart notification %s', (preview) => {
  let testStore: ReturnType<typeof createTestStore>
  let queryClient: QueryClient
  let kinds: (string | undefined)[]
  let now: number
  const onSound = (event: Event) => kinds.push((event as CustomEvent<McNotificationDetail>).detail.kind)
  // Moves the clock past the coalescing window, so each step below rings on its own.
  const later = () => { now += SMART_SOUND_COALESCE_MS + 1; vi.setSystemTime(now) }

  beforeEach(() => {
    vi.clearAllMocks()
    sockets.length = 0
    kinds = []
    seq = 0
    now = 1_700_000_000_000
    // Only the clock is faked: the socket and React keep their real timers.
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(now)
    // The coalescing window starts fresh: the setup runs the registered
    // `__resetSmartSoundForTests`, and every test here rings at the same clock.
    if (preview) localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    testStore = createTestStore()
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.spyOn(globalStore, 'getState').mockImplementation(testStore.getState)
    vi.spyOn(globalStore, 'subscribe').mockImplementation(testStore.subscribe)
    vi.spyOn(globalStore, 'dispatch').mockImplementation(testStore.dispatch)
    // The person is at the window, on the chat page, with another chat open.
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    window.history.replaceState({}, '', '/chat')
    testStore.dispatch(setActiveSlot(OTHER))
    vi.stubGlobal('WebSocket', MockWebSocket)
    window.addEventListener(MC_NOTIFICATION_EVENT, onSound)
  })

  afterEach(async () => {
    await act(async () => cleanup())
    queryClient.clear()
    localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
    window.removeEventListener(MC_NOTIFICATION_EVENT, onSound)
    window.history.replaceState({}, '', '/')
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  async function connect() {
    const wrapper = ({ children }: { children: React.ReactNode }) => createElement(
      Provider, { store: testStore },
      createElement(QueryClientProvider, { client: queryClient }, children),
    )
    renderHook(() => useWebSocket(), { wrapper })
    await act(async () => sockets[0].open())
    return sockets[0]
  }

  it('a: what waits rings, an approval, a permission prompt, a question card and a waiting note', async () => {
    const ws = await connect()
    ws.frame('approval', { id: 'a1', instance: 'i1', slot: SLOT, tool: 'shell', tool_input: 'ls' }); later()
    ws.frame('chat_message', { slot: SLOT, role: 'permission', content: 'shell', ts: '1', meta: { approval_id: 'r1' } }); later()
    ws.frame('question_card', { slot: SLOT, ask_id: 'q1', questions: QUESTIONS }); later()
    ws.frame('notification', note({ inbox: 'waiting', slot: SLOT, channel: 'system.member' }))
    expect(kinds).toEqual(['approval', 'approval', 'approval', 'agent'])
  })

  it('b: a turn that simply finished is silent; one that ended on [OPTIONS:] or needs input rings', async () => {
    const ws = await connect()
    ws.frame('slots', [{ key: SLOT, messages: 1, running: false }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    expect(kinds).toEqual(preview ? [] : ['turn'])
    later()
    // The frame lands while the row still says the turn runs; the slots push decides.
    ws.frame('slots', [{ key: SLOT, messages: 2, running: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    ws.frame('slots', [{ key: SLOT, messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'] }])
    later()
    ws.frame('chat_done', { slot: SLOT, continuing: false, needs_input: true })
    expect(kinds).toEqual(preview ? ['turn', 'approval'] : ['turn', 'turn', 'approval'])
  })

  it('c: nothing rings for the chat the person is looking at', async () => {
    const ws = await connect()
    act(() => { testStore.dispatch(setActiveSlot(SLOT)) })
    ws.frame('approval', { id: 'a1', instance: 'i1', slot: SLOT, tool: 'shell', tool_input: 'ls' }); later()
    ws.frame('question_card', { slot: SLOT, ask_id: 'q1', questions: QUESTIONS }); later()
    ws.frame('notification', note({ inbox: 'waiting', slot: SLOT })); later()
    // Away from the window the same chat rings.
    vi.spyOn(document, 'hasFocus').mockReturnValue(false)
    ws.frame('question_card', { slot: SLOT, ask_id: 'q2', questions: QUESTIONS })
    expect(kinds).toEqual(preview ? ['approval'] : ['approval', 'approval', 'agent', 'approval'])
  })

  it('d: several items arriving together ring once', async () => {
    const ws = await connect()
    ws.frame('approval', { id: 'a1', instance: 'i1', slot: SLOT, tool: 'shell', tool_input: 'ls' })
    ws.frame('question_card', { slot: SLOT, ask_id: 'q1', questions: QUESTIONS })
    ws.frame('notification', note({ inbox: 'waiting', slot: SLOT }))
    expect(kinds).toEqual(preview ? ['approval'] : ['approval', 'approval', 'agent'])
    // Just inside the window still coalesces; past it rings again.
    now += SMART_SOUND_COALESCE_MS - 1; vi.setSystemTime(now)
    ws.frame('question_card', { slot: SLOT, ask_id: 'q2', questions: QUESTIONS })
    expect(kinds.length).toBe(preview ? 1 : 4)
    later()
    ws.frame('question_card', { slot: SLOT, ask_id: 'q3', questions: QUESTIONS })
    expect(kinds.length).toBe(preview ? 2 : 5)
  })

  it('e: a held note and a note with no inbox field never ring', async () => {
    const ws = await connect()
    ws.frame('notification', note({ inbox: 'held', slot: SLOT })); later()
    ws.frame('notification', note({ slot: SLOT }))
    expect(kinds).toEqual(preview ? [] : ['agent', 'agent'])
  })

  it('keeps no_sound and passive silent in both states', async () => {
    const ws = await connect()
    ws.frame('notification', note({ inbox: 'waiting', no_sound: true })); later()
    ws.frame('notification', note({ inbox: 'waiting', priority: 'passive' }))
    expect(kinds).toEqual([])
  })

  it('f: the chat-complete OS toast shows only for a turn that ended waiting', async () => {
    const ws = await connect()
    const toasts = () => vi.mocked(postNativeNotification).mock.calls.map(([, opts]) => opts?.body)
    ws.frame('slots', [{ key: SLOT, messages: 1, running: false }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    expect(toasts()).toEqual(preview ? [] : ['Response ready'])
    later()
    ws.frame('slots', [{ key: SLOT, messages: 2, running: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    ws.frame('slots', [{ key: SLOT, messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'] }])
    later()
    ws.frame('chat_done', { slot: SLOT, continuing: false, needs_input: true })
    expect(toasts()).toEqual(preview
      ? ['Waiting for your input', 'Waiting for your input']
      : ['Response ready', 'Response ready', 'Waiting for your input'])
  })

  it('f2: a toast that waited for the slot row is not posted once the person is back in the chat', async () => {
    onTestFinished(() => { toastGate.open = true })
    const ws = await connect()
    const toasts = () => vi.mocked(postNativeNotification).mock.calls.map(([, opts]) => opts?.body)
    ws.frame('slots', [{ key: SLOT, messages: 2, running: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    // The window takes focus again before the row says the turn stopped on a choice.
    toastGate.open = false
    ws.frame('slots', [{ key: SLOT, messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'] }])
    expect(toasts()).toEqual(preview ? [] : ['Response ready'])
  })

  it("g: the theme pack's message-received sound plays only with Smart notification off", async () => {
    const triggers: string[] = []
    const onTheme = (event: Event) => triggers.push((event as CustomEvent<ThemeSoundDetail>).detail.trigger)
    window.addEventListener(MC_THEME_SOUND_EVENT, onTheme)
    try {
      const ws = await connect()
      ws.frame('chat_message', { slot: SLOT, role: 'assistant', content: 'Done.', ts: '5' })
      expect(triggers).toEqual(preview ? [] : ['message-received'])
    } finally {
      window.removeEventListener(MC_THEME_SOUND_EVENT, onTheme)
    }
  })
})
