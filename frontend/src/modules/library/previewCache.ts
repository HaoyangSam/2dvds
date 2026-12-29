/** 素材预览 LRU 字节预算缓存（纯逻辑可 Node 测试；可注入 Blob 存取与 URL 释放函数）。 */

export interface PreviewCacheEntry {
  key: string;
  bytes: number;
  value: unknown;
  lastUsedTick: number;
}

export interface PreviewLruOptions {
  max_bytes?: number;
  max_entries?: number;
  onEvict?: (key: string, value: unknown) => void;
}

export class PreviewBlobLruCache {
  private readonly entries = new Map<string, PreviewCacheEntry>();
  private readonly maxBytes: number;
  private readonly maxEntries: number;
  private readonly onEvict?: (key: string, value: unknown) => void;
  private tick = 0;
  private currentBytes = 0;

  constructor(options: PreviewLruOptions = {}) {
    this.maxBytes = options.max_bytes ?? 32 * 1024 * 1024;
    this.maxEntries = options.max_entries ?? 256;
    this.onEvict = options.onEvict;
    if (this.maxBytes <= 0 || this.maxEntries <= 0) throw new RangeError('max_bytes 与 max_entries 必须为正数');
  }

  get totalBytes(): number {
    return this.currentBytes;
  }

  get size(): number {
    return this.entries.size;
  }

  get maxBytesLimit(): number {
    return this.maxBytes;
  }

  get keysOldestFirst(): string[] {
    return Array.from(this.entries.values())
      .sort((a, b) => a.lastUsedTick - b.lastUsedTick)
      .map((e) => e.key);
  }

  has(key: string): boolean {
    return this.entries.has(key);
  }

  /** 命中会提升到最新使用位置（MRU）。 */
  get(key: string): unknown | undefined {
    const e = this.entries.get(key);
    if (!e) return undefined;
    e.lastUsedTick = ++this.tick;
    return e.value;
  }

  /** 插入并自动淘汰最久未使用项，保证 totalBytes <= max_bytes 且 size <= max_entries。单项超预算时不入缓存。 */
  set(key: string, value: unknown, bytes: number): void {
    const size = Math.max(0, Math.floor(bytes));
    const existing = this.entries.get(key);
    if (existing) {
      this.currentBytes -= existing.bytes;
      this.entries.delete(key);
      this.onEvict?.(key, existing.value);
    }
    if (size > this.maxBytes) return;
    this.entries.set(key, { key, bytes: size, value, lastUsedTick: ++this.tick });
    this.currentBytes += size;
    this.evictOverflow();
  }

  private evictOverflow(): void {
    while (this.currentBytes > this.maxBytes || this.entries.size > this.maxEntries) {
      const oldestKey = this.keysOldestFirst[0];
      const victim = this.entries.get(oldestKey);
      this.entries.delete(oldestKey);
      if (victim) {
        this.currentBytes -= victim.bytes;
        this.onEvict?.(victim.key, victim.value);
      }
    }
  }

  clear(): void {
    for (const e of this.entries.values()) this.onEvict?.(e.key, e.value);
    this.entries.clear();
    this.currentBytes = 0;
  }
}
