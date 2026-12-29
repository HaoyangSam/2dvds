"""1A-1 纯内核性能基准（仅本机纯 CPU 数据结构与矩阵计算，不触及 SQLite / GPU）。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.timebase import detect_channel_overlaps, frame_time_us_exact  # noqa: E402
from app.core.transform import evaluate_hierarchy, local_matrix  # noqa: E402
from app.schemas.geometry import GeometrySize, HierarchyNode, Transform2D  # noqa: E402
from app.schemas.time import TimelineOverlapItem  # noqa: E402


def bench(label: str, fn, iterations: int) -> dict:
    start = time.perf_counter()
    for _ in range(iterations):
        fn()
    elapsed = time.perf_counter() - start
    return {
        "case": label,
        "iterations": iterations,
        "total_ms": round(elapsed * 1000, 3),
        "avg_us_per_call": round(elapsed * 1_000_000 / iterations, 2),
    }


def main() -> int:
    nodes = [
        HierarchyNode(
            id=f"n{i}",
            parent_id=f"n{(i - 1) // 2}" if i > 0 else None,
            transform=Transform2D(x=(i % 7) * 10.0, y=i * 3.0, rotation=i * 1.3, anchor_x=0.5, anchor_y=0.5),
            geometry=GeometrySize(base_width=64, base_height=64),
            layer_order=i,
        )
        for i in range(128)
    ]
    items = [
        TimelineOverlapItem(
            event_id=f"ev_{i}",
            target_instance_id=f"inst_{i % 64}",
            channel=f"channel_{i % 4}",
            span={"mode": "frame", "start_frame": i * 10, "duration_frames": 20},
            allow_overlap=False,
        )
        for i in range(1000)
    ]
    results = [
        bench("evaluate_hierarchy_128_nodes", lambda: evaluate_hierarchy(nodes), 1000),
        bench("local_matrix_10000x", lambda: local_matrix(Transform2D(x=10, y=20, rotation=17), GeometrySize(base_width=100, base_height=50)), 100),
        bench("detect_channel_overlaps_1000_items", lambda: detect_channel_overlaps(items, 30000, 1001), 200),
        bench("frame_time_us_exact_100000x", lambda: frame_time_us_exact(12345, 30000, 1001), 100),
    ]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
