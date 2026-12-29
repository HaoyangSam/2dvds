import assert from 'node:assert/strict';
import test from 'node:test';

import {
  LICENSE_REVIEW_CHECKBOX_LABEL,
  buildImportedFontFaceCss,
  checkFontFileExtension,
  previewCssFamilyForProjectFont,
} from '../../modules/font/licenseText.ts';
import { LEFT_NAV_ITEMS } from '../navConfig.ts';
import {
  applyRecoveryContentToDraft,
  draftEquals,
  draftFromProject,
  isDraftDirty,
  validateDraftClient,
} from '../draftModel.ts';
import type { ProjectEntity, ProjectFontItem } from '../../api/types.ts';

const baseEntity: ProjectEntity = {
  id: 'proj_test1',
  name: '示例项目',
  description: '说明',
  schema_version: 1,
  revision: 1,
  settings: {
    width: 1920,
    height: 1080,
    fps_num: 30,
    fps_den: 1,
    par_num: 1,
    par_den: 1,
    color: {
      working_color_space: 'sRGB',
      output_primaries: 'bt709',
      output_transfer: 'bt709',
      output_matrix: 'bt709',
      pixel_format: 'yuv420p',
    },
    container: 'mp4',
    video_codec: 'h264',
    audio_sample_rate: 48000,
    audio_channels: 2,
    audio_codec: 'aac',
  },
  provenance: null,
  created_at: '2026-12-29T00:00:00+00:00',
  updated_at: '2026-12-29T00:00:00+00:00',
};

test('左侧导航严格为原 6 项，除项目主页外均带“未实现 · 计划阶段”标注', () => {
  assert.deepEqual(
    LEFT_NAV_ITEMS.map((i) => i.label),
    ['项目主页', '角色资产', '场景资产', '动作与表情', '视频制作', '素材库'],
  );
  assert.equal(LEFT_NAV_ITEMS[0].implementedIn1B, true);
  for (const item of LEFT_NAV_ITEMS.slice(1)) {
    assert.equal(item.implementedIn1B, false);
    assert.ok(item.stageLabel && item.stageLabel.startsWith('未实现 · 计划阶段 '));
  }
});

test('勾选框文案严格与定稿一致，导入字体与系统字体预览 CSS 路径分离', () => {
  assert.equal(
    LICENSE_REVIEW_CHECKBOX_LABEL,
    '我已自行核对字体的来源与使用/分发许可条款（本确认仅作操作记录，不代表软件出具授权结论）',
  );
  const baseFont: ProjectFontItem = {
    font_id: 'font_abc',
    font_asset_id: 'asset_abc',
    asset_revision: 1,
    source_type: 'project_imported',
    system_font_key: null,
    family_name: 'My Font',
    subfamily_name: 'Regular',
    postscript_name: 'MyFont-Regular',
    weight: 400,
    italic: false,
    face_index: 0,
    is_variable: false,
    wght_min: null,
    wght_max: null,
    font_version: '1.0',
    expected_sha256: '1234567890abcdef',
    relative_path: 'assets/fonts/asset_abc_v1.woff2',
    original_filename: 'my.woff2',
    is_default: false,
    license: { fs_type: null, fs_type_flags: [], embedded_license_text: null, embedded_license_url: null, user_license_note: '', user_reviewed_at: null },
    created_at: 't',
    updated_at: 't',
  };
  assert.equal(previewCssFamilyForProjectFont(baseFont), '"pf_font_abc", sans-serif');
  const css = buildImportedFontFaceCss('proj_1', baseFont);
  assert.ok(css.includes('/api/v1/projects/proj_1/fonts/font_abc/file?v=12345678'));
  assert.ok(css.includes('format("woff2")'));
  const sysFont = { ...baseFont, source_type: 'system' as const };
  assert.equal(previewCssFamilyForProjectFont(sysFont), '"My Font", sans-serif');
  assert.equal(buildImportedFontFaceCss('proj_1', sysFont), '');

  assert.equal(checkFontFileExtension('ok.TTF').ok, true);
  assert.equal(checkFontFileExtension('pack.ttc').ok, false);
  assert.equal(checkFontFileExtension('evil.exe').ok, false);
});

test('草稿脏标记与恢复草稿载入（纯内存不自动改主表）及偶数尺寸校验', () => {
  const committed = draftFromProject(baseEntity, null);
  assert.equal(draftEquals(committed, draftFromProject(baseEntity, null)), true);
  const edited = { ...committed, name: '未保存新名字' };
  assert.equal(isDraftDirty(committed, edited), true);
  assert.equal(validateDraftClient(edited).length, 0);

  const oddSize = { ...committed, settings: { ...committed.settings, width: 1279 } };
  assert.ok(validateDraftClient(oddSize).some((i) => i.field === 'settings.width'));

  const recovered = applyRecoveryContentToDraft(committed, { name: '崩溃前草稿名', default_font_id: 'font_abc' });
  assert.equal(recovered.name, '崩溃前草稿名');
  assert.equal(recovered.default_font_id, 'font_abc');
  assert.equal(committed.name, '示例项目'); // 原 committed 不被修改
  assert.equal(isDraftDirty(committed, recovered), true);
});
