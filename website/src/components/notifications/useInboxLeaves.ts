import { useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { useGuardedLeave } from '../NavigationLeaveGuard'
import { useAppDispatch, useAppStore } from '../../store'
import { resumeFromHistory } from '../../store/chatSlice'
import type { Notification } from '../../types'
import { useLoadedInstalledApps } from '../../hooks/panelTabRegistry'
import { hiddenChatAppPage, memberThreadPage } from './chatPlace'

/** Every way out of the bell's inbox, each through the page's leave guard and
 *  each closing the sheet: the bell is reachable from a page holding an unsaved
 *  draft, and a jump that stays on the same pathname would leave the sheet open. */
export function useInboxLeaves(closePanel: () => void) {
  const leave = useGuardedLeave()
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const installedApps = useLoadedInstalledApps()
  return useMemo(() => ({
    onOpenUrl: (url: string) => leave(() => { closePanel(); navigate(url) }, url),
    onOpenChat: (slot: string, note?: Notification) => leave(async () => {
      closePanel()
      // Where the chat is drawn, by the detail panel's own rule (`chatPlace`): a
      // Bot's DM thread on the Members page, an app's hidden chat on its page.
      const slots = store.getState().dashboard.slots
      const open = slots.find(s => s.key === slot)
      const page = memberThreadPage(slot, open, note?.member ?? null, slots) ?? hiddenChatAppPage(open, installedApps)
      if (page) { navigate(page); return }
      // A note can name a chat that is closed now: reopen it from its saved
      // transcript, as the note's detail panel does. A live one is opened by key.
      const live = !!open
      if (!live && note) {
        try {
          await dispatch(resumeFromHistory({ key: note.history_key ?? slot, title: note.title })).unwrap()
        } catch (e) {
          // eslint-disable-next-line no-console -- /chat explains a failed resume; keep the cause for diagnosis
          console.error('Resume failed', e)
        }
        navigate('/chat')
        return
      }
      navigate(`/chat?sid=${encodeURIComponent(slot)}`)
    }, '/chat'),
  }), [leave, navigate, dispatch, store, closePanel, installedApps])
}
