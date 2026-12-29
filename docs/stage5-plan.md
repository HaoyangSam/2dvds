# 2dvds 阶段 5（音频和时间轴）实施与统一验收方案

> 纪律：本文件在编写任何阶段 5 生产代码之前先行本地提交锁定实施拆分（5-T1 → 5-T2 → 5-T3 → 5-T4 → 5-T5）、验收门槛 A–K 与既有测试修改白名单。开发中不静默降低验收标准、不中途扩大阶段范围；交付报告 `docs/stage-reports/5.md` 严格只用「已实测通过 / 已实现未实测 / 未做」三态并逐项附命令、输出或文件路径证据。验收后停下等待用户确认，不进入阶段 6。

## 1. 原始需求溯源与阶段边界

### 1.1 溯源依据
- 原《开发要求.txt》「八、音频和时间轴模块」：支持 **WAV、MP3**、音频导入、音频播放、音频时长读取、音频时间轴显示、字幕手动添加和修改（字幕编辑已在阶段 4 提前交付，阶段 5 复用其存储与 UI 并打通真实音频锚点）、字幕开始和结束时间编辑；**TTS 和强制对齐工具只建立接口，不实际调用**，统一适配器模式；**嘴型控制预留 6～8 种基础视素接口**。
- 原《开发要求.txt》「十三、阶段5：音频和时间轴」：完成音频导入、音频播放、字幕编辑、时间轴显示、动画与音频时间关联；验收目标「能够制作一段有声音、有字幕、有基础动画的短视频」。
- 原《开发要求.txt》「2.3 外部模型和工具只开发接口」：只允许接口定义、统一调用适配器、配置、请求/响应 Schema、Mock 返回、接口测试、错误处理；必须有启用开关且**默认关闭**，未启用明确提示「**模型功能尚未配置**」；禁止下载模型/权重、禁止自动安装模型环境、禁止调用在线 API、禁止使用 API Key、禁止执行模型推理、禁止自动访问外网下载资源、禁止擅自下载/安装/启动重量级外部程序。
- 《补充基础规则.txt》与《建议.txt》：动画、字幕、音频、音乐、音效、嘴型、镜头统一进时间轴；音频采样保留整数 `sample_index`（采样裁剪事实数据），时间换算用 `Fraction` 精确微秒，禁止浮点累计误差；统一音频采样率/声道配置基础；AI 输出经 Schema 校验且不可作为代码执行；不提前过度设计。

### 1.2 阶段边界（严格防越界）
1. **阶段 6 不做**：通用模型接口层主体（`TextModelAdapter`、`ImageGenerationAdapter`、通用 `Mock模型` 驱动 Animation DSL）、Animation DSL 语法大扩展、AI 指令解析流程均留阶段 6。阶段 5 只按原第八节建立音频模块专用的 **TTS 与强制对齐（Alignment）** 两个接口骨架、配置、请求/响应 Schema、禁用守卫与内存 Mock（Mock 只在 pytest 内存中验证接口契约，**不写音频文件、不进素材库、不冒充真实配音资产**）。
2. **阶段 7 不做**：帧渲染管线编码、FFmpeg 合成、AAC 音频混流编码、字幕烧录/封装、MP4 文件导出、`video_encoder_mode` / NVENC-QSV-AMF-libx264 试编码回退均留阶段 7。阶段 5 的「有声音、有字幕、有基础动画的短视频」以**浏览器内实时有声同步合成预览**交付（画面 IR 渲染 + 文字/字幕激活 + 嘴型视素切换 + 多音频片段按统一主时钟同步混音播放/暂停/停止/跳转/循环/音量/静音）。
3. **左导航与「视频制作」占位零改动**：`LEFT_NAV_ITEMS`、`navConfig.ts`、6 项顺序与文案、「视频制作」占位页与「计划阶段 5」标签**保持不变**（`stage3Nav` 等导航 Node 测试与阶段 4 E2E 导航断言零修改即可通过）。音频素材管理入口放「素材库」，音频轨与有声同步预览放「动作与表情」新增第 5 个子标签「音频轨」，嘴型事件与 `audio_relative` 事件锚点编辑放「动作与表情 → 场景时间轴」，字幕真实片段绑定增强放「字幕轨」。
4. **零新增第三方 Python 依赖、零下载、零外部进程调用**：WAV 用标准库 `wave` + `struct`；MP3 用纯 Python 帧头/Xing/VBRI 解析；浏览器播放与波形由 Web Audio `decodeAudioData` 原生解码；不引入 librosa/pydub/numpy/soundfile/av，不调用外部 `ffmpeg.exe`。

### 1.3 MP3 技术口径（基于本机实测事实）
- 本机实测：系统 PATH 无 `ffmpeg`/`ffprobe`；唯一检出的 Trae CN 自带 `ffmpeg.exe` 6.1.1 编译参数为 `--disable-everything` 且 `--enable-demuxer`/`--enable-decoder` 列表**不含 mp3 demuxer 与 mp3 decoder**（只保留部分视频编码），因此**不能用于 MP3 解码或音频混流**；它属于第三方应用目录，绝不复制或打包分发。此事实同时意味着阶段 7 编码/混流需要另行配置完整 FFmpeg（记入技术债务/环境说明，不在阶段 5 处理）。
- 阶段 5 MP3 支持拆为三层诚实口径：
  1. **元数据与精确时长（后端纯 Python，事实源）**：解析 ID3v2 前缀、MPEG-1/2/2.5 Layer I/II/III 帧头（同步字、版本、层、码率索引、采样率索引、padding、channel mode），优先读取 Xing/Info 头 `frames` 数（含 VBRI 兜底），无 VBR 头时逐帧校验帧边界精确计数帧数；总采样帧数 `total_samples = 有效音频帧数 × 每帧样本数`，`duration_us = half_up(total_samples × 1_000_000 / sample_rate)`（另给出精确有理数 `duration_num/duration_den`）；拒绝伪造扩展名、损坏头、不支持的版本层与越界截断帧。
  2. **音频播放（浏览器原生解码）**：复用 `GET /api/v1/projects/{pid}/assets/{aid}/content?asset_revision=N` 返回正确 MIME（WAV `audio/wav`、MP3 `audio/mpeg`），前端用 Web Audio `AudioContext.decodeAudioData` 解码真实 PCM 播放（非 HTML `<audio>` 假播放图标）。
  3. **MP3 波形（浏览器真实 PCM 计算）**：后端 MP3 `audio-meta` 返回 `waveform_peaks=null` 与 `waveform_source='browser_decode'`（诚实标注波形需由浏览器解码 PCM 生成，绝不伪造随机柱线）；前端 `decodeAudioData` 解码后调用纯 TS 分桶峰值函数计算真实 `[0,1]` 峰值，波形来源在 UI 标注「浏览器 PCM 解码」；若文件损坏无法解码则显示「波形不可用：音频解码失败」而非假波形。WAV 则同时提供后端精确 PCM 分桶峰值（`waveform_source='backend_pcm'`）与浏览器解码播放。

## 2. 数据库、存储与不可变契约

### 2.1 迁移 `0006_audio.sql` 与版本口径
- 项目库迁移新增 `backend/app/db/project_migrations/0006_audio.sql`，`LATEST_PROJECT_DB_VERSION` 由 **5 → 6**；业务 `project.json` `schema_version` 与 `ProjectData.schema_version` **仍为 1**；`0001`–`0005` SQL 文件零字节改动；迁移采用原子批（`-- atomic_batch: true` 标记按 `migrator.py` 实际首行约定格式书写，先 Read `0005_text_subtitles.sql` 核对标记格式）。
- 新表 `scene_audio_tracks`：`scene_id TEXT PRIMARY KEY REFERENCES scenes(scene_id) ON DELETE RESTRICT`、`revision INTEGER NOT NULL CHECK (revision >= 1)`、`updated_at TEXT NOT NULL`（每场景一条音频轨，revision 独立于场景、场景时间轴与字幕轨）。
- 新表 `scene_audio_clips`：
  - `clip_instance_id TEXT PRIMARY KEY`
  - `scene_id TEXT NOT NULL REFERENCES scenes(scene_id) ON DELETE RESTRICT`
  - `asset_id TEXT NOT NULL` 与 `asset_revision INTEGER NOT NULL CHECK (asset_revision >= 1)`，联合 `FOREIGN KEY (asset_id, asset_revision) REFERENCES asset_revisions(asset_id, asset_revision) ON DELETE RESTRICT`（**钉住素材不可变版本**）
  - `track_lane INTEGER NOT NULL DEFAULT 0 CHECK (track_lane >= 0 AND track_lane <= 15)`
  - `start_us INTEGER NOT NULL CHECK (start_us >= 0)`（片段在场景时间轴的绝对起点，整数微秒）
  - `duration_us INTEGER NOT NULL CHECK (duration_us > 0)`（服务端由采样事实精确派生）
  - `source_offset_sample INTEGER NOT NULL DEFAULT 0 CHECK (source_offset_sample >= 0)`（源音频起始采样帧索引 `sample_index`）
  - `sample_rate INTEGER NOT NULL CHECK (sample_rate > 0)`（须与该钉住版本音频元数据 `sample_rate` 一致）
  - `sample_count INTEGER NOT NULL CHECK (sample_count > 0)`（播放的源采样帧数，裁剪事实数据）
  - `volume REAL NOT NULL DEFAULT 1.0 CHECK (volume >= 0 AND volume <= 2.0)`
  - `muted INTEGER NOT NULL DEFAULT 0 CHECK (muted IN (0, 1))`
  - `label TEXT NOT NULL DEFAULT ''`
  - `UNIQUE (scene_id, clip_instance_id)`，索引 `idx_scene_audio_clips_scene_lane_start(scene_id, track_lane, start_us)`。
- `ALTER TABLE character_components ADD COLUMN viseme TEXT`（SQLite 元数据加可空列，**不重建表、不动自引用 FK**；老数据全 `NULL` 行为完全不变；合法值由 Schema `Literal` 8 值约束）。
- 复用既有表与 CHECK（零表重建）：`assets.asset_type='audio'`、`asset_references.source_type='timeline_audio'` 与 `ref_role='audio_clip'`（DB CHECK 与 Python `AssetReference` Literal 均已预留）；音频物理文件存 `assets/audio/` 目录，复用素材库「账本 pending → 同盘原子落位 → 同事务写业务表并提交账本」协议。

### 2.2 时间公式（与阶段 4 字幕严格同构）
- 字幕 `audio_relative`（`subtitle_eval.resolve_cue_bounds_us` 既有规则）与场景时间轴事件 `audio_relative` 采用**完全相同的锚点起点公式**：
  - `anchor_base_us = audio_anchor_starts_us[audio_clip_instance_id] + anchor.offset_us`
  - `duration_us` 取 `span.duration_us`（`mode='microsecond'`）或帧跨度精确微秒（`mode='frame'`）
  - `start_us = anchor_base_us`，`end_us = start_us + duration_us`（`span.start_us` 在 `audio_relative` 下与字幕一样不作为起点偏移叠加，前端在该模式下只编辑 `anchor.offset_us` 和时长）。
  - `audio_clip_instance_id` 为空或未在映射表中 → `DomainError('AUDIO_ANCHOR_UNRESOLVED', category='conflict')`（HTTP **409**）；解析后 `start_us < 0` → 同码 409；`duration <= 0` → `INVALID_TIME_SPAN`（422）。
- 音频片段 `duration_us` 由服务端按 `fraction_half_up_int(Fraction(sample_count * 1_000_000, sample_rate))` 重算；播放源时间偏移秒数仅在前端调度 Web Audio 时用精确分数换算为浮点秒参数一次（不累计）。`ProjectMediaSettings.audio_sample_rate`（44100/48000）与 `audio_channels`（1/2）作为目标工程配置保留（不强制重采样上传源音频，元数据如实记录源采样率/声道，混音播放由浏览器 AudioContext 原生处理采样率转换）。

## 3. Schema、纯内核与服务接口设计

### 3.1 Schema 变更（全部同步导出 JSON Schema）
- `VisemeName = Literal['A','E','I','O','U','MBP','FV','REST']`（8 种基础视素，与既有 `LipSyncParams.viseme` 完全一致；`LipSyncParams` 引用该别名保持导出枚举不变）。
- `CharacterComponent` 增加可选字段 `viseme: VisemeName | None = None`（默认 `None`，向后兼容；不限制必须 `part_type='mouth'`，任何带 `viseme` 标签的部件参与视素显隐组，方便用户把任意嘴部图层组合标记为视素）。
- `LipSyncTimelineEvent` 增加 `model_validator` 强制 `channel == 'lip_sync'`（否则 `ValidationError`）。
- `motion.py`：新增场景时间轴事件列表校验器允许 5 类 `event_kind`（`'motion','expression','camera','text','lip_sync'`）与 `anchor_mode in ('absolute','audio_relative')`（`audio_relative` 的非空 `audio_clip_instance_id` 由 `AudioAnchor` 自身 model_validator 保证）；`SaveSceneTimelineRequest` 与 `SceneTimelineView` 使用该新校验器；**动作模板 `ActionPreset*` 的事件白名单维持原范围不变**（`motion.py` 动作模板事件模型不引用场景新校验器）。
- 新增 `schemas/audio.py`：`AudioClip`（字段与 `scene_audio_clips` 列一一对应）、`AudioTrackView`（`scene_id, exists, revision, clips: list[AudioClip], duration_hint_us`）、`SaveAudioTrackRequest`（`base_revision: int ge=0, command_id, clips: list[AudioClipInput]（含 label/track_lane/start_us/source_offset_sample/sample_count/sample_rate/volume/muted/asset_id/asset_revision/clip_instance_id 可选）, on_remove_anchor: Literal['reject','unanchor_to_absolute'] = 'reject'`）、`SaveAudioTrackResult`（对齐字幕轨 `SaveSubtitleTrackResult` 字段命名：`audio_track` 或 `track`——实施时与 `subtitle.py` 命名风格保持一致并固定）、`AudioTrackSnapshotStatusResponse`、`AudioMetaView`（`asset_id, asset_revision, format: 'wav'|'mp3', mime_type, duration_us, duration_num, duration_den, total_samples, sample_rate, channels, bit_rate: int|null, waveform_peaks: list[float]|null, waveform_source: 'backend_pcm'|'browser_decode'`）、TTS/Alignment 请求响应与适配器状态模型（`TTSRequest`、`TTSResponse`、`AlignmentRequest`、`AlignmentResponse`、`AudioAdaptersStatusResponse`）。ID 前缀/命令幂等格式遵循既有 `ID_PATTERN` 与 `COMMAND_ID_PATTERN` 风格。

### 3.2 纯内核（不访问 DB、不修改输入）
- `core/audio_inspect.py`：
  - `inspect_wav_bytes(data: bytes, waveform_buckets: int = 128) -> WavInspection`：标准库 `wave` 校验 PCM（`comptype == 'NONE'`），支持 sampwidth 1/2/3/4；精确 `sample_rate/channels/total_samples` 与分桶真实峰值 `[0,1]`（`waveform_peaks` 长度 = `min(bucket_count, max(1, total_frames))` 桶；空 PCM 帧流拒绝为损坏音频）；内存/CPU 按桶步长聚合而非逐样本对象列表。
  - `inspect_mp3_bytes(data: bytes) -> Mp3Inspection`：跳过 ID3v2（解析 SyncSafe size，容错 0 长度保护）、纯 Python 帧头表、Xing/Info/VBRI 帧数或逐帧精确扫描；校验至少 1 个完整有效音频帧且末尾不残留半个帧（允许 ID3v1 128 字节尾标签与末尾填充 0 字节的常见规则需明确：仅允许 ID3v1 合法尾标签，截断半个音频帧判损坏 `AUDIO_FILE_CORRUPT`）；计算 `total_samples/sample_rate/channels/bit_rate/duration_us`。
  - 统一入口 `inspect_audio_bytes(data, filename)`：按真实扩展名与内容魔数双重校验（`.wav` 必须 RIFF/WAVE，`.mp3` 必须有效 MPEG 帧；扩展名与真实格式不符时明确报 `AUDIO_FORMAT_MISMATCH` 或按真实格式接受但校验严格——规定：扩展名 `.wav`/`.mp3` 之外的文件拒绝 `AUDIO_EXTENSION_UNSUPPORTED`；扩展名为 `.wav` 但内容非 WAV 报 `AUDIO_FORMAT_MISMATCH`；`.mp3` 内容非有效 MP3 报 `AUDIO_FORMAT_MISMATCH`；格式正确但帧截断/头损坏报 `AUDIO_FILE_CORRUPT`）。
- `core/audio_timeline.py`：
  - `validate_audio_clips_pure(clips, source_total_samples, source_sample_rates)`：校验 `start_us>=0`、`sample_rate` 与源版本一致、`source_offset_sample>=0`、`sample_count>0`、`source_offset_sample+sample_count<=total_samples`（越界抛 `AUDIO_CLIP_RANGE_INVALID` 422）、同 `(scene_id, track_lane)` 上按区间 `[start_us, start_us+duration_us)` 精确微秒检测硬重叠（同 lane 重叠抛 `AUDIO_CLIP_OVERLAP_CONFLICT` category=`conflict` HTTP 409 并带冲突片段 id 对列表，建议放不同 `track_lane`）。
- `core/timeline_eval.py` 扩展：
  - `resolve_event_bounds_us(ev, fps_num, fps_den, audio_anchor_starts_us=None)`：按 2.2 公式解析 `absolute`/`audio_relative`，与字幕 `resolve_cue_bounds_us` 同规则同错误码。
  - `validate_scene_timeline_events(..., audio_anchor_starts_us: Mapping[str, int] | None = None)`：开放 5 类事件；`lip_sync` 要求目标存在（否则 `TIMELINE_TARGET_NOT_FOUND` 422）且为 `character_instance`（否则 `TIMELINE_TARGET_TYPE_MISMATCH` 422）且 `channel=='lip_sync'`；所有事件用解析后的绝对微秒 `MicrosecondSpan` 构造重叠项检测硬/软重叠（`audio_relative` 锚点在保存场景时间轴时必须能在给定映射中解析，解析失败 409 `AUDIO_ANCHOR_UNRESOLVED` 零写入）。
  - `evaluate_timeline_at(..., audio_anchor_starts_us: Mapping[str, int] | None = None)`：`TimelineEvaluationResult` 新增 `visemes: list[EvaluatedVisemeState] = Field(default_factory=list)`（`EvaluatedVisemeState{node_id: str, viseme: VisemeName}`）。对**至少有一个 `lip_sync` 事件指向**的角色实例节点输出当前 viseme：活跃 `lip_sync` 事件按 `(-priority, -start, id)` 选 winner 取 `params.viseme`，无活跃事件时回落 **`'REST'`**（嘴型属说话状态而非运动终值，不说话闭合嘴部）；没有 `lip_sync` 事件的角色节点不进入 `visemes`。`absolute` 事件与 `motion/expression/camera` 行为与阶段 3/4 100% 一致（旧 `timeline_eval_vectors.json` 零改动全通过）。
  - `apply_viseme_overrides(components, viseme)` 纯函数：`viseme is None` 时深拷贝原样返回；收集 `c.viseme is not None` 的部件集合 `tagged`，空集合则可见性不变；若存在匹配 `viseme` 的部件则显示所有匹配项并隐藏其余 `tagged` 项；无匹配时回落显示 `viseme=='REST'` 项并隐藏其余 `tagged` 项；若连 `REST` 也无则全部 `tagged` 部件保持原可见性（防止无嘴型映射角色画面嘴部凭空消失）。无 `viseme` 标签部件永不受影响。
- `renderers/scene_ir.py`：`compile_scene_ir` 把已有的 `audio_anchor_starts_us` 参数同时传给 `validate_scene_timeline_events` 和 `evaluate_timeline_at`，并按 `evaluated.visemes` 对对应 `character_instance` 的部件在 `apply_expression_overrides` 之后再应用 `apply_viseme_overrides`。`RenderNode` Schema 字段零新增，无 `lip_sync` 或无 `viseme` 标签时 IR 输出与阶段 4 完全一致。
- `core/audio_adapters.py`：`TTSAdapter` / `AlignmentAdapter` Protocol、默认关闭配置 `AudioAdapterConfig{enabled: bool = False, provider: Literal['qwen3_tts','indextts2','whisperx'] | str, device: Literal['cpu','cuda','auto'] = 'cpu', model_dir: str | None = None}`、内存 `InMemoryMockTTSAdapter` / `InMemoryMockAlignmentAdapter`（返回 `mock=True`、请求时长/字数确定的可预测元数据，不读写文件）与禁用实现 `DisabledTTSAdapter` / `DisabledAlignmentAdapter`（调用即抛 `MODEL_FEATURE_NOT_CONFIGURED`，即使 `enabled=True` 因未实现真实推理器也抛 `MODEL_FEATURE_NOT_CONFIGURED` 或 `MODEL_FEATURE_NOT_IMPLEMENTED` 明确不执行推理）。

### 3.3 后端服务与 API
- `backend/app/services/audio_service.py`（音频素材）：
  - 扩展名 `.wav`（MIME `audio/wav`）与 `.mp3`（MIME `audio/mpeg`），上传上限 **200MB**，文件名清洗与防路径穿越规则同 `asset_service`。
  - 导入走 `asset_service` 相同的账本 pending→同盘原子 rename→单事务写 `assets`/`asset_revisions` 协议（物理路径 `assets/audio/`），`asset_revisions` 写 `duration_us/sample_rate/channels`；不可变版本、`asset_service` 的版本列表/元数据修改/完整性检测/引用查询**直接复用**（因共用 `assets`/`asset_revisions` 表）。删除保护复用 `asset_service.remove_asset`（若其内部对 `image` 有额外假设导致音频无法走通，在 `audio_service` 实现复用 `asset_references` 检查且**不删除 `assets/` 下物理文件**的软移除接口，方案与测试以实际行为为准，优先扩展 `asset_service` 白名单放行 `asset_type='audio'` 的最小分支并实测图片测试零回归）。
  - 音频元数据接口 `GET .../assets/{asset_id}/audio-meta?asset_revision=`（默认当前版本）读钉住版本二进制做真实解析返回 `AudioMetaView`（结果按 `(sha256, asset_revision)` 进程内小 LRU 缓存，上限 32 项）。
- `backend/app/services/audio_track_service.py`（音频轨，逐行对齐 `subtitle_service` 的事务与快照模式）：
  - `GET /api/v1/projects/{pid}/scenes/{sid}/audio-track` 返回 `AudioTrackView`（不存在时 `exists=false, revision=0, clips=[]`）。
  - `PUT .../scenes/{sid}/audio-track`：校验场景存在；校验每个片段钉住的 `(asset_id, asset_revision)` 存在、`asset_type='audio'`、`sample_rate` 匹配并读取 `asset_revisions` 真实总采样帧数（由音频元数据解析得到）；服务端派生精确 `duration_us`；执行纯校验（lane 重叠 409、裁剪越界 422）；处理被移除片段的引用（字幕 `audio_relative` cue 与时间轴 `audio_relative` 事件的 `audio_clip_instance_id`）：
    - `on_remove_anchor='reject'`（默认）：存在引用 → 409 `AUDIO_CLIP_IN_USE`（details 含 `clip_instance_id`、`subtitle_cue_ids`、`timeline_event_ids`），事务零写入。
    - `on_remove_anchor='unanchor_to_absolute'`：同事务把引用这些被删片段的字幕 cue 与时间轴事件的 `anchor` 改为 `AudioAnchor(anchor_mode='absolute')`，**绝对时间区间保持解析前的值不变**（字幕：`anchor_base_us` 保留为新的绝对 `span.start_us`（`mode='microsecond'` 时原样保留精确起止，若是 frame span 先精确转微秒保持区间不变）；事件同理将解析后绝对 `start_us` 写入新 `MicrosecondSpan`），保证解锚前后相同 `time_us` 下字幕激活与事件求值结果完全一致。
  - 乐观锁 `base_revision` 不符抛 `REVISION_CONFLICT`（409）；`command_id` 幂等重放返回首次保存结果且不重复推进 revision（与字幕轨/时间轴幂等表机制一致）；音频片段引用写入 `asset_references`（`source_type='timeline_audio'`, `source_id=clip_instance_id`, `ref_role='audio_clip'`, `target_asset_id/asset_revision`）并清理该场景不再存在的片段引用；revision 推进后写 `scenes/<sid>.audio.json` 快照并更新 `json_snapshots`（`object_type='scene_audio'`, `object_id=scene_id`），快照失败时 SQLite 事实数据保留且响应如实 `snapshot_synced=False`，提供快照状态与重试接口（路径风格同 `subtitles`：`GET .../audio-track/snapshot-status`、`POST .../audio-track/retry-snapshot`——实施时以 `api/v1/subtitles.py` 实际路由尾段名称为准并在文档写明）。
  - 项目关闭/重开、备份、恢复、另存为、自动保存与缺失检测集成：因数据在 `project.sqlite3` 新表与 `assets/audio/` 二进制及 `scenes/<sid>.audio.json` 快照中，检查 `backup_service` / `scene_snapshot_service` / 项目快照打包是否按目录或白名单枚举表与文件——若是白名单枚举则补充 `scene_audio_tracks`/`scene_audio_clips`/`scene_audio` 与 `assets/audio/`（最小改动点实施时核实并在文档列出）；恢复后音频轨 revision 与片段完整保留。
- 时间轴与字幕服务的真实锚点解析接入：
  - `scene_service.preview_ir_saved`：从当前场景 `scene_audio_clips` 表构建 `anchor_map={clip_instance_id: start_us}` 传给 `compile_scene_ir`（DB < 6 时传空）；`preview_ir_draft`：先以该场景 DB 片段表构建基础 `anchor_map`，再叠加请求体 `audio_anchor_starts_us` 显式项（显式项优先，兼容阶段 4 内存映射用法），并把合并后的 map 传入 `validate_scene_timeline_events` 与 `compile_scene_ir`。
  - `motion_service` 保存场景时间轴（`save_scene_timeline`）：保存校验时从 `scene_audio_clips` 构建 `anchor_map` 传入 `validate_scene_timeline_events` 与 `soft_overlap_conflicts`（因此引用不存在或已删除音频片段的 `audio_relative` 事件 409 拒绝零写入）；时间轴 GET 读回解析纯读取兼容。
  - `subtitle_service`（保存校验与预检/求值处）：当请求未提供 `audio_anchor_starts_us` 中某 `clip_instance_id` 时，用当前场景 `scene_audio_clips` 的真实片段 `start_us` 自动补齐（显式传入优先）；保留阶段 4「保存时允许暂时未映射锚点、预览/预检报未解析警告」语义不变，但一旦场景中存在对应 `clip_instance_id` 的真实音频片段即自动精确解析（**关闭重开项目后依然有效，无需 UI 内存重填**）。字幕预检的锚点就绪判定在有真实片段时 `ready=true`（前提无重叠等其他硬阻断）。
- `backend/app/api/v1/audio.py` 与适配器状态路由（挂载进 `main.py`）：
  - `POST /api/v1/projects/{project_id}/assets/import-audio`（multipart `file`）
  - `GET /api/v1/projects/{project_id}/assets/{asset_id}/audio-meta`
  - `GET/PUT /api/v1/projects/{project_id}/scenes/{scene_id}/audio-track` 与快照状态/重试路由
  - `GET /api/v1/audio-adapters`：返回 TTS 与 Alignment 两个适配器描述、`enabled=false`、`status_message='模型功能尚未配置'`、支持参数契约说明。
  - `POST /api/v1/audio-adapters/tts`、`POST /api/v1/audio-adapters/alignment`：先经 Pydantic Schema 校验（非法参数 HTTP **422**），参数合法时调用 `DisabledTTSAdapter`/`DisabledAlignmentAdapter` 抛 `MODEL_FEATURE_NOT_CONFIGURED`（HTTP **503**，消息含「模型功能尚未配置」），零子进程、零网络、零文件产出。

### 3.4 角色部件 `viseme` 贯通与前端纯 TS 镜像
- `CharacterComponent` 加 `viseme` 后同步修改 `character_repo.py` 的部件 INSERT 列与 SELECT 映射、`character_service.py` 的 row→model 映射（旧库迁移前无该列或迁移后 NULL 均安全处理为 `None`），以及角色 JSON 快照（`CharacterDefinition` 自动包含 `viseme`）与 `apply_expression_overrides`（`model_copy(deep=True)` 自动保留 `viseme`）。角色部件创建/更新请求 Schema 若使用独立 DTO（查 `schemas/character.py`）也补上可选 `viseme` 字段。
- `frontend/src/modules/motion/sceneEvalModel.ts` 同步扩展 `evaluateTimelineAt`（可选 `audioAnchorStartsUs` 参数、返回 `visemes` 字段、`audio_relative` 解析同 2.2 公式）与 `validateSceneTimelineClient`（可选 `audioAnchorStartsUs` 参数、允许 `lip_sync` 与合法 `audio_relative`），`applyVisemeOverrides` 同步实现；旧向量 `timeline_eval_vectors.json` 与 `scene_eval_vectors.json` 不改，另新增共享向量文件 `contracts/vectors/audio_timeline_vectors.json`（Python 与 Node 双端共同读取逐条对拍，至少 8 条向量覆盖微秒/帧跨度、正/负 offset、未解析 clip、重叠 priority、REST 回落、视素部件显隐与 REST 兜底）。注意 `stage3Vectors.test.ts` 为既有测试文件，不修改它，新建独立 `audioVectors.test.ts` 承载新向量测试。
- 新增前端纯函数 `computePeakBuckets(channels: ArrayLike<number>[], bucketCount: number): number[]`（多声道取最大幅度或平均能量峰值——规定每帧取各声道绝对值最大值再分桶取最大值，结果 `[0,1]`）放在 `frontend/src/modules/audio/audioWaveformModel.ts` 并在 `audioVectors.test.ts` 或独立 `.test.ts` 中单测。

## 4. 前端功能设计（5-T4）

1. **素材库页**（`AssetLibraryPage.tsx`，additive 小改）：类型筛选加「音频」选项（`asset_type='audio'`）；新增「导入音频」按钮（`data-testid="asset-import-audio-btn"` 与隐藏 `<input type="file" accept=".wav,.mp3" data-testid="asset-import-audio-input">`）；音频行显示格式/时长/采样率/声道，提供「试听与波形」按钮打开弹窗（`data-testid="audio-preview-modal"`）：调 `audio-meta` 拿时长/采样率/声道，用 `fetch(.../content?asset_revision=...)` 拿 ArrayBuffer 经 `AudioContext.decodeAudioData` 真实解码；WAV 直接画后端 `waveform_peaks`（`audio-waveform-canvas`），MP3 用解码后 PCM `computePeakBuckets` 画真实峰值并标注「浏览器 PCM 解码波形」；提供播放（`audio-play-btn`）、暂停（`audio-pause-btn`）、停止（`audio-stop-btn`）与解码采样数/峰值非零状态文本（`audio-decode-info`，E2E 可断言真实解码样本数与峰值大于 0）。
2. **角色装配页**（`CharacterAssemblyPage.tsx` additive）：`PART_TYPE_PRESETS` 追加 `{ value: 'mouth', label: '嘴巴', part_type: 'mouth' }`（原 5 项顺序不变）；部件属性面板新增「视素标签（viseme）」Select（`data-testid="part-viseme-select"`，选项 `无 / REST / A / E / I / O / U / MBP / FV`），保存角色时把 `viseme` 写入部件（`无` 传 `null`）。
3. **动作与表情页**（`MotionExpressionPage.tsx` + 新文件 `AudioTrackTab.tsx`）：
   - 现有 4 个子标签顺序与文字不变，末尾追加第 5 个 tab `{ key: 'audio', label: '音频轨' }`（`data-testid="subtab-audio"` 或 AntD 标准 tab `audio`）。顶部 dirty 守卫与三选对话框复用页面既有 `SubEditorHandle` 协议（`audioTrackScope(sceneId)` 独立撤销作用域）。
   - 片段编辑表：添加音频片段（下拉选素材库 `asset_type='audio'` 资产，选定后调 `audio-meta` 取 `sample_rate` 与 `total_samples` 初始化 `source_offset_sample=0, sample_count=total_samples`），字段：标签、轨道 lane（0–15）、起点 `start_us`、源裁剪起点 `source_offset_sample`（采样索引）、播放采样数 `sample_count`、音量（0–2）、静音开关、删除按钮；派生时长实时只读显示（由 `sample_count` 精确计算微秒）；底部 `保存音频轨`（`data-testid="audio-track-save-btn"`）、`撤销`（`audio-track-undo-btn`）、`重做`（`audio-track-redo-btn`）。
   - 波形时间轴面板（`data-testid="audio-track-timeline"`）：横向时间刻度（0 到 `max(duration_us, max_clip_end_us)`），每个 lane 一行轨道条，片段色块（`data-testid="audio-clip-block"`，`data-clip-id`）按 `start_us` 与 `duration_us` 比例定位，块内嵌 canvas 绘制真实峰值波形（按 `(asset_id, asset_revision)` 缓存解码 peaks；未解码完成时色块显示「解码波形中…」加载态，绝不画随机假波形）。点击色块选中并在右侧/上方表单编辑精确参数；删除按钮调用后端保存（删片段时默认 `reject`，遇 409 `AUDIO_CLIP_IN_USE` 弹窗展示引用它的字幕 cue/事件 id 列表并提供「解锚为当前绝对时间后删除」（`audio-track-unanchor-delete-btn`）与「取消」按钮）。
   - 冲突与错误处理：409 `AUDIO_CLIP_OVERLAP_CONFLICT` 显示重叠弹窗（`audio-overlap-modal` 含冲突片段 id）；409 `REVISION_CONFLICT` 显示乐观锁三选弹窗（与字幕轨一致：「加载服务端最新 / 放弃本地修改并重新加载（保持既有三选语义对齐页面现有冲突弹窗组件）」——直接复用 `MotionExpressionPage` 或 `SubtitleTrackTab` 中已测过的冲突三选 Modal 组件/文案结构，确保 E2E 可选「加载服务端」或「放弃本地」）；快照导出失败提示「JSON 快照导出失败，可重试」（不假装成功）。
   - **有声同步合成预览播放器**（`data-testid="audio-sync-preview-player"`，复用 `ScenePreviewKonva` 渲染后端 `preview-ir`）：
     - 控件：播放（`sync-preview-play-btn`）、暂停（`sync-preview-pause-btn`）、停止（`sync-preview-stop-btn`）、循环开关（`sync-preview-loop-switch`）、时间游标/滑块与时间微秒显示（`sync-preview-time-us`）、音量主控与静音、当前时刻激活字幕文本（`sync-preview-active-subtitles`）与角色当前视素（`sync-preview-visemes`）只读显示。
     - 音频主时钟：用户点击播放（浏览器手势解锁）时创建或 `resume()` `AudioContext`；以 `baseTimeUs`（当前预览游标整数微秒）和 `ctxStartTime = audioCtx.currentTime` 计算主时钟 `currentTimeUs = Math.round((audioCtx.currentTime - ctxStartTime) * 1e6) + baseTimeUs`（每次 rAF 只四舍五入一次，无浮点累加）；若无可用 `AudioContext` 则回退 `performance.now()` 增量（与现有预览播放一致）。
     - 音频片段调度：维护当前正在播放的 source 节点 Map；每次开始/恢复/seek 时，对每个 `muted=false` 且与 `[currentTimeUs, previewEndUs)` 有交集的片段计算交叠起点 `clipLocalOffsetSec`（源内偏移 = `(source_offset_sample + elapsed_in_clip_us * sample_rate / 1_000_000)`，只算一次精确微秒）与持续时长，创建 `AudioBufferSourceNode`（已解码缓存的 `AudioBuffer`）→ `GainNode(volume)` → `AudioContext.destination`，`src.start(when, offsetSec, durSec)` 精确调度；暂停/停止/seek/循环回卷/组件卸载/切换标签页隐藏时**全部 `stop()` 并 `disconnect()` 旧节点**，杜绝叠音泄漏。
     - 画面同步：播放 rAF 中按节流的频率（例如每 60–80ms 或 `previewTimeUs` 变化间隔）调用 `POST /api/v1/projects/{pid}/scenes/preview-ir`（携带当前场景定义、`timeline_events` 草稿、字幕轨 `subtitle_cues` 草稿、`audio_anchor_starts_us` 当前场景片段映射）获取后端编译 IR 并渲染到 `ScenePreviewKonva`（过期响应按请求序号丢弃防止乱序闪烁），同时本地 TS `evaluateTimelineAt` 直接给出每帧精确 `visemes` 与当前激活字幕用于信息面板。停止时游标归 0、暂停时游标冻结。所有预览均只读，不修改场景/时间轴/音频轨草稿、不新增 dirty。
   - 字幕轨 `SubtitleTrackTab.tsx` 最小增强：`audio_relative` 行在保留原 `subtitle-anchor-*` 输入框与手动映射行基础上，增加一个「绑定场景音频片段」下拉（`data-testid="subtitle-bind-audio-clip-select"`），选项来自当前场景音频轨片段（显示片段 label 与实际 `start_us`），选中后自动把对应 cue 的 `audio_clip_instance_id` 填入本地草稿（保存后后端自动用真实片段起点解析，无需手填 `start_us`）。
4. **场景时间轴标签**（`MotionExpressionPage.tsx`）：
   - 事件类型下拉新增 `lip_sync`（仅目标可选 `character_instance` 节点，channel 固定 `'lip_sync'`，参数编辑提供 `viseme` 8 选 1 下拉 `lip-sync-viseme-select`）；客户端 `validateSceneTimelineClient` 与服务端一致。
   - 事件锚点模式支持选 `absolute` / `audio_relative`（控件 `data-testid="event-anchor-mode-select"`、`event-anchor-clip-select` 从当前场景音频片段下拉选实例、`event-anchor-offset-us-input` 整数微秒偏移；选 `audio_relative` 时编辑 `anchor.offset_us` 与时长，保存时把当前场景音频片段 `anchor_map` 一并传服务端）。
   - 音频适配器状态卡（在音频轨页内）：`data-testid="audio-adapter-status-card"`，加载 `GET /api/v1/audio-adapters` 显示「TTS：接口预留 · 模型功能尚未配置」「强制对齐：接口预留 · 模型功能尚未配置」真实接口返回值（无假生成按钮）。

## 5. 既有测试修改白名单（提前锁定，除此之外零改动）

### 5.1 后端既有测试白名单（共 7 个文件，只允许下列机械适配）
新增 `0006_audio.sql` 使 `LATEST_PROJECT_DB_VERSION` 5→6，并开放场景时间轴 `lip_sync` 与 `audio_relative`：
1. `backend/tests/test_stage2_t1_core.py`：仅 L276 `assert LATEST_PROJECT_DB_VERSION == 5` → `== 6`。
2. `backend/tests/test_stage3_t1_core.py`：仅 L141 `opened.db_schema_version == 5`、L142 `LATEST_PROJECT_DB_VERSION == 5`、L144 `current_db_version(...) == 5`、L178 `body["db_schema_version"] == 5`、L228 `apply_migrations(...) == 5` 中的 DB 版本字面量 `5` → `6`（L179 `project.schema_version == 1 and revision == 5` 与 L421 坐标 `== 5` 等非 DB 版本数字**严禁改动**）；仅 L263 `test_g_timeline_schema_rejects_lipsync_audio_anchor_and_duplicate_ids` 内 L272–277 两处 `lip_sync`/`audio_relative` `pytest.raises(ValidationError)` 改为正向通过断言并补新负断言（`lip_sync` 非 `'lip_sync'` channel 拒绝、`audio_relative` 缺 `audio_clip_instance_id` 拒绝），L278–279 重复 id 拒绝断言原样保留。
3. `backend/tests/test_stage3_motion.py`：仅 L600 `db_ver == 5`、L661 `schema_migrations MAX(version) == 5` 两处 DB 版本 `5` → `6`；仅 L323–325「lip_sync 与 audio_relative 拒绝」三行块改为：先读当前时间轴 revision，再验证合法 `lip_sync`（角色实例目标）可保存成功（200），并验证负边界仍被拒绝——`lip_sync` 目标为道具仍 422（`TIMELINE_TARGET_TYPE_MISMATCH`）、`motion` 的 `audio_relative` 指向不存在的 `aclip_1` 在 DB 映射解析下仍被拒绝（409 `AUDIO_ANCHOR_UNRESOLVED` 或 422，以最终锁定码 409 实测）。断言数量只增不减。
4. `backend/tests/test_stage1b_static_and_legacy_migration.py`：仅故障注入测试中的注入文件名/目录名 `0006` → `0007`（`migs_with_bad_0007`、`0007_fault_injection.sql`、注释与断言提示字符串中的 `0006` → `0007`），并可加 `assert "scene_audio_tracks" not in tables and "scene_audio_clips" not in tables` 强化批原子回滚验证；`LATEST_PROJECT_DB_VERSION` 符号引用不动。
5. `backend/tests/test_stage4_t1_core.py`：仅 DB 版本断言 L167、L169、L170、L171、L206、L207 的 `== 5` → `== 6`（L512 字形数 `== 5`、L520 `to_char == 5` 等非 DB 版本数字严禁改动）。
6. `backend/tests/test_stage4_api.py`：仅 DB 版本断言 L853、L854、L874、L898（含 L898 附近同测试块内若有 `db_schema_version == 5`/`== 6` 迁移后版本字面量）中的 DB 版本 `5` → `6`；L864–868 未标记迁移注入文件名 `0006_untagged_ok.sql` → `0007_untagged_ok.sql`、`0007_untagged_bad.sql` → `0008_untagged_bad.sql`，对应 `current_db_version == 6` → `== 7` 及注释同步；仅 `test_t5_gap_closure_...` 中 L1009 注释及断言「lip_sync/audio_relative 422」改为新边界验证（合法 `lip_sync` 角色目标保存/预览通过；`lip_sync` 非角色目标 422；`audio_relative` 指向不存在片段时预览/保存 409 `AUDIO_ANCHOR_UNRESOLVED`）。
7. `backend/tests/test_stage4_persistence.py`：仅 L278 与 L1019 两处 `current_db_version(...) == 5` → `== 6`（L996 `monkeypatch.setattr(ps_mod, "LATEST_PROJECT_DB_VERSION", 4)` 为 mock 假设常量不动）。

除上述 7 个文件外，其他后端测试文件（含 `test_stage1b_migration.py`、`test_stage2_characters.py`、`test_stage3_motion.py` 其余行等）**零改动**；若实施中发现其他旧断言因 DB v6 机械失败，必须先核实确为 DB 版本字面量并补记到方案附录说明后再改，且绝不放宽业务逻辑校验。`0001`–`0005` SQL 零改动。

### 5.2 前端与契约零改动基线
- `navConfig.ts`（含 `LEFT_NAV_ITEMS` 与 `WORKSPACE_NAV_ITEMS`）、`workspaceModel.test.ts`、`stage2Nav.test.ts`、`stage3Nav.test.ts`、`stage3Vectors.test.ts`、`characterDraftModel.test.ts`、`characterPartModel.test.ts`（若存在，实施前 `Glob` 列出全部 `frontend/src/**/*.test.ts` 并记录哈希）等全部既有 `.test.ts` **零改动**（`test:core` 通过测试数只增不减，当前基线 Node 60、pytest 161）。`contracts/vectors/timeline_eval_vectors.json` 与 `scene_eval_vectors.json` 零改动。`scopeHistory.ts` 仅允许追加新作用域函数（如 `audioTrackScope`），已有函数体零改动。

## 6. 实施拆分与门禁（严格 5-T1 → 5-T5 顺序）

1. **5-T1**：方案锁定 commit（仅含本方案，单独提交 `docs(stage5): 锁定阶段5实施与验收方案（A-K与白名单）`）；`0006_audio.sql`、`LATEST_PROJECT_DB_VERSION=6`、7 个白名单文件机械适配；`VisemeName`/`CharacterComponent.viseme`/`LipSyncTimelineEvent`/`motion.py` 校验开放与 Schema 导出；`core/audio_inspect.py`、`core/audio_timeline.py`、`core/audio_adapters.py`、`timeline_eval.py` 与 `scene_ir.py` 纯内核扩展；`sceneEvalModel.ts` TS 镜像与 `audioVectors.test.ts`、共享 `audio_timeline_vectors.json`；新增 `test_stage5_t1_core.py`（纯内核、解析、求值、向量、视素、适配器 Mock 与禁用契约、迁移与 FK）。门禁：新增单测 + 全量 pytest 全绿 + Schema 导出测试绿 + 前端 `tsc --noEmit` 与 `npm run test:core` 全绿 → 本地 commit 后进入 5-T2。
2. **5-T2**：音频导入服务与路由、音频元数据/波形接口、`/content` 对音频的版本钉住与 Range 实测（若 Starlette `FileResponse` 不满足 206 Range 则显式实现 Range 支持 206/416）；音频轨服务与路由（CRUD、乐观锁、幂等、重叠与裁剪越界、删除引用保护 reject/unanchor_to_absolute、片段引用登记、快照导出/状态/重试）；`motion_service` 保存时间轴与 `scene_service`/`subtitle_service` 预览及预检的真实音频锚点自动合并。新增 `test_stage5_t2_audio_api.py`。门禁：全量 pytest 全绿 → 本地 commit 后进入 5-T3。
3. **5-T3**：`character_repo`/`character_service` 部件 `viseme` 列读写与角色快照/引用保护/CRUD 贯通；`GET /api/v1/audio-adapters` 与 `POST /api/v1/audio-adapters/tts|alignment` 禁用守卫 API；备份/恢复/另存/项目关开重开对音频表与 `assets/audio/` 与 JSON 快照完整集成核验（若白名单枚举缺失则最小补齐）；快照导出故障注入、损坏 MP3/WAV、超 200MB/格式不符、解锚前后求值一致性等边界测试补齐。新增 `test_stage5_t3_integration.py`。门禁：全量 pytest 全绿 → 本地 commit 后进入 5-T4。
4. **5-T4**：前端素材库音频导入/元数据/试听与波形、角色装配 mouth 预设与视素标签、动作与表情第 5 子标签「音频轨」（编辑/波形轨道/撤销栈/冲突三选/引用解锚弹窗/TTS 适配器状态卡/有声同步合成播放器）与场景时间轴 `lip_sync`/`audio_relative` 编辑、字幕轨真实音频片段绑定下拉。门禁：`tsc --noEmit` 0 错、`npm run test:core` 全绿、`npm run build`（`vite build`）成功、全量 pytest 仍全绿 → 本地 commit 后进入 5-T5。
5. **5-T5**：统一全量验收——五步门禁在最终 HEAD 重跑；性能基准 `backend/scripts/benchmark_stage5.py` 输出 `docs/stage-reports/5-benchmark-raw.json`；真实 Chrome CDP E2E `scripts/run_stage5_e2e.ps1` + `scripts/stage5_e2e_cdp.mjs`（独立端口与临时 `DVDS_HOME`，结束清理临时进程与目录，截图入 `docs/stage-reports/screenshots-5/`，原始结果入 `docs/stage-reports/5-e2e-raw.json`，失败留 `99_e2e_failure.png`），人工查看至少 4 张关键截图；更新 `README.md` 与 `docs/`（`architecture.md`、`modules.md`、`api.md`、`data-schema.md`、`animation-dsl.md`、`development.md`、`tech-debt.md`，明确 2.1 音频库技术栈口径差异与 Trae 精简 ffmpeg 无 MP3 解码器事实、外部完整 FFmpeg 留阶段 7 的边界）；写 `docs/stage-reports/5.md` 并脚本校验 61 个编号与三态值精确一致 → 本地 commit → `present_files` 交付 → 停下等用户验收。

## 7. 验收标准（A–K 编号子项，共 61 点）

> 计数口径说明：编号子项共 **A:5、B:7、C:5、D:7、E:7、F:6、G:5、H:5、I:6、J:4、K:4 = 61 个编号核对点**，无额外套外子项。严禁把「部分通过」或「间接覆盖」标为「已实测通过」。

### A. 数据库迁移、版本与基线保护（5 项）
- **A.1** 新建项目 `schema_migrations` 最大版本为 **6**（`LATEST_PROJECT_DB_VERSION == 6`），业务 `schema_version` 与 `project.json` 仍为 **1**；`0006_audio.sql` 建立 `scene_audio_tracks`、`scene_audio_clips`（含 `asset_revisions(asset_id, asset_revision)` 复合 FK 与 `UNIQUE(scene_id, clip_instance_id)`），`character_components` 新增可空列 `viseme`；迁移后 `PRAGMA foreign_key_check` 为空、`PRAGMA integrity_check` 为 `'ok'`、`foreign_keys` PRAGMA 为 `1`。`0001`–`0005` SQL 自 `e934ba3` 起零字节改动。
- **A.2** 阶段 4 及更早版本项目库（v5）打开时自动备份（`backup_pre_migrate_*.sqlite3` 生成且备份自身 `integrity_check='ok'`）并迁移到 DB v6，原 `scenes`/`scene_timelines`/`subtitle_cues`/`character_components` 数据逐行保留、`viseme` 全为 `NULL`、业务 `schema_version=1`；`project.json` 无 DB 版本覆盖写坏。
- **A.3** 故障注入验证：`v1` 或 `v5` 批迁移在追加的 `0007_fault_injection.sql` 失败时整批回滚，不残留 `scene_audio_clips`/`scene_audio_tracks`/`partial_junk_table` 与 `schema_migrations` 半升级版本，迁移前保护备份完整，异常退出后项目可用正式路径重开并升级成功。
- **A.4** 无 `lip_sync` 事件或角色部件无 `viseme` 标签的场景，`compile_scene_ir` 与 `evaluate_timeline_at` 对阶段 3/4 全部旧向量（`scene_eval_vectors.json`、`timeline_eval_vectors.json`）求值结果逐字段一致，`RenderNode` 字段集合未增删。
- **A.5** 白名单 7 个后端测试文件之外的 1A/1B/2/3/4 测试文件、`0001`–`0005` SQL、`navConfig.ts`、全部既有前端 `.test.ts`、`timeline_eval_vectors.json` 与 `scene_eval_vectors.json` 相对 `e934ba3` 零改动；白名单 7 文件 diff 严格限于 5.1 节列明位置（交付报告逐文件给出 `git diff --stat` 与 diff 摘要，并用脚本核验 diff 行不含白名单外断言放宽）。

### B. WAV/MP3 音频导入与元数据事实源（7 项）
- **B.1** WAV 导入实测：用 Python 生成真实 PCM WAV（48kHz 立体声 16-bit 1.5 秒正弦波，以及 44.1kHz 单声道 8-bit、24-bit 样本宽度），经 `POST /assets/import-audio` 导入返回 200，`asset_type='audio'`、`mime_type='audio/wav'`，`asset_revisions` 记录正确 `sample_rate`、`channels`、`duration_us` 与文件 sha256；`assets/audio/` 下物理文件存在且 sha256 一致。
- **B.2** WAV 元数据接口 `GET .../audio-meta` 返回 `format='wav'`、`waveform_source='backend_pcm'`、`waveform_peaks` 长度等于请求桶数（默认 128）且所有值在 `[0,1]`、非静音文件最大峰值 > 0.5、静音全零 WAV 峰值全为 0；`duration_num/duration_den` 精确分数满足 `Fraction(num, den) == Fraction(total_samples*10**6, sample_rate)`（约分前精确分数比），`total_samples` 精确等于 WAV 帧数（48000*1.5=72000）。
- **B.3** MP3 导入与元数据：纯 Python 测试构造真实合法 MPEG-1 Layer III 帧序列（CBR 无 Xing 头、多帧连续）、带 Xing/Info VBR 帧数头与前置 ID3v2 标签的流，导入后 `asset_type='audio'`、`mime_type='audio/mpeg'`，`audio-meta` 返回 `format='mp3'`、`duration_us` 按精确总采样数公式匹配、`total_samples` 等于帧数 × 每帧采样数、`sample_rate/channels` 与帧头一致；`waveform_peaks` 为 `null` 且 `waveform_source='browser_decode'`（诚实不伪造 PCM 峰值）。
- **B.4** 非法与损坏音频拒绝且零写入：把 PNG 字节改名 `.wav` 与把文本字节改名 `.mp3` 上传返回 400/422（`AUDIO_FORMAT_MISMATCH` 或 4xx 明确码），截断一半帧数据的 `.mp3`、非 PCM（如压缩格式 tag）WAV、截断 RIFF 头 WAV、空文件、扩展名 `.ogg`/`.flac` 上传均明确返回 4xx 错误码（`AUDIO_FILE_CORRUPT`/`AUDIO_FORMAT_UNSUPPORTED`/`AUDIO_EXTENSION_UNSUPPORTED`），失败后 `assets` 表无新行且无残留半导入物理文件。
- **B.5** 不可变版本与版本钉住：对已导入音频调用素材版本替换接口（或音频替换入口）上传新音频生成 `asset_revision=2`（新 `sha256` 与新 `duration_us`），已存在的音频轨片段仍钉在 `asset_revision=1` 且其播放 `sample_rate`/`total_samples` 校验仍按 revision=1 计算；查询 `asset_revision=1` 与 `2` 的 `audio-meta` 各自返回对应版本真实时长。
- **B.6** 进程内元数据 LRU 缓存一致性：同一 `(asset_id, revision)` 第二次请求 `audio-meta` 返回完全一致的字节/数值内容，对物理文件做 sha256 篡改测试（测试后恢复）时完整性检测仍报 `sha256_mismatch`（完整性逻辑不因元数据缓存跳过哈希或文件检查）。
- **B.7** 音频资产在项目导出快照/项目信息中 `asset_type='audio'` 与 `tags` 元数据更新接口（复用 `PATCH /assets/{id}`）正常工作，修改名称/标签不改动二进制版本或 `asset_revisions` 记录。

### C. 音频内容流与浏览器可播放性（5 项）
- **C.1** `GET /assets/{asset_id}/content?asset_revision=N` 对音频返回正确 `media_type`（WAV `audio/wav`、MP3 `audio/mpeg`）、`ETag` 对应内容 sha256，携带匹配 `If-None-Match` 返回 **304**。
- **C.2** 音频 `content` 接口 HTTP Range 支持实测：`Range: bytes=0-99` 返回 **206** 与 `Content-Range: bytes 0-99/<size>`、`Content-Length: 100` 且字节与原文件前 100 字节一致；越界 Range（`bytes=<size+10>-`）返回 **416**（或标准 416 行为）。
- **C.3** 默认取 `asset_revision` 省略时返回当前版本二进制，指定历史版本返回钉住版本二进制，二进制长度与导入字节数完全一致。
- **C.4** 音频物理路径解析受 `resolve_within_root` 沙箱约束，不暴露任意磁盘文件读取接口；不调用任何外部音频进程或网络服务完成解码。
- **C.5** 真实 Chrome 中通过 Web Audio `AudioContext.decodeAudioData` 对导入的 WAV 与 MP3 二进制（若 MP3 测试夹具为纯合成静音/正弦帧头但 payload 非合法 Huffman 压缩数据，必须单独用真实浏览器可解码 MP3 夹具——见 7 节 J/补充夹具说明）完成解码，解码后的 `AudioBuffer.length > 0` 且实际非静音 PCM 样本峰值 > 0（**E2E MP3 可解码夹具说明**：纯 Python 可生成 MPEG 音频帧头但无现成 MP3 编码器；为保证真实 Chrome 能 `decodeAudioData` 成功解码 MP3，先检查本机是否已有任何现成合法 MP3 文件或在 Windows 上用已安装应用/系统组件能编码的真实 MP3；若本机确实无可用真实编码 MP3 文件来源，则 MP3 浏览器解码 E2E 必须如实标为「已实现未实测」并说明原因，不得拿浏览器解码失败的假 MP3 冒充「已实测通过」。WAV 的浏览器解码播放为必测已实测项）。实施前先用只读方式在本机查找常见应用自带的小型测试/提示 `.mp3`（仅限本机存在且不复制进仓库，E2E 时临时读取上传、测试结束不残留第三方版权音频于仓库）确认可用来源。

### D. 音频轨持久化、乐观锁、幂等与采样裁剪精度（7 项）
- **D.1** 音频轨 CRUD：`GET` 不存在时 `exists=false, revision=0, clips=[]`；`PUT` 首次保存 `revision=1` 落 `scene_audio_tracks` 与 `scene_audio_clips` 行并写 `asset_references`（`source_type='timeline_audio'`, `ref_role='audio_clip'`），GET 读回字段逐项一致，不修改场景 `revision` 与时间轴 `revision`。
- **D.2** 采样裁剪事实源与精确时长派生：给定 48kHz 音频片段 `source_offset_sample=800`、`sample_count=2400`，服务端计算 `duration_us` 精确为 `half_up(2400*1_000_000/48000)=50000`，且即使请求体伪造错误 `duration_us` 也以采样事实重算；`source_offset_sample + sample_count > total_samples` 返回 422 `AUDIO_CLIP_RANGE_INVALID` 且零写入。
- **D.3** 同 lane 硬重叠与跨 lane 并行：同 `track_lane` 两个片段区间重叠保存返回 **409 `AUDIO_CLIP_OVERLAP_CONFLICT`**（details 含冲突片段 id）零写入；放到不同 `track_lane`（如 lane 0 与 lane 1）相同时间区间允许保存成功，`track_lane=-1` 或 `>15` 返回 422。
- **D.4** 乐观锁：`base_revision` 落后当前轨 `revision` 保存返回 **409 `REVISION_CONFLICT`**，返回 details 携带服务端当前 `revision`，服务端数据未被覆盖。
- **D.5** 幂等：`command_id` 相同且请求内容一致的重复 `PUT` 返回首次相同 revision 结果且不重复插入行、不重复推进轨 `revision`（与字幕轨幂等语义一致）；`clip_instance_id` 服务端生成稳定唯一或请求指定合法唯一 id。
- **D.6** 独立撤销与重做作用域：前端音频轨本地草稿修改推入独立 `audio_track:<scene_id>` 作用域，撤销/重做正确恢复草稿；清空本作用域不影响 `scene_timeline:<scene_id>`、`subtitle_track:<scene_id>` 和角色装配作用域栈；保存成功或关闭重开项目后撤销栈清空（后端/Node 与 E2E 分别验证对应层）。
- **D.7** 音频轨返回总时长提示 `duration_hint_us` 等于 `max(各片段 start_us+duration_us)`（空轨为 0），且 JSON 序列化中所有 `*_us`/`sample_*` 字段均为 JSON 整数（非浮点）。

### E. 动画/字幕与音频时间关联（`audio_relative` 锚点）（7 项）
- **E.1** 统一解析公式：时间轴 `motion`（或 `text`）事件设 `anchor_mode='audio_relative'`、`audio_clip_instance_id` 指向真实音频片段（`start_us=1_000_000`）、`anchor.offset_us=-100_000`、`span.duration_us=500_000`，解析后绝对区间为 `[900_000, 1_400_000)` 微秒，与字幕 `resolve_cue_bounds_us` 对相同参数求值结果完全一致；`span.start_us` 在 `audio_relative` 下不重复叠加。
- **E.2** 未解析保护：`audio_relative` 事件引用场景中不存在的 `audio_clip_instance_id`（或预览求值未提供该 clip 映射）返回 409 `AUDIO_ANCHOR_UNRESOLVED` 零写入，绝不静默当 `t=0` 处理；`offset_us` 使解析绝对起点 `<0` 时同样返回 409 `AUDIO_ANCHOR_UNRESOLVED` 零写入。
- **E.3** 时间轴保存与预览贯通：保存含 `audio_relative` 事件的时间轴后，修改对应音频片段的 `start_us` 再调 `preview-ir` 与求值接口，事件激活时间自动跟随片段新起点而无需逐个改事件；硬重叠冲突按解析后绝对区间检测。
- **E.4** 字幕真实音频片段自动解析与跨会话持久化：字幕 `audio_relative` cue 绑定场景中真实音频片段 `clip_instance_id`（不提供请求级 `audio_anchor_starts_us` 映射）时，保存后 `evaluate`/`preview-ir` 按片段真实 `start_us` 激活字幕；**关闭项目、重新打开项目后**字幕预检仍 `ready=true`（锚点已就绪）且预览激活区间一致（不再依赖 UI 内存重填 `anchorRows`）。
- **E.5** 删除被引用音频片段默认拦截：删除仍被字幕 `audio_relative` cue 或时间轴 `audio_relative` 事件引用的音频片段（`on_remove_anchor='reject'`）返回 **409 `AUDIO_CLIP_IN_USE`**，details 列出引用它的 `subtitle_cue_ids` 或 `timeline_event_ids`，音频轨、字幕轨、时间轴三者 revision 均不变。
- **E.6** 无损解锚删除：显式 `on_remove_anchor='unanchor_to_absolute'` 删除该音频片段成功，被解锚的字幕 cue 与时间轴事件转为 `anchor_mode='absolute'`，在解锚前后多个采样时刻（包含边界 `start`、`start+duration-1`、外部时刻）的字幕激活列表与时间轴事件区间/节点求值状态完全一致；音频轨 `revision` 正常 +1 且对应 `asset_references` 行被清理。
- **E.7** `audio_relative` 事件支持 `FrameSpan` 时长换算精确无累计误差：30000/1001 NTSC 帧率下 `mode='frame'` 的时长跨度精确为 `Fraction` 微秒区间（如 1 帧精确 `100000/3003` 微秒），多次锚点平移不丢精度。

### F. 嘴型视素接口与 IR 驱动（6 项）
- **F.1** 8 种基础视素接口：`VisemeName` 与 `LipSyncParams.viseme` 精确枚举为 `['A','E','I','O','U','MBP','FV','REST']`（8 个，无第 9 个值）；非法视素（如 `'AA'`、`'M'`）Schema 422 拒绝。
- **F.2** `lip_sync` 事件目标与通道约束：场景时间轴保存 `lip_sync` 事件目标为 `character_instance` 且 `channel='lip_sync'` 成功；目标为道具/背景/文字节点返回 422 `TIMELINE_TARGET_TYPE_MISMATCH`，目标节点不存在返回 422 `TIMELINE_TARGET_NOT_FOUND`，`channel != 'lip_sync'` 在 Schema 层 422 拒绝；动作模板事件白名单未混入 `lip_sync`。
- **F.3** 视素求值状态语义：同一角色在 `[0,1s)` 事件 `viseme='A'`、`[1s,2s)` 事件 `viseme='O'`、`[2s,3s)` 无事件时，`evaluate_timeline_at`（Python 与 TS 双端共享向量一致）分别返回 `'A'`、`'O'` 与回落 `'REST'`；同优先级区间重叠规则与现有 `_event_sort_min_key` 一致；未关联任何 `lip_sync` 事件的角色不出现在 `visemes` 列表。
- **F.4** 角色部件 `viseme` 标签持久化：给 `part_type='mouth'` 或其他部件设置 `viseme='A'`/`'O'`/`'REST'` 保存角色后，SQLite `character_components.viseme` 列、角色 JSON 快照、重开项目读回与 `CharacterDefinition` API 均保留 `viseme`；未设置 `viseme` 的部件读回为 `None`。
- **F.5** IR 嘴型部件显隐切换：`compile_scene_ir` 与 `preview-ir` 在 `viseme='A'` 激活时对应 `viseme='A'` 部件 IR `visible=true` 而其他已标 `viseme` 的嘴型部件 `visible=false`，在 `viseme='O'` 时反转，`REST` 时显示 `REST` 标记部件；未标 `viseme` 的普通部件（如头部/身体）`visible` 不受影响；某视素未配置部件时回落 `REST` 部件，`REST` 也未配置时保持 tagged 部件原可见性不凭空消失。
- **F.6** 视素部件引用保护与安全覆盖：`character_components` 的 `viseme` 标签在表情覆盖 `apply_expression_overrides` 后仍保留，表情切换与 `lip_sync` 同时激活时先应用表情覆盖再应用嘴型显隐覆盖且无交叉数据污染（纯函数不修改传入组件对象）。

### G. TTS 与强制对齐接口（只建接口，不实际调用）（5 项）
- **G.1** 接口契约与默认关闭配置：`TTSAdapter`（`generate_audio`）与 `AlignmentAdapter`（`align`）接口签名、`TTSRequest`/`TTSResponse`/`AlignmentRequest`/`AlignmentResponse` Schema 完整且导出 JSON Schema；默认配置 `enabled=False`、`device='cpu'`（支持 `'cuda'`/`'auto'` 枚举配置但默认 cpu）；`TTSRequest`/`AlignmentRequest` 非法参数（空文本、非法采样率、负时间等）Schema 校验拒绝。
- **G.2** Mock 适配器仅内存验证接口：pytest 中 `InMemoryMockTTSAdapter`/`InMemoryMockAlignmentAdapter` 按请求 Schema 返回 `mock=True` 的响应对象并通过 `AlignmentResponse` 区间 `0 <= start_us < end_us` 非重叠顺序校验；Mock 调用**不创建音频文件、不新增 `assets` 行**。
- **G.3** 禁用守卫与状态查询 API：`GET /api/v1/audio-adapters` 返回 200，两个适配器 `enabled=false` 且 `status_message` 含「模型功能尚未配置」；`POST /api/v1/audio-adapters/tts` 与 `/alignment` 对合法请求返回 **503**、`code='MODEL_FEATURE_NOT_CONFIGURED'` 且消息含「模型功能尚未配置」，对空文本/非法参数返回 **422**。
- **G.4** 外部安全零副作用：在 pytest 中用 monkeypatch 拦截 `subprocess.Popen`、`subprocess.run`、`socket.socket.connect`（或 urllib/httpx 外呼）验证调用 `POST .../tts` 与 `.../alignment` 时未启动任何子进程、未发起任何外部网络连接、未在项目中生成音频文件；即便把内存配置 `enabled` 改为 `True`，由于没有真实模型执行器也绝不执行推理或联网。
- **G.5** 前端诚实展示：音频轨页 `audio-adapter-status-card` 显示从 `GET /api/v1/audio-adapters` 拉取的真实状态「接口预留 · 模型功能尚未配置」，页面不存在点击后伪造生成配音或伪造强制对齐时间轴结果的按钮。

### H. JSON 快照、备份恢复与引用/字体保护（5 项）
- **H.1** 音频轨 JSON 快照对应：`PUT` 音频轨成功后 `scenes/<scene_id>.audio.json` 存在，`json_snapshots` 中 `object_type='scene_audio'` 行 `status='synced'` 且 `revision` 等于 SQLite `scene_audio_tracks.revision`，快照内片段数组与 SQLite `scene_audio_clips` 行内容一致（JSON 只是指定 revision 快照，不改写 SQLite 事实源）。
- **H.2** 快照导出失败不损坏事实源：用 monkeypatch 注入 JSON 快照写出异常，音频轨保存仍按服务既有快照降级协议返回 `snapshot_synced=False`（或对应明确字段为 False）且 SQLite 中片段与 `revision` 已正确提交，快照状态接口显示失败原因；清除注入后调用重试接口恢复 `status='synced'` 且内容哈希与 SQLite 一致。
- **H.3** 备份、恢复与另存为完整闭环：包含音频素材（`assets/audio/` 下真实文件）与多片段音频轨、字幕 `audio_relative` 绑定与 `lip_sync` 事件的项目执行备份→修改音频轨→从备份恢复，恢复后音频轨 `revision`、片段参数、音频二进制 sha256 完全回到备份时刻；执行另存为生成的新项目目录独立打开后音频轨、音频文件与锚点解析同样正常。
- **H.4** 音频素材引用保护与缺失检测：被音频片段引用的音频资产调 `DELETE /assets/{id}` 返回 409（引用保护），引用列表接口包含 `source_type='timeline_audio'`、`ref_role='audio_clip'` 项；移除引用（删除音频轨中的片段且保存）后引用保护解除可正常移除（物理文件不物理删除策略与 `asset_service` 保持一致）；人为移走音频物理文件后完整性检测报 `missing_file`（测试后清理在临时目录内）。
- **H.5** 字体与其他既有保护零回归：字体缺失禁止静默替换、系统字体只引用不复制、角色素材版本钉住与引用保护测试在全量 pytest 中原样通过，未因音频导入放宽 `asset_service` 图片校验（非图片扩展名导入 `/assets/import` 仍返回原 `IMAGE_EXTENSION_UNSUPPORTED`）。

### I. 真实 Chrome CDP 端到端验收（6 项）
- **I.1** 浏览器通过 UI 真实上传文件与导入：在「素材库」用文件选择器上传由测试脚本生成的真实非静音 WAV 文件（以及真实编码可解码的 MP3——来源同 C.5 说明，若取得则同测），列表显示音频类型与正确时长/采样率/声道；打开「试听与波形」弹窗显示非零真实波形柱线与真实解码样本数，点击播放后按钮/播放状态真实变化、Web Audio 解码峰值非零（验证非假播放假波形）。
- **I.2** 浏览器音频轨编辑与持久化闭环：在「动作与表情 → 音频轨」添加两个不同 `track_lane` 的音频片段（或通过 UI 调整 lane）、修改 `start_us`/`source_offset_sample`/`sample_count` 与标签，保存返回新 `revision` 与「已保存」提示；执行本地撤销与重做按钮恢复草稿且不写库；关闭项目再重新打开后片段数据与 revision 完整读回。
- **I.3** 浏览器乐观锁冲突三选与重叠 409：在页面保持草稿的同时由外部（另一会话 API）推进音频轨 `revision`，前端点保存弹出 `REVISION_CONFLICT` 冲突三选弹窗，选择「加载服务端/放弃本地」（按锁定弹窗真实按钮名）后草稿与服务端一致；再构造同 lane 重叠片段保存触发 409 重叠弹窗（`audio-overlap-modal` 显示冲突片段 id）且服务端零写入。
- **I.4** 浏览器字幕/动画与真实音频锚点绑定及跨会话同步：通过 UI 在音频轨添加片段，字幕轨把某字幕 cue 改为 `audio_relative` 并通过 `subtitle-bind-audio-clip-select` 绑定该片段（或在场景时间轴为事件选 `audio_relative` 并选 `event-anchor-clip-select`），保存后关闭项目再重开，字幕在对应时间点被激活显示在画面（不手填任何内存映射行），时间轴事件也在锚点偏移后时间生效；另验证删除被引用音频片段弹出 `AUDIO_CLIP_IN_USE` 阻断弹窗或解锚确认流程。
- **I.5** 浏览器嘴型视素切换与有声同步合成预览播放器：预置/通过 UI 给角色嘴型部件标 `viseme`（E2E 可用 API/SQL 预置角色视素图片部件并明确披露夹具方式，UI 上验证视素下拉存在）并在场景时间轴 UI 添加 `lip_sync` 事件（选 `viseme='A'`）保存；在音频轨「有声同步合成预览」中点击播放：断言游标 `time_us` 随 `AudioContext` 时间推进、音频片段已开始 Web Audio 调度（页面暴露只读诊断属性如已激活音频 source 数或解码非静音标志，或基于 AudioContext 时钟与节点计数非零断言）、字幕在对应时刻激活；暂停后游标停止增长；跳时刻（seek）到 `lip_sync` 激活区间后 IR/画布对应嘴型部件 `visible` 切换、再跳到区间外回落 `REST`；点击停止后游标归 0 且无残留播放节点继续推进游标。TTS 状态卡显示「接口预留 · 模型功能尚未配置」，左导航仍严格 6 项且「视频制作」占位页按钮文案保持 `返回项目主页`。
- **I.6** E2E 运行质量门禁：真实 Chrome CDP 脚本退出码为 0，全部步骤 `status='PASS'`，`uncaughtExceptionsCount=0`、`consoleErrorsCount=0`，无遗留 `99_e2e_failure.png`，结束后无残留测试 Python/Chrome 进程、临时 `DVDS_HOME`/项目目录与 `%LOCALAPPDATA%\2dvds` 测试污染，`git status` 仅有预期报告与截图变更；报告中明确披露 E2E 中哪些步骤是真实鼠标/键盘 UI 操作、哪些是 API 预置夹具。

### J. 性能基准与泛用性/独显口径（4 项）
- **J.1** 后端纯 CPU 音频解析基准（`benchmark_stage5.py` 实测 mean/p95/max，临时文件全部在 `%TEMP%` 且运行后 `temp_root_removed=true`）：60 秒 48kHz 立体声 16-bit WAV 的元数据+128 桶波形解析 `inspect_wav_bytes` mean 有实测值（记录 ms，目标 mean < 500ms，超阈值必须分析并优化，不硬调阈值掩饰）；60 分钟 CBR MP3 帧头逐帧计数（大文件由重复有效帧生成）`inspect_mp3_bytes` mean 实测并记录吞吐 MB/s；1000 个音频片段裁剪/lane 重叠纯校验 mean < 100ms；1000 个混合 `motion`/`lip_sync`/`audio_relative` 事件 `evaluate_timeline_at` mean 实测记录。
- **J.2** 后端 `preview-ir`（含音频锚点与 `lip_sync` 视素、字幕激活）服务/API 级基准 mean/p95/max 实测记录，并验证纯 CPU（`pure_cpu=true, gpu_used=false`）口径真实——音频解码与波形计算明确由 CPU/浏览器 Web Audio 承担，不虚报独显加速。
- **J.3** 前端纯函数性能与内存保护：`computePeakBuckets` 处理 60 秒立体声（5,760,000 帧 × 2 声道）单次耗时在 Node 基准/单测中实测并记录（目标 < 50ms），算法为单次线性扫描 O(N) 而非按桶反复全扫；浏览器 `AudioBuffer` 缓存有数量上限（LRU ≤ 8 项）防多素材预览撑爆内存；播放停止后音频节点全部停止断开（代码审查 + E2E 游标停止验证）。
- **J.4** 跨机可移植性口径：音频导入/播放/波形/时间轴/口型链路**不依赖** Trae 路径、不硬编码任何本机绝对路径、不需要 FFmpeg 或 librosa 即可运行；换到只有基础 Python 3.11 与本仓库 `.venv` 依赖的新 Windows 机器上即可完成后端全部音频处理，浏览器端使用标准 Web Audio API（报告与 `development.md` 明确说明；完整 MP3 PCM 后端波形/编码混流若未来需要完整 FFmpeg 则明确标为阶段 7/可选外部工具配置，不在阶段 5 假装已具备）。

### K. 全量门禁与交付（4 项）
- **K.1** 最终提交 HEAD 上全量 `pytest` 全绿（测试函数数量 > 基线 **161**，无 skip/xfail 偷塞基线失败测试；警告数如实记录并解释来源），且除 7 个白名单文件规定位置外 1A–4 测试零改动。
- **K.2** Schema 导出同步测试通过，`contracts/schemas/` 导出文件与 Pydantic 模型一致（新增音频/接口 Schema 文件入 Git，`CharacterComponent.json` 等更新后文件同步提交）；前端 `tsc --noEmit` 0 错、`npm run test:core` 全绿（通过数 > 基线 **60**，既有 16 个 `.test.ts` 零改动，仅新增音频/向量测试文件）、`vite build` 成功。
- **K.3** 本地 Git 纪律：仅本地 `main` 分支小步提交，无 remote、无 push、无 tag、无 `reset --hard`、不覆盖/删除用户桌面文档；`docs/stage-reports/5.md` 与截图、原始 JSON 入库，提交后 `git status` 干净（交付 `present_files` 不改仓库文件）；临时探针仅放 `%TEMP%` 并清理，不污染 `%LOCALAPPDATA%\2dvds`。
- **K.4** `docs/stage-reports/5.md` 严格按本方案 A–K **61 个编号**逐条列出，三态列只用「已实测通过 / 已实现未实测 / 未做」并附可核查证据（命令/测试名/实测数值/截图文件名）；单列白名单 7 文件实际 diff 披露、基线零改动核验、性能基准表、E2E 步骤结果与遗留边界/技术债（如 Trae 精简 ffmpeg 不可用于阶段 7 混流编码、TTS/对齐真实实现与模型启用属后续阶段、MP4 导出属阶段 7），交付后停下不进入阶段 6。

## 8. 技术栈补充说明（2.1 表 `librosa + pydub` 的诚实口径）
原《开发要求》2.1 表音频处理栏写了 `librosa + pydub`，但《路线设计》8.1 实际安装清单未把二者列入已批准安装的依赖，且 `pydub` 解码 MP3 本身强依赖完整外部 FFmpeg（本机唯一检出的 Trae ffmpeg 无 MP3 demuxer/decoder）。在「不下载、不擅自安装外部大型依赖与工具、不访问外网」硬约束下，阶段 5 采用 **Python 标准库 `wave`/`struct`（WAV 精确 PCM）+ 纯 Python MP3 帧头/Xing 解析（元数据与采样精确时长）+ 浏览器原生 Web Audio `decodeAudioData`（MP3/WAV 真实 PCM 播放与波形）** 完成本阶段功能，并在架构文档中如实说明这一取舍原因：避免为阶段 5 引入未授权重依赖，同时保证跨机零环境依赖运行。若未来确需服务端 MP3→PCM 导出混流，再由用户在阶段 7 前配置完整 FFmpeg 并单独授权依赖。
