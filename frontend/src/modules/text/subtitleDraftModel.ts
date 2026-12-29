/**
 * 阶段 4 字幕轨纯草稿模型：只改本地草稿，不直接发请求、不改服务端 revision。
 * 时间统一整数微秒（毫秒输入 *1000 整数精确换算）；重叠口径与后端 find_subtitle_overlaps 一致。
 */
import type {
  AudioAnchorOffsetItem, SrtParsedCue, SubtitleCueData, SubtitleTrackView,
} from '../../api/types.ts';
import { frameTimeUsExact } from '../../core/timebase.ts';
import { makeId } from '../character/characterDraftModel.ts';

export interface SubtitleTrackDraft {
  cues: SubtitleCueData[];
}

export function draftFromSubtitleView(view: SubtitleTrackView): SubtitleTrackDraft {
  return { cues: structuredClone(view.cues) };
}

export function subtitleDraftEquals(a: SubtitleTrackDraft, b: SubtitleTrackDraft): boolean {
  return JSON.stringify(a.cues) === JSON.stringify(b.cues);
}

export function makeCueId(): string {
  return makeId('scu');
}

/** 毫秒整数精确转微秒（避免浮点累计误差）。 */
export function msToUsExact(ms: number): number {
  return Math.round(ms) * 1000;
}

export function usToMsRounded(us: number): number {
  return Math.round(us / 1000);
}

export type CueBoundsResolution =
  | { ok: true; startUs: number; endUs: number }
  | { ok: false; code: 'AUDIO_ANCHOR_UNRESOLVED' | 'INVALID_TIME_SPAN'; reason: string };

/** 解析 cue 的绝对场景微秒区间；audio_relative 未提供锚点起点绝不当作 0。 */
export function resolveSubtitleCueBounds(
  cue: SubtitleCueData,
  fpsNum: number,
  fpsDen: number,
  anchorStartsUs?: Record<string, number>,
): CueBoundsResolution {
  const durBig = durationBigUs(cue, fpsNum, fpsDen);
  const sr = cue.span.mode === 'microsecond'
    ? { n: BigInt(Math.trunc(cue.span.start_us)), d: 1n }
    : frameTimeUsExact(cue.span.start_frame, fpsNum, fpsDen);
  const sUs = (sr.n + (sr.n >= 0n ? sr.d / 2n : -sr.d / 2n)) / sr.d;
  if (cue.anchor.anchor_mode === 'audio_relative') {
    const clipId = cue.anchor.audio_clip_instance_id ?? '';
    const mapping = anchorStartsUs ?? {};
    if (!clipId || !(clipId in mapping)) {
      return { ok: false, code: 'AUDIO_ANCHOR_UNRESOLVED', reason: 'missing_anchor_mapping' };
    }
    const startUs = BigInt(Math.trunc(mapping[clipId])) + BigInt(Math.trunc(cue.anchor.offset_us));
    if (startUs < 0n) {
      return { ok: false, code: 'AUDIO_ANCHOR_UNRESOLVED', reason: 'negative_resolved_start' };
    }
    if (durBig <= 0n) return { ok: false, code: 'INVALID_TIME_SPAN', reason: 'non_positive_duration' };
    return { ok: true, startUs: Number(startUs), endUs: Number(startUs + durBig) };
  }
  if (sUs < 0n) return { ok: false, code: 'INVALID_TIME_SPAN', reason: 'negative_start' };
  if (durBig <= 0n) return { ok: false, code: 'INVALID_TIME_SPAN', reason: 'non_positive_duration' };
  return { ok: true, startUs: Number(sUs), endUs: Number(sUs + durBig) };
}

function durationBigUs(cue: SubtitleCueData, fpsNum: number, fpsDen: number): bigint {
  if (cue.span.mode === 'microsecond') return BigInt(Math.trunc(cue.span.duration_us));
  const s = frameTimeUsExact(cue.span.start_frame, fpsNum, fpsDen);
  const e = frameTimeUsExact(cue.span.start_frame + cue.span.duration_frames, fpsNum, fpsDen);
  const diff = e.n * s.d - s.n * s.d;
  const den = e.d * s.d;
  return (diff + den / 2n) / den;
}

export interface SubtitleOverlapPairLocal {
  cueAId: string;
  cueBId: string;
  textNodeId: string;
  warningOnly: boolean;
  crossDomainUnchecked: boolean;
}

export interface SubtitleOverlapResultLocal {
  hard: SubtitleOverlapPairLocal[];
  soft: SubtitleOverlapPairLocal[];
  uncheckedCrossDomain: SubtitleOverlapPairLocal[];
  hardCueIds: string[];
  warningCueIds: string[];
}

export function findSubtitleOverlapsLocal(
  cues: SubtitleCueData[],
  fpsNum: number,
  fpsDen: number,
  anchorStartsUs?: Record<string, number>,
): SubtitleOverlapResultLocal {
  const res: SubtitleOverlapResultLocal = { hard: [], soft: [], uncheckedCrossDomain: [], hardCueIds: [], warningCueIds: [] };
  const byNode = new Map<string, SubtitleCueData[]>();
  for (const c of cues) {
    const arr = byNode.get(c.text_node_id) ?? [];
    arr.push(c);
    byNode.set(c.text_node_id, arr);
  }
  const mapping = anchorStartsUs ?? {};
  for (const nid of Array.from(byNode.keys()).sort()) {
    const group = byNode.get(nid)!;
    for (let i = 0; i < group.length; i++) {
      for (let j = i + 1; j < group.length; j++) {
        const a = group[i];
        const b = group[j];
        if (!a.enabled || !b.enabled) continue;
        const ra = resolveSubtitleCueBounds(a, fpsNum, fpsDen, mapping);
        const rb = resolveSubtitleCueBounds(b, fpsNum, fpsDen, mapping);
        let overlap = false;
        let comparable = true;
        if (ra.ok && rb.ok) {
          overlap = Math.max(ra.startUs, rb.startUs) < Math.min(ra.endUs, rb.endUs);
        } else if (
          !ra.ok && !rb.ok && ra.code === 'AUDIO_ANCHOR_UNRESOLVED' && rb.code === 'AUDIO_ANCHOR_UNRESOLVED'
          && a.anchor.anchor_mode === 'audio_relative' && b.anchor.anchor_mode === 'audio_relative'
          && a.anchor.audio_clip_instance_id === b.anchor.audio_clip_instance_id
        ) {
          const oa = BigInt(a.anchor.offset_us);
          const ob = BigInt(b.anchor.offset_us);
          const da = durationBigUs(a, fpsNum, fpsDen);
          const db = durationBigUs(b, fpsNum, fpsDen);
          overlap = (oa > ob ? oa : ob) < (oa + da < ob + db ? oa + da : ob + db);
        } else {
          comparable = false;
        }
        if (!comparable) {
          res.uncheckedCrossDomain.push({ cueAId: a.cue_id, cueBId: b.cue_id, textNodeId: nid, warningOnly: true, crossDomainUnchecked: true });
          continue;
        }
        if (overlap) {
          const bothSoft = Boolean(a.allow_overlap && b.allow_overlap);
          const pair = { cueAId: a.cue_id, cueBId: b.cue_id, textNodeId: nid, warningOnly: bothSoft, crossDomainUnchecked: false };
          if (bothSoft) res.soft.push(pair);
          else res.hard.push(pair);
        }
      }
    }
  }
  res.hardCueIds = Array.from(new Set(res.hard.flatMap((p) => [p.cueAId, p.cueBId]))).sort();
  res.warningCueIds = Array.from(new Set(res.soft.flatMap((p) => [p.cueAId, p.cueBId]))).sort();
  return res;
}

export interface EvaluatedActiveCueLocal {
  textNodeId: string;
  cueId: string;
  content: string;
}

export interface SubtitleEvalLocalResult {
  activeItems: EvaluatedActiveCueLocal[];
  activeByNode: Map<string, string>;
  managedNodeIds: Set<string>;
  unresolvedCueIds: string[];
}

/** 与后端 evaluate_subtitles_at + scene_ir sub_managed_nodes 同口径：每 text_node_id 单胜者 (priority 降, start 降, cue_id 升)。 */
export function evaluateSubtitlesAtLocal(
  cues: SubtitleCueData[],
  opts: { timeUs: number; fpsNum: number; fpsDen: number; anchorStartsUs?: Record<string, number> },
): SubtitleEvalLocalResult {
  const mapping = opts.anchorStartsUs ?? {};
  const activeByKey = new Map<string, Array<{ cue: SubtitleCueData; start: number }>>();
  const unresolved = new Set<string>();
  const enabledCounts = new Map<string, number>();
  for (const c of cues) {
    if (!c.enabled) continue;
    enabledCounts.set(c.text_node_id, (enabledCounts.get(c.text_node_id) ?? 0) + 1);
    const r = resolveSubtitleCueBounds(c, opts.fpsNum, opts.fpsDen, mapping);
    if (!r.ok) {
      unresolved.add(c.cue_id);
      continue;
    }
    if (r.startUs <= opts.timeUs && opts.timeUs < r.endUs) {
      const arr = activeByKey.get(c.text_node_id) ?? [];
      arr.push({ cue: c, start: r.startUs });
      activeByKey.set(c.text_node_id, arr);
    }
  }
  const activeItems: EvaluatedActiveCueLocal[] = [];
  const activeByNode = new Map<string, string>();
  for (const nid of Array.from(activeByKey.keys()).sort()) {
    const arr = activeByKey.get(nid)!;
    arr.sort((x, y) => (y.cue.priority - x.cue.priority) || (y.start - x.start) || (x.cue.cue_id < y.cue.cue_id ? -1 : x.cue.cue_id > y.cue.cue_id ? 1 : 0));
    const win = arr[0].cue;
    activeItems.push({ textNodeId: nid, cueId: win.cue_id, content: win.content });
    activeByNode.set(nid, win.content);
  }
  return {
    activeItems,
    activeByNode,
    managedNodeIds: new Set(Array.from(enabledCounts.keys())),
    unresolvedCueIds: Array.from(unresolved).sort(),
  };
}

export function addCueToDraft(draft: SubtitleTrackDraft, cue: SubtitleCueData): { next: SubtitleTrackDraft; cueId: string } {
  const id = cue.cue_id || makeCueId();
  return { next: { cues: [...structuredClone(draft.cues), { ...structuredClone(cue), cue_id: id }] }, cueId: id };
}

export function patchCueInDraft(draft: SubtitleTrackDraft, cueId: string, updater: (c: SubtitleCueData) => SubtitleCueData): SubtitleTrackDraft {
  return { cues: draft.cues.map((c) => (c.cue_id === cueId ? updater(c) : c)) };
}

export function removeCueFromDraft(draft: SubtitleTrackDraft, cueId: string): SubtitleTrackDraft {
  return { cues: draft.cues.filter((c) => c.cue_id !== cueId) };
}

export function buildNewCue(input: {
  sceneId: string; textNodeId: string; content: string; startUs: number; durationUs: number;
  anchorMode?: 'absolute' | 'audio_relative'; audioClipId?: string | null; offsetUs?: number;
}): SubtitleCueData {
  return {
    cue_id: makeCueId(),
    scene_id: input.sceneId,
    text_node_id: input.textNodeId,
    content: input.content || '新字幕',
    span: { mode: 'microsecond', start_us: Math.max(0, Math.round(input.startUs)), duration_us: Math.max(1, Math.round(input.durationUs)) },
    anchor: {
      anchor_mode: input.anchorMode ?? 'absolute',
      audio_clip_instance_id: input.audioClipId ?? null,
      offset_us: Math.round(input.offsetUs ?? 0),
    },
    priority: 0,
    allow_overlap: false,
    enabled: true,
    note: '',
  };
}

/** SRT 解析结果转为草稿 cue（追加到指定字幕节点，全部绝对时间模式；调用方只写本地草稿直到显式保存）。 */
export function appendSrtItemsToDraft(
  draft: SubtitleTrackDraft,
  items: SrtParsedCue[],
  sceneId: string,
  textNodeId: string,
): { next: SubtitleTrackDraft; addedCount: number; cueIds: string[] } {
  const added: SubtitleCueData[] = items.map((it) => ({
    ...buildNewCue({ sceneId, textNodeId, content: it.content, startUs: it.start_us, durationUs: it.duration_us }),
    cue_id: makeCueId(),
  }));
  return { next: { cues: [...structuredClone(draft.cues), ...added] }, addedCount: added.length, cueIds: added.map((c) => c.cue_id) };
}

export function anchorOffsetsToMap(items?: AudioAnchorOffsetItem[] | null): Record<string, number> {
  const out: Record<string, number> = {};
  for (const it of items ?? []) out[it.audio_clip_instance_id] = it.start_us;
  return out;
}
