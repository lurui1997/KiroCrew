/** Capture: the bell feed above the Skills tab, both while finished sessions are checked for skills. */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { initI18n } from '../src/i18n/all'
import { store } from '../src/store'
import NotificationFeed from '../src/components/notifications/NotificationFeed'
import SkillsTab from '../src/pages/overview/SkillsTab'
import '../src/index.css'

initI18n('en')
document.documentElement.setAttribute('data-theme', 'kiro-dark')
window.fetch = async input => Response.json(/\/api\/skills$/.test(String(input)) ? [] : { pending: [], drafting: true, clusters: [], notifications: [] })
createRoot(document.getElementById('root')!).render(<Provider store={store}><QueryClientProvider client={new QueryClient()}><MemoryRouter>
  <div data-capture-root style={{ background: 'var(--bg)', padding: 16 }}><NotificationFeed variant="mac" selectedTs={null} onSelect={() => {}} /><SkillsTab /></div>
</MemoryRouter></QueryClientProvider></Provider>)
