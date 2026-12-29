import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Card, Col, Descriptions, InputNumber, Row, Select, Space, Table, Tag, Typography, message } from 'antd';
import type { ColumnsType } from 'antd/es/table';

import type { ApiClient } from '../../api/client.ts';
import type {
  HardwareAccelerationSettings,
  HardwareProfile,
  ProjectHealthCheckItem,
  ProjectHealthCheckResult,
  RecentProjectItem,
} from '../../api/types.ts';

interface Props {
  api: ApiClient;
  projectOpen: boolean;
  onPickRecentDirectory: (dir: string) => void;
}

const STATUS_TAG: Record<string, JSX.Element> = {
  ok: <Tag color="green">正常</Tag>,
  warning: <Tag color="orange">注意</Tag>,
  error: <Tag color="red">异常</Tag>,
};

export default function HealthHardwareTab({ api, projectOpen, onPickRecentDirectory }: Props) {
  const [health, setHealth] = useState<ProjectHealthCheckResult | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);
  const [hw, setHw] = useState<HardwareProfile | null>(null);
  const [hwSettings, setHwSettings] = useState<HardwareAccelerationSettings | null>(null);
  const [recent, setRecent] = useState<RecentProjectItem[]>([]);
  const [savingHw, setSavingHw] = useState(false);

  const runHealth = useCallback(async () => {
    if (!projectOpen) {
      message.info('当前没有打开的项目，请先新建或打开项目后再执行项目路径健康检查');
      return;
    }
    setHealthLoading(true);
    try {
      const h = await api.getProjectHealthCheck();
      setHealth(h);
      message.success(`路径与数据库健康检查完成：整体状态 ${h.overall_status}`);
    } catch (err) {
      message.error(`健康检查失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setHealthLoading(false);
    }
  }, [api, projectOpen]);

  const loadHardwareAndRecent = useCallback(async () => {
    try {
      const [h, s, r] = await Promise.all([
        api.getHardwareProfile(),
        api.getHardwareSettings(),
        api.listRecentProjects(),
      ]);
      setHw(h);
      setHwSettings(s);
      setRecent(r.items);
    } catch (err) {
      message.warning(`加载硬件信息失败：${err instanceof Error ? err.message : String(err)}`);
    }
  }, [api]);

  useEffect(() => {
    void loadHardwareAndRecent();
    if (projectOpen) void runHealth();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectOpen]);

  const saveHwSettings = async () => {
    if (!hwSettings) return;
    setSavingHw(true);
    try {
      const saved = await api.saveHardwareSettings(hwSettings);
      setHwSettings(saved);
      message.success('机器级硬件加速偏好已持久化到 app.db（编码加速实际应用在第 7 阶段导出）');
    } catch (err) {
      message.error(`保存硬件偏好失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSavingHw(false);
    }
  };

  const healthCols: ColumnsType<ProjectHealthCheckItem> = [
    { title: '检查项', dataIndex: 'label', width: 220 },
    { title: '结果', dataIndex: 'status', width: 100, render: (s: string) => STATUS_TAG[s] ?? <Tag>{s}</Tag> },
    { title: '详情说明', dataIndex: 'detail' },
  ];

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }} data-testid="health-hardware-tab">
      <Card
        size="small"
        title="项目路径、权限、数据库与快照健康检查"
        extra={<Button type="primary" loading={healthLoading} onClick={() => void runHealth()}>立即运行健康检查</Button>}
      >
        {health ? (
          <Space direction="vertical" style={{ width: '100%' }} size={12}>
            <Space>
              <span>总体状态：</span>
              {STATUS_TAG[health.overall_status] ?? <Tag>{health.overall_status}</Tag>}
              <Typography.Text type="secondary">检查时间 {health.checked_at}</Typography.Text>
            </Space>
            <Table rowKey="check_key" size="small" pagination={false} columns={healthCols} dataSource={health.items} />
          </Space>
        ) : (
          <Typography.Text type="secondary">
            {projectOpen ? '点击右上角按钮运行健康检查。' : '未打开项目（后端数据库与日志状态正常，打开项目后可执行完整路径/快照/账本检查）。'}
          </Typography.Text>
        )}
      </Card>

      <Alert
        type="warning"
        showIcon
        message="GPU / 硬件编码加速使用边界"
        description="本页仅展示只读硬件画像并保存机器级偏好；不在 1B 启动 FFmpeg 自检、不声称 GPU 加速已生效。编码加速实际应用在第 7 阶段导出，届时按“列表存在 + 1 帧试编码自检通过”选择 NVENC/QSV/AMF，失败明确回退 CPU libx264（yuv420p + BT.709）。"
      />

      <Card
        size="small"
        title="只读硬件画像（CPU / 内存 / 显卡名称）"
        extra={<Button onClick={() => void loadHardwareAndRecent()}>重新读取硬件画像</Button>}
      >
        {hw ? (
          <Space direction="vertical" style={{ width: '100%' }} size={10}>
            <Descriptions bordered size="small" column={2}>
              <Descriptions.Item label="CPU 逻辑核心数">{hw.cpu_logical_cores}</Descriptions.Item>
              <Descriptions.Item label="物理内存">{Math.round((hw.total_memory_mb / 1024) * 10) / 10} GB（{hw.total_memory_mb} MB）</Descriptions.Item>
              <Descriptions.Item label="PATH 中 ffmpeg 位置" span={2}>
                {hw.ffmpeg_path_configured ?? '未在 PATH 中找到（第 7 阶段导出前配置）'}
              </Descriptions.Item>
            </Descriptions>
            <div>
              <Typography.Text strong>显卡设备列表</Typography.Text>
              {hw.gpus.length === 0 && <div><Typography.Text type="secondary">未从注册表读取到显卡条目</Typography.Text></div>}
              <ul style={{ margin: '6px 0 0', paddingLeft: 20 }}>
                {hw.gpus.map((g, i) => (
                  <li key={`${g.name}-${i}`}>
                    {g.name}（{g.adapter_vendor || '未知厂商'}，驱动 {g.driver_version ?? '-'}，
                    显存参考 {g.dedicated_memory_mb ? `${Math.round(g.dedicated_memory_mb / 1024)} GB` : '未知'}）
                    {g.is_virtual_adapter && <Tag color="orange" style={{ marginLeft: 6 }}>虚拟/远程显示适配器</Tag>}
                  </li>
                ))}
              </ul>
            </div>
            {hw.notes.map((n, idx) => (
              <Typography.Text type="secondary" key={idx} style={{ fontSize: 12 }}>{n}</Typography.Text>
            ))}
          </Space>
        ) : (
          <Typography.Text>正在读取硬件画像…</Typography.Text>
        )}
      </Card>

      <Card
        size="small"
        title="机器级硬件加速偏好（存入全局 app.db）"
        extra={<Button type="primary" loading={savingHw} onClick={() => void saveHwSettings()}>保存机器级加速偏好</Button>}
      >
        {hwSettings && (
          <Row gutter={[16, 16]}>
            <Col xs={24} sm={12} md={6}>
              <Typography.Text>视频编码模式</Typography.Text>
              <Select
                style={{ width: '100%' }}
                value={hwSettings.video_encoder_mode}
                options={[
                  { value: 'auto', label: 'auto 自动（NVENC→QSV→AMF→libx264）' },
                  { value: 'cpu', label: 'cpu 仅 CPU libx264' },
                  { value: 'hardware', label: 'hardware 优先硬件（失败仍回退）' },
                ]}
                onChange={(v) => setHwSettings({ ...hwSettings, video_encoder_mode: v })}
              />
            </Col>
            <Col xs={24} sm={12} md={6}>
              <Typography.Text>偏好编码器</Typography.Text>
              <Select
                style={{ width: '100%' }}
                value={hwSettings.preferred_encoder}
                options={[
                  { value: 'auto', label: 'auto' },
                  { value: 'libx264', label: 'libx264（CPU）' },
                  { value: 'h264_nvenc', label: 'h264_nvenc（NVIDIA）' },
                  { value: 'h264_qsv', label: 'h264_qsv（Intel）' },
                  { value: 'h264_amf', label: 'h264_amf（AMD）' },
                ]}
                onChange={(v) => setHwSettings({ ...hwSettings, preferred_encoder: v })}
              />
            </Col>
            <Col xs={24} sm={12} md={6}>
              <Typography.Text>浏览器渲染模式偏好</Typography.Text>
              <Select
                style={{ width: '100%' }}
                value={hwSettings.browser_render_mode}
                options={[
                  { value: 'auto', label: 'auto 自动' },
                  { value: 'gpu', label: 'gpu 尝试 GPU' },
                  { value: 'cpu', label: 'cpu 软件渲染兜底' },
                ]}
                onChange={(v) => setHwSettings({ ...hwSettings, browser_render_mode: v })}
              />
            </Col>
            <Col xs={12} md={3}>
              <Typography.Text>最大并行帧线程</Typography.Text>
              <InputNumber
                style={{ width: '100%' }}
                min={1}
                max={32}
                value={hwSettings.max_parallel_frame_workers}
                onChange={(v) => setHwSettings({ ...hwSettings, max_parallel_frame_workers: typeof v === 'number' ? v : 4 })}
              />
            </Col>
            <Col xs={12} md={3}>
              <Typography.Text>帧缓冲池数量</Typography.Text>
              <InputNumber
                style={{ width: '100%' }}
                min={1}
                max={64}
                value={hwSettings.frame_buffer_count}
                onChange={(v) => setHwSettings({ ...hwSettings, frame_buffer_count: typeof v === 'number' ? v : 8 })}
              />
            </Col>
          </Row>
        )}
      </Card>

      <Card size="small" title="最近打开的项目（app.db 记录，跨路径引用）">
        <Table
          size="small"
          rowKey="project_id"
          dataSource={recent}
          pagination={{ pageSize: 5 }}
          columns={[
            { title: '项目名称', dataIndex: 'name', width: 220 },
            { title: '目录路径', dataIndex: 'root_path' },
            { title: '最近打开时间', dataIndex: 'last_opened_at', width: 230 },
            {
              title: '状态',
              dataIndex: 'last_known_valid',
              width: 100,
              render: (ok: boolean) => (ok ? <Tag color="green">有效记录</Tag> : <Tag color="red">路径失效</Tag>),
            },
            {
              title: '操作',
              key: 'act',
              width: 150,
              render: (_, r) => <Button size="small" onClick={() => onPickRecentDirectory(r.root_path)}>填入打开目录</Button>,
            },
          ]}
        />
      </Card>
    </Space>
  );
}
