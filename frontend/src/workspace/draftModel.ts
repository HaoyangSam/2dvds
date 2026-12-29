/** 前端三态模型（Committed / Draft / Recovery Draft）纯函数操作，与 HistoryStack 协同。 */
import type { AutosaveDraftContent, ProjectEntity, ProjectMediaSettings, RecoveryDraftInfo } from '../api/types.ts';
import { cloneValue } from '../editor/patch.ts';

export interface WorkspaceDraft {
  name: string;
  description: string;
  settings: ProjectMediaSettings;
  default_font_id: string | null;
}

export function draftFromProject(project: ProjectEntity, defaultFontId: string | null = null): WorkspaceDraft {
  return {
    name: project.name,
    description: project.description ?? '',
    settings: cloneValue(project.settings),
    default_font_id: defaultFontId,
  };
}

export function draftContent(draft: WorkspaceDraft): AutosaveDraftContent {
  return {
    name: draft.name,
    description: draft.description,
    settings: cloneValue(draft.settings),
    default_font_id: draft.default_font_id,
  };
}

export function draftEquals(a: WorkspaceDraft, b: WorkspaceDraft): boolean {
  return (
    a.name === b.name &&
    a.description === b.description &&
    a.default_font_id === b.default_font_id &&
    JSON.stringify(a.settings) === JSON.stringify(b.settings)
  );
}

export function isDraftDirty(committed: WorkspaceDraft, draft: WorkspaceDraft): boolean {
  return !draftEquals(committed, draft);
}

export function countDraftFieldDiffs(base: WorkspaceDraft, content: AutosaveDraftContent): string[] {
  const diffs: string[] = [];
  if (content.name !== undefined && content.name !== null && content.name !== base.name) diffs.push('name');
  if (content.description !== undefined && content.description !== null && content.description !== base.description) {
    diffs.push('description');
  }
  if (content.settings && JSON.stringify(content.settings) !== JSON.stringify(base.settings)) diffs.push('settings');
  if (content.default_font_id !== undefined && content.default_font_id !== base.default_font_id) {
    diffs.push('default_font_id');
  }
  return diffs;
}

/** 把恢复草稿内容载入到编辑器草稿态（绝不直接改主表，由用户手动保存正式生效）。 */
export function applyRecoveryContentToDraft(current: WorkspaceDraft, content: AutosaveDraftContent): WorkspaceDraft {
  return {
    name: content.name ?? current.name,
    description: content.description ?? current.description,
    settings: content.settings ? cloneValue(content.settings) : cloneValue(current.settings),
    default_font_id: content.default_font_id !== undefined ? content.default_font_id : current.default_font_id,
  };
}

/** 将默认字体 ID 从非空改成新 ID 时生成草稿（用于显式替换缺失引用）。 */
export function withDefaultFontId(draft: WorkspaceDraft, fontId: string | null): WorkspaceDraft {
  return { ...draft, default_font_id: fontId };
}

export interface ClientDraftIssue {
  field: string;
  message: string;
}

export function validateDraftClient(draft: WorkspaceDraft): ClientDraftIssue[] {
  const issues: ClientDraftIssue[] = [];
  if (!draft.name.trim()) issues.push({ field: 'name', message: '项目名称不能为空' });
  if (!Number.isInteger(draft.settings.width) || draft.settings.width <= 0 || draft.settings.width % 2 !== 0) {
    issues.push({ field: 'settings.width', message: '输出宽度必须为大于 0 的偶数整数（编码 yuv420p 要求）' });
  }
  if (!Number.isInteger(draft.settings.height) || draft.settings.height <= 0 || draft.settings.height % 2 !== 0) {
    issues.push({ field: 'settings.height', message: '输出高度必须为大于 0 的偶数整数' });
  }
  if (!Number.isInteger(draft.settings.fps_num) || draft.settings.fps_num <= 0) {
    issues.push({ field: 'settings.fps_num', message: '帧率分子必须为正整数' });
  }
  if (!Number.isInteger(draft.settings.fps_den) || draft.settings.fps_den <= 0) {
    issues.push({ field: 'settings.fps_den', message: '帧率分母必须为正整数' });
  }
  return issues;
}

export function describeRecoveryDraft(item: RecoveryDraftInfo, committed: WorkspaceDraft): string {
  const diffs = countDraftFieldDiffs(committed, item.content);
  const fieldNames = diffs.length ? diffs.join('、') : '无字段差异（仅重复草稿）';
  const cls = item.classification === 'clean_recovery' ? '与当前主表版本一致' : `基于旧版本 r${item.base_revision}（当前主表 r${item.current_revision}）`;
  return `保存时间 ${item.created_at} · ${cls} · 涉及差异：${fieldNames}`;
}
