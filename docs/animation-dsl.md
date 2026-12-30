# Animation / Timeline DSL 契约（基础模型 + 场景时间轴与文字事件求值引擎已实现）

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

## 阶段 3 已实现的场景时间轴求值与约束（已实测）

- **存储与解析**：场景时间轴 `scene_timelines.events_json` 与自定义模板 `action_presets.events_json` 存储上述 `TimelineEventEntity` 子集（`motion` / `expression` / `camera`）。同一 `events` 列表内允许 `microsecond` 与 `frame` 两种 `TimeSpan` 模式混排，持久化原 mode 不强制转格式；求值与重叠检测时按项目 `fps_num/fps_den` 用精确分数（`Fraction`）换算起止微秒分数，判半开区间 `[start, end)`。
- **业务层接入限制（阶段 3 范围）**：
  - `motion` 目标 `target_instance_id` 必须等于场景内存在的节点 `node_id`；`channel` ∈ `position/rotation/scale/opacity`，`params` 至少指定一个 `target_*` 字段。
  - `expression` 目标必须为场景中的 `character_instance` 节点（背景/道具返回 `TIMELINE_TARGET_TYPE_MISMATCH`），`params.expression` 限 8 种预设字面量。
  - `camera` 目标必须 `target_instance_id='scene_camera'`、`channel='camera'`；`params.kind` 支持 `camera_pan`（需 x/y）、`camera_zoom`（需 `target_zoom > 0`）、`camera_shake`（必须显式给整数 `seed`，输出确定性可复现）。
  - `lip_sync` 事件与 `anchor_mode='audio_relative'` 的时间轴事件锚点在场景时间轴保存与动作模板接口仍明确拒绝（返回 `TIMELINE_EVENT_KIND_UNSUPPORTED` 或 Schema 422），因为时间轴音频/口型链路尚未接入（字幕轨自身的 `audio_relative` 句已在阶段 4 单独开放，见下文）。Schema 模型本身保留这些 1A 定义类型以便后续阶段开放。
- **重叠冲突与软重叠**：以 `(target_instance_id, channel)` 分组判硬重叠——保存时若存在双方未同时开启 `allow_overlap=True` 的时间重叠，接口返回 `409 TIMELINE_OVERLAP_CONFLICT` 且 `details` 含冲突事件对完整 ID，数据库零写入；不同通道/不同目标重叠合法；双方 `allow_overlap=True` 可保存并返回 `TIMELINE_OVERLAP_WARNING` 软警告。事件列表内 `id` 必须唯一。
- **求值与插值规则**：
  - 缓动支持 `linear`、`ease_in_out`、`ease_out`（区间端点 `u=0` 与 `u=1` 精确等于起终点；`u` 由精确 `Fraction` 计算后再转浮点输出）。
  - motion 采用**状态延续**：事件区间前取静态初值或前序已结束事件终值；区间起点值取「该事件 `start` 时刻已结束事件终值覆盖后的状态」；区间中点按缓动插值；区间结束后保持目标终值。只给部分 `target_*`（如只给 `target_rotation`）时未指定字段继承起点状态值不被清零。
  - 允许多事件重叠（双方 `allow_overlap=True`）时按 **`priority` 降序 → 事件 `start` 降序 → 事件 `id` 升序** 确定性裁决。
  - `expression` 事件在 `[start, end)` 内将实例表情设为指定预设，区间外回退场景实例的 `base_expression`；表情映射覆盖随后经 `apply_expression_overrides` 合并到角色部件并反映在 IR `asset_ref` 与 `world_matrix` 中。
  - `camera` 事件修改相机观察点 `x/y/zoom` 或按 `seed` 生成确定性 `shake` 偏移；场景视图矩阵 `M_view = T(W/2,H/2)·S(zoom)·R(-rot)·T(-cam.x,-cam.y)`。
- **确定性契约**：`evaluate_timeline_at`（`core/timeline_eval.py`）与 `compile_scene_ir`（`renderers/scene_ir.py`）为纯函数——相同输入两次输出规范化 JSON 的 SHA-256 完全一致，不修改传入的 `events/nodes/camera/scene/角色部件` 对象；前端 `modules/motion/sceneEvalModel.ts` 同构实现共享 `contracts/vectors/timeline_eval_vectors.json`（10 向量）与 `scene_eval_vectors.json`（3 向量），Python/Node 双端断言数值容差 `<1e-6`。
- **动作模板事件（`ActionPresetEvent`）**：`kind ∈ {motion, expression, camera}`，内嵌相对 `span`（相对模板起点 `0`），不含固定 `id/target_instance_id`；铺入 `instantiate_action_preset` 时按目标节点与游标偏移生成全新唯一事件 `id`（`camera` 事件目标固定 `scene_camera`），只返回新事件列表不修改原草稿或模板。`preset_from_timeline_events` 把选中时间轴片段最早起点归零、各事件时长不变、模板 `duration_us` 取最晚事件终点（向上覆盖）。

## 阶段 4 已实现的文字事件与字幕求值（已实测）

### 1. `TextTimelineEvent`（`event_kind='text'`）

| `params.kind` | 允许 `channel` | 参数模型要点 | 求值规则 |
|---|---|---|---|
| `typewriter` | `typewriter` | `start_chars`（整数 ≥0）、`end_chars`（整数或 `null`，`null` 取当前有效文本 grapheme 总数）；缓动沿用 `linear`/`ease_in_out`/`ease_out` | 区间前为 `start_chars`；区间内 `u`（精确 `Fraction` 经缓动）映射后用 `fraction_half_up_int` 取整并在 `[start_chars, end_chars]` 夹取，单调不减递增；区间后保持 `end_chars`。切分按 grapheme 簇索引（组合音符/ZWJ/肤色/VS16 绝不切半），混排 `microsecond`/`frame` span 用精确 `Fraction` 比较起止不串帧 |
| `subtitle_highlight` | `highlight` | `from_char`、`to_char`、`color`（RGBA） | 活跃半开区间 `[start, end)` 内返回高亮段，索引按当前可见 grapheme 数夹取（空区间 `from>=to` 不输出）；区间结束后高亮消失（`highlight=null`）。`allow_overlap=True` 重叠时按 **`(priority 降序, start 降序, id 升序)`** 选唯一高亮 |

- 目标约束：`text` 事件的 `target_instance_id` 必须是场景内已存在的 `node_kind='text'` 节点——目标不存在 422 `TIMELINE_TARGET_NOT_FOUND`；目标为背景/道具/角色实例 422 `TIMELINE_TARGET_TYPE_MISMATCH`。
- 文字节点同时支持 `motion` 事件（`position`/`scale`/`opacity` 等）：用于淡入淡出、平移、缩放，重叠规则沿用 `(target_instance_id, channel)` 硬重叠 `409 TIMELINE_OVERLAP_CONFLICT`（DB 零写）与双方 `allow_overlap=True` 软警告 `TIMELINE_OVERLAP_WARNING`。文字 `motion` 改变 IR `opacity` 与 `world_matrix`。
- 保存 `PUT .../scenes/{scene_id}/timeline` 含 `text` 事件后 `scene_timelines.revision` +1 并导出 `scenes/<sid>.timeline.json`（`object_type='scene_timeline'`），`scenes.revision` 不变。前端在「动作与表情 → 场景时间轴」新增事件类型 `text`（`track_id` 按 channel 归为 `trk_typewriter`/`trk_highlight`），移动游标（含 `+1帧`、微秒输入）实时更新画布 `data-text-visible-summary` 中的 `visibleCountFromAnim` 与 `highlight`；预览不污染场景草稿脏标记。
- 纯函数 `evaluate_timeline_at`（Python）与 `sceneEvalModel.ts`（TS）共享文字事件求值测试；`scene_ir` 输出 `RenderNode.kind='text'`、`text` payload 含可见文字/高亮/字幕状态且 `asset_ref=None`，不改输入场景对象。

### 2. 字幕轨求值（`SubtitleCue`，独立于时间轴 `TimelineEventEntity`）

- 字幕句存于 `subtitle_cues` 表（不走 `scene_timelines.events_json`），字段含 `cue_id, content, span`（`microsecond` 或 `frame`）、`anchor`（`absolute` 或 `audio_relative` + `audio_clip_instance_id` + `offset_us` 允许负整数）、`priority, allow_overlap, enabled`。
- `evaluate_subtitles_at` 以精确 `Fraction` 解析区间：微秒 `start_us`（如 `123456` µs 非整帧值）原值保存与读取，不向视频帧取整。`audio_relative` 解析起点 `anchorStart(clip_id) + offset_us`：未提供该 `clip_id` 映射时列入 `unresolved_cue_ids`，**绝不当作 0 激活**；若起点解析为负按 `AUDIO_ANCHOR_UNRESOLVED` 处理（不夹 0）。`sample_index_to_us_exact(800, 48000)` 给出精确 `Fraction(50000, 3)` µs。
- 同字幕节点上重叠裁决：求值时多个激活 cue 按同一 `(priority 降序, start 降序, cue_id 升序)` 确定性选出当前字幕（或按 `evaluate_subtitles_at` 返回值列表，测试覆盖确定性）；保存时硬重叠返回 `409 SUBTITLE_OVERLAP_CONFLICT` 零写，双方 `allow_overlap=True` 返回 `SUBTITLE_OVERLAP_WARNING`。
- `shift` 联动平移与 SRT 契约见 `docs/api.md` 阶段 4 增量；`shift` 遇 `frame` span 时间轴事件不支持平移并 422 整体回滚。

## 后续未实现部分（按原阶段计划）

- 外部 DSL「秒」字符串到帧/微秒的剧本级编译器、可视化关键帧曲线编辑器、GSAP 驱动渲染与成片逐帧导出留待后续视频制作阶段（当前在浏览器内以游标/计时器位置实时调用求值函数做预览）。
- 重叠事件的自动裁剪/拆段 UI（当前由用户在时间轴编辑事件中调整起止或时长消除硬重叠，或显式勾选双方 `allow_overlap`）；`lip_sync` 口型状态机与 `audio_relative` 音频对齐随音频阶段开放。

## 阶段 5 已实现的 `lip_sync` 与 `audio_relative` 求值（已实测）

> 本节更新上文「后续未实现部分」中关于 `lip_sync` 与 `audio_relative` 的预留说明——两者在阶段 5 已实现并通过双端共享向量与 Chrome E2E 验证；外部「秒」剧本编译器、关键帧曲线编辑器、GSAP 驱动与成片逐帧导出仍未实现。

### 1. 时间轴 `lip_sync` 事件
- 结构：`event_kind='lip_sync'`、`channel='lip_sync'`、`target_instance_id` 必须为 `character_instance` 的 `node_id`、`params = { kind: 'lip_sync', viseme: 'A'|'E'|'I'|'O'|'U'|'MBP'|'FV'|'REST' }`。
- 负边界：`lip_sync` 目标为道具/文字/背景节点返回 422 `TIMELINE_TARGET_TYPE_MISMATCH`，目标节点不存在返回 422 `TIMELINE_TARGET_NOT_FOUND`，`channel != 'lip_sync'` 在 Schema 层 422 拒绝；动作模板事件白名单不包含 `lip_sync`。
- 求值语义：`evaluate_timeline_at`（Python）与 TS `evaluateTimelineAt` 对共享向量 `contracts/vectors/stage5_audio_vectors.json` 结果一致。角色首次关联 `lip_sync` 后，在区间内返回对应 `viseme`，在最后一个事件结束后回落 `'REST'`（如 `[0,1s)` A、`[1s,2s)` O、`[2s,3s)` 无事件 → `A / O / REST`）；未被任何 `lip_sync` 事件关联的角色不出现在 `result.visemes` 中。
- IR 联动：`compile_scene_ir` / 前端 `compileSceneIr` 先应用表情覆盖再应用 `apply_viseme_overrides`：匹配 `viseme` 的 tagged 部件 `visible=True`，其余 tagged 嘴型部件 `visible=False`；无匹配时回落 `viseme='REST'` 部件；`REST` 也未配置时保持 tagged 部件原可见性；未标 `viseme` 的部件（如身体）显隐不受影响。

### 2. `audio_relative` 事件锚点与预览安全回退
- 锚点结构：`anchor = { anchor_mode: 'audio_relative', audio_clip_instance_id: '<acl_...>', offset_us: int }`；`span.duration_us` 仍为时长事实源（`FrameSpan` 在 NTSC 帧率下按精确 `Fraction` 换算微秒，多次平移无累计浮点误差）。
- 解析公式（与字幕 `resolve_cue_bounds_us` 完全同构）：
  `resolved_start_us = anchorStartsUs[audio_clip_instance_id] + offset_us`
  `resolved_end_us = resolved_start_us + duration_us`
  区间 `[resolved_start_us, resolved_end_us)`，**不叠加 `span.start_us`**。
- 未解析保护：保存时若引用的片段不在当前场景音频轨中，或预览/求值未提供该片段映射，返回 409 `AUDIO_ANCHOR_UNRESOLVED`（Schema 校验/求值错误码一致），绝不静默当 `t=0`；`offset_us` 使绝对起点 `< 0` 时同样拒绝。运动事件在真实区间结束后采用「保持末态」语义（例如锚点窗口 `[1.3s, 2.1s)`、目标旋转 45°，则 0.5s 为 0°、1.5s 为 11.25°、8.4s 保持 45°——若在 8.4s 重启窗口说明错误叠加了 `span.start_us`）。
- 前端预览安全函数 `evaluateTimelinePreviewSafe`（`sceneEvalModel.ts`）：正常时返回 `{ok:true, result, errorCode:null}`；草稿存在未解析锚点导致 `DomainError` 时捕获并回退到基础场景求值结果，返回 `{ok:false, result:fallback, errorCode}`，保证时间轴摘要与 Konva 画布在编辑中间态不崩溃。

## 阶段 6 已实现的外部剧本 Animation DSL（`AnimationDslDocument` v1，已实测）

> 本节正式落地「对外以秒/帧描述剧本、内部统一整数微秒 `*_us` 与整数帧 `FrameSpan`」的外部剧本编译器。Schema 定义于 `backend/app/schemas/dsl.py`（导出 `AnimationDslDocument.json` 等），Python 纯函数编译器位于 `backend/app/core/dsl_compiler.py`（`compile_animation_dsl` / `parse_dsl_document_json`），前端同构纯函数位于 `frontend/src/modules/motion/dslCompiler.ts`（`compileAnimationDslClient`，BigInt 精确分数运算 + 纯 TS 同步 SHA-256 生成与 Python 完全一致的确定性事件 ID，**不使用 `parseFloat * 1e6`**）。两侧共享 `contracts/vectors/dsl_compiler_vectors.json`（27 个向量：14 个正常 + 13 个错误码向量）并在 pytest 与 Node 测试中逐条比对。

### 1. 顶层文档 `AnimationDslDocument`

| 字段 | 类型与默认值 | 规则 |
|---|---|---|
| `version` | `Literal[1]`，默认 `1` | 外部 DSL 主版本号固定为 1 |
| `name` | `str`，默认 `"未命名剧本"` | 剧本名称 |
| `seed` | `int`（`0..2147483647`），默认 `42` | 用于未给自定义 `id` 的事件 ID 哈希与 `camera_shake` 缺省种子注入 |
| `duration` | 十进制秒字符串 `str \| None`，默认 `None` | 可选总时长（≥0）；给出时 `result_duration_us = max(事件最大精确结束微秒上取整, duration_us)` |
| `items` | `list[DslTimelineItem]`（1～2000 项） | 空列表或超 2000 项被 Schema 拒绝 |

### 2. 条目 `DslTimelineItem`

- `kind`：`"motion" | "expression" | "camera" | "lip_sync" | "text"`（判别 `params.kind` 必须与之一致；`camera` 对应 `camera_pan`/`camera_zoom`/`camera_shake`，`text` 对应 `typewriter`/`highlight`）。
- `id`：可选；缺省生成 `"evt_" + sha256(f"{doc.seed}:{index}:{canonical_item_json}")[:32]`；自定义 `id` 必须符合 `ID_PATTERN` 且全文档唯一，重复抛 422 `DSL_DUPLICATE_EVENT_ID`。
- `target`：字符串。可以是场景节点的 `node_id` 或节点 `name`（优先精确匹配 `node_id`，无匹配再按 `name` 匹配）；相机目标用 `CAMERA_TARGET_ID`（`"scene_camera"`）。0 匹配报 `TIMELINE_TARGET_NOT_FOUND`；多个同名节点匹配报 422 `DSL_TARGET_AMBIGUOUS`（不猜目标）。
- 时间表达（`time_mode` 二选一，字段互斥）：
  - `time_mode="seconds"`（默认）：使用 `start`（默认 `"0"`）与 `duration`（默认 `"0"`）十进制秒字符串，可配 `align_to`（`"microsecond"` 默认 | `"frame"`）、`rounding`（`"half_even" | "half_up" | "floor" | "ceil"`，缺省 `null` 表示**不允许舍入**）、`frame_rounding`（默认 `"floor"`，仅 `align_to="frame"` 生效）。**此时不能出现非空 `start_frame`/`duration_frames`**（非空或键冲突抛 422 `DSL_FIELD_CONFLICT`）。
  - `time_mode="frames"`：必须使用 `start_frame` 与 `duration_frames` 非负整数（输出 `FrameSpan`），**字典中不得出现 `start` 或 `duration` 键**（以字段是否被设置 `model_fields_set` 判定，非 null 检查，避免 `"0"` 与 `0` 混用歧义）。
- `params`：严格复用既有强类型参数模型（`TransformMotionParams` / `ExpressionEventParams` / `CameraMotionParams` / `LipSyncParams` / `TextTypewriterParams` / `TextHighlightParams`），`extra='forbid'` 拒绝未知字段。
  - `motion` 的 `channel`：若 params 只命中一种通道（`position`/`rotation`/`scale`/`opacity`）自动推断；若多通道字段并存且未显式指定 `channel` 则报 422 `DSL_FIELD_CONFLICT`（复合动作拆成多条不同通道 item 并行表达）。`target_x/target_y` 为插值绝对目标坐标。
  - `camera_shake` 未显式给 `seed` 时先注入文档 `seed` 再实例化 `CameraMotionParams`，保证确定性可复现。
  - `channel` 缺省推导：motion 按 params 推断，expression→`expression`，camera→`camera`，lip_sync→`lip_sync`，text 按 `params.kind` 为 `typewriter`/`highlight`。
  - `track_id` 缺省推导：`track_motion`/`track_expression`/`track_camera`/`track_lip_sync`/`track_text`。
- `anchor`（`DslAnchor`）：`mode: "absolute" | "audio_relative"`；`offset`（十进制秒字符串，允许负值如 `"-0.1"`）与 `offset_us`（整数微秒）**二选一，不能同时给**；`audio_relative` 必须提供非空 `audio_clip_instance_id` 且 `mode='audio_relative'`。编译输出标准 `AudioAnchor`（`offset_us` 为整数微秒；非整微秒 `offset` 未给 `rounding` 时同样报 `TIME_PRECISION_OVERFLOW`）。
- `priority`（默认 0）、`allow_overlap`（默认 `false`）、`easing`（`linear`/`ease_in_out`/`ease_out`，默认 `linear`）。

### 3. 精度规则（铁律）

- `align_to="microsecond"`（默认）：调用 1A 时间内核 `seconds_to_us(value, allow_round=(rounding is not None), rounding_mode=rounding or "half_even")`。例如 `"0.0000005"` 秒（半微秒）在无显式 `rounding` 时抛 `DomainError("TIME_PRECISION_OVERFLOW", ...)`（HTTP **422**），绝不静默截断为 0；显式声明 `rounding: "half_even"`（或 `half_up`/`floor`/`ceil`）才按该模式舍入为整数微秒。
- `align_to="frame"` 或 `time_mode="frames"`：通过 `align_seconds_to_frame_explicit(value, fps_num, fps_den, mode=frame_rounding)` 进入整数帧域，保留 `FrameSpan` 原值（不预转微秒）；求值时按项目 `fps_num/fps_den` 用精确 `Fraction` 判半开区间（23.976 `24000/1001` NTSC 帧率不误判）。

### 4. 完整 JSON 示例

```json
{
  "version": 1,
  "name": "主角入场与镜头推近示例",
  "seed": 42,
  "items": [
    {
      "kind": "expression",
      "target": "主角",
      "start": "0.5",
      "duration": "1.0",
      "params": { "kind": "expression", "expression": "happy" }
    },
    {
      "kind": "motion",
      "target": "主角",
      "start": "0.5",
      "duration": "1.0",
      "channel": "position",
      "easing": "ease_out",
      "params": { "kind": "transform", "target_x": 480 }
    },
    {
      "kind": "motion",
      "target": "主角",
      "time_mode": "frames",
      "start_frame": 90,
      "duration_frames": 24,
      "anchor": {
        "mode": "audio_relative",
        "audio_clip_instance_id": "acl_example_001",
        "offset": "0.25"
      },
      "params": { "kind": "transform", "target_rotation": 45 }
    },
    {
      "kind": "camera",
      "target": "scene_camera",
      "start": "1.0",
      "duration": "1.5",
      "params": { "kind": "camera_zoom", "target_zoom": 1.3 }
    },
    {
      "kind": "text",
      "target": "字幕文字",
      "start": "0",
      "duration": "2.0",
      "params": { "kind": "typewriter", "start_chars": 0, "end_chars": null }
    }
  ]
}
```

### 5. 纯函数编译与预检契约

- 签名：`compile_animation_dsl(doc, *, nodes, fps_num, fps_den, audio_clip_starts_us=None, existing_events=(), semantic_check=True) -> DslCompileResult`。
  - 纯函数：不读写磁盘或数据库，不修改入参；相同输入字节级输出一致。
  - `DslCompileResult.source_sha256` 为规范化 `AnimationDslDocument` JSON 的 SHA-256（`canonical_json_sha256(doc.model_dump(mode="json"))`），与 `ai_origin.proposal_sha256` 保存时核对口径完全一致。
  - `semantic_check=True` 时合并 `existing_events` 调用既有 `validate_scene_timeline_events`：硬重叠抛 `TIMELINE_OVERLAP_CONFLICT`（409/预检报告）、目标类型不符抛 `TIMELINE_TARGET_TYPE_MISMATCH`、未解析或负起点音频锚点抛 `AUDIO_ANCHOR_UNRESOLVED`、双方 `allow_overlap=True` 生成 `TIMELINE_OVERLAP_WARNING` 软警告；并返回 `DslResolvedItemInfo`（含精确有理数起止 `RationalValue`）。
  - 语义预检接口 `POST /api/v1/projects/{project_id}/scenes/{scene_id}/dsl/compile` 支持 `semantic_check=false` 把硬冲突放入 `hard_conflicts` 返回 `can_merge_cleanly=false`，**全程只读数据库，不写任何表、不推进任何 revision、不新增 `operation_journal` 行**。
  - AI 自然语言入口先经 `MockTextModelAdapter`（`mock.dsl_text`）与 `mock_dsl_planner.plan_dsl_from_prompt` 产出上述 `AnimationDslDocument` JSON，再进入**同一个** `compile_animation_dsl` 编译器，不做特殊捷径。

### 6. 仍未实现部分（后续阶段边界）

- 可视化关键帧曲线编辑器、GSAP 驱动渲染与成片逐帧 MP4 编码导出**仍未实现**（阶段 7 及后续边界；当前浏览器预览使用 `evaluate_timeline_at` 确定性求值）。
- 重叠事件的自动裁剪/拆段 UI 未实现（冲突通过预检报告列出事件 ID，由用户调整起止或显式声明 `allow_overlap`）。

## 7. 阶段 7 成片导出与时间轴/DSL 的关系（已交付待验收）

- **成片导出直接使用已保存的 SQLite 时间轴与求值内核**：阶段 7 视频制作导出**不经过外部剧本 DSL 文本编译路径**，而是直接读取项目库中已保存的 `scene_timelines` 事件、`video_storyboards` 分镜区间（`trim_start_us`、`duration_us`、`fade_in_us`、`fade_out_us`）与字幕轨 cue，对每个主游标帧时间 `compute_master_frame_time_us`（`Fraction` 精确分数、half-up 取整微秒）换算出当前镜头的局部 `local_time_us`（`local_time_us = global_frame_time_us - global_start_us + trim_start_us`），调用既有 `evaluate_timeline_at` / `compile_scene_ir`（`time_us=local_time_us`）逐帧确定性求值。
- **导出侧与浏览器预览的一致性**：导出与「整片总时间轴与预览」页使用同一套场景 IR 编译与时间轴求值语义（帧与帧之间无 GSAP/浏览器时钟漂移，导出每帧时间只由 `Fraction` 帧序号公式决定）；镜头淡入淡出通过导出帧光栅后的黑场混合（`black_mix`）实现，打字机、位移运动、显隐透明度与高亮等在阶段 7 正常路径下按保存事件逐帧呈现。
- **字幕与字体**：`burn_subtitles=true` 时按当前局部/锚点求值激活的字幕 cue 生成字幕文本图层并光栅烧入视频帧（不依赖浏览器 DOM 截图，因此不会把编辑器控件或隐藏面板截进成片）；字幕与文字只使用项目内已导入字体文件（缺字体预检报 `EXPORT_FONT_MISSING`）。
- **仍未实现部分（边界不变）**：可视化**关键帧曲线编辑器**与 **GSAP** 驱动仍未实现，也未提前开发；`AnimationDslDocument` 外部剧本契约保持阶段 6 版本不变，不为视频导出扩字段。
- **已知边缘边界（记 TD-045，保护文件未改）**：基线保护文件 `backend/app/renderers/scene_ir.py` 在「文字只有 `highlight` 高亮事件、没有任何 typewriter 打字机事件」的罕见分支会把内部求值对象 `EvaluatedHighlight` 直接赋给要求 `TextHighlightSpan` 的载荷字段触发 Pydantic 校验错误。因该文件在阶段 7 属 0 字节保护文件，本阶段未修改；正常「打字机 + 高亮」路径及高亮像素测试（先有打字机揭示事件再叠加高亮）已实测通过，后续非保护窗口应将该分支同样构造为 `TextHighlightSpan` 并补无打字机纯高亮回归用例。
