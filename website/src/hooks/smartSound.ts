/**
 * Smart sound: while the Smart notification setting is on, a sound plays
 * only for something that waits on the person. Every place that triggers a
 * notification sound asks here with one call; with Smart notification off each call
 * plays exactly what the site played before.
 *
 * With Smart notification on:
 * - only what waits rings: an approval, a native permission prompt, a question
 *   card, a note the gateway stamped `inbox: "waiting"`. A held note, and a note
 *   with no `inbox` field, never rings;
 * - a turn-done chime plays only when the turn ended waiting on the person
 *   (`ringTurnDone`);
 * - nothing rings for the chat the person is looking at, by the in-app banner's
 *   own test (`targetsCurrentView`);
 * - several items arriving together ring once (`SMART_SOUND_COALESCE_MS`). Only
 *   a sound that plays starts that window: one the person's sound settings
 *   silence (`notificationSoundFor`) leaves the next item free to ring.
 *
 * The person's own sound settings (mute, timed mute, sound hours, volume,
 * per-kind sounds, theme packs) still apply after this, in the listeners of the
 * `mc-notification` event (`useNotificationSound`, `ThemeExperienceLayer`), and
 * the sites keep their own gates (`no_sound`, a silenced or passive note, a
 * muted session, reconnect replay) ahead of the call.
 */
import { store } from '../store'
import type { ChatSlot, Notification } from '../types'
import { smartNotificationOn } from '../utils/smartNotification'
import { appPathname } from '../lib/basePath'
import { getViewedThreadSlot } from '../lib/viewedThread'
import { offeredReplyOptions } from '../pages/chat/command-center/model'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { dispatchMcNotification, TURN_DONE_KIND } from './notificationEvent'
import { targetsCurrentView } from './notificationBanner'
import { isWindowAway } from './windowAway'
import { loadSoundSettings, notificationSoundFor } from './useNotificationSound'

/** How long after a sound every further one is dropped, so items that arrive
 *  together (a turn that ends on a question card, several approvals a batch
 *  raised) ring once. Leading edge: the first item rings at once. */
export const SMART_SOUND_COALESCE_MS = 1500

/** How long a finished turn waits for its slot row to say whether the reply
 *  ended in `[OPTIONS:]`: the row (`has_options`) arrives with the slots push,
 *  which can land just after `chat_done`. Past it the turn counts as finished. */
export const SMART_SOUND_TURN_SETTLE_MS = 5000

let lastRingAt = Number.NEGATIVE_INFINITY

/** Test seam: forget the coalescing window. */
export function __resetSmartSoundForTests(): void {
  lastRingAt = Number.NEGATIVE_INFINITY
}
registerModuleStateReset(__resetSmartSoundForTests)

export const smartSoundOn = (): boolean => smartNotificationOn()

/** What a sound is about: the note it announces, or the chat it comes from. */
export interface SoundSubject {
  /** Whether it waits on the person. A note waits only when stamped `waiting`. */
  waits: boolean
  slot?: string | null
  note?: Notification
}

/** Whether the person is looking at what *subject* is about: the window is
 *  focused and shows that chat (or the note's own page). The banner's test, so
 *  the two never disagree about what is on screen. */
export function lookingAt(subject: Pick<SoundSubject, 'slot' | 'note'>): boolean {
  const note = subject.note ?? (subject.slot ? { kind: '', title: '', body: '', ts: '', slot: subject.slot } : null)
  if (!note) return false
  const state = store.getState()
  return targetsCurrentView(note, {
    pathname: appPathname(),
    activeSlot: state.chat.activeSlot,
    windowFocused: !isWindowAway(),
    viewedThread: getViewedThreadSlot(),
    relayCovered: state.instances?.relayActive != null,
  })
}

function ringOnce(kind: string): void {
  const now = Date.now()
  if (now - lastRingAt < SMART_SOUND_COALESCE_MS) return
  // The listeners decide what plays by the same rule, so a kind the person's
  // settings silence (mute, volume 0, a category set to none) takes no window.
  if (notificationSoundFor(kind, loadSoundSettings(), undefined, now) !== null) lastRingAt = now
  dispatchMcNotification(kind)
}

/** Play the `kind` sound for *subject*: unconditionally with Smart notification off,
 *  as the site always did; with it on, only for what waits and is not on screen,
 *  once per coalescing window. */
export function ring(kind: string, subject: SoundSubject): void {
  if (!smartSoundOn()) { dispatchMcNotification(kind); return }
  if (!subject.waits || lookingAt(subject)) return
  ringOnce(kind)
}

/** The waiting note a frame carries, as a sound subject. */
export const noteSubject = (n: Notification): SoundSubject => ({ waits: n.inbox === 'waiting', note: n, slot: n.slot })

/** Whether a finished turn's slot row says the reply ended waiting on a choice. */
const rowWaits = (row: ChatSlot | undefined): boolean => !!row && !row.running && (offeredReplyOptions(row).length > 0 || !!row.needs_input)

/**
 * The turn-done chime for a turn the site's own gate would chime for. With the
 * preview off it plays `kind` as before. With it on, the turn rings only when
 * it ended waiting on the person:
 * - `waiting` (the frame said it needs input, or a question card is open for
 *   it, or it ended in an error that stops the chat) rings now;
 * - otherwise the slot row decides: a reply that ended in `[OPTIONS:]`, or a
 *   slot that needs input. The row may still describe the running turn when
 *   `chat_done` arrives, so the decision waits for the row to say the turn
 *   stopped (at most `SMART_SOUND_TURN_SETTLE_MS`); a row that says it already
 *   is read at once. A turn that simply finished is silent.
 */
export function ringTurnDone(kind: string, turn: { slot: string; waiting: boolean }): void {
  if (!smartSoundOn()) { dispatchMcNotification(kind); return }
  whenTurnWaits(turn, byRow => ring(byRow ? TURN_DONE_KIND : kind, { waits: true, slot: turn.slot }))
}

/**
 * Run *then* once a finished turn is known to have ended waiting on the person,
 * and never for one that simply finished: at once for a `waiting` turn, else when
 * its slot row says so, by `ringTurnDone`'s rule. `byRow` says the row decided it
 * (a reply that ended in `[OPTIONS:]`, or a slot that needs input). The chime and
 * the chat-complete OS toast both wait on it, so neither announces a turn that
 * needs nothing from the person.
 */
export function whenTurnWaits(turn: { slot: string; waiting: boolean }, then: (byRow: boolean) => void): void {
  if (turn.waiting) { then(false); return }
  const rowOf = () => store.getState().dashboard.slots.find(s => s.key === turn.slot)
  const decide = (row: ChatSlot | undefined) => { if (rowWaits(row)) then(true) }
  const now = rowOf()
  if (now && !now.running) { decide(now); return }
  let done = false
  const finish = () => { done = true; unsubscribe(); window.clearTimeout(timer) }
  const unsubscribe = store.subscribe(() => {
    if (done) return
    const row = rowOf()
    if (row && !row.running) { finish(); decide(row) }
  })
  const timer = window.setTimeout(() => { if (!done) finish() }, SMART_SOUND_TURN_SETTLE_MS)
}
