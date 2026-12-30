/**
 * 阶段 6-T3：AI / DSL 提案合并到本地时间轴草稿与生成来源构造（纯函数，无副作用）。
 *
 * - 不直接修改传入的 draft 或事件对象；
 * - 合并前做事件 ID 去重/冲突检查与客户端时间轴重叠/语义预检；
 * - proposal_sha256 一律使用服务端提案/编译返回的哈希，避免跨语言浮点 JSON 序列化差异。
 */
import type { AiGenerationOrigin, AnimationDslDocument, SceneNode } from '../../api/types.ts';
import type { SceneTimelineDraft } from './stage3DraftModel.ts';
import { sha256Bytes, validateSceneTimelineClient, type EvalTimelineEvent } from './sceneEvalModel.ts';

export interface MergeProposalResult {
  ok: boolean;
  nextDraft: SceneTimelineDraft;
  addedEventIds: string[];
  code: string | null;
  message: string | null;
  conflictEventIds: string[];
  warningConflictIds: string[];
}

export interface BuildAiGenerationOriginInput {
  originKind: 'ai_prompt_dsl' | 'manual_dsl' | 'mock_text_api';
  profileKey: string;
  pluginName: string;
  provider: string;
  modelName: string;
  mock: boolean;
  deviceUsed?: string;
  seed: number;
  promptText: string;
  dslDocument: AnimationDslDocument;
  proposalSha256: string;
  candidateEventIds: string[];
}

export function sha256HexBrowser(text: string): string {
  return Array.from(sha256Bytes(text), (b) => b.toString(16).padStart(2, '0')).join('');
}

function spanEndUsExact(ev: EvalTimelineEvent, fpsNum: number, fpsDen: number): number {
  const sp = ev.span;
  if (sp.mode === 'microsecond') return sp.start_us + sp.duration_us;
  const endFrame = BigInt(sp.start_frame + sp.duration_frames);
  const n = endFrame * 1000000n * BigInt(fpsDen);
  const d = BigInt(fpsNum);
  return Number((n + d - 1n) / d);
}

export function mergeProposalIntoTimelineDraft(
  draft: SceneTimelineDraft,
  proposedEvents: EvalTimelineEvent[],
  fpsNum: number,
  fpsDen: number,
  audioAnchorMap: Record<string, number>,
  existingTimelineEventsForOverlapCheck: EvalTimelineEvent[] = draft.events,
  nodes: SceneNode[] = [],
): MergeProposalResult {
  const baseEvents = structuredClone(draft.events);
  const existingIds = new Set(baseEvents.map((e) => e.id));
  for (const ev of existingTimelineEventsForOverlapCheck) existingIds.add(ev.id);

  const proposed = structuredClone(proposedEvents);
  const seenNew = new Set<string>();
  const dupIds: string[] = [];
  for (const ev of proposed) {
    if (existingIds.has(ev.id) || seenNew.has(ev.id)) dupIds.push(ev.id);
    seenNew.add(ev.id);
  }
  if (dupIds.length > 0) {
    return {
      ok: false,
      nextDraft: { duration_us: draft.duration_us, events: baseEvents },
      addedEventIds: [],
      code: 'TIMELINE_EVENT_ID_DUPLICATE',
      message: `提案事件 ID 与当前时间轴草稿冲突或内部重复：${Array.from(new Set(dupIds)).join(', ')}`,
      conflictEventIds: Array.from(new Set(dupIds)),
      warningConflictIds: [],
    };
  }

  const merged = baseEvents.concat(proposed);
  let nextDuration = draft.duration_us;
  for (const ev of proposed) nextDuration = Math.max(nextDuration, spanEndUsExact(ev, fpsNum, fpsDen));

  if (nodes.length > 0) {
    const check = validateSceneTimelineClient(nodes, merged, fpsNum, fpsDen, audioAnchorMap);
    if (!check.ok) {
      return {
        ok: false,
        nextDraft: { duration_us: draft.duration_us, events: baseEvents },
        addedEventIds: [],
        code: check.code,
        message: check.message,
        conflictEventIds: check.conflictEventIds,
        warningConflictIds: check.warningConflictIds,
      };
    }
    return {
      ok: true,
      nextDraft: { duration_us: nextDuration, events: merged },
      addedEventIds: proposed.map((e) => e.id),
      code: null,
      message: null,
      conflictEventIds: [],
      warningConflictIds: check.warningConflictIds,
    };
  }

  return {
    ok: true,
    nextDraft: { duration_us: nextDuration, events: merged },
    addedEventIds: proposed.map((e) => e.id),
    code: null,
    message: null,
    conflictEventIds: [],
    warningConflictIds: [],
  };
}

export function buildAiGenerationOrigin(opts: BuildAiGenerationOriginInput): AiGenerationOrigin {
  return {
    origin_kind: opts.originKind,
    profile_key: opts.profileKey,
    plugin_name: opts.pluginName,
    provider: opts.provider,
    model_name: opts.modelName,
    mock: opts.mock,
    device_used: opts.deviceUsed ?? 'cpu',
    seed: Math.trunc(opts.seed),
    prompt_text: opts.promptText,
    prompt_sha256: sha256HexBrowser(opts.promptText),
    dsl_document: structuredClone(opts.dslDocument),
    proposal_sha256: opts.proposalSha256,
    candidate_event_ids: Array.from(new Set(opts.candidateEventIds)),
    context_summary: null,
  };
}
