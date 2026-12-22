/**
 * Test harness: the inbox list and its detail card as the sheet composes them,
 * without the sheet's overlay: the list owns no open state, the host does, and
 * the card is drawn beside it (or alone with Back when `narrow`).
 */
import { useState } from 'react'
import NotificationInbox, { NotificationInboxCard } from './NotificationInbox'
import type { NotificationInboxData } from './useNotificationInbox'
import type { Notification } from '../../types'

export function InboxWithCard({ inbox, narrow = false, onOpenChat = () => {}, onOpenUrl = () => {} }: {
  inbox: NotificationInboxData
  narrow?: boolean
  onOpenChat?: (slot: string, note?: Notification) => void
  onOpenUrl?: (url: string) => void
}) {
  const [openId, setOpenId] = useState<string | null>(null)
  const item = openId ? inbox.items.find(i => i.id === openId) ?? null : null
  return <div>
    <NotificationInbox inbox={inbox} openId={openId} onOpen={setOpenId} autoOpen={!narrow} onOpenChat={onOpenChat} onOpenUrl={onOpenUrl} />
    {item && <div data-testid="harness-card-slot">
      <NotificationInboxCard item={item} inbox={inbox} onBack={narrow ? () => setOpenId(null) : undefined} onOpenChat={onOpenChat} onOpenUrl={onOpenUrl} />
    </div>}
  </div>
}
