import { DECISIONS_LANE_LLM } from './decisionsPreview'

interface LaneNoteProps {
  readonly lane: string | null
  readonly note: string
}

/** The disclosure shown wherever the small-model lane can send decision text. */
export function LaneNote({ lane, note }: LaneNoteProps) {
  if (lane !== DECISIONS_LANE_LLM) return null
  return <p className="text-[12px] text-muted m-0">{note}</p>
}
