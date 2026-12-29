import { Alert, Button, Card, Col, Descriptions, Divider, Input, InputNumber, Row, Select, Space, Tag, Typography } from 'antd';
import type { ProjectEntity } from '../../api/types.ts';
import { validateDraftClient, type WorkspaceDraft } from '../../workspace/draftModel.ts';

interface Props {
  project: ProjectEntity;
  dbSchemaVersion: number | null;
  openDirectory: string | null;
  draft: WorkspaceDraft;
  committedDraft: WorkspaceDraft;
  isDirty: boolean;
  saving: boolean;
  canUndo: boolean;
  canRedo: boolean;
  undoCount: number;
  redoCount: number;
  lastAutosavedAt: string | null;
  deferredRecoveryCount: number;
  onEditDraft: (next: WorkspaceDraft, mergeKey: string | null, label: string) => void;
  onSave: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onReloadLatest: () => void;
  onShowRecoveryDrafts: () => void;
}

export default function OverviewSettingsTab(props: Props) {
  const { project, draft, onEditDraft } = props;
  const issues = validateDraftClient(draft);
  const issueFor = (field: string) => issues.find((i) => i.field === field)?.message;

  const editSettings = <K extends keyof WorkspaceDraft['settings']>(
    key: K,
    value: WorkspaceDraft['settings'][K],
  ) => {
    onEditDraft({ ...draft, settings: { ...draft.settings, [key]: value } }, `project-settings:${key}`, `修改媒体参数 ${key}`);
  };

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }} data-testid="overview-tab">
      {props.deferredRecoveryCount > 0 && (
        <Alert
          type="warning"
          showIcon
          message={`尚有 ${props.deferredRecoveryCount} 份异常恢复草稿等待处理（稍后决定）`}
          action={
            <Button size="small" onClick={props.onShowRecoveryDrafts}>
              查看恢复草稿
            </Button>
          }
        />
      )}
      <Card
        size="small"
        title={
          <Space wrap>
            <span>已提交项目信息</span>
            <Tag color="blue">revision r{project.revision}</Tag>
            <span data-testid="overview-dirty-state">
              {props.isDirty ? <Tag color="gold">未保存更改（黄色标记）</Tag> : <Tag color="green">已保存 · 与主表一致</Tag>}
            </span>
          </Space>
        }
        extra={
          <Space wrap>
            <Button size="small" onClick={props.onUndo} title="快捷键 Ctrl+Z">
              撤销 ({props.undoCount})
            </Button>
            <Button size="small" onClick={props.onRedo} title="快捷键 Ctrl+Y">
              重做 ({props.redoCount})
            </Button>
            <Button size="small" onClick={props.onReloadLatest}>
              重新载入主表
            </Button>
            <Button size="small" type="primary" onClick={props.onSave} loading={props.saving} id="btn-save-overview">
              保存 (Ctrl+S)
            </Button>
          </Space>
        }
      >
        <Descriptions bordered size="small" column={{ xs: 1, sm: 2, md: 3 }}>
          <Descriptions.Item label="项目 ID">{project.id}</Descriptions.Item>
          <Descriptions.Item label="业务 schema_version">v{project.schema_version}</Descriptions.Item>
          <Descriptions.Item label="数据库迁移版本">{props.dbSchemaVersion ? `v${props.dbSchemaVersion}` : '-'}</Descriptions.Item>
          <Descriptions.Item label="当前默认字体 ID">{draft.default_font_id ?? '未设置'}</Descriptions.Item>
          <Descriptions.Item label="项目目录" span={2}>
            {props.openDirectory ?? '-'}
          </Descriptions.Item>
          <Descriptions.Item label="创建时间">{project.created_at}</Descriptions.Item>
          <Descriptions.Item label="最近提交时间">{project.updated_at}</Descriptions.Item>
          <Descriptions.Item label="草稿保护状态">
            {props.lastAutosavedAt ? `最近自动保存保护：${props.lastAutosavedAt}` : '尚无本次会话自动保护记录'}
          </Descriptions.Item>
        </Descriptions>
      </Card>

      <Card size="small" title="项目基本信息（会话草稿 Draft，保存后写入 SQLite 主表）">
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <div>
            <Typography.Text strong>项目名称</Typography.Text>
            <Input
              id="input-project-name"
              data-testid="input-project-name"
              value={draft.name}
              status={issueFor('name') ? 'error' : undefined}
              maxLength={200}
              placeholder="输入项目名称"
              onChange={(e) => onEditDraft({ ...draft, name: e.target.value }, 'project-name', '编辑项目名称')}
            />
            {issueFor('name') && <Typography.Text type="danger">{issueFor('name')}</Typography.Text>}
          </div>
          <div>
            <Typography.Text strong>项目描述</Typography.Text>
            <Input.TextArea
              id="input-project-desc"
              data-testid="input-project-desc"
              rows={3}
              maxLength={2000}
              value={draft.description}
              placeholder="输入项目备注与制作说明"
              onChange={(e) => onEditDraft({ ...draft, description: e.target.value }, 'project-desc', '编辑项目描述')}
            />
          </div>
        </Space>
      </Card>

      <Card size="small" title="媒体规格（强类型约束，宽高需为偶数以兼容 yuv420p）">
        {issues.length > 0 && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 12 }}
            message="当前草稿存在参数规则提示（可继续编辑，保存时后端会再次严格校验）"
            description={<ul style={{ margin: 0, paddingLeft: 20 }}>{issues.map((i) => <li key={i.field}>{i.message}</li>)}</ul>}
          />
        )}
        <Row gutter={[16, 16]}>
          <Col xs={24} sm={12} md={6}>
            <Typography.Text>画面宽度 (px，偶数)</Typography.Text>
            <InputNumber
              id="input-media-width"
              data-testid="input-media-width"
              style={{ width: '100%' }}
              min={16}
              max={16384}
              value={draft.settings.width}
              status={issueFor('settings.width') ? 'error' : undefined}
              onChange={(v) => editSettings('width', typeof v === 'number' ? v : 1920)}
            />
          </Col>
          <Col xs={24} sm={12} md={6}>
            <Typography.Text>画面高度 (px，偶数)</Typography.Text>
            <InputNumber
              id="input-media-height"
              data-testid="input-media-height"
              style={{ width: '100%' }}
              min={16}
              max={16384}
              value={draft.settings.height}
              status={issueFor('settings.height') ? 'error' : undefined}
              onChange={(v) => editSettings('height', typeof v === 'number' ? v : 1080)}
            />
          </Col>
          <Col xs={24} sm={12} md={6}>
            <Typography.Text>帧率分子 fps_num</Typography.Text>
            <InputNumber
              id="input-fps-num"
              style={{ width: '100%' }}
              min={1}
              value={draft.settings.fps_num}
              onChange={(v) => editSettings('fps_num', typeof v === 'number' ? v : 30)}
            />
          </Col>
          <Col xs={24} sm={12} md={6}>
            <Typography.Text>帧率分母 fps_den（精确分数）</Typography.Text>
            <InputNumber
              id="input-fps-den"
              style={{ width: '100%' }}
              min={1}
              value={draft.settings.fps_den}
              onChange={(v) => editSettings('fps_den', typeof v === 'number' ? v : 1)}
            />
          </Col>
          <Col xs={24} span={12} md={8}>
            <Typography.Text>常用帧率预设</Typography.Text>
            <Select
              style={{ width: '100%' }}
              value={`${draft.settings.fps_num}/${draft.settings.fps_den}`}
              options={[
                { label: '30 fps（30/1）', value: '30/1' },
                { label: '29.97 fps（30000/1001，NTSC 精确分数）', value: '30000/1001' },
                { label: '24 fps（24/1）', value: '24/1' },
                { label: '60 fps（60/1）', value: '60/1' },
              ]}
              onChange={(val) => {
                const [n, d] = val.split('/').map(Number);
                onEditDraft(
                  { ...draft, settings: { ...draft.settings, fps_num: n, fps_den: d } },
                  null,
                  `切换帧率为 ${n}/${d}`,
                );
              }}
            />
          </Col>
          <Col xs={12} md={8}>
            <Typography.Text>像素宽高比 PAR（分子/分母）</Typography.Text>
            <Space style={{ width: '100%' }}>
              <InputNumber
                min={1}
                value={draft.settings.par_num}
                onChange={(v) => editSettings('par_num', typeof v === 'number' ? v : 1)}
              />
              <span>/</span>
              <InputNumber
                min={1}
                value={draft.settings.par_den}
                onChange={(v) => editSettings('par_den', typeof v === 'number' ? v : 1)}
              />
            </Space>
          </Col>
          <Col xs={12} md={8}>
            <Typography.Text>音频采样率 (Hz)</Typography.Text>
            <Select
              style={{ width: '100%' }}
              value={draft.settings.audio_sample_rate}
              options={[
                { label: '48000 Hz', value: 48000 },
                { label: '44100 Hz', value: 44100 },
              ]}
              onChange={(v) => editSettings('audio_sample_rate', v)}
            />
          </Col>
          <Col xs={12} md={8}>
            <Typography.Text>容器格式</Typography.Text>
            <Select
              style={{ width: '100%' }}
              value={draft.settings.container}
              options={[
                { label: 'mp4', value: 'mp4' },
                { label: 'mov', value: 'mov' },
              ]}
              onChange={(v) => editSettings('container', v)}
            />
          </Col>
          <Col xs={12} md={8}>
            <Typography.Text>目标视频编码标签</Typography.Text>
            <Select
              style={{ width: '100%' }}
              value={draft.settings.video_codec}
              options={[
                { label: 'h264', value: 'h264' },
                { label: 'hevc', value: 'hevc' },
              ]}
              onChange={(v) => editSettings('video_codec', v)}
            />
          </Col>
          <Col xs={12} md={8}>
            <Typography.Text>像素格式（固定兼容基线）</Typography.Text>
            <Input value={draft.settings.color.pixel_format} readOnly />
          </Col>
        </Row>
        <Divider />
        <Typography.Text type="secondary">
          撤销/重做作用域：project_settings:{project.id}（栈上限 100 步，连续 500ms 内同字段输入自动合并；仅驻留内存，不写库；保存后可继续撤销，关闭/恢复草稿/备份恢复时清空）。
          当前栈：撤销 {props.undoCount} 步 / 重做 {props.redoCount} 步；未保存基准 revision r{props.project.revision}。
        </Typography.Text>
      </Card>
    </Space>
  );
}
