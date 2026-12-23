/* An MCP App in a Bot's own chat (ChatPane with `crewmate`). The chat draws no
 * tool rows, so the app is drawn on its own, or behind the side-panel control. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { createTestStore, renderWithProviders } from './helpers'
import ChatPane from '../components/ChatPane'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { CREWMATE_BROWSER_ROLE, crewmateLiveCardRenderers, filterCrewmateChatWithLiveCards } from '../components/chat/crewmateLiveCards'
import { CREWMATE_MCP_APP_ROLE } from '../pages/chat/groupDisplayItems'
import { sseMcpAppRender } from '../store/chatSlice'
import type { ChatMessage } from '../types'

vi.mock('../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (srcdoc: string | null) => ({
    url: srcdoc ? '/sandbox-doc/d1/t1' : null, failed: false, pending: false, stalled: false, retry: () => {},
  }),
}))
const { slotDetail } = vi.hoisted(() => ({ slotDetail: vi.fn() }))
vi.mock('../api/client', () => ({
  api: {
    chatSlotDetail: slotDetail,
    chatSlots: vi.fn().mockResolvedValue([]),
    pendingQuestions: vi.fn().mockResolvedValue([]),
    models: vi.fn().mockResolvedValue([]),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/ChatInput', () => ({ default: () => null }))

const SLOT = 'member-radar'
const at = (s: number) => `2026-09-19T04:00:0${s}.000Z`
const user: ChatMessage = { role: 'user', content: 'Draw it', cls: '', ts: at(0) }
const say = (content: string, s: number): ChatMessage => ({ role: 'assistant', content, cls: '', ts: at(s) })
const tool = (id: string, s: number, meta: Record<string, unknown> = {}): ChatMessage =>
  ({ role: 'tool', content: `🔧 ${id}`, cls: '', ts: at(s), meta: { tool_call_id: id, mcp_server: 'boards', ...meta } })
const app = tool('tc_app', 2, { mcp_app: true, mcp_app_lead: true })

const storeWithApp = () => {
  const store = createTestStore()
  store.dispatch(sseMcpAppRender({
    session_key: SLOT, tool_call_id: 'tc_app', server: 'boards', tool: 'board', html: '<p>board</p>',
    csp: {}, permissions: {}, spool_id: '0'.repeat(32), callback_secret: '',
  } as unknown as Parameters<typeof sseMcpAppRender>[0]))
  return store
}
const list = (rows: ChatMessage[], running: boolean) => (
  <ChatMessageList messages={filterCrewmateChatWithLiveCards(rows)} running={running} renderers={crewmateLiveCardRenderers(SLOT)} />
)

beforeEach(() => {
  localStorage.clear()
  slotDetail.mockResolvedValue({ messages: [user, tool('tc_read', 1), app], running: false, has_more: false, total: 3 })
})

describe("an MCP App in a Bot's chat", () => {
  it('keeps one row per call that made an app and drops every other tool row', () => {
    const rows = filterCrewmateChatWithLiveCards([
      user, tool('tc_read', 1), app, tool('tc_app', 3, { mcp_app: true }), tool('tc_two', 4, { mcp_app: true, mcp_app_lead: true }),
    ])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_MCP_APP_ROLE, CREWMATE_MCP_APP_ROLE])
    expect(rows.slice(1).map(r => r.meta?.tool_call_id)).toEqual(['tc_app', 'tc_two'])
  })

  it('keeps the app of a tool named like a live card, beside the real card', () => {
    const named = { tool_name: 'browser', mcp_app: true }
    const rows = filterCrewmateChatWithLiveCards([
      user, tool('tc_real', 1, { tool_name: 'browser' }), tool('tc_app', 2, { ...named, mcp_app_lead: true }), tool('tc_app', 3, named),
    ])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_BROWSER_ROLE, CREWMATE_MCP_APP_ROLE])
  })

  it('draws the app through the pane, without its tool row', async () => {
    const { container } = renderWithProviders(<ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} />, { store: storeWithApp() })
    await screen.findByText('Draw it')
    expect(container.querySelectorAll('iframe')).toHaveLength(1)
    expect(screen.queryByTestId('tool-pill-label')).toBeNull()
  })

  it('draws the side-panel control when the host shows apps in its panel', async () => {
    const onOpenApp = vi.fn()
    const { container } = renderWithProviders(
      <ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} appInPanel onOpenApp={onOpenApp} />, { store: storeWithApp() },
    )
    fireEvent.click(await screen.findByRole('button', { name: /opened in the side panel/i }))
    expect(onOpenApp).toHaveBeenCalledWith('tc_app')
    expect(container.querySelector('iframe')).toBeNull()
  })

  it('says which app is not viewable once its payload is gone', async () => {
    renderWithProviders(<ChatPane slotKey={SLOT} crewmate={{ name: 'Radar' }} />)
    expect(await screen.findByText(/boards.*not viewable here/i)).toBeInTheDocument()
  })

  it('keeps the same frame while the Bot goes on and the turn ends', () => {
    const rows = [user, say('On it', 1), app]
    const { container, rerender } = renderWithProviders(list(rows, true), { store: storeWithApp() })
    const frame = container.querySelector('iframe')
    expect(frame).not.toBeNull()
    const more = [...rows, say('One', 3), say('Two', 4), say('Three', 5)]
    act(() => rerender(list(more, true)))
    expect(container.querySelector('iframe')).toBe(frame)
    act(() => rerender(list(more, false)))
    expect(container.querySelector('iframe')).toBe(frame)
  })
})
