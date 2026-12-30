/**
 * 阶段 7 视频制作工作台（分镜镜头串联 / 整片总时间轴与预览 / FFmpeg 与编码器自检 / 导出设置进度与历史）。
 * 纪律：
 * - 分镜与导出记录持久化在项目 SQLite；预检与导出以已保存分镜为准；
 * - 预期业务 4xx 一律用页面 Alert / message 展示错误码，绝不调用 console.error；
 * - 仅在有活动导出任务且页面激活时以 500ms 间隔轮询；本地时间轴游标 rAF 播放绝不写库。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Button, Card, Empty, Input, InputNumber, Progress, Select, Slider, Space, Spin, Switch, Table, Tabs, Tag, Typography, message,
} from 'antd';

import { ApiClientError, type ApiClient } from '../../api/client.ts';
import type {
  AudioTrackView,
  CharacterDefinition,
  ExpressionMapping,
  ExportJobViewData,
  ExportOptionsData,
  ExportPreflightReportData,
  ExportVerifyResultData,
  FfmpegCapabilityReportData,
  FfmpegCandidateItemData,
  FfmpegMachineConfigData,
  HardwareAccelerationSettings,
  ProjectEntity,
  ProjectFontItem,
  SceneDefinition,
  SceneListItem,
  SubtitleCueData,
  StoryboardShotData,
  TimelineEventData,
} from '../../api/types.ts';
import { ScenePreviewKonva } from '../scene/ScenePreviewKonva.tsx';
import type { EvalTimelineEvent } from '../motion/sceneEvalModel.ts';
import {
  computeEncoderProgressView,
  computeMasterFrameTimeUs,
  computeShotGlobalRanges,
  formatDurationUs,
  locateGlobalTimeUs,
  summarizePreflightIssues,
} from './videoExportModel.ts';

interface VideoProductionPageProps {
  api: ApiClient;
  project: ProjectEntity | null;
  isActive?: boolean;
}

const ENCODER_ORDER = ['h264_nvenc', 'h264_qsv', 'h264_amf', 'libx264'] as const;
const SHOT_COLORS = ['#1677ff', '#52c41a', '#722ed1', '#fa8c16', '#13c2c2', '#eb2f96'];

function makeCommandId(): string {
  const bytes = new Uint8Array(12);
  globalThis.crypto.getRandomValues(bytes);
  return 'cmd_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function newShotId(): string {
  const bytes = new Uint8Array(16);
  globalThis.crypto.getRandomValues(bytes);
  return 'sht_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

function describeError(err: unknown): string {
  if (err instanceof ApiClientError) {
    const detailText = err.details && err.details.length > 0 ? ` | details: ${err.details.map((d) => `${d.key}=${d.value}`).join('; ').slice(0, 500)}` : '';
    return `[${err.code}] ${err.message}${detailText}`;
  }
  if (err instanceof Error) return err.message;
  return String(err);
}

export default function VideoProductionPage(props: VideoProductionPageProps) {
  const { api, project } = props;
  const isActive = props.isActive ?? true;
  const pid = project?.id ?? null;
  const fpsNum = project?.settings.fps_num ?? 30;
  const fpsDen = project?.settings.fps_den ?? 1;

  const [subTab, setSubTab] = useState<string>('shots');
  const [errText, setErrText] = useState<string>('');
  const showErr = useCallback((err: unknown) => {
    // 预期业务 4xx 仅做界面提示，绝不触发 console.error
    setErrText(describeError(err));
  }, []);

  // ---------- 项目级数据（场景列表 / 字体 / 可用时长） ----------
  const [scenes, setScenes] = useState<SceneListItem[]>([]);
  const [projectFonts, setProjectFonts] = useState<ProjectFontItem[]>([]);
  const [sceneAvailUs, setSceneAvailUs] = useState<Record<string, number>>({});

  useEffect(() => {
    setErrText('');
    setScenes([]);
    setSceneAvailUs({});
    if (!pid) return;
    let cancelled = false;
    (async () => {
      try {
        const page = await api.listScenes(pid, { limit: 200 });
        if (cancelled) return;
        setScenes(page.items);
        const avail: Record<string, number> = {};
        await Promise.all(page.items.map(async (s) => {
          let mx = 0;
          try {
            const tl = await api.getSceneTimeline(pid, s.scene_id);
            mx = Math.max(mx, Number(tl.duration_us ?? 0));
          } catch { /* 忽略单场景读取失败 */ }
          try {
            const at = await api.getAudioTrack(pid, s.scene_id);
            for (const c of at.clips) mx = Math.max(mx, Number(c.start_us) + Number(c.duration_us ?? 0));
          } catch { /* 无音频轨属正常 */ }
          avail[s.scene_id] = mx;
        }));
        if (!cancelled) setSceneAvailUs(avail);
      } catch (err) {
        if (!cancelled) showErr(err);
      }
      try {
        const fp = await api.listProjectFonts(pid, { limit: 200 });
        if (!cancelled) setProjectFonts(fp.items);
      } catch { /* 字体列表失败不阻断 */ }
    })();
    return () => { cancelled = true; };
  }, [pid, api, showErr]);

  const sceneNameById = useMemo(() => {
    const m: Record<string, string> = {};
    for (const s of scenes) m[s.scene_id] = s.name;
    return m;
  }, [scenes]);

  // ---------- 1. 分镜草稿与轻量本地撤销栈 ----------
  const [shots, setShots] = useState<StoryboardShotData[]>([]);
  const [baseRevision, setBaseRevision] = useState<number>(0);
  const [cleanSnapshot, setCleanSnapshot] = useState<string>('[]');
  const [storyboardLoaded, setStoryboardLoaded] = useState<boolean>(false);
  const [shotSaving, setShotSaving] = useState<boolean>(false);
  const [pickSceneId, setPickSceneId] = useState<string | undefined>(undefined);
  const histRef = useRef<{ past: StoryboardShotData[][]; future: StoryboardShotData[][] }>({ past: [], future: [] });
  const [, setHistTick] = useState<number>(0);

  useEffect(() => {
    setShots([]);
    setBaseRevision(0);
    setCleanSnapshot('[]');
    setStoryboardLoaded(false);
    histRef.current = { past: [], future: [] };
    if (!pid) return;
    let cancelled = false;
    api.getStoryboard(pid).then((sb) => {
      if (cancelled) return;
      setShots(sb.shots);
      setBaseRevision(sb.revision);
      setCleanSnapshot(JSON.stringify(sb.shots));
      setStoryboardLoaded(true);
      setHistTick((t) => t + 1);
    }).catch(showErr);
    return () => { cancelled = true; };
  }, [pid, api, showErr]);

  const shotsDirty = useMemo(() => JSON.stringify(shots) !== cleanSnapshot, [shots, cleanSnapshot]);

  const applyDraftShots = useCallback((next: StoryboardShotData[]) => {
    histRef.current.past.push(shots.map((s) => ({ ...s })));
    if (histRef.current.past.length > 50) histRef.current.past.shift();
    histRef.current.future = [];
    setShots(next);
    setHistTick((t) => t + 1);
  }, [shots]);

  const undoShots = () => {
    const prev = histRef.current.past.pop();
    if (!prev) return;
    histRef.current.future.push(shots.map((s) => ({ ...s })));
    setShots(prev);
    setHistTick((t) => t + 1);
  };
  const redoShots = () => {
    const nxt = histRef.current.future.pop();
    if (!nxt) return;
    histRef.current.past.push(shots.map((s) => ({ ...s })));
    setShots(nxt);
    setHistTick((t) => t + 1);
  };

  const addShot = () => {
    const sid = pickSceneId ?? scenes[0]?.scene_id;
    if (!sid) {
      setErrText('请先在项目中保存至少一个场景，再添加镜头');
      return;
    }
    const avail = sceneAvailUs[sid] ?? 0;
    const dur = avail > 0 ? Math.min(2_000_000, avail) : 2_000_000;
    const shot: StoryboardShotData = {
      shot_id: newShotId(),
      scene_id: sid,
      scene_timeline_revision: 1,
      trim_start_us: 0,
      duration_us: Math.max(1, dur),
      fade_in_us: 0,
      fade_out_us: 0,
      label: '',
    };
    applyDraftShots([...shots, shot]);
    setErrText('');
  };

  const moveShot = (idx: number, delta: number) => {
    const target = idx + delta;
    if (target < 0 || target >= shots.length) return;
    const next = shots.map((s) => ({ ...s }));
    const tmp = next[idx];
    next[idx] = next[target];
    next[target] = tmp;
    applyDraftShots(next);
  };

  const saveShots = async (): Promise<boolean> => {
    if (!pid) return false;
    setShotSaving(true);
    try {
      const res = await api.saveStoryboard(pid, {
        base_revision: baseRevision,
        command_id: makeCommandId(),
        shots,
      });
      setShots(res.storyboard.shots);
      setBaseRevision(res.revision);
      setCleanSnapshot(JSON.stringify(res.storyboard.shots));
      histRef.current = { past: [], future: [] };
      setErrText('');
      message.success(`分镜已保存到 SQLite（revision=${res.revision}，镜头 ${res.storyboard.shots.length} 个）`);
      return true;
    } catch (err) {
      showErr(err);
      return false;
    } finally {
      setShotSaving(false);
    }
  };

  const shotGlobal = useMemo(() => computeShotGlobalRanges(shots, fpsNum, fpsDen), [shots, fpsNum, fpsDen]);

  // ---------- 2. 整片总时间轴预览 ----------
  const [cursorUs, setCursorUs] = useState<number>(0);
  const [playing, setPlaying] = useState<boolean>(false);
  const [previewBundle, setPreviewBundle] = useState<{
    sceneId: string;
    def: SceneDefinition;
    events: EvalTimelineEvent[];
    cues: SubtitleCueData[];
    chars: Record<string, CharacterDefinition>;
    emaps: Record<string, ExpressionMapping[]>;
    anchors: Record<string, number>;
  } | null>(null);

  const located = useMemo(() => locateGlobalTimeUs(cursorUs, shotGlobal.ranges, fpsNum, fpsDen), [cursorUs, shotGlobal.ranges, fpsNum, fpsDen]);
  const activeShot = located.shotIndex >= 0 ? shots[located.shotIndex] : null;
  const activeLocalUs = located.localTimeUs;

  useEffect(() => {
    if (!pid || !activeShot) { setPreviewBundle(null); return; }
    const sid = activeShot.scene_id;
    let cancelled = false;
    (async () => {
      try {
        const def = await api.getScene(pid, sid);
        let events: TimelineEventData[] = [];
        try { events = (await api.getSceneTimeline(pid, sid)).events; } catch { /* 静态场景 */ }
        let cues: SubtitleCueData[] = [];
        let anchors: Record<string, number> = {};
        try { cues = (await api.getSubtitleTrack(pid, sid)).cues; } catch { /* 无字幕轨 */ }
        try {
          const at: AudioTrackView = await api.getAudioTrack(pid, sid);
          for (const c of at.clips) anchors[c.clip_instance_id] = Number(c.start_us);
        } catch { /* 无音频轨 */ }
        const charIds = Array.from(new Set(def.nodes.filter((n) => n.character_id).map((n) => n.character_id!)));
        const chars: Record<string, CharacterDefinition> = {};
        const emaps: Record<string, ExpressionMapping[]> = {};
        await Promise.all(charIds.map(async (cid) => {
          try { chars[cid] = await api.getCharacter(pid, cid); } catch { /* 缺失角色跳过 */ }
          try { emaps[cid] = (await api.getExpressionMap(pid, cid)).expressions; } catch { /* 无表情映射 */ }
        }));
        if (cancelled) return;
        setPreviewBundle({
          sceneId: sid, def, events: events as unknown as EvalTimelineEvent[], cues, chars, emaps, anchors,
        });
      } catch (err) {
        if (!cancelled) showErr(err);
      }
    })();
    return () => { cancelled = true; };
  }, [pid, activeShot?.scene_id, activeShot?.shot_id, api, showErr]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!playing || subTab !== 'timeline') return;
    let raf = 0;
    let lastTs: number | null = null;
    const step = (ts: number) => {
      if (lastTs == null) lastTs = ts;
      const dt = ts - lastTs;
      lastTs = ts;
      setCursorUs((prev) => {
        const next = prev + Math.round((dt * 1000) * (1_000_000 / 1_000_000));
        if (next >= shotGlobal.totalDurationUs) { setPlaying(false); return Math.max(0, shotGlobal.totalDurationUs - 1); }
        return next;
      });
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [playing, subTab, shotGlobal.totalDurationUs]);

  // ---------- 3. FFmpeg 配置与真实自检 ----------
  const [ffConfig, setFfConfig] = useState<FfmpegMachineConfigData | null>(null);
  const [ffPathInput, setFfPathInput] = useState<string>('');
  const [ffCandidates, setFfCandidates] = useState<FfmpegCandidateItemData[]>([]);
  const [ffCandidatePick, setFfCandidatePick] = useState<string | undefined>(undefined);
  const [ffBusy, setFfBusy] = useState<boolean>(false);
  const [ffReport, setFfReport] = useState<FfmpegCapabilityReportData | null>(null);
  const [hwSettings, setHwSettings] = useState<HardwareAccelerationSettings | null>(null);
  const [hwSaving, setHwSaving] = useState<boolean>(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const cfg = await api.getFfmpegConfig();
        if (!cancelled) {
          setFfConfig(cfg);
          setFfPathInput(cfg.ffmpeg_path ?? '');
        }
      } catch (err) { if (!cancelled) showErr(err); }
      try {
        const hw = await api.getHardwareSettings();
        if (!cancelled) setHwSettings(hw);
      } catch { /* 硬件设置读取失败不阻断 */ }
      try {
        const cand = await api.getFfmpegCandidates();
        if (!cancelled) setFfCandidates(cand.candidates);
      } catch { /* 候选失败不阻断 */ }
    })();
    return () => { cancelled = true; };
  }, [api, showErr]);

  const refreshCandidates = async () => {
    try {
      const dir = ffPathInput.trim();
      const cand = await api.getFfmpegCandidates(dir || undefined);
      setFfCandidates(cand.candidates);
      if (cand.candidates.length === 0) message.info('未找到候选 ffmpeg.exe（请直接粘贴 ffmpeg.exe 完整路径）');
    } catch (err) { showErr(err); }
  };

  const saveFfConfigOnly = async (): Promise<boolean> => {
    setFfBusy(true);
    try {
      const saved = await api.saveFfmpegConfig({ ffmpeg_path: ffPathInput.trim() || null });
      setFfConfig(saved);
      setFfPathInput(saved.ffmpeg_path ?? '');
      setErrText('');
      message.success(saved.ffmpeg_path ? 'FFmpeg 路径已保存到机器级配置 app.db' : '已清空自定义 FFmpeg 路径');
      return true;
    } catch (err) {
      showErr(err);
      return false;
    } finally {
      setFfBusy(false);
    }
  };

  const probeFfmpegNow = async () => {
    setFfBusy(true);
    try {
      const saved = await api.saveFfmpegConfig({ ffmpeg_path: ffPathInput.trim() || null });
      setFfConfig(saved);
      setFfPathInput(saved.ffmpeg_path ?? '');
      // 若路径留空则走 app.db（已清空）/环境变量/PATH 解析；若刚保存路径则传同一 explicit_path 强制实测
      const rep = await api.probeFfmpeg({
        ffmpeg_path: saved.ffmpeg_path,
        video_encoder_mode: hwSettings?.video_encoder_mode ?? 'auto',
      });
      setFfReport(rep);
      setErrText('');
      message.success('FFmpeg 自检完成（已真实试编码 4 种编码器）');
    } catch (err) {
      showErr(err);
    } finally {
      setFfBusy(false);
    }
  };

  const changeHwEncoderMode = async (mode: 'auto' | 'cpu' | 'hardware') => {
    if (!hwSettings) return;
    setHwSaving(true);
    try {
      const saved = await api.saveHardwareSettings({ ...hwSettings, video_encoder_mode: mode });
      setHwSettings(saved);
      setErrText('');
      message.success(`编码器模式已保存：${saved.video_encoder_mode}`);
    } catch (err) { showErr(err); } finally { setHwSaving(false); }
  };

  // ---------- 4. 导出预检、启动、进度、取消、核验与历史 ----------
  const [outDir, setOutDir] = useState<string>('');
  const [filename, setFilename] = useState<string>('output_stage7');
  const [expWidth, setExpWidth] = useState<number | null>(null);
  const [expHeight, setExpHeight] = useState<number | null>(null);
  const [crf, setCrf] = useState<number>(23);
  const [includeAudio, setIncludeAudio] = useState<boolean>(true);
  const [burnSubs, setBurnSubs] = useState<boolean>(true);
  const [overwrite, setOverwrite] = useState<boolean>(false);
  const [expEncoderMode, setExpEncoderMode] = useState<'follow' | 'auto' | 'cpu' | 'hardware'>('follow');
  const [preflightReport, setPreflightReport] = useState<ExportPreflightReportData | null>(null);
  const [preflightBusy, setPreflightBusy] = useState<boolean>(false);

  const [jobs, setJobs] = useState<ExportJobViewData[]>([]);
  const [jobsTotal, setJobsTotal] = useState<number>(0);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [activeJob, setActiveJob] = useState<ExportJobViewData | null>(null);
  const [startBusy, setStartBusy] = useState<boolean>(false);
  const [verifyMap, setVerifyMap] = useState<Record<string, ExportVerifyResultData>>({});
  const [lastVerifyEid, setLastVerifyEid] = useState<string | null>(null);

  const refreshJobs = useCallback(async () => {
    if (!pid) { setJobs([]); setJobsTotal(0); return; }
    try {
      const res = await api.listExportJobs(pid, 50, 0);
      setJobs(res.items);
      setJobsTotal(res.total);
      // 页面重载/切回时若有活动任务则接管轮询
      const running = res.items.find((j) => j.status === 'pending' || j.status === 'running');
      if (running) {
        setActiveJobId(running.export_id);
        setActiveJob(running);
      }
    } catch (err) { showErr(err); }
  }, [pid, api, showErr]);

  useEffect(() => {
    void refreshJobs();
  }, [refreshJobs]);

  // 仅在有活动任务且页面激活时 500ms 轮询（只读，绝不写库）
  useEffect(() => {
    if (!pid || !activeJobId || !isActive) return;
    let stopped = false;
    const poll = async () => {
      try {
        const j = await api.getExportJob(pid, activeJobId);
        if (stopped) return;
        setActiveJob(j);
        if (j.status === 'succeeded' || j.status === 'failed' || j.status === 'cancelled') {
          setActiveJobId(null);
          await refreshJobs();
        }
      } catch (err) {
        if (!stopped) showErr(err);
      }
    };
    const timer = window.setInterval(() => { void poll(); }, 500);
    void poll();
    return () => { stopped = true; window.clearInterval(timer); };
  }, [pid, activeJobId, isActive, api, refreshJobs, showErr]);

  const buildExportOptions = useCallback((): ExportOptionsData => ({
    output_dir: outDir.trim(),
    filename: filename.trim() || 'output_stage7',
    width: expWidth != null && expWidth > 0 ? expWidth : null,
    height: expHeight != null && expHeight > 0 ? expHeight : null,
    crf,
    include_audio: includeAudio,
    burn_subtitles: burnSubs,
    overwrite_existing: overwrite,
    video_encoder_mode: expEncoderMode === 'follow' ? null : expEncoderMode,
  }), [outDir, filename, expWidth, expHeight, crf, includeAudio, burnSubs, overwrite, expEncoderMode]);

  const runPreflight = async (): Promise<boolean> => {
    if (!pid) return false;
    if (!outDir.trim()) {
      setPreflightReport(null);
      setErrText('[EXPORT_DIR_FORBIDDEN] 请先填写输出目录（output_dir 不能为空）');
      return false;
    }
    setPreflightBusy(true);
    try {
      const rep = await api.preflightExport(pid, buildExportOptions());
      setPreflightReport(rep);
      setErrText('');
      return rep.can_export;
    } catch (err) {
      showErr(err);
      // 422 参数非法时把预检状态明确标记为不可用
      setPreflightReport(null);
      return false;
    } finally {
      setPreflightBusy(false);
    }
  };

  const startExportNow = async () => {
    if (!pid) return;
    setStartBusy(true);
    try {
      const job = await api.startExport(pid, buildExportOptions());
      setActiveJob(job);
      setActiveJobId(job.export_id);
      setErrText('');
      await refreshJobs();
      message.success(`已启动导出任务 ${job.export_id}（后台执行，可离开页面但关闭项目需先取消）`);
    } catch (err) {
      showErr(err);
      // 启动失败时刷新预检与历史，保证按钮状态一致
      try {
        if (outDir.trim()) setPreflightReport(await api.preflightExport(pid, buildExportOptions()));
      } catch { /* 忽略二次预检失败 */ }
    } finally {
      setStartBusy(false);
    }
  };

  const cancelJob = async (exportId: string) => {
    if (!pid) return;
    try {
      const j = await api.cancelExport(pid, exportId);
      setActiveJob((prev) => (prev && prev.export_id === exportId ? j : prev));
      await refreshJobs();
      message.info(`已请求取消导出任务 ${exportId}（等待子进程退出并转为 cancelled）`);
    } catch (err) { showErr(err); }
  };

  const verifyJob = async (exportId: string) => {
    if (!pid) return;
    try {
      const r = await api.verifyExportJob(pid, exportId);
      setVerifyMap((m) => ({ ...m, [exportId]: r }));
      setLastVerifyEid(exportId);
      setErrText('');
    } catch (err) { showErr(err); }
  };

  const activeProgressJob = activeJob && (activeJobId === activeJob.export_id || activeJob.status === 'pending' || activeJob.status === 'running') ? activeJob : null;
  const progressView = computeEncoderProgressView(activeProgressJob ?? jobs[0] ?? null);
  const preflightSummary = useMemo(() => summarizePreflightIssues(preflightReport), [preflightReport]);
  const lastSuccessJob = useMemo(() => jobs.find((j) => j.status === 'succeeded') ?? null, [jobs]);
  const displayResultJob = (activeJob && activeJob.status === 'succeeded' ? activeJob : null) ?? lastSuccessJob;

  const lastVerify = lastVerifyEid ? verifyMap[lastVerifyEid] : null;
  const curFrameIdx = shotGlobal.totalFrames > 0
    ? Math.min(shotGlobal.totalFrames - 1, Math.max(0, Math.floor((cursorUs * fpsNum) / (1_000_000 * fpsDen))))
    : 0;

  const shotsColumns = [
    {
      title: '顺序',
      key: 'order',
      width: 150,
      render: (_: unknown, s: StoryboardShotData, idx: number) => (
        <Space size={4}>
          <span>{idx + 1}</span>
          <Button size="small" disabled={idx === 0} onClick={() => moveShot(idx, -1)} data-testid={`storyboard-move-up-${s.shot_id}`}>上移</Button>
          <Button size="small" disabled={idx === shots.length - 1} onClick={() => moveShot(idx, 1)} data-testid={`storyboard-move-down-${s.shot_id}`}>下移</Button>
        </Space>
      ),
    },
    {
      title: '场景名称',
      key: 'scene',
      width: 150,
      render: (_: unknown, s: StoryboardShotData) => (
        <span>{sceneNameById[s.scene_id] ?? s.scene_id}<div style={{ fontSize: 11, color: '#888' }}>可用上限 {((sceneAvailUs[s.scene_id] ?? 0) / 1e6).toFixed(2)}s · 钉住时间轴 r{s.scene_timeline_revision}</div></span>
      ),
    },
    {
      title: '入点秒数',
      key: 'trim',
      width: 110,
      render: (_: unknown, s: StoryboardShotData) => (
        <InputNumber
          size="small" min={0} step={0.1} precision={3}
          value={Number((s.trim_start_us / 1e6).toFixed(3))}
          onChange={(v) => {
            const us = Math.max(0, Math.round(Number(v ?? 0) * 1e6));
            applyDraftShots(shots.map((it) => it.shot_id === s.shot_id ? { ...it, trim_start_us: us } : it));
          }}
          data-testid={`shot-trim-input-${s.shot_id}`}
        />
      ),
    },
    {
      title: '时长秒数',
      key: 'dur',
      width: 110,
      render: (_: unknown, s: StoryboardShotData) => (
        <InputNumber
          size="small" min={0.001} step={0.1} precision={3}
          value={Number((s.duration_us / 1e6).toFixed(3))}
          onChange={(v) => {
            const us = Math.max(1, Math.round(Number(v ?? 0) * 1e6));
            applyDraftShots(shots.map((it) => {
              if (it.shot_id !== s.shot_id) return it;
              return { ...it, duration_us: us, fade_in_us: Math.min(it.fade_in_us, Math.floor(us / 2)), fade_out_us: Math.min(it.fade_out_us, us - Math.min(it.fade_in_us, Math.floor(us / 2))) };
            }));
          }}
          data-testid={`shot-duration-input-${s.shot_id}`}
        />
      ),
    },
    {
      title: '淡入 / 淡出秒数',
      key: 'fade',
      width: 190,
      render: (_: unknown, s: StoryboardShotData) => (
        <Space size={4}>
          <InputNumber
            size="small" min={0} step={0.1} precision={3} style={{ width: 86 }}
            placeholder="淡入"
            value={Number((s.fade_in_us / 1e6).toFixed(3))}
            onChange={(v) => {
              const us = Math.max(0, Math.round(Number(v ?? 0) * 1e6));
              applyDraftShots(shots.map((it) => it.shot_id === s.shot_id ? { ...it, fade_in_us: us } : it));
            }}
            data-testid={`shot-fadein-${s.shot_id}`}
          />
          <InputNumber
            size="small" min={0} step={0.1} precision={3} style={{ width: 86 }}
            placeholder="淡出"
            value={Number((s.fade_out_us / 1e6).toFixed(3))}
            onChange={(v) => {
              const us = Math.max(0, Math.round(Number(v ?? 0) * 1e6));
              applyDraftShots(shots.map((it) => it.shot_id === s.shot_id ? { ...it, fade_out_us: us } : it));
            }}
            data-testid={`shot-fadeout-${s.shot_id}`}
          />
        </Space>
      ),
    },
    {
      title: '整片起止区间',
      key: 'range',
      width: 175,
      render: (_: unknown, s: StoryboardShotData) => {
        const r = shotGlobal.ranges.find((x) => x.shot_id === s.shot_id);
        if (!r) return '-';
        return <span>{(r.global_start_us / 1e6).toFixed(3)}s ~ {(r.global_end_us / 1e6).toFixed(3)}s<div style={{ fontSize: 11, color: '#888' }}>{r.frame_count} 帧</div></span>;
      },
    },
    {
      title: '操作',
      key: 'ops',
      width: 80,
      render: (_: unknown, s: StoryboardShotData) => (
        <Button size="small" danger onClick={() => applyDraftShots(shots.filter((it) => it.shot_id !== s.shot_id))} data-testid={`storyboard-remove-${s.shot_id}`}>删除</Button>
      ),
    },
  ];

  const jobsColumns = [
    { title: '创建时间', dataIndex: 'created_at', key: 'created_at', width: 175, render: (v: string) => v.replace('T', ' ').slice(0, 19) },
    {
      title: '状态', key: 'status', width: 100,
      render: (_: unknown, j: ExportJobViewData) => {
        const color = j.status === 'succeeded' ? 'green' : j.status === 'failed' ? 'red' : j.status === 'cancelled' ? 'default' : 'blue';
        return <Tag color={color} data-testid={`export-job-status-${j.export_id}`}>{j.status}</Tag>;
      },
    },
    {
      title: '分辨率 / 编码器', key: 'enc', width: 165,
      render: (_: unknown, j: ExportJobViewData) => (
        <span>{j.requested_options.width ?? '自动'}×{j.requested_options.height ?? '自动'} · {j.selected_encoder ?? '-'}<div style={{ fontSize: 11, color: '#888' }}>{j.used_fallback ? 'used_fallback=true' : 'used_fallback=false'}</div></span>
      ),
    },
    { title: '时长 (s)', key: 'dur', width: 105, render: (_: unknown, j: ExportJobViewData) => ((j.container_duration_us || j.video_duration_us) / 1e6).toFixed(3) },
    { title: '文件 sha256 摘要', key: 'sha', width: 145, render: (_: unknown, j: ExportJobViewData) => (j.file_sha256 ? `${j.file_sha256.slice(0, 16)}…` : '-') },
    { title: '错误信息', key: 'err', render: (_: unknown, j: ExportJobViewData) => (j.error_message ? `${j.error_code ? `[${j.error_code}] ` : ''}${j.error_message.slice(0, 120)}` : '-') },
    {
      title: '操作', key: 'ops', width: 160,
      render: (_: unknown, j: ExportJobViewData) => (
        <Space size={4} wrap>
          <Button size="small" onClick={() => void verifyJob(j.export_id)} data-testid={`export-verify-${j.export_id}`}>核验</Button>
          {(j.status === 'pending' || j.status === 'running') && (
            <Button size="small" danger onClick={() => void cancelJob(j.export_id)} data-testid={`export-cancel-${j.export_id}`}>取消</Button>
          )}
        </Space>
      ),
    },
  ];

  const sceneOptions = scenes.map((s) => ({ value: s.scene_id, label: `${s.name}（可用 ${((sceneAvailUs[s.scene_id] ?? 0) / 1e6).toFixed(2)} 秒）` }));

  return (
    <div style={{ width: '100%' }} data-testid="video-production-page">
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <Typography.Title level={4} style={{ margin: 0 }}>视频制作</Typography.Title>
          <Space>
            <Tag color={project ? 'blue' : 'default'}>{project ? `当前项目：${project.name}（${project.id.slice(-6)}）` : '未打开项目'}</Tag>
            <Tag>分镜 revision={baseRevision}</Tag>
          </Space>
        </div>

        <Alert
          type="info"
          showIcon
          message="视频制作边界说明"
          description="分镜与导出记录均持久化在项目 SQLite（DB v7）；字幕使用项目已登记字体光栅器烧入画面、缺字体直接阻断绝不替换；外部硬件编码器（NVENC/QSV/AMF）只有真实 1 帧试编码自检通过后才选用，未通过设备明确回退 CPU libx264，不伪造独显加速；FFmpeg 仅引用外部路径，绝不复制或打包二进制。"
        />

        {errText && (
          <Alert
            type="error"
            showIcon
            closable
            onClose={() => setErrText('')}
            message="操作未执行或业务检查未通过"
            description={<div data-testid="video-error-alert" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{errText}</div>}
          />
        )}

        <Tabs
          activeKey={subTab}
          onChange={(k) => { setSubTab(k); setErrText(''); }}
          items={[
            {
              key: 'shots',
              label: <span data-testid="video-sub-tab-shots">分镜镜头串联</span>,
              children: (
                <div data-testid="storyboard-panel">
                  {!project ? (
                    <Alert type="warning" showIcon message="请先打开项目" description="新建或打开一个项目后即可串联分镜镜头；FFmpeg 自检面板无需项目即可使用。" />
                  ) : (
                    <Card
                      size="small"
                      title="分镜镜头串联（保存写入 SQLite video_storyboards）"
                      extra={
                        <Space wrap>
                          <Select
                            style={{ minWidth: 260 }} placeholder="选择场景（默认取第一个场景）" value={pickSceneId} onChange={setPickSceneId}
                            options={sceneOptions} showSearch optionFilterProp="label" data-testid="storyboard-scene-select"
                          />
                          <Button type="primary" onClick={addShot} data-testid="storyboard-add-shot-btn">添加镜头到末尾</Button>
                        </Space>
                      }
                    >
                      <Space direction="vertical" size={10} style={{ width: '100%' }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                          <div data-testid="storyboard-draft-summary">
                            草稿镜头数 {shots.length} 个 · 整片总时长 {formatDurationUs(shotGlobal.totalDurationUs)} · 预估 {shotGlobal.totalFrames} 帧 · 已保存基准 revision {baseRevision}
                            {storyboardLoaded ? '' : '（载入中…）'}
                          </div>
                          {shotsDirty
                            ? <Tag color="orange" data-testid="storyboard-dirty-tag">分镜未保存更改</Tag>
                            : <Tag color="green" data-testid="storyboard-clean-tag">分镜草稿已保存</Tag>}
                        </div>
                        <Space wrap>
                          <Button type="primary" loading={shotSaving} onClick={() => void saveShots()} data-testid="save-storyboard-btn">保存分镜</Button>
                          <Button disabled={histRef.current.past.length === 0} onClick={undoShots} data-testid="storyboard-undo-btn">撤销</Button>
                          <Button disabled={histRef.current.future.length === 0} onClick={redoShots} data-testid="storyboard-redo-btn">重做</Button>
                          {shotsDirty && <Typography.Text type="warning" style={{ fontSize: 12 }}>提示：预检与导出使用 SQLite 已保存分镜，请先点击「保存分镜」。</Typography.Text>}
                        </Space>
                        <Table<StoryboardShotData>
                          size="small" rowKey="shot_id" columns={shotsColumns} dataSource={shots}
                          pagination={false} data-testid="storyboard-shots-table" scroll={{ x: 1040 }}
                        />
                      </Space>
                    </Card>
                  )}
                </div>
              ),
            },
            {
              key: 'timeline',
              label: <span data-testid="video-sub-tab-timeline">整片总时间轴与预览</span>,
              children: (
                <div data-testid="storyboard-timeline-panel">
                  {!project || shotGlobal.ranges.length === 0 ? (
                    <Empty description={!project ? '请先打开项目' : '已保存分镜暂无镜头：请先在「分镜镜头串联」添加并保存分镜'} />
                  ) : (
                    <Card size="small" title={`整片总时间轴（${shotGlobal.ranges.length} 个镜头 · 总时长 ${formatDurationUs(shotGlobal.totalDurationUs)} · 共 ${shotGlobal.totalFrames} 帧）`}>
                      <Space direction="vertical" size={12} style={{ width: '100%' }}>
                        <div style={{ display: 'flex', width: '100%', height: 58, border: '1px solid #d9d9d9', borderRadius: 6, overflow: 'hidden' }}>
                          {shotGlobal.ranges.map((r, i) => (
                            <div
                              key={r.shot_id}
                              data-testid={`timeline-shot-segment-${r.shot_id}`}
                              onClick={() => { setPlaying(false); setCursorUs(r.global_start_us); }}
                              style={{
                                width: `${shotGlobal.totalDurationUs > 0 ? (r.duration_us / shotGlobal.totalDurationUs) * 100 : 0}%`,
                                background: SHOT_COLORS[i % SHOT_COLORS.length], color: '#fff', cursor: 'pointer',
                                padding: '6px 8px', borderRight: '2px solid #fff', overflow: 'hidden', fontSize: 12,
                                outline: located.shotIndex === i ? '3px solid #000 inset' : undefined,
                              }}
                            >
                              镜头 {i + 1} · {sceneNameById[r.scene_id] ?? r.scene_id} · {(r.duration_us / 1e6).toFixed(2)}s
                            </div>
                          ))}
                        </div>
                        <div data-testid="master-cursor-text">
                          整片游标 time_us = {located.globalClampedUs} μs（游标输入 {cursorUs}）· 当前帧 {curFrameIdx + 1} / {shotGlobal.totalFrames}（0 起帧号 {curFrameIdx}）· 总时长 {formatDurationUs(shotGlobal.totalDurationUs)}
                        </div>
                        <div data-testid="local_time_text">
                          {activeShot
                            ? `当前镜头 ${located.shotIndex + 1}：${sceneNameById[activeShot.scene_id] ?? activeShot.scene_id}（${activeShot.scene_id.slice(-6)}）· 局部 local_time_us = ${activeLocalUs} μs`
                            : '未选中镜头'}
                        </div>
                        <div data-testid="master-time-slider">
                          <Slider
                            min={0} max={Math.max(1, shotGlobal.totalDurationUs - 1)} step={Math.max(1, Math.round(1_000_000 / fpsNum))}
                            value={Math.min(cursorUs, Math.max(0, shotGlobal.totalDurationUs - 1))}
                            onChange={(v) => { setPlaying(false); setCursorUs(v); }}
                          />
                        </div>
                        <Space wrap>
                          <Button onClick={() => { setPlaying(false); setCursorUs(Math.max(0, computeMasterFrameTimeUs(Math.max(0, curFrameIdx - 1), fpsNum, fpsDen))); }} data-testid="master-prev-frame-btn">-1帧</Button>
                          <Button onClick={() => { setPlaying(false); setCursorUs(Math.min(Math.max(0, shotGlobal.totalDurationUs - 1), computeMasterFrameTimeUs(Math.min(shotGlobal.totalFrames - 1, curFrameIdx + 1), fpsNum, fpsDen))); }} data-testid="master-next-frame-btn">+1帧</Button>
                          <Button type="primary" onClick={() => setPlaying((p) => !p)} data-testid="master-play-btn">{playing ? '暂停' : '播放'}</Button>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>预览仅改本地游标，不写入数据库。</Typography.Text>
                        </Space>
                        <div data-testid="master-frame-preview-canvas" style={{ border: '1px solid #e5e7eb', borderRadius: 6, padding: 8, background: '#fafafa', minHeight: 240 }}>
                          {!previewBundle ? (
                            <Spin tip="加载当前镜头预览…" />
                          ) : previewBundle.sceneId !== activeShot?.scene_id ? (
                            <Spin tip="切换镜头预览…" />
                          ) : (
                            <ScenePreviewKonva
                              api={api}
                              projectId={project.id}
                              sceneId={previewBundle.def.id}
                              width={previewBundle.def.width}
                              height={previewBundle.def.height}
                              bgColor={previewBundle.def.background_color}
                              camera={previewBundle.def.camera}
                              nodes={previewBundle.def.nodes}
                              charactersById={previewBundle.chars}
                              expressionMapsByChar={previewBundle.emaps}
                              timelineEvents={previewBundle.events}
                              media={{ ...project.settings, width: previewBundle.def.width, height: previewBundle.def.height }}
                              previewTimeUs={activeLocalUs}
                              useTimelinePreview={true}
                              interactive={false}
                              stageWidth={720}
                              stageHeight={405}
                              projectFonts={projectFonts}
                              subtitleCues={previewBundle.cues}
                              audioAnchorStartsUs={previewBundle.anchors}
                            />
                          )}
                        </div>
                      </Space>
                    </Card>
                  )}
                </div>
              ),
            },
            {
              key: 'ffmpeg',
              label: <span data-testid="video-sub-tab-ffmpeg">FFmpeg 与编码器自检</span>,
              children: (
                <div data-testid="ffmpeg-config-panel">
                  <Card size="small" title="FFmpeg 路径配置（机器级 app.db KV，仅引用不复制）与真实 1 帧编码自检">
                    <Space direction="vertical" size={12} style={{ width: '100%' }}>
                      <Space wrap style={{ width: '100%' }}>
                        <Input
                          style={{ width: 520 }} placeholder="粘贴完整 ffmpeg.exe 绝对路径（留空则按 DVDS_FFMPEG_PATH / PATH 解析）"
                          value={ffPathInput} onChange={(e) => setFfPathInput(e.target.value)}
                          data-testid="ffmpeg-path-input"
                        />
                        <Button onClick={() => void refreshCandidates()}>刷新候选</Button>
                        <Select
                          style={{ width: 380 }} placeholder="填入候选路径" value={ffCandidatePick}
                          onChange={(v) => { setFfCandidatePick(v); setFfPathInput(v); }}
                          options={ffCandidates.map((c) => ({ value: c.path, label: `[${c.source}] ${c.path}` }))}
                          data-testid="ffmpeg-candidates-select"
                        />
                        <Button loading={ffBusy} onClick={() => void saveFfConfigOnly()} data-testid="ffmpeg-save-config-btn">保存配置</Button>
                        <Button type="primary" loading={ffBusy} onClick={() => void probeFfmpegNow()} data-testid="ffmpeg-probe-btn">保存并运行自检</Button>
                      </Space>
                      <Space wrap>
                        <span>机器编码器模式（HardwareAccelerationSettings.video_encoder_mode）：</span>
                        <Select
                          style={{ width: 200 }} value={hwSettings?.video_encoder_mode ?? 'auto'} loading={hwSaving}
                          onChange={(v) => void changeHwEncoderMode(v)}
                          options={[
                            { value: 'auto', label: 'auto（自动择优，自检通过才用硬编）' },
                            { value: 'cpu', label: 'cpu（强制 CPU libx264）' },
                            { value: 'hardware', label: 'hardware（优先硬件编码器）' },
                          ]}
                          data-testid="video-encoder-mode-select"
                        />
                        <span style={{ fontSize: 12, color: '#666' }}>当前模式已保存：{hwSettings?.video_encoder_mode ?? '-'}；当前 app.db 配置：{ffConfig?.ffmpeg_path ?? '未设置'}</span>
                      </Space>

                      {ffReport && (
                        <Card size="small" type="inner" title="FFmpeg 自检报告（真实命令行试编码结果）" style={{ background: '#fcfcfd' }}>
                          <Space direction="vertical" size={10} style={{ width: '100%' }} data-testid="ffmpeg-probe-report">
                            <div>FFmpeg 版本：<b>{ffReport.version_line}</b></div>
                            <div>有效路径：{ffReport.ffmpeg_path} · AAC 编码器列表：{String(ffReport.aac_listed)} · MP3 解码器列表：{String(ffReport.mp3_decoder_listed)} · 自检耗时 {ffReport.probed_duration_ms.toFixed(0)} ms</div>
                            <table style={{ borderCollapse: 'collapse', width: '100%' }}>
                              <thead>
                                <tr style={{ background: '#f0f2f5' }}>
                                  <th style={{ textAlign: 'left', padding: 6, border: '1px solid #e8e8e8' }}>编码器</th>
                                  <th style={{ textAlign: 'left', padding: 6, border: '1px solid #e8e8e8' }}>列表中存在 listed_in_ffmpeg</th>
                                  <th style={{ textAlign: 'left', padding: 6, border: '1px solid #e8e8e8' }}>1 帧试编码自检 one_frame_self_check_passed</th>
                                  <th style={{ textAlign: 'left', padding: 6, border: '1px solid #e8e8e8' }}>备注原因</th>
                                </tr>
                              </thead>
                              <tbody>
                                {ENCODER_ORDER.map((enc) => {
                                  const p = ffReport.probes.find((x) => x.encoder === enc);
                                  return (
                                    <tr key={enc} data-testid={`encoder-probe-row-${enc}`}>
                                      <td style={{ padding: 6, border: '1px solid #e8e8e8' }}>{enc}</td>
                                      <td style={{ padding: 6, border: '1px solid #e8e8e8' }}>{String(p?.listed_in_ffmpeg ?? false)}</td>
                                      <td style={{ padding: 6, border: '1px solid #e8e8e8' }}>{String(p?.one_frame_self_check_passed ?? false)}</td>
                                      <td style={{ padding: 6, border: '1px solid #e8e8e8' }}>{p?.note ?? '未探测'}</td>
                                    </tr>
                                  );
                                })}
                              </tbody>
                            </table>
                            <Alert
                              type={ffReport.selection.used_fallback ? 'warning' : 'success'} showIcon
                              message="编码器选择决策"
                              description={
                                <div data-testid="encoder-selection-decision">
                                  selected_encoder={ffReport.selection.selected_encoder} · used_fallback={String(ffReport.selection.used_fallback)} · pixel_format={ffReport.selection.pixel_format} · color_matrix={ffReport.selection.color_matrix}
                                  <div>原因：{ffReport.selection.reason}</div>
                                </div>
                              }
                            />
                          </Space>
                        </Card>
                      )}
                    </Space>
                  </Card>
                </div>
              ),
            },
            {
              key: 'export',
              label: <span data-testid="video-sub-tab-export">导出任务与历史</span>,
              children: (
                <div data-testid="export-panel">
                  {!project ? (
                    <Alert type="warning" showIcon message="请先打开项目" description="导出预检与任务账本均绑定当前打开的项目 SQLite。" />
                  ) : (
                    <Space direction="vertical" size={12} style={{ width: '100%' }}>
                      <Card size="small" title="导出设置与预检（导出使用 SQLite 已保存分镜）">
                        <Space direction="vertical" size={10} style={{ width: '100%' }}>
                          <Space wrap style={{ width: '100%' }}>
                            <span>输出目录：</span>
                            <Input
                              style={{ width: 460 }} placeholder="填写项目源目录之外的绝对路径（建议先点预检看 suggested_output_dir）"
                              value={outDir} onChange={(e) => { setOutDir(e.target.value); }} data-testid="export-output-dir-input"
                            />
                            <Button size="small" onClick={() => { if (preflightReport?.suggested_output_dir) setOutDir(preflightReport.suggested_output_dir); else message.info('请先运行一次预检获取建议目录'); }}>填入建议目录</Button>
                          </Space>
                          <Space wrap>
                            <span>文件名：</span>
                            <Input style={{ width: 200 }} value={filename} onChange={(e) => setFilename(e.target.value)} data-testid="export-filename-input" />
                            <span>宽：</span>
                            <InputNumber min={64} max={3840} step={2} value={expWidth} onChange={(v) => setExpWidth(v == null ? null : Number(v))} placeholder={String(project.settings.width)} data-testid="export-width-input" />
                            <span>高：</span>
                            <InputNumber min={64} max={2160} step={2} value={expHeight} onChange={(v) => setExpHeight(v == null ? null : Number(v))} placeholder={String(project.settings.height)} data-testid="export-height-input" />
                            <span>CRF：</span>
                            <InputNumber min={0} max={51} value={crf} onChange={(v) => setCrf(Number(v ?? 23))} data-testid="export-crf-input" />
                          </Space>
                          <Space wrap size={16}>
                            <span>包含音频 <Switch checked={includeAudio} onChange={setIncludeAudio} data-testid="export-include-audio-switch" /></span>
                            <span>烧录字幕 <Switch checked={burnSubs} onChange={setBurnSubs} data-testid="export-burn-subtitles-switch" /></span>
                            <span>允许覆盖同名文件 <Switch checked={overwrite} onChange={setOverwrite} data-testid="export-overwrite-switch" /></span>
                            <span>编码器模式：
                              <Select
                                style={{ width: 210, marginLeft: 6 }} value={expEncoderMode} onChange={(v) => setExpEncoderMode(v)}
                                options={[
                                  { value: 'follow', label: '跟随全局设置' },
                                  { value: 'cpu', label: 'cpu（强制 CPU libx264）' },
                                  { value: 'auto', label: 'auto（自动择优）' },
                                  { value: 'hardware', label: 'hardware（优先硬件编码）' },
                                ]}
                                data-testid="export-encoder-mode-select"
                              />
                            </span>
                          </Space>
                          {preflightReport?.suggested_output_dir && (
                            <div style={{ fontSize: 12, color: '#666' }}>系统建议导出目录（可点击上方「填入建议目录」）：{preflightReport.suggested_output_dir}</div>
                          )}
                          <Space wrap>
                            <Button loading={preflightBusy} onClick={() => void runPreflight()} data-testid="export-preflight-btn">运行导出预检</Button>
                            <Button
                              type="primary" loading={startBusy}
                              disabled={!preflightSummary.canExport || activeJobId !== null || activeProgressJob !== null}
                              onClick={() => void startExportNow()} data-testid="export-start-btn"
                            >
                              开始导出
                            </Button>
                            <Button danger disabled={activeJobId === null} onClick={() => { if (activeJobId) void cancelJob(activeJobId); }} data-testid="export-cancel-btn">取消导出</Button>
                          </Space>

                          {preflightReport && (
                            <Card size="small" type="inner" data-testid="export-preflight-report" title="导出预检报告（只读零写库）">
                              <Space direction="vertical" size={6} style={{ width: '100%' }}>
                                <div data-testid="export-preflight-status">
                                  {preflightReport.can_export ? (
                                    <Tag color="green" style={{ fontSize: 14 }}>can_export=true（预检通过）</Tag>
                                  ) : (
                                    <Tag color="red" style={{ fontSize: 14 }}>can_export=false（预检未通过，已禁止导出）</Tag>
                                  )}
                                </div>
                                <div>
                                  计划总时长 {formatDurationUs(preflightReport.total_duration_us)} · 总帧数 {preflightReport.total_frames} · 输出分辨率 {preflightReport.width}×{preflightReport.height} · 选定编码器 {preflightReport.encoder_summary.selected_encoder}（used_fallback={String(preflightReport.encoder_summary.used_fallback)}）
                                </div>
                                <div data-testid="export-preflight-issues">
                                  {preflightReport.issues.length === 0 ? (
                                    <div>无错误或警告</div>
                                  ) : (
                                    preflightReport.issues.map((it, i) => (
                                      <div key={`${it.code}-${i}`} style={{ color: it.severity === 'error' ? '#cf1322' : '#d48806' }}>
                                        [{it.code}] ({it.severity}) {it.message}
                                      </div>
                                    ))
                                  )}
                                </div>
                              </Space>
                            </Card>
                          )}
                        </Space>
                      </Card>

                      <Card size="small" title="导出进度与最近结果">
                        <Space direction="vertical" size={8} style={{ width: '100%' }}>
                          <div data-testid="export-progress-bar">
                            <Progress percent={progressView.percent} status={activeJob?.status === 'failed' ? 'exception' : activeJob?.status === 'succeeded' ? 'success' : 'active'} />
                          </div>
                          <div data-testid="export-progress-text">{progressView.text}</div>
                          {displayResultJob && (
                            <Alert
                              type="success" showIcon message="最近一次成功导出结果"
                              description={
                                <Space direction="vertical" size={4} style={{ width: '100%' }}>
                                  <div data-testid="export-last-result">
                                    路径：{displayResultJob.output_path} · 大小：{displayResultJob.file_size_bytes ?? 0} bytes · sha256：{(displayResultJob.file_sha256 ?? '').slice(0, 16)}…
                                    · selected_encoder={displayResultJob.selected_encoder} · used_fallback={String(displayResultJob.used_fallback)}
                                    · video_duration_us={displayResultJob.video_duration_us} · container_duration_us={displayResultJob.container_duration_us}
                                  </div>
                                  <div>
                                    <Button size="small" onClick={() => void verifyJob(displayResultJob.export_id)}>核验此文件</Button>
                                  </div>
                                </Space>
                              }
                            />
                          )}
                          {lastVerify && (
                            <div data-testid="export-verify-result">
                              <Alert
                                type={lastVerify.sha256_matches && lastVerify.decode_self_check_passed ? 'success' : 'error'} showIcon
                                message={`sha256_matches=${String(lastVerify.sha256_matches)} · decode_ok=${String(lastVerify.decode_self_check_passed)}`}
                                description={`任务 ${lastVerify.export_id} · exists=${String(lastVerify.exists)} · 编码 ${lastVerify.video_codec ?? '-'} / 音频 ${lastVerify.audio_codec ?? '-'} · 尺寸 ${lastVerify.width ?? '-'}×${lastVerify.height ?? '-'} · ${lastVerify.message}`}
                              />
                            </div>
                          )}
                        </Space>
                      </Card>

                      <Card size="small" title={`导出历史记录（export_jobs 账本，共 ${jobsTotal} 条，当前显示最近 ${jobs.length} 条）`}>
                        <Table<ExportJobViewData>
                          size="small" rowKey="export_id" columns={jobsColumns} dataSource={jobs}
                          pagination={{ pageSize: 10, showSizeChanger: false }}
                          data-testid="export-jobs-table" scroll={{ x: 1150 }}
                        />
                      </Card>
                    </Space>
                  )}
                </div>
              ),
            },
          ]}
        />
      </Space>
    </div>
  );
}
