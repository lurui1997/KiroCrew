/**
 * Smart sound's turn rule when `chat_done` lands before the slot row says the
 * turn stopped: the row decides when it arrives, and a row that never settles
 * within SMART_SOUND_TURN_SETTLE_MS leaves the turn silent and stops listening.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { store } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import { MC_NOTIFICATION_EVENT } from './notificationEvent'
import { ringTurnDone, SMART_SOUND_TURN_SETTLE_MS } from './smartSound'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'

const SLOT = 'turn-slot'
let heard: string[]
const onSound = (e: Event) => heard.push((e as CustomEvent<{ kind: string }>).detail.kind)

beforeEach(() => {
  vi.useFakeTimers()
  heard = []
  localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
  window.addEventListener(MC_NOTIFICATION_EVENT, onSound)
  store.dispatch(sseSlots([{ key: SLOT, messages: 1, running: true }]))
})
afterEach(() => {
  window.removeEventListener(MC_NOTIFICATION_EVENT, onSound)
  localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
  store.dispatch(sseSlots([{ key: 'other', messages: 0, running: false }]))
  vi.useRealTimers()
})

describe('ringTurnDone', () => {
  it('rings when the row that arrives after chat_done ends on [OPTIONS:]', () => {
    ringTurnDone('turn', { slot: SLOT, waiting: false })
    expect(heard).toEqual([])
    store.dispatch(sseSlots([{ key: SLOT, messages: 2, running: false, has_options: true, options: ['A', 'B'] }]))
    expect(heard).toEqual(['turn'])
  })

  it('stays silent when the row never settles, and stops listening', () => {
    ringTurnDone('turn', { slot: SLOT, waiting: false })
    vi.advanceTimersByTime(SMART_SOUND_TURN_SETTLE_MS)
    store.dispatch(sseSlots([{ key: SLOT, messages: 2, running: false, has_options: true, options: ['A'] }]))
    expect(heard).toEqual([])
  })

  it('plays the site sound unchanged with Smart notification off', () => {
    localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
    ringTurnDone('turn', { slot: SLOT, waiting: false })
    expect(heard).toEqual(['turn'])
  })
})
