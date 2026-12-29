import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Drawer,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Typography,
  message,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';

import { ApiClientError, type ApiClient } from '../../api/client.ts';
import type {
  FontDependencyReport,
  ProjectEntity,
  ProjectFontItem,
  SystemFontItem,
  SystemFontPage,
  SystemFontScanSummary,
} from '../../api/types.ts';
import FontImportModal from './FontImportModal.tsx';
import {
  FS_TYPE_DISCLAIMER,
  LICENSE_REVIEW_CHECKBOX_LABEL,
  buildImportedFontFaceCss,
  previewCssFamilyForProjectFont,
} from './licenseText.ts';

interface Props {
  api: ApiClient;
  project: ProjectEntity;
  maxFontUploadMb: number;
  onDefaultFontCommitted: (project: ProjectEntity, defaultFontId: string | null) => void;
  onReloadProject: () => Promise<void>;
}

const SAMPLE_DEFAULT = '字体预览 Sample 永 AaBbGg 0123456789 快乐的设计 123';

export default function FontPanel({ api, project, maxFontUploadMb, onDefaultFontCommitted, onReloadProject }: Props) {
  const [items, setItems] = useState<ProjectFontItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [query, setQuery] = useState('');
  const [sourceFilter, setSourceFilter] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(false);

  const [previewText, setPreviewText] = useState(SAMPLE_DEFAULT);
  const [cssFonts, setCssFonts] = useState<ProjectFontItem[]>([]);
  const [missing, setMissing] = useState<FontDependencyReport | null>(null);
  const [missingLoading, setMissingLoading] = useState(false);
  const [replacements, setReplacements] = useState<Record<string, string>>({});

  const [importOpen, setImportOpen] = useState(false);
  const [detail, setDetail] = useState<ProjectFontItem | null>(null);
  const [noteDraft, setNoteDraft] = useState('');
  const [reviewChecked, setReviewChecked] = useState(false);
  const [licenseSaving, setLicenseSaving] = useState(false);

  const [sysItems, setSysItems] = useState<SystemFontItem[]>([]);
  const [sysTotal, setSysTotal] = useState(0);
  const [sysPage, setSysPage] = useState(1);
  const [sysPageSize, setSysPageSize] = useState(50);
  const [sysQuery, setSysQuery] = useState('');
  const [sysLoading, setSysLoading] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [scanSummary, setScanSummary] = useState<SystemFontScanSummary | null>(null);

  const refreshProjectFonts = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listProjectFonts(project.id, {
        offset: (page - 1) * pageSize,
        limit: pageSize,
        q: query.trim() || undefined,
        source_type: sourceFilter,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      message.error(`读取项目字体列表失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setLoading(false);
    }
  }, [api, page, pageSize, project.id, query, sourceFilter]);

  const refreshAllCssFonts = useCallback(async () => {
    try {
      const all = await api.listProjectFonts(project.id, { offset: 0, limit: 200 });
      setCssFonts(all.items);
    } catch {
      // 非关键预览样式加载失败在列表中已有明确报错入口
    }
  }, [api, project.id]);

  const runMissingCheck = useCallback(async () => {
    setMissingLoading(true);
    try {
      const rep = await api.checkFontDependencies(project.id);
      setMissing(rep);
    } catch (err) {
      message.warning(`字体依赖检查失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setMissingLoading(false);
    }
  }, [api, project.id]);

  const refreshSystemFonts = useCallback(async () => {
    setSysLoading(true);
    try {
      const res: SystemFontPage = await api.listSystemFonts({
        offset: (sysPage - 1) * sysPageSize,
        limit: sysPageSize,
        q: sysQuery.trim() || undefined,
      });
      setSysItems(res.items);
      setSysTotal(res.total);
    } catch (err) {
      message.warning(`读取系统字体缓存失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setSysLoading(false);
    }
  }, [api, sysPage, sysPageSize, sysQuery]);

  useEffect(() => {
    void refreshProjectFonts();
  }, [refreshProjectFonts]);

  useEffect(() => {
    void refreshAllCssFonts();
  }, [refreshAllCssFonts]);

  useEffect(() => {
    void runMissingCheck();
  }, [runMissingCheck]);

  useEffect(() => {
    void refreshSystemFonts();
  }, [refreshSystemFonts]);

  const fontFaceCss = useMemo(
    () => cssFonts.map((f) => buildImportedFontFaceCss(project.id, f)).join('\n'),
    [cssFonts, project.id],
  );

  const setAsDefault = (font: ProjectFontItem) => {
    if (font.is_default) {
      message.info(`「${font.family_name}」已经是当前项目默认字体`);
      return;
    }
    Modal.confirm({
      title: '确认设为项目默认字体？',
      content: `将把项目默认字体设为「${font.family_name}」（font_id=${font.font_id}）并通过乐观锁正式保存（revision +1）。`,
      okText: '确认设为默认并保存',
      cancelText: '取消',
      onOk: async () => {
        try {
          const res = await api.setDefaultFont(project.id, font.font_id, project.revision);
          message.success(`已设为默认字体，主表 revision 更新为 r${res.revision}，快照同步=${res.snapshot_synced}`);
          onDefaultFontCommitted(res.project, font.font_id);
          await refreshProjectFonts();
          await runMissingCheck();
        } catch (err) {
          handleFontActionError(err, '设置默认字体失败');
        }
      },
    });
  };

  const handleFontActionError = (err: unknown, fallbackTitle: string) => {
    if (err instanceof ApiClientError && err.code === 'FONT_IN_USE') {
      Modal.error({
        title: '无法移除：字体仍被项目引用',
        width: 640,
        content: (
          <Space direction="vertical">
            <Typography.Text>{err.message}</Typography.Text>
            <Typography.Text type="secondary">
              后端已返回引用清单（可通过“引用”按钮查看完整列表）。请先在上方使用显式替换选择器更换默认字体或解除引用，再执行移除。磁盘文件不会被删除。
            </Typography.Text>
          </Space>
        ),
      });
      return;
    }
    if (err instanceof ApiClientError && err.code === 'REVISION_CONFLICT') {
      Modal.warning({
        title: '版本冲突（409）：项目已在别处更新',
        content: `${err.message}。请点击下方按钮重新读取最新数据后再操作（不会强行覆盖他人修改）。`,
        okText: '重新加载最新数据',
        onOk: () => void onReloadProject(),
      });
      return;
    }
    Modal.error({ title: fallbackTitle, content: err instanceof Error ? err.message : String(err) });
  };

  const showReferences = async (font: ProjectFontItem) => {
    try {
      const refs = await api.getFontReferences(project.id, font.font_id);
      Modal.info({
        title: `字体引用关系：${font.family_name}`,
        width: 680,
        content: (
          <Space direction="vertical" style={{ width: '100%' }}>
            <Typography.Text>
              是否可移除登记：<Tag color={refs.removable ? 'green' : 'orange'}>{refs.removable ? '无引用，可移除' : '存在引用，受保护不可移除'}</Tag>
            </Typography.Text>
            {refs.references.length === 0 ? (
              <Typography.Text type="secondary">当前没有已登记的引用关系。</Typography.Text>
            ) : (
              <ul style={{ margin: 0, paddingLeft: 20 }}>
                {refs.references.map((r, idx) => (
                  <li key={`${r.source_id}-${idx}`}>
                    [{r.ref_kind}] {r.label}（来源 {r.source_type} / {r.source_id}，目标资产 {r.target_asset_id} rev{r.target_asset_revision}）
                  </li>
                ))}
              </ul>
            )}
          </Space>
        ),
      });
    } catch (err) {
      message.error(`查询引用失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const confirmRemoveFont = (font: ProjectFontItem) => {
    Modal.confirm({
      title: `确认移除项目字体记录「${font.family_name}」？`,
      content: '仅移除项目字体列表中的登记记录，绝不删除磁盘上的字体文件；若被默认设置或素材引用，后端将拒绝并返回引用清单。',
      okText: '确认移除记录（不删文件）',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: async () => {
        try {
          const res = await api.removeProjectFont(project.id, font.font_id);
          message.success(res.message);
          await refreshProjectFonts();
          await refreshAllCssFonts();
        } catch (err) {
          handleFontActionError(err, '移除字体记录失败');
        }
      },
    });
  };

  const openDetail = async (font: ProjectFontItem) => {
    try {
      const fresh = await api.getProjectFont(project.id, font.font_id);
      setDetail(fresh);
      setNoteDraft(fresh.license.user_license_note ?? '');
      setReviewChecked(Boolean(fresh.license.user_reviewed_at));
    } catch (err) {
      message.error(`读取字体详情失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const saveLicense = async () => {
    if (!detail) return;
    setLicenseSaving(true);
    try {
      const updated = await api.updateFontLicense(project.id, detail.font_id, {
        user_license_note: noteDraft,
        confirm_license_reviewed: reviewChecked,
      });
      setDetail(updated);
      setReviewChecked(Boolean(updated.license.user_reviewed_at));
      message.success('字体许可备注与核对时间戳已更新（未写入任何授权结论字段）');
      await refreshProjectFonts();
    } catch (err) {
      message.error(`保存失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setLicenseSaving(false);
    }
  };

  const applyExplicitReplacement = (missingFontId: string) => {
    const targetId = replacements[missingFontId];
    if (!targetId) {
      message.info('请先在下拉框中选择要替换为的新字体，然后再点击确认替换');
      return;
    }
    const target = cssFonts.find((f) => f.font_id === targetId);
    Modal.confirm({
      title: '确认显式替换默认字体引用？',
      content: `你将把项目默认字体显式替换为「${target?.family_name ?? targetId}」并保存（revision +1）。软件不会自动静默替换任何缺失字体。`,
      okText: '确认替换并保存',
      cancelText: '取消',
      onOk: async () => {
        try {
          const res = await api.setDefaultFont(project.id, targetId, project.revision);
          message.success(`已显式替换默认字体，revision 更新为 r${res.revision}`);
          onDefaultFontCommitted(res.project, targetId);
          await refreshProjectFonts();
          await runMissingCheck();
        } catch (err) {
          handleFontActionError(err, '字体替换失败');
        }
      },
    });
  };

  const scanSystem = async () => {
    setScanning(true);
    try {
      const summary = await api.scanSystemFonts();
      setScanSummary(summary);
      setSysPage(1);
      await refreshSystemFonts();
      message.success(`系统字体扫描完成：支持字体 face ${summary.supported_faces} 个（耗时 ${Math.round(summary.duration_ms)} ms）`);
    } catch (err) {
      message.error(`系统字体扫描失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setScanning(false);
    }
  };

  const registerSystemFont = async (sys: SystemFontItem) => {
    try {
      await api.registerSystemFonts(project.id, [sys.font_key]);
      message.success(`已将系统字体「${sys.family_name}」身份引用登记到项目（不复制字体文件）`);
      await refreshProjectFonts();
      await runMissingCheck();
    } catch (err) {
      handleFontActionError(err, '登记系统字体失败');
    }
  };

  const verifyBrowserFontLoaded = async (font: ProjectFontItem) => {
    try {
      if (font.source_type === 'project_imported') {
        const family = `"pf_${font.font_id}"`;
        await document.fonts.load(`32px ${family}`, previewText);
        const ok = document.fonts.check(`32px ${family}`, previewText);
        Modal.info({
          title: ok ? '导入字体 @font-face 已在浏览器真实加载' : '字体已请求但 document.fonts.check 尚未就绪',
          content: `family=${family}，document.fonts.check = ${String(ok)}（如为 false 请稍后再次校验）`,
        });
      } else {
        Modal.info({
          title: '系统字体使用浏览器本地 CSS font-family 预览',
          content: `font-family: "${font.family_name}"（不经过后端字体文件流，跨设备按系统字体缺失检测规则处理）`,
        });
      }
    } catch (err) {
      Modal.error({ title: '字体预览校验异常', content: String(err) });
    }
  };

  const projectCols: ColumnsType<ProjectFontItem> = [
    {
      title: '样本预览',
      key: 'preview',
      width: 280,
      render: (_, f) => (
        <div>
          <div
            data-testid={`font-preview-${f.font_id}`}
            style={{
              fontFamily: previewCssFamilyForProjectFont(f),
              fontSize: 22,
              fontWeight: f.weight,
              fontStyle: f.italic ? 'italic' : 'normal',
              lineHeight: 1.4,
              wordBreak: 'break-all',
            }}
          >
            {previewText}
          </div>
          <Button type="link" size="small" style={{ paddingLeft: 0 }} onClick={() => void verifyBrowserFontLoaded(f)}>
            校验字体渲染加载
          </Button>
        </div>
      ),
    },
    {
      title: '家族与字体信息',
      key: 'meta',
      render: (_, f) => (
        <Space direction="vertical" size={2}>
          <Space wrap>
            <Typography.Text strong>{f.family_name}</Typography.Text>
            {f.is_default && <Tag color="gold">项目默认</Tag>}
            <Tag color={f.source_type === 'system' ? 'cyan' : 'geekblue'}>
              {f.source_type === 'system' ? '系统引用' : '项目导入'}
            </Tag>
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {f.subfamily_name} · 字重 {f.weight}{f.is_variable ? `（可变 ${f.wght_min}–${f.wght_max}）` : ''}{f.italic ? ' · 斜体' : ''}
            {f.original_filename ? ` · 原文件名 ${f.original_filename}` : ''}
          </Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>font_id: {f.font_id}</Typography.Text>
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 330,
      render: (_, f) => (
        <Space wrap size={4}>
          <Button size="small" onClick={() => void openDetail(f)}>详情 / 许可</Button>
          <Button size="small" type="link" onClick={() => setAsDefault(f)}>设为默认</Button>
          <Button size="small" type="link" onClick={() => void showReferences(f)}>引用</Button>
          <Button size="small" type="link" danger onClick={() => confirmRemoveFont(f)}>移除记录</Button>
        </Space>
      ),
    },
  ];

  const sysCols: ColumnsType<SystemFontItem> = [
    {
      title: 'CSS 本地预览（仅按 family 名引用，不传输系统字体文件）',
      key: 'preview',
      width: 280,
      render: (_, s) => (
        <span style={{ fontFamily: `"${s.family_name}", sans-serif`, fontSize: 20, fontWeight: s.weight, fontStyle: s.italic ? 'italic' : 'normal' }}>
          {previewText}
        </span>
      ),
    },
    {
      title: '系统字体元数据',
      key: 'meta',
      render: (_, s) => (
        <Space direction="vertical" size={2}>
          <Space wrap>
            <Typography.Text strong>{s.family_name}</Typography.Text>
            <Typography.Text type="secondary">{s.subfamily_name}</Typography.Text>
            {s.is_variable && <Tag color="purple">可变字重 {s.wght_min}–{s.wght_max}</Tag>}
            {s.face_index > 0 && <Tag>TTC face #{s.face_index}</Tag>}
          </Space>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            weight={s.weight} · italic={String(s.italic)} · fsType={s.fs_type ?? '-'} · PostScript: {s.postscript_name ?? '-'}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: '操作',
      key: 'act',
      width: 150,
      render: (_, s) => (
        <Button size="small" onClick={() => void registerSystemFont(s)}>登记引用到项目</Button>
      ),
    },
  ];

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }} data-testid="font-panel">
      {/* 注入当前项目所有导入字体的 @font-face 样式（带 SHA 前 8 位缓存键，防文件外部篡改换脸） */}
      <style data-testid="project-font-face-styles">{fontFaceCss}</style>

      <Card
        size="small"
        title="字体样本文字与依赖健康"
        extra={
          <Space wrap>
            <Button onClick={() => setImportOpen(true)} type="primary" data-testid="btn-open-font-import">
              导入字体到项目
            </Button>
            <Button onClick={() => { void refreshProjectFonts(); void refreshAllCssFonts(); void runMissingCheck(); }}>
              刷新字体列表
            </Button>
          </Space>
        }
      >
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Space wrap>
            <span>预览文字：</span>
            <Input style={{ width: 420 }} value={previewText} onChange={(e) => setPreviewText(e.target.value)} maxLength={80} />
          </Space>
          <div>
            <Space wrap style={{ marginBottom: 8 }}>
              <Typography.Text strong>字体依赖检查（missing-check）</Typography.Text>
              <Button size="small" loading={missingLoading} onClick={() => void runMissingCheck()}>重新检查缺失</Button>
              {missing && (
                <>
                  <Tag color="green">resolved 已匹配：{missing.resolved_count}</Tag>
                  <Tag color={missing.missing_count > 0 ? 'red' : 'default'}>missing 缺失：{missing.missing_count}</Tag>
                  <Tag color={missing.version_mismatch_count > 0 ? 'orange' : 'default'}>version_mismatch 版本差异：{missing.version_mismatch_count}</Tag>
                </>
              )}
            </Space>
            {missing && missing.items.length === 0 && (
              <Typography.Text type="secondary">当前项目未登记任何字体引用。</Typography.Text>
            )}
            {missing && missing.items.length > 0 && (
              <Space direction="vertical" style={{ width: '100%' }} size={8}>
                {missing.items.map((it) => {
                  const pf = cssFonts.find((f) => f.font_id === it.font_id);
                  const needsReplace = it.status === 'missing' || it.status === 'version_mismatch';
                  return (
                    <Alert
                      key={it.font_id}
                      type={it.status === 'resolved' ? 'success' : it.status === 'missing' ? 'error' : 'warning'}
                      showIcon
                      message={
                        <Space wrap>
                          <span>{pf?.family_name ?? it.font_id}</span>
                          <Tag>{it.status}</Tag>
                          <span>{it.message}</span>
                        </Space>
                      }
                      description={
                        <div>
                          {it.used_by.length > 0 && <div>引用位置（受影响方）：{it.used_by.join('、')}</div>}
                          {it.suggestion && <div>{it.suggestion}</div>}
                          {needsReplace && (
                            <Space wrap style={{ marginTop: 8 }}>
                              <Select
                                placeholder="显式选择新的已登记字体进行替换"
                                style={{ width: 320 }}
                                value={replacements[it.font_id]}
                                onChange={(v) => setReplacements((prev) => ({ ...prev, [it.font_id]: v }))}
                                options={cssFonts.map((f) => ({
                                  value: f.font_id,
                                  label: `${f.family_name}（${f.source_type === 'system' ? '系统引用' : '项目导入'}）`,
                                }))}
                              />
                              <Button size="small" type="primary" onClick={() => applyExplicitReplacement(it.font_id)}>
                                确认替换默认字体并保存
                              </Button>
                            </Space>
                          )}
                        </div>
                      }
                    />
                  );
                })}
              </Space>
            )}
          </div>
        </Space>
      </Card>

      <Tabs
        defaultActiveKey="project-fonts"
        items={[
          {
            key: 'project-fonts',
            label: `项目字体库（${total}）`,
            children: (
              <Space direction="vertical" size={12} style={{ width: '100%' }}>
                <Space wrap>
                  <Input.Search
                    placeholder="按家族名搜索（SQL LIKE 分页）"
                    style={{ width: 300 }}
                    allowClear
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    onSearch={() => { setPage(1); void refreshProjectFonts(); }}
                  />
                  <Select
                    placeholder="来源筛选（全部）"
                    allowClear
                    style={{ width: 200 }}
                    value={sourceFilter}
                    onChange={(v) => { setSourceFilter(v); setPage(1); }}
                    options={[
                      { value: 'project_imported', label: '仅项目导入字体' },
                      { value: 'system', label: '仅系统字体引用' },
                    ]}
                  />
                </Space>
                <Table
                  rowKey="font_id"
                  size="small"
                  loading={loading}
                  columns={projectCols}
                  dataSource={items}
                  pagination={{
                    current: page,
                    pageSize,
                    total,
                    showSizeChanger: true,
                    onChange: (p, ps) => { setPage(p); setPageSize(ps); },
                  }}
                />
              </Space>
            ),
          },
          {
            key: 'system-fonts',
            label: '系统字体扫描与身份引用',
            children: (
              <Space direction="vertical" size={12} style={{ width: '100%' }}>
                <Space wrap>
                  <Button type="primary" loading={scanning} onClick={() => void scanSystem()}>
                    扫描本机系统字体（只读，不复制文件）
                  </Button>
                  <Input.Search
                    placeholder="搜索系统字体家族名"
                    style={{ width: 280 }}
                    allowClear
                    value={sysQuery}
                    onChange={(e) => setSysQuery(e.target.value)}
                    onSearch={() => { setSysPage(1); void refreshSystemFonts(); }}
                  />
                  <Button onClick={() => void refreshSystemFonts()}>查询缓存</Button>
                </Space>
                {scanSummary && (
                  <Alert
                    type="info"
                    showIcon
                    message="最近一次扫描统计"
                    description={`扫描文件 ${scanSummary.scanned_files} 个｜本次实际解析文件 ${scanSummary.parsed_font_files} 个｜复用增量缓存文件 ${scanSummary.cached_font_files_reused} 个｜跳过/不支持文件 ${scanSummary.skipped_unsupported_files} 个（如 .fon 位图字体）｜总 face ${scanSummary.total_faces} 个（可选支持 face ${scanSummary.supported_faces} 个）｜耗时 ${Math.round(scanSummary.duration_ms)} ms`}
                  />
                )}
                <Table
                  rowKey="font_key"
                  size="small"
                  loading={sysLoading}
                  columns={sysCols}
                  dataSource={sysItems}
                  pagination={{
                    current: sysPage,
                    pageSize: sysPageSize,
                    total: sysTotal,
                    showTotal: (t) => `可选系统字体共 ${t} 个 face`,
                    onChange: (p, ps) => { setSysPage(p); setSysPageSize(ps); },
                  }}
                />
              </Space>
            ),
          },
        ]}
      />

      <FontImportModal
        open={importOpen}
        api={api}
        projectId={project.id}
        maxFontUploadMb={maxFontUploadMb}
        onClose={() => setImportOpen(false)}
        onImported={() => {
          void refreshProjectFonts();
          void refreshAllCssFonts();
          void runMissingCheck();
        }}
      />

      <Drawer
        title={detail ? `字体详情与许可记录：${detail.family_name}` : '字体详情'}
        open={detail !== null}
        width={560}
        onClose={() => setDetail(null)}
        extra={<Button type="primary" loading={licenseSaving} onClick={() => void saveLicense()}>保存许可备注</Button>}
      >
        {detail && (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Descriptions bordered size="small" column={1}>
              <Descriptions.Item label="font_id">{detail.font_id}</Descriptions.Item>
              <Descriptions.Item label="来源">{detail.source_type === 'system' ? '系统字体身份引用（不复制文件）' : '项目内导入字体'}</Descriptions.Item>
              <Descriptions.Item label="PostScript 名称">{detail.postscript_name ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="字重 / 斜体 / face_index">
                {detail.weight} / {String(detail.italic)} / {detail.face_index}
              </Descriptions.Item>
              <Descriptions.Item label="可变字体">
                {detail.is_variable ? `是（wght 范围 ${detail.wght_min} ~ ${detail.wght_max}）` : '否'}
              </Descriptions.Item>
              <Descriptions.Item label="字体版本">{detail.font_version ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="SHA-256">{detail.expected_sha256 ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="项目相对路径">{detail.relative_path ?? '（系统字体无项目文件路径）'}</Descriptions.Item>
            </Descriptions>

            <Alert
              type="info"
              showIcon
              message={`fsType 嵌入技术标志：${detail.license.fs_type ?? '未读取到'}`}
              description={
                <div>
                  <div>标志位：{detail.license.fs_type_flags.length ? detail.license.fs_type_flags.join('、') : '无特殊限制位（Installable / 默认）'}</div>
                  <div style={{ marginTop: 4 }}>{FS_TYPE_DISCLAIMER}。</div>
                </div>
              }
            />

            <div>
              <Typography.Text strong>字体文件内嵌许可文本（name ID 13）</Typography.Text>
              <Input.TextArea rows={4} readOnly value={detail.license.embedded_license_text ?? '（字体未提供内嵌许可文本）'} />
            </div>
            <div>
              <Typography.Text strong>内嵌许可 URL（name ID 14）：</Typography.Text>{' '}
              {detail.license.embedded_license_url ? (
                <Typography.Link href={detail.license.embedded_license_url} target="_blank" rel="noreferrer">
                  {detail.license.embedded_license_url}
                </Typography.Link>
              ) : (
                <span>无</span>
              )}
            </div>

            <div>
              <Typography.Text strong>用户许可备注（用户自行填写）</Typography.Text>
              <Input.TextArea
                rows={3}
                maxLength={2000}
                value={noteDraft}
                onChange={(e) => setNoteDraft(e.target.value)}
              />
            </div>
            <Checkbox checked={reviewChecked} onChange={(e) => setReviewChecked(e.target.checked)}>
              {LICENSE_REVIEW_CHECKBOX_LABEL}
            </Checkbox>
            <Typography.Text type="secondary">
              当前核对时间戳 user_reviewed_at：{detail.license.user_reviewed_at ?? '未核对（NULL）'}（勾选并保存后记录，取消勾选不会抹除历史时间戳）。
            </Typography.Text>
          </Space>
        )}
      </Drawer>
    </Space>
  );
}
