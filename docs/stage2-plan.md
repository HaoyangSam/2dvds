# 阶段 2 实施与验收方案（角色资产、角色装配与素材库基础）

> 制定依据：用户指令「直接进入阶段2，验收标准你来定」、`C:\Users\admin\Desktop\路线设计.txt`（定稿批准版）与 `补充基础规则.txt`。
> 纪律：本文件在写任何阶段 2 代码之前先行本地提交锁定验收门槛；开发中不静默降低标准。交付报告 `docs/stage-reports/2.md` 按「已实测通过 / 已实现未实测 / 未做」三态逐项附证据。
> 顺序：严格按 **2-T1 → 2-T2 → 2-T3 → 2-T4 → 2-T5** 顺序开发，每个小阶段跑通统一五步门禁（Schema 导出同步核对 → pytest → 前端 `tsc --noEmit` → Node `test:core` → `vite build`）且全过才进入下一小阶段，并在本地 Git 提交（无远程、不 push、不打 tag）。

---

## 1. 范围界定（严格排除后续阶段功能）

### 1.1 阶段 2 做什么
1. **素材库（左侧导航「素材库」，原标阶段 2）**
   - 基于 1B 已建的 `assets` / `asset_revisions` / `asset_references` 三表与文件账本 `file_operation_journal` 实现统一素材管理。
   - 浏览器 `<input type="file">` / AntD Upload `multipart/form-data` 上传导入光栅图片（`.png` / `.jpg` / `.jpeg` / `.webp`），后端用 Pillow 真实解码与 `verify()` 校验、读取像素宽高，拒绝伪造头/截断损坏文件；单文件大小上限默认 50MB（可配置，范围 1~200MB）。
   - 文件流式 SHA-256 哈希与按 SHA-256 去重（同类型同哈希直接复用已有资产返回 `deduplicated=true`，不重复写文件与行）；清洗文件名（仅取 basename、去控制字符与 Windows 保留名）、拒绝绝对路径注入。
   - 不可变素材版本：对已有素材「替换文件内容」只新增 `asset_revisions` 行（`asset_revision+1`，独立磁盘文件 `<asset_id>_v<revision>.<ext>`）并更新 `assets.current_revision`；**既有角色部件引用固定指向其绑定的 `asset_revision`，绝不因素材升级被悄悄改写**（满足 `补充基础规则` 六.7）。支持在角色装配中显式「升级到最新素材版本」（更新部件绑定的 `asset_revision`）。
   - 分页列表（`limit` 默认 50、上限 200）、按 `asset_type` 筛选、按名称/标签 SQL `LIKE` 转义搜索（参数绑定，不拼 SQL 注入）、标签编辑（去重、上限 50）、`contains_text` 标记（人工标记素材是否含文字，供后续文字规范检查；不实现 OCR）。
   - 引用关系查询（展示引用方 `source_type`、`source_id`、对应角色/部件名称标签、`target_asset_revision`、`ref_role`）；被引用素材禁止移除登记，返回 `409 ASSET_IN_USE` 并附引用清单；无引用素材移除登记时只删数据库元数据记录，**不物理删除用户文件**（剩余未引用文件可由 1A 孤儿文件扫描/隔离功能处理）。
   - 缺失与哈希异常检测：检查 `asset_revisions.relative_path` 文件是否存在、SHA-256 是否与记录一致，结果汇总为报告并在素材库界面给出明确告警（不静默跳过）；项目健康检查纳入缺失角色部件图片检查。
   - 预览二进制接口：`GET /api/v1/assets/{asset_id}/content?asset_revision=N`，支持指定不可变版本读取、ETag（内容 SHA-256）与 `304 Not Modified`，路径经 `resolve_within_root` 沙箱校验且拒绝 symlink/junction 逃逸；仅允许读取 `asset_revisions` 已登记的相对路径。
   - 前端素材预览采用以内容哈希为键的有界 LRU 图片缓存（默认预算 128MB，超预算淘汰最久未用项），并显示分页、标签、`contains_text` 编辑、历史版本列表与替换上传入口。
   - 字体类素材（`asset_type='font'`）在统一素材库列表中可见可查引用；字体导入/移除仍只在「项目主页 → 字体管理」按 1B 许可门禁执行，素材库不为字体绕过许可门禁。

2. **角色资产与角色装配（左侧导航「角色资产」，原标阶段 2）**
   - **定义与实例分离**：本阶段交付的是可复用的**角色资产定义（`CharacterDefinition` 聚合）**及其不可变部件装配；角色放入某场景后的实例化属于阶段 3，不在本阶段实现。
   - **LOD 共享身份**：同一角色身份由 `family_id` 标识；不同精细度版本是同一 `family_id` 下具有不同 `lod_label`（`UNIQUE(family_id, lod_label)`）的独立角色记录，各自拥有独立 `character_id`、组件结构、绑定素材和独立 `revision`（满足 `补充基础规则` 六.6）。支持「从已有版本派生 LOD 变体」复制部件结构但生成全新 `component_id` 与独立 `revision=1`。
   - **部件强类型模型**：每个部件（组件）包含：`component_id`（`cmp_<32hex>`）、`part_type`（受控小写 slug，如 `body`/`head`/`hair_front`/`eye_left`/`mouth`/`outfit` 等，允许自定义合法 slug）、`name`、`parent_component_id`（同角色内父部件，复合外键约束）、固定版本的图片资源引用（`asset_id` + `asset_revision`）、基础几何尺寸 `GeometrySize(base_width, base_height)`、变换 `Transform2D`（位置 `x/y`、缩放 `scale_x/scale_y`、角度 `rotation`、锚点 `anchor_x/anchor_y` ∈ [0,1]、`lock_aspect_ratio`）、图层 `LayerState`（`layer_order`/`visible`/`locked`）与 `opacity` ∈ [0,1]。
   - **坐标与尺寸规则**：完全复用 1A `core/transform.py` 与前端 `core/transform.ts`（左上角原点、+X 右 +Y 下、顺时针角度正、Konva offset 锚点公式）。显示宽高 `display_width = base_width*|scale_x|`、`display_height = base_height*|scale_y|` 为只读派生值；用户修改显示宽/高走 `scales_for_display_size` 换算为 `scale_x/scale_y`，保留镜像正负号，是否联动宽高比严格由 `lock_aspect_ratio` 决定，**永不修改 `base_width/base_height`**。部件变换纯内存计算，渲染不修改项目原始数据。
   - **层级、层序与循环防护**：父子循环、自引用、缺失父节点、重复 `component_id`、跨角色父节点引用一律拒绝（复用 `evaluate_hierarchy` / `validate_parent_assignment` + DB 复合外键）。渲染与预览层序规则唯一确定为：父先子后深度优先，同级按 `(layer_order, component_id)` 升序（即 1A `layered_depth_first_order` 规则）。
   - **SQLite 唯一事实源与角色 JSON 快照**：
     - 新表通过迁移 `project_migrations/0003_characters.sql` 建立；`schema_migrations.version` 从 2 升至 **3**；业务 `project_meta.schema_version` 保持 **1**（`project.json` 契约不变）。
     - 每个角色聚合的已提交状态导出到 `characters/<character_id>.json`，采用与 `project.json` 相同的 `_snapshot` 信封（`object_type='character'`, `object_id`, `schema_version`, `revision`, `content_sha256`）+ `data`（`CharacterDefinition`，含部件列表）。`json_snapshots` 表记录每个角色快照的 `revision`/`content_sha256`/`status`。
     - 保存协议与 1A 4.3 一致：事务外构造目标实体与 `content_sha256`（Schema 失败绝不进写事务）→ `BEGIN IMMEDIATE` → `command_id` 幂等检查（相同 `command_id` + 相同请求指纹重放首次结果不增 revision；相同 `command_id` 不同内容抛 `COMMAND_CONFLICT`）→ 核对角色聚合 `base_revision`（不一致返回 `409 REVISION_CONFLICT` 并附 `current_revision`）→ 校验部件树与引用的 `(asset_id, asset_revision)` 在 `asset_revisions` 中真实存在（不存在报 `ASSET_VERSION_NOT_FOUND`）→ 同事务更新角色与部件行、重建该角色部件的 `asset_references` 行（`source_type='character_component'`, `ref_role='component_image'`, 精确指向部件绑定的 `target_asset_revision`）、写 `json_snapshots(status='pending_export')`、写 `operation_journal` → 提交后原子写 JSON 并置 `synced`。JSON 写失败不丢已提交 DB 数据：返回 HTTP 200 `committed=true, snapshot_synced=false` 与 `SNAPSHOT_EXPORT_FAILED` 警告，`json_snapshots.status='export_failed'`，提供角色快照重试接口；重新打开项目时从 SQLite 自动对账修复缺失/过期/损坏/状态非 `synced` 的角色 JSON（绝不拿 JSON 反向覆盖 DB）。
     - 关闭项目或切换项目后，已提交的部件图片文件在磁盘保留；被删除角色的软件自有 JSON 快照文件移入 `backups/orphan_quarantine/`（不物理销毁）。
   - **角色编辑会话与撤销重做**：
     - 撤销/重做严格按路线 5.4 作用域：`character_assembly:<character_id>` 每个角色作用域一个独立 `HistoryStack`（上限 100 步、500ms `merge_key` 合并窗口），与 `project_settings:<project_id>` 项目设置历史栈完全隔离、互不串扰；编辑与撤销/重做只改前端草稿，不发后端写请求、不递增 `revision`；撤销回与已提交状态一致时自动计算 `isDirty=false`。
     - 生命周期：关闭项目、切换/另存项目、从备份恢复后、载入项目恢复草稿后，一律清空全部历史栈（并重新从已提交状态初始化草稿）。手动保存成功后更新 `committedState` 并保留角色 undo 栈（与 5.4 一致）。
     - 未保存角色草稿采用「会话内存草稿 + 切换/关闭未保存三选守卫（保存并继续 / 放弃更改并继续 / 取消）」。**诚实边界**：进程被强杀导致的未保存角色内存草稿跨进程恢复不在阶段 2 范围（项目恢复表 `recovery_snapshots` 保持 1B 项目设置专用，避免保存项目时误清理角色草稿或互相覆盖），记入技术债清单并如实标注「未做」。
   - **角色预览渲染 IR**：提供纯函数 `compile_character_ir(definition, media, time_us=0, seed=0) -> RenderSceneSnapshot`（`RenderNode.kind='character_part'`，含 `local_matrix`/`world_matrix`/`asset_ref`/`layer_path`/`visible`/`opacity`），节点顺序与 1A `layered_depth_first_order` 完全一致，`layer_path` 记录从根到该节点的 `(layer_order, component_id)` 字典序路径或稳定整数序号，结果确定性（相同输入两次编译 JSON 字节哈希完全一致），不接触数据库、不修改传入数据。前端 Konva 画布消费同一份部件树和同一坐标规则显示图像。
   - **素材引用一致性**：角色保存时部件的 `(asset_id, asset_revision)` 与 `asset_references` 同步写入；删除部件/子树或删除角色时同事务清理对应 `asset_references` 行。外部直接改库不在支持范围内（DB 外键保证指向真实 `asset_revisions`）。

### 1.3 数据库迁移原子批事务（关闭技术债 TD-011）
- `apply_migrations(conn, migrations_dir=..., *, atomic_batch: bool = False)` 默认保持 1A 原行为（`atomic_batch=False` 单文件逐事务），1A 直接调用 `apply_migrations(conn)` 的测试语义不变。
- `ProjectService` 的项目新建与打开升级调用一律传 `atomic_batch=True`：一次 `open_project` 内所有待执行迁移 SQL 文件在**同一个外层 `BEGIN IMMEDIATE` 事务**中执行，任一迁移文件失败则整批回滚（例如 v1 项目从 1 直升 3 若 0003 失败，0002 建表也一并回滚，版本停留在 1），迁移前在线保护备份 `pre_migrate` 照常先生成。
- 角色聚合保存（`SaveCharacterRequest`）内的多表写入在单个事务内原子提交，不存在「主表已更新、部件表半更新」的中间态。

### 1.4 目录结构规则（清晰、浅层、不重复）
```
<项目根>/
├── project.sqlite3                 # SQLite 唯一事实源（1A 已用名，不改名；含运行期 -wal/-shm，绝不手删）
├── project.json                    # 项目设置聚合快照（1A 已有）
├── characters/                     # [阶段2] 角色定义 JSON 快照目录（由 DB 导出，<character_id>.json，不手工编辑）
├── assets/
│   ├── fonts/                      # [1B] 用户上传字体
│   └── images/                     # [阶段2] 素材库光栅图片二进制（首次导入图片时按需创建，不在建项目时预建；<asset_id>_v<asset_revision>.<ext>）
│   └── characters/parts/           # 2-T1 创建的对称预留目录（后续角色专用资源可放此）
├── scenes/                         # 预留阶段3（本阶段不写入场景数据）
├── cache/                          # 临时缓存（不复制进另存为，可删除）
└── backups/                        # 在线 SQLite 备份、迁移/恢复前保护备份与 orphan_quarantine 隔离目录
```
- 说明：1B 建项目时已创建空目录 `characters/parts/`（位于根下 `characters/parts`）与 `assets/fonts/`。为保持「二进制素材统一归 `assets/`、定义快照归 `characters/`」单一职责，阶段 2 部件图片统一落 `assets/characters/parts/`，角色 JSON 落 `characters/<character_id>.json`（不在 `characters/` 下混放 PNG 二进制，也不创建 `views/expressions/mouths/actions` 空壳深层目录——`views`/`expressions`/`mouths`/`actions` 属后续视图与动作表情阶段按需启用）。新建/打开项目确保 `characters/` 与 `assets/characters/parts/` 存在；不删除 1B 遗留空目录 `characters/parts/`。另存为复制 `assets/`（已含部件图片）并重新从 DB 导出 `characters/*.json`。

### 1.5 严格不做的范围（留待后续阶段）
- 阶段 3：场景资产、场景搭建、角色场景实例放置、动作模板、表情切换与表情事件动画时间轴。左侧「场景资产」「动作与表情」继续显示「未实现 · 计划阶段 3」。
- 阶段 4/视频制作阶段：文字排版引擎（Text Renderer 完整排版/描边/阴影/自动换行）、文字动画、字幕轨。左侧「视频制作」继续显示「未实现 · 计划阶段 5」。
- 音频导入与波形处理（`audio` 类型可查询 1B/外部登记数据但本阶段不提供音频上传 UI 与解码）、SVG 导入（防 XSS 外部引用面，本阶段仅光栅 PNG/JPEG/WebP，明确报错提示）、换装/口型专用编辑器（部件可自由增删与替换图片已覆盖底层装配，专用换装预设与口型状态机在后续阶段实现）。
- 外部模型/TTS/AI 适配器仍 `enabled=False` 默认关闭，不调外部 API、不下载权重；第 7 阶段视频编码与独显 NVENC 实测不在阶段 2 提前实现，不伪造 GPU 数据。

---

## 2. 小阶段拆分与门禁

| 小阶段 | 主要内容 | 专属验证 | 提交方式 |
| --- | --- | --- | --- |
| 2-T1 | 本方案文档先行提交；`0003_characters.sql`、`LATEST_PROJECT_DB_VERSION=3`、原子批迁移 `atomic_batch=True` 并用于 `ProjectService`；角色/素材管理 Schema 与 JSON Schema 导出；IR 编译纯函数；1B 版本断言与故障注入测试更新 | `run_tests.ps1` 五步全过；新增 `test_stage2_t1_core.py`（Schema 严格性、树校验、显示尺寸换算、IR 确定性与只读性、原子批回滚） | 本地 commit `2-T1`（文档先行单独 commit） |
| 2-T2 | Pillow 安装固定；素材库后端服务与路由（multipart 图片上传/去重、不可变新版本替换、分页/搜索/标签/contains_text、引用查询与移除保护、缺失/哈希检测、ETag 预览内容接口）；项目健康检查纳入素材缺失 | 新增 `test_stage2_assets.py` 全过 + `run_tests.ps1` 五步全过 | 本地 commit `2-T2` |
| 2-T3 | 角色后端服务与路由（CRUD、LOD 派生、乐观锁、幂等、不可变素材版本引用同步、JSON 快照状态机与重试、打开对账修复、IR 预览接口）；备份恢复/另存为携带角色快照与完整性迁移 | 新增 `test_stage2_characters.py` 全过 + `run_tests.ps1` 五步全过 | 本地 commit `2-T3` |
| 2-T4 | Konva 安装固定；TS 显示尺寸换算（共享测试向量）、`HistoryScopeManager`、不可变部件树纯函数 Node 测试；素材库页与角色装配编辑器 UI（Konva 画布 + 树 + 属性面板 + 版本升级 + 未保存守卫 + 409 弹窗 + 快照告警）；导航开放与快捷键作用域分发 | 新增 Node 测试 + `tsc --noEmit` + `vite build` + `run_tests.ps1` 五步全过 | 本地 commit `2-T4` |
| 2-T5 | 统一全量验收（pytest 全量、11 个 1A 测试文件相对 `6a4e998` 零字节改动核对、真实 Chrome 单端口 8000 E2E、v1/v2 项目迁移与崩溃/备份/另存实测、性能基准）；文档与三态验收报告 | 全部验收标准 A–J 三态核对，性能数据落盘 JSON | 本地 commit `2` |

---

## 3. 量化验收标准（A–J）

- **A. 兼容与门禁基线**：统一五步门禁退出码 0；`backend/tests/` 在 `6a4e998` 时点的 11 个 1A 测试文件相对该提交零字节改动（`git diff 6a4e998 -- <files>` 为空）；所有原有 1A/1B pytest 与 Node 测试通过（仅 1B 两个测试文件中关于目标 DB 版本 `2→3` 与故障注入文件编号 `0003→0004` 的适配性更新除外，且不削弱其安全断言）；`git remote -v` 为空。
- **B. 迁移与升级安全**：新建项目 `schema_migrations` 版本为 3，业务 `schema_version` 为 1；真实 1A（0001）项目与 1B（0002）项目未确认升级时返回明确迁移提示且不写库，确认后先生成 `pre_migrate` 在线保护备份（单文件、DELETE 模式、`integrity_check='ok'`、版本等于升级前版本），再原子升级至 3，原有项目名/媒体设置/revision/字体记录保持不变；注入多文件迁移第二个文件失败时整批回滚、库版本不变、`partial` 表不存在、服务后续仍可正常升级打开。
- **C. 素材导入与真实性**：PNG、JPEG、WebP 真实图片经浏览器 multipart 上传成功入库并写入正确 `width/height/mime_type/byte_size/sha256`，文件落在 `assets/images/`（2-T2 实施时将素材库通用图片目录定为与 `assets/fonts/` 对称的 `assets/images/`，避免通用道具/背景图片混入角色专用目录，所有落盘、哈希、安全断言强度不变）；扩展名伪装（如把 `.txt` 改名 `.png`）、截断图片、超大文件、路径穿越文件名均被明确拒绝且不残留 DB 行或 `pending` 账本；相同图片字节重复上传返回 `deduplicated=true` 且不新增 `assets` 行与文件数。
- **D. 素材不可变版本与引用保护**：对已被部件引用的素材执行「替换文件」产生 `asset_revision=2`，旧版本文件与 `asset_revisions` v1 行完整保留，部件绑定的 `asset_revision` 仍为 1、`asset_references` 仍指向 `(asset_id, 1)`，按 `asset_revision=1` 读取的预览内容哈希等于旧图；执行部件「升级到最新素材版本」并保存后，部件 `asset_revision` 与 `asset_references` 才变为 2。被引用素材移除登记返回 `409 ASSET_IN_USE` 且引用清单包含对应角色与部件；无引用素材可移除登记且磁盘原文件不被物理删除。手工移走图片文件或篡改内容后，缺失/哈希异常检测明确报出对应资产 ID 与异常类型。
- **E. 角色模型、父子变换与显示尺寸**：支持非中心锚点、父子嵌套旋转缩放、负 `scale_x` 镜像；世界矩阵与 1A 变换内核一致；修改显示宽度只改 `scale_x`（保留镜像正负号），`base_width` 不变；`lock_aspect_ratio=true` 时 `scale_y` 按比例联动且符号保留，`false` 时 `scale_y` 不变（前后端共享向量测试误差 `<1e-6`）。自环、A→B→A 循环、缺失父级、跨角色父级、重复部件 ID、引用不存在的 `(asset_id, asset_revision)` 均明确报错且不落库。
- **F. 角色乐观锁、幂等与事务一致性**：同角色 `base_revision` 过期保存返回 `409 REVISION_CONFLICT` 且 `details.current_revision` 为最新值；相同 `command_id` 相同内容重放不递增 revision，不同内容抛 `COMMAND_CONFLICT`；角色保存不修改项目 `project_meta.revision`（两聚合独立版本号），项目保存也不修改角色 `revision`。保存成功后角色表、部件表、`asset_references` 与 `characters/<id>.json` 三者一致。
- **G. 角色 JSON 快照与打开对账**：`characters/<id>.json` 带正确 `_snapshot` 信封且 `json_snapshots` 记录为 `synced`；模拟磁盘写失败时返回 `committed=true, snapshot_synced=false`、`export_failed` 状态和 `SNAPSHOT_EXPORT_FAILED` 警告，重试接口恢复 `synced` 且不增 revision；关闭后人为篡改/删除某角色 JSON 文件再打开项目，自动从 SQLite 重建正确 JSON 并产生提示警告（不回退 DB 数据）；删除角色后对应 `json_snapshots` 行清除、软件生成的 JSON 移入隔离目录。
- **H. LOD 共享身份**：同一 `family_id` 下可建立多个 `lod_label` 不同的角色（如 `lod0`、`lod1`），派生变体拥有不同 `character_id`、独立部件与 `revision=1`；同 `(family_id, lod_label)` 重复创建被拒绝。
- **I. 备份、恢复、另存与关闭重开**：含多个角色（含 LOD 变体）与不可变素材版本的项目，手动备份 → 修改角色/删除部件 → 确认恢复备份后，数据库角色/部件/引用精确回到备份状态，对应角色 JSON 与 `project.json` 同步为恢复后的内容，恢复前有 `pre_restore` 保护备份；另存为到新目录后新库有全新 `project_id`、`origin_project_id` 正确、角色与部件完整、部件图片文件全部复制可读、角色 JSON 重新导出且一致；正常关闭后重开，角色、部件层级/锚点/变换/绑定素材版本全部一致。素材库与角色数据不依赖任何绝对路径（数据库与快照中只存项目相对路径和 ID）。
- **J. 前端真实浏览器工作区与作用域撤销**（单端口 8000 托管 `dist`，临时 `DVDS_HOME`）：左侧导航恰为 6 项，「项目主页 / 角色资产 / 素材库」可打开真实功能页，其余三项仍显示「未实现 · 计划阶段 3/5」且无死按钮。在 Chrome 中真实完成：上传两张不同颜色图片 → 创建角色并从素材添加身体/头部/眼睛部件 → 在画布拖动部件改变 `x/y`、修改旋转与 `scale_x` 镜像、修改锚点、开关 `lock_aspect_ratio` 并改显示宽度 → `Ctrl+Z`/`Ctrl+Y` 撤销重做正确；进入项目主页修改项目描述草稿后撤销只回退项目描述、角色历史栈不受影响，切回角色仍可撤销到部件移动前；手动保存角色 `revision+1` 且 JSON 落盘；素材库替换部件所用图片后角色仍显示绑定版本并提示存在新版本，点击升级并保存后绑定 `asset_revision` 更新；关闭项目重开数据完整；人为损坏一个角色 JSON 后重开自动修复；备份恢复与另存为在浏览器内成功且恢复后所有历史栈清空。浏览器控制台无未捕获异常。
- **K. 性能与泛用性（只记实测，不设脆弱耗时断言）**：提供可复现脚本 `backend/scripts/benchmark_stage2.py`（临时 `DVDS_HOME`，运行后自动清理），在 Windows 本机实测并落盘原始 JSON：1000 条素材记录 SQL 分页/搜索 P95 查询耗时、200 部件单角色 IR 编译 P95 耗时与平均耗时、显示尺寸换算吞吐量；前端素材预览 LRU 缓存有 Node 测试验证不超预算。本机 GT 730 不做任何 NVENC/独显加速虚报；预览图片接口支持 ETag/304 减少重复传输。

> 若开发中出现影响数据安全或核心正确性、且无法在不改变既定架构前提下解决的重大问题，按规则暂停向用户说明；一般性问题记入 `docs/tech-debt.md`，不中断开发、不降验收门槛。
