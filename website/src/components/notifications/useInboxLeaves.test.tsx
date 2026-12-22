/**
 * Every Open chat of the bell's inbox goes where the chat is drawn, by the
 * detail panel's own rule (`chatPlace`): a Bot's DM thread on the Members page,
 * a Bot's own session and an ordinary chat on /chat, a closed chat reopened
 * from its saved transcript.
 */
import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { createTestStore } from '../../test/helpers'
import { sseSlots } from '../../store/dashboardSlice'
import * as chatSlice from '../../store/chatSlice'
import type { ChatSlot, Notification } from '../../types'
import { useInboxLeaves } from './useInboxLeaves'

const BOT_DM: ChatSlot = { key: 'member-notifbot.memory-member-notifbot-1', mode: 'member', agent: 'notifbot', messages: 2, running: false }
const BOT_SESSION: ChatSlot = { key: 'chat-9-100', mate_root: BOT_DM.key, messages: 1, running: false } as ChatSlot
const PLAIN: ChatSlot = { key: 'chat-1-100', messages: 1, running: false }

function setup() {
  const store = createTestStore()
  store.dispatch(sseSlots([BOT_DM, BOT_SESSION, PLAIN]))
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={new QueryClient()}><Provider store={store}>
    <MemoryRouter initialEntries={['/settings']}>{children}</MemoryRouter></Provider></QueryClientProvider>
  return renderHook(() => ({ leaves: useInboxLeaves(() => {}), location: useLocation() }), { wrapper })
}

describe('useInboxLeaves: Open chat goes where the chat is drawn', () => {
  it.each([
    ["a Bot's DM thread", BOT_DM.key, undefined, '/members?member=notifbot'],
    ["a Bot's own session", BOT_SESSION.key, undefined, `/chat?sid=${encodeURIComponent(BOT_SESSION.key)}`],
    ['an ordinary chat', PLAIN.key, undefined, `/chat?sid=${encodeURIComponent(PLAIN.key)}`],
    ["a closed Bot thread's note", 'member-notifbot.memory-member-notifbot-0', { kind: 'agent', title: 't', body: '', ts: '1', member: { slug: 'notifbot', name: 'notifbot' } } as Notification, '/members?member=notifbot'],
  ])('%s', async (_name, slot, note, path) => {
    const { result } = setup()
    await act(async () => { await result.current.leaves.onOpenChat(slot, note) })
    expect(result.current.location.pathname + result.current.location.search).toBe(path)
  })

  it("a closed ordinary chat's note is reopened from its saved transcript", async () => {
    const resume = vi.spyOn(chatSlice, 'resumeFromHistory')
    const { result } = setup()
    const note = { kind: 'agent', title: 'Done', body: '', ts: '2', slot: 'chat-gone' } as Notification
    await act(async () => { await result.current.leaves.onOpenChat('chat-gone', note) })
    expect(resume).toHaveBeenCalledWith(expect.objectContaining({ key: 'chat-gone' }))
    expect(result.current.location.pathname).toBe('/chat')
  })
})
