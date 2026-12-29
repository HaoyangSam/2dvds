/** 桌面工作区导航与未实现模块阶段标注配置（纯数据，供界面渲染与 Node 测试共用）。 */

export interface LeftNavItem {
  key: string;
  label: string;
  implementedIn1B: boolean;
  plannedStage: string | null;
  stageLabel: string | null;
  description: string;
}

/** 左侧导航严格为原 6 项，除“项目主页”外均为 ModulePlaceholderPage。 */
export const LEFT_NAV_ITEMS: readonly LeftNavItem[] = [
  {
    key: 'home',
    label: '项目主页',
    implementedIn1B: true,
    plannedStage: null,
    stageLabel: null,
    description: '项目概览与设置、备份恢复与自动保存、字体管理、路径健康与硬件配置',
  },
  {
    key: 'characters',
    label: '角色资产',
    implementedIn1B: false,
    plannedStage: '2',
    stageLabel: '未实现 · 计划阶段 2',
    description: '角色部件（parts/）组装、部件父子关系与角色模板将在阶段 2 开放；当前阶段仅提供底层数据与字体/项目基础。',
  },
  {
    key: 'scenes',
    label: '场景资产',
    implementedIn1B: false,
    plannedStage: '3',
    stageLabel: '未实现 · 计划阶段 3',
    description: '场景搭建、角色实例与图层排列将在后续场景阶段开放，阶段 1B 不提前实现。',
  },
  {
    key: 'motions',
    label: '动作与表情',
    implementedIn1B: false,
    plannedStage: '3',
    stageLabel: '未实现 · 计划阶段 3',
    description: '动作模板注册、表情切换与动画时间轴编排将在动作与表情阶段开放。',
  },
  {
    key: 'video',
    label: '视频制作',
    implementedIn1B: false,
    plannedStage: '5',
    stageLabel: '未实现 · 计划阶段 5',
    description: '分镜、字幕文字排版与成片预览导出将在视频制作阶段开放（编码加速偏好可在项目主页提前配置，第 7 阶段生效）。',
  },
  {
    key: 'library',
    label: '素材库',
    implementedIn1B: false,
    plannedStage: '2',
    stageLabel: '未实现 · 计划阶段 2',
    description: '统一素材浏览面板将在后续素材阶段开放；当前项目的字体素材请前往「项目主页 → 字体管理」。',
  },
] as const;

export interface ProjectOverviewTabItem {
  key: string;
  label: string;
}

export const PROJECT_HOME_TABS: readonly ProjectOverviewTabItem[] = [
  { key: 'overview', label: '项目概览与设置' },
  { key: 'backup', label: '备份、恢复与自动保存' },
  { key: 'fonts', label: '字体管理' },
  { key: 'health', label: '路径健康与硬件配置' },
] as const;

export interface WorkspaceNavItem {
  key: string;
  label: string;
  implemented: boolean;
  stageLabel: string | null;
  description: string;
}

/**
 * 阶段 2 实际工作区导航配置（App.tsx 使用）：
 * - 左侧导航严格仍为原 6 项；
 * - 「项目主页」「角色资产」「素材库」开放真实功能页；
 * - 场景资产（3）、动作与表情（3）、视频制作（5）保持“未实现 · 计划阶段 X”诚实占位。
 * 注：上方 LEFT_NAV_ITEMS 作为 1B 原始静态目录常量保留不改，使 1B 既有 Node 断言原样通过（对应标准 A）。
 */
export const WORKSPACE_NAV_ITEMS: readonly WorkspaceNavItem[] = [
  {
    key: 'home',
    label: '项目主页',
    implemented: true,
    stageLabel: null,
    description: '项目概览与设置、备份恢复与自动保存、字体管理、路径健康与硬件配置',
  },
  {
    key: 'characters',
    label: '角色资产',
    implemented: true,
    stageLabel: null,
    description: '角色部件装配、父子层级、非中心锚点、显示尺寸换算 scale、不可变素材版本钉住与 LOD 变体',
  },
  {
    key: 'scenes',
    label: '场景资产',
    implemented: false,
    stageLabel: '未实现 · 计划阶段 3',
    description: '场景搭建、角色实例与图层排列将在后续场景阶段开放，当前阶段不提前实现。',
  },
  {
    key: 'motions',
    label: '动作与表情',
    implemented: false,
    stageLabel: '未实现 · 计划阶段 3',
    description: '动作模板注册、表情切换与动画时间轴编排将在动作与表情阶段开放。',
  },
  {
    key: 'video',
    label: '视频制作',
    implemented: false,
    stageLabel: '未实现 · 计划阶段 5',
    description: '分镜、字幕文字排版与成片预览导出将在视频制作阶段开放（编码加速偏好可在项目主页提前配置，第 7 阶段生效）。',
  },
  {
    key: 'library',
    label: '素材库',
    implemented: true,
    stageLabel: null,
    description: '图片素材上传、不可变版本管理、引用保护、缺失/哈希完整性检查与预览',
  },
] as const;
