/**
 * 阶段 6-T3：模型与 AI 适配器配置面板（机器级配置，不依赖已打开项目）。
 * 只实现配置/启用开关/密钥加密存取/本地自检/Mock 体验与禁用桩拒绝展示，不调用任何真实外部模型。
 */
import { useCallback, useEffect, useState } from 'react';
import {
  Alert, Button, Card, Checkbox, Col, Input, InputNumber, Modal, Row, Select, Space, Switch, Table, Tag, Typography, message,
} from 'antd';
import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  AudioAdaptersStatusView,
  ImageGenerationResponse,
  ModelAdapterProfilePublic,
  ModelAdapterProfilePutRequest,
  ModelConnectionTestResult,
  ModelProfileListResponse,
  TextGenerationResponse,
} from '../../api/types.ts';

interface EditFormState {
  plugin_name: string;
  enabled: boolean;
  model_name: string;
  base_url: string;
  device: string;
  vram_budget_mb: number;
  allow_cpu_fallback: boolean;
  timeout_sec: number;
  seed: number;
  temperature: number;
  api_key_env_var: string;
  apiKey: string;
  clearApiKey: boolean;
}

function toPutBody(p: ModelAdapterProfilePublic, patch?: Partial<ModelAdapterProfilePutRequest>): ModelAdapterProfilePutRequest {
  return {
    plugin_name: p.plugin_name,
    enabled: p.enabled,
    model_name: p.model_name,
    base_url: p.base_url,
    device: p.device,
    vram_budget_mb: p.vram_budget_mb,
    allow_cpu_fallback: p.allow_cpu_fallback,
    timeout_sec: p.timeout_sec,
    seed: p.seed,
    temperature: p.temperature,
    api_key_env_var: p.api_key_env_var,
    api_key: null,
    clear_api_key: false,
    ...patch,
  };
}

export default function ModelAdaptersTab(props: { api: ApiClient }) {
  const { api } = props;
  const [overview, setOverview] = useState<ModelProfileListResponse | null>(null);
  const [audioStatus, setAudioStatus] = useState<AudioAdaptersStatusView | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [editProfile, setEditProfile] = useState<ModelAdapterProfilePublic | null>(null);
  const [form, setForm] = useState<EditFormState | null>(null);
  const [savingEdit, setSavingEdit] = useState(false);
  const [savedInfo, setSavedInfo] = useState<ModelAdapterProfilePublic | null>(null);
  const [editError, setEditError] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, ModelConnectionTestResult>>({});
  const [lastTest, setLastTest] = useState<ModelConnectionTestResult | null>(null);
  const [testingKey, setTestingKey] = useState<string | null>(null);

  const [textProfileKey, setTextProfileKey] = useState('text.mock_dsl');
  const [textPrompt, setTextPrompt] = useState('小明开心 持续0.5秒；小明右移100 持续0.6秒');
  const [textOut, setTextOut] = useState<TextGenerationResponse | null>(null);
  const [imageProfileKey, setImageProfileKey] = useState('image.mock');
  const [imagePrompt, setImagePrompt] = useState('蓝白像素风方块角色头像');
  const [imageOut, setImageOut] = useState<ImageGenerationResponse | null>(null);
  const [runError, setRunError] = useState<{ code: string; message: string } | null>(null);
  const [runningMock, setRunningMock] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const ov = await api.getModelAdaptersOverview();
      setOverview(ov);
      setLoadError(null);
      if (!ov.profiles.some((p) => p.profile_key === textProfileKey) && ov.profiles.length > 0) {
        setTextProfileKey('text.mock_dsl');
      }
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
    try {
      setAudioStatus(await api.getAudioAdapters());
    } catch {
      setAudioStatus(null);
    }
  }, [api, textProfileKey]);

  useEffect(() => { void refresh(); }, [api]);

  const handleToggleEnable = async (p: ModelAdapterProfilePublic, enabled: boolean) => {
    try {
      await api.putModelAdapterProfile(p.profile_key, toPutBody(p, { enabled }));
      message.success(`${p.profile_key} 已${enabled ? '启用' : '停用'}（机器级配置，不会自动联网）`);
      await refresh();
    } catch (err) {
      message.error(`配置保存失败：${err instanceof ApiClientError ? `[${err.code}] ` : ''}${err instanceof Error ? err.message : String(err)}`, 6);
    }
  };

  const openEdit = (p: ModelAdapterProfilePublic) => {
    setEditProfile(p);
    setSavedInfo(null);
    setEditError(null);
    setForm({
      plugin_name: p.plugin_name,
      enabled: p.enabled,
      model_name: p.model_name,
      base_url: p.base_url,
      device: p.device,
      vram_budget_mb: p.vram_budget_mb,
      allow_cpu_fallback: p.allow_cpu_fallback,
      timeout_sec: p.timeout_sec,
      seed: p.seed,
      temperature: p.temperature,
      api_key_env_var: p.api_key_env_var,
      apiKey: '',
      clearApiKey: false,
    });
  };

  const handleSaveEdit = async () => {
    if (!editProfile || !form) return;
    setSavingEdit(true);
    setEditError(null);
    try {
      const body: ModelAdapterProfilePutRequest = {
        plugin_name: form.plugin_name || undefined,
        enabled: form.enabled,
        model_name: form.model_name,
        base_url: form.base_url,
        device: form.device,
        vram_budget_mb: form.vram_budget_mb,
        allow_cpu_fallback: form.allow_cpu_fallback,
        timeout_sec: form.timeout_sec,
        seed: form.seed,
        temperature: form.temperature,
        api_key_env_var: form.api_key_env_var,
        api_key: form.apiKey === '' ? null : form.apiKey,
        clear_api_key: form.clearApiKey,
      };
      const res = await api.putModelAdapterProfile(editProfile.profile_key, body);
      setSavedInfo(res);
      setForm((prev) => (prev ? { ...prev, apiKey: '', clearApiKey: false } : prev));
      message.success(`已保存 ${res.profile_key} 配置（设备解析 ${res.device_resolved}，回退 CPU=${res.device_fallback ? 'true' : 'false'}）`);
      await refresh();
    } catch (err) {
      setEditError(`${err instanceof ApiClientError ? `[${err.code}] ` : ''}${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleTest = async (p: ModelAdapterProfilePublic) => {
    setTestingKey(p.profile_key);
    try {
      const res = await api.testModelAdapterProfile(p.profile_key);
      setTestResults((prev) => ({ ...prev, [p.profile_key]: res }));
      setLastTest(res);
    } catch (err) {
      const code = err instanceof ApiClientError ? err.code : 'REQUEST_FAILED';
      const msg = err instanceof Error ? err.message : String(err);
      const synthetic: ModelConnectionTestResult = {
        profile_key: p.profile_key, ok: false, mock: p.plugin_name.startsWith('mock'), checked_locally: true,
        network_contacted: false, message: `[${code}] ${msg}`, warnings: [],
      };
      setTestResults((prev) => ({ ...prev, [p.profile_key]: synthetic }));
      setLastTest(synthetic);
    } finally {
      setTestingKey(null);
    }
  };

  const runMockText = async () => {
    setRunningMock(true);
    setRunError(null);
    try {
      const res = await api.generateText({ profile_key: textProfileKey, prompt: textPrompt, seed: null, max_output_chars: 8192 });
      setTextOut(res);
    } catch (err) {
      setTextOut(null);
      setRunError({
        code: err instanceof ApiClientError ? err.code : 'MODEL_RUN_ERROR',
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setRunningMock(false);
    }
  };

  const runMockImage = async () => {
    setRunningMock(true);
    setRunError(null);
    try {
      const res = await api.generateImage({ profile_key: imageProfileKey, prompt: imagePrompt, width: 128, height: 128, seed: null });
      setImageOut(res);
    } catch (err) {
      setImageOut(null);
      setRunError({
        code: err instanceof ApiClientError ? err.code : 'MODEL_RUN_ERROR',
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setRunningMock(false);
    }
  };

  const hw = overview?.hardware_summary;
  const gpuText = hw
    ? (hw.gpus.filter((g) => !g.is_virtual_adapter).map((g) => `${g.name}（显存 ${g.dedicated_memory_mb ?? '未知'} MB）`).join('、') || '无独立显卡')
    : '读取中';

  return (
    <Space direction="vertical" size={14} style={{ width: '100%' }} data-testid="model-adapters-tab">
      <Alert
        type="info"
        showIcon
        data-testid="model-adapters-boundary-alert"
        message="模型与 AI 适配器（阶段 6 · 接口与 Mock 层）"
        description={
          <div>
            <div>
              硬件摘要：CPU 逻辑核心 {hw?.cpu_logical_cores ?? '-'} 核 · 内存 {hw ? `${(hw.total_memory_mb / 1024).toFixed(1)} GB（${hw.total_memory_mb} MB）` : '-'} · GPU {gpuText}
            </div>
            <div>
              阶段 6 提供通用适配接口、确定性 Mock 与外部模型禁用守卫；外部模型接口即使启用也不会联网。Mock 输出均标注 mock=true，Mock 图片仅在内存预览，不写入素材库。
            </div>
            {overview && <div style={{ color: '#666' }}>{overview.stage_boundary}；{overview.audio_adapters_note}</div>}
          </div>
        }
      />
      {loadError && <Alert type="error" message={`加载适配器列表失败：${loadError}`} showIcon />}

      <Card size="small" title="模型适配器档案（机器级配置，存于 2dvds home）">
        <Table<ModelAdapterProfilePublic>
          size="small"
          rowKey="profile_key"
          pagination={false}
          dataSource={overview?.profiles ?? []}
          onRow={(p) => ({ 'data-testid': `model-profile-row-${p.profile_key}` } as Record<string, unknown>)}
          data-testid="model-profile-table"
          columns={[
            {
              title: '档案 / 类型', key: 'key', width: 260,
              render: (_: unknown, p: ModelAdapterProfilePublic) => (
                <div>
                  <div style={{ fontWeight: 600 }}>{p.profile_key}</div>
                  <Space size={4} style={{ marginTop: 2 }}>
                    <Tag color={p.plugin_name.toLowerCase().includes('mock') ? 'blue' : 'orange'}>
                      {p.plugin_name.toLowerCase().includes('mock') ? 'Mock 模拟' : '外部预留·禁用桩'}
                    </Tag>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{p.plugin_name}</Typography.Text>
                  </Space>
                </div>
              ),
            },
            {
              title: '启用', key: 'enabled', width: 80,
              render: (_: unknown, p: ModelAdapterProfilePublic) => (
                <Switch size="small" checked={p.enabled} onChange={(v) => void handleToggleEnable(p, v)} data-testid={`model-profile-enable-${p.profile_key}`} />
              ),
            },
            {
              title: '模型名', dataIndex: 'model_name', key: 'model', width: 170,
              render: (v: string, p: ModelAdapterProfilePublic) => (
                <div>{v}<div style={{ fontSize: 11, color: '#888' }}>{p.base_url || '无外部 base_url'}</div></div>
              ),
            },
            {
              title: '设备与显存预算', key: 'device', width: 200,
              render: (_: unknown, p: ModelAdapterProfilePublic) => (
                <div style={{ fontSize: 12 }}>
                  <div>{p.device}（预算 {p.vram_budget_mb} MB，CPU 回退 {p.allow_cpu_fallback ? '允许' : '禁止'}）</div>
                  <div style={{ color: p.device_fallback ? '#d46b08' : '#666' }}>解析：{p.device_resolved}{p.device_fallback ? ' · 回退 CPU' : ''}</div>
                </div>
              ),
            },
            {
              title: '密钥状态', key: 'key_status', width: 200,
              render: (_: unknown, p: ModelAdapterProfilePublic) => (
                <span style={{ fontSize: 12 }}>
                  {p.has_api_key ? `已加密保存 ${p.api_key_masked}` : '未设置'}
                </span>
              ),
            },
            {
              title: '操作', key: 'actions', width: 170,
              render: (_: unknown, p: ModelAdapterProfilePublic) => (
                <Space size={4}>
                  <Button size="small" onClick={() => openEdit(p)} data-testid={`model-profile-edit-${p.profile_key}`}>配置</Button>
                  <Button size="small" loading={testingKey === p.profile_key} onClick={() => void handleTest(p)} data-testid={`model-profile-test-${p.profile_key}`}>本地自检</Button>
                </Space>
              ),
            },
          ]}
        />
        <div style={{ marginTop: 10 }} data-testid="model-test-result">
          {lastTest ? (
            <Alert
              type={lastTest.ok ? 'success' : 'warning'}
              showIcon
              message={`自检结果：${lastTest.profile_key} · ok=${String(lastTest.ok)} · mock=${String(lastTest.mock)} · network_contacted=${String(lastTest.network_contacted)}`}
              description={lastTest.message}
            />
          ) : (
            <span style={{ fontSize: 12, color: '#888' }}>点击任意行的「本地自检」查看本地检查结论（network_contacted=false，绝不发起网络请求）。</span>
          )}
          {Object.values(testResults).length > 1 && (
            <div style={{ fontSize: 11, color: '#888', marginTop: 4 }}>
              已自检 {Object.keys(testResults).length} 个档案，全部保持 network_contacted=false。
            </div>
          )}
        </div>
      </Card>

      <Card size="small" title="Mock 体验与禁用桩验证（内存预览，不写素材库）" data-testid="mock-playground-card">
        <Row gutter={16}>
          <Col span={13}>
            <Space direction="vertical" style={{ width: '100%' }} size={8}>
              <div style={{ fontSize: 12, fontWeight: 600 }}>文本 Mock / 外部桩拒绝测试</div>
              <select
                style={{ width: '100%', height: 32, border: '1px solid #d9d9d9', borderRadius: 6, padding: '0 8px' }}
                value={textProfileKey} onChange={(e) => setTextProfileKey(e.target.value)} data-testid="mock-text-profile-select"
              >
                {(overview?.profiles ?? []).filter((p) => p.profile_key.startsWith('text.')).map((p) => (
                  <option key={p.profile_key} value={p.profile_key}>{`${p.profile_key}（${p.plugin_name.toLowerCase().includes('mock') ? 'Mock' : '禁用桩'}）`}</option>
                ))}
              </select>
              <Input.TextArea rows={2} value={textPrompt} onChange={(e) => setTextPrompt(e.target.value)} data-testid="mock-text-prompt-input" />
              <Button type="primary" size="small" loading={runningMock} onClick={() => void runMockText()} data-testid="mock-text-run-btn">运行文本生成（Mock/桩）</Button>
              {textOut && (
                <div style={{ border: '1px solid #e5e7eb', borderRadius: 6, padding: 8 }} data-testid="mock-text-output">
                  <Space size={6} style={{ marginBottom: 4 }}>
                    <Tag color={textOut.mock ? 'blue' : 'orange'}>mock={String(textOut.mock)}</Tag>
                    <span style={{ fontSize: 11, color: '#666' }}>设备：{textOut.device_used}{textOut.device_fallback ? '（回退）' : ''} · 耗时 {textOut.elapsed_ms.toFixed(1)}ms</span>
                  </Space>
                  <pre style={{ whiteSpace: 'pre-wrap', fontSize: 12, margin: '4px 0', maxHeight: 220, overflow: 'auto' }}>{textOut.text}</pre>
                  <div style={{ fontSize: 11, color: '#666', wordBreak: 'break-all' }}>sha256={textOut.output_sha256}</div>
                  <div style={{ fontSize: 11, color: '#888' }}>{textOut.notice}</div>
                </div>
              )}
            </Space>
          </Col>
          <Col span={11}>
            <Space direction="vertical" style={{ width: '100%' }} size={8}>
              <div style={{ fontSize: 12, fontWeight: 600 }}>图像 Mock（仅内存 data URI 预览）</div>
              <select
                style={{ width: '100%', height: 32, border: '1px solid #d9d9d9', borderRadius: 6, padding: '0 8px' }}
                value={imageProfileKey} onChange={(e) => setImageProfileKey(e.target.value)} data-testid="mock-image-profile-select"
              >
                {(overview?.profiles ?? []).filter((p) => p.profile_key.startsWith('image.')).map((p) => (
                  <option key={p.profile_key} value={p.profile_key}>{`${p.profile_key}（${p.plugin_name.toLowerCase().includes('mock') ? 'Mock' : '禁用桩'}）`}</option>
                ))}
              </select>
              <Input value={imagePrompt} onChange={(e) => setImagePrompt(e.target.value)} data-testid="mock-image-prompt-input" />
              <Button type="primary" size="small" loading={runningMock} onClick={() => void runMockImage()} data-testid="mock-image-run-btn">运行 Mock 生图</Button>
              {imageOut && (
                <div style={{ border: '1px solid #e5e7eb', borderRadius: 6, padding: 8 }} data-testid="mock-image-output">
                  <Space size={6}>
                    <Tag color="blue">mock={String(imageOut.mock)}</Tag>
                    <span style={{ fontSize: 11 }}>{imageOut.width}×{imageOut.height} · 未写素材库（persisted=false）</span>
                  </Space>
                  <div style={{ marginTop: 6 }}>
                    <img src={imageOut.image_data_uri} alt="Mock 预览" width={128} height={128} data-testid="mock-image-preview" style={{ border: '1px solid #ddd', imageRendering: 'pixelated' }} />
                  </div>
                  <div style={{ fontSize: 11, color: '#666', wordBreak: 'break-all' }}>sha256={imageOut.image_sha256}</div>
                  <div style={{ fontSize: 11, color: '#888' }}>{imageOut.notice}</div>
                </div>
              )}
            </Space>
          </Col>
        </Row>
        {runError && (
          <Alert
            style={{ marginTop: 10 }} type="error" showIcon data-testid="model-run-error"
            message={`运行被拒绝 [${runError.code}]（不会联网 / 未接入真实模型）`}
            description={`${runError.message}。外部模型禁用桩即使已启用也直接拒绝；请确认选择的是 Mock 档案并已启用。`}
          />
        )}
      </Card>

      <Card size="small" title="TTS / 强制对齐适配器状态（只读 · 阶段 6 未接入）" data-testid="tts-alignment-status-card">
        <Alert
          type="info" showIcon style={{ marginBottom: 8 }}
          message="TTS / 强制对齐：接口预留，本阶段未接入真实模型"
          description={audioStatus?.status_message ?? '读取音频适配器状态中（阶段 6 只做通用文本/图像适配接口层与禁用守卫）。'}
        />
        <Space wrap size={8}>
          {(audioStatus?.adapters ?? []).map((a) => (
            <Tag key={`${a.kind}:${a.adapter_name}`} color={a.enabled ? 'green' : 'default'}>
              {a.kind === 'tts' ? 'TTS' : '强制对齐'} · {a.adapter_name}：enabled={String(a.enabled)}
            </Tag>
          ))}
        </Space>
      </Card>

      <Modal
        title={editProfile ? `配置适配器档案：${editProfile.profile_key}` : '配置适配器'}
        open={editProfile !== null && form !== null}
        onCancel={() => setEditProfile(null)}
        footer={[
          <Button key="close" onClick={() => setEditProfile(null)} data-testid="model-profile-close-btn">关闭</Button>,
          <Button key="save" type="primary" loading={savingEdit} onClick={() => void handleSaveEdit()} data-testid="model-profile-save-btn">保存配置</Button>,
        ]}
        width={640}
      >
        {form && editProfile && (
          <div data-testid="model-profile-modal">
            <Alert
              type="info" showIcon style={{ marginBottom: 10 }}
              message={editProfile.plugin_name.startsWith('mock') ? 'Mock 模拟适配器：确定性输出、不联网' : '外部预留·禁用桩：配置可保存、自检显示未接入，生成调用一律拒绝'}
              description="api_key 通过本机 Windows DPAPI 加密后保存到机器级配置，不在界面回填明文；留空表示不修改。"
            />
            <Row gutter={[12, 10]}>
              <Col span={12}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>启用 enabled</div>
                <Switch checked={form.enabled} onChange={(v) => setForm({ ...form, enabled: v })} data-testid="model-modal-enabled-switch" />
              </Col>
              <Col span={12}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>模型名 model_name</div>
                <Input value={form.model_name} onChange={(e) => setForm({ ...form, model_name: e.target.value })} data-testid="model-profile-model-name-input" />
              </Col>
              <Col span={24}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>base_url（外部桩不会发起连接）</div>
                <Input value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} data-testid="model-profile-base-url-input" />
              </Col>
              <Col span={8}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>设备 device</div>
                <Select
                  style={{ width: '100%' }} value={form.device} onChange={(v) => setForm({ ...form, device: v })}
                  options={[{ value: 'auto', label: 'auto' }, { value: 'cpu', label: 'cpu' }, { value: 'cuda', label: 'cuda' }]}
                  data-testid="model-profile-device-select"
                />
              </Col>
              <Col span={8}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>显存预算 vram_budget_mb</div>
                <InputNumber style={{ width: '100%' }} min={0} max={1048576} value={form.vram_budget_mb} onChange={(v) => setForm({ ...form, vram_budget_mb: v ?? 0 })} data-testid="model-profile-vram-input" />
              </Col>
              <Col span={8}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>允许回退 CPU</div>
                <Switch checked={form.allow_cpu_fallback} onChange={(v) => setForm({ ...form, allow_cpu_fallback: v })} data-testid="model-profile-fallback-switch" />
              </Col>
              <Col span={8}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>超时 timeout_sec</div>
                <InputNumber style={{ width: '100%' }} min={0.1} max={3600} value={form.timeout_sec} onChange={(v) => setForm({ ...form, timeout_sec: v ?? 30 })} />
              </Col>
              <Col span={8}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>种子 seed</div>
                <InputNumber style={{ width: '100%' }} value={form.seed} onChange={(v) => setForm({ ...form, seed: v ?? 42 })} />
              </Col>
              <Col span={8}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>温度 temperature</div>
                <InputNumber style={{ width: '100%' }} min={0} max={2} step={0.1} value={form.temperature} onChange={(v) => setForm({ ...form, temperature: v ?? 0.2 })} />
              </Col>
              <Col span={24}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>环境变量兜底名 api_key_env_var（本阶段不主动读取外部环境变量）</div>
                <Input value={form.api_key_env_var} onChange={(e) => setForm({ ...form, api_key_env_var: e.target.value })} />
              </Col>
              <Col span={24}>
                <div style={{ fontSize: 12, marginBottom: 4 }}>API 密钥（留空不改；勾选清除则删除）</div>
                <Input.Password
                  value={form.apiKey}
                  onChange={(e) => setForm({ ...form, apiKey: e.target.value, clearApiKey: false })}
                  placeholder="留空表示不修改；输入新值加密保存；勾选下方清除则删除"
                  data-testid="model-api-key-input"
                />
              </Col>
              <Col span={24}>
                <Checkbox checked={form.clearApiKey} onChange={(e) => setForm({ ...form, clearApiKey: e.target.checked, apiKey: '' })} data-testid="model-api-key-clear">
                  清除已保存的加密密钥
                </Checkbox>
              </Col>
            </Row>
            {savedInfo && (
              <Alert
                style={{ marginTop: 12 }} type="success" showIcon data-testid="model-profile-saved-info"
                message={`配置已保存：device_resolved=${savedInfo.device_resolved} · device_fallback=${String(savedInfo.device_fallback)}`}
                description={`密钥状态：${savedInfo.has_api_key ? `已加密保存 ${savedInfo.api_key_masked}` : '未设置'}；${savedInfo.device_note}`}
              />
            )}
            {editError && <Alert style={{ marginTop: 12 }} type="error" showIcon message={editError} />}
          </div>
        )}
      </Modal>
    </Space>
  );
}
