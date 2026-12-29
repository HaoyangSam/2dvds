# Animation / Timeline DSL 契约（基础数据模型已定义，执行引擎未实现）

## 1A-1 已实现部分

### 1. 时间跨度 `TimeSpan`（`mode` 判别）

```json
{ "mode": "microsecond", "start_us": 123457, "duration_us": 500000 }
```

```json
{ "mode": "frame", "start_frame": 1, "duration_frames": 10 }
```

- 外部 DSL 如以秒表达时间，必须先经时间内核转换：
  - 整微秒十进制字符串（如 `"0.1"`、`"0.333333"`）直接转整数微秒。
  - 非整微秒字符串默认拒绝（`TIME_PRECISION_OVERFLOW`），绝不静默截断。只有显式指定舍入模式，或显式声明帧对齐（`align_to='frame'`，使用 `align_seconds_to_frame_explicit` 求整数帧号）才进入帧域，并生成整数帧号 `start_frame`/`duration_frames` 存储。
- 音频素材内部裁剪使用 `SampleSpan`（`sample_start`/`sample_count`/`sample_rate` 整数采样索引）。

### 2. 时间轴事件 `TimelineEventEntity`（`event_kind` 判别联合）

| `event_kind` | 对应 Python/TS params 模型 | `params.kind` | 允许的 `channel` | 特殊规则 |
|---|---|---|---|---|
| `motion` | `TransformMotionParams` | `"transform"` | `position` `rotation` `scale` `opacity` | 至少指定一个 `target_*` 字段 |
| `expression` | `ExpressionEventParams` | `"expression"` | `expression` | `expression` 限 8 种预设表情字面量 |
| `camera` | `CameraMotionParams` | `"camera_pan"` / `"camera_zoom"` / `"camera_shake"` | `camera` | `pan` 需 x/y；`zoom` 需 `target_zoom > 0`；`shake` 必须显式提供固定随机种子 `seed` |
| `lip_sync` | `LipSyncParams` | `"lip_sync"` | `lip_sync` | `viseme` 限 `A E I O U MBP FV REST` |

所有事件公共字段：`id`、`target_instance_id`、`track_id`、`channel`、`span`、`anchor: AudioAnchor`、`priority`（默认 0）、`allow_overlap`（默认 False）。

- `AudioAnchor`：`anchor_mode` 为 `absolute`（不得携带 `audio_clip_instance_id`）或 `audio_relative`（必须携带非空 `audio_clip_instance_id`），配 `offset_us` 整数偏移。

### 3. 重叠检测规则

- 半开区间 `[start, end)`：首尾相接不算重叠；零时长跨度不产生区间重叠。
- 分组键为 `(target_instance_id, channel)`——同一目标的不同通道（如位移与旋转）可并行；同一目标同一通道重叠时产出 `OverlapConflict`。
- 双方均显式 `allow_overlap=True` 时结果仍列出，但 `warning_only=True`（仅提示不视为硬冲突）；否则 `warning_only=False`。
- 重叠起止以 `RationalValue`（`numerator`/`denominator` 最简分数）返回，例如 30fps 与 29.97fps 混排边界的精确重叠起点，绝不因微秒截断造成误判或漏判。

## 后续未实现部分（按原阶段计划）

- 关键帧插值、缓动曲线、动画求值与 GSAP/渲染器驱动（阶段 2/3 动画模块）不在 1A 范围内。
- 重叠后的自动裁剪、优先级抢占策略属于后续时间轴业务逻辑；1A 内核只负责精确检测与结构化报告。
