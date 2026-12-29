/** 基于 PreviewBlobLruCache 的图片 Blob 预览 Hook（缓存 Blob，不缓存 objectURL，避免淘汰后 revoke 悬空）。 */
import { useEffect, useState } from 'react';

import { PreviewBlobLruCache } from './previewCache.ts';

const sharedPreviewCache = new PreviewBlobLruCache({
  max_bytes: 32 * 1024 * 1024,
  max_entries: 256,
});

export function sharedPreviewCacheStats(): { size: number; totalBytes: number } {
  return { size: sharedPreviewCache.size, totalBytes: sharedPreviewCache.totalBytes };
}

export function clearSharedPreviewCache(): void {
  sharedPreviewCache.clear();
}

export function useAssetPreviewBlob(cacheKey: string | null, url: string | null): { objectUrl: string | null; loading: boolean } {
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let localUrl: string | null = null;

    async function run() {
      if (!cacheKey || !url) {
        setObjectUrl(null);
        return;
      }
      setLoading(true);
      const cached = sharedPreviewCache.get(cacheKey) as Blob | undefined;
      let blob: Blob | undefined = cached;
      if (!blob) {
        try {
          const resp = await fetch(url, { credentials: 'same-origin' });
          if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
          blob = await resp.blob();
          if (cancelled) return;
          sharedPreviewCache.set(cacheKey, blob, blob.size);
        } catch {
          if (!cancelled) setObjectUrl(null);
          setLoading(false);
          return;
        }
      }
      if (cancelled || !blob) return;
      localUrl = URL.createObjectURL(blob);
      setObjectUrl(localUrl);
      setLoading(false);
    }

    void run();
    return () => {
      cancelled = true;
      if (localUrl) URL.revokeObjectURL(localUrl);
    };
  }, [cacheKey, url]);

  return { objectUrl, loading };
}
