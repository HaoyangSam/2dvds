import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Input,
  Modal,
  Popconfirm,
  Space,
  Select,
  Table,
  Tag,
  Tooltip,
  Typography,
  Upload,
  message,
} from 'antd';
import { ReloadOutlined, SafetyCertificateOutlined, UploadOutlined } from '@ant-design/icons';
import type { ApiClient } from '../../api/client.ts';
import { ApiClientError } from '../../api/client.ts';
import type {
  AssetLibraryItem,
  AssetReferencesResponse,
  AssetVersionListResponse,
  ProjectEntity,
} from '../../api/types.ts';
import { useAssetPreviewBlob } from './useAssetPreviewBlob.ts';
import AudioWaveformModal from './AudioWaveformModal.tsx';

function AssetThumb({ api, projectId, item }: { api: ApiClient; projectId: string; item: AssetLibraryItem }) {
  const { objectUrl } = useAssetPreviewBlob(`${item.asset_id}:${item.current_revision}:${item.sha256.slice(0, 12)}`, api.assetContentUrl(projectId, item.asset_id, item.current_revision));
  return objectUrl ? (
    <img src={objectUrl} alt={item.name} width={48} height={36} style={{ objectFit: 'contain', background: '#f5f5f5' }} data-testid={`asset-thumb-${item.asset_id}`} />
  ) : (
    <div style={{ width: 48, height: 36, background: '#f0f0f0' }} />
  );
}

interface Props {
  api: ApiClient;
  project: ProjectEntity | null;
}

export default function AssetLibraryPage({ api, project }: Props) {
  const [items, setItems] = useState<AssetLibraryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [q, setQ] = useState('');
  const [loading, setLoading] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [refsModal, setRefsModal] = useState<{ item: AssetLibraryItem; data: AssetReferencesResponse } | null>(null);
  const [versionsModal, setVersionsModal] = useState<{ item: AssetLibraryItem; data: AssetVersionListResponse } | null>(null);
  const [editModal, setEditModal] = useState<{ item: AssetLibraryItem; name: string; tags: string } | null>(null);
  const [assetTypeFilter, setAssetTypeFilter] = useState<'image' | 'audio'>('image');
  const [audioWaveItem, setAudioWaveItem] = useState<AssetLibraryItem | null>(null);

  const projectIdRef = useRef<string | null>(null);
  projectIdRef.current = project?.id ?? null;

  const refresh = useCallback(
    async (p = page, query = q) => {
      if (!project) return;
      setLoading(true);
      try {
        const res = await api.listAssets(project.id, { asset_type: assetTypeFilter, q: query.trim() || undefined, offset: (p - 1) * 12, limit: 12 });
        setItems(res.items);
        setTotal(res.total);
      } catch (err) {
        message.error(`加载素材库失败：${err instanceof Error ? err.message : String(err)}`);
      } finally {
        setLoading(false);
      }
    },
    [api, project, page, q, assetTypeFilter],
  );

  useEffect(() => {
    void refresh(1, '');
    setPage(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project?.id, assetTypeFilter]);

  const handleUpload = async (file: File) => {
    if (!project) return;
    setBusyId('upload');
    try {
      const res = await api.importImageAsset(project.id, file);
      message.success(res.deduplicated ? `图片字节完全相同，已复用原素材（${res.asset.name}）未重复建行` : `已导入图片素材「${res.asset.name}」（v${res.asset.current_revision}）`);
      await refresh(1, q);
      setPage(1);
    } catch (err) {
      Modal.error({ title: '图片素材导入失败', content: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusyId(null);
    }
  };

  const handleAudioUpload = async (file: File) => {
    if (!project) return;
    setBusyId('audio-upload');
    try {
      const res = await api.importAudioAsset(project.id, file);
      message.success(res.deduplicated ? `音频字节完全相同，已复用原素材（${res.asset.name}）` : `已导入音频素材「${res.asset.name}」（v${res.asset.current_revision}）`);
      setAssetTypeFilter('audio');
      await refresh(1, q);
      setPage(1);
    } catch (err) {
      Modal.error({ title: '音频素材导入失败', content: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusyId(null);
    }
  };

  const handleReplace = async (item: AssetLibraryItem, file: File) => {
    if (!project) return;
    setBusyId(item.asset_id);
    try {
      const res = await api.replaceAssetFile(project.id, item.asset_id, file, item.current_revision);
      message.success(`已生成不可变新版本 v${res.new_revision}（旧版本 v${res.previous_revision} 仍保留，引用部件仍固定原绑定版本）`);
      await refresh(page, q);
    } catch (err) {
      Modal.error({ title: '替换素材版本失败', content: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusyId(null);
    }
  };

  const handleShowRefs = async (item: AssetLibraryItem) => {
    if (!project) return;
    try {
      const data = await api.getAssetReferences(project.id, item.asset_id);
      setRefsModal({ item, data });
    } catch (err) {
      message.error(String(err));
    }
  };

  const handleRemove = async (item: AssetLibraryItem) => {
    if (!project) return;
    try {
      await api.removeAssetRecord(project.id, item.asset_id);
      message.success(`已移除素材「${item.name}」登记（磁盘文件按安全规则保留，未物理删除）`);
      await refresh(page, q);
    } catch (err) {
      if (err instanceof ApiClientError && err.code === 'ASSET_IN_USE') {
        const refs = await api.getAssetReferences(project.id, item.asset_id).catch(() => null);
        setRefsModal(refs ? { item, data: refs } : null);
        Modal.error({
          title: '素材正在被角色部件引用，禁止删除（ASSET_IN_USE）',
          content: refs ? refs.references.map((r) => r.label).join('\n') : err.message,
        });
      } else {
        message.error(err instanceof Error ? err.message : String(err));
      }
    }
  };

  const handleIntegrity = async () => {
    if (!project) return;
    try {
      const report = await api.checkAssetsIntegrity(project.id);
      Modal.info({
        title: '素材文件完整性与哈希检查结果',
        width: 760,
        content: (
          <div>
            <p>已检查不可变版本数：{report.checked_count}；异常数：{report.issue_count}</p>
            {report.issues.length === 0 ? (
              <Alert type="success" showIcon message="所有素材版本文件存在且 SHA-256 与登记一致" />
            ) : (
              <ul data-testid="asset-integrity-issues">
                {report.issues.map((it) => (
                  <li key={`${it.asset_id}_${it.asset_revision}`}>
                    <Tag color="red">{it.issue_kind}</Tag> {it.asset_id} v{it.asset_revision}（{it.relative_path}）：{it.detail}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ),
      });
    } catch (err) {
      message.error(String(err));
    }
  };

  const columns = [
    { title: '预览', width: 70, render: (_: unknown, r: AssetLibraryItem) => r.asset_type === 'audio' ? <Tag color="purple">音频</Tag> : <AssetThumb api={api} projectId={project!.id} item={r} /> },
    {
      title: '名称',
      render: (_: unknown, r: AssetLibraryItem) => (
        <div>
          <Typography.Text strong>{r.name}</Typography.Text>
          <div style={{ fontSize: 12, color: '#888' }}>{r.original_filename}</div>
        </div>
      ),
    },
    {
      title: '尺寸 / 格式 / 音频参数',
      width: 220,
      render: (_: unknown, r: AssetLibraryItem) => r.asset_type === 'audio' ? (
        <AudioAssetMetaText api={api} projectId={project!.id} item={r} />
      ) : (
        <span>{r.width ?? '?'}×{r.height ?? '?'} · {r.mime_type.replace('image/', '')}</span>
      ),
    },
    {
      title: '当前版本',
      width: 110,
      render: (_: unknown, r: AssetLibraryItem) => (
        <Tag color="blue" data-testid={`asset-current-rev-${r.asset_id}`}>v{r.current_revision}</Tag>
      ),
    },
    {
      title: '引用',
      width: 110,
      render: (_: unknown, r: AssetLibraryItem) => (
        <Button size="small" type="link" onClick={() => void handleShowRefs(r)} data-testid={`asset-refs-btn-${r.asset_id}`}>
          {r.reference_count} 处引用
        </Button>
      ),
    },
    {
      title: '操作',
      width: 320,
      render: (_: unknown, r: AssetLibraryItem) => (
        <Space size={4} wrap>
          {r.asset_type === 'audio' && (
            <Button size="small" type="primary" onClick={() => setAudioWaveItem(r)} data-testid={`audio-preview-open-btn-${r.asset_id}`}>试听与波形</Button>
          )}
          <Upload accept={r.asset_type === 'audio' ? '.wav,.mp3' : '.png,.jpg,.jpeg,.webp'} showUploadList={false} beforeUpload={(file) => { void handleReplace(r, file as unknown as File); return false; }}>
            <Button size="small" loading={busyId === r.asset_id} data-testid={`asset-replace-btn-${r.asset_id}`}>替换为新版本</Button>
          </Upload>
          <Button
            size="small"
            onClick={async () => {
              if (!project) return;
              const v = await api.listAssetVersions(project.id, r.asset_id);
              setVersionsModal({ item: r, data: v });
            }}
          >
            历史版本
          </Button>
          <Button size="small" onClick={() => setEditModal({ item: r, name: r.name, tags: r.tags.join(',') })}>编辑</Button>
          <Popconfirm title="确认移除该素材的库登记？磁盘文件不会删除。" onConfirm={() => void handleRemove(r)}>
            <Button size="small" danger>移除登记</Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  if (!project) {
    return <Card><Alert type="info" showIcon message="请先打开项目" description="素材库用于管理当前项目 assets/images/ 下的图片素材与不可变版本。" /></Card>;
  }

  return (
    <Card
      title="素材库（图片素材与不可变版本管理）"
      extra={
        <Space wrap>
          <Upload accept=".png,.jpg,.jpeg,.webp" showUploadList={false} beforeUpload={(file) => { void handleUpload(file as unknown as File); return false; }}>
            <Button type="primary" icon={<UploadOutlined />} loading={busyId === 'upload'} data-testid="asset-upload-btn">上传图片素材</Button>
          </Upload>
          <span data-testid="audio-asset-upload-btn">
            <Upload accept=".wav,.mp3" showUploadList={false} beforeUpload={(file) => { void handleAudioUpload(file as unknown as File); return false; }}>
              <Button icon={<UploadOutlined />} loading={busyId === 'audio-upload'} data-testid="asset-import-audio-btn">上传音频素材</Button>
            </Upload>
          </span>
          <input
            type="file"
            accept=".wav,.mp3"
            data-testid="asset-import-audio-input"
            style={{ fontSize: 12, maxWidth: 210 }}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void handleAudioUpload(f);
              e.target.value = '';
            }}
          />
          <Button icon={<SafetyCertificateOutlined />} onClick={() => void handleIntegrity()} data-testid="asset-integrity-btn">缺失/哈希完整性检查</Button>
          <Button icon={<ReloadOutlined />} onClick={() => void refresh(page, q)}>刷新</Button>
        </Space>
      }
    >
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Alert
          type="info"
          showIcon
          message="素材不可变版本规则"
          description="「替换为新版本」会生成新的 asset_revision 并完整保留旧版本文件与记录；角色部件只读取其明确绑定的 asset_revision，需在部件属性面板点击「升级到最新素材版本」并保存角色才会切换。被引用素材禁止移除登记。"
        />
        <Space>
          <Input
            placeholder="按素材名称或标签搜索"
            style={{ width: 280 }}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onPressEnter={() => { setPage(1); void refresh(1, q); }}
            data-testid="asset-search-input"
          />
          <Button onClick={() => { setPage(1); void refresh(1, q); }}>搜索</Button>
          <Select
            size="small"
            style={{ width: 120 }}
            value={assetTypeFilter}
            onChange={(v) => setAssetTypeFilter(v as 'image' | 'audio')}
            data-testid="asset-type-filter"
            options={[{ value: 'image', label: '图片素材' }, { value: 'audio', label: '音频素材' }]}
          />
          <Typography.Text type="secondary" data-testid="asset-total-label">{assetTypeFilter === 'image' ? `共 ${total} 个图片素材` : `共 ${total} 个音频素材`}</Typography.Text>
        </Space>

        <Table
          rowKey="asset_id"
          size="small"
          loading={loading}
          columns={columns}
          dataSource={items}
          pagination={{ current: page, pageSize: 12, total, onChange: (p) => { setPage(p); void refresh(p, q); } }}
          data-testid="asset-table"
        />
      </Space>

      <Modal title="素材引用清单" open={refsModal !== null} onCancel={() => setRefsModal(null)} footer={null} width={640}>
        {refsModal && (
          <div>
            {refsModal.data.references.length === 0 ? (
              <Alert type="success" message="当前没有任何角色部件引用此素材，可移除登记" />
            ) : (
              <ul>
                {refsModal.data.references.map((r, idx) => (
                  <li key={idx} style={{ marginBottom: 6 }}>
                    {r.label}（绑定版本 asset_revision = v{r.target_asset_revision}）
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Modal>

      <Modal title={`历史不可变版本：${versionsModal?.item.name ?? ''}`} open={versionsModal !== null} onCancel={() => setVersionsModal(null)} footer={null} width={720}>
        {versionsModal && (
          <Table
            rowKey="asset_revision"
            size="small"
            pagination={false}
            dataSource={versionsModal.data.items}
            columns={[
              { title: '版本', render: (_: unknown, r) => <Space><Tag color={r.is_current ? 'blue' : 'default'}>v{r.asset_revision}</Tag>{r.is_current ? <Tag>当前最新</Tag> : null}</Space> },
              { title: '尺寸', render: (_: unknown, r) => `${r.width ?? '?'}×${r.height ?? '?'}` },
              { title: 'SHA-256（前 12 位）', render: (_: unknown, r) => <Tooltip title={r.sha256}>{r.sha256.slice(0, 12)}…</Tooltip> },
              { title: '相对路径', dataIndex: 'relative_path' },
            ]}
          />
        )}
      </Modal>

      <Modal
        title="编辑素材显示名称与标签"
        open={editModal !== null}
        onCancel={() => setEditModal(null)}
        onOk={async () => {
          if (!project || !editModal) return;
          const tags = editModal.tags.split(',').map((s) => s.trim()).filter(Boolean);
          await api.updateAssetMeta(project.id, editModal.item.asset_id, { name: editModal.name.trim() || editModal.item.name, tags });
          setEditModal(null);
          await refresh(page, q);
        }}
      >
        <Space direction="vertical" style={{ width: '100%' }}>
          <Input addonBefore="名称" value={editModal?.name ?? ''} onChange={(e) => editModal && setEditModal({ ...editModal, name: e.target.value })} />
          <Input addonBefore="标签(逗号分隔)" value={editModal?.tags ?? ''} onChange={(e) => editModal && setEditModal({ ...editModal, tags: e.target.value })} />
        </Space>
      </Modal>

      {audioWaveItem && project && (
        <AudioWaveformModal
          api={api}
          projectId={project.id}
          item={audioWaveItem}
          onClose={() => setAudioWaveItem(null)}
        />
      )}
    </Card>
  );
}

function AudioAssetMetaText({ api, projectId, item }: { api: ApiClient; projectId: string; item: AssetLibraryItem }) {
  const [text, setText] = useState('音频加载中…');
  const [meta, setMeta] = useState<{ duration_us: number; sample_rate: number; channels: number; format: string } | null>(null);
  useEffect(() => {
    let cancelled = false;
    void api.getAudioMeta(projectId, item.asset_id, item.current_revision, 64)
      .then((m) => {
        if (cancelled) return;
        setMeta(m);
        setText(`${(m.duration_us / 1_000_000).toFixed(3)} s · ${m.sample_rate} Hz · ${m.channels} 声道 · ${m.format.toUpperCase()}`);
      })
      .catch((e) => { if (!cancelled) setText(`元数据读取失败：${e instanceof Error ? e.message : String(e)}`); });
    return () => { cancelled = true; };
  }, [api, projectId, item.asset_id, item.current_revision]);
  return (
    <span
      data-testid={`audio-asset-meta-${item.asset_id}`}
      data-duration-us={meta?.duration_us ?? item.duration_us ?? ''}
      data-sample-rate={meta?.sample_rate ?? item.sample_rate ?? ''}
      data-channels={meta?.channels ?? item.channels ?? ''}
    >
      {text}
    </span>
  );
}
