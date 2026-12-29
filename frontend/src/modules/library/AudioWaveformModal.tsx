import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Modal, Radio, Space, Tag, message } from 'antd';
import type { ApiClient } from '../../api/client.ts';
import type { AssetLibraryItem, AudioMetaView } from '../../api/types.ts';
import { AudioBufferLruCache, computePeakBuckets } from '../audio/audioModel.ts';

const decodedCache = new AudioBufferLruCache<AudioBuffer>(8);

function makeAudioContext(): AudioContext {
  const Ctor = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
  return new Ctor();
}

export default function AudioWaveformModal({
  api,
  projectId,
  item,
  onClose,
}: {
  api: ApiClient;
  projectId: string;
  item: AssetLibraryItem;
  onClose: () => void;
}) {
  const [meta, setMeta] = useState<AudioMetaView | null>(null);
  const [buffer, setBuffer] = useState<AudioBuffer | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [sourceTab, setSourceTab] = useState<'browser_decode' | 'backend_pcm'>('browser_decode');
  const [playing, setPlaying] = useState(false);
  const ctxRef = useRef<AudioContext | null>(null);
  const srcRef = useRef<AudioBufferSourceNode | null>(null);

  const stopPlayback = useCallback(() => {
    const s = srcRef.current;
    if (s) {
      try { s.stop(); } catch { /* 已停止 */ }
      try { s.disconnect(); } catch { /* 忽略 */ }
      srcRef.current = null;
    }
    setPlaying(false);
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setErrorText(null);
      try {
        const m = await api.getAudioMeta(projectId, item.asset_id, item.current_revision, 128);
        if (cancelled) return;
        setMeta(m);
        const cacheKey = `${projectId}:${item.asset_id}:${item.current_revision}`;
        let buf = decodedCache.get(cacheKey) ?? null;
        if (!buf) {
          const raw = await api.fetchAssetBinary(projectId, item.asset_id, item.current_revision);
          const ctx = ctxRef.current ?? makeAudioContext();
          ctxRef.current = ctx;
          buf = await ctx.decodeAudioData(raw.slice(0));
          decodedCache.set(cacheKey, buf);
        }
        if (cancelled) return;
        setBuffer(buf);
        setSourceTab('browser_decode');
      } catch (err) {
        if (!cancelled) setErrorText(`音频解码失败：${err instanceof Error ? err.message : String(err)}`);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
      stopPlayback();
      const ctx = ctxRef.current;
      ctxRef.current = null;
      if (ctx) void ctx.close();
    };
  }, [api, projectId, item.asset_id, item.current_revision, stopPlayback]);

  const handlePlay = async () => {
    if (!buffer) return;
    try {
      const ctx = ctxRef.current ?? makeAudioContext();
      ctxRef.current = ctx;
      if (ctx.state === 'suspended') await ctx.resume();
      stopPlayback();
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      src.connect(ctx.destination);
      srcRef.current = src;
      src.onended = () => {
        if (srcRef.current === src) {
          srcRef.current = null;
          setPlaying(false);
        }
      };
      src.start(0);
      setPlaying(true);
    } catch (err) {
      message.error(`播放失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const browserPeaks = (() => {
    if (!buffer) return [];
    const chans: Float32Array[] = [];
    for (let c = 0; c < buffer.numberOfChannels; c++) chans.push(buffer.getChannelData(c));
    return computePeakBuckets(chans, 128);
  })();
  const activePeaks = sourceTab === 'backend_pcm' && meta?.waveform_peaks?.length ? meta.waveform_peaks : browserPeaks;
  const maxPeak = activePeaks.length ? Math.max(...activePeaks) : 0;
  const nonzeroCount = activePeaks.filter((v) => v > 0.001).length;
  const waveformSourceLabel = sourceTab === 'backend_pcm' ? 'backend_pcm' : 'browser_decode';

  return (
    <Modal open title={`试听与波形：${item.name}`} onCancel={onClose} footer={null} width={680}>
      <div
        data-testid="audio-waveform-modal"
        data-asset-id={item.asset_id}
        data-format={meta?.format ?? ''}
        data-waveform-source={waveformSourceLabel}
        data-peak-max={maxPeak.toFixed(4)}
        data-peak-nonzero={nonzeroCount}
      >
        {loading && <p>正在读取并解码音频…</p>}
        {errorText && (
          <Alert
            type="warning"
            showIcon
            data-testid="audio-waveform-unavailable"
            message="波形不可用"
            description={errorText}
          />
        )}
        {!loading && !errorText && meta && buffer && (
          <Space direction="vertical" size={10} style={{ width: '100%' }}>
            <Space wrap>
              <Tag color="purple">{meta.format.toUpperCase()}</Tag>
              <span data-testid="audio-modal-duration">时长 {(meta.duration_us / 1_000_000).toFixed(3)} s（{meta.duration_us} µs）</span>
              <span>采样率 {meta.sample_rate} Hz</span>
              <span>声道 {meta.channels}</span>
            </Space>
            <div data-testid="audio-decoded-samples" data-samples={buffer.length} data-sample-rate={buffer.sampleRate} data-channels={buffer.numberOfChannels}>
              浏览器解码样本数：{buffer.length} 帧（sampleRate={buffer.sampleRate}Hz，channels={buffer.numberOfChannels}）
            </div>
            <Space wrap>
              <span>波形来源：</span>
              <Radio.Group
                size="small"
                value={sourceTab}
                onChange={(e) => setSourceTab(e.target.value as 'browser_decode' | 'backend_pcm')}
                data-testid="waveform-source-radio"
                options={[
                  { value: 'browser_decode', label: '浏览器 PCM 解码' },
                  ...(meta.waveform_peaks?.length ? [{ value: 'backend_pcm', label: '后端 PCM 波形' }] : []),
                ]}
              />
            </Space>
            <div style={{ background: '#0f172a', padding: '8px 12px', borderRadius: 6 }}>
              <svg width="612" height="120" viewBox="0 0 612 120" data-testid="audio-waveform-svg" data-nonzero={nonzeroCount} data-max-peak={maxPeak.toFixed(4)}>
                {activePeaks.map((p, i) => {
                  const w = 612 / activePeaks.length;
                  const h = Math.max(2, p * 108);
                  return (
                    <rect
                      key={i}
                      data-testid="waveform-bar"
                      x={i * w + 0.5}
                      y={(120 - h) / 2}
                      width={Math.max(1, w - 1.5)}
                      height={h}
                      fill={sourceTab === 'backend_pcm' ? '#38bdf8' : '#34d399'}
                    />
                  );
                })}
              </svg>
            </div>
            <Space>
              <Button type="primary" onClick={() => void handlePlay()} data-testid="audio-preview-play-btn">播放</Button>
              <Button onClick={stopPlayback} disabled={!playing} data-testid="audio-preview-stop-btn">停止</Button>
              <Tag color={playing ? 'green' : 'default'} data-testid="audio-play-state" data-playing={playing ? 'true' : 'false'}>
                {playing ? '播放中' : '未播放'}
              </Tag>
            </Space>
          </Space>
        )}
      </div>
    </Modal>
  );
}
