# 阶段 7 实施与统一验收方案（锁定版）

> 本文件为阶段 7 唯一执行与验收基准。锁定提交之后不再修改本文件任何字句（核验：`git diff <锁定提交> -- docs/stage7-plan.md` 为空）。

## 0. 基线、纪律与总原则

- **基线提交**：`ceeb9fa`（阶段 6 统一验收提交，`backend/app` 与 `frontend/src` 生产代码自阶段 6 验收通过起零改动）。仓库路径 `C:\Users\admin\Documents\2dvds`，本地分支 `main`。
- **Git 硬纪律**：仅本地 commit；不 push、不配置 remote、不打 tag、不 `reset --hard`、不合并其他分支。
- **子阶段顺序与门禁**：严格按 **7-T1 → 7-T2 → 7-T3 → 7-T4** 串行推进，绝不跳步或并行交叉进入下一阶段。每个子阶段必须完成编码与规定测试，并在该子阶段完整运行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_tests.ps1`（五步统一门禁：Schema 导出一致、pytest 全过、`tsc --noEmit` 零错、Node `test:core` 全过、Vite `npm run build` 成功），全部通过后方可本地 commit 并进入下一子阶段。7-T4 还需在三态报告落盘后做一次最终 commit，并在最终 HEAD 再次完整运行 `run_tests.ps1`，确保 `git status --short` 为空。
- **范围纪律**：只实现本方案锁定的阶段 7 功能。不提前做关键帧贝塞尔曲线编辑器、GSAP 驱动渲染、外部真实模型联网推理、真实 TTS/强制对齐、HEVC/AV1 编码、复杂转场特效库或云分发；不扩大技术栈，不下载安装任何新 Python/npm 依赖或 FFmpeg 二进制包。
- **三态标签**：验收报告「结论」列严格只用 `已实测通过`、`已实现未实测`、`未做`，绝不用软件回退或 Mock 结果冒充硬件编码实测。
- **技术债**：非关键问题记入 `docs/tech-debt.md`，阶段 7 新条目从 **TD-041** 起连续编号，不因非关键问题中断开发。仅当遇到影响数据安全、核心架构正确性或既定功能目标的重大阻塞时才停下向用户说明。

## 1. 已实测核实的本机环境事实与 FFmpeg 引用策略

### 1.1 FFmpeg 实测结论（开工前只读探测已完成）

- 系统 `PATH` 中无 `ffmpeg` / `ffprobe`；Trae CN 自带 `ffmpeg.exe` 为 `--disable-everything` 精简编译，不可用。
- 本机另一个 Python 虚拟环境已装有 `imageio-ffmpeg` 包自带的完整 FFmpeg：
  `C:\Users\admin\Documents\transcribe\.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe`
  - 版本：`ffmpeg version 9.0.2-essentials_build-www.gyan.dev`（GPLv3 构建，仅本机进程调用、不复制不分发）。
  - 编译配置实测包含：`--enable-libx264`、`--enable-libx265`、`--enable-libmp3lame`、`--enable-libass`、`--enable-libfreetype`、`--enable-libfontconfig`、`--enable-amf`、`--enable-nvenc`（NVENC 在列表但硬件能力另需试编码自检）、`--enable-libvpl`（QSV）；编码器实测有 `libx264`、`h264_nvenc`、`h264_qsv`、`h264_amf`、原生 `aac`；滤镜含 `subtitles` 与 `ass`。
  - 已实测 `libx264` 1 帧编码成功，`libx264 + aac` 生成 320×240 1s MP4 并用 `ffmpeg -v error -i <file> -f null -` 完整解码校验，退出码均为 **0**。
  - 该目录内**不含 `ffprobe.exe`**（另一目录 `C:\Users\admin\.qwenworkcn\...` 虽有 `ffprobe.exe`，但 FFmpeg 本身无 `libx264`）。

### 1.2 引用与跨机可移植规则（锁定）

1. **只按路径引用，绝不复制、打包或分发第三方 `ffmpeg.exe` 进仓库**。生产代码中**绝不硬编码上述本机绝对路径**；该路径仅由测试/验收脚本在本机自动探测后通过配置接口写入临时或真实机器配置的显式参数传入。
2. **FFmpeg 机器级配置存储**：复用 `app.db` 的 `app_settings` KV 表（键 `machine_ffmpeg_config`），新增独立读写方法与 Schema `FfmpegMachineConfig`（`ffmpeg_path: str | None = None`）。**`app.db` 迁移 SQL 零改动，版本保持 `LATEST_APP_DB_VERSION = 2`**；不修改 `HardwareAccelerationSettings` 字段（其 Schema 零改动）。
3. **路径解析优先级**：接口显式传入的已校验路径 > `app.db` 中用户已保存的 `ffmpeg_path` > 环境变量 `DVDS_FFMPEG_PATH` > `PATH` 中的 `ffmpeg`（`shutil.which`）。候选查找接口只列出存在且为文件的候选（含 `DVDS_FFMPEG_PATH`、`PATH`、用户指定目录下的 `ffmpeg.exe`），由用户在界面确认保存后才生效。
4. **不强制依赖 `ffprobe`**：导出产物真实性核验采用双保险（纯 Python 实现，零外部下载）：
   - 调用同一已配置 `ffmpeg.exe -v error -i <输出.mp4> -f null -` 做**真实全片解码自检**（退出码必须为 0）；
   - 纯 Python 解析 MP4 ISO-BMFF box 树（`moov/mvhd` 时长、`moov/trak/tkhd` 宽高、`stsd` 中的 `avc1` 与 `mp4a` 轨道类型），核验容器时长、视频编码 H.264、分辨率与导出参数一致；若同目录恰好存在 `ffprobe.exe` 可额外调用并把输出附加到报告证据中，但其缺失不影响任何功能。
5. **进程安全**：所有外部进程调用一律 `subprocess.Popen([str, ...], shell=False, ...)`，参数以列表逐项传入；绝不拼接 shell 字符串；自检子进程设硬超时（单次 ≤20 秒）；输出文件先写同目录临时 `.partial.mp4`，完整编码并通过解码自检后才原子改名为最终 `.mp4`；默认**禁止覆盖已存在且不属于本次任务的输出文件**（除非 `overwrite_existing=true` 且目标路径校验安全）。

## 2. 数据库演进（项目 DB v6 → v7，`app.db` 保持 v2）

### 2.1 迁移文件 `backend/app/db/project_migrations/0007_video_export.sql`

- `0001_core.sql`～`0006_audio.sql` 六个旧 SQL 文件与 `0001`/`0002` 两个 app SQL **保持 0 字节改动**。
- `backend/app/db/migrator.py` 仅把 `LATEST_PROJECT_DB_VERSION` 从 `6` 改为 `7`（其余逻辑零改动）。沿用既有迁移机制：旧项目打开时先自动创建迁移前保护备份再迁移（迁移失败整批事务回滚并关闭连接，不破坏旧库）。
- 新增两张表（仅新增、不改任何旧表结构）：
  - `video_storyboards`：项目级唯一分镜清单表。
    - `storyboard_id TEXT PRIMARY KEY`（固定 `'default'`）
    - `shots_json TEXT NOT NULL DEFAULT '[]'`（`StoryboardShot` 强类型列表序列化 JSON）
    - `revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1)`
    - `updated_at TEXT NOT NULL`
  - `export_jobs`：导出任务与结果账本（存于项目 SQLite，随 SQLite 整库备份/恢复自然原子回退，与阶段 6 AI 生成记录行为一致）。
    - `export_id TEXT PRIMARY KEY`（`exp_` + 32 hex 或标准 `ID_PATTERN` 前缀符合规则）
    - `status TEXT NOT NULL CHECK (status IN ('pending','running','succeeded','failed','cancelled'))`
    - `output_path TEXT NOT NULL`
    - `output_dir TEXT NOT NULL`
    - `filename TEXT NOT NULL`
    - `file_sha256 TEXT`（可空）
    - `file_size_bytes INTEGER`（可空，`>= 0`）
    - `selected_encoder TEXT`（`libx264`/`h264_nvenc`/`h264_qsv`/`h264_amf`）
    - `used_fallback INTEGER NOT NULL DEFAULT 0 CHECK (used_fallback IN (0,1))`
    - `decision_reason TEXT NOT NULL DEFAULT ''`
    - `requested_options_json TEXT NOT NULL`（强类型 `ExportOptions` 序列化）
    - `source_fingerprint_json TEXT NOT NULL`（分镜 `revision`、各镜头场景 `scene_id` 与时间轴 `revision`、音频轨 `revision`、预检总帧数与总时长微秒）
    - `total_frames INTEGER NOT NULL DEFAULT 0 CHECK (total_frames >= 0)`
    - `encoded_frames INTEGER NOT NULL DEFAULT 0 CHECK (encoded_frames >= 0)`
    - `video_duration_us INTEGER NOT NULL DEFAULT 0 CHECK (video_duration_us >= 0)`
    - `audio_duration_us INTEGER NOT NULL DEFAULT 0 CHECK (audio_duration_us >= 0)`
    - `container_duration_us INTEGER NOT NULL DEFAULT 0 CHECK (container_duration_us >= 0)`
    - `error_code TEXT`（可空）
    - `error_message TEXT NOT NULL DEFAULT ''`
    - `attempts_json TEXT NOT NULL DEFAULT '[]'`（每次编码尝试的编码器、退出码、说明摘要）
    - `created_at TEXT NOT NULL`、`started_at TEXT`、`finished_at TEXT`
    - 索引：`idx_export_jobs_created(created_at DESC)`、`idx_export_jobs_status(status)`

### 2.2 对既有旧测试中「最新 DB 版本 = 6」断言的处理先例与白名单

- 阶段 5 升 v6 提交 `51934cc` 已有明确先例：新增 `0006` 迁移时，对硬编码最新版本字面量的旧测试做了最小同步更新（保留历史子版本升级语义测试不变）。
- 阶段 7 严格按同一原则：**所有新功能测试一律写在新文件**（`backend/tests/test_stage7_t1_storyboard_ffmpeg.py`、`test_stage7_t2_render_mix_export.py`、`test_stage7_t3_api.py`），绝不向旧测试文件追加新功能测试。
- 允许**最小更新且仅限**以下 8 个既有后端测试文件中因 `LATEST_PROJECT_DB_VERSION` 变为 7 及全量 `apply_migrations` 返回值/表清单变化的断言行（运行时先实测，只改因版本 6→7 失败的那几行，并在 `docs/stage-reports/7.md` 中附精确 `git diff` 行级披露）：
  1. `backend/tests/test_stage1b_static_and_legacy_migration.py`
  2. `backend/tests/test_stage2_t1_core.py`
  3. `backend/tests/test_stage3_motion.py`
  4. `backend/tests/test_stage3_t1_core.py`
  5. `backend/tests/test_stage4_api.py`
  6. `backend/tests/test_stage4_persistence.py`
  7. `backend/tests/test_stage4_t1_core.py`
  8. `backend/tests/test_stage5_t1_core.py`
- 前端仅允许最小更新 `frontend/src/workspace/__tests__/stage2Nav.test.ts` 中关于 `WORKSPACE_NAV_ITEMS` 的 `video` 项仍为占位的 1 个测试用例（断言 `video` 为 `implemented=true, stageLabel=null` 并更新该测试标题文字）；**`workspaceModel.test.ts`（只测 `LEFT_NAV_ITEMS`）与其余全部前端 `.test.ts` 保持 0 行改动**；`LEFT_NAV_ITEMS` 常量本身保持 0 改动。
- 在 7-T4 保护核验中，18 个阶段 6 保护 SQL 中的 6 个项目 SQL 与 2 个 app SQL 继续要求相对 `ceeb9fa` **0 字节改动**；`migrator.py` 与上述白名单测试文件的精确 diff 单独列表披露。

## 3. 数据 Schema（新增 `backend/app/schemas/video_export.py`，强类型 `BaseSchema` 禁 `extra`）

所有内部时间继续使用整数微秒 `*_us`，帧率计算用 `Fraction(fps_num, fps_den)`，序列化接口时间字段为整数微秒；`BaseSchema` 保持严格字段校验（沿用项目 `extra="forbid"` 约定）。

1. **分镜镜头**：
   - `StoryboardShot`：
     - `shot_id: str`（`ID_PATTERN`）
     - `scene_id: str`（`ID_PATTERN`）
     - `scene_timeline_revision: int`（`ge=1`，保存分镜时服务端将其钉住为当前场景已保存时间轴的实际 `revision`，防止静默漂移）
     - `trim_start_us: int`（`ge=0`，默认 0；该镜头从场景局部时间轴的起点偏移）
     - `duration_us: int`（`gt=0`；镜头在整片中占用的时长）
     - `fade_in_us: int`（`ge=0`，默认 0，可选线性黑场淡入时长）
     - `fade_out_us: int`（`ge=0`，默认 0，可选线性黑场淡出时长）
     - `label: str`（默认 `""`，`max_length=200`）
     - 校验：`fade_in_us + fade_out_us <= duration_us`（不强制，若超出按 `duration_us` 比例夹取并在预检给 warning？为确定性：validator 直接拒绝 `fade_in_us + fade_out_us > duration_us`，报 422 `STORYBOARD_FADE_INVALID` 类参数错误，简单明确）。
   - `StoryboardView`：`exists: bool`、`shots: list[StoryboardShot]`、`revision: int (ge=0)`、`total_duration_us: int (ge=0)`、`total_frames: int (ge=0)`、`updated_at: datetime | None`、`idempotent_replay: bool = False`。
   - `SaveStoryboardRequest`：`base_revision: int (ge=0)`、`command_id: str`（沿用 `COMMAND_ID_PATTERN` 与幂等记录机制）、`shots: list[StoryboardShot]`（`max_length=500`，保存时服务端按列表顺序重写 `scene_timeline_revision` 为当前已保存值并校验区间）。
   - `SaveStoryboardResult`：继承/包含 `committed`、`snapshot_synced`（或 `snapshot_status`）、`storyboard: StoryboardView`、`idempotent_replay: bool = False`（结构参考 `SaveAudioTrackResult` 保持一致风格，具体字段在实现时严格定义为强类型无 `Any`）。

2. **FFmpeg 机器级配置与自检**：
   - `FfmpegMachineConfig`：`ffmpeg_path: str | None = None`（非空字符串，最大长度 1024）。
   - `FfmpegCapabilityReport`：`ffmpeg_path: str`、`version_line: str`、`encoders_listed: list[str]`、`aac_listed: bool`、`mp3_decoder_listed: bool`、`ffprobe_path: str | None`（同目录存在 `ffprobe.exe` 时填，否则 `None`）、`probes: list[EncoderProbeResult]`（复用 1B `management.EncoderProbeResult` 强类型，**不改**）、`selection: EncoderSelectionDecision`（复用 1B `management.EncoderSelectionDecision`，含实际 `pixel_format='yuv420p'` 与 `color_matrix='bt709'`）、`probed_duration_ms: float`、`notes: list[str]`。

3. **导出选项、预检与任务**：
   - `ExportOptions`：
     - `output_dir: str`（绝对路径，禁止盘符根目录等危险根写入，禁止指向项目源目录/素材目录内部——见预检安全规则）
     - `filename: str`（文件名主干或 `.mp4` 结尾，长度 1..120；服务端强制规整为 `<主干>.mp4`，主干只允许中英文、数字、下划线、连字符，拒绝 `/`、`\`、`..`、控制字符等路径穿越）
     - `width: int | None`（默认 `None` 使用项目 `media.width`，指定时 `>0` 且为偶数，`<=3840`）
     - `height: int | None`（同理，`<=2160`）
     - `crf: int`（默认 23，`ge=0, le=51`；`libx264` 使用 `-crf`，硬件编码器不硬塞不兼容 preset 参数）
     - `include_audio: bool = True`
     - `burn_subtitles: bool = True`（字幕由项目自身 Pillow 文字渲染器画入画面，字体缺失即阻断，绝不走系统字体替换）
     - `overwrite_existing: bool = False`
     - `video_encoder_mode: Literal['auto','cpu','hardware'] | None = None`（可选覆盖机器 `HardwareAccelerationSettings.video_encoder_mode`；为覆盖值构造临时 `HardwareAccelerationSettings` 副本传给 `select_video_encoder`，不修改机器已保存设置）
   - `ExportShotPlan`：`shot_id`、`scene_id`、`scene_timeline_revision`、`order_index`、`global_start_us`、`global_end_us`、`duration_us`、`trim_start_us`、`frame_count`。
   - `ExportPreflightIssue`：`code: str`、`severity: Literal['error','warning']`、`message: str`、`shot_id: str | None = None`、`scene_id: str | None = None`。
   - `ExportPreflightReport`：`can_export: bool`、`issues: list[ExportPreflightIssue]`、`shot_plans: list[ExportShotPlan]`、`total_duration_us: int`、`total_frames: int`、`width: int`、`height: int`、`fps_num: int`、`fps_den: int`、`audio_sample_rate: int`、`audio_channels: int`、`estimated_video_bytes_uncompressed_per_frame: int`、`free_disk_bytes: int | None`、计划选用的 `decision: EncoderSelectionDecision | None`、`ffmpeg_capability_summary: dict`（避免松散 dict：定义强类型子 Schema `ExportEncoderSummary`，含 `ffmpeg_path`、`ffmpeg_version`、`selected_encoder`、`used_fallback`、`listed_hardware_encoders`、`self_check_passed_encoders`）。
   - `ExportJobView`：与 `export_jobs` 各列一一对应的强类型响应模型（含 `idempotent_replay` 或 `job_id` 字段），所有字段显式声明。
   - `ExportVerifyResult`：`export_id`、`exists: bool`、`sha256_matches: bool`、`sha256_actual: str | None`、`decode_self_check_passed: bool`、`container_duration_us: int | None`、`expected_duration_us: int`、`width: int | None`、`height: int | None`、`video_codec: str | None`、`audio_codec: str | None`、`message: str`。

4. **错误码与 HTTP 映射**（注册进 `main.py` 统一 DomainError 映射或路由内显式映射，沿用现有 `ErrorResponse` 格式）：
   - 409：`STORYBOARD_REVISION_CONFLICT`（乐观锁冲突）、`EXPORT_JOB_RUNNING`（已有运行中导出任务/项目正在导出中不允许并发导出或关闭项目）、`EXPORT_NOT_RUNNING`（取消非运行任务或已完成任务的状态冲突）。
   - 422：`STORYBOARD_SHOT_INVALID`（区间越界/时长非法/淡入淡出和超总时长/引用场景不存在/场景无已保存时间轴）、`FFMPEG_PATH_INVALID`（路径不存在、不是文件、非 `.exe` 或自检无法执行）、`FFMPEG_UNAVAILABLE`（未配置可用 FFmpeg）、`EXPORT_PREFLIGHT_FAILED`（预检存在 error 级问题，附 `issues` 详情）、`EXPORT_OUTPUT_EXISTS`（目标文件已存在且未允许覆盖）、`EXPORT_DIR_FORBIDDEN`（输出目录指向项目源目录内部或非法系统根）、`EXPORT_FONT_MISSING`（字体缺失阻断导出，禁止静默替换）、`EXPORT_ANCHOR_UNRESOLVED`（存在无法解析的音频锚点导致时间/字幕不确定）。
   - 404：`EXPORT_JOB_NOT_FOUND`（导出任务不存在）；405/409 语义按现有路由规范映射；500：`EXPORT_ENCODE_FAILED`（编码与回退均失败，响应携带任务记录 ID 以便查询完整日志与错误摘要）。

## 4. 7-T1：DB v7 迁移、分镜持久化、FFmpeg 真实自检与导出预检内核

### 4.1 新增/修改文件
- 新增：`backend/app/db/project_migrations/0007_video_export.sql`、`backend/app/schemas/video_export.py`、`backend/app/services/ffmpeg_runtime.py`、`backend/app/services/storyboard_service.py`、`backend/app/services/export_preflight.py`。
- 修改（白名单允许）：`backend/app/db/migrator.py`（仅 `LATEST_PROJECT_DB_VERSION` 改 7）、`backend/app/schemas/__init__.py`（注册导出新 Schema 与 `__all__`）、`backend/app/services/app_db_service.py`（仅新增 `get_ffmpeg_machine_config` / `save_ffmpeg_machine_config` 两个 KV 方法）。
- 允许最小版本断言同步的旧测试：第 2.2 节列出的 8 个文件。

### 4.2 分镜保存与区间校验规则（确定性）
- 单例 `storyboard_id='default'`：首次读取无行时返回 `exists=False, revision=0, shots=[]`（不落库）；首次保存要求 `base_revision=0`，创建行并 `revision=1`；之后每次保存要求 `base_revision` 等于当前 `revision`（不一致抛 409 `STORYBOARD_REVISION_CONFLICT`），事务内更新 `shots_json`、`revision+1`、`updated_at`。
- `command_id` 幂等：沿用 `operation_journal`（与 5/6 阶段相同的事务内去重方式，或既有幂等键表/列——实现时复用 `audio_service` 保存的幂等实现模式；若用 `operation_journal`，注意不干扰阶段 6 `ai_generation_record` 查询过滤条件，查询按固定 `operation_type` 前缀 `'storyboard_save'`）。同一 `command_id` 且载荷哈希一致重放直接返回首次保存结果并标 `idempotent_replay=True`，载荷不一致报 409 冲突。
- 镜头区间规则：
  - 每个 `shot.scene_id` 必须在 `scenes` 表中存在；读取该场景已保存时间轴 `scene_timelines`（必须已存在，否则 422）与音频轨末尾（`audio_service` / `audio_timeline` 查询 `MAX(start_us + duration_us)` 或 `duration_hint_us`）。
  - 镜头源区间上限 `available_end_us = max(timeline.duration_us, audio_max_end_us)`：
    - 当 `available_end_us > 0` 时，要求 `trim_start_us + duration_us <= available_end_us`（否则 422 `STORYBOARD_SHOT_INVALID`，保证不会把超出源内容长度的区间当成黑帧凭空拉长——除非用户在预检确认？为严格确定直接限制在可用源区间内）；
    - 当 `available_end_us == 0`（纯静态场景无事件且无音频）时，要求 `trim_start_us == 0`，`duration_us` 为任意正整数。
  - 保存时服务端把每个 shot 的 `scene_timeline_revision` 覆盖为当前已保存时间轴的 `revision`，`id` 为空或重复时拒绝（`shot_id` 必填且唯一；前端生成用统一 `newId('sht')` 或 `crypto.randomUUID` 转换符合 `ID_PATTERN`）。
- 整片总时长与帧数：`total_duration_us = sum(shot.duration_us)`；第 `f` 帧（`0 <= f < total_frames`）的整片起点微秒用 `Fraction(f * fps_den * 1_000_000, fps_num)` 四舍五入一次到整数微秒；`total_frames` 按覆盖 `total_duration_us` 的最小帧数计算（即 `ceil(Fraction(total_duration_us * fps_num, fps_den * 1_000_000))`，且保证至少 1 帧——纯函数写在 `core/` 或 `storyboard_service` 的无副作用函数中并有单元测试）。
- 镜头映射：给定整片时间 `t_us`（或帧起点 `t_frame_us`），按顺序查找第一个满足 `global_start_us <= t_us < global_end_us` 的镜头（最后一个镜头且 `t_us` 恰等于 `total_duration_us` 时夹取到末尾），计算场景局部时间 `local_us = shot.trim_start_us + (t_us - shot.global_start_us)`，保证单调、无空洞、无重叠（纯函数测试覆盖边界点）。

### 4.3 FFmpeg 自检（`ffmpeg_runtime.py`）
- `probe_ffmpeg(ffmpeg_path, hw_settings, timeout_sec=20) -> FfmpegCapabilityReport`：
  1. 路径校验（`Path` 存在、`is_file()`、后缀 `.exe`）；执行 `-version` 取首行版本号与超时控制（失败抛 422 `FFMPEG_PATH_INVALID`）。
  2. 执行 `-hide_banner -encoders` 解析编码器行，得到 `encoders_listed`（只统计 `V` 开头的视频编码器名与全部 encoder 名分开保存内部集合）；确认 `aac` 与 `libmp3lame`、MP3 decoder 情况（`ffmpeg -hide_banner -decoders` 查 `mp3` 是否存在——若 ffmpeg 不带 mp3 decoder 且项目有 MP3 音频，预检对 MP3 音频给出明确 error `EXPORT_MP3_DECODER_MISSING` 而非静默忽略）。
  3. 对 4 个 `VideoEncoderName`（`h264_nvenc`, `h264_qsv`, `h264_amf`, `libx264`）依次做真实自检：
     - `listed_in_ffmpeg` = 编码器名是否出现在 `-encoders` 列表；
     - `one_frame_self_check_passed`：仅当 `listed_in_ffmpeg` 为 True 时，在 `%TEMP%` 下 `tempfile.mkdtemp(prefix='dvds_ffprobe_')` 目录执行 `ffmpeg -v error -f lavfi -i color=c=black:s=128x72:r=25 -frames:v 1 -c:v <encoder> -pix_fmt yuv420p -y <tmp.mp4>`（注意 H.264 偶数尺寸 128×72 均偶数），超时 20 秒，退出码 0 且输出文件非空才记 `True`；测试结束在 `finally` 中彻底删除临时目录（`shutil.rmtree` 忽略单文件锁前先做关闭句柄，确保清理成功并核验）。
  4. 调用既有纯函数 `select_video_encoder(effective_settings, probes)` 得出 `selection`（`encoder_policy.py` **0 行改动**）。
  5. `notes` 中写入安全说明（例如「编码器列表存在不代表硬件可用，一切以 1 帧试编码自检结果为准；仅在本机实测通过的编码器会被 auto 选择」）。
- 机器级配置接口（7-T3 挂路由，服务函数在 7-T1 完成）：保存 `ffmpeg_path=None`（清空回退环境变量/PATH）或有效路径；保存时可只校验文件存在性不强制跑完整 1 帧自检（前端「保存并自检」按钮依次调用 PUT + POST probe）。

### 4.4 导出预检（`export_preflight.py`）
- 输入：`ExportOptions` + 项目已保存分镜（若分镜 `shots` 为空 → error `EXPORT_STORYBOARD_EMPTY`）。
- 逐项检查并汇总 `issues`（能收集全部错误的尽量收集，不只报第一条）：
  1. 分镜非空、各镜头区间合法（按 4.2 规则）、淡入淡出参数合法、`can_export` 初判。
  2. 时间轴与字幕锚点确定性检查：读取各镜头引用场景的已保存 `timeline_events` 与字幕 `cues` 以及音频轨 `clips` 的 `start_us` 映射（`audio_clip_instance_id -> start_us`）；检查每个被用到的 `audio_relative` 事件的锚点 ID 存在于音频轨，否则报 `EXPORT_ANCHOR_UNRESOLVED`（error）。注意：仅当事件/字幕在该镜头 `[trim_start_us, trim_start_us + duration_us)` 播放窗口内可能被激活且锚点缺失时才报错，或者按项目保守规则只要镜头用到的场景存在未解析锚点即报错——锁定为：**该场景内所有已保存时间轴事件与已启用字幕 cue 若存在未解析音频锚点，均列入 error `EXPORT_ANCHOR_UNRESOLVED`**（简单、确定性最强）。
  3. 字体缺失检查：遍历该场景所有 `text` 节点 `text.style.font` 引用（以及角色部件中不含文字——角色部件均为图片无字体），调用 `text_render_service` 的只读字体解析得到 `ResolvedFont`：若任一被引用的字体 `status != "resolved"`（未登记、文件缺失、哈希不符等），记入 error `EXPORT_FONT_MISSING`（附 `font_id` 与原因，绝不静默替换）。若无文字节点则跳过字体检查（无字体依赖）。
  4. 图片与音频素材文件存在性：收集分镜时间窗内会用到的图片 `asset_ref`（场景 `background_image`/`prop_image` 与角色部件）与音频 `clips`（未静音且与镜头区间重叠的片段），通过 `asset_revisions` 查询 `relative_path` 并 `resolve_within_root` 校验项目根目录内文件真实存在，缺失记 error `EXPORT_ASSET_FILE_MISSING`。
  5. MP3 音频源检查：若存在非静音音频源扩展名为 `.mp3`，确认 FFmpeg `mp3` decoder 在列表中，否则 error `EXPORT_MP3_DECODER_MISSING`。
  6. 输出路径安全与空间：解析 `output_dir` 为绝对路径，禁止盘符根（如 `C:\`）与项目根目录、项目 `assets/`、`fonts/` 目录内部（防止导出大文件污染源资产或覆盖项目数据，报错 `EXPORT_DIR_FORBIDDEN`）；目标文件名按安全字符白名单清洗（含非法字符直接 422 或 error `EXPORT_FILENAME_INVALID`）；若目标已存在且 `overwrite_existing=False` 记 error `EXPORT_OUTPUT_EXISTS`；检查父目录可创建/可写（预检只做 `os.access` 或临时创建目录测试，不实际写大文件）；磁盘可用空间（`shutil.disk_usage`）若小于「未压缩单帧字节 × 总帧数 × 0.05（按压缩比保守估计 5%）+ 128 MB」给 warning `EXPORT_DISK_SPACE_LOW`，小于 `max(64 MB, 预计输出最小体积)` 则给 error `EXPORT_DISK_SPACE_INSUFFICIENT`。
  7. FFmpeg 与编码器：调 `probe_ffmpeg`（结果可在单次服务请求内缓存 ≤30 秒避免预检接口重复跑 4 次试编码——单元测试覆盖缓存失效与路径变更立即重探）；若 `selection.selected_encoder` 对应 probe 未通过（例如 `video_encoder_mode=cpu` 但 `libx264` 自检失败）或 FFmpeg 未配置，报 error `FFMPEG_UNAVAILABLE`；若 `include_audio=True` 且 FFmpeg 无 `aac` 编码器列表，报 error `FFMPEG_AAC_MISSING`。
  8. 尺寸与媒体参数：默认取项目 `ProjectMediaSettings` 的 `width`/`height`/`fps_num`/`fps_den`/`audio_sample_rate`/`audio_channels`；`width`/`height` 覆盖值须为偶数（Schema 校验 422 与预检双保险）。

### 4.5 7-T1 测试与门禁
- 新测试文件 `backend/tests/test_stage7_t1_storyboard_ffmpeg.py`（≥22 个测试函数，覆盖：0007 新表与约束、v6→v7 保留既有场景/音频/AI 生成记录数据升级、失败回滚不破坏 v6 库、`0001`–`0006` 哈希不变、分镜保存乐观锁/幂等/区间规则/`scene_timeline_revision` 钉住、时间轴全局映射边界纯函数、帧数 Fraction 计算（含 30000/1001 分数帧率）、FFmpeg 路径优先级与非法路径拒绝、机器 KV 持久化 `app.db` 仍 v2、真实 `probe_ffmpeg` 用本机 imageio FFmpeg 路径（测试通过环境变量 `DVDS_TEST_FFMPEG_PATH` 或自动探测脚本注入路径，未探测到时跳过仅限环境项但本机必须跑通不 skip）、`h264_nvenc` 在 GT 730 上列表存在但自检失败记录、`libx264` 自检必过、`select_video_encoder` 真实 probes 调用验证、预检字体缺失阻断、预检锚点未解析阻断、预检输出目录禁止在项目内/盘符根、预检文件名防穿越、预检覆盖保护、空分镜预检拒绝、静态场景（无时间轴事件无音频）正时长镜头合法、纯函数 AST 边界审计）。
- 跑完整五步门禁 `scripts\run_tests.ps1` 全绿后本地 commit（如 `feat(stage7-7T1): 0007视频导出迁移(DB v7)、分镜持久化、FFmpeg真实编码器自检与导出预检`）。

## 5. 7-T2：确定性 Pillow 帧光栅器、纯 Python 混音与 FFmpeg 管道导出执行器

### 5.1 新增文件
- `backend/app/renderers/frame_renderer.py`：纯内存整场景帧光栅器（不访问 DB、不启动外部进程）。
- `backend/app/core/audio_mix.py`：纯 Python 音频混合与整片时间轴映射计算纯函数。
- `backend/app/core/mp4_probe.py`：纯 Python MP4 ISO-BMFF box 解析（读取 `mvhd` 时长、`tkhd` 宽高、`stsd` 编码 fourcc），零外部依赖。
- `backend/app/services/export_runner.py`：导出执行编排（编码器决策、混音准备、Pillow 帧渲染流水线、FFmpeg 子进程管理、取消、回退、全片解码自检、写 `export_jobs` 账本）。

### 5.2 整场景帧光栅器（`frame_renderer.py`，纯函数 + 显式缓存实例）
- 输入：`ir: RenderSceneSnapshot`（由 `compile_scene_ir` 生成，已含 `evaluate_timeline_at`、角色表情/口型覆盖、文字 `slice_graphemes` 截断、高亮、字幕 cue 激活内容）、素材解码回调/路径映射（`(asset_id, asset_revision) -> Path` 由调用服务层传入，渲染器本身不碰 SQLite）、字体解析回调（`TextStyle -> ResolvedFont 结果`），参数 `target_width: int`、`target_height: int`。
- 画布与背景：新建 `RGBA` 图像 `(target_width, target_height)`，颜色取 `ir.nodes[0]`（`kind='background'` 且 `id` 以 `:bg_color` 结尾或 `layer_path=[]` 的首个背景色节点）的 `color`（`r,g,b,a` ∈ [0,1] 转 `round(v*255)` 整数）填充；若首个背景节点是 `background_image`（无独立纯色节点？`scene_ir` 第 170 行总是先 append 一个纯色背景 `RenderNode` `layer_path=[]` 再加 `background_image` 节点）——因此**始终从 `ir.nodes[0]` 取纯色底填充，然后跳过纯背景色节点按列表顺序叠加绘制后续节点**（`ir.nodes` 本身按 `draw_order` 深度优先+图层序排列，直接按 `for node in ir.nodes:` 顺序绘制即与前端 `drawOrder` 完全一致；仅跳过首个纯底色节点避免把纯色矩形当图片画）。
- 坐标与缩放对齐（与 Konva 完全一致）：
  - `world_matrix` 在 IR 中已是「场景画布坐标系」下的矩阵（包含相机矩阵 `m_view` 与节点局部/父级矩阵）。场景画布宽高为 `scene_width, scene_height`（由调用方从 `scene.width, scene.height` 或 `media.width/height` 传入，默认场景宽=媒体宽时恒等；缩放矩阵 `M_scale = S(target_width / scene_width, target_height / scene_height)`，最终屏幕像素正向矩阵 `M_screen = M_scale * M_world`）。
  - 图片/角色部件（`kind in ('background','image','character_part')` 且 `asset_ref` 为 `project_asset`）：从缓存加载源图并转为 `RGBA`，先 `resize((round(base_width), round(base_height)), LANCZOS)` 为局部基础尺寸矩形（与 Konva `width: base_width, height: base_height` 完全一致）；该局部矩形原点 `(0,0)` 即 `local_matrix` 的原点（因 `M_local = T(x,y)·R·S·T(-anchor_x*bw, -anchor_y*bh)` 作用在 `[0..bw]×[0..bh]` 局部坐标上）。故局部源点 `(u,v)` 映射到屏幕像素点用 `M_screen` 变换；用 Pillow `Image.transform((W,H), Image.Transform.AFFINE, inv_params, resample=Image.Resampling.BICUBIC)` 计算逆向仿射系数并直接在输出尺寸画布上做 alpha 合成（或变换到小包围盒再 `alpha_composite` 提升性能，第一版采用**全画布 transform 或裁剪变换后 alpha_composite**——全画布 `transform` 在 1920×1080 每节点几毫秒，性能预算内；透明度 `node.opacity` 通过调整贴图 alpha 通道 `alpha.point(lambda a: int(a*opacity))` 实现，`opacity>=0.999` 跳过处理）。
- 文字节点（`kind='text'` 且 `node.visible` 且 `node.text.subtitle_active`）：
  - 若 `not subtitle_active` 跳过（字幕未被激活时不画静态文字，与阶段 5 规则一致）。
  - 调 `render_text_png(content=node.text.content, style=..., base_width=..., base_height=..., box_mode=..., font_path=resolved.font_path, face_index=..., variation_axes=..., highlight=node.text.highlight, scale=effective_scale)`（其中 `effective_scale = max(target_width/scene_width, 0.5)` 仅提升光栅分辨率；排版始终用基础字号不变），并计算 `margin`（与 `render_text.py` 完全相同的公式 `int(math.ceil(stroke_px + blur_px*2 + abs(sh_dx) + abs(sh_dy) + 16.0*sc))`——为避免公式重复维护导致漂移，在 `text_render.py` 中**新增公开辅助函数 `text_canvas_origin_offset(style, scale) -> tuple[float,float]`** 并让 `render_text_png` 自身也调用它！这是对 `text_render.py` 的白名单内纯重构增强：不改变现有 PNG 输出任何一个字节（用测试断言重构前后 `render_text_png` 字节哈希不变），保证边距公式单一事实源）。
  - 将文字 RGBA 画布（尺寸 `(w,h)`）通过逆向矩阵 `inv(M_screen * T(-offset_x, -offset_y))` 贴到画布上——使画布坐标 `(margin_x, margin_y)` 精确落在局部框原点 `(0,0)`，从而 `seg.x_offset/line.y_offset` 与前端 Konva 的 `x: seg.x_offset, y: line.y_offset` 完全对齐。
  - 若 `style.font` 解析 `status != 'resolved'`（字体缺失）：**直接抛出 `DomainError('EXPORT_FONT_MISSING', ...)`，绝不使用默认字体或 fallback 字体**（单元测试断言抛错且无替代像素画出）。
- 黑场淡入淡出（纯函数，放在 `frame_renderer.py` 或 `core`）：给定镜头局部进度 `p = local_elapsed_us`、镜头总时长 `duration_us`、`fade_in_us`、`fade_out_us`，计算黑场系数 `k ∈ [0,1]`（淡入时 `k = p/fade_in`，淡出时 `k = (duration_us - p)/fade_out`，取较小值并夹在 `[0,1]`），用 `Image.blend(black_img, img, k)` 或像素系数向黑色混合（纯黑 RGB `(0,0,0)`，alpha 保持 255）。
- 缓存：有界 LRU（图片源解码缓存按条目数上限 ≤32 且总估算字节 ≤256 MB 超限淘汰最久未使用；文字 PNG/图像缓存按条目数 ≤128 且字节 ≤128 MB 上限，key 含 `content/style/font_path/highlight/scale` 全部哈希，提供 `stats()` 供测试断言不超容量）。不缓存跨调用的画布可变对象导致串扰（每次合成新建输出画布）。
- 确定性测试：同一输入两次渲染 RGBA 字节 100% 相等；变换/锚点/旋转/镜像单测验证已知几何点映射；`render_text_png` 重构前后输出哈希不变测试。

### 5.3 纯 Python 整片混音（`core/audio_mix.py`）
- 输入：混音片段计划列表 `MixClipSource`（每个重叠音频片段含：源解码后的目标格式 PCM s16le 文件路径、`source_start_sample_in_target_rate`（由 `source_offset_sample * target_sr / clip.sample_rate` 分数精确换算四舍五入一次到整数样本）、`clip_global_start_sample`（整片时间轴上的目标起始样本索引 `round_half_up(global_shot_start_us + (clip.start_us - trim_start_us)) * sr / 1e6`）、`length_samples`（片段与镜头窗口交集时长换算样本数）、`volume: float`、`channels`、`sample_rate`）、整片总样本数 `total_samples`（由 `round_half_up(total_duration_us * sr / 1e6)` 计算）。
- 解码与格式统一：服务层在导出前为每个用到的源音频文件用已配置 FFmpeg 统一解码为临时 PCM s16le 原始文件（`ffmpeg -v error -i <src> -vn -ac <channels> -ar <sample_rate> -f s16le -y <tmp.pcm>`），确保 WAV/MP3、不同源采样率、单声道/立体声统一转为项目 `audio_sample_rate`（44100 或 48000）与 `audio_channels`（1 或 2）。若片段时长超出解码后 PCM 实际剩余长度则按实际剩余样本截断（不越界读、不补伪音频）。
- 混合算法（纯 Python `array('h')` / `memoryview` 高效块读取）：分配 `array('f', [0.0]) * (total_samples * channels)` 累加器，逐段按源样本交错读取并乘 `volume` 后累加（注意交错偏移按 `channels` 对齐）；全部累加完成后用防削波软/硬限幅：硬限幅 `clamp(x, -1.0, 1.0)` 后 `int(round(x * 32767))` 输出 s16le 并写入标准库 `wave` 临时 WAV 文件（`setnchannels`、`setsampwidth(2)`、`setframerate(sample_rate)`）。静音片段直接跳过不读源文件。
- 测试：已知两个正弦/常量 PCM 源叠加幅度与相位、音量缩放、静音跳过、源偏移裁剪、整片平移（`start_us` 对齐误差 <1 样本）、采样率/声道转换后混音、超界截断不抛错、总时长样本数精确。

### 5.4 FFmpeg 管道导出执行器（`services/export_runner.py`）
- 启动与任务并发：项目同一时刻最多 1 个 `running/pending` 导出任务；调用启动时先在项目 SQLite `export_jobs` 插入 `pending` 行（携带 `export_id`、`output_path`、`requested_options_json`、`source_fingerprint_json`），后台 daemon 线程执行 `_run_export(...)`，立即返回 `ExportJobView`。
- 帧序与流水线背压：
  - 总帧数 `total_frames` 与每帧整片微秒 `frame_time_us(f) = round_half_up(Fraction(f * 1_000_000 * fps_den, fps_num))`（纯函数单测覆盖 NTSC 30000/1001）。
  - 生产者线程按帧序渲染 RGBA bytes（每帧新建 `bytes` 不可变）放入容量 `queue.Queue(maxsize=min(settings.frame_buffer_count, 8))` 的有界队列；主消费循环从队列按序取出并写入 FFmpeg `stdin`（**有界队列即背压，绝不满内存堆积**，且 `frame_buffer_count` 与配置联动）；队列哨兵 `None` 结束。取消事件置位时立即停止生产与消费并排空队列释放引用。`max_parallel_frame_workers` 第一版用于限制 Pillow 光栅内部不无限并发（保持单生产者顺序渲染保证零乱序与确定性，文档如实说明 `max_parallel_frame_workers` 作为渲染并发上限，第一版固定 1 个渲染 worker 以换取严格帧序确定性——写入技术债 TD-041 说明多 worker 并行渲染留后续增强）。
- FFmpeg 命令（列表参数、`shell=False`）：
  - `ffmpeg -v error -y -f rawvideo -pix_fmt rgba -s <W>x<H> -r <fps_num>/<fps_den> -i pipe:0`
  - 若 `include_audio` 且有非静音音频片段：`-i <mix.wav>`、`-c:a aac -b:a 192k -ar <sr> -ac <ch>`（`-t <total_duration_us/1e6 精确十进制字符串>` 限定输出时长防止 AAC priming 额外拖尾）；若 `include_audio=False` 或无音频片段则 `-an`。
  - 视频编码参数：`-c:v <selected_encoder> -pix_fmt yuv420p -vf scale=out_color_matrix=bt709:out_range=tv -colorspace bt709 -color_primaries bt709 -color_trc <iec61966-2-1 或 bt709>`（按 `media.color.output_transfer` 映射：`iec61966-2-1` → `iec61966-2-1`（FFmpeg 5+ 支持该 tag，若 `-colorspace`/`color_trc` 值不被支持回退用 `bt709`？先实测本机 FFmpeg 9.0.2 支持 `iec61966-2-1`，写单测验证颜色标签；保守起见 `-color_trc` 用 `bt709` 或按项目值——实测验证后锁定并用 `ffprobe`/解码帧颜色检查证明颜色矩阵 BT.709 生效）。
  - `libx264` 额外：`-preset medium -crf <crf>`；硬件编码器（`h264_nvenc`/`h264_qsv`/`h264_amf`）不传 `-preset`/`-crf`，传通用 `-b:v 8M`（避免 preset 名跨硬件不兼容）。
  - 输出 `-movflags +faststart <out.partial.mp4>`（**不要加 `-shortest`**，统一用 `-t <精确秒字符串>` 保持音视频时长一致）。
- 取消支持：`cancel_event` 检查；取消时关闭 `stdin`（忽略 BrokenPipe）、`proc.kill()` / `terminate()` 并 `wait(timeout=5)` 确保子进程退出，删除 `.partial.mp4` 与临时 `mix.wav` 和临时解码 PCM 文件；更新 `export_jobs` 行 `status='cancelled'`、`finished_at` 与 `encoded_frames`（已完成帧数）。
- 中途编码器失败回退：若 FFmpeg 非零退出且非取消且 `selected_encoder != 'libx264'`，记录本次 `attempts`（编码器、returncode、stderr 末尾 1000 字符截断），调用 `fallback_after_encoder_failure(failed_encoder, reason, settings)` 得到 `libx264` 决策，**重新混音（复用已生成的 mix.wav 不重复解码）并从第 0 帧重新启动 FFmpeg 管道**再导出一次；若回退成功则 `used_fallback=True` 并在 `selected_encoder` 与 `decision_reason` 中如实写明；若 `libx264` 也失败（或首跑即 `libx264` 失败），任务标记 `failed`、`error_code='EXPORT_ENCODE_FAILED'`、`error_message` 写入清晰原因（截断不含敏感路径外信息，本机路径可写便于排查），删除 `.partial.mp4`，不留下伪装成成功的半成品。
- 完成核验与落盘：
  - 编码退出码 0 后先跑 `ffmpeg -v error -i <partial.mp4> -f null -` **真实全片解码自检**（必须 exit 0）+ 纯 Python `mp4_probe` 解析（必须存在 `avc1` 视频轨、解析宽高等于 `W×H`、解析时长与 `total_duration_us` 误差 ≤ 2 帧时长微秒或 ±50 ms（AAC 帧对齐与 mp4 时基取大者，实测后定精确容差并写进测试））。若产物自检失败，标 `failed` 并删 `.partial.mp4`。
  - 自检全部通过后用 `os.replace(partial, final)` 原子落盘（若 `overwrite_existing=False` 且落盘前 `final` 被外部新建，拒绝覆盖并报 `EXPORT_OUTPUT_EXISTS`）；计算最终文件 `sha256` 与 `file_size_bytes`，`include_audio` 时测混音 WAV 实际样本时长记为 `audio_duration_us`，解析 MP4 `mvhd` 时长记为 `container_duration_us`；更新 `export_jobs` 为 `succeeded`，填写 `selected_encoder`、`used_fallback`、`decision_reason`、耗时与结果字段。
- 进程清理保证：无论是成功、失败还是取消，`finally` 中确保子进程已退出、所有文件句柄关闭、临时工作目录（放在 `%TEMP%/dvds_export_<export_id>/`）被删除、若项目仍在打开则写状态到 SQLite。`export_jobs` 每次更新用独立短事务（`UPDATE ...`），不长时间占用写锁阻塞 UI 查询进度。
- 关闭项目保护：项目内存在 `pending`/`running` 导出任务时，项目服务关闭接口拒绝并返回 409 `EXPORT_JOB_RUNNING`（实现方式：在关闭路由/服务挂钩一个轻量查询钩子或注册回调——选择最小侵入方式：在 `project_service` 中注册「关闭前检查钩子」列表，默认空列表，`export_runner` 模块注册一个检查项目打开会话中是否有运行中导出的检查函数，关闭项目时若无运行任务零影响，旧行为完全不变；并在 7-T3 测试中验证正常关闭与备份流程不受影响）。

### 5.5 7-T2 测试与门禁
- 新测试文件 `backend/tests/test_stage7_t2_render_mix_export.py`（≥24 个测试函数），覆盖：
  - 纯色背景精确 RGB、图片节点位置与尺寸与 Konva 局部原点一致、锚点旋转缩放矩阵正确、父级变换与相机 zoom/pan 作用于像素位置、角色部件表情覆盖后图片变化、文字 `margin` 偏移对齐（文字左上起点与期望框原点误差 ≤2px）、缺字体抛 `EXPORT_FONT_MISSING` 不静默替换、字幕激活时显示/未激活时隐藏、淡入淡出黑场系数纯函数与像素验证、LRU 缓存不超条目和字节预算、`render_text_png` 重构前后字节一致。
  - `audio_mix` 混音幅度/平移/音量/裁剪/静音/多片段叠加不削波、MP3 源经 FFmpeg 解码后参与混音、MP4 box 解析器对真实产物字段正确。
  - 真实端到端导出（使用本机完整 FFmpeg）：640×360、24fps、约 2.0 秒（48 帧）含 2 个镜头硬切 + 镜头内移动/表情变化 + 文字节点 + 激活字幕 + 2 段重叠 WAV 音频混音 → 任务 `succeeded`、`used_fallback` 与 `selected_encoder` 记录正确（默认 `auto` 在本机按真实自检结果记录，不强求固定 CPU 若 QSV 真自检通过；同时另测 `video_encoder_mode='cpu'` 强制 `libx264` 产物 `selected_encoder='libx264'`）→ `ffmpeg -f null -` 全片解码 exit 0 → MP4 box 宽高/编码 `avc1`/AAC `mp4a`/时长误差达标 → 文件 `sha256` 与 DB 一致 → 项目目录源文件未被改动、导出记录在项目 DB → 临时目录清理完毕。
  - 取消测试：启动较长导出（如 10 秒片长较大分辨率确保运行中）→ 在进度达到若干帧后触发取消 → 状态最终为 `cancelled`、无 `.partial.mp4` 残留、无残留 ffmpeg 进程。
  - 中途失败回退测试：通过 monkeypatch 模拟首次 `h264_nvenc` 编码中途非零退出（例如包装 Popen 或注入故障命令使非 libx264 尝试失败），验证 `fallback_after_encoder_failure` 生效并自动用 `libx264` 重跑成功，`used_fallback=True` 且 `selected_encoder='libx264'`，`attempts` 记录两次尝试。
  - 纯渲染器与 `audio_mix.py` AST 审计：无网络、无 `subprocess`、不写项目 DB。
- 跑完整五步门禁全绿后本地 commit（如 `feat(stage7-7T2): Pillow确定性帧光栅器、纯Python混音与FFmpeg RGBA管道导出执行器`）。

## 6. 7-T3：REST API、前端「视频制作」工作台与持久化/生命周期闭环

### 6.1 REST API 清单（精确锁定路由前缀，挂载进 `main.py`）

沿用 `/api/v1/projects/{project_id}` 与 `/api/v1/system` 现有风格，所有写接口校验当前已打开项目与路径 `project_id` 匹配（未打开或不匹配返回既有 409 错误）：

1. 机器级 FFmpeg 配置与自检（无需打开项目即可用）：
   - `GET /api/v1/system/ffmpeg-config` → `FfmpegMachineConfig`（读取 `app.db` KV；附只读展示用解析后有效路径接口在 probe 报告返回，保持模型简洁）。
   - `PUT /api/v1/system/ffmpeg-config`（body `FfmpegMachineConfig`）→ `FfmpegMachineConfig`（持久化 `app.db` `app_settings` KV，`app.db` 版本保持 v2；非法路径或不存在文件返回 422 `FFMPEG_PATH_INVALID`）。
   - `GET /api/v1/system/ffmpeg-candidates` → `FfmpegCandidatesResponse`（`candidates: list[FfmpegCandidateItem]`，每项 `{path: str, source: str}`，查找 `app.db` 配置、`DVDS_FFMPEG_PATH`、`PATH`、以及用户查询参数 `dir` 指定的目录下 `ffmpeg.exe`，绝不自动执行或保存）。
   - `POST /api/v1/system/ffmpeg-probe`（body 可选 `FfmpegProbeRequest`：`ffmpeg_path: str | None = None`、`use_saved_hardware_settings: bool = True`）→ `FfmpegCapabilityReport`（执行真实版本/编码器列表/4 编码器 1 帧自检与 `select_video_encoder` 决策；路径无效返回 422）。
2. 项目级分镜（需项目已打开）：
   - `GET /api/v1/projects/{project_id}/storyboard` → `StoryboardView`
   - `POST /api/v1/projects/{project_id}/storyboard/save`（body `SaveStoryboardRequest`）→ `SaveStoryboardResult`（409 乐观锁/幂等冲突，422 区间或场景校验失败）
3. 导出预检与导出任务（需项目已打开）：
   - `POST /api/v1/projects/{project_id}/export/preflight`（body `ExportOptions`）→ `ExportPreflightReport`（预检本身只读不写库，200 返回含 `can_export=false` 与详细 `issues`；Schema/文件名参数非法直接 422）
   - `POST /api/v1/projects/{project_id}/exports`（body `ExportOptions`）→ `ExportJobView`（先服务端复跑预检，若 `can_export=false` 返回 422 `EXPORT_PREFLIGHT_FAILED` 并带 `issues`；已有运行中任务返回 409 `EXPORT_JOB_RUNNING`；通过则插入 `pending` 记录并后台启动，立即 200/201 返回任务视图——统一 200 与现有 POST 风格一致）
   - `GET /api/v1/projects/{project_id}/exports`（query `limit`/`offset`，默认 50）→ `ExportJobListResponse`（`items: list[ExportJobView]`、`total: int`）
   - `GET /api/v1/projects/{project_id}/exports/{export_id}` → `ExportJobView`（不存在 404）
   - `POST /api/v1/projects/{project_id}/exports/{export_id}/cancel`（无 body 或空 body）→ `ExportJobView`（非运行中且非 pending 返回 409 `EXPORT_NOT_RUNNING`；运行中置取消标志并立即返回当前状态或短暂等待状态转 cancelled）
   - `POST /api/v1/projects/{project_id}/exports/{export_id}/verify` → `ExportVerifyResult`（重算磁盘文件 sha256 比对 DB 记录 + `ffmpeg -f null -` 解码自检 + MP4 box 参数检查；文件被外部篡改或删除时返回 200 且对应 `sha256_matches=false`/`exists=false`，方便前端明确红框告警）

4. 关闭项目保护：
   - 当项目存在 `pending`/`running` 导出任务时，调用项目关闭接口返回 **409 `EXPORT_JOB_RUNNING`**（提示先取消或等待导出完成）；前端「关闭项目」按钮在收到 409 时弹明确提示 Modal（或提示去视频制作页取消）。关闭/切换项目时前端分镜未保存草稿沿用既有未保存守卫。
   - 项目备份与恢复：因分镜与导出账本均在项目 SQLite 内，既有 SQLite 备份/恢复机制天然覆盖。保存分镜不修改时间轴/音频轨 `revision`（避免干扰阶段 3–6 行为）。分镜行是否纳入项目 JSON 快照：`ProjectSnapshotFile` 聚合模型不改（避免破坏旧 Schema）；SQLite 是唯一事实源，JSON 快照与 `data-schema.md` 中明确写明「分镜与导出任务账本为项目 SQLite v7 表存储，项目快照/备份回退口径：整库备份恢复完整回退二者；`save-as` 复制 SQLite 整库时一并复制分镜与导出账本记录（注意：复制后记录中的 `output_path` 指向原导出文件路径，仅作历史记录展示，sha256 核验按真实磁盘文件检查，不冒充副本生成）」——若既有 `save_as` 不是整库复制 SQLite 而是重建库，则实现时以既有 `save_as` 实际机制为准并在文档与测试中如实说明其行为（与阶段 6 `TD-037` 同样透明标注）。

### 6.2 前端「视频制作」真实工作台（新增 `frontend/src/modules/video/VideoProductionPage.tsx` + 纯模型 `videoExportModel.ts`）

- 导航与挂载（`navConfig.ts` 允许修改 `WORKSPACE_NAV_ITEMS` 中 `video` 项与文件头注释，**`LEFT_NAV_ITEMS` 数组保持 0 改动**）：
  - `WORKSPACE_NAV_ITEMS` 中 `video`：`implemented: true`、`stageLabel: null`、`description: '分镜镜头串联、整片总时间轴预览、FFmpeg 编码器自检与 MP4/AAC 混流导出（阶段 7）'`；外层页面容器移除「未实现」占位标签（若 `App.tsx` 根据 `stageLabel` 自动渲染角标则自动消失）。
  - `App.tsx`：`activeTab === 'video'` 渲染懒加载 `VideoProductionPage`（参考 `ModelAdaptersTab` 或 `MotionExpressionPage` 的懒加载与 Suspense 写法；`video` 页面容器常驻挂载与否参考现有规则——为保证关闭项目时清理状态与页面草稿，关闭项目/恢复/另存后通过项目 `id` 或生命周期 key 重挂载，或参考 `motion`/`scenes` 常驻方式并用 `isActive` 停用轮询）。**建议采用随项目开关生命周期重挂载的懒加载组件**（未打开项目也可进入视频制作页查看 FFmpeg 自检面板，分镜/导出面板显示「请先打开项目」空状态提示）。
  - `stage2Nav.test.ts` 白名单内 1 个测试最小更新；`api/types.ts`、`api/client.ts` 新增阶段 7 类型与 API 客户端方法（允许修改）。
- 页面结构：标题「视频制作」+ 蓝色边界说明 Alert（说明：分镜与导出记录存项目 SQLite；字幕用项目字体光栅器烧入画面、缺字体阻断不替换；外部硬件编码只在 1 帧自检通过后才选用，GT 730 等未通过设备明确回退 CPU，不伪造独显加速）。内部 4 个子标签（`Tabs`）：
  1. **分镜镜头串联**（`data-testid="video-sub-tab-shots"`，面板 `data-testid="storyboard-panel"`）：
     - 场景选择下拉（`storyboard-scene-select`，列出已保存场景名 + 场景时长）+ 「添加镜头到末尾」按钮（`storyboard-add-shot-btn`，新增一行默认 `trim_start_us=0`、`duration_us` 取源可用区间上限或静态默认 2 秒 `2000000`）。
     - 分镜表格（`storyboard-shots-table`，行 `data-testid={'storyboard-row-' + shot.shot_id}`）：列「顺序（上移 `storyboard-move-up-{shot_id}` / 下移 `storyboard-move-down-{shot_id}`）」「场景名称」「入点秒数（数值 InputNumber，`shot-trim-input-{shot_id}`）」「时长秒数（InputNumber，`shot-duration-input-{shot_id}`）」「淡入/淡出秒数（可选 InputNumber，`shot-fadein-{shot_id}` / `shot-fadeout-{shot_id}`）」「整片起止区间（自动计算显示）」「删除（`storyboard-remove-{shot_id}`）」。
     - 草稿摘要（`storyboard-draft-summary`）：显示镜头数、整片总时长（秒）、草稿脏标记（`storyboard-dirty-tag` 文本「分镜未保存更改」或已保存 `storyboard-clean-tag` 文本「分镜草稿已保存」）；「保存分镜」按钮（`save-storyboard-btn`）调保存 API 并处理 409 冲突提示；未保存时提供撤销/重做（复用项目 `HistoryScopeManager` 或轻量本地撤销栈按钮 `storyboard-undo-btn` / `storyboard-redo-btn`）。
  2. **整片总时间轴与预览**（`video-sub-tab-timeline`，面板 `data-testid="storyboard-timeline-panel"`）：
     - 按比例宽度分段色块显示每个镜头（`timeline-shot-segment-{shot_id}`，显示镜头序号、场景名、时长秒数，点击把游标跳到该镜头整片起点）；下方总时长标尺与游标位置文本（`master-cursor-text`：显示 `time_us` 与当前帧号）、可拖 Slider（`master-time-slider`）+ `-1帧` / `+1帧`（`master-prev-frame-btn` / `master-next-frame-btn`）+「播放/暂停」预览按钮（`master-play-btn`，浏览器内用 rAF 更新预览游标仅改本地预览状态绝不写库）。
     - 当前游标帧预览：复用现有场景预览接口或前端 IR 求值 + Konva 只读展示当前镜头对应场景在 `local_us` 的画面（若复用 `ScenePreviewKonva` 需要场景草稿数据——可直接调用后端已保存 IR 求值接口（若已有 `motion` 或 `scenes` 的 evaluate IR API，查 `scenes.py`/`motion.py` 路由复用；如无现成单帧 IR HTTP 接口，可用已有 `compile preview` 或复用场景详情 `GET /scenes/{sid}` + 已保存时间轴在前端用 `compileSceneIr` 同源 TS 函数求值渲染 Konva 静态预览——前端已有 `ScenePreviewKonva` 和 TS `compileSceneIr`/`evaluateTimelineAt` 同源内核，直接用其渲染只读预览画布 `master-frame-preview-canvas` 并标注当前镜头与局部微秒时间 `local_time_text`）。
  3. **FFmpeg 与编码器自检**（`video-sub-tab-ffmpeg`，面板 `data-testid="ffmpeg-config-panel"`）：
     - 当前机器已保存 `ffmpeg_path` 输入框（`ffmpeg-path-input`）+「填入候选路径」下拉（`ffmpeg-candidates-select`）+「保存配置」按钮（`ffmpeg-save-config-btn`）+「保存并运行自检」按钮（`ffmpeg-probe-btn`）。
     - 自检结果展示卡（`ffmpeg-probe-report`）：FFmpeg 版本行、4 个编码器表格（`encoder-probe-row-{encoder}`）：「编码器」「列表中存在 `listed_in_ffmpeg`」「1 帧试编码自检 `one_frame_self_check_passed`」「备注原因」；决策结果高亮框（`encoder-selection-decision`）：显示 `selected_encoder`、`used_fallback`、`pixel_format=yuv420p`、BT.709 与中文原因说明；显示当前 `HardwareAccelerationSettings` 的 `video_encoder_mode` 与 `preferred_encoder`（只读摘要并提供提示可去「项目主页 → 路径健康与硬件配置」修改，或在面板内提供 `video_encoder_mode` 快捷选择并调用既有 `/system/hardware-settings` PUT——为减少跳转摩擦，在面板内提供 `video-encoder-mode-select`（`auto`/`cpu`/`hardware`）直接读写既有 hardware-settings 接口，`HardwareAccelerationSettings` 契约本身不变）。
  4. **导出设置、进度与历史记录**（`video-sub-tab-export`，面板 `data-testid="export-panel"`）：
     - 导出表单：输出目录输入（`export-output-dir-input`，前端默认填充后端推荐的用户视频/导出目录或上次预检目录——后端提供只读建议默认导出目录字段于 `ExportPreflightReport.suggested_output_dir`（系统用户 `Videos` 或桌面目录的推荐路径，仅作预填建议由用户确认））、文件名输入（`export-filename-input`）、宽度/高度（`export-width-input`/`export-height-input`）、CRF（`export-crf-input`）、包含音频开关（`export-include-audio-switch`）、烧录字幕开关（`export-burn-subtitles-switch`）、允许覆盖同名文件开关（`export-overwrite-switch`）、导出时 `video_encoder_mode` 覆盖下拉（`export-encoder-mode-select`：默认跟随全局设置，可选 `cpu` 强制 CPU 或 `auto`/`hardware`）。
     - 「运行导出预检」按钮（`export-preflight-btn`）与预检结果卡（`export-preflight-report`）：显示 `can_export=true/false` 绿色/红色标签（`export-can-apply-tag` 或 `export-preflight-status`）、计划总时长/总帧数/分辨率/选定编码器摘要、错误与警告列表（`export-preflight-issues`）。
     - 「开始导出」按钮（`export-start-btn`，未通过预检或运行中时禁用）与「取消导出」按钮（`export-cancel-btn`，仅运行中可用）；进度条 `data-testid="export-progress-bar"` 与进度文本 `export-progress-text`（显示 `已编码 X / Y 帧`、百分比、`status`、当前编码器 `selected_encoder`）；前端用 `setInterval`（500ms）轮询活动导出任务（任务非活动或页面失活 `isActive=false` 时停止轮询，绝不写库）。
     - 导出完成结果框（`export-last-result`）：显示文件路径、大小、`sha256`（前 16 位+省略）、`selected_encoder`、`used_fallback`、`video_duration_us`、`container_duration_us`、核验按钮 `export-verify-{export_id}` 与核验结果 `export-verify-result`（显示 `sha256_matches=true · decode_ok=true`）。
     - 导出历史表（`export-jobs-table`，数据来自 `export_jobs` 持久化账本）：列创建时间、状态 Tag（`export-job-status-{export_id}`）、分辨率/编码器、时长、文件 sha256 摘要、错误信息、操作（`export-verify-{export_id}`、`export-cancel-{export_id}`）。
- 错误处理：所有 API 错误沿用项目 `ApiClientError` 的 `code/status/message/suggestion` 展示（Modal 或 Alert 带 `data-testid="video-error-alert"` 与具体错误码文本），绝不用 `console.error` 吞掉预期业务拒绝（预期 4xx 业务提示正常捕获展示，不产生 `console.error`）。

### 6.3 前端纯模型 `videoExportModel.ts` 与测试
- 纯函数：`computeShotGlobalRanges(shots, fpsNum, fpsDen)`（整数微秒累加与起止区间）、`computeTotalFramesFps(durationUs, fpsNum, fpsDen)`（用 BigInt 精确分数向上取整，与 Python 端结果一致）、`formatDurationUs`、`computeEncoderProgressView(job)`（返回 `percent`、文本、是否终态）、`summarizePreflightIssues(report)`。用 `BigInt` 保证毫秒/帧计算无浮点累计误差。
- 新增 `frontend/src/modules/video/__tests__/videoExportModel.test.ts`（≥5 个 `test()`，Node `test:core` 自动发现或脚本按目录扫描——确认 `run-core-tests.mjs` 扫描范围把新测试纳入，若脚本写死列表则按白名单把测试文件名加入 `run-core-tests.mjs` 或在现有目录结构下让自动发现覆盖，优先放自动发现路径）。
- 7-T3 新增后端 API 测试 `backend/tests/test_stage7_t3_api.py`（≥18 个测试函数）：路由存在与 OpenAPI Schema 注册、未开项目 409、跨项目 `project_id` 409、FFmpeg 配置 PUT/GET 持久化与非法路径 422、candidates 不自动保存、probe 返回真实 4 编码器结果、分镜 GET/POST 保存/409 冲突/区间 422、预检零写库（运行前后 `export_jobs` 数与分镜 `revision` 不变）、预检失败启动导出 422 不建任务、真实 CPU 小导出任务启动→轮询到 `succeeded`→列表可见→`verify` 通过→重算 sha256 篡改磁盘文件后 `verify` 返回 `sha256_matches=false`（在临时输出目录内测试文件，测后清理）、运行中重复启动返回 409 `EXPORT_JOB_RUNNING`、运行中关闭项目返回 409 且任务可取消（取消后 `cancelled` 且可正常关闭项目）、v6 旧库打开自动备份迁移到 v7 且旧表数据完整、`export_jobs` 在项目手动备份并恢复后随库回退（新增导出记录在恢复备份后消失、原分镜 revision 回退）。
- 跑完整五步门禁全绿后本地 commit（如 `feat(stage7-7T3): 视频制作API、分镜/FFmpeg自检/导出工作台与生命周期闭环`）。

## 7. 7-T4：统一性能基准、真实 Chrome CDP E2E、文档、三态报告与最终交付

### 7.1 保护清单与允许修改清单（相对基线 `ceeb9fa`）

**A. 0 字节改动保护文件（18 个核心保护 + 其余校验）**：
- 8 个 SQL：`backend/app/db/project_migrations/0001_core.sql`…`0006_audio.sql`（6 个）、`backend/app/db/app_migrations/0001_app_core.sql`、`0002_system_fonts.sql`（2 个）。
- 后端核心纯内核与契约（10 个）：
  - `backend/app/services/encoder_policy.py`（编码决策纯函数原样复用）
  - `backend/app/schemas/system.py`（`HardwareAccelerationSettings` / `HardwareProfile` 原样不动）
  - `backend/app/schemas/management.py`（`VideoEncoderName` / `EncoderProbeResult` / `EncoderSelectionDecision` 原样不动）
  - `backend/app/core/transform.py`、`backend/app/core/timebase.py`、`backend/app/core/timeline_eval.py`、`backend/app/core/subtitle_eval.py`
  - `backend/app/renderers/scene_ir.py`、`backend/app/renderers/ir.py`
  - `backend/app/schemas/api.py`（API 通用契约保持不动）。
- 前端/脚本/方案保护（6 个）：
  - `scripts/run_tests.ps1`、`scripts/run_stage5_e2e.ps1`、`scripts/stage5_e2e_cdp.mjs`、`scripts/run_stage6_e2e.ps1`、`scripts/stage6_e2e_cdp.mjs`
  - `docs/stage6-plan.md`（外加 `docs/stage7-plan.md` 相对其锁定提交 `git diff` 为 0 单独核验）。
- 前端 `navConfig.ts` 中 `LEFT_NAV_ITEMS` 常量文本段用 AST/文本截取比对与基线完全一致（文件级 diff 仅允许出现在 `WORKSPACE_NAV_ITEMS` 的 `video` 项与文件头注释行）。

**B. 允许修改的既有后端/前端生产文件（精确白名单，新增文件不计）**：
1. `backend/app/main.py`（挂载导出路由、错误码映射、注册导出关闭检查钩子）
2. `backend/app/db/migrator.py`（仅 `LATEST_PROJECT_DB_VERSION` 6→7 一行）
3. `backend/app/schemas/__init__.py`（导出新 Schema）
4. `backend/app/services/app_db_service.py`（仅新增 FFmpeg KV 两个方法）
5. `backend/app/renderers/text_render.py`（仅提取 `text_canvas_origin_offset` 公共边距函数并让 `render_text_png` 调用它，PNG 输出字节完全不变）
6. `backend/app/services/project_service.py`（仅允许增加关闭项目前检查钩子机制，不改动既有关闭/保存逻辑语义——若无需改它可在 `project` 关闭 API 层检查，优先**只改关闭 API 路由文件**避免动 `project_service.py`；锁定：优先在关闭项目路由层做运行中导出检查，`project_service.py` 尽量不动，若改动必须在报告白名单披露）
7. `frontend/src/App.tsx`（接入 `VideoProductionPage` 懒加载与 `video` 分支）
8. `frontend/src/api/types.ts`
9. `frontend/src/api/client.ts`
10. `frontend/src/workspace/navConfig.ts`（仅 `WORKSPACE_NAV_ITEMS` 的 `video` 项与注释）
- 除以上清单外，其余既有后端 `backend/app/**` 与前端 `frontend/src/**` 生产文件**一律 0 行改动**（如关闭路由文件确需修改列入白名单第 11 项，报告用 `git diff --name-only ceeb9fa` 与允许清单做集合相等/子集断言）。

**C. 允许最小更新的既有测试文件**：
- 第 2.2 节列出的 8 个后端旧测试文件（仅限版本 6→7 相关断言行）。
- `frontend/src/workspace/__tests__/stage2Nav.test.ts`（仅限 `video` 占位断言 1 个用例）。
- 若 `scripts/run-core-tests.mjs` 为显式文件列表而非目录自动发现，允许仅新增一行新测试文件路径（先检查其扫描逻辑，自动发现则不改）。

### 7.2 性能基准 `backend/scripts/benchmark_stage7.py`（输出 `docs/stage-reports/7-benchmark-raw.json`）

- 纯 CPU 实测环境标记 `pure_cpu` / `gpu_used`（编码若选 CPU 则 `gpu_used=false`；若 `auto` 真选了自检通过的 QSV 则单独记录实际编码器，不冒充纯 CPU——基准强制指定 `video_encoder_mode='cpu'` 或 `libx264` 测量纯 CPU 导出吞吐，并单独记录一次 `auto` 决策结果说明）。外部网络零调用 `external_network_used=false`；所有临时项目与输出文件在 `%TEMP%` 下并在结束清理 `temp_root_removed=true`。
- 实测指标与锁定门槛（采用现实、可稳定复现的 CPU 门槛，避免脆弱卡线）：
  1. **1080p 场景帧光栅耗时**：含背景图、1 个带 6 部件角色实例、1 个道具、2 个文字节点与 2 条字幕的场景在 1920×1080 下逐帧光栅（100 帧，预热 10 帧）：`mean_ms < 150`、`p95_ms < 250`。
  2. **帧序列 RGBA 内存上限与背压**：光栅器单帧缓冲字节数精确等于 `1920*1080*4 = 8294400` 字节；LRU 缓存测试不超过上限（布尔指标为 true）。
  3. **整片导出吞吐（CPU `libx264`）**：960×540、24fps、2.0 秒（48 帧）含 2 镜头移动/字幕/2 段混音音频的完整端到端导出（从预检后到 `succeeded`）：`wall_time_sec < 45s` 且实测编码吞吐 `>= 1.0 fps`（在 `benchmark` 中记录实际 fps、总耗时与编码器名）。
  4. **纯混音内核吞吐**：48 kHz 立体声 30 秒 4 路重叠 PCM 片段混合耗时 `mean_ms < 3000 ms`。
  5. **分镜与任务列表查询延迟**：项目 50 镜头分镜 GET/保存（在临时副本测试）与 50 条导出历史列表查询 mean `< 50 ms`（TestClient 下 p95 `< 200 ms`）。
  6. **并发与确定性验证**：同一帧渲染 20 次输出 SHA-256 完全一致（`deterministic_repeat=true`）。

### 7.3 真实 Chrome CDP E2E（`scripts/run_stage7_e2e.ps1` + `scripts/stage7_e2e_cdp.mjs`）

- 运行器流程：纯 ASCII `.ps1`（0 个非 ASCII 字节、Parser 0 错）；自动定位本机含 `libx264` 的完整 FFmpeg（优先读取环境变量 `DVDS_TEST_FFMPEG_PATH`，否则在已知用户级安装路径与 `imageio_ffmpeg` 位置查找并实测 `-encoders` 含 `libx264`，**找不到则 runner 明确报错退出绝不伪造通过**）；`npm run build` 最新 `dist`；在 `%TEMP%` 生成测试 WAV（两段不同频率 440Hz/660Hz 以便混音核验）与 PNG、合成 TTF；用独立 `DVDS_HOME` 起 8000 端口生产服务、独立 Chrome `--remote-debugging-port=9333` 跑 `stage7_e2e_cdp.mjs`；`finally` 复制 `e2e_results.json` 为 `docs/stage-reports/7-e2e-raw.json` 并合并 `cleanup` 字段（进程清理、端口释放、临时目录删除、真实 `%LOCALAPPDATA%\2dvds` 未触碰、无残留 ffmpeg/测试 python 进程、仓库无 progress json / 失败截图残留、测试输出目录清理核验）。输出测试视频放在 `%TEMP%` 下临时导出目录内并在核验完成后清理（报告中记录清理前解析出的时长/宽高/编码/sha256 与清理核验事实）。

- E2E 步骤（**I.1–I.8 全部真实 UI 鼠标键盘为主，夹具预置显式披露**）：
  - **I0**：左侧导航精确 6 项；点击第 5 项「视频制作」进入真实工作台（不再是 `ModulePlaceholderPage`），无项目状态下显示分镜空提示但 **FFmpeg 自检面板可用**。
  - **I.1 FFmpeg 配置与真实自检（无项目状态，全 UI 键盘鼠标）**：
    - UI 在 `ffmpeg-path-input` 输入本机完整 FFmpeg 绝对路径 → 点 `ffmpeg-save-config-btn` 保存成功 → 点 `ffmpeg-probe-btn` 运行自检；
    - `ffmpeg-probe-report` 显示真实版本 `9.0.2`；表格 4 行可见 `h264_nvenc`/`h264_qsv`/`h264_amf`/`libx264` 的 `listed_in_ffmpeg` 与 `one_frame_self_check_passed` 真实值；`libx264` 自检列显示 `true`；`h264_nvenc` 在 GT 730 上显示列表存在但自检未通过或实际自检值（以真实返回值断言一致，绝不写死强制真/假——但 `libx264` 必须 `true`）；
    - `encoder-selection-decision` 显示与后端 `probe` 报告一致的 `selected_encoder` 和原因，`pixel_format` 为 `yuv420p`；切换 `video-encoder-mode-select` 为 `cpu` 并保存后再次自检，决策为 `libx264` 且 `used_fallback=false`。
  - **I.2 UI 新建项目与夹具预置（明确披露 API 预置部分）**：
    - 用真实 UI 新建项目（于 `%TEMP%` 临时目录），验证 `db_schema_version===7`；
    - API 预置（`api_fixture_preset_disclosed` 记录 1 处）：导入合成 TTF、3 张不同颜色 PNG、导入两段 WAV、创建角色与两个场景（`镜头场景A`、`镜头场景B`：A 含背景色+道具/角色+文字节点与激活字幕 cue，时间轴含 2 秒移动事件与 2 秒音频轨片段；B 含不同位置/颜色节点、文字、1.5 秒时间轴与音频片段）；
    - 预置后用真实 UI 关闭并重新打开项目（确保分镜页拉取最新场景列表）。
  - **I.3 分镜镜头串联与整片总时间轴（全 UI）**：
    - 进入「视频制作 → 分镜镜头串联」，添加场景 A 镜头与场景 B 镜头 → 表格出现 2 行，草稿标 `storyboard-dirty-tag`；
    - 修改第 1 镜头时长为合法值（如 `2.0` 秒）、第 2 镜头入点 `0.0` 时长 `1.5` 秒 → 把第 2 行「上移」与「下移」按钮真实测试顺序调整功能后恢复顺序（A→B）→ 出现 `storyboard-draft-summary` 显示镜头数 2、总时长 3.5 秒；
    - 点 `save-storyboard-btn` 保存 → 出现 `storyboard-clean-tag`，API 核验 `storyboard.revision === 1`、两个镜头 `scene_timeline_revision` 已钉住为各场景当前时间轴 `revision`；
    - 切到「整片总时间轴与预览」→ 看到 2 个镜头分段色块（顺序与起止时间正确）→ 点击第 2 个镜头分段色块使游标跳到整片第 2 秒起点（`master-cursor-text` 更新为 `2000000` 微秒左右精确值、`local_time_text` 显示对应 B 场景局部时间）→ 画布渲染非空（`master-frame-preview-canvas` 存在且有内容）。
  - **I.4 预检与真实 MP4 导出（全 UI）**：
    - 切到「导出任务与历史」→ 输入输出目录（`%TEMP%` 下专用输出子目录）和文件名（如 `e2e_stage7_main`）、宽度 `640`、高度 `360`、勾选包含音频与烧录字幕、`export-encoder-mode-select` 选 `cpu`（强制 libx264 保证验收稳定可复现）→ 点 `export-preflight-btn`；
    - `export-preflight-report` 显示 `can_export=true`、无 error 问题、总帧数与总时长正确；
    - 点 `export-start-btn` → 进度条与 `export-progress-text` 推进 → 等待状态变为 `succeeded`（超时上限 180 秒）→ `export-last-result` 显示实际编码器 `libx264`、`used_fallback=false`、文件 sha256 前 16 位与字节大小；
    - 点该记录 `export-verify-` 按钮 → `export-verify-result` 显示 `sha256_matches=true` 且解码自检通过；
    - Python/子进程外部独立复核输出 MP4 真实存在、非空、`ffmpeg -f null -` 全片解码 exit 0、解析得到 `h264/yuv420p` 与 AAC 音频流及正确分辨率 640×360（记录于 `boundaryFacts.exportedFile`）。
  - **I.5 预检拦截负向路径（全 UI + 临时改动）**：
    - 在未打开新场景或临时把输出目录改到项目源目录内部（或盘符根）时点击预检 → `export-preflight-status` 显示 `can_export=false` 且 `export-preflight-issues` 显示 `EXPORT_DIR_FORBIDDEN`（或对应错误码），`export-start-btn` 被禁用，DB `export_jobs` 数量不变；
    - 在空分镜（或未保存草稿不影响已保存分镜）时验证 `overwrite` 保护：对已存在的输出文件名再次导出（`export-overwrite-switch` 保持关闭）运行预检 → 明确报 `EXPORT_OUTPUT_EXISTS` 并禁用开始按钮。
  - **I.6 取消运行中导出与关闭项目保护（全 UI）**：
    - 构造一个较长分镜（例如把镜头复制/加至总时长较长，或设置较大分辨率如 1920×1080 提高单帧耗时）启动导出 → 在进度条仍在 `running` 时立即尝试关闭项目（右栏「关闭项目」）→ 弹出 409 `EXPORT_JOB_RUNNING` 明确提示（验证项目仍未关闭）；
    - 回到「视频制作」点 `export-cancel-btn` → 轮询至状态变为 `cancelled` → 验证磁盘上无对应 `.partial.mp4` 残留；
    - 再次点「关闭项目」成功关闭（证明取消后生命周期恢复干净）。
  - **I.7 备份、持久化与恢复闭环（全 UI + 辅助读取）**：
    - 重新打开项目 → 进入「视频制作」验证分镜（2 个镜头、`revision`、总时长）和导出记录（`total` 含 I.4 成功记录）完整恢复 → 记录成功记录 `export_id`；
    - 切到「项目主页 → 备份恢复」UI 点「立即创建手动备份」创建目标备份并记录 `backup_id`；
    - 回到「视频制作」修改分镜（例如删除第 2 个镜头或调整顺序并保存使 `storyboard.revision` 增大）并确认当前导出记录列表数量或状态可区分；
    - 回到备份页对刚创建的目标备份点「恢复此备份」并确认（Modal 文本校验 `backup_id`）→ 再关闭并重新打开项目 → 验证分镜 `revision` 与镜头列表、以及 `export_jobs` 记录均回退到备份创建时刻的一致状态（备份前已存在的 I.4 导出记录仍在；备份后若新增过分镜保存其更改被回退）。为进一步证明 `export_jobs` 账本随备份回滚：在备份之后、恢复之前通过 UI 在取消/失败或完成一个极短导出（例如 0.5 秒静态小尺寸视频）新增 1 条导出记录，恢复备份后验证该新增记录从列表与 SQLite 中消失、I.4 原记录仍在。
  - **I.8 稳定性与证据收口**：0 `uncaughtExceptions`、0 `consoleErrors`；`interactionAudit` 与 `interactionAuditCounts` 将 `real_ui_mouse_keyboard_input` 与 `api_fixture_preset_disclosed` 分开计数；成功截图 **≥16 张**且无 `99_e2e_failure.png`、无 `progress.json` 残留。

- **截图目检**：从 `docs/stage-reports/screenshots-7/` 成功截图中用 `Read` 工具实看 **至少 5 张**（建议：FFmpeg 4 编码器自检与决策图、分镜 2 镜头串联与整片时间轴分段图、MP4 导出成功含编码器与 sha256 图、预检拦截错误图、备份恢复回退图），并在 `7.md` 中逐张如实记录目检到的 UI 文字与元素（不凭文件名编描述）。

### 7.4 文档同步（8 份既有文档 + 本报告）

更新 `README.md`、`docs/architecture.md`、`docs/modules.md`、`docs/api.md`、`docs/data-schema.md`、`docs/development.md`、`docs/animation-dsl.md`、`docs/tech-debt.md`：
- `README.md`：新增阶段 7 段落（功能、FFmpeg 配置与引用不打包规则、命令）。
- `architecture.md`：新增阶段 7 架构节（分镜→整片时间映射→`compile_scene_ir`→Pillow 帧光栅→RGBA 有界队列背压→FFmpeg stdin 管道 + 统一解码 PCM 混音 AAC→MP4 box/全片解码双自检→原子落盘与 `export_jobs` 账本 ASCII 图；编码器自检与回退链；字幕走项目字体光栅器不走系统字体替换的原因；帧渲染 `max_parallel_frame_workers` 第一版 1 个顺序渲染 worker 的取舍说明 TD-041）。
- `modules.md`：阶段 7 新模块与测试文件索引、精确 AST 测试函数计数。
- `api.md`：第 6.1 节全部路由清单、请求/响应 Schema 名、HTTP 错误码表（含 409 `EXPORT_JOB_RUNNING` 关闭保护、422 `EXPORT_PREFLIGHT_FAILED` 带 issues 等）。
- `data-schema.md`：`0007_video_export.sql` 两表 DDL 与列说明、`LATEST_PROJECT_DB_VERSION=7`（`app.db` 仍 v2、FFmpeg KV 键 `machine_ffmpeg_config`）、`video_storyboards`/`export_jobs` 随备份恢复回退与 save-as 实际行为如实说明、JSON 快照不扩改旧聚合 Schema 的口径。
- `development.md`：五步门禁与阶段 7 测试/基准/E2E 复现命令、如何在本机或任意 Windows 机器配置含 `libx264` 的完整 FFmpeg（界面粘贴路径、`DVDS_FFMPEG_PATH` 环境变量、PATH）。
- `animation-dsl.md`：补充说明阶段 7 成片导出使用已保存时间轴经 Python `compile_scene_ir`/`evaluate_timeline_at` 逐帧求值渲染，关键帧曲线编辑器与 GSAP 仍未实现。
- `tech-debt.md`：新增 TD-041 起条目（如：TD-041 顺序单渲染 worker（多 worker 并行帧渲染留后续优化，已保证 `frame_buffer_count` 队列背压与配置联动）；TD-042 MP4 容器时长含 AAC priming 的微小尾差与 `container_duration_us` 容差说明；TD-043 硬件编码器（NVENC/QSV/AMF）质量参数统一用 `-b:v` 而非各自专属 CRF 参数，后续按编码器细化质量档；TD-044 `ffmpeg` 候选自动探测覆盖范围（`PATH`/`DVDS_FFMPEG_PATH`/用户指定目录）不扫描全盘目录等，均如实描述实际代码）。

### 7.5 三态报告 `docs/stage-reports/7.md` 与最终交付纪律

- 按下方 **A–K 共 11 个字母编号项**逐条列出三态表（严格只用 `已实测通过` / `已实现未实测` / `未做`），附可核查证据（测试文件名+函数名、命令、实测数值、E2E 步骤 ID、截图路径），另附：
  - `git diff` 统计（相对 `ceeb9fa`）与允许修改的既有生产文件清单核对、0 字节保护文件与 `LEFT_NAV_ITEMS` 一致性核验结果、`docs/stage7-plan.md` 相对锁定提交 diff=0；
  - 被最小更新的旧测试文件清单与精确 diff 行说明（版本 6→7 断言及 `stage2Nav` 单测试更新）；
  - 五步门禁最终计数（pytest / Node / Schema 数 / tsc / Vite）、性能基准表（数值与 `7-benchmark-raw.json` 一致）、E2E 逐项结果与 `interactionAuditCounts`/`cleanup`、≥5 张截图 Read 实看目检记录；
  - 遗留边界与硬件事实（本机 GT 730 NVENC 自检结果如实写、QSV/AMF 自检结果如实写、无 `ffprobe` 时双保险核验方式、FFmpeg GPLv3 只引用不分发、外部 AI/TTS 未接入）。
- 报告与核验结果 JSON（`7-protection-audit.json`、`7-report-verification.json`）落盘后本地 commit，再在最终 HEAD 运行 `scripts\run_tests.ps1`，确认退出码 0 且 `git status --short` 为空，`git remote -v`/`git tag -l` 为空。
- 用 `present_files` 交付 `docs/stage-reports/7.md`（附 `7-e2e-raw.json` 与 `7-benchmark-raw.json`），随后停止等待用户验收，不擅自进入任何后续阶段。

---

## 8. 第 4 节（报告三态核对基准）A–K 11 项验收标准

> 报告三态表「结论」列严格只用 `已实测通过` / `已实现未实测` / `未做`。下述每一项列出的全部子要求都必须有对应实测证据才可判为 `已实测通过`。

- **A. 迁移与数据结构安全**：`0007_video_export.sql` 只新增两表，`0001`–`0006` 项目 SQL 与两个 app SQL 相对 `ceeb9fa` 0 字节改动；项目 DB `LATEST_PROJECT_DB_VERSION=7`、`app.db` 仍 v2；v1/v3/v5/v6 旧项目自动备份迁移到 v7 且原数据完整；迁移失败整批回滚不毁旧库。
- **B. 分镜持久化与区间规则**：分镜乐观锁 409、`command_id` 幂等重放不重复加版本、镜头区间合法校验与 `scene_timeline_revision` 钉住服务端当前保存值；全局起止半开区间映射与 `Fraction` 总帧数精确；所有规则有单测与 API 测试通过。
- **C. FFmpeg 配置、引用纪律与真实自检**：`ffmpeg_path` 存 `app.db` KV（不复制二进制、不硬编码生产路径、支持环境变量与 PATH 回退）；4 编码器均执行列表检测与真实 1 帧试编码自检（临时目录测完清理）；复用未改动的 `select_video_encoder` 与 `HardwareAccelerationSettings`；`libx264` 自检在本机实测通过。
- **D. 导出预检与字体/素材/锚点安全**：预检能拦截空分镜、越界区间、未解析音频锚点、缺失字体（`EXPORT_FONT_MISSING`，绝不静默替换）、缺失素材文件、MP3 无解码器、输出目录在项目源目录/盘符根、文件名穿越、未授权覆盖与编码器不可用；预检过程零写业务库。
- **E. 确定性帧光栅器与预览一致性**：帧渲染严格按 `compile_scene_ir` 输出与 `world_matrix`/`T(-margin)` 对齐（坐标、缩放、旋转、锚点、父子变换、相机、表情/口型部件覆盖、文字截断/高亮、字幕激活与未激活隐藏均有测试）；`render_text_png` 提取公共 margin 函数后输出字节不变；LRU 缓存有界；同输入重复渲染逐字节一致。
- **F. 纯 Python 混音与媒体规格统一**：WAV 与 MP3 音频统一解码到项目采样率/声道后经纯 Python `audio_mix` 按精确样本偏移/起止/音量混音并防削波；无音频或 `include_audio=False` 走 `-an`；混音幅度、平移、裁剪、多轨叠加正确。
- **G. FFmpeg 管道编码、背压、进度、取消与回退**：RGBA 原始帧经管道直传 FFmpeg `stdin`（不落 PNG 序列），有界队列大小与 `frame_buffer_count` 联动提供背压；输出 `yuv420p` + BT.709 参数与 AAC 音轨；支持进度查询、取消（杀子进程、清理 `.partial.mp4`、状态 `cancelled`）、非 CPU 编码中途失败调用 `fallback_after_encoder_failure` 回退 `libx264` 重跑；原子落盘前必须全片解码自检与 MP4 box 解析通过。
- **H. 导出账本、生命周期与备份恢复一致性**：`export_jobs` 存项目 SQLite、记录实际编码器/`used_fallback`/`sha256`/时长；`verify` 能检测 sha256 匹配与解码通过及篡改；同一项目并发导出拒绝 409；运行中导出阻止关闭项目 409；项目备份后新增导出记录与分镜修改在恢复备份后正确回滚，重开项目持久化完整。
- **I. 前端工作台、导航与 API 纪律**：左导航仍精确 6 项、「视频制作」进入真实 4 子标签工作台（分镜串联/整片时间轴/FFmpeg 自检/导出与历史）；无项目时 FFmpeg 面板可用；顶部菜单与其它页面既有功能零回归；预期业务 4xx 用明确 UI 提示不触发 `console.error`；`navConfig.ts` 的 `LEFT_NAV_ITEMS` 常量与保护脚本/文件零改动。
- **J. 性能基准**：`benchmark_stage7.py` 实测退出码 0，第 7.2 节所有锁定指标达到门槛，`cleanup.temp_root_removed=true`，网络零调用，结果写入 `docs/stage-reports/7-benchmark-raw.json`。
- **K. 门禁、真实 Chrome CDP E2E 与文档交付**：五步门禁在最终提交 HEAD 全绿且 `git status --short` 为空；真实 Chrome CDP E2E 覆盖 I.1–I.8 全部 PASS，0 uncaught、0 `console.error`，cleanup 全通过，真实 UI 操作与 API 预置分列计数；≥16 张成功截图落盘且 ≥5 张经 `Read` 实看目检记录；8 份文档同步；`docs/stage-reports/7.md` A–K 编号齐全、状态合法、引用测试函数与截图路径经脚本核验存在；交付后停下等待验收，不擅自进入后续阶段。
