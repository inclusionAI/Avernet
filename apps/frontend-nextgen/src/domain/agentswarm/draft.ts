/**
 * The draft configuration a user builds before submitting an Agent Compute run.
 *
 * Kept separate from the wire DTO because a draft has fields the gateway must
 * never receive (it applies `extra="forbid"`), and because validation has to run
 * before a request exists.
 */
import type { AgentKind, AgentSpecDTO, RunOptionsDTO, SubmitRunDTO } from '@/services/agentswarm/types';
import { normalizeManifest, summarizeIssues, validateManifest } from './manifest';
import { normalizeOptions, validateOptions } from './options';
import { normalizeModelId } from './models';

export interface AgentDraft {
  /** Stable client-side key for list rendering; never sent. */
  key: string;
  name: string;
  role: string;
  kind: AgentKind;
  model?: string | null;
  instructions?: string;
  /** Full manifest YAML for a bot-kind agent, provisioned verbatim. */
  config_manifest?: string;
}

export interface ComputeDraft {
  goal: string;
  /**
   * The roster, always submitted as `agent_refs`.
   *
   * A blank agent the user writes in the form is indistinguishable on the wire
   * from a stored one: it is saved to the definition library at submit and then
   * referenced like any other. That keeps one submit path and means a run's
   * agents are always auditable, versioned definitions rather than inline text
   * that exists only inside the run.
   */
  refs: AgentRefDraft[];
  /** Run-level, because the gateway carries the identity once per run. */
  identityBotId?: string | null;
  options?: RunOptionsDTO | null;
}

/**
 * Where a roster entry came from. Kept on the draft so the list can say so —
 * a user who just wrote an agent should see that it will be saved, not have it
 * look identical to one picked from the library.
 */
export type AgentRefOrigin = 'library' | 'new' | 'bot' | 'expert';

/** One roster entry: a stored definition (or one about to be stored) plus its alias. */
export interface AgentRefDraft {
  /** Stable client-side key for list rendering; never sent. */
  key: string;
  origin: AgentRefOrigin;
  /** Empty for a `new` entry until it is persisted at submit. */
  definitionId: string;
  /** The editable body of a `new` entry; ignored for a library entry. */
  body: AgentDraft;
  /** Sent as `alias`; blank means "use the definition's own name". */
  alias: string;
  /**
   * For a `bot` entry: the Bot this agent is described by. The gateway exports
   * that Bot at submit, so this is an addressing field, not a document — the
   * roster never holds the exported YAML.
   */
  sourceBotId?: string;
  /** For a `bot` entry: the Bot's owner. A bot_id is not unique on its own. */
  sourceBotOwnerId?: string;
  /**
   * For a `bot` entry: the export taken at SELECTION time, in the picker. The
   * submit re-exports on the backend, so this is a preview the roster renders —
   * carrying it means the YAML panel needs no fetch of its own.
   */
  sourceDocument?: string;
  sourceDocumentWarnings?: string[];
  /**
   * For a `bot` entry: the Bot whose identity this agent runs under, when the
   * operator pointed it somewhere other than its own source Bot. Blank means
   * "use the source Bot", which is the gateway's default for a bot reference —
   * sending the source Bot explicitly would be the same thing said longer.
   */
  identityBotId?: string;
  /**
   * For an `expert` entry: the catalogue id this agent is described by. The
   * gateway exports that expert at submit, so this is an addressing field, not
   * a document — and unlike a Bot there is no owner to pair with it, because
   * the expert catalogue is scoped by tenant rather than by person.
   */
  sourceExpertId?: string;
}

export interface DraftIssue {
  /** `submit` carries a gateway refusal, which belongs to no single field. */
  field: 'goal' | 'agents' | 'manifest' | 'identity' | 'options' | 'submit';
  message: string;
}

export const IDENTITY_REQUIRED_MESSAGE = '请选择执行权限 Bot：包含 Bot 类型 Agent 的运行必须指定执行权限 Bot';

/**
 * The UI only creates `bot` agents — `llm` is a test-only kind with no entry
 * point. The predicate stays kind-aware rather than assuming bot, because the
 * gateway genuinely exempts an llm-only run and a draft can still carry one.
 */
export function hasBotAgent(agents: readonly { kind?: string | null }[]): boolean {
  return agents.some((agent) => agent.kind === 'bot');
}

/**
 * The name this entry spawns under: its alias, or — for a library entry the
 * user did not rename — the definition's own name. A `new` entry always has a
 * real name because it is saved from `body.name`.
 */
export function spawnName(ref: AgentRefDraft): string {
  return (ref.alias.trim() || ref.body.name.trim()).trim();
}

/**
 * Mirrors the service's rule: only a run that provisions Bots needs a source;
 * an `llm` agent runs in-process and holds no passport.
 *
 * A manifest is optional, but a manifest that is present must at least parse and
 * carry the five categories — the platform's preflight stays authoritative for the
 * rest, so this refuses obvious breakage without second-guessing the grammar.
 */
export function validateDraft(draft: ComputeDraft): DraftIssue[] {
  const issues: DraftIssue[] = [];
  if (!draft.goal.trim()) issues.push({ field: 'goal', message: '请填写工作目标' });

  // Every roster entry becomes a definition ref, so the rules are the ref
  // rules: a non-empty roster and distinct spawn names. A `new` entry also has
  // to be complete enough to save as a definition.
  if (!draft.refs.length) {
    issues.push({ field: 'agents', message: '请至少定义一个执行 Agent' });
  }
  const newEntries = draft.refs.filter((ref) => ref.origin === 'new');
  if (newEntries.some((ref) => !ref.body.name.trim())) {
    issues.push({ field: 'agents', message: '每个 Agent 都需要名称' });
  }
  if (newEntries.some((ref) => !ref.body.role.trim())) {
    issues.push({ field: 'agents', message: '每个 Agent 都需要角色说明' });
  }
  for (const ref of newEntries) {
    const validation = validateManifest(ref.body.config_manifest ?? '');
    if (!validation.ok) {
      issues.push({
        // Its own field: this message belongs on the manifest editor, and
        // filing it under 'agents' made the roster alert print it as well.
        field: 'manifest',
        message: `${ref.body.name.trim() || '未命名 Agent'} 的配置清单无法提交：${summarizeIssues(validation.issues)}`,
      });
      break;
    }
  }

  // A bot-sourced roster carries addressing, not a document: an entry with no
  // Bot chosen cannot be submitted, and a mixed roster is refused by the
  // gateway — so it is refused here, where the message can say why.
  const botEntries = draft.refs.filter((ref) => ref.origin === 'bot');
  if (botEntries.length > 0) {
    if (botEntries.length !== draft.refs.length) {
      issues.push({
        field: 'agents',
        message: '同一次运行不能混用以 Bot 为依据与定义为依据的 Agent',
      });
    }
    const unresolved = botEntries.find(
      (ref) => !(ref.sourceBotId || '').trim() || !(ref.sourceBotOwnerId || '').trim(),
    );
    if (unresolved) {
      issues.push({
        field: 'agents',
        message: `${spawnName(unresolved) || '未命名 Agent'} 还没有选择来源 Bot`,
      });
    }
    // Role is required for a bot-sourced agent: it is what the orchestrator
    // reads to advertise and target this agent, and the Bot's own configuration
    // says nothing about the role this run gives it. Empty, the model sees
    // `name ()` and can only match by name.
    const missingRole = botEntries.find((ref) => !(ref.body.role || '').trim());
    if (missingRole) {
      issues.push({
        field: 'agents',
        message: `${spawnName(missingRole) || '未命名 Agent'} 需要填写角色说明`,
      });
    }
  }

  // A library entry whose definition carries no role reaches the orchestrator
  // the same way an empty one does: the model sees `name ()` and can only match
  // by name. The field is optional when the definition is written, so the
  // roster is where it is caught.
  const missingLibraryRole = draft.refs.find(
    (ref) => ref.origin === 'library' && !(ref.body.role || '').trim(),
  );
  if (missingLibraryRole) {
    issues.push({
      field: 'agents',
      message: `${spawnName(missingLibraryRole) || '未命名 Agent'} 的定义缺少角色说明，请到「我的 Agent 库」补充后再引用`,
    });
  }

  const aliases = draft.refs.map((ref) => spawnName(ref)).filter(Boolean);
  const duplicateAlias = aliases.find((alias, index) => aliases.indexOf(alias) !== index);
  if (duplicateAlias) {
    issues.push({
      field: 'agents',
      message: `同名 Agent 重复：${duplicateAlias}。可以引用同一定义多次，但每次要用不同名称。`,
    });
  }

  const optionIssue = validateOptions(draft.options)[0];
  if (optionIssue) issues.push({ field: 'options', message: optionIssue.message });
  // Only an agent that provisions a Bot needs an execution-permission Bot, and
// only when it has no source of its own. A bot-origin entry runs as the Bot it
// was exported from, so the run-level picker does not govern it.
  const needsIdentity = draft.refs.some(
    (ref) =>
      ref.body.kind === 'bot' &&
      ref.origin !== 'bot' &&
      !(ref.identityBotId || '').trim(),
  );
  if (needsIdentity && !(draft.identityBotId || '').trim()) {
    issues.push({ field: 'identity', message: IDENTITY_REQUIRED_MESSAGE });
  }
  return issues;
}


export function canSubmit(draft: ComputeDraft): boolean {
  return validateDraft(draft).length === 0;
}

/**
 * Engine and bot type are fixed, not user-facing: every agent provisions with
 * `openclaw`/`personal`, and the adapter derives the cluster from the engine.
 */
export const FIXED_ENGINE = 'openclaw';
export const FIXED_BOT_TYPE = 'personal';

/**
 * Drops empty optional values so the gateway's `extra="forbid"` never sees a
 * null placeholder. Kept as the shape a definition is written from.
 */
export function toAgentSpec(agent: AgentDraft): AgentSpecDTO {
  const spec: AgentSpecDTO = {
    name: agent.name.trim(),
    role: agent.role.trim(),
    kind: agent.kind,
    engine: FIXED_ENGINE,
    bot_type: FIXED_BOT_TYPE,
  };
  if (agent.model?.trim()) spec.model = agent.model.trim();
  if (agent.instructions?.trim()) spec.instructions = agent.instructions.trim();
  // Blank means "let the platform synthesize the persona" — omit rather than send "".
  const manifest = normalizeManifest(agent.config_manifest);
  if (manifest) spec.config_manifest = manifest;
  return spec;
}

/**
 * Builds the submit payload from a draft that already passed validation.
 *
 * The roster is always `agent_refs`: a `new` entry must already have been saved
 * as a definition by `resolveRosterRefs`, which is why this takes the resolved
 * ids rather than inventing them. Sending an unsaved entry would be a lie about
 * what the run references.
 *
 * The run-level `model` goes in `options.model_name` — the gateway applies it to
 * agents that do not name their own, which is exactly the inheritance the
 * selector offers.
 */
export function toSubmitDTO(
  draft: ComputeDraft,
  tenant: string,
  /** definition_id per ref.key, from `resolveRosterRefs`. */
  resolvedIds: Record<string, string> = {},
): SubmitRunDTO {
  const dto: SubmitRunDTO = {
    tenant,
    goal: draft.goal,
  };
  const botRefs = draft.refs.filter((ref) => ref.origin === 'bot');
  if (botRefs.length > 0) {
    // The gateway admits exactly one roster form. A roster that mixes a Bot
    // reference with a definition reference would be refused there, so it is
    // refused here first — with a message about the roster rather than a 422.
    if (botRefs.length !== draft.refs.length) {
      throw new Error('同一次运行不能混用以 Bot 为依据与定义为依据的 Agent');
    }
    dto.bot_refs = botRefs.map((ref) => {
      const botId = (ref.sourceBotId || '').trim();
      const ownerId = (ref.sourceBotOwnerId || '').trim();
      if (!botId || !ownerId) {
        throw new Error(`${ref.alias.trim() || '未命名 Agent'} 还没有选择来源 Bot，无法提交`);
      }
      const entry: NonNullable<SubmitRunDTO['bot_refs']>[number] = {
        bot_id: botId,
        owner_id: ownerId,
      };
      const alias = ref.alias.trim();
      if (alias) entry.alias = alias;
      const role = (ref.body.role || '').trim();
      if (role) entry.role = role;
      const instructions = (ref.body.instructions || '').trim();
      if (instructions) entry.instructions = instructions;
      // A bot reference runs as the Bot it was exported from unless the
      // operator pointed it elsewhere. Sending the run-level value here would
      // override that default and make an agent provision from one Bot's
      // configuration while applying for another's passport.
      const perAgentIdentity = (ref.identityBotId || '').trim();
      if (perAgentIdentity && perAgentIdentity !== botId) {
        entry.identity_bot_id = perAgentIdentity;
      }
      return entry;
    });
    // The run-level source is not sent alongside bot references: every entry
    // resolves to its own Bot, so a run-level value could only be consulted
    // for an agent that has none — which this form never produces.
    const botOptions = normalizeOptions(draft.options);
    if (botOptions) dto.options = botOptions;
    return dto;
  }
  const expertRefs = draft.refs.filter((ref) => ref.origin === 'expert');
  if (expertRefs.length > 0) {
    // Same exactly-one-form rule as bot references: the gateway refuses a mixed
    // roster, so refuse it here first with a message about the roster rather
    // than letting it come back as a 422.
    if (expertRefs.length !== draft.refs.length) {
      throw new Error('同一次运行不能混用以专家为依据与定义为依据的 Agent');
    }
    dto.expert_refs = expertRefs.map((ref) => {
      const expertId = (ref.sourceExpertId || '').trim();
      if (!expertId) {
        throw new Error(`${ref.alias.trim() || '未命名 Agent'} 还没有选择来源专家，无法提交`);
      }
      const entry: NonNullable<SubmitRunDTO['expert_refs']>[number] = {
        expert_id: expertId,
      };
      const alias = ref.alias.trim();
      if (alias) entry.alias = alias;
      const role = (ref.body.role || '').trim();
      if (role) entry.role = role;
      const instructions = (ref.body.instructions || '').trim();
      if (instructions) entry.instructions = instructions;
      // No per-agent identity is sent: an expert has no source Bot, so it runs
      // under the run-level source like any inline agent.
      return entry;
    });
    // The run-level source IS sent: unlike bot references, every expert agent
    // still needs a passport and none of them brings its own.
    const expertIdentity = (draft.identityBotId || '').trim();
    if (expertIdentity) dto.identity_bot_id = expertIdentity;
    const expertOptions = normalizeOptions(draft.options);
    if (expertOptions) dto.options = expertOptions;
    return dto;
  }
  dto.agent_refs = draft.refs.map((ref) => {
    const definitionId = ref.origin === 'new' ? resolvedIds[ref.key] : ref.definitionId;
    if (!definitionId) {
      throw new Error(`${ref.body.name.trim() || '未命名 Agent'} 还没有保存为定义，无法提交`);
    }
    // Blank alias means "use the definition's own name" — omit rather than
    // send "", which the gateway would treat as a name.
    const alias = ref.alias.trim();
    return alias ? { definition_id: definitionId, alias } : { definition_id: definitionId };
  });
  const identity = (draft.identityBotId || '').trim();
  if (identity) dto.identity_bot_id = identity;
  const options = normalizeOptions(draft.options);
  if (options) dto.options = options;
  return dto;
}

/** A `new` entry whose name is already taken by a stored definition. */
export interface DefinitionCollision {
  refKey: string;
  name: string;
  /** The definition that already holds this name. */
  existingDefinitionId: string;
}

/**
 * Turns a blank entry into a reference as soon as its name matches a stored
 * definition.
 *
 * Typing the name of an existing agent almost always means "use that agent", so
 * this resolves it at input time rather than at submit — the roster then shows
 * 来自我的 Agent 库 immediately and the collision path never has to run.
 */

/** What `autoReferenceByBodyName` needs from the library listing. */
export interface DefinitionSnapshot {
  definition_id: string;
  name: string;
  role?: string;
  instructions?: string;
  manifest_document?: string;
}

export function createAgentDraft(partial: Partial<AgentDraft> = {}): AgentDraft {
  return {
    key: partial.key ?? `agent-${Math.random().toString(36).slice(2, 10)}`,
    name: partial.name ?? '',
    role: partial.role ?? '',
    kind: partial.kind ?? 'bot',
    model: partial.model ?? null,
    instructions: partial.instructions,
    config_manifest: partial.config_manifest,
  };
}

/** The fields a definition carries, as a roster body for preview. */
function bodyFromDefinition(definition: DefinitionSnapshot): AgentDraft {
  return createAgentDraft({
    name: definition.name,
    role: definition.role ?? '',
    instructions: definition.instructions ?? '',
    config_manifest: definition.manifest_document ?? '',
    kind: 'bot',
  });
}

export function autoReferenceByBodyName(
  draft: ComputeDraft,
  existing: readonly DefinitionSnapshot[],
): ComputeDraft {
  const byName = new Map(existing.map((definition) => [definition.name, definition]));
  let changed = false;
  const refs = draft.refs.map((ref) => {
    // Any entry can be matched: a reference the user renamed away from its
    // definition must be able to match again by the new name.
    const trimmed = ref.body.name.trim();
    if (!trimmed) return ref;
    const match = byName.get(trimmed);
    if (!match) return ref;
    if (ref.origin === 'library' && ref.definitionId === match.definition_id) return ref;
    changed = true;
    return {
      ...ref,
      origin: 'library' as const,
      definitionId: match.definition_id,
      // The body mirrors the stored definition so the editor can show what the
      // run will actually use instead of blank fields.
      body: bodyFromDefinition(match),
    };
  });
  return changed ? { ...draft, refs } : draft;
}


/**
 * Resolves a collision by using the stored definition instead of writing a new
 * one: the entry stops being a `new` draft and becomes a reference. This is the
 * usual intent — the user typed a name that already exists, which means that
 * definition is what they meant.
 */
export function referenceExistingDefinition(
  draft: ComputeDraft,
  collisions: readonly DefinitionCollision[],
): ComputeDraft {
  const byKey = new Map(collisions.map((item) => [item.refKey, item]));
  return {
    ...draft,
    refs: draft.refs.map((ref) => {
      const collision = byKey.get(ref.key);
      if (!collision) return ref;
      return {
        ...ref,
        origin: 'library',
        definitionId: collision.existingDefinitionId,
      };
    }),
  };
}

/**
 * Finds `new` entries whose name is already in the library.
 *
 * A collision is never auto-resolved: silently saving as `worker_2` would create
 * a duplicate the user did not ask for, and would hide that an agent with this
 * name already exists. The caller surfaces these and lets the user either rename
 * or update the existing definition.
 */
export function findDefinitionCollisions(
  draft: ComputeDraft,
  existing: readonly { definition_id: string; name: string }[],
): DefinitionCollision[] {
  const byName = new Map(existing.map((definition) => [definition.name, definition.definition_id]));
  const collisions: DefinitionCollision[] = [];
  for (const ref of draft.refs) {
    if (ref.origin !== 'new') continue;
    const name = ref.body.name.trim();
    const existingId = byName.get(name);
    if (name && existingId) collisions.push({ refKey: ref.key, name, existingDefinitionId: existingId });
  }
  return collisions;
}

/**
 * The same collision check, asked of the gateway.
 *
 * `findDefinitionCollisions` can only see the definitions already loaded, and
 * the library is paged — a name taken on page 3 was invisible, so the submit
 * went through and came back 409 after the roster had been partly saved. This
 * asks per name (the gateway filters server-side) and returns the same shape,
 * so the caller's banner and "use the existing definition" action are unchanged.
 *
 * `lookup` resolves one name to at most one stored definition.
 */
export async function findDefinitionCollisionsLive(
  draft: ComputeDraft,
  lookup: (name: string) => Promise<{ definition_id: string; name: string } | null>,
): Promise<DefinitionCollision[]> {
  const names = [
    ...new Set(draft.refs.filter((ref) => ref.origin === 'new').map((ref) => ref.body.name.trim())),
  ].filter(Boolean);

  const found = await Promise.all(names.map((name) => lookup(name).catch(() => null)));
  const byName = new Map<string, string>();
  for (const definition of found) {
    if (definition) byName.set(definition.name, definition.definition_id);
  }

  const collisions: DefinitionCollision[] = [];
  for (const ref of draft.refs) {
    if (ref.origin !== 'new') continue;
    const name = ref.body.name.trim();
    const existingId = byName.get(name);
    if (name && existingId) collisions.push({ refKey: ref.key, name, existingDefinitionId: existingId });
  }
  return collisions;
}

/**
 * Persists every `new` roster entry as a definition and returns its id.
 *
 * `save` receives the entry's own name; collisions are rejected upstream by
 * `findDefinitionCollisions` rather than being renamed here, so what the user
 * typed is what gets stored.
 */
export async function resolveRosterRefs(
  draft: ComputeDraft,
  save: (entry: AgentRefDraft, name: string) => Promise<string>,
): Promise<Record<string, string>> {
  const resolved: Record<string, string> = {};
  for (const ref of draft.refs) {
    if (ref.origin !== 'new') {
      resolved[ref.key] = ref.definitionId;
      continue;
    }
    resolved[ref.key] = await save(ref, ref.body.name.trim());
  }
  return resolved;
}

/** Updates an existing definition from a `new` entry the user chose to apply to it. */
export async function applyToExistingDefinition(
  draft: ComputeDraft,
  collision: DefinitionCollision,
  definitions: readonly {
    definition_id: string;
    definition_row_id: number;
  }[],
  update: (input: {
    definition_id: string;
    definition_row_id: number;
    name: string;
    role: string;
    instructions: string;
    model: string | null;
    manifest_document: string;
  }) => Promise<string>,
): Promise<string> {
  const ref = draft.refs.find((item) => item.key === collision.refKey);
  const existing = definitions.find((item) => item.definition_id === collision.existingDefinitionId);
  if (!ref || !existing) throw new Error(`找不到可更新的定义：${collision.name}`);
  return update({
    definition_id: existing.definition_id,
    definition_row_id: existing.definition_row_id,
    name: collision.name,
    role: ref.body.role,
    instructions: ref.body.instructions ?? '',
    model: normalizeModelId(ref.body.model) ?? null,
    manifest_document: ref.body.config_manifest ?? '',
  });
}



export function createAgentRefDraft(partial: Partial<AgentRefDraft> = {}): AgentRefDraft {
  return {
    key: partial.key ?? `ref-${Math.random().toString(36).slice(2, 10)}`,
    origin: partial.origin ?? 'library',
    definitionId: partial.definitionId ?? '',
    body: partial.body ?? createAgentDraft(),
    alias: partial.alias ?? '',
    // A bot-sourced entry addresses its Bot here. Carried through rather than
    // dropped: this constructor is a whitelist, and omitting the pair silently
    // produced an entry that looked selected but had no source to submit.
    ...(partial.sourceBotId ? { sourceBotId: partial.sourceBotId } : {}),
    ...(partial.sourceBotOwnerId ? { sourceBotOwnerId: partial.sourceBotOwnerId } : {}),
    // An expert-sourced entry addresses its expert here. Same reason as the Bot
    // pair above: this constructor is a whitelist, and dropping the id left an
    // entry that looked selected but had nothing to submit.
    ...(partial.sourceExpertId ? { sourceExpertId: partial.sourceExpertId } : {}),
    ...(partial.sourceDocument ? { sourceDocument: partial.sourceDocument } : {}),
    ...(partial.sourceDocumentWarnings
      ? { sourceDocumentWarnings: partial.sourceDocumentWarnings }
      : {}),
  };
}

/** A roster entry the user wrote in the form; saved to the library at submit. */
export function createNewAgentRef(partial: Partial<AgentDraft> = {}): AgentRefDraft {
  // `key` identifies the roster entry, not the agent body, so it is lifted out
  // rather than buried in `body.key` where nothing would read it.
  const { key, ...body } = partial;
  return createAgentRefDraft({ key, origin: 'new', body: createAgentDraft(body), alias: '' });
}

/** A roster entry picked from the stored library. */
/**
 * A roster entry sourced from an existing Bot.
 *
 * The Bot is addressed by id *and* owner: a bot_id is not globally unique, and
 * the gateway's export resolves the row by the pair. Nothing is exported here —
 * the document is produced at submit, so the roster holds no YAML and the pick
 * stays cheap.
 */
export function createBotSourceRef(
  bot: {
    realBotId?: string;
    botId: string;
    displayName?: string;
    description?: string;
    ownerId?: string;
    spaceKind?: 'personal' | 'team';
  },
  /** The export fetched when the Bot was selected — the picker owns the call,
   * and the entry carries the result so nothing downstream re-fetches. */
  exported?: { document: string; warnings: string[] },
): AgentRefDraft {
  const botId = (bot.realBotId || bot.botId || '').trim();
  const name = (bot.displayName || botId).trim();
  return createAgentRefDraft({
    origin: 'bot',
    // Role is required for a bot entry, so seed a usable default rather than
    // handing the operator a form that is already invalid. It names where the
    // configuration came from, which is also what the orchestrator reads.
    // Role is required for a bot entry, so it is seeded from what the
    // operator already wrote: the Bot's own description. A Bot without one
    // falls back to its name alone — rather than opening on an invalid form.
    body: createAgentDraft({
      name,
      role: (bot.description || '').trim() || name,
      kind: 'bot',
    }),
    alias: name,
    sourceBotId: botId,
    sourceBotOwnerId: bot.ownerId,
    ...(exported
      ? { sourceDocument: exported.document, sourceDocumentWarnings: exported.warnings }
      : {}),
  });
}

/**
 * A roster entry sourced from an expert in the collaboration-square catalogue.
 *
 * Like a Bot source, nothing is exported here: the gateway produces the document
 * at submit. Unlike a Bot source there is no owner to address — the catalogue is
 * tenant-scoped — and no per-agent identity, because an expert has no source Bot
 * to borrow a passport from.
 */
export function createExpertSourceRef(
  expert: {
    expert_id: string;
    name: string;
    description?: string;
  },
  /** The export fetched when the expert was selected, carried so the card's
   * YAML panel renders what was already fetched instead of racing its own. */
  exported?: { document: string; warnings: string[] },
): AgentRefDraft {
  const name = (expert.name || expert.expert_id).trim();
  return createAgentRefDraft({
    origin: 'expert',
    body: createAgentDraft({
      name,
      // Same reason as a Bot source: role is required, so seed it from the
      // expert's own description rather than opening on an invalid form.
      role: (expert.description || '').trim() || name,
      kind: 'bot',
    }),
    alias: name,
    sourceExpertId: expert.expert_id,
    ...(exported
      ? { sourceDocument: exported.document, sourceDocumentWarnings: exported.warnings }
      : {}),
  });
}

export function createLibraryAgentRef(definition: {
  definition_id: string;
  name: string;
  role: string;
}): AgentRefDraft {
  return createAgentRefDraft({
    origin: 'library',
    definitionId: definition.definition_id,
    body: createAgentDraft({ name: definition.name, role: definition.role }),
    alias: definition.name,
  });
}