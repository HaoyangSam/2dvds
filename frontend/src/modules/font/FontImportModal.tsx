import { useState } from 'react';
import { Alert, Button, Checkbox, Input, Modal, Space, Tag, Typography, Upload, message } from 'antd';
import { UploadOutlined } from '@ant-design/icons';
import type { UploadFile } from 'antd';

import { ApiClientError, type ApiClient } from '../../api/client.ts';
import type { FontImportResult } from '../../api/types.ts';
import {
  FONT_COLLECTION_REJECT_HINT,
  FONT_EXTENSION_HINT,
  FONT_UPLOAD_ACCEPT,
  LICENSE_REVIEW_CHECKBOX_LABEL,
  checkFontFileExtension,
} from './licenseText.ts';

interface Props {
  open: boolean;
  api: ApiClient;
  projectId: string;
  maxFontUploadMb: number;
  onClose: () => void;
  onImported: (font: FontImportResult['font']) => void;
}

export default function FontImportModal({ open, api, projectId, maxFontUploadMb, onClose, onImported }: Props) {
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [note, setNote] = useState('');
  const [reviewed, setReviewed] = useState(false);
  const [lastResult, setLastResult] = useState<FontImportResult | null>(null);
  const [uploading, setUploading] = useState(false);

  const closeAndReset = () => {
    setFileList([]);
    setLastResult(null);
    setUploading(false);
    setReviewed(false);
    setNote('');
    onClose();
  };

  return (
    <Modal
      title="导入字体到当前项目（multipart/form-data 浏览器上传）"
      open={open}
      onCancel={closeAndReset}
      footer={[
        <Button key="close" onClick={closeAndReset} type={lastResult ? 'primary' : 'default'}>
          完成并关闭
        </Button>,
      ]}
      width={680}
      data-testid="font-import-modal"
    >
      <Space direction="vertical" size={14} style={{ width: '100%' }}>
        <Alert
          type="info"
          showIcon
          message={FONT_EXTENSION_HINT}
          description={
            <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
              <li>当前配置大小上限：{maxFontUploadMb} MB（流式分块读取，超限立即中止并清理临时文件）。</li>
              <li>{FONT_COLLECTION_REJECT_HINT}。</li>
              <li>后端会校验真实文件头 magic 与 fontTools 结构解析，文本改后缀或截断文件会被拒绝（422）。</li>
              <li>导入文件写入 assets/fonts/&lt;资产ID&gt;_v1.&lt;扩展名&gt;，绝不使用你的原始文件名拼接磁盘路径。</li>
            </ul>
          }
        />
        <div>
          <Typography.Text strong>选择本地字体文件</Typography.Text>
          {!reviewed && (
            <div style={{ marginTop: 4 }}>
              <Typography.Text type="secondary">请先勾选下方许可核对确认后再选择文件（未勾选禁止导入，按钮与后端双重拦截）。</Typography.Text>
            </div>
          )}
          <div style={{ marginTop: 8 }}>
            <Upload
              accept={FONT_UPLOAD_ACCEPT}
              maxCount={1}
              disabled={!reviewed}
              fileList={fileList}
              customRequest={async (options) => {
                const raw = options.file as File;
                if (!reviewed) {
                  const gateMsg = '请先勾选许可核对确认后再导入字体（confirm_license_reviewed=false）';
                  message.error(gateMsg);
                  options.onError?.(new Error(gateMsg));
                  return;
                }
                const chk = checkFontFileExtension(raw.name);
                if (!chk.ok) {
                  message.error(chk.reason);
                  options.onError?.(new Error(chk.reason));
                  return;
                }
                setUploading(true);
                setLastResult(null);
                try {
                  const res = await api.uploadFont(projectId, raw, {
                    userLicenseNote: note,
                    confirmLicenseReviewed: reviewed,
                    onProgress: (percent) => options.onProgress?.({ percent }),
                  });
                  options.onSuccess?.(res);
                  setLastResult(res);
                  message.success(res.message);
                  onImported(res.font);
                } catch (err) {
                  const text = err instanceof ApiClientError ? `【${err.code} / HTTP ${err.status}】${err.message}` : String(err);
                  options.onError?.(err as Error);
                  Modal.error({ title: '字体导入未通过校验', content: text, width: 620 });
                } finally {
                  setUploading(false);
                }
              }}
              onChange={(info) => setFileList(info.fileList.slice(-1))}
            >
              <Button icon={<UploadOutlined />} loading={uploading} disabled={!reviewed}>选择本地字体文件</Button>
            </Upload>
          </div>
        </div>

        <div>
          <Typography.Text strong>字体来源 / 许可备注（可选，仅作记录）</Typography.Text>
          <Input.TextArea
            rows={2}
            maxLength={2000}
            placeholder="例如：个人付费购买于字体官网 / 开源 SIL OFL 字体官网下载……"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </div>

        <Checkbox checked={reviewed} onChange={(e) => setReviewed(e.target.checked)} data-testid="checkbox-license-review">
          {LICENSE_REVIEW_CHECKBOX_LABEL}
        </Checkbox>
        <Typography.Text type="secondary">
          勾选仅记录 user_reviewed_at 时间戳，软件不会生成“已授权/可商用”等任何布尔结论。
        </Typography.Text>

        {lastResult && (
          <Alert
            type="success"
            showIcon
            data-testid="import-success-banner"
            message={
              <Space wrap>
                <span>{lastResult.message}</span>
                {lastResult.deduplicated && <Tag color="blue">SHA-256 去重关联</Tag>}
              </Space>
            }
            description={`字体家族：${lastResult.font.family_name}（${lastResult.font.subfamily_name}）｜font_id：${lastResult.font.font_id}｜项目内相对路径：${lastResult.font.relative_path ?? '-'}`}
          />
        )}
      </Space>
    </Modal>
  );
}
