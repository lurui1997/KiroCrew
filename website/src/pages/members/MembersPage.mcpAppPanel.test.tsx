/* MembersPage: `dashboard.mcp_app_panel` in the open Bot's side panel. The api
 * mock, module stubs and per-case reset come from
 * src/test/MembersPageSidePanelSetup.tsx. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { resetSidePanelCase } from '../../test/MembersPageSidePanelSetup'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { __resetAppAutoOpen } from '../../hooks/usePanelTabs'
import { sseMcpAppRender } from '../../store/chatSlice'
import { PANE_READY, PANEL_OPEN_KEY, realCreateClock, renderPage, row, rosterRow } from '../../test/MembersPageTestUtils'
import { renderHookWithProviders } from '../../test/helpers'
import { useMembersPageAppPanel } from './useMembersPageAppPanel'

const SLOT = 'member-oncall'
const render = (session_key: string, tool_call_id: string) => sseMcpAppRender({
  session_key, tool_call_id, server: 'boards', tool: 'board', html: '<title>Plan board</title>', spool_id: '0'.repeat(32),
} as unknown as Parameters<typeof sseMcpAppRender>[0])
const config = vi.fn()

beforeEach(() => {
  resetSidePanelCase()
  __resetAppAutoOpen()
  config.mockResolvedValue({ mcp_app_panel: true })
  ;(api as unknown as Record<string, unknown>).dashboardConfig = config
})
afterEach(realCreateClock)

describe("MCP Apps in the Bots page's side panel", () => {
  it("opens the panel on the app of the open Bot's chat", async () => {
    localStorage.setItem(PANEL_OPEN_KEY, '0')
    const { store } = await renderPage([row({ bound: true, slot_key: SLOT })])
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
    act(() => { store.dispatch(render(SLOT, 'tc_app')) })
    const tab = await screen.findByRole('tab', { name: /boards\/board/ }, PANE_READY)
    await waitFor(() => expect(tab).toHaveAttribute('aria-selected', 'true'))
  })

  it('says the setting could not be read once there is an app to place', async () => {
    config.mockRejectedValue(new Error('down'))
    const { store } = await renderPage([row({ bound: true, slot_key: SLOT })])
    fireEvent.click(await rosterRow('oncall'))
    await screen.findByTestId('chat-pane-stub', undefined, PANE_READY)
    expect(screen.queryByTestId('member-app-panel-error')).toBeNull()
    act(() => { store.dispatch(render(SLOT, 'tc_app')) })
    expect(await screen.findByTestId('member-app-panel-error')).toBeInTheDocument()
  })

  it('opens each app of this slot once, and again only when asked', async () => {
    const openApp = vi.fn()
    const reveal = vi.fn()
    const { result, store } = renderHookWithProviders(() => useMembersPageAppPanel({ slot: SLOT, openApp, reveal }))
    await waitFor(() => expect(result.current.appInPanel).toBe(true))
    act(() => { store.dispatch(render('member-other', 'tc_other')); store.dispatch(render(SLOT, 'tc_1')) })
    act(() => { store.dispatch(render(SLOT, 'tc_2')) })
    expect(openApp.mock.calls.map(c => [c[0], c[2], c[3]])).toEqual([
      ['tc_1', SLOT, { automatic: true }], ['tc_2', SLOT, { automatic: true }],
    ])
    expect(reveal).toHaveBeenCalledTimes(2)
    act(() => result.current.revealAppInPanel('tc_1'))
    expect(openApp).toHaveBeenLastCalledWith('tc_1', 'boards/board', SLOT, { automatic: false })
    expect(reveal).toHaveBeenCalledTimes(3)
  })

  it('leaves the app in the chat while the thread is not confirmed', async () => {
    let slot = SLOT
    const { result, rerender } = renderHookWithProviders(() => useMembersPageAppPanel({ slot, openApp: vi.fn(), reveal: vi.fn() }))
    await waitFor(() => expect(result.current.appInPanel).toBe(true))
    slot = ''
    rerender()
    expect(result.current.appInPanel).toBe(false)
  })

  it('opens nothing while the setting is off', async () => {
    config.mockResolvedValue({ mcp_app_panel: false })
    const openApp = vi.fn()
    const { result, store } = renderHookWithProviders(() => ({
      ...useMembersPageAppPanel({ slot: SLOT, openApp, reveal: vi.fn() }), loaded: useQueryClient().getQueryData(['dashboardConfig']),
    }))
    await waitFor(() => expect(result.current.loaded).toEqual({ mcp_app_panel: false }))
    act(() => { store.dispatch(render(SLOT, 'tc_1')) })
    expect(result.current.appInPanel).toBe(false)
    expect(openApp).not.toHaveBeenCalled()
  })
})
