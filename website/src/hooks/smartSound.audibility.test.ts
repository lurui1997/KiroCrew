/**
 * Smart sound's coalescing window is charged only by a sound that plays: a kind
 * the person's sound settings silence (a category set to none, a timed mute)
 * must not hold back a different, audible kind that arrives inside the window.
 * Each case counts the tones the real `useNotificationSound` listener actually
 * schedules, not the notification events dispatched.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { ring, SMART_SOUND_COALESCE_MS } from './smartSound'
import { saveSoundSettings, useNotificationSound, type SoundSettings } from './useNotificationSound'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'

const createOscillator = vi.fn(() => ({
  connect: vi.fn(), disconnect: vi.fn(), start: vi.fn(), stop: vi.fn(), type: '', frequency: { value: 0 }, onended: null,
}))
const mockCtx = {
  state: 'running' as const,
  currentTime: 0,
  destination: {},
  resume: vi.fn(() => Promise.resolve()),
  createOscillator,
  createGain: vi.fn(() => ({
    gain: { setValueCurveAtTime: vi.fn(), exponentialRampToValueAtTime: vi.fn() },
    connect: vi.fn(),
    disconnect: vi.fn(),
  })),
}
const AudioContextMock = vi.fn(function () { return mockCtx })

const settings = (extra: Partial<SoundSettings>): SoundSettings => ({ enabled: true, volume: 0.35, perCategory: { all: 'chime' }, ...extra })
const subject = { waits: true, slot: 'chat-off-screen' }
/** Tones scheduled so far: each played preset schedules at least one. */
const played = () => createOscillator.mock.calls.length

describe('smart sound coalescing counts only sounds that play', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.useFakeTimers()
    vi.setSystemTime(1_700_000_000_000)
    vi.stubGlobal('AudioContext', AudioContextMock)
    localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    renderHook(() => useNotificationSound())
    // The listener drops a tone within 300 ms of `performance.now()` 0, its
    // start value; a real page is always past that.
    vi.advanceTimersByTime(1000)
  })
  afterEach(() => {
    localStorage.clear()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('a silent turn category does not swallow an audible approval 500 ms later', () => {
    saveSoundSettings(settings({ perCategory: { all: 'chime', turn: 'none' } }))
    ring('turn', subject)
    expect(played()).toBe(0)
    vi.advanceTimersByTime(500)
    ring('approval', subject)
    expect(played()).toBeGreaterThan(0)
  })

  it('a ring during a timed mute does not hold back the first one after it ends', () => {
    const now = Date.now()
    saveSoundSettings(settings({ mutedUntil: now + 200 }))
    ring('approval', subject)
    expect(played()).toBe(0)
    vi.advanceTimersByTime(500)
    ring('approval', subject)
    expect(played()).toBeGreaterThan(0)
  })

  it('an audible ring still holds back the next one inside the window', () => {
    saveSoundSettings(settings({}))
    ring('turn', subject)
    const first = played()
    expect(first).toBeGreaterThan(0)
    vi.advanceTimersByTime(500)
    ring('approval', subject)
    expect(played()).toBe(first)
    vi.advanceTimersByTime(SMART_SOUND_COALESCE_MS)
    ring('approval', subject)
    expect(played()).toBeGreaterThan(first)
  })
})
