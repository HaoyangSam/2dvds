/**
 * 阶段 7 视频制作纯模型：分镜全局区间映射、BigInt 精确帧数/帧时间计算、导出进度与预检摘要。
 * 与后端 app/services/storyboard_service.py 的公式逐位一致（half-up 取整 + ceil 总帧数 + 二分帧边界分配）。
 */

export interface StoryboardShotLike {
  shot_id: string;
  scene_id: string;
  trim_start_us: number;
  duration_us: number;
  fade_in_us?: number;
  fade_out_us?: number;
  label?: string | null;
}

export interface ShotGlobalRange {
  shot_id: string;
  scene_id: string;
  index: number;
  trim_start_us: number;
  duration_us: number;
  global_start_us: number;
  global_end_us: number;
  frame_count: number;
}

/** 整片帧 f（0 起）起点微秒：round_half_up(f * fps_den * 1_000_000 / fps_num)，用 BigInt 精确计算。 */
export function computeMasterFrameTimeUs(frameIndex: number, fpsNum: number, fpsDen: number): number {
  const i = BigInt(Math.max(0, Math.floor(frameIndex)));
  const num = i * BigInt(fpsDen) * 1_000_000n;
  const den = BigInt(fpsNum);
  const halfUp = (num * 2n + den) / (den * 2n);
  return Number(halfUp);
}

/** 总帧数：ceil(duration_us * fps_num / (fps_den * 1_000_000))，非零时长至少 1 帧。 */
export function computeTotalFramesFps(durationUs: number, fpsNum: number, fpsDen: number): number {
  if (durationUs <= 0) return 0;
  const num = BigInt(Math.trunc(durationUs)) * BigInt(fpsNum);
  const den = BigInt(fpsDen) * 1_000_000n;
  const q = num / den;
  const r = num % den;
  const ceil = r > 0n ? q + 1n : q;
  return Math.max(1, Number(ceil));
}

function countFramesBeforeUs(targetUs: number, totalFrames: number, fpsNum: number, fpsDen: number): number {
  if (targetUs <= 0) return 0;
  let lo = 0;
  let hi = Math.max(0, totalFrames);
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (computeMasterFrameTimeUs(mid, fpsNum, fpsDen) < targetUs) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

export function computeShotGlobalRanges(shots: readonly StoryboardShotLike[], fpsNum: number, fpsDen: number): {
  totalDurationUs: number;
  totalFrames: number;
  ranges: ShotGlobalRange[];
} {
  let cursor = 0;
  const ranges: ShotGlobalRange[] = shots.map((s, index) => {
    const start = cursor;
    const dur = Math.max(0, Math.trunc(s.duration_us));
    const end = start + dur;
    cursor = end;
    return {
      shot_id: s.shot_id,
      scene_id: s.scene_id,
      index,
      trim_start_us: Math.max(0, Math.trunc(s.trim_start_us)),
      duration_us: dur,
      global_start_us: start,
      global_end_us: end,
      frame_count: 0,
    };
  });
  const totalFrames = computeTotalFramesFps(cursor, fpsNum, fpsDen);
  if (totalFrames <= 0 || ranges.length === 0) return { totalDurationUs: cursor, totalFrames, ranges };
  let prev = 0;
  ranges.forEach((r, i) => {
    const rawEnd = i === ranges.length - 1 ? totalFrames : countFramesBeforeUs(r.global_end_us, totalFrames, fpsNum, fpsDen);
    const endC = Math.max(prev, rawEnd);
    r.frame_count = endC - prev;
    prev = endC;
  });
  const assigned = ranges.reduce((acc, r) => acc + r.frame_count, 0);
  ranges[ranges.length - 1].frame_count += totalFrames - assigned;
  return { totalDurationUs: cursor, totalFrames, ranges };
}

/** 把整片时间 global_us 映射到镜头局部时间 local_us（最后一个镜头右端点归最后一镜头最后一帧）。 */
export function locateGlobalTimeUs(
  globalUs: number,
  ranges: readonly ShotGlobalRange[],
  fpsNum: number,
  fpsDen: number,
): { shotIndex: number; localTimeUs: number; globalClampedUs: number } {
  if (ranges.length === 0) return { shotIndex: -1, localTimeUs: 0, globalClampedUs: 0 };
  const total = ranges[ranges.length - 1].global_end_us;
  const g = Math.min(Math.max(0, Math.trunc(globalUs)), Math.max(0, total - 1));
  let idx = ranges.findIndex((r) => g >= r.global_start_us && g < r.global_end_us);
  if (idx < 0) idx = ranges.length - 1;
  const r = ranges[idx];
  const localElapsed = Math.min(Math.max(0, g - r.global_start_us), Math.max(0, r.duration_us - 1));
  const localTimeUs = r.trim_start_us + localElapsed;
  void fpsNum;
  void fpsDen;
  return { shotIndex: idx, localTimeUs, globalClampedUs: g };
}

/** 格式化微秒为可读秒字符串（最多 3 位小数、去尾零），并附带精确微秒值。 */
export function formatDurationUs(durationUs: number): string {
  const sign = durationUs < 0 ? '-' : '';
  const abs = Math.abs(Math.round(durationUs));
  const whole = Math.floor(abs / 1_000_000);
  const frac = String(abs % 1_000_000).padStart(6, '0').replace(/0+$/, '');
  const secText = frac ? `${whole}.${frac}` : `${whole}`;
  return `${sign}${secText} 秒 (${sign}${abs.toLocaleString('en-US').replace(/,/g, '')} μs)`;
}

export interface JobProgressLike {
  export_id: string;
  status: string;
  encoded_frames: number;
  total_frames: number;
  selected_encoder: string | null;
  used_fallback: boolean;
  error_message?: string | null;
}

const TERMINAL_STATUSES = new Set(['succeeded', 'failed', 'cancelled']);

export function computeEncoderProgressView(job: JobProgressLike | null | undefined): {
  percent: number;
  text: string;
  terminal: boolean;
  active: boolean;
} {
  if (!job) return { percent: 0, text: '尚未启动导出任务', terminal: true, active: false };
  const total = Math.max(0, job.total_frames || 0);
  const encoded = Math.max(0, Math.min(total || job.encoded_frames || 0, job.encoded_frames || 0));
  const rawPercent = total > 0 ? (encoded / total) * 100 : job.status === 'succeeded' ? 100 : 0;
  const percent = job.status === 'succeeded' ? 100 : Math.round(rawPercent * 10) / 10;
  const enc = job.selected_encoder ?? '待定';
  const text = `状态: ${job.status} · 编码器: ${enc}${job.used_fallback ? '（已回退CPU）' : ''} · 已编码 ${encoded} / ${total} 帧 (${percent}%)`;
  const terminal = TERMINAL_STATUSES.has(job.status);
  return { percent, text, terminal, active: !terminal };
}

export interface PreflightIssueLike {
  code: string;
  severity: string;
  message: string;
}

export function summarizePreflightIssues(report: { can_export: boolean; issues?: readonly PreflightIssueLike[] } | null | undefined): {
  canExport: boolean;
  errors: PreflightIssueLike[];
  warnings: PreflightIssueLike[];
  errorCodes: string[];
  warningCodes: string[];
  text: string;
} {
  if (!report) return { canExport: false, errors: [], warnings: [], errorCodes: [], warningCodes: [], text: '尚未运行预检' };
  const issues = report.issues ?? [];
  const errors = issues.filter((i) => i.severity === 'error');
  const warnings = issues.filter((i) => i.severity !== 'error');
  const errorCodes = Array.from(new Set(errors.map((i) => i.code)));
  const warningCodes = Array.from(new Set(warnings.map((i) => i.code)));
  const text = errors.length > 0
    ? `预检未通过（${errors.length} 个错误）：${errorCodes.join(', ')}`
    : warnings.length > 0
      ? `预检通过（含 ${warnings.length} 条警告）`
      : '预检通过（无错误与警告）';
  return { canExport: Boolean(report.can_export) && errors.length === 0, errors, warnings, errorCodes, warningCodes, text };
}
