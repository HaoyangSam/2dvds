/**
 * 音频轨前端草稿与本地校验纯模型（不写库、不碰 DOM，撤销只改本地草稿）。
 */
import type { AudioClipView, AudioTrackView } from '../../api/types.ts';
import { sampleCountDurationUsExact } from './audioModel.ts';

export interface AudioClipDraft {
  clip_instance_id: string;
  asset_id: string;
  asset_revision: number;
  track_lane: number;
  start_us: number;
  source_offset_sample: number;
  sample_rate: number;
  sample_count: number;
  volume: number;
  muted: boolean;
  label: string;
}

export interface AudioTrackDraft {
  clips: AudioClipDraft[];
}

export interface AudioOverlapPair {
  clipAId: string;
  clipBId: string;
  trackLane: number;
  overlapStartUs: number;
  overlapEndUs: number;
}

export interface AudioDraftValidationOk {
  ok: true;
}

export interface AudioDraftValidationFail {
  ok: false;
  code: 'AUDIO_CLIP_OVERLAP_CONFLICT' | 'AUDIO_CLIP_RANGE_INVALID' | 'AUDIO_TRACK_LANE_INVALID' | 'AUDIO_CLIP_SAMPLE_RATE_MISMATCH';
  message: string;
  clipIds: string[];
}

export type AudioDraftValidation = AudioDraftValidationOk | AudioDraftValidationFail;

export function clipDurationUs(c: Pick<AudioClipDraft, 'sample_count' | 'sample_rate'>): number {
  return sampleCountDurationUsExact(c.sample_count, c.sample_rate).durationUs;
}

export function draftFromAudioTrackView(view: Pick<AudioTrackView, 'clips'>): AudioTrackDraft {
  return {
    clips: view.clips.map((c: AudioClipView) => ({
      clip_instance_id: c.clip_instance_id,
      asset_id: c.asset_id,
      asset_revision: c.asset_revision,
      track_lane: c.track_lane,
      start_us: c.start_us,
      source_offset_sample: c.source_offset_sample,
      sample_rate: c.sample_rate,
      sample_count: c.sample_count,
      volume: c.volume,
      muted: c.muted,
      label: c.label,
    })),
  };
}

export function draftToAudioClipInputs(draft: AudioTrackDraft) {
  return draft.clips.map((c) => ({
    clip_instance_id: c.clip_instance_id,
    asset_id: c.asset_id,
    asset_revision: c.asset_revision,
    track_lane: Math.trunc(c.track_lane),
    start_us: Math.trunc(c.start_us),
    source_offset_sample: Math.trunc(c.source_offset_sample),
    sample_rate: Math.trunc(c.sample_rate),
    sample_count: Math.trunc(c.sample_count),
    volume: c.volume,
    muted: c.muted,
    label: c.label,
  }));
}

export function audioTrackDraftEquals(a: AudioTrackDraft | null, b: AudioTrackDraft | null): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function newClipInstanceId(): string {
  const hex = (() => {
    const arr = new Uint8Array(16);
    globalThis.crypto.getRandomValues(arr);
    return Array.from(arr, (b) => b.toString(16).padStart(2, '0')).join('');
  })();
  return `acl_${hex}`;
}

export function sortAudioClips(clips: AudioClipDraft[]): AudioClipDraft[] {
  return [...clips].sort((a, b) => a.track_lane - b.track_lane || a.start_us - b.start_us || a.clip_instance_id.localeCompare(b.clip_instance_id));
}

export function addAudioClipToDraft(draft: AudioTrackDraft, clip: AudioClipDraft): AudioTrackDraft {
  if (draft.clips.some((c) => c.clip_instance_id === clip.clip_instance_id)) {
    throw new Error(`片段实例 ID 重复：${clip.clip_instance_id}`);
  }
  return { clips: sortAudioClips([...draft.clips, { ...clip }]) };
}

export function patchAudioClipInDraft(
  draft: AudioTrackDraft,
  clipId: string,
  updater: (c: AudioClipDraft) => AudioClipDraft,
): AudioTrackDraft {
  return {
    clips: sortAudioClips(draft.clips.map((c) => {
      if (c.clip_instance_id !== clipId) return c;
      const next = updater(c);
      return { ...next, clip_instance_id: c.clip_instance_id };
    })),
  };
}

export function removeAudioClipFromDraft(draft: AudioTrackDraft, clipId: string): AudioTrackDraft {
  return { clips: draft.clips.filter((c) => c.clip_instance_id !== clipId) };
}

/** 同 track_lane 按半开区间 [start, start+dur) 检查重叠（端点相接不算重叠），跨 lane 允许。 */
export function findAudioClipOverlapsLocal(clips: AudioClipDraft[]): AudioOverlapPair[] {
  const pairs: AudioOverlapPair[] = [];
  for (let i = 0; i < clips.length; i++) {
    for (let j = i + 1; j < clips.length; j++) {
      const a = clips[i];
      const b = clips[j];
      if (a.track_lane !== b.track_lane) continue;
      const as = a.start_us;
      const ae = as + clipDurationUs(a);
      const bs = b.start_us;
      const be = bs + clipDurationUs(b);
      const s = Math.max(as, bs);
      const e = Math.min(ae, be);
      if (s < e) {
        pairs.push({ clipAId: a.clip_instance_id, clipBId: b.clip_instance_id, trackLane: a.track_lane, overlapStartUs: s, overlapEndUs: e });
      }
    }
  }
  return pairs.sort((x, y) => x.trackLane - y.trackLane || x.clipAId.localeCompare(y.clipAId));
}

/** 本地保存前校验：lane 0..15、起止非负、源采样范围不越界（提供 totalSamplesByKey 时）、同 lane 不重叠。 */
export function validateAudioDraftClient(
  clips: AudioClipDraft[],
  metaByKey?: Record<string, { total_samples: number; sample_rate: number } | undefined>,
): AudioDraftValidation {
  for (const c of clips) {
    if (!Number.isInteger(c.track_lane) || c.track_lane < 0 || c.track_lane > 15) {
      return { ok: false, code: 'AUDIO_TRACK_LANE_INVALID', message: `片段 ${c.clip_instance_id} 的轨道 lane=${c.track_lane} 超出 0..15`, clipIds: [c.clip_instance_id] };
    }
    if (!Number.isInteger(c.sample_count) || c.sample_count <= 0 || c.start_us < 0 || c.source_offset_sample < 0) {
      return { ok: false, code: 'AUDIO_CLIP_RANGE_INVALID', message: `片段 ${c.clip_instance_id} 的采样数或起点无效`, clipIds: [c.clip_instance_id] };
    }
    const m = metaByKey?.[`${c.asset_id}:${c.asset_revision}`];
    if (m) {
      if (c.sample_rate !== m.sample_rate) {
        return { ok: false, code: 'AUDIO_CLIP_SAMPLE_RATE_MISMATCH', message: `片段采样率 ${c.sample_rate} 与素材采样率 ${m.sample_rate} 不一致`, clipIds: [c.clip_instance_id] };
      }
      if (c.source_offset_sample + c.sample_count > m.total_samples) {
        return { ok: false, code: 'AUDIO_CLIP_RANGE_INVALID', message: `片段 ${c.clip_instance_id} 源采样范围超出音频总长（offset=${c.source_offset_sample}, count=${c.sample_count}, total=${m.total_samples}）`, clipIds: [c.clip_instance_id] };
      }
    }
  }
  const pairs = findAudioClipOverlapsLocal(clips);
  if (pairs.length > 0) {
    const first = pairs[0];
    const ids = Array.from(new Set(pairs.flatMap((p) => [p.clipAId, p.clipBId])));
    return {
      ok: false,
      code: 'AUDIO_CLIP_OVERLAP_CONFLICT',
      message: `轨道 lane=${first.trackLane} 上 ${first.clipAId} 与 ${first.clipBId} 重叠（共 ${pairs.length} 处冲突，跨轨道不受影响）`,
      clipIds: ids,
    };
  }
  return { ok: true };
}

/** 构建音频片段起点映射 clip_instance_id -> start_us，供 audio_relative 字幕/事件本地求值。 */
export function buildAudioAnchorStartMap(clips: Array<{ clip_instance_id: string; start_us: number }>): Record<string, number> {
  const out: Record<string, number> = {};
  for (const c of clips) out[c.clip_instance_id] = Math.round(c.start_us);
  return out;
}
