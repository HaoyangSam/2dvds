/** 简单可靠的撤销/重做栈（1A-4）：上限 100 步、500ms merge_key 合并窗口、新编辑清空 redo、clear 语义。 */
import { applyChanges, createPatch, type FieldChange } from './patch.ts';

export interface HistoryMeta {
  label?: string;
  merge_key?: string | null;
  /** 事件时间戳（毫秒）；测试可显式注入，缺省调用构造参数 now() 或 Date.now() */
  now_ms?: number;
}

export interface HistoryEntry {
  readonly changes: readonly FieldChange[];
  readonly label: string;
  readonly merge_key: string | null;
  readonly timestamp_ms: number;
}

export interface HistoryStackOptions {
  max_steps?: number;
  merge_window_ms?: number;
  now?: () => number;
}

export interface HistoryStepResult<T> {
  applied: boolean;
  state: T;
  label: string | null;
}

function sameValue(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (typeof a !== typeof b || a === null || b === null) return false;
  if (typeof a === 'object' && b !== null) {
    return JSON.stringify(a) === JSON.stringify(b);
  }
  return false;
}

/** 将同一字段的多次连续修改折叠为“最早 before → 最晚 after”，并剔除净变化为零的字段。 */
function compactChanges(changes: readonly FieldChange[]): FieldChange[] {
  const indexByField = new Map<string, number>();
  const compacted: FieldChange[] = [];
  for (const ch of changes) {
    const existingIdx = indexByField.get(ch.field);
    if (existingIdx === undefined) {
      indexByField.set(ch.field, compacted.length);
      compacted.push({ ...ch });
    } else {
      const prev = compacted[existingIdx];
      compacted[existingIdx] = {
        field: prev.field,
        existed_before: prev.existed_before,
        before: prev.before,
        existed_after: ch.existed_after,
        after: ch.after,
      };
    }
  }
  return compacted.filter(
    (c) => !(c.existed_before === c.existed_after && c.existed_before && sameValue(c.before, c.after)),
  );
}

export class HistoryStack {
  private undoEntries: HistoryEntry[] = [];
  private redoEntries: HistoryEntry[] = [];
  private readonly maxSteps: number;
  private readonly mergeWindowMs: number;
  private readonly nowFn: () => number;

  constructor(options: HistoryStackOptions = {}) {
    this.maxSteps = options.max_steps ?? 100;
    this.mergeWindowMs = options.merge_window_ms ?? 500;
    this.nowFn = options.now ?? (() => Date.now());
    if (!Number.isInteger(this.maxSteps) || this.maxSteps < 1) {
      throw new RangeError('max_steps 必须为 >=1 的整数');
    }
    if (!Number.isFinite(this.mergeWindowMs) || this.mergeWindowMs < 0) {
      throw new RangeError('merge_window_ms 必须为 >=0 的有限数值');
    }
  }

  get canUndo(): boolean {
    return this.undoEntries.length > 0;
  }

  get canRedo(): boolean {
    return this.redoEntries.length > 0;
  }

  get undoCount(): number {
    return this.undoEntries.length;
  }

  get redoCount(): number {
    return this.redoEntries.length;
  }

  /** 当前撤销栈标签快照（从最早到最新），供 UI 菜单展示。 */
  undoLabels(): string[] {
    return this.undoEntries.map((e) => e.label);
  }

  /** 记录一笔基于 before → next 的新编辑；返回 next 本身（补丁变化数组已内部生成，不影响原对象）。 */
  record<T extends object>(before: T, next: T, meta: HistoryMeta = {}): T {
    this.pushChanges(createPatch(before, next), meta);
    return next;
  }

  /** 直接压入已计算的字段变更（非空才入栈并清空 redo；空变更视为无操作，不破坏 redo）。 */
  pushChanges(changes: readonly FieldChange[], meta: HistoryMeta = {}): void {
    if (changes.length === 0) return;
    const ts = meta.now_ms ?? this.nowFn();
    const mergeKey = meta.merge_key ?? null;
    const label = meta.label ?? '';

    this.redoEntries = [];

    const top = this.undoEntries[this.undoEntries.length - 1];
    // 合并规则：相同非空 merge_key 且与上一次合并时间差在 [0, mergeWindowMs] 内（滑动窗口）
    if (
      top !== undefined &&
      mergeKey !== null &&
      mergeKey !== '' &&
      top.merge_key === mergeKey &&
      ts - top.timestamp_ms >= 0 &&
      ts - top.timestamp_ms <= this.mergeWindowMs
    ) {
      const mergedChanges = compactChanges([...top.changes, ...changes]);
      if (mergedChanges.length === 0) {
        // 合并窗口内编辑又改回原值，净变化为零 → 移除该空步骤
        this.undoEntries.pop();
        return;
      }
      const merged: HistoryEntry = {
        changes: mergedChanges,
        label: label !== '' ? label : top.label,
        merge_key: top.merge_key,
        timestamp_ms: ts,
      };
      this.undoEntries[this.undoEntries.length - 1] = merged;
      return;
    }

    this.undoEntries.push({
      changes: changes.map((c) => ({ ...c })),
      label,
      merge_key: mergeKey,
      timestamp_ms: ts,
    });

    if (this.undoEntries.length > this.maxSteps) {
      // 超出上限丢弃最旧的步骤，保证最多保留 maxSteps 步可撤销
      this.undoEntries.splice(0, this.undoEntries.length - this.maxSteps);
    }
  }

  /** 撤销一步：对 current 应用逆补丁并把该步移入 redo；栈空时返回 applied=false 且原状态不变。 */
  undo<T extends object>(current: T): HistoryStepResult<T> {
    const top = this.undoEntries.pop();
    if (!top) {
      return { applied: false, state: current, label: null };
    }
    this.redoEntries.push(top);
    return {
      applied: true,
      state: applyChanges(current, top.changes, 'inverse'),
      label: top.label,
    };
  }

  /** 重做一步：对 current 应用正补丁并放回 undo。 */
  redo<T extends object>(current: T): HistoryStepResult<T> {
    const bottom = this.redoEntries.pop();
    if (!bottom) {
      return { applied: false, state: current, label: null };
    }
    this.undoEntries.push(bottom);
    return {
      applied: true,
      state: applyChanges(current, bottom.changes, 'forward'),
      label: bottom.label,
    };
  }

  /** clear 语义：清空撤销栈与重做栈，不修改外部编辑器当前数据状态，不执行任何补丁。 */
  clear(): void {
    this.undoEntries = [];
    this.redoEntries = [];
  }
}
