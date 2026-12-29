import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Card, InputNumber, Modal, Space, Switch, Table, Tag, Typography, message } from 'antd';
import type { ColumnsType } from 'antd/es/table';

import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  AppRuntimeSettings,
  BackupResult,
  OrphanScanResponse,
  ProjectEntity,
  ProjectSnapshotStatusResponse,
} from '../../api/types.ts';

interface Props {
  api: ApiClient;
  project: ProjectEntity;
  runtimeSettings: AppRuntimeSettings | null;
  onRuntimeSettingsUpdated: (s: AppRuntimeSettings) => void;
  onRestored: () => Promise<void>;
}

export default function BackupAutosaveTab(props: Props) {
  const { api, project } = props;
  const [snapshot, setSnapshot] = useState<ProjectSnapshotStatusResponse | null>(null);
  const [backups, setBackups] = useState<BackupResult[]>([]);
  const [busy, setBusy] = useState(false);
  const [orphans, setOrphans] = useState<OrphanScanResponse | null>(null);

  const refreshAll = useCallback(async () => {
    try {
      const [s, b] = await Promise.all([api.getSnapshotStatus(), api.listBackups()]);
      setSnapshot(s);
      setBackups(b.backups);
    } catch (err) {
      message.warning(`读取快照/备份状态失败：${err instanceof Error ? err.message : String(err)}`);
    }
  }, [api]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll, project.revision]);

  const retrySnapshot = async () => {
    setBusy(true);
    try {
      const s = await api.retrySnapshotSync();
      setSnapshot(s);
      if (s.status === 'synced') message.success(`快照已按 SQLite 主表重新生成并同步（revision=${s.revision}）`);
      else message.warning(`重试后快照状态仍为 ${s.status}，请检查磁盘写入权限`);
    } catch (err) {
      message.error(`快照重试失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const createManualBackup = async () => {
    setBusy(true);
    try {
      const b = await api.createBackup();
      message.success(`手动备份已创建并通过完整性检查：${b.backup_id}（revision r${b.revision}）`);
      await refreshAll();
    } catch (err) {
      message.error(`创建备份失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const confirmRestore = (b: BackupResult) => {
    Modal.confirm({
      title: `确认恢复到备份 ${b.backup_id}？`,
      okText: '确认恢复（先生成恢复前保护备份）',
      okButtonProps: { danger: true },
      cancelText: '取消',
      width: 580,
      content: (
        <Space direction="vertical">
          <Typography.Text>
            将把当前项目主表恢复至该备份（保存时 revision r{b.revision}，备份类型 {b.kind}）。当前未提交草稿将被替换。
          </Typography.Text>
          <Typography.Text strong>
            安全保障：恢复前系统会自动为当前状态创建一份 pre_restore 保护备份；恢复完成后本地撤销栈会被清空，需要手动重开或重新读取生效。
          </Typography.Text>
        </Space>
      ),
      onOk: async () => {
        try {
          const res = await api.restoreBackup({ backup_id: b.backup_id, confirm: true });
          message.success(`已恢复到 r${res.restored_revision}；恢复前状态已保护备份为 ${res.pre_restore_backup.backup_id}`);
          await props.onRestored();
          await refreshAll();
        } catch (err) {
          if (err instanceof ApiClientError) {
            Modal.error({ title: `恢复失败（${err.code}）`, content: `${err.message}\n建议：${err.suggestion ?? '查看日志'}` });
          } else {
            message.error(String(err));
          }
        }
      },
    });
  };

  const updateRuntime = async (patch: Parameters<ApiClient['updateRuntimeSettings']>[0]) => {
    try {
      const s = await api.updateRuntimeSettings(patch);
      props.onRuntimeSettingsUpdated(s);
      message.success(`自动保存设置已保存到全局应用库：开关=${s.autosave_enabled ? '开启' : '关闭'}，间隔=${s.autosave_interval_sec} 秒`);
    } catch (err) {
      message.error(`保存全局设置失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const scanOrphans = async () => {
    try {
      const res = await api.scanOrphans();
      setOrphans(res);
      message.success(`孤立文件扫描完成：待处理账本 ${res.candidates.length} 条，目录未登记文件提示 ${res.untracked_file_count_info} 个`);
    } catch (err) {
      message.error(`扫描失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const backupCols: ColumnsType<BackupResult> = [
    { title: '创建时间', dataIndex: 'created_at', key: 'created_at', width: 230 },
    { title: '类型', dataIndex: 'kind', key: 'kind', width: 110, render: (k: string) => <Tag>{k}</Tag> },
    { title: 'Revision', dataIndex: 'revision', key: 'revision', width: 90 },
    { title: '大小 (KB)', dataIndex: 'size_bytes', key: 'size', width: 110, render: (n: number) => Math.round(n / 1024) },
    {
      title: '完整性',
      dataIndex: 'integrity_check_ok',
      key: 'ok',
      width: 100,
      render: (ok: boolean) => (ok ? <Tag color="green">ok</Tag> : <Tag color="red">异常</Tag>),
    },
    {
      title: '操作',
      key: 'act',
      render: (_, b) => (
        <Button size="small" danger onClick={() => confirmRestore(b)}>
          恢复此备份
        </Button>
      ),
    },
  ];

  const st = snapshot?.status ?? 'pending_export';
  const stColor = st === 'synced' ? 'green' : st === 'export_failed' ? 'red' : 'orange';

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }} data-testid="backup-tab">
      <Card
        size="small"
        title="JSON 快照同步状态卡（SQLite 为唯一事实源）"
        extra={<Button size="small" onClick={() => void refreshAll()}>刷新状态</Button>}
      >
        <Space direction="vertical" style={{ width: '100%' }}>
          <Space wrap>
            <span>状态：</span>
            <Tag color={stColor} data-testid="snapshot-status-tag">{st}</Tag>
            {snapshot && (
              <Typography.Text>
                快照 revision r{snapshot.revision} / 主表期望 r{snapshot.expected_revision} · sha256 前 12 位：
                {snapshot.content_sha256 ? snapshot.content_sha256.slice(0, 12) : '-'}
              </Typography.Text>
            )}
            <Button size="small" type="primary" onClick={() => void retrySnapshot()} loading={busy}>
              手动重试同步快照
            </Button>
          </Space>
          {st !== 'synced' && (
            <Alert type="warning" showIcon message="快照未同步或导出失败：SQLite 主表数据仍然安全，点击“手动重试同步快照”会按主表重新生成 JSON。" />
          )}
        </Space>
      </Card>

      <Card
        size="small"
        title="自动保存保护（写入 recovery_snapshots，不修改主表、不递增 revision、不改 project.json）"
      >
        <Space wrap size={20}>
          <Space>
            <span>自动保存开关</span>
            <Switch
              checked={props.runtimeSettings?.autosave_enabled ?? true}
              data-testid="switch-autosave-enabled"
              onChange={(v) => void updateRuntime({ autosave_enabled: v })}
            />
          </Space>
          <Space>
            <span>自动保存间隔（秒，测试最低 1 秒）</span>
            <InputNumber
              min={1}
              max={3600}
              value={props.runtimeSettings?.autosave_interval_sec ?? 60}
              data-testid="input-autosave-interval"
              onChange={(v) => {
                if (typeof v === 'number' && Number.isInteger(v) && v >= 1 && v <= 3600) void updateRuntime({ autosave_interval_sec: v });
              }}
            />
          </Space>
          <Button onClick={() => void updateRuntime({ autosave_interval_sec: 2, autosave_enabled: true })}>
            设为 2 秒间隔并开启（用于测试）
          </Button>
          <Button onClick={() => void updateRuntime({ autosave_interval_sec: 60, autosave_enabled: true })}>
            恢复默认 60 秒
          </Button>
          <Button onClick={() => void updateRuntime({ autosave_enabled: false })}>
            关闭自动保存
          </Button>
        </Space>
      </Card>

      <Card
        size="small"
        title="备份列表（在线备份，恢复前自动生成 pre_restore 保护备份）"
        extra={<Button type="primary" onClick={() => void createManualBackup()} loading={busy}>立即创建手动备份</Button>}
      >
        <Table rowKey="backup_id" size="small" columns={backupCols} dataSource={backups} pagination={{ pageSize: 5 }} />
      </Card>

      <Card
        size="small"
        title="文件操作账本与孤立文件对账（1A 可靠性底座）"
        extra={<Button onClick={() => void scanOrphans()}>扫描孤立文件</Button>}
      >
        {orphans ? (
          <Space direction="vertical" style={{ width: '100%' }}>
            <Typography.Text>待处理 pending 账本记录：{orphans.candidates.length} 条</Typography.Text>
            {orphans.candidates.length > 0 && (
              <Table
                size="small"
                rowKey="operation_id"
                dataSource={orphans.candidates}
                columns={[
                  { title: '相对路径', dataIndex: 'target_relative_path' },
                  { title: '状态', dataIndex: 'state' },
                  {
                    title: '处置',
                    key: 'act',
                    render: (_, c) => (
                      <Space>
                        {c.recommended_actions.map((act) => (
                          <Button
                            key={act}
                            size="small"
                            onClick={async () => {
                              try {
                                const r = await api.resolveOrphan({ operation_id: c.operation_id, action: act });
                                message.success(`已执行 ${r.action}：${r.target_relative_path}`);
                                await scanOrphans();
                              } catch (err) {
                                message.error(`处置失败：${err instanceof Error ? err.message : String(err)}`);
                              }
                            }}
                          >
                            {act}
                          </Button>
                        ))}
                      </Space>
                    ),
                  },
                ]}
              />
            )}
          </Space>
        ) : (
          <Typography.Text type="secondary">点击右上角“扫描孤立文件”检查文件账本 pending 记录与项目目录未登记文件。</Typography.Text>
        )}
      </Card>
    </Space>
  );
}
