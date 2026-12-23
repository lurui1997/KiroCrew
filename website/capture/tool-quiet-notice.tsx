/** The status line under a running tool row: a recent call shows its elapsed
 *  time, one quiet for over two minutes also says so. Real rows and footer over
 *  a preloaded store, because a hung call cannot be held still in a live session. */
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { initI18n } from '../src/i18n'
import ChatFooter from '../src/pages/chat/ChatFooter'
import ToolCallLine from '../src/pages/chat/ToolCallLine'
import chatReducer from '../src/store/chatSlice'
import dashboardReducer from '../src/store/dashboardSlice'
import instancesReducer from '../src/store/instancesSlice'
import notificationsReducer from '../src/store/notificationsSlice'
import type { RootState } from '../src/store'
import type { ChatMessage } from '../src/types'
import '../src/index.css'

document.documentElement.setAttribute('data-theme', 'kiro-dark')
const CALLS = [
  { id: 'tc_recent', tool: '@acme/search_tickets', agoMs: 24_000 },
  { id: 'tc_hung', tool: '@acme/export_report', agoMs: 185_000 },
]
const messages: ChatMessage[] = CALLS.map(c => ({ role: 'tool', content: `Tool: ${c.tool}`, cls: '', meta: { tool_call_id: c.id } }))

const store = configureStore({
  reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer, instances: instancesReducer },
  preloadedState: {
    chat: {
      messages,
      toolLog: CALLS.map(c => ({ type: 'tool', text: c.tool, tool_call_id: c.id, ts: Date.now() - c.agoMs })),
      slotRunning: true,
      activeSlot: 'cap',
    },
    dashboard: { slots: [{ key: 'cap', running: true }] },
  } as unknown as Partial<RootState>,
})

initI18n('en')
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <Provider store={store}>
      <MemoryRouter>
        <div className="bg-bg text-text py-4" style={{ maxWidth: 900 }}>
          {messages.map((m, i) => (
            <div key={i} className="px-4 py-1"><ToolCallLine message={m} /></div>
          ))}
          <ChatFooter running stopping={false} state="tool_running" lastRole="tool" />
        </div>
      </MemoryRouter>
    </Provider>
  </QueryClientProvider>,
)
