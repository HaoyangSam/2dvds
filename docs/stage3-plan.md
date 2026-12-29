# 阶段 3 实施与验收方案（场景资产 + 动作与表情）

> 制定依据：用户指令「可以开始做下一个阶段了」（在阶段 2 验收交付并暂停后授权进入阶段 3）、桌面《路线设计.txt》（定稿批准版）、《补充基础规则.txt》、《文字部分补充.txt》与阶段 1A/1B/2 已交付架构。
> 阶段定位：工作区左侧导航中「场景资产」与「动作与表情」均标注 `计划阶段 3`；「文字排版渲染器/字幕轨」属阶段 4，「视频制作（音频/配音/口型/分镜/成片导出）」在左栏标注 `计划阶段 5`（编码加速第 7 阶段）。本阶段**不提前开发**这些后续阶段功能。
> 纪律：本文件在编写任何阶段 3 代码之前先行本地提交锁定验收门槛 A–K；开发中不静默降低标准。交付报告 `docs/stage-reports/3.md` 按「已实测通过 / 已实现未实测 / 未做」三态逐项附证据。
> 顺序：严格按 **3-T1 → 3-T2 → 3-T3 → 3-T4 → 3-T5** 顺序开发，每个小阶段跑通统一五步门禁（Schema 导出同步核对 → pytest → `tsc --noEmit` → Node `test:core` → `vite build`）且全过才进入下一小阶段，并本地 Git 提交（本地 `main`、无 remote、不 push、不打 tag）。

---

## 1. 范围界定与架构边界

### 1.1 阶段 3 做什么

1. **场景资产（左侧导航「场景资产」开放真实页）**
   - 定义场景实体 `SceneDefinition`（继承 `EntityMeta`，`type: Literal['scene']`，`id` 即 `scene_id`，前缀 `scn_`）：`name`、`description`、`width`/`height`（偶数正整数，新建时默认取项目 `project.settings.width/height`，允许场景级显式覆盖）、`background_color: ColorValue`（默认不透明白/浅灰，由代码常量给默认值）、`camera: CameraState`（`x, y: float=0`、`zoom: float>0=1`、`rotation_deg: float=0`）、`nodes: list[SceneNode]`（上限 1000）及独立 `revision`。
   - `SceneNode` 强类型模型（`node_id` 前缀 `sno_`），三种 `node_kind`：
     - `background_image`：背景图片节点，必填固定 `(asset_id, asset_revision)`，`character_id` 必须为 `None`。
     - `prop_image`：场景道具/前中后景图片节点，必填固定 `(asset_id, asset_revision)`，`character_id` 必须为 `None`。
     - `character_instance`：角色场景实例，必填 `character_id`（指向 `characters.character_id` 具体 LOD 变体记录，**实例与角色定义严格分离**，不复制角色部件树），`asset_id/asset_revision` 必须为 `None`，含 `base_expression: ExpressionName`（8 预设之一，默认 `'normal'`）。
     - 公共字段：`name`、`parent_node_id: str | None`（同场景父节点，复合外键约束）、`geometry: GeometrySize`（`base_width/base_height > 0`；新建图片节点默认取图片像素宽高，角色实例默认取部件包围盒估算尺寸或回退默认尺寸常量）、`transform: Transform2D`、`layer: LayerState`、`opacity: float ∈ [0,1]`。跨字段校验严格按 `node_kind` 拒绝混填字段。
   - **坐标、父子与相机规则**：完全复用 1A `core/transform.py` 与 `core/transform.ts`（左上角原点、+X 右 +Y 下、顺时针角度正、Konva `offset` 锚点语义）。节点 `transform` 为相对父节点局部变换；绘制顺序唯一确定为**父先子后深度优先，同级按 `(layer_order, node_id)` 升序**（复用 `layered_depth_first_order`）。显示宽高由 `base_width*|scale_x|` 派生，修改显示宽/高走 `scales_for_display_size` 只改 `scale`，保留镜像符号，联动与否严格由 `lock_aspect_ratio` 决定，**永不修改 `base_width/base_height`**。
   - 自环、A→B→A 循环、缺父级、跨场景父节点、重复 `node_id` 一律拒绝（复用 `evaluate_hierarchy`/`validate_parent_assignment` + DB 同场景复合外键）。不可见父节点的子孙有效可见性为 `False`；实例整体 `opacity` 与部件 `opacity` 相乘。

2. **不可变素材版本钉住与场景引用（规则六.4、六.7）**
   - 场景背景图/道具图钉住指定 `asset_id + asset_revision`；素材库「替换为新版本」只新增版本行与文件，绝不改变场景已绑定版本；用户在场景属性面板显式「升级到最新素材版本」并保存场景后才更新绑定。
   - 场景图片引用写入 `asset_references`：
     - 背景图：`source_type='scene_background'`、`ref_role='background_image'`、`source_id=<node_id>`（`node_id` 全局唯一）、`target_asset_id/target_asset_revision` 精确指向绑定版本。
     - 道具图：通过迁移扩展 CHECK 新增 `source_type='scene_prop'`、`ref_role='prop_image'`，`source_id=<node_id>`。
   - 被场景/角色部件/字体/表情映射引用的素材移除登记均返回 `409 ASSET_IN_USE` 并附引用清单；`asset_service.collect_asset_references` 扩展标签解析，使场景引用显示「场景『X』节点『Y』」、表情引用显示「角色『X』部件『Y』（表情映射）」。无引用素材移除登记只删元数据，不物理删磁盘文件。
   - 场景引用的图片与全部角色/表情引用一样自动纳入素材缺失与 SHA-256 完整性检查（底层检查统一基于 `asset_revisions`，另在报告测试中验证场景引用资产被篡改/移走后接口能检出）。

3. **SQLite 唯一事实源与场景/时间轴 JSON 快照（复用 1A/2 保存协议）**
   - 新迁移 `0004_scenes_motion.sql` 将项目库 `schema_migrations.version` 从 3 升至 **4**（`LATEST_PROJECT_DB_VERSION = 4`）；业务 `project.schema_version` / `project.json` 契约保持 **1** 不变。项目目录复用建项目时已预建的 `scenes/` 目录（扁平存放 JSON，不新建深层空目录树）。
   - 场景快照路径 `scenes/<scene_id>.json`（`_snapshot` 信封 `object_type='scene'`、`object_id=<scene_id>`、`schema_version`、`revision`、`content_sha256` + `data: SceneDefinition`）；`json_snapshots` 记录 `object_type='scene'` 行的状态机 `pending_export → synced / export_failed`。
   - 场景保存协议与阶段 2 角色保存完全一致（单事务 `BEGIN IMMEDIATE`）：
     - 事务外构造目标实体、Schema 校验与 `content_sha256`（Schema 失败绝不进写事务）→ `BEGIN IMMEDIATE` → `command_id` 幂等检查（`operation_journal.operation_type='save_scene'`，指纹含 `scene_id`；同 `command_id` 同请求重放返回首次结果不增 revision，不同内容抛 `COMMAND_CONFLICT`）→ 核对 `base_revision`（首次创建 `base_revision=0` 期望不存在、落库后 `revision=1`；已存在期望 `base_revision>=1` 等于当前 `revision`，不一致返回 `409 REVISION_CONFLICT` 且 `details.current_revision` 为最新值）→ 校验节点树与引用 `(asset_id, asset_revision)`、`character_id` 存在 → 同事务更新 `scenes`/`scene_nodes`、重建该场景背景/道具的 `asset_references` 行、写 `json_snapshots(status='pending_export')` 与 `operation_journal` → 提交后原子写 JSON 并置 `synced`。
     - JSON 写失败不丢已提交 DB 事实：返回 HTTP 200 `committed=true, snapshot_synced=false` + `SNAPSHOT_EXPORT_FAILED` 警告，`json_snapshots.status='export_failed'`；`snapshot-retry` 接口不增 revision 重新导出；打开项目时 `reconcile_scene_snapshots` 以 SQLite 为准自动修复缺失/过期/损坏/非 `synced` 的 JSON（绝不拿 JSON 反向覆盖 DB），并把已不属于存活场景/时间轴的本软件快照 JSON 移入 `backups/orphan_quarantine/`（跳过非本软件格式或无法识别的用户 JSON 文件）。
     - `content_sha256` 与 `updated_at` 必须同源（`now_dt` 与 `now_str = now_dt.isoformat()` 同一时刻），保证重算一致。
     - 项目、角色、场景、场景时间轴的 `revision` 各自独立，互不改写。
   - 删除场景：确认后同事务删除该场景节点的 `asset_references`（`source_type IN ('scene_background','scene_prop')` 且 `source_id` 属于该场景节点）、`scene_timelines` 行、`scene_nodes` 行、`scenes` 行与 `json_snapshots` 中对应 `scene`/`scene_timeline` 行；提交后把磁盘 `scenes/<scene_id>.json` 与 `scenes/<scene_id>.timeline.json`（若存在）移入 `backups/orphan_quarantine/`（不物理销毁）。
   - **角色删除保护**：被 `scene_nodes` 中 `character_instance` 引用的角色执行删除时返回 `409 CHARACTER_IN_USE` 并附引用场景列表（`scene_id`、名称、实例节点数），原角色部件、引用、表情映射与快照保持不动。未被引用角色删除时同事务额外清理 `character_expression_maps` 行与该角色部件对应的 `'expression_part'` 引用行。

4. **角色表情映射（动作与表情页子标签「角色表情映射」）**
   - 表情集合严格采用 1A `ExpressionName` 8 种预设：`normal, happy, sad, angry, surprised, hesitant, afraid, embarrassed`。不为 3D 或 AI 生成表情另造自由字典参数。
   - `ExpressionPartOverride`（值对象，无万能 dict）：
     - `component_id: str`（必须属于该角色 `components`，同一映射同一 `expression` 下不允许重复 `component_id`）。
     - `asset_id: str | None`、`asset_revision: int | None`（换部件图片版本：必须同时为 `None` 或同时非空且版本真实存在于 `asset_revisions`；同时非空时钉住该不可变版本）。
     - 可选局部覆盖字段：`override_x, override_y, override_scale_x, override_scale_y, override_rotation, override_opacity`（0~1）, `override_visible: bool | None`（全部默认 `None` 表示继承原部件字段）。`anchor`、`base_width/base_height`、`parent_component_id`、`layer_order` 不可由表情覆盖（防止换表情破坏树结构/锚点几何语义；可见性与不透明度可覆盖）。
     - 模型校验：至少提供一个非空覆盖字段或换图版本（禁止完全空覆盖行）。
   - 表情映射存储表 `character_expression_maps`（`character_id` 主键外键到 `characters ON DELETE RESTRICT`、`revision`、`payload_json`、`updated_at`），**不修改** `CharacterDefinition` 表结构与 `characterDraftModel`，角色部件装配页零回归。`payload_json` 存强类型 `ExpressionMapPayload`（`expressions: list[ExpressionMapping]`，每个 `ExpressionMapping` 含 `expression` 与 `overrides`；同一映射内 `expression` 不重复）。
   - `apply_expression_overrides(components, overrides) -> list[CharacterComponent]` 纯函数：返回深拷贝合并后的新部件列表，原列表与角色对象不被修改；未覆盖字段与未列出的部件自动回落原属性。
   - 表情映射保存接口（`PUT .../characters/{cid}/expression-map`）：`base_revision`（不存在时传 0 创建 `revision=1`）、`command_id` 幂等（`operation_type='save_expression_map'`）、校验部件归属/素材版本存在与覆盖合法性；同事务先删该角色全部旧 `'expression_part'` 引用行（`source_id IN (SELECT component_id FROM character_components WHERE character_id=?)`），再按新映射去重后插入 `'expression_part'`、`ref_role='component_image'`、`source_id=<component_id>` 行（用 `INSERT OR IGNORE` 主键去重），更新 `character_expression_maps` 行并递增映射自身 `revision`（不改角色 `revision`、不改 `character_components` 原值）。保存后立即失效/更新前端预览。
   - 表情映射以 SQLite 为唯一存储（不单独导出 JSON 文件快照），随项目库级备份、恢复与另存为自动完整迁移。

5. **动作模板与时间轴编排（动作与表情页子标签「场景时间轴」与「动作模板库」）**
   - 场景时间轴作为独立聚合存 `scene_timelines` 表（`scene_id` 主键外键到 `scenes ON DELETE RESTRICT`、`revision`、`events_json`、`updated_at`）：
     - `events` 为 1A `TimelineEventEntity` 列表，但保存接口与 Schema 额外用校验器限定：`event_kind ∈ {'motion','expression','camera'}`（**拒绝 `lip_sync`**，返回 `TIMELINE_EVENT_KIND_UNSUPPORTED`），`anchor.anchor_mode` 仅允许 `'absolute'`（拒绝 `audio_relative` 音频锚点，留阶段 5），`span` 支持 1A `microsecond`（整数 `start_us/duration_us`）与 `frame`（整数 `start_frame/duration_frames`）两种模式。
     - 1A `TransformMotionParams` 增加可选 `target_opacity: float | None = Field(default=None, ge=0.0, le=1.0)`（纳入 `require_target` 至少一项检查，使 1A 已允许的 `opacity` channel 有对应目标参数）；1A `EventCommonFields` 增加可选 `easing: Literal['linear','ease_in_out','ease_out'] = 'linear'`（`expression` 事件不使用缓动）。均为带默认值的向后兼容字段。
     - **目标类型匹配强校验**：
       - `motion`：`target_instance_id` 必须等于该场景某个 `node_id`（任意场景节点均可做变换动画）；`channel` 限 1A 允许的 `position/rotation/scale/opacity`。
       - `expression`：`target_instance_id` 必须是该场景中 `node_kind='character_instance'` 的节点 ID（对非角色实例或不存在节点报错 `TIMELINE_TARGET_TYPE_MISMATCH` / `TIMELINE_TARGET_NOT_FOUND`）；`channel='expression'`。
       - `camera`：`target_instance_id` 必须等于固定常量 `CAMERA_TARGET_ID = 'scene_camera'`；`channel='camera'`，`params.kind` 为 1A 的 `camera_pan/camera_zoom/camera_shake`（shake 必须带 `seed`）。
     - **重叠冲突规则**：保存时间轴时复用 1A `detect_channel_overlaps`（分组键 `(target_instance_id, channel)`、半开区间 `[start, end)`、精确分数比较，不因 29.97fps 微秒截断误判）：存在 `warning_only=False` 硬冲突时**拒绝保存**（HTTP 409 `TIMELINE_OVERLAP_CONFLICT`，`details` 附冲突事件对 ID 列表），不落库、不增 revision、不消耗 `command_id`；双方 `allow_overlap=True` 的软重叠允许保存并在 `warnings` 中返回 `TIMELINE_OVERLAP_WARNING` 明细。
     - 时间轴保存接口：`base_revision`（首次创建传 0，已存在传当前 `revision`）+ `command_id` 幂等（`operation_type='save_scene_timeline'`）+ `scene_id` 存在性检查；成功更新时间轴自身 `revision`（不改场景/角色/项目 `revision`），同事务更新 `json_snapshots`（`object_type='scene_timeline'`、`object_id=scene_id`）为 `pending_export`，提交后原子写 `scenes/<scene_id>.timeline.json`（`_snapshot` 信封 + `data` 含 `scene_id, revision, duration_us, events` 的 `SceneTimelineSnapshotData`）并置 `synced`；快照失败/重试/重开对账/删除隔离规则与场景 JSON 完全相同。时间轴总预览时长 `duration_us: int >= 0` 存于 `scene_timelines.duration_us`（用于播放器时间轴尺度与播完停止，事件区间超出 `duration_us` 不强制禁止，界面提示并支持「按最晚事件结束自动设时长」按钮）。
     - **删除场景节点的引用保护**：若某节点 ID 出现在该场景时间轴事件的 `target_instance_id` 中，默认保存场景（含删除该节点）返回 `409 SCENE_NODE_REFERENCED_BY_TIMELINE`（`details` 附引用事件 ID 列表），前端弹确认框；用户显式确认后前端以 `SaveSceneRequest.remove_orphan_timeline_events=True` 重发，后端在**同一事务**删除这些时间轴事件、将时间轴 `revision+1`（置 `json_snapshots` 对应行 `pending_export`）并完成场景保存（`scene.revision+1`），提交后分别原子导出场景 JSON 与时间轴 JSON，响应 `warnings` 明确列出已移除事件数。若场景节点新增/保留后时间轴中仍存在本就不存在的 `target_instance_id`（防外部异常），时间轴保存拒绝而场景快照对账不受影响。

   - **动作模板（内置只读预设 + 用户自定义模板）**：
     - 内置动作模板 `BUILTIN_ACTION_PRESETS`（纯 Python 常量/纯函数生成，前端经接口获取同一列表展示，**至少 6 个**）：
       1. `呼吸起伏`（scale_y 小幅度往复 motion，ease_in_out）
       2. `点头示意`（位置 Y 小幅下压回弹 motion）
       3. `左右摇头`（rotation 正负交替 motion）
       4. `开心登场`（scale 缩放 + 位移组合 + happy 表情区间）
       5. `惊讶后退`（位移后退 + surprised 表情区间）
       6. `镜头缓慢推近`（camera_zoom 事件作用于 `scene_camera`）
       7. `镜头紧张震动`（camera_shake 带显式固定 `seed` 作用于 `scene_camera`）
     - 模板事件模型 `ActionPresetEvent`（判别联合 `motion`/`expression`/`camera` 三选一）：字段含 `channel`、`span: TimeSpan`（相对模板起点的偏移时间跨度，`start_us/start_frame >= 0`）、`easing`（默认 `'linear'`）、`priority: int = 0`、`allow_overlap: bool = False`、`params`（复用 1A `TransformMotionParams` / `ExpressionEventParams` / `CameraMotionParams` 并做同样的 kind/channel 一致性校验）。**不含 `target_instance_id`**（铺入时绑定目标）。
     - 自定义模板表 `action_presets`：`action_id` PK（`act_` 前缀符合 `ID_PATTERN`）、`name`、`description`、`duration_us`（`>0`）、`events_json`、`schema_version`（默认 1）、`revision`、`created_at`、`updated_at`。CRUD 走乐观锁（创建 `base_revision=0` 或新建接口直接建；保存修改 `base_revision` 核对，过期 409 `REVISION_CONFLICT`）与 `command_id` 幂等。校验所有事件 `span` 终点（按项目 fps 将 frame 模式精确换算成微秒比较）不超过模板 `duration_us`，禁止 `lip_sync` 与负起点。删除动作模板**不修改**已铺入场景时间轴的事件（铺入即解耦）。
     - 纯函数 `instantiate_action_preset(preset_events, target_node_id, offset, track_id, fps_num, fps_den) -> list[TimelineEventEntity]`：按目标场景节点 `node_id` 与铺入起点偏移（整数微秒或整数帧精确偏移）生成全新事件 `id`（`new_id('evt')`），设置 `target_instance_id=target_node_id`、`track_id=track_id`、`anchor_mode='absolute'`；`motion` 事件铺入任意节点，`expression` 模板事件只允许铺入到 `character_instance` 类型目标（前端在选目标时过滤，纯函数与后端保存校验双层保证；若模板含混合 motion+expression 且目标为角色实例节点，motion 允许作用于该角色实例的场景节点本身，语义一致）；`camera` 类模板事件目标固定为 `'scene_camera'`（若一个模板同时含 camera 事件与普通节点事件，铺入时按事件类型分别路由目标：camera → `'scene_camera'`，motion/expression → 所选 `target_node_id`）。全部相对时间偏移用 `Fraction` 精确计算后落到整数微秒或整数帧（frame 模式在 frame 域整数相加，无精度损失；microsecond 模式整数微秒相加）。
     - 「从时间轴选中事件保存为自定义模板」纯函数：取选中若干时间轴事件，以其最小 `span` 起点为相对零点（`start` 减零点，使用精确分数/同域整数运算，frame 事件保持 frame 域）重写各事件 `span` 起点、`duration_us` 取各事件最大终点减零点的向上取整整数微秒（用显式命名向上取整 `ceil_fraction_us`，不做隐式截断），剥离 `target_instance_id` 生成 `ActionPresetEvent` 列表。
     - 动作模板以 SQLite 为唯一存储（内置模板不落表），随项目库级备份、恢复与另存为自动完整迁移。

6. **时间轴求值与场景渲染 IR（纯函数、确定性、预览与导出同源）**
   - 纯函数模块 `backend/app/core/timeline_eval.py`（无 DB/网络副作用，不修改输入）：
     - 精确时间比较：用 `core/timebase.py` 的 `span_start_us_exact` / `span_end_us_exact` 得到 `Fraction` 微秒值；求值游标为整数微秒 `time_us`（`Fraction(time_us, 1)` 参与比较，避免浮点累计误差）。帧预览请求提供 `frame_index` 时用 `frame_time_us_exact(frame_index, fps_num, fps_den)` 精确转 `Fraction`。
     - 半开区间包含：事件在 `start <= t < end`（精确 `Fraction` 比较）视为命中；零时长事件不产生区间（除非为静态终点事件？第一版统一按半开区间，不特殊化零时长事件）。
     - **motion 按字段状态延续插值**：对节点的每个可动属性 `x, y, scale_x, scale_y, rotation, opacity` 独立求值：先取节点静态变换基础值（实例 `transform` 对应字段）；按区间起点升序处理已在当前 `t` **开始前已结束**（`end <= t`）的同目标 motion 事件，其 `params` 中指定的字段终值覆盖当前状态值；若 `t` 落在某事件 `[start, end)` 内（若多事件重叠且被允许，按 `(priority 降序, span.start 降序, id 字典序升序)` 确定性取最高优先者），起点状态为上述「截至该事件 `start` 已结束事件终值覆盖后的状态」，当前进度 `u = clamp((t - start)/(end - start), 0, 1)`（`Fraction` 精确算后转 float 一次），经缓动函数映射（`linear`: `u`；`ease_in_out`: `3u² - 2u³`；`ease_out`: `1 - (1-u)²`，纯多项式无三角函数平台差异）后对该事件 `params` 指定的每个目标字段从起点值向 `target` 线性插值（如 `scale_x` 从 `-1` 到 `1` 直接线性数值插值跨零连续，不破坏镜像数学连续性）；未在该事件指定的字段保持当前状态值不变。返回每个目标节点 ID 的求值变换 `EvaluatedMotionTransform`（`x, y, scale_x, scale_y, rotation, opacity` 强类型模型列表，不用 dict 输出）。
     - **expression 区间生效**：`t` 命中某 `expression` 事件时，按上述确定性优先级取最高者的 `params.expression`；否则返回 `None`（由场景编译层回退到该实例的 `base_expression`）。
     - **camera 求值**：基础相机 `(x, y, zoom, rotation_deg)`；`camera_pan` 在区间内将相机 `x/y`（未指定字段保持当前状态）从起点插值到 `target_x/target_y`，区间后保持终值；`camera_zoom` 将 `zoom` 插值到 `target_zoom`（>0）；`camera_shake` 在区间内对相机位置叠加确定性伪随机偏移：用显式 `seed`、事件 `id` 与离散时间桶（每桶 `duration/20` 或 `33333` 微秒一帧桶，取 `int(t // bucket_us)`，纯 SHA-256 哈希 `(seed, bucket, axis)` 映射到 `[-1, 1]` 并乘以随区间剩余时间线性衰减的包络幅度 `amplitude * (1-u)`，固定 `amplitude` 默认常量 12.0 像素）计算偏移，相同输入逐字节一致、不同 `seed` 输出不同。相机 `zoom` 叠加顺序：基础 `camera.zoom` 先乘以缩放事件因子或直接用 zoom 事件目标插值（定为：pan/zoom/shake 三个 channel 分桶按各自 channel 规则求值后合并，互不覆盖不同字段；`camera_pan` 管 x/y，`camera_zoom` 管 zoom，`camera_shake` 管 x/y 附加偏移）。
   - `backend/app/renderers/scene_ir.py` 纯函数 `compile_scene_ir(scene, characters_by_id, timeline_events, expression_maps_by_char, media, *, time_us=0, seed=0) -> RenderSceneSnapshot`：
     - 校验场景节点树（复用 `evaluate_hierarchy`）与 `media`；角色实例的部件 `compile_character_ir` 复用 1A/2 规则。
     - 计算每个场景节点的局部/世界矩阵（未做 motion 的字段保持节点静态 `transform`，motion 求值出的变换字段覆盖对应节点 `transform` 后计算节点局部矩阵），场景根世界矩阵为节点树世界矩阵；相机矩阵 `M_view = T(W/2, H/2) * S(cam_zoom, cam_zoom) * R(-cam_rotation_deg) * T(-cam_x, -cam_y)`（`W,H` 为场景 `width/height`，即画布中心观察相机位置）。**最终 `RenderNode.world_matrix` = `M_view * M_scene_node_world * (部件矩阵相对实例链)`**：具体实现时对角色实例节点，先求其实例世界矩阵 `M_inst_world`（含父链），再将部件在角色内的局部/世界矩阵与实例变换组合（部件相对角色原点的变换：把 `CharacterComponent.transform` 视作角色内坐标，角色原点在实例几何锚点处？**必须定死避免歧义**：规定角色实例坐标系原点对应实例节点锚点：实例局部矩阵 `M_inst_local = local_matrix(inst_transform, inst_geometry)`；角色部件矩阵 `M_part_in_char` 先经偏移 `T(-inst_geometry.base_width/2, -inst_geometry.base_height/2)` 或直接使用实例锚点？**最简且无偏移歧义的规则**：实例节点的局部矩阵直接为 `local_matrix(inst_transform, inst_geometry)`，部件相对实例的坐标直接复用角色部件自身 `transform`（角色部件坐标即相对该实例节点局部原点的坐标，实例 `geometry` 仅作为该实例锚点计算的参考框/默认显示宽参考，不额外平移部件）。为了让用户在场景里拖动实例节点时部件整体跟随且锚点直观，实例局部矩阵用 `T(x,y) * R(rot) * S(sx,sy) * T(-ax*base_w, -ay*base_h)`，部件在其内部的局部矩阵仍为部件 `local_matrix` —— 因此节点自身 `T` 的 `(x,y)` 就是部件局部原点 `(0,0)` 映射到场景的位置。新建角色实例时默认 `anchor_x=0.5, anchor_y=0.5`，部件在角色内以 `(0,0)` 附近为中心（如 2 中部件 x=480,y=360 是像素坐标 —— 为避免实例内部件偏离实例位置 480px，**新建实例时默认将部件坐标按角色部件包围盒中心归零的偏移换算到实例局部**，或更简单：实例内部坐标原点就取部件包围盒中心 `(cx, cy)`：实例内绘制部件时用 `T(-cx, -cy)` 包裹部件树。定死公式：实例内部件坐标先统一乘 `T(-bbox_cx, -bbox_cy)` 使部件群围绕实例局部原点 `(0,0)` 排列，再应用实例自身变换 `local_matrix`；`bbox_cx, bbox_cy` 为部件几何根节点位置中心/包围盒中心的确定值，默认取部件所有根部件 `(x, y)` 均值，便于实例围绕中心旋转缩放）。此规则写成纯函数并在共享向量测试中验证，前后端严格一致。）
     - `RenderSceneSnapshot` 输出节点列表（`scene_id=scene.id`、`time_us=time_us`、给定 `media` 与 `seed`）：
       1. 第一个元素为场景底色背景节点：`id=f"{scene.id}:bg_color"`、`kind='background'`、`color=scene.background_color`、单位局部/世界矩阵（铺满场景由 `geometry` 颜色底色在渲染层铺满画布，IR 用 `kind='background'` + `color` 表达，无 `asset_ref`，`opacity=1.0`，`layer_path=[-1]`? `layer_path: list[int]` 允许任意 int 但保持非负语义，用 `[0]` 前缀约定或颜色节点排在首位 `layer_path=[]`）。为避免与真实图层序号混淆，底色节点 `layer_path=[0]` 并作为 `nodes` 首位，其余场景节点 `layer_path=[1, ...]` 前缀拼接。此约定在文档与测试固定。
       2. 按场景可见绘制顺序追加各场景节点对应渲染项：`background_image` → `kind='background'` 带 `asset_ref`（`ResourceRef(kind='project_asset', asset_id, asset_revision)`）；`prop_image` → `kind='image'` 带 `asset_ref`；`character_instance` → 先求当前时刻有效表情（时间轴 expression 命中结果，否则实例 `base_expression`），取该角色已保存/传入的 `expression_map` 中对应表情的 `overrides` 应用 `apply_expression_overrides` 到该角色部件，再按阶段 2 `compile_character_ir` 规则计算部件世界矩阵（叠加 `T(-bbox_cx,-bbox_cy)` 与实例/父链变换与相机矩阵），每个部件输出一个 `RenderNode`（`id=f"{node_id}:{component_id}"`、`kind='character_part'`、`asset_ref` 指向部件（或表情覆盖后）的 `(asset_id, asset_revision)`、`opacity = 部件有效 opacity * 实例当前求值 opacity * 实例祖先链不透明度`? 实例 `opacity` 由 motion 求值/静态实例 `opacity` 给出，父节点 opacity 若不为 1 也相乘 —— 规则定死：渲染项 `opacity` 为从场景根到该实例沿途所有节点 `opacity` 与 motion 覆盖后的 `opacity` 之积，再乘部件自身 `opacity`；`visible` 为实例及场景祖先有效可见性与部件有效可见性之与）。`layer_path` 以 `[1, ...场景节点同级序号路径]` 加部件层序号路径。相同输入两次编译 `model_dump_json(by_alias=True)` 的 SHA-256 完全一致，且不修改传入数据。
   - 前端实时预览用同源 TypeScript 纯函数 `frontend/src/modules/motion/sceneEvalModel.ts` 实现相同规则，并共用 `contracts/vectors/scene_eval_vectors.json` 与 `timeline_eval_vectors.json` 测试向量，保证浏览器 Konva 预览与后端 IR 编译数值一致（浮点误差 `<1e-6`，共享分数/整数时间值完全一致）。预览渲染只读取草稿计算展示属性，**绝不改写草稿中的静态 `transform`、`base_expression` 或已提交数据**。

7. **项目生命周期集成（打开、迁移、备份、恢复、另存为、健康检查）**
   - 新建项目 DB 迁移版本 4、业务 `schema_version` 1；真实 v1/v2/v3 项目未确认时只读预检提示迁移，确认后生成 `pre_migrate` 在线保护备份（DELETE 单文件、`integrity_check='ok'`、版本等于升级前版本）并以 `atomic_batch=True` 原子升级到 v4。
   - `0004_scenes_motion.sql` 对 `asset_references` 的 CHECK 扩展采用**事务内建新表→`INSERT ... SELECT` 复制全量行→DROP 旧表→RENAME 新表→重建索引**（由迁移器逐语句 `conn.execute` 在外层 `immediate_transaction` 中执行，不使用会隐式 COMMIT 的 `executescript`）；迁移后 `_verify_db_health` 自动做 `PRAGMA foreign_key_check` 与 `integrity_check`。
   - `open_project` 在现有角色快照对账之后调用 `reconcile_scene_snapshots`（DB 版本 ≥4 才执行；返回 `(repaired_count, warnings)`，仅在内部聚合返回时不改变 1B `snapshots_repaired` 布尔字段与既有断言；`OpenProjectResult` 可新增带默认值的 `scene_snapshots_repaired: int = 0` 字段）。
   - `restore_backup` 换库后既有 `apply_migrations(..., atomic_batch=True)` 自动将旧备份升至 v4；重绑定会话后除现有 `sync_snapshot_now()` 与 `reconcile_character_snapshots` 外，调用 `reconcile_scene_snapshots` 同步/重建场景与时间轴 JSON、清理孤儿场景 JSON 并隔离；`character_expression_maps` 与 `action_presets` 随库文件恢复。
   - `save_as_project` 在事务中将 `json_snapshots` 的 `object_type IN ('character','scene','scene_timeline')` 行统一置 `status='pending_export'`（保留现有 `scenes` 普通树复制与 `copied_scene_files` 字段逻辑不变），副本随后走标准 `open_project` 打开 → `reconcile_scene_snapshots` 与角色对账会从 SQLite 重新导出覆盖全部 JSON 快照，保证副本 JSON 与 DB 完全一致、无幽灵 JSON；副本生成新 `project_id`、`origin_project_id` 正确，`operation_journal` 清空后重新建立副本自身保存账本。

8. **前端工作台与作用域撤销**
   - 左侧导航仍严格 6 项（顺序 `home, characters, scenes, motions, video, library`）：
     - 开放 5 个真实页：`项目主页`、`角色资产`、`场景资产`（新）、`动作与表情`（新）、`素材库`。
     - 仅 `视频制作` 保留诚实占位「未实现 · 计划阶段 5」且无死功能按钮。
     - `LEFT_NAV_ITEMS` 常量保留原样（1B `workspaceModel.test.ts` 零改动全过）；`WORKSPACE_NAV_ITEMS` 更新 `scenes` 与 `motions` 为 `implemented: true, stageLabel: null`；阶段 2 自写的 `stage2Nav.test.ts` 中对这两项未实现的断言更新为已实现并断言 `video` 仍占位（属功能开放预期演进，不是削弱安全断言）。
   - 作用域撤销栈复用 `HistoryScopeManager<T>`（100 步上限、500ms `merge_key` 合并窗口），新增独立 key 前缀：
     - `scene_assembly:<scene_id>`（场景草稿）
     - `scene_timeline:<scene_id>`（时间轴事件与 `duration_us` 草稿）
     - `action_preset:<action_id>`（自定义动作模板草稿）
     - `expression_map:<character_id>`（角色表情映射草稿）
     四者与项目设置栈、角色装配栈完全隔离，互不收串栈影响。编辑与撤销/重做只改本地草稿、不发写请求、不改 `revision`；手动保存成功后更新 `committedState` 并保留对应栈（与 5.4 一致）。
   - 生命周期清空：关闭项目、切换/另存项目、从备份恢复后、重载服务端最新数据、载入恢复草稿后，在 `App.tsx` 既有 `clearAllWorkspaceHistories()` 中一并清空全部新增 `HistoryScopeManager` 栈、清空各页未保存草稿标记并递增页面生命周期 epoch 重挂载对应常驻页面。`scenes` 与 `motions` 页面在项目打开期间常驻挂载于外层容器（`display` 控制显隐，`key` 含项目 id + 对应 epoch），切导航 tab 不丢草稿和撤销栈；页面 `isActive=false` 时注销全局快捷键/顶部菜单分发句柄。动作与表情页对外暴露一个统一 `MotionEditorHandle`（`save()`、`undo()`、`redo()`、`isDirty()`、`openConflict` 内部处理），其内部把保存/撤销/重做路由到当前激活子标签对应的作用域草稿与历史栈，并保证顶部菜单「保存项目 (Ctrl+S)」在角色/场景/动作页激活时只保存对应业务草稿而不误保存项目设置（与阶段 2 角色页行为一致）。
   - 未保存切换守卫：在场景列表切换场景、关闭项目、动作页切换场景/模板/角色时，若当前作用域草稿 dirty，弹三选 Modal（保存并继续 / 放弃更改并继续 / 取消），按钮提供明确 `data-testid` 供 E2E 验证。
   - 冲突与错误提示：409 `REVISION_CONFLICT` 弹明确冲突 Modal（显示服务端当前 revision 与本地 base_revision，提供「加载服务端最新版本（丢弃本地未保存修改）」与「取消保留本地草稿」选项，不做未经确认的危险覆盖）；时间轴硬重叠 409 `TIMELINE_OVERLAP_CONFLICT` 弹窗列出冲突事件 ID；删除被时间轴引用节点 409 `SCENE_NODE_REFERENCED_BY_TIMELINE` 弹确认框说明将同步删除 N 条关联事件后再保存；删除被场景引用角色 `CHARACTER_IN_USE` 明确展示引用场景名称；快照失败 `SNAPSHOT_EXPORT_FAILED` 显示告警 tag 与「重试快照」按钮。
   - 前端实时预览：
     - 场景页提供「静态预览时间」微秒/帧输入（默认 0）或「按场景已保存时间轴预览」可选开关，默认展示场景静态搭建状态（静态变换 + `base_expression`），避免搭建时自动播放干扰布局。Konva 用嵌套 `Group`/`Image`（`x, y, rotation, scaleX, scaleY, offsetX, offsetY` 对应 `Transform2D`）渲染父子变换；角色实例内部部件围绕实例原点偏移后渲染；选中场景节点用 `Transformer` 或属性面板编辑，画布拖动只改本地草稿。
     - 动作与表情「场景时间轴」提供播放/暂停/停止按钮、可拖动时间游标滑块（整数微秒）、`-1帧/+1帧` 逐帧步进按钮（按项目 `fps_num/fps_den` 用精确分数把帧号转整数微秒显示，播放时钟每次 rAF 以单调时间增量四舍五入一次到整数微秒累加，播放时间只存预览状态，绝不写入事件或草稿）。播放头处画布实时调用同源 TS 求值函数计算节点变换、角色表情覆盖与相机视图，Konva 画布渲染对应状态（包括角色表情换图预览，复用有界 LRU 预览 Blob 缓存）。提供轨道时间标尺与按 `track_id` 分组的事件色块条（绝对定位 `left/width` 按总时长百分比，点击色块选中事件；硬重叠事件色块高亮红色警告并标徽标），精确数值编辑通过属性面板表单（微秒/帧双模式输入与「对齐到帧」显式按钮）完成，确保数值精确可靠不依赖拖拽像素估算。

9. **性能与硬件加速泛用性原则**
   - 预览图片继续走 `GET /assets/{id}/content?asset_revision=N`（ETag/304），前端 Blob 缓存复用 2 的 LRU（不超预算）。
   - 场景 IR 编译与时间轴求值均为纯内存函数，设计保证在 500 部件 + 200 事件规模下保持毫秒级响应；基准脚本只记录真实测量值，不设脆弱环境敏感耗时硬断言。
   - 阶段 3 不接外部 AI/TTS（适配器继续 `enabled=False`），不下载模型权重、不调外部 API。本机 GT 730 不满足 NVENC 条件，不做也不虚报独显加速；跨机独显机器（如 RTX 4060 Laptop）浏览器硬件加速偏好沿用 1B `HardwareAccelerationSettings.browser_render_mode` 配置与本机自检，编码加速留第 7 阶段实测。

---

## 2. 严格不做的范围（留待后续阶段）

- **阶段 4（文字系统）**：`TextEntity` 排版绘制（Text Renderer 字号/字重/描边/阴影/自动换行/溢出省略号渲染）、文字入场景节点类型（本阶段 `SceneNode.node_kind` **不包含** `text`）、文字动画、字幕轨。
- **阶段 5（音频与视频制作）**：音频上传/解码/波形/音量、TTS 配音、外部模型生成动作或素材（适配器保持默认关闭）、`audio_relative` 音频锚定事件（阶段 3 时间轴明确拒绝）、`lip_sync` 口型事件与自动口型生成、分镜镜头管理、成片合成与预览导出。
- **阶段 7（编码导出加速）**：FFmpeg 视频编码、NVENC/QSV/AMF 硬件编码实测与 GPU 推理加速。
- 其他明确不做：多人实时协同与并发编辑锁服务（乐观锁仅处理单用户过期写入与 revision 冲突）、复杂时间轴关键帧贝塞尔曲线图形编辑器（仅三种确定性多项式缓动与表单数值编辑）、未保存内存草稿（角色/场景/时间轴/模板/表情映射）跨进程断电或强杀恢复（延续 `TD-013` 诚实边界，依靠未保存三选守卫防止主动切换误丢）、场景模板商店或跨项目动作云同步。

---

## 3. 数据库与目录结构（新增部分，兼容不删旧）

### 3.1 迁移 `backend/app/db/project_migrations/0004_scenes_motion.sql`
- 新增表（全部含明确列约束与必要索引，不修改 0001–0003 已有业务列）：
  - `scenes`：`scene_id TEXT PRIMARY KEY`、`name TEXT NOT NULL`、`description TEXT NOT NULL DEFAULT ''`、`width INTEGER NOT NULL CHECK (width > 0 AND width % 2 = 0)`、`height` 同理、`bg_r/bg_g/bg_b/bg_a REAL NOT NULL`（CHECK 0..1）、`camera_x/camera_y REAL NOT NULL DEFAULT 0`、`camera_zoom REAL NOT NULL CHECK (camera_zoom > 0) DEFAULT 1`、`camera_rotation REAL NOT NULL DEFAULT 0`、`schema_version INTEGER NOT NULL DEFAULT 1`、`revision INTEGER NOT NULL CHECK (revision >= 1)`、`created_at TEXT NOT NULL`、`updated_at TEXT NOT NULL`；索引 `idx_scenes_updated(updated_at)`。
  - `scene_nodes`：`node_id TEXT PRIMARY KEY`、`scene_id TEXT NOT NULL REFERENCES scenes(scene_id) ON DELETE RESTRICT`、`node_kind TEXT NOT NULL CHECK (node_kind IN ('background_image','prop_image','character_instance'))`、`name TEXT NOT NULL`、`parent_node_id TEXT`、`asset_id TEXT`、`asset_revision INTEGER CHECK (asset_revision IS NULL OR asset_revision >= 1)`、`character_id TEXT`、`base_expression TEXT NOT NULL DEFAULT 'normal' CHECK (base_expression IN ('normal','happy','sad','angry','surprised','hesitant','afraid','embarrassed'))`、`base_width REAL NOT NULL CHECK (base_width > 0)`、`base_height` 同理、`pos_x/pos_y/scale_x/scale_y/rotation_deg/anchor_x/anchor_y/lock_aspect_ratio/layer_order/visible/locked/opacity`（约束与 0003 `character_components` 对应列一致）、`UNIQUE(scene_id, node_id)`、复合外键 `(scene_id, parent_node_id) REFERENCES scene_nodes(scene_id, node_id) ON DELETE RESTRICT`、`FOREIGN KEY (character_id) REFERENCES characters(character_id) ON DELETE RESTRICT`、复合外键 `(asset_id, asset_revision) REFERENCES asset_revisions(asset_id, asset_revision) ON DELETE RESTRICT`；跨字段 CHECK：`node_kind='character_instance'` 时 `character_id IS NOT NULL AND asset_id IS NULL AND asset_revision IS NULL`，`node_kind IN ('background_image','prop_image')` 时 `character_id IS NULL AND asset_id IS NOT NULL AND asset_revision IS NOT NULL`。索引 `(scene_id)`、`(character_id)`、`(asset_id, asset_revision)`。
  - `scene_timelines`：`scene_id TEXT PRIMARY KEY REFERENCES scenes(scene_id) ON DELETE RESTRICT`、`duration_us INTEGER NOT NULL DEFAULT 0 CHECK (duration_us >= 0)`、`events_json TEXT NOT NULL DEFAULT '[]'`、`revision INTEGER NOT NULL CHECK (revision >= 1)`、`updated_at TEXT NOT NULL`。
  - `character_expression_maps`：`character_id TEXT PRIMARY KEY REFERENCES characters(character_id) ON DELETE RESTRICT`、`payload_json TEXT NOT NULL`、`revision INTEGER NOT NULL CHECK (revision >= 1)`、`updated_at TEXT NOT NULL`。
  - `action_presets`：`action_id TEXT PRIMARY KEY`、`name TEXT NOT NULL`、`description TEXT NOT NULL DEFAULT ''`、`duration_us INTEGER NOT NULL CHECK (duration_us > 0)`、`events_json TEXT NOT NULL`、`schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version >= 1)`、`revision INTEGER NOT NULL CHECK (revision >= 1)`、`created_at TEXT NOT NULL`、`updated_at TEXT NOT NULL`。
- `asset_references` CHECK 扩展：重建表增加 `source_type` 允许 `'scene_prop'`（保留原有 `'project_font','character_component','expression_part','scene_background','timeline_audio'`）与 `ref_role` 允许 `'prop_image'`（保留原有 `'font_file','component_image','background_image','audio_clip','effect_file'`），完整复制旧行、保留原 2 个索引 `idx_ref_target` 与 `idx_ref_source`。同步更新 `app/schemas/asset.py` 中 `AssetReference` / 相关 Schema 的 `source_type` 与 `ref_role` Literal 集合。
- `LATEST_PROJECT_DB_VERSION = 4`；`LATEST_KNOWN_VERSION` 与 `migrations/`（1A 基线目录）保持原值不动（1A 默认目录只含 0001 的测试约定不变）。

### 3.2 项目目录落盘
```
<项目根>/
├── <DB_FILENAME>               # SQLite 唯一事实源（以 connection.DB_FILENAME 常量为准，不改名；绝不手删 -wal/-shm）
├── project.json                # 项目设置快照（不变）
├── characters/                 # 角色 JSON 快照目录（2 已有；场景内不放 PNG）
├── scenes/                     # 场景 JSON 快照 <scene_id>.json 与时间轴快照 <scene_id>.timeline.json（扁平存放）
│                               # 不存放用户图片二进制；不手工编辑
├── assets/
│   ├── fonts/                  # 用户导入字体（1B）
│   └── images/                 # 场景背景/道具/部件/表情图片统一在此：<asset_id>_v<asset_revision>.<ext>（2 规则不变）
└── backups/
    └── orphan_quarantine/      # 删除/孤儿角色、场景、时间轴 JSON 移入隔离区（不物理销毁）
```
- `asset_references` 中 `source_id` 约定：场景背景/道具用 `node_id`，表情映射部件引用用 `component_id`，角色默认部件继续用 `component_id` 且 `source_type='character_component'`（与 `'expression_part'` 主键不同源不互删）。

---

## 4. 小阶段拆分与门禁

| 小阶段 | 主要内容 | 专属验证 | 提交方式 |
| --- | --- | --- | --- |
| 方案锁定 | 本文件先行单独提交锁定 A–K | 文档落盘并单独 commit | `docs(3): lock ...` |
| 3-T1 | `0004_scenes_motion.sql`（含 `asset_references` 重建扩 CHECK 与全行保留测试）、`LATEST_PROJECT_DB_VERSION=4`、`AssetReference` Literal 同步；允许清单内测试版本/故障编号适配；场景/表情映射/动作模板/时间轴请求响应与快照 Schema 与 JSON Schema 导出；`timeline_eval.py` 与 `scene_ir.py` 纯函数内核；`target_opacity` 与 `easing` 兼容字段；共享求值/场景向量 `contracts/vectors/scene_eval_vectors.json` 与 `timeline_eval_vectors.json`；Python 内核测试 `test_stage3_t1_core.py` | 新增测试全过 + `run_tests.ps1` 五步全过 | 本地 commit `3-T1` |
| 3-T2 | 场景后端：`scene_repo.py`、`scene_service.py`、`scene_snapshot_service.py`、`api/v1/scenes.py`（CRUD、首次创建 base_revision=0、乐观锁、幂等、版本钉住与引用同步、快照状态机/重试/打开对账/孤儿隔离、删除场景连带时间轴清理与隔离、被场景引用角色删除 `CHARACTER_IN_USE`、素材引用标签扩展 `scene_background/scene_prop`、项目健康检查场景引用完整项、预览 IR 接口）；接入 `project_service.open_project` 与 `backup_service.restore_backup/save_as_project`；`test_stage3_scenes.py` | 新增测试全过 + 五步门禁全过 | 本地 commit `3-T2` |
| 3-T3 | 动作与表情后端：时间轴 CRUD/保存（目标匹配校验、lip_sync/audio_relative 拒绝、重叠硬冲突 409 与软冲突 warning、乐观锁/幂等、快照/重试/重开对账/删除场景联动）、场景保存 `remove_orphan_timeline_events` 联动清理、表情映射接口与引用同步（`expression_part` 标签）、内置动作模板列表接口 + 自定义模板 CRUD（时长边界校验、乐观锁/幂等、删除不影响已铺入事件）、铺入/片段存模板纯函数接口或核心函数直接复用；`test_stage3_motion.py` | 新增测试全过 + 五步门禁全过 | 本地 commit `3-T3` |
| 3-T4 | 前端：TS 时间轴/场景求值与 IR 模型纯函数（与后端共享向量 Node 测试）、场景草稿/时间轴草稿/模板/表情映射草稿纯函数与 Node 测试；`api/types.ts`、`client.ts`；`SceneAssemblyPage.tsx` 与 `MotionExpressionPage.tsx`（含统一 `MotionEditorHandle`）；`App.tsx` 导航开放与生命周期清栈/快捷键分发/未保存关闭守卫；`stage2Nav.test.ts` 更新与新增测试 | 新增 Node 测试全过 + `tsc` + `vite build` + 五步门禁全过 | 本地 commit `3-T4` |
| 3-T5 | 统一全量验收：pytest 全量、11 个 1A 测试零字节改动核对、真实 Chrome 单端口 8000 CDP E2E、v1/v2/v3 升级与备份/恢复/另存全链路、性能基准脚本与原始 JSON；模块文档与三态报告 `docs/stage-reports/3.md` | A–K 逐项三态核对，E2E 未捕获异常 0，基准自清理 | 本地 commit `3-T5` |

---

## 5. 量化验收标准（A–K，锁定后执行）

- **A. 兼容与门禁基线**
  1. 最终统一五步门禁退出码为 0，所有原有 1A/1B/2 pytest 与 Node 测试全过（除下述明确列出的迁移目标版本与故障文件编号适配，以及 `stage2Nav.test.ts` 功能开放状态断言更新外，不修改不削弱任何旧测试安全断言）。
  2. `backend/tests/` 在 `6a4e998` 时点的 11 个 1A 测试文件相对该提交 `git diff` 为空（0 字节改动）；`git remote -v` 为空，本地 `main` 分支，不 push、不打 tag。
  3. 允许的最小测试适配白名单（仅改版本号/临时故障注入文件名或对应开放状态布尔值，保留全部回滚、完整性、冲突与零残留断言）：
     - `backend/tests/test_stage1b_static_and_legacy_migration.py`：`0004_fault_injection.sql` 临时注入文件名改为 `0005_fault_injection.sql` 及该测试内对应的期望迁移版本数字适配（使用 `LATEST_PROJECT_DB_VERSION` 或升级前版本常量，安全断言不变）。
     - `backend/tests/test_stage2_t1_core.py`：临时目录内 `0004_bad.sql` 故障文件改为 `0005_bad.sql`、非原子逐文件部分提交后的版本期望由 `3` 改为 `4`；`LATEST_PROJECT_DB_VERSION == 3`、`opened.db_schema_version == 3`、`current_db_version(...) == 3` 的版本期望改为 `4`（或 `LATEST_PROJECT_DB_VERSION`）。
     - `backend/tests/test_stage2_characters.py`：升级测试 `ob["db_schema_version"] == 3` 改为 `== LATEST_PROJECT_DB_VERSION`（业务 `project.revision == 3` 等非迁移断言不动）。
     - 若 `backend/tests/test_stage1b_migration.py` 内还存在 `apply_migrations` 目标版本字面量 `2` 或 `3` 的断言，仅改为 `LATEST_PROJECT_DB_VERSION`。
     - 前端 `frontend/src/modules/library` 或 `workspace` 对应 `stage2Nav.test.ts`：仅将 `scenes` 与 `motions` 的 `implemented` / `stageLabel` 断言更新为真实页已开放，并保留/新增 `video` 仍为「未实现 · 计划阶段 5」的断言；`workspaceModel.test.ts` 与 `LEFT_NAV_ITEMS` 零改动。
- **B. 迁移与升级安全（DB v4 / 业务 schema_version=1）**
  1. 新建项目 `schema_migrations` 版本为 4、`project_meta.schema_version == 1`；`0004_scenes_motion.sql` 建立 `scenes`、`scene_nodes`、`scene_timelines`、`character_expression_maps`、`action_presets` 五张新表并扩展 `asset_references` CHECK（含 `'scene_prop'` 与 `'prop_image'`），`PRAGMA foreign_key_check` 无行、`integrity_check='ok'`。
  2. 真实 v1、v2、v3 旧项目未确认迁移时只读预检 `requires_migration=True` 且版本不变、不写业务数据；确认后生成 `pre_migrate` 在线保护备份（`integrity_check='ok'`、版本等于升级前版本）并原子升至 v4，原项目名、`revision`、媒体设置、字体记录、角色与部件记录全部保持不变。
  3. v3 升级到 v4 时 `asset_references` 重建不丢行、不改任何既有行的 `source_type/source_id/target_asset_id/target_asset_revision/ref_role`（测试预置 `project_font`、`character_component` 多行引用，迁移前后逐行集合相等）；扩展后的 CHECK 接受合法 `'scene_prop'/'prop_image'` 行并拒绝非法 `source_type`/`ref_role` 字符串。
  4. 注入迁移故障（在 `0004` 表重建后或 `0005` 注入语句抛错）：`atomic_batch=True` 时整批回滚，库版本停留在升级前（如 v3），`scenes` 等新表不存在，`asset_references` 旧表结构与全部旧行完好；`atomic_batch=False` 保持单文件独立事务语义；注入失败后项目后续可正常执行迁移打开。
- **C. 场景模型、父子变换与显示尺寸**
  1. `SceneDefinition` 默认尺寸继承项目 `width/height`（非 1920/1080 项目如 `1280×720` 也验证默认取项目尺寸），可显式改其他正偶数；奇数宽/高、非正尺寸被 Schema/服务拒绝。`node_kind` 与 `character_id/asset_id/asset_revision/base_expression` 跨字段约束严格生效（`character_instance` 带图片字段或图片节点带 `character_id` 返回 422 且不写库）。
  2. 图片节点引用的 `(asset_id, asset_revision)` 必须在 `asset_revisions` 存在，角色实例的 `character_id` 必须在 `characters` 存在（不同 LOD 的 `character_id` 可作为不同实例或同一 LOD 多实例放置，各自独立 `node_id` 与变换）；DB 层复合外键保证指向真实版本与角色。
  3. 节点父子循环（自环、A→B→A、多级环）、缺失父节点、重复 `node_id` 被树校验拒绝且不产生半提交；跨场景父节点无法通过复合外键或显式校验写入；绘制顺序严格为父先子后、同级 `(layer_order, node_id)` 升序。
  4. 修改显示宽度/高度只换算 `scale_x/scale_y`（负 `scale_x` 镜像时新 `scale_x` 保持负号，`lock_aspect_ratio=True` 时按比例联动 `scale_y` 且保留符号，`False` 时 `scale_y` 不变），`base_width/base_height` 在保存前后完全不变；父节点旋转/缩放与非中心锚点组合下世界矩阵与 1A 变换内核误差 `<1e-6`；场景 IR 编译函数不修改传入 `scene` 对象。
- **D. 场景素材不可变版本与引用保护**
  1. 背景图或道具节点钉住 `asset_revision=1`；素材替换产生 `asset_revision=2` 后，未保存的场景草稿和已保存场景数据库仍绑定 `1`，`asset_references` 对应行仍指 `(asset_id, 1)`，`/content?asset_revision=1` 返回 200 且字节 SHA-256 等于旧图、ETag 匹配，带 `If-None-Match` 返回 304。
  2. 显式「升级到最新素材版本」并保存场景后，节点 `asset_revision` 与 `asset_references` 目标版本才变为 2；场景保存不会改变角色部件的绑定版本。
  3. 被场景背景/道具引用的素材删除登记返回 `409 ASSET_IN_USE`，引用查询（`/references`）返回的 `label` 包含对应场景名称与节点名称（且区分 `background_image` / `prop_image`）；解除引用或删除场景后若无其他引用可移除登记，且磁盘图片文件不被物理删除。
  4. 场景引用图片被移走或篡改后，素材完整性接口与报告明确报出该 `asset_id` 与 `missing_file`/哈希异常类型。
- **E. 场景快照、事务一致性、乐观锁/幂等与打开对账**
  1. 场景保存协议：首次保存 `base_revision=0` 创建 `revision=1`；带正确 `base_revision` 保存成功 `revision+1`，同时导出 `scenes/<scene_id>.json`（`_snapshot.object_type='scene'`，`revision` 与 `content_sha256` 与 DB 和 `json_snapshots` 三者一致，`status='synced'`）；角色、项目 `revision` 均不变。
  2. 过期 `base_revision` 返回 `409 REVISION_CONFLICT` 且 `details.current_revision` 为当前值；相同 `command_id` 与相同内容重放返回 `idempotent_replay=True` 且 `revision` 不变、不重复写账本，相同 `command_id` 不同内容返回 `COMMAND_CONFLICT`；`command_id` 若被不同 `scene_id` 复用（指纹含 `scene_id`）返回冲突而不串写另一场景。
  3. 模拟磁盘写失败：返回 HTTP 200 `committed=true, snapshot_synced=false`、警告码含 `SNAPSHOT_EXPORT_FAILED`、`json_snapshots.status='export_failed'`，DB 已提交 revision 保留；`snapshot-retry` 恢复 `synced` 且 `revision` 不增。
  4. 关闭项目后人为篡改或删除某 `scenes/<scene_id>.json`，重新打开项目自动从 SQLite 重建正确 revision 与节点数据的 JSON，并在打开结果 `warnings` 给出修复提示（DB 数据不回退）。
  5. 删除场景后：DB 中场景、节点、`scene_timelines`、`json_snapshots`（`scene` 和 `scene_timeline`）与该场景背景/道具的 `asset_references` 全部清除；磁盘对应 `.json` 与 `.timeline.json` 移入 `backups/orphan_quarantine/` 且内容仍可读取（未物理销毁）。
  6. 删除被场景角色实例引用的角色返回 `409 CHARACTER_IN_USE` 且响应 `details` 含引用场景 ID/名称列表，角色本身、部件、表情映射与 JSON 快照保持不变。
- **F. 角色表情映射（8 预设覆盖与引用同步）**
  1. 8 种预设字面量之外的表情名（如 `"sadness"`）被 Schema 拒绝（422）；`ExpressionPartOverride` 校验：`asset_id` 与 `asset_revision` 不成对提供、指向不存在素材版本、覆盖 `component_id` 不属于该角色、同一表情内重复覆盖同一部件、完全空覆盖（无换图且所有 override_* 均为 None）、`override_opacity` 越界，全部返回明确错误且零写库、不消耗 `command_id`。
  2. 保存表情映射首次 `base_revision=0` → `revision=1`，修改后 `base_revision=1` → `revision=2`，角色 `revision` 不变；`base_revision` 过期返回 409 `REVISION_CONFLICT`；相同 `command_id` 幂等重放不增映射 revision。
  3. 纯函数 `apply_expression_overrides` 只替换指定部件的指定字段与图片版本，其余部件及未覆盖字段与原角色部件完全一致，原角色部件列表不被修改（深比较相等）；换图版本 (`asset_id, asset_revision`) 同步到 `asset_references` 且 `source_type='expression_part'`。
  4. 同一部件同时有默认部件图（`character_component`）和多个表情覆盖图（`expression_part`）引用时，修改表情映射去掉其中某张图只清理不再被该角色任何表情引用的对应 `expression_part` 行（精确去重后计算），绝不删除 `character_component` 行或其他表情仍引用的行；引用查询 `label` 明确标出「表情映射」与角色/部件名。
  5. 备份 → 修改表情映射 → 恢复备份后表情映射精确回到备份态；另存为副本与删除角色后对应 `character_expression_maps` 行分别完整保留或同步删除，删除角色后对应 `expression_part` 引用不残留。
- **G. 时间轴事件类型、目标匹配与重叠冲突**
  1. 提交 `lip_sync` 事件或 `anchor_mode='audio_relative'` 事件到场景时间轴或动作模板保存接口，返回明确业务错误（4xx，`TIMELINE_EVENT_KIND_UNSUPPORTED` 或对应校验错误码），零行写入、不增 revision。
  2. 目标校验：`motion` 目标为不存在 `node_id`、`expression` 目标为 `prop_image`/`background_image` 节点或不存在节点、`camera` 目标不等于 `'scene_camera'`，均拒绝保存并返回对应明确错误码；合法三类目标保存成功。
  3. `TimeSpan` 同时支持 `microsecond` 与 `frame` 模式混合存储（同一 `events` 列表中两种 mode 事件并存合法）；重叠检测按项目 `fps_num/fps_den` 精确分数判定，验证 29.97fps（`30000/1001`）下帧事件与微秒事件首尾相接不误报重叠（如帧结束精确分数与微秒起点差 1 微秒以上/边界用例按半开区间精确断言）。
  4. 同一 `(target_instance_id, channel)` 两条时间重叠且 `allow_overlap=False` 的事件保存时间轴返回 `409 TIMELINE_OVERLAP_CONFLICT`，`details` 含冲突事件对 ID，`scene_timelines` 表无新行或保持旧 revision 不变；不同 channel（如同目标 `position` 与 `rotation`）或不同目标的重叠不报错；双方 `allow_overlap=True` 保存成功且响应 `warnings` 含 `TIMELINE_OVERLAP_WARNING`。
  5. 场景某节点被时间轴事件引用时，普通保存删除该节点返回 `409 SCENE_NODE_REFERENCED_BY_TIMELINE` 且 `details` 列出引用事件 ID；前端确认后传 `remove_orphan_timeline_events=True` 保存，在同一事务内删除这些事件并将场景 `revision+1`、时间轴 `revision+1`（若时间轴存在），磁盘场景 JSON 与时间轴 JSON 均与各自 DB revision 同步，响应 warnings 说明已清理事件数。未显式开启标志时场景数据不变。
- **H. 求值、场景 IR 与动作模板确定性**
  1. 纯函数 `evaluate_timeline_at` 与 `compile_scene_ir` 相同输入两次输出规范化 JSON 字节 SHA-256 完全一致，且不修改传入的场景/部件/事件/映射对象；`camera_shake` 相同 `seed` 输出完全一致、不同 `seed` 输出不同。
  2. motion 求值精确符合规则：区间前保持静态/前序终值状态、区间起点值取「该事件 start 时刻已结束事件终值覆盖后的状态」、`t` 中点在线性缓动下取起点与目标的中值、区间结束后保持目标终值（状态延续）；三种缓动（`linear`、`ease_in_out`、`ease_out`）在 `u=0` 和 `u=1` 精确等于起终点值，中点值分别满足对应多项式公式；部分 `target_*`（如只给 `target_rotation`）不影响 `x/y/scale` 字段；多事件允许重叠时按 `(priority 降序, start 降序, id 升序)` 确定性裁决。
  3. expression 在事件 `[start, end)` 内生效（命中时输出对应预设表情），非命中区间回退实例 `base_expression`；多表情区间允许重叠时按同一确定性优先级裁决；表情覆盖后部件图片 `asset_revision` 与变换被正确替换并体现在输出 IR 的 `RenderNode.asset_ref` 与 `world_matrix` 上。
  4. 场景 IR 输出满足：首个节点为 `kind='background'` 的底色节点；背景/道具节点分别输出 `kind='background'`/`kind='image'` 且 `asset_ref` 指向钉住的版本；角色实例输出全部可见/不可见部件节点（ID 为 `<node_id>:<component_id>` 格式避免多实例间 ID 冲突），`world_matrix` 等于相机矩阵 × 场景父链矩阵 × 实例局部矩阵 × 角色内偏移矩阵 × 部件世界矩阵（误差 `<1e-6`），`opacity` 为链上系数乘积，不可见父链下 `visible=False`；场景节点层序顺序确定。
  5. 前后端共享向量 `contracts/vectors/timeline_eval_vectors.json`（≥8 个向量）在 Python pytest 与前端 Node `node --test` 双端通过：motion 三缓动中点与端点、跨通道并行与部分字段继承、状态延续、表情区间切换/回退/优先级、相机 pan/zoom/shake（含固定 seed 精确期望偏移）、时间区间精确包含边界（含 frame 与 microsecond 混排非整微秒边界）、场景父子变换与相机矩阵合成、实例与部件 opacity/visible 继承与表情换图版本断言（数值容差 `<1e-6`）。
  6. 内置动作模板 ≥6 个且全部通过 `ActionPresetEvent` Schema 与时长区间 ⊆ `[0, duration_us]` 校验（可铺入直接通过时间轴保存校验）；自定义动作模板新建/更新/删除走通，`duration_us` 小于内部任一事件终点时被拒绝，`base_revision` 过期返回 409；`instantiate_action_preset` 生成的新事件 ID 全部唯一且与模板/其他铺入实例不同，`camera` 事件 `target_instance_id='scene_camera'`，`motion`/`expression` 绑定传入的目标节点，铺入只返回新列表不修改草稿或模板；「片段另存为模板」将最早起点归零、事件时长不变且 `duration_us` 覆盖最晚事件终点。
- **I. 备份、恢复、另存为与跨版本生命周期**
  1. 含场景（背景/道具/多 LOD 角色实例）、时间轴事件（microsecond+frame 混合）、表情映射与自定义动作模板的项目：手动备份 → 修改场景、删除节点（带确认清理事件）、覆盖时间轴与表情映射 → 确认恢复后，五张新表数据与 `asset_references` 精确回到备份时刻状态，`project.json`、`characters/*.json`、`scenes/*.json`、`scenes/*.timeline.json` 全部与恢复后 DB 一致；备份后新建而备份中不存在的场景/时间轴对应软件 JSON 在恢复后被隔离移走，不在 `scenes/` 残留造成误读；恢复前生成 `pre_restore` 保护备份。
  2. 从 v3 备份（不含 0004 表）恢复到已升级 v4 的项目后，`restore_backup` 自动将库原子迁移到 v4（新建空五表、保留恢复出的角色与资产），打开/查询正常，项目不损坏。
  3. 另存为新目录后：新 `project_id` 且 `origin_project_id` 等于原项目，`characters/` 与 `scenes/` 下所有本软件快照 JSON 的 revision 与内容均由副本 DB 重新导出且与 DB 一致（无残留旧 revision JSON）；`action_presets`、`character_expression_maps`、`scene_timelines`、`scenes`、`scene_nodes` 行与 `asset_references` 完整保留；`assets/` 下全部不可变图片历史版本文件（v1 与 v2 等）逐一在盘且 SHA-256 一致；项目内数据库和 JSON 不依赖绝对路径引用素材。
- **J. 前端真实浏览器工作区、作用域撤销与实时预览**
  1. 真实 Chrome 访问单端口 8000（托管最新 `dist` 与 API，独立临时 `DVDS_HOME`）：左侧导航严格 6 项且顺序不变；「项目主页 / 角色资产 / 场景资产 / 动作与表情 / 素材库」5 项均能打开真实功能页（无「未实现」字样），「视频制作」显示「未实现 · 计划阶段 5」且无死功能按钮；全程未捕获异常数 = 0、console.error 数 = 0。
  2. 浏览器内完整链路实测：
     - 建项目（DB v4）→ 素材库上传部件图（身体、头/眼或嘴两套图）与场景背景图 → 角色页组装部件角色并手动保存。
     - 动作与表情「角色表情映射」：为该角色 `happy` 与 `sad` 分别配置部件覆盖（如换部件素材版本或旋转/位移覆盖）并保存，切换表情预览画布视觉状态确实变化；保存后角色 `revision` 不变。
     - 场景资产：新建场景（默认尺寸等于项目尺寸）、添加背景图、放置该角色实例（含父子或调整位置/旋转/缩放/显示宽保持 base 不变）与道具图；在画布真实鼠标拖动节点只改本地草稿（未保存标签出现、DB `revision` 不变）；`Ctrl+Z`/`Ctrl+Y` 正确；切到角色页改草稿撤销不串栈、返回场景撤销栈仍可用；手动保存场景 `revision+1` 且 `scenes/<id>.json` 落盘，项目与角色 `revision` 不变。
     - 素材升级：替换场景背景或道具所用图片为新颜色图 → 场景仍显示绑定旧版本并出现新版本提示 → 点击显式升级并保存后绑定变为 v2 且 `asset_references` 同步。
     - 动作与表情「场景时间轴」：添加 motion（位置/旋转变化）事件、expression（如 happy 区间）事件与 camera_zoom 事件；从模板库铺入动作模板生成新事件；制造同通道同目标硬重叠点击保存被明确拒绝（弹窗/错误提示可见且 DB 时间轴 revision 不变），调整事件时间消除重叠后手动保存成功（`revision` 递增、JSON 落盘）；修改时间轴保存不影响场景 `revision`。
     - 实时预览：播放/暂停按钮状态正确；把时间游标拖到 motion 区间中点与 expression 区间内，画布对应角色的位置或变换与表情图像/参数确实按求值结果变化；拖回 0 时刻恢复静态表现；逐帧 `+1帧` 按钮按帧步长精确推进游标；预览后检查草稿中静态位置/属性未被修改（草稿未因播放新增 dirty，或原草稿 dirty 状态保持不变）。
     - 角色删除保护：尝试删除被该场景引用的角色，界面给出明确被引用不可删除提示（含 `CHARACTER_IN_USE` 或场景名），角色仍在列表中。
     - 节点删除确认：在场景页删除被时间轴引用的角色实例节点 → 弹出关联事件确认提示 → 确认后保存成功，场景 revision+1 且时间轴对应事件被清理、时间轴 JSON 同步。
     - 备份恢复：手动备份 → 修改场景节点位置和删除时间轴事件（或保存新场景修改）→ 在浏览器执行恢复备份 → 场景与时间轴精确回到备份态、`revision` 回到备份值，恢复后按 `Ctrl+Z` 不改变场景数据（历史栈全清）、页面显示已保存。
     - 损坏修复：正常关闭项目后，在文件系统篡改 `scenes/<scene_id>.json`（写成乱码 JSON）并损坏 `scenes/<scene_id>.timeline.json` → 重新打开项目后两者自动从 SQLite 重建正确数据，界面出现快照修复/警告提示。
     - 另存为：浏览器菜单「文件 → 另存为…」保存到全新目录 → 关闭原项目并打开副本 → 副本有新 `project_id`，场景、角色实例、时间轴事件、表情映射、自定义动作模板全部完整，图片文件齐全且角色/场景 JSON 与 DB 一致。
  3. 作用域隔离由 Node 测试 + E2E 双重覆盖：四个新作用域 key 前缀各自独立，与 `project_settings:<project_id>` 和 `character_assembly:<character_id>` 互不串栈；关闭项目/恢复备份/另存切换后所有栈清空。
- **K. 性能与泛用性（只记实测，不设脆弱耗时断言）**
  1. 提供可复现脚本 `backend/scripts/benchmark_stage3.py`（独立临时 `DVDS_HOME` 与临时项目库，运行后自动清理临时根并在 JSON 记录 `cleanup.temp_root_removed: true`），落盘原始数据到 `docs/stage-reports/3-benchmark-raw.json`。
  2. 基准实测至少覆盖：100 条混合 mode 时间轴事件重叠检测（200 次迭代 mean/P50/P95）；50 个角色实例（每实例 10 部件共 500 部件）+ 200 条时间轴事件下 `compile_scene_ir` 编译耗时（50 次迭代 mean/P50/P95 与输出节点数）；单次表情覆盖合并 `apply_expression_overrides` 耗时（10,000 次吞吐量）；20 条动作事件 `instantiate_action_preset` 铺入耗时（10,000 次吞吐量）。若完整服务层调用与纯函数层耗时差异明显，同阶段 2 一样同时给出分层数值并如实分析原因。
  3. 预览图片继续支持 ETag/304（后端测试与 E2E 复核），前端预览 Blob LRU 缓存不超预算由既有/新增 Node 测试验证。本机 GT 730 不做任何 NVENC/独显加速虚报，外部模型/TTS 适配器保持 `enabled=False`。

---

## 6. 重大问题暂停与非关键问题分级

- 遇到影响数据安全、核心架构正确性、技术可行性或既定功能目标、且在现有架构与技术栈内无法解决的问题，立即暂停并向用户说明，不擅自变更架构或技术栈。
- 一般性非关键问题（如打包 chunk 体积提示、非核心 UI 文案易读性、局部性能优化点、配置并存折中等）记入 `docs/tech-debt.md` 继续推进，不因此中断开发、不降低本方案 A–K 验收门槛。
