import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, ConfigProvider, Descriptions, Input, Space, Tag, Typography } from 'antd';
import zhCN from 'antd/locale/zh_CN';

import { ApiClient, ApiClientError } from './api/client.ts';
import type { ApiWarning, HealthResponse, ProjectEntity } from './api/types.ts';
import { HistoryStack } from './editor/history.ts';

function makeCommandId(): string {
  const bytes = new Uint8Array(12);
  globalThis.crypto.getRandomValues(bytes);
  return 'cmd_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

export default function App() {
  const [warnings, setWarnings] = useState<ApiWarning[]>([]);
  const clientRef = useRef<ApiClient | null>(null);
  if (clientRef.current === null) {
    clientRef.current = new ApiClient({
      baseUrl: '/api/v1',
      onWarning: (ws) => setWarnings((prev) => [...prev, ...ws]),
    });
  }
  const api = clientRef.current;

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);

  const [directory, setDirectory] = useState('');
  const [createName, setCreateName] = useState('1A联调测试项目');
  const [project, setProject] = useState<ProjectEntity | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [nameInput, setNameInput] = useState('');
  const [busy, setBusy] = useState(false);

  const historyRef = useRef(new HistoryStack({ max_steps: 100, merge_window_ms: 500 }));
  const [, forceTick] = useState(0);
  const [errorInfo, setErrorInfo] = useState<{ code: string; message: string; requestId: string | null; status: number } | null>(null);

  const reportError = (err: unknown) => {
    if (err instanceof ApiClientError) {
      setErrorInfo({ code: err.code, message: err.message, requestId: err.requestId, status: err.status });
    } else {
      setErrorInfo({ code: 'UNEXPECTED_ERROR', message: err instanceof Error ? err.message : String(err), requestId: null, status: 0 });
    }
  };

  const refreshHealth = async () => {
    setHealthLoading(true);
    setHealthError(null);
    try {
      const h = await api.health();
      setHealth(h);
    } catch (err) {
      setHealth(null);
      setHealthError(err instanceof Error ? err.message : String(err));
      reportError(err);
    } finally {
      setHealthLoading(false);
    }
  };

  useEffect(() => {
    void refreshHealth();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const applyOpened = (p: ProjectEntity, sid: string | null) => {
    setProject(p);
    setSessionId(sid);
    setNameInput(p.name);
    historyRef.current.clear();
    forceTick((n) => n + 1);
  };

  const handleCreate = async () => {
    setBusy(true);
    try {
      const res = await api.createProject({ directory: directory.trim(), name: createName });
      applyOpened(res.project, res.session_id);
      setErrorInfo(null);
    } catch (err) {
      reportError(err);
    } finally {
      setBusy(false);
    }
  };

  const handleOpen = async () => {
    setBusy(true);
    try {
      const res = await api.openProject({ directory: directory.trim() });
      applyOpened(res.project, res.session_id);
      setErrorInfo(null);
    } catch (err) {
      reportError(err);
    } finally {
      setBusy(false);
    }
  };

  const handleClose = async () => {
    setBusy(true);
    try {
      await api.closeProject();
      setProject(null);
      setSessionId(null);
      historyRef.current.clear();
      forceTick((n) => n + 1);
      setErrorInfo(null);
    } catch (err) {
      reportError(err);
    } finally {
      setBusy(false);
    }
  };

  const handleSave = async () => {
    if (!project) return;
    setBusy(true);
    try {
      const res = await api.saveProject({
        command_id: makeCommandId(),
        base_revision: project.revision,
        name: nameInput,
      });
      applyOpened(res.project, sessionId);
      setErrorInfo(null);
    } catch (err) {
      reportError(err);
    } finally {
      setBusy(false);
    }
  };

  const handleNameChange = (value: string) => {
    historyRef.current.record({ v: nameInput }, { v: value }, { label: '编辑项目名称', merge_key: 'project-name-input' });
    setNameInput(value);
    forceTick((n) => n + 1);
  };

  const handleUndo = () => {
    const res = historyRef.current.undo({ v: nameInput });
    if (res.applied) setNameInput(res.state.v);
    forceTick((n) => n + 1);
  };

  const handleRedo = () => {
    const res = historyRef.current.redo({ v: nameInput });
    if (res.applied) setNameInput(res.state.v);
    forceTick((n) => n + 1);
  };

  return (
    <ConfigProvider locale={zhCN}>
      <div style={{ maxWidth: 920, margin: '24px auto', padding: '0 16px' }}>
        <Typography.Title level={3}>2dvds · 阶段 1A 前后端联调验收页</Typography.Title>
        <Alert
          type="info"
          showIcon
          message="本页面仅用于 1A-4 前后端通信、项目闭环与撤销/重做基础联调验证，非最终桌面 UI。"
          style={{ marginBottom: 16 }}
        />

        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          <Card title="后端健康检查" size="small">
            <Space wrap>
              {health ? (
                <span id="health-status">
                  <Tag color="green">后端正常 · {health.status}</Tag>
                </span>
              ) : (
                <span id="health-status">
                  <Tag color="red">后端未连接</Tag>
                </span>
              )}
              {health && (
                <span id="health-version">
                  应用版本 {health.app_version} / Schema v{health.core_schema_version}
                </span>
              )}
              {healthError && <Typography.Text type="secondary">{healthError}</Typography.Text>}
              <Button size="small" onClick={() => void refreshHealth()} loading={healthLoading}>
                重新检测
              </Button>
            </Space>
          </Card>

          <Card title="项目闭环与本地草稿名称撤销/重做" size="small">
            <Space direction="vertical" style={{ width: '100%' }} size={12}>
              <Space wrap style={{ width: '100%' }}>
                <Input
                  id="project-dir-input"
                  placeholder="输入项目目录（须为空目录或不存在的新目录）"
                  style={{ width: 460 }}
                  value={directory}
                  onChange={(e) => setDirectory(e.target.value)}
                />
                <Input
                  placeholder="新建项目名称"
                  style={{ width: 200 }}
                  value={createName}
                  onChange={(e) => setCreateName(e.target.value)}
                />
              </Space>
              <Space wrap>
                <Button type="primary" disabled={busy || !directory.trim()} onClick={() => void handleCreate()}>
                  新建并打开项目
                </Button>
                <Button disabled={busy || !directory.trim()} onClick={() => void handleOpen()}>
                  打开已有项目
                </Button>
                <Button disabled={busy || !project} onClick={() => void handleClose()}>
                  关闭当前项目
                </Button>
              </Space>

              {project && (
                <>
                  <Descriptions bordered size="small" column={2}>
                    <Descriptions.Item label="项目名称">
                      <span id="project-name-value">{project.name}</span>
                    </Descriptions.Item>
                    <Descriptions.Item label="当前 revision">
                      <span id="project-revision-value">{project.revision}</span>
                    </Descriptions.Item>
                    <Descriptions.Item label="项目 ID">
                      <span id="project-id-value">{project.id}</span>
                    </Descriptions.Item>
                    <Descriptions.Item label="会话 ID">{sessionId ?? '-'}</Descriptions.Item>
                  </Descriptions>
                  <Space wrap>
                    <Input
                      id="name-edit-input"
                      addonBefore="待保存名称"
                      style={{ width: 360 }}
                      value={nameInput}
                      onChange={(e) => handleNameChange(e.target.value)}
                    />
                    <Button type="primary" disabled={busy || nameInput === project.name} onClick={() => void handleSave()}>
                      手动保存到 SQLite
                    </Button>
                    <Button disabled={!historyRef.current.canUndo} onClick={handleUndo}>
                      撤销本地编辑
                    </Button>
                    <Button disabled={!historyRef.current.canRedo} onClick={handleRedo}>
                      重做本地编辑
                    </Button>
                    <span id="history-depth-text">
                      撤销栈 {historyRef.current.undoCount} / 重做栈 {historyRef.current.redoCount}
                    </span>
                  </Space>
                </>
              )}
            </Space>
          </Card>

          {errorInfo && (
            <div id="last-error">
              <Alert
                type="error"
                showIcon
                message={`错误 ${errorInfo.code}（HTTP ${errorInfo.status}）`}
                description={`${errorInfo.message}｜request_id: ${errorInfo.requestId ?? '无'}`}
              />
            </div>
          )}

          {warnings.length > 0 && (
            <Card size="small" title="服务端 warnings">
              <ul id="warnings-list" style={{ margin: 0, paddingLeft: 20 }}>
                {warnings.map((w, idx) => (
                  <li key={`${w.code}-${idx}`}>
                    [{w.code}] {w.message}
                    {w.suggestion ? `（建议：${w.suggestion}）` : ''}
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </Space>
      </div>
    </ConfigProvider>
  );
}
