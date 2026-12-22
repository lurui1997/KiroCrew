import { useCallback, useEffect, useId, useMemo, useRef, useState, type HTMLAttributes, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { AnimatePresence, motion, useIsPresent, useReducedMotion, type TargetAndTransition } from 'framer-motion'
import { ArrowLeft, ArrowUpRight, ChevronRight, Inbox, MessageCircleQuestion, MessageSquare, Reply, ShieldCheck } from 'lucide-react'
import { shallowEqual } from 'react-redux'
import { useAppDispatch, useAppSelector } from '../../store'
import { approvalMarks, decideApprovalRow, dismissLocalApprovalRow, isLocalApprovalRow, rowPhase } from '../../store/notificationsSlice'
import type { ChatSlot, Notification } from '../../types'
import { Badge, Btn, EmptyState } from '../ui'
import Clickable from '../Clickable'
import Glass from '../Glass'
import ErrorNotice from '../ErrorNotice'
import StatusNotice from '../StatusNotice'
import AttentionCard, { RestoredQuestionNotice } from '../../pages/chat/command-center/AttentionCard'
import { approvalTitle, decidedInItsChat, questionText, type AttentionItem } from '../../pages/chat/command-center/model'
import { stripMarkersForDisplay } from '../../app-sdk/protocol/optionMarker'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { memberThreadTitle } from '../../lib/memberThreadTitle'
import { CrewmateNoteFace, CrewmateNoteLabel } from './CrewmateNoteFace'
import { fmtList, fmtNumber, fmtRelative } from '../../i18n/format'
import { uiLocation } from '../../uiLocations/uiLocation'
import MarkdownRenderer from '../MarkdownRenderer'
import { CARD_RADIUS } from './NotificationCard'
import { DEFAULT_META, KIND_META, decisionFailedCopy, noteActionLabel, noteLinkLabel, noteText, safeInternalUrl, stripMd } from './notifMeta'
import { inboxItemForNote, waitingItemCount, type InboxItem } from './notificationInboxModel'
import { inboxBriefParts, type InboxItemExtra } from './inboxBriefModel'
import { ApprovalConsequences, InboxBrief } from './InboxBrief'
import { coversIrreversible, sessionAllowLabel } from '../chat-input/sessionAllow'
import { SessionRiskLine } from '../HighRiskLine'
import type { NotificationInboxData } from './useNotificationInbox'

export interface NotificationInboxProps {
  inbox: NotificationInboxData
  /** A note the banner or the approval toast opened the sheet on: its card opens and its row scrolls into view. */
  revealTs?: string | null
  /** The item whose card is open, by id (`aria-current` on its row). */
  openId?: string | null
  /** Open an item's card, or close it with null. */
  onOpen?: (id: string | null) => void
  /** A wide sheet: the first row's card opens when the list first has a row. */
  autoOpen?: boolean
  /** Leave for a chat through the host's guarded exit. */
  onOpenChat: (slot: string, note?: Notification) => void
  /** Leave for an in-app page a note links to, through the same exit. */
  onOpenUrl: (url: string) => void
}

type Tint = { icon: JSX.Element; tint: string }
const APPROVAL_TINT: Tint = { icon: <ShieldCheck size={14} />, tint: 'bg-warn/15 text-warn-text' }
const QUESTION_TINT: Tint = { icon: <MessageCircleQuestion size={14} />, tint: 'bg-accent/15 text-accent' }
const REPLY_TINT: Tint = { icon: <Reply size={14} />, tint: 'bg-info/15 text-info-text' }
const SESSION_TINT: Tint = { icon: <MessageSquare size={14} />, tint: 'bg-bg-hover text-muted' }

function attentionTint(a: AttentionItem): Tint {
  if (a.kind === 'approval') return APPROVAL_TINT
  if (a.kind === 'question') return a.question?.followUp ? REPLY_TINT : QUESTION_TINT
  return SESSION_TINT
}

/** What a row says about itself: icon, one-line title, the collapsed summary.
 *  The summary is the brief's "why you" line when there is one. */
function describe(item: InboxItem, t: (key: string, opts?: Record<string, unknown>) => string, slotByKey: ReadonlyMap<string, ChatSlot>, whyYou?: string): { tint: Tint; title: string; summary: string } {
  const base = describeBase(item, t, slotByKey)
  return whyYou ? { ...base, summary: whyYou } : base
}

function describeBase(item: InboxItem, t: (key: string, opts?: Record<string, unknown>) => string, slotByKey: ReadonlyMap<string, ChatSlot>): { tint: Tint; title: string; summary: string } {
  if (item.kind !== 'attention') {
    const { title, body } = noteText(item.note)
    const meta = KIND_META[item.note.kind] || DEFAULT_META
    return { tint: item.kind === 'approval_row' ? APPROVAL_TINT : { icon: <>{meta.icon}</>, tint: meta.color }, title, summary: stripMd(body || '') }
  }
  const a = item.attention
  const tint = attentionTint(a)
  if (a.kind === 'approval') {
    const title = a.crewCount !== undefined ? t('commandCenter.crew_approval_waiting', { count: a.crewCount })
      : (a.approval && approvalTitle(a.approval)) || t('commandCenter.approval_needed')
    return { tint, title, summary: a.approval?.tool_purpose?.trim() || '' }
  }
  if (a.kind === 'question' && a.question) {
    const q = a.question
    const labels = (q.questions[0]?.options || []).map(o => o.label).filter(Boolean)
    // A follow-up's card already says the session waits for a choice, so its
    // row is titled with the reply that offered the choices.
    const reply = q.followUp ? stripMarkersForDisplay(slotByKey.get(a.slot)?.last_message || '').trim() : ''
    const title = q.followUp ? reply || t('components.notifications.notificationInbox.waiting_title') : questionText(q) || t('components.notifications.notificationInbox.waiting_title')
    // Collapsed, a follow-up row's title is its reply: the summary says what to pick from.
    // A card's title is already its question, so its summary is the choices too.
    return { tint, title, summary: labels.length ? fmtList(labels, { type: 'disjunction' }) : '' }
  }
  return { tint, title: t('components.notifications.notificationInbox.waiting_title'), summary: '' }
}

function chatName(slot: string | undefined, slotByKey: ReadonlyMap<string, ChatSlot>, note?: Notification): string {
  const row = slot ? slotByKey.get(slot) : undefined
  if (row) return memberThreadTitle(row, []) ?? sessionDisplayTitle(row)
  return note ? (KIND_META[note.kind] || DEFAULT_META).label : ''
}

function ago(at: number | null, now: number): string {
  if (at === null) return ''
  return fmtRelative(now - at < 60_000 ? now : at, { now })
}

/** A local approval row's answer: the request it shows, and Approve or Reject
 *  through `decideApprovalRow`, the feed's one decide path. A row that is decided
 *  only in its chat (a deny-rule override, a Crew Mode worker's request) says so. */
function ApprovalRowAnswer({ n }: { n: Notification }) {
  const { t } = useTranslation()
  const dispatch = useAppDispatch()
  const marks = useAppSelector(s => approvalMarks(s.notifications), shallowEqual)
  const [failed, setFailed] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const decidable = !n.crew_member && !decidedInItsChat(n) && rowPhase(marks, n.ts).phase === 'live'
  const decide = (action: 'approve' | 'reject') => {
    setFailed(null)
    setPending(true)
    void dispatch(decideApprovalRow({ n, action })).then(result => {
      setPending(false)
      if (decideApprovalRow.fulfilled.match(result) && result.payload.kind === 'failed') setFailed(decisionFailedCopy(result.payload.reason))
    })
  }
  return <div className="space-y-2">
    {/* The body is the feed's markdown (the source in bold, the request in its own
        code block), drawn as the feed and the detail panel draw it. */}
    {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users must be able to scroll the whole request. */}
    <div tabIndex={0} className="max-w-full max-h-[40vh] overflow-auto break-words text-[12.5px] text-text" data-testid="notification-inbox-approval-body"><MarkdownRenderer content={n.body || ''} readOnlyCode /></div>
    {n.approval_reason && <p className="text-[12px] text-warn break-words">{n.approval_reason}</p>}
    <ErrorNotice variant="inline" message={failed} askAgent />
    {/* What each button leads to, read before the footer that makes the choice. */}
    {decidable && <SessionRiskLine sessionAllow={n.session_allow} />}
    {decidable && <ApprovalConsequences kind="request" session={!!sessionAllowLabel(n.session_allow)} />}
    {decidable
      // Not `data-answer-actions`: an approval's buttons stay below the request
      // they decide, never in view while it is scrolled out of sight.
      ? <div className="flex gap-2">
        {/* The button names what its yes covers (`decideApprovalRow` sends that scope), as the feed's does. */}
        <Btn primary={!coversIrreversible(n.session_allow)} className="min-h-9" busy={pending} onClick={() => decide('approve')}>{sessionAllowLabel(n.session_allow) || t('components.notifications.notificationFeed.approve')}</Btn>
        <Btn className="min-h-9" busy={pending} onClick={() => decide('reject')}>{t('components.notifications.notificationFeed.reject')}</Btn>
      </div>
      : <p className="text-[12px] text-muted">{t('commandCenter.open_to_answer')}</p>}
  </div>
}

/** A stored note that waits: its whole body, its first in-app link, and Done. */
function NoteAnswer({ n, onOpenUrl, ackable, onDone }: { n: Notification; onOpenUrl: (url: string) => void; ackable: boolean; onDone: (ts: string) => void }) {
  const { t } = useTranslation()
  const { body } = noteText(n)
  const action = (n.actions || []).find(a => safeInternalUrl(a.url))
  const link = action ? { label: noteActionLabel(n, action), url: safeInternalUrl(action.url)! }
    : safeInternalUrl(n.url) ? { label: noteLinkLabel(n), url: safeInternalUrl(n.url)! } : null
  return <div className="space-y-2">
    {body && <p className="whitespace-pre-wrap break-words text-[13px] text-text max-w-[68ch]">{stripMd(body)}</p>}
    <div className="flex gap-2" data-answer-actions>
      {ackable && <Btn primary className="min-h-9" onClick={() => onDone(n.ts)}>{t('components.notifications.notificationInbox.done')}</Btn>}
      {link && <Btn className="min-h-9" onClick={() => onOpenUrl(link.url)}>{link.label}</Btn>}
    </div>
  </div>
}

/** What a row and its card say about an item: its icon, title, the chat and time,
 *  the one line that says why the person is needed, and the way to its chat. */
function useItemFace(item: InboxItem, extra: InboxItemExtra | undefined, slotByKey: ReadonlyMap<string, ChatSlot>, now: number) {
  const { t } = useTranslation()
  const parts = inboxBriefParts(item, extra)
  const { tint, title, summary } = describe(item, t, slotByKey, parts.whyYou)
  const note = item.kind === 'attention' ? undefined : item.note
  const chat = chatName(item.slot, slotByKey, note)
  const time = ago(item.at, now)
  const meta = chat && time ? t('components.notifications.notificationInbox.row_meta', { chat, time }) : chat || time
  // A Crew Mode or Bot notice carries its own link, to the card that decides it.
  const ownLink = item.kind === 'attention' && (item.attention.crewCard || item.attention.mateChat)
  const chatSlot = !ownLink && item.slot ? item.slot : null
  const kindIcon = <span className={`w-[26px] h-[26px] rounded-[8px] flex items-center justify-center shrink-0 ${tint.tint}`} aria-hidden="true">{tint.icon}</span>
  const face = item.bot ? <CrewmateNoteFace member={item.bot} size={26} fallback={kindIcon} /> : kindIcon
  // A Bot's session names its Bot above the title; the Bot's own thread is already named by its chat.
  const botLine = item.bot && slotByKey.get(item.slot ?? '')?.mode !== 'member'
    ? <CrewmateNoteLabel member={item.bot} fallback={memberThreadTitle({ mode: 'member', agent: item.bot.name }, []) ?? item.bot.name}>
      {label => <span className="text-[11px] text-muted truncate leading-tight mb-0.5" data-testid="notification-inbox-bot">{label}</span>}
    </CrewmateNoteLabel>
    : null
  return { parts, title, summary, meta, chat, chatSlot, note, face, botLine }
}

/** One compact row of the list: icon or Bot face, title, chat and time, and why
 *  the person is needed. It answers nothing itself: pressing it opens its card. */
function InboxRow({ item, extra, open, onOpen, slotByKey, now }: {
  item: InboxItem
  extra?: InboxItemExtra
  open: boolean
  onOpen: () => void
  slotByKey: ReadonlyMap<string, ChatSlot>
  now: number
}) {
  // A row that is leaving takes no input and no focus while it collapses.
  const present = useIsPresent()
  const { title, summary, meta, face, botLine } = useItemFace(item, extra, slotByKey, now)
  return <Glass
    variant="panel"
    radius={CARD_RADIUS}
    data-notif-row
    data-inbox-item={item.id}
    {...((present ? {} : { inert: '', 'data-inbox-leaving': '' }) as HTMLAttributes<HTMLDivElement>)}
    className={`notif-material glass-shadow ${open ? 'outline outline-2 -outline-offset-2 outline-accent' : 'glass-hover'}`}
  >
    <Clickable
      onClick={onOpen}
      aria-current={open ? 'true' : undefined}
      data-inbox-toggle
      className="flex items-start gap-2.5 w-full px-3 py-2.5 text-left cursor-pointer rounded-[inherit] focus-ring"
    >
      {face}
      <span className="flex-1 min-w-0 flex flex-col">
        {botLine}
        <span className="text-[13px] font-semibold text-text-strong leading-tight truncate">{title}</span>
        {meta && <span className="text-[11px] text-muted truncate mt-0.5">{meta}</span>}
        {summary && <span className="text-[12px] text-muted truncate mt-1">{summary}</span>}
      </span>
      <ChevronRight size={15} aria-hidden="true" className="text-muted shrink-0 mt-0.5" />
    </Clickable>
  </Glass>
}

export interface NotificationInboxCardProps extends Pick<NotificationInboxProps, 'inbox' | 'onOpenChat' | 'onOpenUrl'> {
  item: InboxItem
  /** Narrow: the card takes the whole sheet and offers a way back to the list. */
  onBack?: () => void
}

/**
 * The detail card of one inbox item, in the sheet's detail-panel slot: a header
 * (icon or Bot, title, chat, time, Open chat), then Background, Why you, the
 * whole command of an approval, the options with their consequences, and the
 * answer controls, which stay in view at the foot of the body while it scrolls
 * (`data-answer-actions`), except an approval's: its buttons stay below the
 * request they decide. The answer paths are the row's own: `AttentionCard`,
 * `decideApprovalRow`, and Done. A half-typed answer lives in the inbox hook, so
 * it survives the card closing.
 */
export function NotificationInboxCard({ item, inbox, onOpenChat, onOpenUrl, onBack }: NotificationInboxCardProps) {
  const { t } = useTranslation()
  const slots = useAppSelector(s => s.dashboard.slots)
  const slotByKey = new Map(slots.map(s => [s.key, s]))
  const headingId = useId()
  const headingRef = useRef<HTMLHeadingElement | null>(null)
  const { parts, title, meta, chat, chatSlot, note, face, botLine } = useItemFace(item, inbox.extras.get(item.id), slotByKey, Date.now())
  // A card that replaced the one just answered takes the focus its controls held.
  // Laid over the list (it has Back), the card always takes focus: the row that
  // opened it is hidden under it and leaves the tab order.
  useEffect(() => {
    const active = document.activeElement
    if (onBack || !active || active === document.body || !active.isConnected) headingRef.current?.focus({ preventScroll: true })
  }, [item.id]) // eslint-disable-line react-hooks/exhaustive-deps
  const sessionYes = item.kind === 'attention' && !!sessionAllowLabel(item.attention.approval?.session_allow)
  const consequences = parts.approvalConsequences ? <ApprovalConsequences session={sessionYes} /> : null
  return <section
    aria-labelledby={headingId}
    data-testid="notification-inbox-card"
    data-inbox-card={item.id}
    className="flex flex-col h-full min-h-0"
  >
    <header className="flex items-start gap-3 px-5 pt-4 pb-3 border-b border-border shrink-0">
      {onBack && <Btn className="shrink-0 border-none bg-transparent px-1 py-0.5 text-[12.5px] text-muted hover:text-accent hover:bg-transparent" onClick={onBack} data-testid="notification-inbox-card-back">
        <ArrowLeft size={14} aria-hidden="true" />{t('app.nav_back')}
      </Btn>}
      {face}
      <div className="flex-1 min-w-0 flex flex-col">
        {botLine}
        <h3 id={headingId} ref={headingRef} tabIndex={-1} className="m-0 text-[15px] font-semibold text-text-strong leading-snug break-words focus:outline-none">{title}</h3>
        {meta && <span className="text-[12px] text-muted mt-0.5">{meta}</span>}
      </div>
      {chatSlot && (
        <Btn className="shrink-0 whitespace-nowrap border-none bg-transparent px-1 py-0.5 text-[12px] text-muted hover:text-accent hover:bg-transparent" onClick={() => onOpenChat(chatSlot, note)}>
          {t('components.notifications.notificationInbox.open_chat')}<ArrowUpRight size={12} aria-hidden="true" />
        </Btn>
      )}
    </header>
    <div
      data-inbox-card-body
      // The card has room, so an approval's command wraps whole instead of scrolling sideways.
      className="flex-1 min-h-0 overflow-y-auto px-5 pt-4 space-y-4 text-[13px] [&_pre[role=region]]:whitespace-pre-wrap [&_pre[role=region]]:[overflow-wrap:anywhere] [&_[data-answer-actions]]:sticky [&_[data-answer-actions]]:bottom-0 [&_[data-answer-actions]]:z-10 [&_[data-answer-actions]]:bg-card [&_[data-answer-actions]]:py-3 [&_[data-answer-actions]]:-mx-5 [&_[data-answer-actions]]:px-5 [&_[data-answer-actions]]:border-t [&_[data-answer-actions]]:border-border"
    >
      <div className="max-w-[68ch]"><InboxBrief parts={parts} /></div>
      {/* No hand-off: this card can hold an unsent answer draft. */}
      {/* A note's Done waits for the read that says this caller may use it: unknown is not yes. */}
      <ErrorNotice variant="inline" impact="partial" message={!inbox.extrasFailed ? null : t(item.kind === 'note' ? 'components.notifications.notificationInbox.done_unknown' : 'components.notifications.notificationInbox.brief_load_failed')} />
      {/* Keyed on the item, so the next item never inherits this one's answered state or choices. */}
      {item.kind === 'attention'
        ? <AttentionCard
          key={item.id}
          bare
          item={item.attention}
          title={chat}
          onOpenSession={slot => onOpenChat(slot)}
          onDraftChange={item.attention.question ? answers => inbox.onQuestionDraftChange(item.attention.question!, answers) : undefined}
          draftAnswers={item.attention.question ? inbox.questionDraft(item.attention.question) : undefined}
          beforeActions={consequences}
        />
        : item.kind === 'approval_row' ? <ApprovalRowAnswer key={item.id} n={item.note} />
        : <NoteAnswer key={item.id} n={item.note} onOpenUrl={onOpenUrl} ackable={inbox.extras.get(item.id)?.ackable === true} onDone={inbox.ackNote} />}
      {item.kind !== 'attention' && consequences}
      <div className="h-1" aria-hidden="true" />
    </div>
  </section>
}

/** One list entry, entering and leaving as itself. It clips its row only while
 *  its height moves; at rest the row's shadow falls outside it. */
function InboxListItem({ leave, reduceMotion, children }: { leave: TargetAndTransition; reduceMotion: boolean; children: ReactNode }) {
  const present = useIsPresent()
  const [moving, setMoving] = useState(false)
  return <motion.div
    role="listitem"
    className={`pb-2 ${moving || !present ? 'overflow-hidden' : ''}`}
    initial={reduceMotion ? false : { opacity: 0, height: 0 }}
    animate={{ opacity: 1, height: 'auto' }}
    exit={leave}
    onAnimationStart={() => setMoving(true)}
    onAnimationComplete={() => setMoving(false)}
  >{children}</motion.div>
}

/** Which item's card opens when the open one leaves the list: the item now at
 *  its place, else the one above, else none. Pure, so the rule is tested alone. */
export function nextOpenAfterLeave(previous: readonly string[], live: readonly string[], openId: string | null): string | null | undefined {
  if (!openId || live.includes(openId)) return undefined
  const at = previous.indexOf(openId)
  if (at < 0) return undefined
  return live.length ? live[Math.min(at, live.length - 1)] : null
}

/** The row Up or Down moves to from *index*, kept inside the list. */
export function rowStep(index: number, count: number, key: string): number | null {
  if (key === 'ArrowDown') return Math.min(index + 1, count - 1)
  if (key === 'ArrowUp') return Math.max(index - 1, 0)
  if (key === 'Home') return 0
  if (key === 'End') return count - 1
  return null
}

/**
 * The bell's inbox while Smart notification is on: only what waits on the
 * person, oldest first, as a list of compact rows. A row answers nothing: it
 * opens that item's card (`NotificationInboxCard`, drawn by the sheet in the
 * detail panel's slot) and is marked `aria-current` while its card is open.
 * Up and Down move between rows; Enter or Space opens one. With `autoOpen` (a
 * wide sheet) the first row's card opens when the list first has a row. When
 * the open item leaves (answered here or elsewhere) the item now at its place
 * opens, else the one above, else the card closes; an answered row leaves as
 * itself, collapsing in place, and focus is never left on <body>.
 *
 * Height and opacity only, never `layout`: the sheet is moved by a compositor
 * animation (`registerDrawerTargets`), under which a layout-projection node
 * would misattribute the sheet's travel to its rows.
 */
export default function NotificationInbox({ inbox, revealTs = null, openId = null, onOpen = () => {}, autoOpen = false, onOpenChat }: NotificationInboxProps) {
  const { t } = useTranslation()
  const reduceMotion = useReducedMotion()
  const slots = useAppSelector(s => s.dashboard.slots)
  // This tab's approval rows whose decision was refused or ended first: retired, and
  // so no longer listed (`rowPhase`), each said above the list.
  const marks = useAppSelector(st => approvalMarks(st.notifications), shallowEqual)
  const allRows = useAppSelector(st => st.notifications.items)
  const dispatch = useAppDispatch()
  const notDecided = useMemo(
    () => allRows.filter(n => isLocalApprovalRow(n) && rowPhase(marks, n.ts).phase === 'retired'),
    [allRows, marks],
  )
  const slotByKey = new Map(slots.map(s => [s.key, s]))
  const { items } = inbox
  const listRef = useRef<HTMLDivElement | null>(null)
  const ids = items.map(item => item.id)
  const idsKey = ids.join('\n')
  const onOpenRef = useRef(onOpen)
  onOpenRef.current = onOpen

  const focusRow = useCallback((id: string | undefined) => {
    const el = id ? listRef.current?.querySelector<HTMLElement>(`[data-inbox-item="${CSS.escape(id)}"] [data-inbox-toggle]`) : null
    ;(el ?? listRef.current)?.focus({ preventScroll: true })
  }, [])

  // A wide sheet lands on something to read: the first row's card, once.
  const autoOpened = useRef(false)
  useEffect(() => {
    if (!autoOpen || autoOpened.current || openId || !ids.length) return
    autoOpened.current = true
    onOpenRef.current(ids[0])
  }, [autoOpen, idsKey, openId]) // eslint-disable-line react-hooks/exhaustive-deps

  // A note the banner or the approval toast opened the sheet on: its card opens.
  const revealed = revealTs ? inboxItemForNote(items, revealTs)?.id : undefined
  useEffect(() => {
    if (!revealed) return
    autoOpened.current = true
    onOpenRef.current(revealed)
    listRef.current?.querySelector(`[data-inbox-item="${CSS.escape(revealed)}"]`)?.scrollIntoView?.({ block: 'nearest' })
  }, [revealed])

  // The open item left: its card moves on to the next waiting item.
  const previousIds = useRef(ids)
  useEffect(() => {
    const next = nextOpenAfterLeave(previousIds.current, ids, openId)
    previousIds.current = ids
    if (next === undefined) return
    onOpenRef.current(next)
    if (next === null) requestAnimationFrame(() => {
      const active = document.activeElement
      if (!active || active === document.body || !active.isConnected) focusRow(ids[0])
    })
  }, [idsKey]) // eslint-disable-line react-hooks/exhaustive-deps

  // A row the list held focus on that leaves while focus is in it (or fell to
  // <body>) hands focus to the row now at its place, else the list.
  const focused = useRef<{ id: string; index: number } | null>(null)
  const idsRef = useRef(ids)
  idsRef.current = ids
  const rescueFocus = useCallback(() => {
    const was = focused.current
    if (!was || idsRef.current.includes(was.id)) return
    const active = document.activeElement
    const lost = !active || active === document.body || !active.isConnected || !!active.closest('[data-inbox-leaving]')
    focused.current = null
    if (!lost) return
    const live = idsRef.current
    focusRow(live[Math.min(was.index, live.length - 1)])
  }, [focusRow])
  useEffect(() => { rescueFocus() }, [idsKey, rescueFocus])
  const onFocusCapture = (e: React.FocusEvent) => {
    const row = (e.target as Element).closest<HTMLElement>('[data-inbox-item]')
    const id = row?.dataset.inboxItem
    if (id && !row.hasAttribute('data-inbox-leaving')) focused.current = { id, index: Math.max(0, ids.indexOf(id)) }
  }
  const onKeyDown = (e: React.KeyboardEvent) => {
    const row = (e.target as Element).closest<HTMLElement>('[data-inbox-item]')
    if (!row || !(e.target as Element).hasAttribute('data-inbox-toggle')) return
    const to = rowStep(ids.indexOf(row.dataset.inboxItem ?? ''), ids.length, e.key)
    if (to === null || to < 0) return
    e.preventDefault()
    focusRow(ids[to])
  }

  const now = Date.now()
  const leave: TargetAndTransition = reduceMotion
    ? { opacity: 0, transition: { duration: 0 } }
    : { opacity: 0, height: 0, paddingBottom: 0, transition: { duration: 0.22, ease: [0.4, 0, 0.2, 1] } }
  // The bell's own count: a note a mute silenced is listed and counted nowhere.
  const waiting = waitingItemCount(items)
  return <div className="flex flex-col flex-1 min-h-0" data-testid="notification-inbox">
    <div className="flex items-center gap-2 px-1 pb-1.5">
      <h2 className="m-0 text-[14px] font-bold text-text-strong">{t('components.notifications.notificationInbox.title')}</h2>
      {waiting > 0 && <Badge variant="warn" className="text-[11px] px-1.5 py-0" data-testid="notification-inbox-count">{fmtNumber(waiting)}</Badge>}
    </div>
    {/* No hand-off: the open card can hold an unsent answer draft. */}
    {inbox.stale && <ErrorNotice className="mb-2" message={t('commandCenter.stale')} />}
    {/* A refused Done brings its note back after the card has left with it, so
        the reason is said here, above the list, naming the note: the card open
        by then is another item's. No hand-off: the open card can hold an unsent
        answer draft. */}
    {items.map(i => i.kind === 'note' && inbox.ackFailed[i.note.ts]
      ? <ErrorNotice key={i.id} className="mb-2" message={t('components.notifications.notificationInbox.done_failed', { title: i.note.title })} />
      : null)}
    {/* An approval this tab decided that did not take effect has left the list with
        its card, so it is said here, with a close X that dismisses the row. Decided
        elsewhere first is status, as in the feed: nothing the person did failed. A
        decision that failed while its request ended is an error, quoting the reason.
        No hand-off: the open card can hold an unsent answer draft. */}
    {notDecided.map(n => {
      const failure = rowPhase(marks, n.ts).endedFailure
      const dismiss = () => { void dispatch(dismissLocalApprovalRow(n.ts)) }
      return failure === null
        ? <StatusNotice key={`not-decided:${n.ts}`} tone="info" className="mb-2" testId="notification-inbox-not-decided" onDismiss={dismiss}
            message={t('components.notifications.notificationInbox.decision_not_taken', { title: n.title })} />
        : <ErrorNotice key={`not-decided:${n.ts}`} className="mb-2" onDismiss={dismiss}
            message={decisionFailedCopy(failure, { ended: true }) ?? t('components.notifications.notificationInbox.decision_not_taken', { title: n.title })} />
    })}
    {/* Notices are not items, so they sit above the list, not in it. Open
        session leaves through the bell's guarded exit and closes the sheet. */}
    {inbox.restoredQuestionNotices.map(notice => (
      <div key={notice.id} className="pb-2 notif-material" data-nc-material>
        <RestoredQuestionNotice
          slot={notice.slot}
          question={notice.question}
          title={chatName(notice.slot, slotByKey)}
          onDismiss={() => inbox.dismissRestoredQuestionNotice(notice.id)}
          onOpenSession={slot => onOpenChat(slot)}
        />
      </div>
    ))}
    {/* Up and Down are handled once here for every row's opener (each row is a
        button), so the list owns the roving step between them. */}
    {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
    <div
      {...uiLocation('notifications.inbox.list', listRef)}
      role="list"
      aria-label={t('components.notifications.notificationInbox.title')}
      tabIndex={-1}
      onFocusCapture={onFocusCapture}
      onKeyDown={onKeyDown}
      data-testid="notification-inbox-list"
      className="flex-1 min-h-0 overflow-y-auto px-4 -mx-4 pt-0.5 pb-2 focus:outline-none"
    >
      <AnimatePresence initial={false} onExitComplete={rescueFocus}>
        {items.map(item => (
          <InboxListItem key={item.id} leave={leave} reduceMotion={!!reduceMotion}>
            <InboxRow
              item={item}
              extra={inbox.extras.get(item.id)}
              open={item.id === openId}
              onOpen={() => onOpen(item.id)}
              slotByKey={slotByKey}
              now={now}
            />
          </InboxListItem>
        ))}
      </AnimatePresence>
      {!items.length && !inbox.loading && <EmptyState testId="notification-inbox-empty" icon={<Inbox className="lucide-inline" />} title={t('components.notifications.notificationInbox.empty')} />}
    </div>
  </div>
}
