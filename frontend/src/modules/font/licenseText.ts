/** 字体许可与预览纯逻辑：严格文案、CSS family 与 @font-face 生成。 */
import type { ProjectFontItem } from '../../api/types.ts';

/** 路线第六章严格锁定的勾选框原文，一字不差。 */
export const LICENSE_REVIEW_CHECKBOX_LABEL =
  '我已自行核对字体的来源与使用/分发许可条款（本确认仅作操作记录，不代表软件出具授权结论）';

export const FS_TYPE_DISCLAIMER = '此字段仅为字体内嵌技术标志，不构成商业使用或再分发许可证明';

export const FONT_UPLOAD_ACCEPT = '.ttf,.otf,.woff,.woff2';

export const FONT_COLLECTION_REJECT_HINT = '集合字体导入暂未开放，请选择单字体 TTF/OTF 或系统内直接引用';

export const FONT_EXTENSION_HINT = '支持 .ttf / .otf / .woff / .woff2，默认上限 50MB（可在系统设置调整）；不开放 .ttc 上传导入。';

/** 前端仅为展示过滤文件名末尾扩展名，真实安全校验由后端 magic+fontTools 执行。 */
export function checkFontFileExtension(fileName: string): { ok: boolean; reason?: string } {
  const lower = fileName.toLowerCase();
  if (lower.endsWith('.ttc')) {
    return { ok: false, reason: FONT_COLLECTION_REJECT_HINT };
  }
  if (!/\.(ttf|otf|woff|woff2)$/.test(lower)) {
    return { ok: false, reason: '仅支持 .ttf / .otf / .woff / .woff2 格式字体文件' };
  }
  return { ok: true };
}

/** 系统字体预览直接用 CSS font-family（不请求后端文件流，避免 TTC 永远显示 face 0）；导入字体使用独立 @font-face 别名。 */
export function importedPreviewFamily(fontId: string): string {
  return `pf_${fontId}`;
}

export function previewCssFamilyForProjectFont(font: ProjectFontItem): string {
  if (font.source_type === 'project_imported') {
    return `"${importedPreviewFamily(font.font_id)}", sans-serif`;
  }
  return `"${font.family_name}", sans-serif`;
}

export function buildImportedFontFaceCss(projectId: string, font: ProjectFontItem, baseApiUrl = '/api/v1'): string {
  if (font.source_type !== 'project_imported') return '';
  const sha8 = (font.expected_sha256 ?? '').slice(0, 8);
  const url = `${baseApiUrl}/projects/${encodeURIComponent(projectId)}/fonts/${encodeURIComponent(font.font_id)}/file?v=${encodeURIComponent(sha8)}`;
  const formatHint = font.relative_path?.endsWith('.woff2') ? 'woff2' : font.relative_path?.endsWith('.woff') ? 'woff' : font.relative_path?.endsWith('.otf') ? 'opentype' : 'truetype';
  return `@font-face { font-family: "${importedPreviewFamily(font.font_id)}"; src: url("${url}") format("${formatHint}"); font-weight: ${font.weight}; font-style: ${font.italic ? 'italic' : 'normal'}; font-display: swap; }`;
}
