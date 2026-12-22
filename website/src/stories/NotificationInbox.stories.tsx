import { useEffect, useState } from 'react'
import type { Meta, StoryObj } from '@storybook/react-vite'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer, { sseSlots } from '../store/dashboardSlice'
import { markGatewayConnected } from '../hooks/useWebSocket'
import chatReducer from '../store/chatSlice'
import notificationsReducer, { addNotification } from '../store/notificationsSlice'
import instancesReducer from '../store/instancesSlice'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { NotificationsBellButton } from '../shell/topbar/shellHeader'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import type { ChatSlot } from '../types'

/**
 * The bell's inbox (Smart notification), the REAL component fed by the
 * real hook: the Command Center's two decision reads are seeded into the query
 * cache and the slot list and one waiting note into the store, so every row is
 * built by the product's own model. Mounted in the REAL bell and sheet over a
 * dashboard-like page: the list of what waits and the detail card beside it (or
 * over the whole sheet on a phone).
 */
const minutesAgo = (m: number) => Date.now() - m * 60_000
const secondsAgo = (m: number) => minutesAgo(m) / 1000
const OPTIONS_TS = new Date(minutesAgo(14)).toISOString()

const SLOTS: ChatSlot[] = [
  { key: 's1', title: 'Runtime Fabric integration', messages: 12, running: false },
  { key: 's2', title: 'Notification design', messages: 8, running: false, needs_input: true },
  { key: 's3', title: 'PR #55140 fix', messages: 20, running: false, has_options: true,
    last_message: 'test_probe_work_ledger timed out on Windows. Rerun it once, or change the assertion?',
    options: ['Rerun once', 'Change the assertion', 'Leave it'], options_ts: OPTIONS_TS },
  { key: 'member-scout', title: 'Scout', messages: 3, running: false, mode: 'member', agent: 'Scout' },
  { key: 'w1', title: 'EC2 load test', messages: 5, running: false, created_by: 'member-scout', mate_root: 'member-scout',
    pending_approval: true, last_activity_ts: new Date(minutesAgo(31)).toISOString(),
    pending_approval_info: { origin: 'native', request_id: 'r1', request_mid: 'm1', tool: 'shell', tool_kind: 'execute',
      tool_input: 'aws ec2 describe-instances --filters Name=tag:Purpose,Values=load-test', tool_purpose: 'List the load-test hosts and their state, read only.' } },
]

/** What `GET /api/notifications/inbox` adds to the live list: each item's chat context. */
const tx = (text: string) => ({ text, truncated: false })
const SERVER_ITEMS = [
  { id: 'approval:a1:i1', slot: 's1', context: { request: tx('Merge round 31 and run the guard files, then push.'), last_reply: tx('Round 31 is merged and all six guard files pass. Pushing to feat/runtime-fabric next.') } },
  { id: 'native:w1:r1:m1', slot: 'w1', context: { request: tx('Check the load-test hosts before tonight’s run.'), last_reply: tx('I need the instance list to see which hosts are still up.') } },
  { id: 'options:s3:' + OPTIONS_TS, slot: 's3', context: { request: tx('Get CI green on PR #55140.') }, brief: {
    reply: tx([
      'CI is red on one test: `test_probe_work_ledger` timed out on **Windows**. Linux and macOS pass.',
      'The test waits on the wall clock for a ledger write, and the Windows runner was slow. **I recommend changing the assertion**: it then checks the write itself, so it cannot time out again.',
      '- **Rerun once**: likely green now, but the same timeout can come back on a slow runner.',
      '- **Change the assertion**: one small commit; CI runs again and the test stops depending on speed.',
      '- **Leave it**: the PR stays red and cannot merge.',
      '[OPTIONS: Rerun once | Change the assertion | Leave it]',
    ].join('\n\n')) } },
]

/** The story's only server: the inbox read the hook takes the briefs from. */
function stubInboxRead(seeded: boolean, original: typeof window.fetch) {
  window.fetch = (input, init) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    if (url.includes('/api/notifications/inbox')) {
      return Promise.resolve(new Response(JSON.stringify({ enabled: true, items: seeded ? SERVER_ITEMS : [] }), { headers: { 'Content-Type': 'application/json' } }))
    }
    return original.call(window, input, init)
  }
}

/**
 * Before each story: its server and Smart notification on (the value the bell
 * keeps). Both are put back after it, so no later story in the same browser
 * inherits a wrapped `fetch` or the setting (`inboxSeeded` is the story's own
 * parameter: whether the inbox read lists the seeded items).
 */
function storyEnvironment({ parameters }: { parameters: { inboxSeeded?: boolean } }): () => void {
  const original = window.fetch
  const kept = localStorage.getItem(SMART_NOTIFICATION_CACHE_KEY)
  stubInboxRead(parameters.inboxSeeded === true, original)
  localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
  return () => {
    window.fetch = original
    if (kept === null) localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
    else localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, kept)
  }
}

function makeEnv(seeded: boolean, one = false) {
  const store = configureStore({ reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer } })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  markGatewayConnected(store.dispatch)
  store.dispatch(sseSlots(seeded ? SLOTS : []))
  qc.setQueryData(['global-approvals'], seeded ? [{
    id: 'a1', instance: 'i1', slot: 's1', source: 'chat', tool: 'shell', ts: secondsAgo(2),
    tool_input: [
      'git fetch origin main && git rebase origin/main',
      'python3 scripts/check_black_formatting.py && python3 scripts/check_file_line_cap.py',
      'cd website && npx tsc -p tsconfig.app.json && npm run lint',
      'git push --force-with-lease origin HEAD:refs/heads/feat/runtime-fabric-round-31-guard-files-and-the-very-long-branch-name',
    ].join(' \\\n  && '),
    tool_purpose: 'Round 31 is merged and all six guard files pass. CI reruns after the push.',
  }] : [])
  qc.setQueryData(['command-center', 'questions'], Object.assign(seeded ? [{
    slot: 's2', ask_id: 'q1', ts: secondsAgo(6),
    brief: {
      background: 'The release branch is cut, and two fixes landed after the cut.',
      why_you: 'Only you can decide whether a late fix ships in this release.',
    },
    questions: [{ question: 'Ship the two late fixes in this release?', header: 'Late fixes',
      recommended: 'Ship both', recommended_reason: 'Both fixes are small and already tested.',
      options: [
        { label: 'Ship both', description: 'Cherry-pick both fixes', consequence: 'The release moves one day later.' },
        { label: 'Hold them', description: 'They go in the next release', consequence: 'Users keep the bug for two more weeks.' },
      ] }],
  }] : [], { resolved: {} }))
  // Smart notification is on: the setting the bell reads (the value it keeps is
  // set by `storyEnvironment`).
  qc.setQueryData(['kirocrewConfig'], { dashboard: { smart_notification: true } })
  qc.setQueryData([...MEMBERS_ROSTER_QUERY_KEY], [{ name: 'Scout', slug: 'scout', slot_key: 'member-scout', running: false }])
  if (seeded || one) {
    store.dispatch(addNotification({
      kind: 'agent', channel: 'system.turn', title: 'A chat stopped', inbox: 'waiting', slot: 's1',
      body: 'The chat stalled and could not recover. Open the chat to start a new one.', ts: String(secondsAgo(22)),
    }))
  }
  return { store, qc }
}

/** The dashboard's top bar with the REAL bell, opened on mount, over a page: the
 *  sheet draws its list of what waits and the detail card in the detail panel's
 *  slot, as the shell does. */
/** A page as busy as Settings > Notifications: headings, high-contrast text and a
 *  column of toggles over the whole viewport, so anything that reads through the
 *  sheet shows. Not part of the product: a backdrop for judging the sheet. */
function BusyPage() {
  const rows = Array.from({ length: 22 }, (_, i) => i)
  return <div className="flex-1 overflow-hidden p-6 grid grid-cols-[repeat(4,minmax(0,1fr))] gap-6" aria-hidden="true">
    {[0, 1, 2, 3].map(col => <div key={col} className="space-y-3">
      <h2 className="m-0 text-[22px] font-bold text-text-strong">Customize section {col + 1}</h2>
      {rows.map(i => <div key={i} className="flex items-center justify-between gap-3 border-b border-border pb-2">
        <span className="text-[14px] font-semibold text-text-strong">Readable setting {col + 1}.{i + 1}</span>
        <span className={`w-9 h-5 rounded-full shrink-0 ${i % 2 ? 'bg-accent' : 'bg-border'}`} />
      </div>)}
    </div>)}
  </div>
}

function DashboardFrame({ seeded, one = false, busy = false }: { seeded: boolean; one?: boolean; busy?: boolean }) {
  const [env] = useState(() => makeEnv(seeded, one))
  useEffect(() => {
    const open = () => document.querySelector<HTMLButtonElement>('[data-testid="notifications-bell-host"] button')?.click()
    const t = window.setTimeout(open, 300)
    return () => window.clearTimeout(t)
  }, [])
  return (
    <QueryClientProvider client={env.qc}>
      <Provider store={env.store}>
        <MemoryRouter initialEntries={['/settings/general']}>
          <LocalOverlayRoot hidden={false}>
            <div data-shot style={{ height: '100vh', display: 'flex', flexDirection: 'column' }} className="bg-bg">
              <div className="h-12 shrink-0 flex items-center justify-end gap-2 px-3 border-b border-border">
                <NotificationsBellButton dndBadge={false} />
              </div>
              {busy ? <BusyPage /> : <div className="flex-1 p-8 text-muted text-[13px]">
                <div className="max-w-xl space-y-3" aria-hidden="true">
                  <div className="h-6 w-48 rounded bg-bg-hover" />
                  <div className="h-24 rounded-lg bg-bg-hover" />
                  <div className="h-24 rounded-lg bg-bg-hover" />
                </div>
              </div>}
            </div>
          </LocalOverlayRoot>
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>
  )
}

const meta = {
  title: 'Notifications/NotificationInbox',
  parameters: { layout: 'fullscreen' },
  beforeEach: storyEnvironment,
} satisfies Meta

export default meta
type Story = StoryObj<typeof meta>

/** A coordinator approval, a question card, an `[OPTIONS:]` follow-up, a Bot session's approval and a waiting note. */
export const Waiting: Story = { parameters: { inboxSeeded: true }, render: () => <DashboardFrame seeded /> }

/** Nothing waits on the person. */
export const Empty: Story = { render: () => <DashboardFrame seeded={false} /> }

/** Over a busy page: one waiting item. */
export const BusyOne: Story = { render: () => <DashboardFrame seeded={false} one busy /> }

/** Over a busy page: five waiting items. */
export const BusyFive: Story = { parameters: { inboxSeeded: true }, render: () => <DashboardFrame seeded busy /> }

/** Over a busy page: nothing waits. */
export const BusyEmpty: Story = { render: () => <DashboardFrame seeded={false} busy /> }
