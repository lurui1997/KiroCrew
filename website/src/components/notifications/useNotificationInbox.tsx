import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { refetchWhileFailed } from '../../api/queryClient'
import { shallowEqual } from 'react-redux'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'
import { useAppDispatch, useAppSelector } from '../../store'
import { ackNotification, approvalMarks, restoreHeldPriorities } from '../../store/notificationsSlice'
import { useSmartNotification } from '../../utils/smartNotification'
import { useGuidePredicate } from '../../guide/guidePredicates'
import { useCommandCenter } from '../../pages/chat/command-center/useCommandCenter'
import { buildInboxItems } from './notificationInboxModel'
import { joinInboxExtras, waitKey } from './inboxBriefModel'

/**
 * The bell's inbox: the list (`buildInboxItems`) and what its rows need from the
 * Command Center to answer in place. Mounted once per bell, for as long as the
 * top bar is, so the badge and the sheet read one list; `attentionOnly` keeps the
 * Command Center to its two decision reads (pending questions and approvals,
 * the second shared with the rail's own read) and the slot list, and
 * `botSessions` lists each waiting session of a Bot as its own item.
 */
export function useNotificationInbox() {
  const cc = useCommandCenter(null, true, 'fleet', { attentionOnly: true, botSessions: true })
  const dispatch = useAppDispatch()
  const notes = useAppSelector(s => s.notifications.items)
  const marks = useAppSelector(s => approvalMarks(s.notifications), shallowEqual)
  const slots = useAppSelector(s => s.dashboard.slots)
  // A note folded into a live item is never read here when that item leaves:
  // leaving the list (the chat closed, ran on, or the connection dropped) is
  // not an answer. The gateway settles the stored note where the answer lands
  // (the person's reply or chosen option in that chat, or a newer reply from
  // the Bot), and its ack frame reaches every device.
  const items = useMemo(() => buildInboxItems({ attention: cc.attention, notes, marks, slots }), [cc.attention, notes, marks, slots])
  // Each item's brief and chat context, from the gateway's own list. Read again
  // whenever the live list's membership changes, which the frames that refresh
  // the list already cause; a failed or slow read only leaves the rows without
  // it, so it is retried quietly and draws no notice of its own.
  // Keyed by each wait's own identity (`waitKey`), and each read says which waits it
  // was made for: while the next read loads, a wait the last one did not cover gets
  // nothing from it, so a new wait in a chat never shows the one before it.
  const slotByKey = useMemo(() => new Map(slots.map(s => [s.key, s])), [slots])
  const keys = useMemo(() => new Map(items.map(item => [item.id, waitKey(item, slotByKey)])), [items, slotByKey])
  const idsKey = [...keys.values()].join('\n')
  const extrasRead = useQuery({
    queryKey: ['notifications', 'inbox', idsKey],
    queryFn: async () => ({ ...(await api.notificationInbox()), readFor: idsKey }),
    enabled: items.length > 0,
    placeholderData: keepPreviousData,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    // A read that failed is retried on its own until it lands (a refusal is not), so a
    // gateway that recovers gives each card its brief and its Done again.
    refetchInterval: refetchWhileFailed,
  })
  const extras = useMemo(() => {
    const read = new Set((extrasRead.data?.readFor ?? '').split('\n'))
    return joinInboxExtras(items.filter(item => read.has(keys.get(item.id) ?? '')), extrasRead.data?.items, slotByKey)
  }, [items, keys, extrasRead.data, slotByKey])
  // A refused or lost Done is kept here, at the bell, not in the card: the card
  // leaves with the optimistic read, and the note it restores must say why.
  const [ackFailed, setAckFailed] = useState<Record<string, true>>({})
  const ackNote = useCallback((ts: string) => {
    setAckFailed(prev => { if (!prev[ts]) return prev; const next = { ...prev }; delete next[ts]; return next })
    void dispatch(ackNotification(ts)).then(result => {
      if (ackNotification.rejected.match(result)) setAckFailed(prev => ({ ...prev, [ts]: true }))
    })
  }, [dispatch])
  return {
    items,
    // Each item's `waitKey`: the card is keyed on it, so the next wait in a chat
    // opens a new card rather than the last one's.
    keys,
    extras,
    // The brief read failed with nothing kept from before: each card says so and
    // its answer still works.
    extrasFailed: extrasRead.isError && !extrasRead.data,
    ackNote,
    ackFailed,
    loading: cc.loading,
    stale: cc.stale,
    onQuestionDraftChange: cc.onQuestionDraftChange,
    questionDraft: cc.questionDraft,
    restoredQuestionNotices: cc.restoredQuestionNotices,
    dismissRestoredQuestionNotice: cc.dismissRestoredQuestionNotice,
  }
}

export type NotificationInboxData = ReturnType<typeof useNotificationInbox>

function InboxSource({ children }: { children: (inbox: NotificationInboxData) => ReactNode }) {
  const inbox = useNotificationInbox()
  return <>{children(inbox)}</>
}

/** Hands its child the inbox while Smart notification is on, and
 *  null otherwise. Off, the inbox's reads and subscriptions are not mounted at all. */
export function WithNotificationInbox({ children }: { children: (inbox: NotificationInboxData | null) => ReactNode }) {
  const on = useSmartNotification()
  // The bell's menu holds Open inbox only while it is off, and its sheet lists
  // the inbox only while it is on: the guide's steps to either read these.
  useGuidePredicate('smart_notification_on', on)
  useGuidePredicate('smart_notification_off', !on)
  // Off, a note held while it was on is read with its own priority again.
  const dispatch = useAppDispatch()
  useEffect(() => { if (!on) dispatch(restoreHeldPriorities()) }, [on, dispatch])
  return on ? <InboxSource>{children}</InboxSource> : <>{children(null)}</>
}
