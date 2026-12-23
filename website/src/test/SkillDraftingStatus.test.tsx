/** The drafting line on each surface: shown while a pass runs, gone when that is no longer known. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import NotificationFeed from '../components/notifications/NotificationFeed'
import SkillsTab from '../pages/overview/SkillsTab'

const mockApi = vi.hoisted(() => ({
  skills: vi.fn(),
  skillsPending: vi.fn(),
  skillsAudit: vi.fn(),
  notifications: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

beforeEach(() => {
  mockApi.skills.mockReset().mockResolvedValue([])
  mockApi.skillsAudit.mockReset().mockResolvedValue({ clusters: [] })
  mockApi.notifications.mockReset().mockResolvedValue({ notifications: [] })
  mockApi.skillsPending.mockReset().mockResolvedValue({ pending: [], drafting: true })
})

const surfaces = [
  ['the bell popover', { notices: 1, handoffs: 0 }, <NotificationFeed variant="mac" selectedTs={null} onSelect={() => {}} />],
  ['the notifications page', { notices: 1, handoffs: 1 }, <NotificationFeed variant="panel" selectedTs={null} onSelect={() => {}} />],
  ['the Skills tab', { notices: 0, handoffs: 0 }, <SkillsTab />],
] as const

describe('skill drafting status', () => {
  it.each(surfaces)('%s shows the line while a pass runs and drops it after', async (_name, onFailure, ui) => {
    const { queryClient } = renderWithProviders(ui)
    const reread = () => act(async () => { await queryClient.invalidateQueries({ queryKey: ['skills-pending'] }) })
    const line = () => screen.queryByText('Checking recent sessions for skills to draft…')
    await waitFor(() => expect(line()).toBeInTheDocument())
    mockApi.skillsPending.mockRejectedValue(new Error('gateway gone'))
    await reread()
    await waitFor(() => expect(line()).toBeNull())
    expect({ notices: screen.queryAllByText('gateway gone').length, handoffs: screen.queryAllByText('Ask the agent').length }).toEqual(onFailure)

    mockApi.skillsPending.mockResolvedValue({ pending: [], drafting: true })
    await reread()
    await waitFor(() => expect(line()).toBeInTheDocument())
    mockApi.skillsPending.mockResolvedValue({ pending: [], drafting: false })
    await reread()
    await waitFor(() => expect(line()).toBeNull())
  })
})
