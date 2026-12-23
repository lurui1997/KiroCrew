/** MCP Apps in the Bots page's side panel (`dashboard.mcp_app_panel`, opt-in):
 *  the chat page's rule for the open Bot's thread. A new render opens its own
 *  tab once per call, and the control in the chat brings a closed tab back. */
import { useCallback, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import { claimAppAutoOpen, type usePanelTabs } from '../../hooks/usePanelTabs'
import { i18nT } from '../../i18n/t'
import { mcpAppTabTitle } from '../../lib/mcpAppSrcdoc'
import { useAppSelector, useAppStore } from '../../store'
import { mcpAppKey } from '../../store/chatSlice'

const NO_APPS: readonly string[] = []

export function useMembersPageAppPanel({ slot, openApp, reveal }: {
  /** The confirmed thread's slot; empty while there is none. */
  slot: string
  openApp: ReturnType<typeof usePanelTabs>['openApp']
  /** Bring the side panel on screen. */
  reveal: () => void
}) {
  const { data, isError } = useQuery<{ mcp_app_panel?: boolean }>({
    queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000,
  })
  // The panel binds only a confirmed thread, so until then the app stays in the chat.
  const appInPanel = !!slot && data?.mcp_app_panel === true
  const store = useAppStore()
  const appIds = useAppSelector(s => {
    if (!slot || !s.chat.mcpApps) return NO_APPS
    const prefix = mcpAppKey(slot, '')
    return Object.keys(s.chat.mcpApps).filter(k => k.startsWith(prefix)).map(k => k.slice(prefix.length))
  }, (a, b) => a.length === b.length && a.every((id, i) => id === b[i]))

  const open = useCallback((id: string, automatic: boolean) => {
    const payload = store.getState().chat.mcpApps?.[mcpAppKey(slot, id)]
    openApp(id, mcpAppTabTitle(payload, i18nT('pages.chatPage.mcp_app_tab_title')), slot, { automatic })
    reveal()
  }, [store, slot, openApp, reveal])

  useEffect(() => {
    if (!appInPanel) return
    for (const id of appIds) if (claimAppAutoOpen(slot, id)) open(id, true)
  }, [appInPanel, slot, appIds, open])

  const revealAppInPanel = useCallback((id: string) => open(id, false), [open])
  // The setting was never read, and this thread has an app it would place.
  const settingUnread = isError && !data && appIds.length > 0
  return { appInPanel, settingUnread, revealAppInPanel }
}
