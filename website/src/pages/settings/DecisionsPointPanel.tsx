import InfoTip from '../../components/InfoTip'
import { SettingsToggle, SettingsSelect } from '../../components/settings'
import {
  DECISIONS_MODEL_POINT,
  DECISIONS_MODEL_ROUTE_JUDGE_PROVIDERS,
  DECISIONS_MODEL_ROUTE_PATH,
  DECISIONS_MODEL_ROUTE_TIERS,
  DECISIONS_NUDGE_WAKE_POINT,
  DECISIONS_NUDGE_WAKE_PROVIDERS,
  POINT_NEEDS_SCOPE,
  type DecisionPointRow,
} from './decisionsPreview'
import { i18nT } from '../../i18n/t'
import { LaneNote } from './DecisionsLaneNote'

/**
 * One decision point's own settings — the DETAIL half of the Decisions card.
 *
 * Split into its own module so the CARD can be mounted synchronously while this is
 * loaded on demand. Both halves of that matter and they pull in opposite directions:
 *
 *  - the card is synchronous, so a settings search deep link to
 *    `developer.decisions` finds its row as soon as the tab opens rather than
 *    once a chunk arrives.
 *  - this panel need not be, because nothing it draws is in the settings registry:
 *    every control here takes its label from a map keyed by the SERVER's id (the
 *    scope, the tier), which is what lets a gateway ship another point with no edit
 *    on this side — and is exactly why the extractor cannot index them.
 *
 * So the registry-indexed controls stay eager and the rest rides a boundary. There is
 * no state of its own here: the panel is a pure function of the row and the view, and
 * the card remounts it per point (`key={shown}`) so one point's draft or open
 * disclosure cannot decide the next one's.
 */
export interface DecisionsPointPanelProps {
  /** The point this panel is for, as the gateway projected it. */
  row: DecisionPointRow
  /** Its plain-words name, from the card's label map. */
  name: string
  /** One line of what it decides. */
  what: string
  /** Label, description and tip for the scope it needs, keyed by the keystone's spelling. */
  scopeLabel: string | undefined
  scopeDescription: string | undefined
  scopeHint?: string
  /** Whether THIS point's scope is recorded. Never another point's. */
  scopeGranted: boolean
  /** Whether a scope control may be offered at all: consent stands for the address. */
  scopeOffered: boolean
  scopeDisabled: boolean
  onScopeChange: (value: boolean) => void
  /** `browser.step`'s second scope: screenshots of the agent's tab, on with the consent until turned off. */
  browserImages: boolean
  onBrowserImagesChange: (value: boolean) => void
  /**
   * `model.route`'s request scope, `tool_args`: a sub-agent start's task is a
   * tool-call argument, so routing one needs its own yes. A chat turn needs none,
   * which is why it is not the point's `needs_scope`. Labelled from the card's scope
   * maps, so the settings registry keeps indexing it through `settingsManual`.
   */
  toolArgsLabel: string
  toolArgsDescription: string
  toolArgs: boolean
  onToolArgsChange: (value: boolean) => void
  /**
   * Whether `decisions.model_route_derive` is on (a literal `true` in config). With
   * it off no sub-agent start is routed, so the `tool_args` switch would gate nothing
   * and is not drawn.
   */
  modelRouteDerive: boolean
  /** `model.route`'s tier map, the advertised models, and the labels for both. */
  modelRoute: Record<string, string>
  modelNames: string[]
  tierLabel: Record<string, string>
  inheritLabel: string
  tiersDisabled: boolean
  onTierChange: (tier: string, value: string) => void
  /** The judge point's provider and model, its option labels, and its writers. */
  judgeProvider: string
  judgeModel: string
  /**
   * INHERIT as the judge's picker must say it. Separate from `inheritLabel` above
   * because the two mean different models: a tier's empty value keeps the model the
   * SESSION would have used, while the judge's resolves the judge agent's own.
   */
  judgeInheritLabel: string
  judgeModelOptions: string[]
  providerLabel: Record<string, string>
  judgeDisabled: boolean
  onJudgeProviderChange: (value: string) => void
  onJudgeModelChange: (value: string) => void
  /**
   * The routing judge's provider (`decisions.model_route_judge.provider`) and its
   * writer. The LLM lane always inherits the background role's model.
   */
  routeJudgeProvider: string
  /** Option labels for the routing judge's provider picker, keyed as the wake judge's. */
  routeProviderLabel: Record<string, string>
  onRouteJudgeProviderChange: (value: string) => void
  /** A sentence per `config.json` path this card points at instead of controlling. */
}

/** Option labels for a provider picker, keyed as the config spells each word. */
function providerOptionLabels(
  labels: Record<string, string>,
  providers: readonly string[],
): string[] {
  return providers.map(p => labels[p] ?? p)
}

export function DecisionsPointPanel({
  row,
  name,
  what,
  scopeLabel,
  scopeDescription,
  scopeHint,
  scopeGranted,
  scopeOffered,
  scopeDisabled,
  onScopeChange,
  browserImages,
  onBrowserImagesChange,
  toolArgsLabel,
  toolArgsDescription,
  toolArgs,
  onToolArgsChange,
  modelRouteDerive,
  modelRoute,
  modelNames,
  tierLabel,
  inheritLabel,
  tiersDisabled,
  onTierChange,
  judgeProvider,
  judgeModel,
  judgeInheritLabel,
  judgeModelOptions,
  providerLabel,
  judgeDisabled,
  onJudgeProviderChange,
  onJudgeModelChange,
  routeJudgeProvider,
  routeProviderLabel,
  onRouteJudgeProviderChange,
}: DecisionsPointPanelProps) {
  return (
    <>
      <div className="flex items-baseline justify-between gap-3 text-[13px]">
        {/* `title` as well as the text: the list track caps at 20rem and the longest
            point name is cut off there, so the full name has to be reachable on hover
            and to assistive tech from the heading too — a reader who cannot finish
            reading the name of the widest consent cannot decide about it. */}
        <span className="font-semibold text-text-strong" title={name}>
          {name}
        </span>
        {/* The identifier stays untranslated: it is the string a reader greps the
            decision log for, so the tip names it with the prefix that says so. In a
            tip rather than the heading, where the token reads as a second name. */}
        <InfoTip
          text={`${i18nT('pages.developer.featurePreviewsTab.decisions_point_logged_as')} ${row.id}`}
        />
      </div>
      <p className="text-[12px] text-text m-0">{what}</p>
      {/* Which control the overview's "needs your OK" chip meant. The chip is on the
          row and the switch is one level down, so without this line a reader is left to
          guess that opening the row was the way to give it — and that guess is the
          whole repair path for every point carrying a scope. */}
      {row.needsScope && scopeOffered && row.status === POINT_NEEDS_SCOPE && (
        <p className="text-[12px] text-text m-0">
          {i18nT('pages.developer.featurePreviewsTab.decisions_scope_is_the_ok')}
        </p>
      )}
      {/* The point's own egress SCOPE, where it has one. Drawn only while consent
          stands: with nothing being sent at all, a second egress control would describe
          a state that cannot happen, and the write would be refused anyway. */}
      {row.needsScope && scopeOffered && (
        <SettingsToggle
          label={scopeLabel ?? row.needsScope}
          description={scopeDescription}
          hint={scopeHint}
          checked={scopeGranted}
          onChange={onScopeChange}
          disabled={scopeDisabled}
        />
      )}
      {/* `browser.step` carries a second, narrower egress switch of its own: images
          cannot be scrubbed the way the outline is, so screenshots need their own yes.
          Drawn on the terms the first switch is (consent stands, outlines on). */}
      {row.id === 'browser.step' && scopeOffered && scopeGranted && (
        <SettingsToggle
          label={i18nT('pages.developer.featurePreviewsTab.decisions_browser_images')}
          description={i18nT('pages.developer.featurePreviewsTab.decisions_browser_images_desc_summary')} hint={i18nT('pages.developer.featurePreviewsTab.decisions_browser_images_desc')}
          checked={browserImages}
          onChange={onBrowserImagesChange}
          disabled={scopeDisabled}
        />
      )}
      {/* Drawn on the terms the point's own scope switch is (consent stands for the
          address in force, or the write would be refused), and only while
          `decisions.model_route_derive` is on: that is what routes a sub-agent start
          at all, so with it off this yes would gate nothing. */}
      {row.id === 'model.route' && scopeOffered && modelRouteDerive && (
        <SettingsToggle
          /* no-config-key: a keystone scope, written through PUT /api/decisions/consent */
          label={toolArgsLabel}
          description={toolArgsDescription}
          checked={toolArgs}
          onChange={onToolArgsChange}
          disabled={scopeDisabled}
        />
      )}
      {/* `model.route` answers a TIER, and the tier-to-model map is what turns that
          answer into a model. Three pickers fed by the same advertised-model list every
          other picker reads, so an id that cannot run cannot be chosen — and INHERIT is
          the default, because a model id written into a build fails on the first prompt
          for every account not entitled to it. */}
      {row.id === DECISIONS_MODEL_POINT &&
        DECISIONS_MODEL_ROUTE_TIERS.map(tier => {
          const server = modelRoute[tier] ?? ''
          // A pinned model the backend does not advertise must stay selectable, or a
          // reader could not switch back to it.
          const opts = ['', ...modelNames.filter(m => m !== 'auto')]
          if (server && !opts.includes(server)) opts.splice(1, 0, server)
          return (
            <SettingsSelect
              key={tier}
              label={tierLabel[tier] ?? tier}
              configKey={`${DECISIONS_MODEL_ROUTE_PATH}.${tier}`}
              value={server}
              options={opts}
              // One array for both props: SettingsSelect pairs a label to a value by
              // INDEX, so they must read the same list.
              optionLabels={opts.map(m => (m === '' ? inheritLabel : m))}
              onChange={v => onTierChange(tier, v)}
              disabled={tiersDisabled}
            />
          )
        })}
      {/* Which oracle puts a turn in its tier, under the three pickers that say what
          each tier runs on. The judge only picks a tier, and the tier map above is
          the only thing a turn can be routed TO. The small-model lane always
          inherits the background role's model. */}
      {row.id === DECISIONS_MODEL_POINT && (
        <>
          <LaneNote
            lane={row.lane}
            note={i18nT('pages.developer.featurePreviewsTab.decisions_route_judge_lane_note')}
          />
          <SettingsSelect
            label={i18nT('pages.developer.featurePreviewsTab.decisions_route_judge_provider')}
            hint={i18nT(
              'pages.developer.featurePreviewsTab.decisions_route_judge_provider_desc',
            )}
            // A literal: the settings registry reads only literal props.
            configKey="decisions.model_route_judge.provider"
            // A stored `auto` is the decision model here, so it shows as that option.
            value={routeJudgeProvider === 'llm' ? 'llm' : 'jev'}
            options={[...DECISIONS_MODEL_ROUTE_JUDGE_PROVIDERS]}
            optionLabels={providerOptionLabels(
              routeProviderLabel,
              DECISIONS_MODEL_ROUTE_JUDGE_PROVIDERS,
            )}
            onChange={onRouteJudgeProviderChange}
            disabled={judgeDisabled}
          />
        </>
      )}
      {/* The wake judge's own two settings, drawn on the same terms as the routing
          judge's and NOT gated on consent: the `llm` lane sends to the model provider
          this machine already uses, so an owner with no Jev key has to be able to
          reach these while the consent switch is off. */}
      {row.id === DECISIONS_NUDGE_WAKE_POINT && (
        <>
          <LaneNote
            lane={row.lane}
            note={i18nT('pages.developer.featurePreviewsTab.decisions_judge_lane_note')}
          />
          <SettingsSelect
            label={i18nT('pages.developer.featurePreviewsTab.decisions_judge_provider')}
            hint={i18nT(
              'pages.developer.featurePreviewsTab.decisions_judge_provider_desc',
            )}
            // A literal: the settings registry reads only literal props.
            configKey="decisions.nudge_wake.provider"
            value={judgeProvider}
            options={[...DECISIONS_NUDGE_WAKE_PROVIDERS]}
            optionLabels={providerOptionLabels(providerLabel, DECISIONS_NUDGE_WAKE_PROVIDERS)}
            onChange={onJudgeProviderChange}
            disabled={judgeDisabled}
          />
          <SettingsSelect
            label={i18nT('pages.developer.featurePreviewsTab.decisions_judge_model')}
            hint={i18nT('pages.developer.featurePreviewsTab.decisions_judge_model_desc')}
            // A literal: the settings registry reads only literal props.
            configKey="decisions.nudge_wake.llm_model"
            value={judgeModel}
            options={judgeModelOptions}
            optionLabels={judgeModelOptions.map(m => (m === '' ? judgeInheritLabel : m))}
            onChange={onJudgeModelChange}
            disabled={judgeDisabled}
          />
        </>
      )}
      {/* The one setting this card does NOT offer a control for, on the one point that
          has one. A reader must not have to assume the card is the whole story, and the
          sentence names the `config.json` path they would grep for.

          A literal on this point rather than a per-row registry: one entry threaded
          through the payload, the reader and a props map to print one line is machinery
          the single case does not pay for. A second point needing one is when a map
          earns its place. */}
      {row.id === 'skills.select' && (
        <p className="text-[12px] text-muted m-0">
          {i18nT('pages.developer.featurePreviewsTab.decisions_pointer_skills_max_triggered')}
        </p>
      )}
    </>
  )
}
