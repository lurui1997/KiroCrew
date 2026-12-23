/** The live cards in a crewmate's chat (Members page, member-mode slots).
 *
 *  A crewmate's chat draws no tool rows (`filterCrewmateChat`), so the turn
 *  grouping never sees the `browser` or Computer Use call that `TurnBlock`
 *  anchors its card on. This keeps each such call as ONE row per turn and kind,
 *  under its own role, and draws it as the same card the chat page mounts: the
 *  `BrowserLiveCard` (the stream, the step bar, replay, takeover and the sign-in
 *  sheet) and the `ComputerUseLiveCard` (the window it drives). A card is the
 *  person's own view of the work and the place they answer its asks, so it is
 *  not machinery. An MCP App is the same: every call that made one keeps a row
 *  that draws the app alone, without the tool pill. */
import BrowserLiveCard, { browserLiveAnchor, isBrowserToolMessage } from '../../pages/chat/BrowserLiveCard'
import ComputerUseLiveCard, { isComputerUseToolMessage } from '../../pages/chat/ComputerUseLiveCard'
import { CREWMATE_MCP_APP_ROLE, isTurnEnd, opensRunTurn } from '../../pages/chat/groupDisplayItems'
import McpAppSlot from '../../pages/chat/McpAppSlot'
import type { MessageRenderer } from '../../app-sdk/messageRenderers'
import { useAppSelector } from '../../store'
import { mcpAppKey } from '../../store/chatSlice'
import type { ChatMessage } from '../../types'
import { perMessage } from '../../utils/perMessage'
import { filterCrewmateChat, isCrewmateChatRow } from './crewmateBubbles'

/** The role a turn's first `browser` call is drawn under in a crewmate's chat. */
export const CREWMATE_BROWSER_ROLE = 'crewmate_browser_live'
/** The role a turn's first Computer Use call is drawn under in a crewmate's chat. */
export const CREWMATE_COMPUTER_USE_ROLE = 'crewmate_computer_use_live'

const CARD_KINDS: { role: string; isCall: (m: ChatMessage) => boolean }[] = [
  { role: CREWMATE_BROWSER_ROLE, isCall: isBrowserToolMessage },
  { role: CREWMATE_COMPUTER_USE_ROLE, isCall: isComputerUseToolMessage },
]

/** The row that speaks for a call's MCP App: the backend flags every row of the
 *  call and marks one of them as its lead. */
const isMcpAppLead = (m: ChatMessage): boolean =>
  m.role === 'tool' && m.meta?.mcp_app === true && m.meta?.mcp_app_lead === true

/** One object per message, so the row keeps its key, and the app its iframe,
 *  each time the filter runs. */
const asMcpAppRow = perMessage(m => ({ ...m, role: CREWMATE_MCP_APP_ROLE }))

/** `filterCrewmateChat`, plus each turn's first call of each kind as a card row
 *  and each call that made an MCP App as an app row.
 *  Read over the unfiltered rows, so a patrol wake (a nudge or inject row the
 *  chat hides) still ends the turn before it: a card a later turn follows
 *  carries `cardTurnOver`, the "turn complete" `TurnBlock` reads from its turn. */
export function filterCrewmateChatWithLiveCards(messages: ChatMessage[]): ChatMessage[] {
  if (!messages.some(m => isMcpAppLead(m) || CARD_KINDS.some(k => k.isCall(m)))) return filterCrewmateChat(messages)
  const out: ChatMessage[] = []
  // Where this turn's card row of each kind sits in `out`; -1 until it makes that call.
  const cards = CARD_KINDS.map(() => -1)
  const endTurn = () => {
    cards.forEach((at, i) => {
      if (at >= 0) out[at] = { ...out[at], meta: { ...out[at].meta, cardTurnOver: true } }
      cards[i] = -1
    })
  }
  for (const m of messages) {
    if (opensRunTurn(m)) endTurn()
    // A call that made an app is never a card's call, whatever its tool is named.
    const kind = m.meta?.mcp_app === true ? -1 : CARD_KINDS.findIndex(k => k.isCall(m))
    if (kind >= 0) {
      if (cards[kind] < 0) {
        cards[kind] = out.length
        out.push({ ...m, role: CARD_KINDS[kind].role })
      }
    } else if (isMcpAppLead(m)) {
      out.push(asMcpAppRow(m))
    } else if (isCrewmateChatRow(m)) {
      out.push(m)
    }
    // shortcut: a turn that ends with no reply carries no stats, so a parked
    // turn after it joins its card; a dispatch marker on the row would fix it.
    if (isTurnEnd(m)) endTurn()
  }
  return out
}

/** Where the host draws an MCP App: in the row, or in its side panel's own tab. */
export interface CrewmateAppHost {
  appInPanel?: boolean
  onOpenApp?: (toolCallId: string) => void
}

function CrewmateMcpApp({ message, sessionKey, ...host }: CrewmateAppHost & { message: ChatMessage; sessionKey: string }) {
  const toolCallId = message.meta?.tool_call_id as string | undefined
  const payload = useAppSelector(s => (toolCallId ? s.chat.mcpApps?.[mcpAppKey(sessionKey, toolCallId)] : undefined))
  return <McpAppSlot payload={payload} notice server={(message.meta?.mcp_server as string | undefined) || ''} toolCallId={toolCallId} {...host} />
}

/** Draws the card rows and the app rows. A card is the turn's live card while
 *  the slot runs and no later turn has started. */
export function crewmateLiveCardRenderers(sessionKey: string, appHost: CrewmateAppHost = {}): MessageRenderer[] {
  return [
    {
      id: CREWMATE_MCP_APP_ROLE,
      roles: [CREWMATE_MCP_APP_ROLE],
      render: (m, ctx) => ctx.row(<CrewmateMcpApp message={m} sessionKey={sessionKey} {...appHost} />),
    },
    {
      id: CREWMATE_BROWSER_ROLE,
      roles: [CREWMATE_BROWSER_ROLE],
      render: (m, ctx) => {
        const anchor = browserLiveAnchor(m)
        const running = ctx.running && !m.meta?.cardTurnOver
        return ctx.row(<BrowserLiveCard sessionKey={sessionKey} anchorKey={anchor.key} anchorTs={anchor.ts} running={running} />)
      },
    },
    {
      id: CREWMATE_COMPUTER_USE_ROLE,
      roles: [CREWMATE_COMPUTER_USE_ROLE],
      render: (m, ctx) => {
        const anchor = browserLiveAnchor(m)
        const running = ctx.running && !m.meta?.cardTurnOver
        return ctx.row(<ComputerUseLiveCard sessionKey={sessionKey} anchorKey={anchor.key} anchorTs={anchor.ts} running={running} />)
      },
    },
  ]
}
