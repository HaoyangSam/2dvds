/** 阶段 2：按作用域隔离的撤销/重做历史管理器（项目设置、各角色装配草稿互不串栈）。 */
import { HistoryStack, type HistoryMeta, type HistoryStackOptions, type HistoryStepResult } from './history.ts';

export const PROJECT_SETTINGS_SCOPE = 'project_settings';
export function characterAssemblyScope(characterId: string): string {
  return `character_assembly:${characterId}`;
}

export function sceneAssemblyScope(sceneId: string): string {
  return `scene_assembly:${sceneId}`;
}

export function sceneTimelineScope(sceneId: string): string {
  return `scene_timeline:${sceneId}`;
}

export function actionPresetScope(actionId: string): string {
  return `action_preset:${actionId}`;
}

export function expressionMapScope(characterId: string): string {
  return `expression_map:${characterId}`;
}

export class HistoryScopeManager<T extends object = Record<string, unknown>> {
  private readonly stacks = new Map<string, HistoryStack>();
  private readonly options: HistoryStackOptions;

  constructor(options: HistoryStackOptions = {}) {
    this.options = options;
  }

  private getStack(scopeId: string): HistoryStack {
    let st = this.stacks.get(scopeId);
    if (!st) {
      st = new HistoryStack(this.options);
      this.stacks.set(scopeId, st);
    }
    return st;
  }

  record(scopeId: string, before: T, next: T, meta: HistoryMeta = {}): void {
    this.getStack(scopeId).record(before, next, meta);
  }

  undo(scopeId: string, current: T): HistoryStepResult<T> {
    const st = this.stacks.get(scopeId);
    if (!st) return { applied: false, state: current, label: null };
    return st.undo(current) as HistoryStepResult<T>;
  }

  redo(scopeId: string, current: T): HistoryStepResult<T> {
    const st = this.stacks.get(scopeId);
    if (!st) return { applied: false, state: current, label: null };
    return st.redo(current) as HistoryStepResult<T>;
  }

  canUndo(scopeId: string): boolean {
    return this.stacks.get(scopeId)?.canUndo ?? false;
  }

  canRedo(scopeId: string): boolean {
    return this.stacks.get(scopeId)?.canRedo ?? false;
  }

  undoCount(scopeId: string): number {
    return this.stacks.get(scopeId)?.undoCount ?? 0;
  }

  redoCount(scopeId: string): number {
    return this.stacks.get(scopeId)?.redoCount ?? 0;
  }

  lastUndoLabel(scopeId: string): string | null {
    const labels = this.stacks.get(scopeId)?.undoLabels() ?? [];
    return labels.length > 0 ? labels[labels.length - 1] : null;
  }

  scopeIds(): string[] {
    return Array.from(this.stacks.keys()).sort();
  }

  clearScope(scopeId: string): void {
    this.stacks.get(scopeId)?.clear();
  }

  /** 项目关闭、切换、另存为、备份恢复、载入恢复草稿后统一调用：清空全部作用域历史栈。 */
  clearAll(): void {
    for (const st of this.stacks.values()) st.clear();
  }
}

export function subtitleTrackScope(sceneId: string): string {
  return `subtitle_track:${sceneId}`;
}

export function audioTrackScope(sceneId: string): string {
  return `audio_track:${sceneId}`;
}
