# 阶段 6 实施与验收方案（锁定版）

- 基线提交：`66050bb`（阶段 5 最终提交，分支 `main`，仅本地 Git，无 remote、不 push、不打 tag、不 `reset --hard`）。
- 依据文件：桌面《路线设计.txt》《补充基础规则.txt》《文字部分补充.txt》《审核结果.txt》《建议.txt》（只读，绝不修改/移动/删除；桌面已不存在的《开发要求.txt》不作依据），仓库 `docs/stage-reports/5.md`、`docs/animation-dsl.md`、`docs/tech-debt.md`。
- 执行顺序：严格按 `6-T1 → 6-T2 → 6-T3 → 6-T4` 串行推进；每个子阶段完成后运行对应门禁与测试，全绿后才本地 commit 并进入下一子阶段。非关键问题记入 `docs/tech-debt.md`（自 **TD-034** 起）不中断开发；只有影响数据安全、核心架构正确性、技术可行性或既定功能目标的问题才暂停上报。
- 基线指标（不得回退）：pytest **196 passed**（2 个既有弃用 warning，0 skip/xfail）；Schema 导出 **212** 个 JSON；前端 `tsc --noEmit` 0 错误；Node `test:core` **74 pass / 0 fail**（19 个文件）；`vite build` 成功（主 chunk ~619 kB 警告属 TD-010）；项目 SQLite DB 版本 **6**（`schema_version=1`）；左导航 **6 项**且「视频制作」为占位；动作与表情顶部 **5 个子标签**（场景时间轴/动作模板库/角色表情映射/字幕轨/音频轨）。

## 1. 阶段 6 边界与不做事项（防范围蔓延）

1. **只做通用接口层 + 强类型契约 + 插件化注册 + 安全配置/密钥 + 确定性 Mock + 外部禁用守卫**。本阶段**不接入任何真实外部网络 API、不发任何 HTTP 推理请求、不下载模型权重、不加载真实模型、不使用真实 API Key 发起调用**。
2. Mock 模型与外部禁用适配器严格区分：
   - Mock 必须在配置中 `enabled=true`（显式启用）后才可运行，所有响应、界面标识与生成记录强制 `mock=true` 并写明「Mock 模拟，未调用真实模型」；`enabled=false` 调用一律抛 `MODEL_NOT_ENABLED`（映射 HTTP **503**，同时保留 1A `ensure_adapter_enabled` 默认 400 兼容行为于直接函数调用测试）。
   - 外部模型禁用桩（DeepSeek/OpenAI 兼容/Kimi/Gemini 文本，SD/FLUX 图像等）**即使 `enabled=true`、填了 `base_url` 与密钥，也一律抛 503 `MODEL_FEATURE_NOT_CONFIGURED`**；代码中不导入 `socket`/`http.client`/`urllib.request`/`requests`/`httpx`/`subprocess` 网络或进程执行模块（AST 静态审计入测试）。
3. 通用适配器接口落地范围：
   - 复用并完整继承 1A `backend/app/adapters/ai/base.py` 的 `TextModelAdapter`、`ImageGenerationAdapter`（实现 `generate(prompt, config) -> str` / `generate_image(prompt, config) -> str`），上层服务再用阶段 6 强类型 Pydantic 请求/响应模型封装。`MultimodalAdapter` 保留 1A ABC 不实例化文件读取型实现（避免扩大任意路径读取面，记入边界说明）。
   - 通过既有 `PluginRegistry` 注册 `category="ai_adapter"` 插件（`params_model` 全部继承 `BaseSchema` 且 `extra='forbid'`，`plugin_version`/`api_version` 满足 semver 与主版本 `1` 兼容），核心服务按名称通过 `registry.create(...)` 实例化，不散写核心 if/else 工厂。
   - `DEFAULT_PLUGIN_CATEGORIES` 长度与取值、`AdapterSwitchConfig` 字段与默认值（`enabled=False`、`api_key=""` 且 JSON Schema `writeOnly=True`）、`schemas/api.py` 与 `plugins/registry.py` 既有行为均**不改动**。
4. 阶段 5 的 TTS/对齐接口（`GET /api/v1/audio-adapters`、`POST /api/v1/audio-adapters/tts`、`POST /api/v1/audio-adapters/alignment` 的 503 与默认禁用语义）保持**零回归**；模型配置页只只读展示其状态并提供跳转说明，不改写 `core/audio_adapters.py` 的禁用执行器。
5. 「视频制作」左导航工作台（分镜镜头串联、整片总时间轴、导出面板）、完整 FFmpeg 渲染编码混流、AAC/字幕烧录、MP4 导出、NVENC/QSV/AMF 实测全部留给**阶段 7**。关键帧曲线编辑器与 GSAP 驱动渲染不属阶段 6 核心目标，继续列入后续边界。Stage 6 左导航仍严格 6 项，`navConfig.ts` 零改动。

## 2. 数据库版本与既有测试零改动承诺（核心纪律）

- 项目 SQLite **不升版本**：`LATEST_PROJECT_DB_VERSION` 保持 **6**，`backend/app/db/project_migrations/0001_core.sql`～`0006_audio.sql` 与 `backend/app/db/migrator.py` **零改动**，`project.schema_version` 仍为 **1**。
- 应用级数据库 `DVDS_HOME/app.db` **不升版本**：`LATEST_APP_DB_VERSION` 保持 **2**，直接复用既有 `app_settings(key, value_json, updated_at)` 键值表存放模型适配器机器级非密钥配置（key = `model_adapter_profiles`）。`AppDbService` 仅新增读写方法，不改 `app_migrations/`。
- 项目级 AI 生成记录存于项目 SQLite 既有 `operation_journal` 表（不建新表）：当且仅当保存时间轴请求显式携带 `ai_origin` 时，在**同一个 `BEGIN IMMEDIATE` 事务**内额外写入一行 `operation_type='ai_generation_record'`、`command_id='ai_' + sha256('ai_gen:' + req.command_id)[:32]`（长度 35，符合 `^[A-Za-z0-9_-]{8,128}$`，与用户 `req.command_id` 不冲突），`result_json` 存完整 `AiGenerationRecord.model_dump_json()`，`revision_after` 为本次时间轴新 revision。普通保存（`ai_origin=None`）**不写**该记录，与阶段 5 行为完全一致；查询接口 `WHERE operation_type='ai_generation_record'` 读取并解析 `result_json`。
  - 幂等与冲突：`save_scene_timeline` 既有 `command_id` 指纹账本不变；`ai_origin` 参与 `request_fingerprint`，同 `command_id` 不同内容仍抛 `COMMAND_CONFLICT`；重放时从 `operation_journal` 读回原 `AiGenerationRecord` 返回，不重复插入。
  - 备份/恢复：备份是 SQLite 在线整库备份，恢复整库回写，故生成记录随备份恢复回到备份时刻；关闭重开亦完整保留。
  - **如实披露边界**：既有「另存为（save-as）」语义会执行 `DELETE FROM operation_journal` 以重置命令幂等账本（`backup_service.py` L317），因此基于该账本的 AI 生成记录与命令账本一起在另存为副本中清空；源项目不受影响。该语义写入 `docs/data-schema.md` 并在验收报告披露，不隐瞒、不暗改 `backup_service.py`。
- 由于 `project_migrations` 与版本常量不变，**既有测试修改白名单为空集**：所有阶段 1A/1B/2/3/4/5 既有测试文件保持 **0 行改动**，非白名单修改文件数 = 0。前端 `navConfig.test`/`workspaceModel.test` 等既有 Node 测试同样零改动。

## 3. 子阶段划分与开发内容

### 6-T1 通用模型适配器接口、插件注册、机器级配置与密钥安全

1. **Schema 模块 `backend/app/schemas/model_adapter.py`**（全部 `BaseSchema`，`extra='forbid'`，注册进 `schemas/__init__.py` 的 `SCHEMA_EXPORTS`）：
   - `ModelPluginInfo`：`category`（`"ai_adapter"`）、`name`、`plugin_version`、`api_version`、`runtime_kind`（`"mock"` | `"disabled_stub"`）、`capability`（`"text_model"` | `"image_generation"`）、`provider`、`default_model`、`requires_api_key`、`description`。
   - `ModelAdapterProfile`（机器级非密钥配置，存 `app_settings`）：
     - `profile_key`（稳定键名，如 `"text.mock"`、`"text.deepseek"`、`"text.openai"`、`"text.kimi"`、`"text.gemini"`、`"image.mock"`、`"image.sdxl"`，正则 `^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$`）；
     - `capability`（`text_model`/`image_generation`）、`plugin_name`（对应注册表插件名，必须与 capability 匹配）、`provider`（默认从插件定义带出）、`enabled: bool = False`、`model_name: str`（默认插件默认模型名）；
     - `base_url: str = ""`（校验：空或合法 `http/https` URL，禁止 `user:pass@` 用户信息、禁止 query 中携带 `key=`/`api_key=` 等疑似密钥参数）；
     - `device: Literal["cpu","cuda","auto"] = "cpu"`、`vram_budget_mb: int = Field(default=2048, ge=256, le=131072)`、`allow_cpu_fallback: bool = True`；
     - `timeout_sec: int = Field(default=60, ge=1, le=600)`、`seed: int = Field(default=42, ge=0, le=2147483647)`、`temperature: float = Field(default=0.2, ge=0.0, le=2.0)`；
     - `api_key_env_var: str = ""`（可选环境变量名引用，正则 `^[A-Z][A-Z0-9_]{1,63}$` 或空；不落明文值）。
   - `ModelAdapterProfilePublic`（API 回显与列表项）：继承/包含上述全部非密钥字段 + `has_api_key: bool`、`api_key_source: Literal["none","dpapi_store","env_var"]`、`api_key_masked: str`（有密钥时形如 `"****" + 末4位`（长度不足4位则只返回 `"****"`），无密钥 `""`；**任何响应绝不包含密钥明文**）+ `device_resolved: Literal["cpu","cuda"]` + `device_fallback: bool` + `device_note: str`。
   - `ModelAdapterProfilePutRequest`：全部非密钥配置字段（不含 `profile_key` 路径重复或允许校验一致）+ `api_key: str | None = Field(default=None, min_length=0, max_length=512, json_schema_extra={"writeOnly": True})`（`None` 表示不改动已存密钥；非空字符串表示设置/覆盖密钥；空字符串 `""` 表示清除已存密钥）+ `clear_api_key: bool = False`（显式清除，优先级最高）。
   - `ModelProfileListResponse`（`profiles` + 插件目录 `plugins` + `hardware_summary` 摘要：CPU 逻辑核数、内存 MB、GPU 名称与显存列表、NVIDIA 是否存在）、`ModelConnectionTestResult`（`profile_key`、`ok`、`mock`、`checked_locally=True`、`network_contacted=False`、`message`、`warnings`）。
   - `TextGenerationRequest`：`profile_key`、`prompt`（`min_length=1, max_length=20000`）、`seed: int | None = None`（不传用 profile.seed）、`max_output_chars: int = Field(default=4000, ge=16, le=32000)`。
   - `TextGenerationResponse`：`text`、`mock: bool`、`provider`、`model_name`、`plugin_name`、`profile_key`、`seed`、`device_used: Literal["cpu"]`（Mock 纯 CPU）、`device_fallback`、`prompt_sha256`、`output_sha256`、`elapsed_ms`、`notice`（Mock 固定含「Mock 模拟，未调用真实模型」）。
   - `ImageGenerationRequest`：`profile_key`、`prompt`（`min_length=1, max_length=4000`）、`width: int = Field(default=256, ge=64, le=1024)`、`height: int = Field(default=256, ge=64, le=1024)`（限制 64 倍数且 ≤1024，控制内存与响应体）、`seed: int | None = None`。
   - `ImageGenerationResponse`：`image_data_uri`（`data:image/png;base64,...` 内存 PNG）、`image_sha256`、`width`、`height`、`mock: bool`（Mock 为 True；外部桩根本不会返回响应）、`persisted: Literal[False]`（固定 `False`，绝不落盘、绝不入素材库/资产表）、`provider`、`model_name`、`plugin_name`、`seed`、`device_used`、`elapsed_ms`、`notice`。
2. **适配器实现与注册表 `backend/app/adapters/model/`**：
   - `common.py`：`ModelPluginSpec` 数据类（插件名、capability、provider、默认 model、runtime_kind、requires_api_key、描述）+ 参数模型 `MockTextParams`、`MockImageParams`、`DisabledModelParams`（全部 `extra='forbid'`）。
   - `mock_adapters.py`：`MockTextModelAdapter(TextModelAdapter)`（继承 1A ABC；`generate` 先 `ensure_adapter_enabled(config)`；根据 `params.purpose`（`"generic"` 或 `"dsl"`）确定性产出文本或 DSL JSON 字符串）与 `MockImageGenerationAdapter(ImageGenerationAdapter)`（继承 1A ABC；`generate_image` 先 `ensure_adapter_enabled(config)`，用 Pillow 在**纯内存 BytesIO** 中绘制由 `sha256(prompt + seed)` 决定的确定性几何色块矩阵 PNG，返回 `data:image/png;base64,...` 字符串；不写临时文件、不写项目目录）。
     - Mock 通用文本规则：返回包含 prompt 哈希前 12 位与长度、seed 的可读摘要串（如 `"[Mock 文本模拟] 已接收指令（sha256前12位=...，字数=...，seed=...）。未调用任何外部模型。"`），同 prompt+seed 输出完全一致。
     - Mock DSL 文本规则：供 AI→时间轴提案使用，基于确定性中文/英文关键词与数字正则解析（详见 6-T3）。
   - `disabled_stubs.py`：实现 `TextModelAdapter` / `ImageGenerationAdapter` 的禁用桩类，方法体无条件抛 `DomainError("MODEL_FEATURE_NOT_CONFIGURED", ...)`（`details` 只放 `provider`、`profile_hint`，绝不放 api_key），**不发起任何网络或子进程调用**。
   - `registry_factory.py`：`build_model_plugin_registry() -> PluginRegistry`（基于 `PluginRegistry()` 默认类别注册 `category="ai_adapter"` 插件：`mock.dsl_text`、`mock.general_text`、`mock.image`（`runtime_kind="mock"`），以及 `deepseek.text`、`openai_compat.text`、`kimi.text`、`gemini.text`、`sdxl.image`、`flux.image`（`runtime_kind="disabled_stub"`）），进程内缓存单例 `get_model_plugin_registry()`；`PLUGIN_META` 静态元数据表与注册表内容一致性由单测保证；`plugin_name` 命名均满足 `_NAME_RE`。
3. **密钥与机器级持久化服务 `backend/app/services/model_config_service.py`**：
   - 非密钥配置存 `AppDbService` 的 `app_settings` key=`model_adapter_profiles`（JSON 字典 `{profile_key: ModelAdapterProfile}`），首次读取时若库中不存在则**纯内存合成默认配置**（全部 `enabled=False`、`mock` 指向对应 mock 插件、外部项指向对应禁用桩插件）返回，不在 import/启动时强写目录；PUT 保存时才写 `app.db`。
   - API Key 加密与存储：`backend/app/core/dpapi.py` 用标准库 `ctypes.windll.crypt32.CryptProtectData` / `CryptUnprotectData`（当前 Windows 用户作用域，不带 `CRYPTPROTECT_LOCAL_MACHINE`，带 `CRYPTPROTECT_UI_FORBIDDEN`）加解密 UTF-8 密钥字节，base64 编码后存 `DVDS_HOME/secrets/model_api_keys.json`（结构 `{profile_key: {"ciphertext_b64": ..., "dpapi": "windows_current_user_v1", "updated_at": ...}}`），通过 `app.core.atomic_io` 原子写入（写临时文件后 `os.replace`），文件权限/目录权限尽量收紧。非 Windows 平台不提供本地落盘密钥：收到非空 `api_key` 时抛 422/501 `MODEL_SECRET_STORE_UNSUPPORTED`（或在非 Windows 允许环境变量引用），绝不退化为明文落盘（本机 Windows 实测 DPAPI 往返与磁盘无明文）。
   - 脱敏与日志：`redact_secrets(text, secrets)` 工具函数把任何已知密钥子串替换为 `***REDACTED***`；路由与服务日志仅记录 `profile_key`、`enabled`、`plugin_name`、`device`、`device_fallback`、`latency_ms`，不记录 prompt 全文（只记 sha256 前 16 位与长度）与 `api_key`；`ModelAdapterProfilePutRequest` 的 `repr`/`model_dump` 内部使用外，响应只经 `ModelAdapterProfilePublic`。
4. **设备/显存预算纯函数 `resolve_device(profile, hw: HardwareProfile) -> tuple[str, bool, str]`**：
   - `device="cpu"` → `("cpu", False, ...)`；
   - `device="cuda"` 或 `"auto"`：检查 `hw.gpus` 中是否存在名称非虚拟（`is_virtual_adapter=False`）的独立/兼容 GPU 及显存预算（本机 GT 730 2GB 虽为 NVIDIA 硬件，但 CUDA 可用显存需 ≥ `vram_budget_mb`；当 GPU 显存 `dedicated_memory_mb` 已知且 `< vram_budget_mb` 时判为预算不足；无 NVIDIA GPU 时判为无 CUDA 设备）：不可用时若 `allow_cpu_fallback=True` 返回 `("cpu", True, 原因说明)`，否则抛 `DomainError("MODEL_DEVICE_UNAVAILABLE", ...)`（HTTP 422）；可用时返回 `("cuda", False, ...)`（仅作设备规划标注，Mock 实际计算仍纯 CPU，`device_used` 字段如实反映 Mock 计算为 `cpu` 并附 `planned_device`）。
5. **API 路由 `backend/app/api/v1/model_adapters.py`**（在 `main.py` 注册，`DomainError` 映射补齐）：
   - `GET /api/v1/model-adapters/overview` → `ModelProfileListResponse`（机器级，不要求打开项目）；
   - `PUT /api/v1/model-adapters/profiles/{profile_key}`（body `ModelAdapterProfilePutRequest`）→ `ModelAdapterProfilePublic`（校验 `profile_key` 存在且已知插件、capability 一致、`base_url` 校验、密钥加密落盘或清除；返回脱敏视图与设备解析信息）；
   - `POST /api/v1/model-adapters/profiles/{profile_key}/test` → `ModelConnectionTestResult`（纯本地检查：配置合法性、密钥/环境变量是否就绪（仅检查是否存在，不打印值）、硬件设备预算检查；外部禁用桩返回 `ok=False` 或 `ok=True` 但 `network_contacted=False` 且 message 明确「接口已预留，未接入真实推理服务，本阶段不会联网」——统一：配置格式有效即 `ok=True, network_contacted=False`，但 message 明确区分 Mock 可运行 / 外部未接入真实执行器）；
   - `POST /api/v1/model-adapters/text-generate`（`TextGenerationRequest` → `TextGenerationResponse`）：解析 profile 与插件 `runtime_kind`；`mock` 类型若 `enabled=False` 抛 `MODEL_NOT_ENABLED`（映射 503），启用后经注册表 `create` 工厂 + `AdapterSwitchConfig(enabled=True, provider=..., model=...)`（Mock 不需要真实密钥）执行 `generate`；`disabled_stub` 类型无论 `enabled` 为何，统一调用禁用桩抛 `MODEL_FEATURE_NOT_CONFIGURED`（503）。
   - `POST /api/v1/model-adapters/image-generate`（同理，返回 `ImageGenerationResponse`，`persisted=False`）。
   - 复用阶段 5 `GET /api/v1/audio-adapters` 保持不动。
6. **测试 `backend/tests/test_stage6_t1_models.py`**：至少 24 个测试函数，覆盖 ABC 继承与接口签名兼容、插件注册强校验与重复/版本拒绝、默认全关闭、Mock 显式启用与未启用 503/`MODEL_NOT_ENABLED`、外部桩 enabled=true 仍 503 `MODEL_FEATURE_NOT_CONFIGURED`、Mock 文本/图像确定性与 prompt+seed 敏感性、图像 PNG 合法可解码且项目目录与 `app.db` 不产生图片文件、`persisted=False`、DPAPI 加解密往返与磁盘 JSON 无密钥明文、设置/覆盖/清除/保留密钥四种分支、响应与错误详情与捕获日志中无密钥明文（密钥伪装字符串 `"sk-dvds-SUPERSECRET-9f8e7d6c5b4a"` 专项断言）、`base_url` 携带 userinfo 或 api_key query 被拒、环境变量密钥来源识别（不回传值）、CUDA 无设备/显存不足回退与禁回退 422、静态 AST 审计模型适配器与配置服务模块无 `socket/httpx/urllib.request/requests/subprocess` 调用、既有 `AdapterSwitchConfig`/`DEFAULT_PLUGIN_CATEGORIES`/音频适配器行为不变。
   - 所有测试注入 `AppConfig(dvds_home=tmp_path / ...)`（或 FastAPI app fixture 隔离临时 `DVDS_HOME`），不污染真实 `%LOCALAPPDATA%\2dvds`。

### 6-T2 外部剧本 Animation DSL 编译内核（Python + TS 同构）与纯预览 API

1. **对外 DSL 规范（秒为对外单位，内部统一整数微秒 `*_us` 或整数帧 `FrameSpan`）** —— Schema `backend/app/schemas/dsl.py`：
   - `DslAnchor`：`mode: Literal["absolute","audio_relative"] = "absolute"`、`audio_clip_instance_id: str | None = None`、`offset: str | None = None`（十进制秒字符串，允许负值如 `"-0.1"`，非整微秒默认报错，遵循 `rounding` 显式配置）、`offset_us: int | None = None`（二选一；同时给或 `audio_relative` 缺 clip id 在模型校验报错）。编译输出标准 `AudioAnchor`（`absolute` 时 `audio_clip_instance_id=None, offset_us=...`；`audio_relative` 时非空 clip id + `offset_us`）。
   - `DslTimelineItem`（统一严格模型，`extra='forbid'`）：
     - `kind: Literal["motion","expression","camera","lip_sync","text"]`；
     - `id: str | None = None`（None 时编译器生成 `"evt_" + sha256(f"{doc_seed}:{index}:{canonical_item_json}")[:32]`；给定须匹配 `ID_PATTERN`，全文档重复抛 `DSL_DUPLICATE_EVENT_ID` 422）；
     - `target: str`（`min_length=1`：场景 `node_id` 或场景节点 `name`，camera 类可用 `"scene_camera"` 或场景相机目标常量；编译时优先精确匹配 `node_id`，无匹配再按 `name` 匹配；0 匹配报 `TIMELINE_TARGET_NOT_FOUND`（422 于纯编译或记入预检报告），多同名匹配报 `DSL_TARGET_AMBIGUOUS` 422）；
     - 时间表达：`time_mode: Literal["seconds","frames"] = "seconds"`；
       - `seconds` 模式：`start: str`（十进制秒字符串，≥0，默认 `"0"`（`audio_relative` 下区间起点由音频片段起点+offset_us 决定，`start` 仅用于 absolute 或存储结构占位）、`duration: str`（十进制秒字符串，≥0，默认 `"0"`）；可选 `align_to: Literal["microsecond","frame"] = "microsecond"`、`rounding: Literal["half_even","half_up","floor","ceil"] | None = None`、`frame_rounding: Literal["floor","ceil","half_even"] = "floor"`。`align_to="microsecond"` 时调用 `seconds_to_us(value, allow_round=(rounding is not None), rounding_mode=rounding or "half_even")` 输出 `MicrosecondSpan`；`align_to="frame"` 时调用 `align_seconds_to_frame_explicit(value, fps_num, fps_den, mode=frame_rounding)` 输出 `FrameSpan`（duration 同理转整数帧数）。
       - `frames` 模式：`start_frame: int (ge=0)`、`duration_frames: int (ge=0)`（由 `start`/`duration` 别名不混用：提供 `start` 时若同时给 `start_frame` 则报 422 字段冲突，反之亦然）→ `FrameSpan`。
     - `track_id: str | None = None`（默认推导：motion→`"track_motion"`、expression→`"track_expression"`、camera→`"track_camera"`、lip_sync→`"track_lip_sync"`、text→`"track_text"`；如指定则沿用）；
     - `channel: str | None = None`（缺省按 `params.kind` 或 `kind` 推导默认合法 channel：motion 按 params 字段推断 position/rotation/scale/opacity 且若多通道字段并存未显式给 `channel` 则报 422 要求显式指定；expression→`"expression"`；camera→`"camera"`；lip_sync→`"lip_sync"`；text 按 params.kind 为 `typewriter`/`highlight`）；
     - `params: dict[str, Any]`（按 `kind` 用既有 `TransformMotionParams`/`ExpressionEventParams`/`CameraMotionParams`/`LipSyncParams`/`TextTypewriterParams`/`TextHighlightParams` 严格校验，`extra='forbid'` 拒绝未知字段；`params.kind` 必须与 item `kind` 匹配；`camera_shake` 若缺 `seed` 且未在 params 给 `seed` 时注入文档 `seed`，否则必须显式 seed——为满足 `CameraMotionParams` 模型校验，先补默认 `seed` 再实例化参数模型）；
     - `anchor: DslAnchor = default absolute`、`priority: int = 0`、`allow_overlap: bool = False`、`easing: Literal["linear","ease_in_out","ease_out"] = "linear"`。
   - `AnimationDslDocument`：`version: Literal[1] = 1`、`name: str = "未命名剧本"`、`seed: int = Field(default=42, ge=0, le=2147483647)`、`duration: str | None = None`（可选总时长秒字符串，≥0，非整微秒遵循显式舍入；若给出则 `result_duration_us = max(所有事件精确结束微秒上取整, duration_us)`，否则为事件最大结束微秒）、`items: list[DslTimelineItem]`（`min_length=1, max_length=2000`）。
   - 结果模型：`DslResolvedItemInfo`（`index`、`event_id`、`target_input`、`resolved_target_instance_id`、`time_mode_resolved: "microsecond"|"frame"`、`start_us_exact_numerator/denominator` 或简化精确微秒字符串、`resolved_start_us: int`（FrameSpan 为精确分数微秒在摘要中展示分数，不强转有损——用 `start_us_rational: RationalValue` 与 `end_us_rational: RationalValue`）、`anchor_resolved_start_us_rational: RationalValue | None`）、`DslCompileResult`（`events: list[TimelineEventEntity]`、`duration_us: int`、`items: list[DslResolvedItemInfo]`、`warnings: list[ApiWarning]`、`source_sha256: str`（规范化 DSL JSON 的 sha256）、`fps_num: int`、`fps_den: int`）。
2. **纯编译器 `backend/app/core/dsl_compiler.py`**：
   - `compile_animation_dsl(doc: AnimationDslDocument, *, nodes: Sequence[SceneNode], fps_num: int, fps_den: int, audio_clip_starts_us: Mapping[str, int] | None = None, existing_events: Sequence[TimelineEventEntity] = (), semantic_check: bool = True) -> DslCompileResult`（纯函数，无副作用，不读写磁盘/数据库；相同输入字节级相同输出）。
   - 时间精度严格遵循 1A `timebase`（非整微秒默认 `TIME_PRECISION_OVERFLOW` 映射 HTTP 422；显式 `rounding`/`frame` 才转换）。
   - `audio_relative` 锚点偏移：按 `offset`（秒）或 `offset_us` 解析为整数 `offset_us`（非整微秒默认 `TIME_PRECISION_OVERFLOW`）。编译 `validate_scene_timeline_events(scene_stub_or_obj, nodes, events, fps_num, fps_den, audio_anchor_starts_us=audio_clip_starts_us)` 时把 `anchor.offset_us` 与 clip 起点相加的精确解析沿用阶段 5 `timeline_eval` 既有规则（先核对 `timeline_eval` 内 offset 精确换算方式，直接复用其公开/内部解析函数或传入映射保持一致，不另造浮点算法）。
   - 若 `semantic_check=True`：合并 `existing_events` 与本次编译 `events` 调 `validate_scene_timeline_events`（保证 AI/DSL 事件与场景已有保存事件也不发生未声明的硬重叠），再对本次新增事件单独生成软重叠警告 `_soft_overlap_warnings`。纯编译预览接口提供 `semantic_check` 开关（默认 `True`）；非法目标/类型/重叠/未解析锚点抛对应 `DomainError`（已有 `TIMELINE_TARGET_NOT_FOUND`/`TIMELINE_TARGET_TYPE_MISMATCH`/`TIMELINE_OVERLAP_CONFLICT`/`AUDIO_ANCHOR_UNRESOLVED` 这些既有错误码在 `_ERROR_STATUS_MAP` 已存在映射（422/409 等），保持原值零改动；只新增阶段 6 新码映射）。
   - 提供 `parse_dsl_document_json(text: str) -> AnimationDslDocument`（JSON 解析失败/非对象/Schema 不符统一抛 422 `DSL_DOCUMENT_INVALID`，`details` 带截断到 500 字符的定位信息，不回显超大原文）。
3. **Python / TS 同构与共享向量**：
   - 前端新增 `frontend/src/modules/motion/dslCompiler.ts` 纯函数同构实现 `compileAnimationDslClient(doc, opts)`（十进制秒字符串用 BigInt 字符串解析成精确有理数/微秒，禁止 `parseFloat` 直接乘 1e6 产生浮点误差；秒→微秒整数判定、`half_even`/`half_up`/`floor`/`ceil` 用 BigInt 余数精确实现；秒→帧用 `BigInt` 分数与 `floor/ceil/half_even` 对齐；输出与后端一致的 `TimelineEventEntity` 形状与确定性 `evt_<sha256前32hex>`——TS 端 SHA-256 用内置同步纯 TS 小实现或调整 id 生成规则使两端均可同步计算且完全一致：推荐 **id 生成算法使用简单确定性 FNV-1a 128 位双轮哈希** 或纯 JS SHA-256 同步函数（无 `crypto.subtle` 异步），保证 Node 测试同步求值与 Python 结果字节级一致。锁定算法：**纯 TS 同步 SHA-256（标准 64 轮常量表实现，约 60 行，单测对照 Python `hashlib.sha256` 向量验证）**，避免不同步或外部依赖）。
   - 导出共享向量 `contracts/vectors/dsl_compiler_vectors.json`（由 `backend/scripts/generate_stage6_vectors.py` 生成并在 `export_schemas.py` 或独立测试校验一致性——注意 `run_tests.ps1` 第 1 步只跑 `export_schemas.py` 且期望 Schema 无 diff，因此向量一致性放进 pytest 与 Node 测试各自读取同一 `contracts/vectors/dsl_compiler_vectors.json` 校验，不依赖 run_tests 自动生成向量）。向量覆盖：精确秒转微秒、非整微秒默认拒绝、显式 `half_even`/`floor`/`ceil` 舍入、`align_to=frame`（23.976 `24000/1001` 分数帧率）、`frames` 模式、负 offset 音频锚点、相机 pan/zoom/shake（含 seed）、表情/唇形/打字机/区间高亮、命名 target 解析与同名歧义、确定性事件 id。
4. **纯预览 API**（在 6-T3 路由文件或独立 `dsl` 路由中提供，注册于 `main.py`）：
   - `POST /api/v1/projects/{project_id}/scenes/{scene_id}/dsl/compile`：body `CompileDslRequest`（`dsl_text: str | None` 与 `document: AnimationDslDocument | None` 二选一、`merge_with_existing: bool = True`、`semantic_check: bool = True`）；返回 `DslPreviewResponse`（`compile: DslCompileResult`、`hard_conflicts: list[dict]`、`can_merge_cleanly: bool`、`base_timeline_revision: int`、`current_event_count: int`、`preview_event_count: int`）。若 `semantic_check=True` 遇到语义冲突直接抛对应 4xx DomainError；`semantic_check=False` 时捕获 `DomainError` 把冲突放进 `hard_conflicts` 供审阅报告展示，`can_merge_cleanly=false`。全程只读数据库（`require_open_paths` + 读 `scene_defn` + `audio_anchor_map` + `scene_timelines`），**不写任何表、不推进任何 revision**。
5. **测试与 Node 测试**：`backend/tests/test_stage6_t2_dsl.py`（≥ 24 个函数：精度拒绝与显式舍入、23.976/1 与 24/1 帧率帧对齐、帧模式不预转微秒、同名歧义、目标不存在、类型不匹配（表情作用于图片节点等）、camera_shake 无 seed 时注入文档 seed、硬重叠新增内部/与既有事件重叠拦截、软重叠 `allow_overlap=True` 警告、audio_relative 负偏移与缺失 clip 拦截、事件 id 唯一与确定性重算、非法 JSON/额外字段/冲突字段拒绝、纯预览 API 前后 `revision` 与 `operation_journal` 行数完全不变、Python 编译结果与共享向量一致）。Node 新增 `frontend/src/modules/motion/dslCompiler.test.ts`（读取同一 JSON 向量比对 TS 编译器输出事件列表与 duration_us 与 Python 完全一致，并测 SHA-256 向量）。既有 Node 测试零改动。

### 6-T3 AI 指令→提案→审阅→本地草稿（可撤销）→手动保存原子落生成记录 + 前端面板

1. **保存时间轴向后兼容扩展（`schemas/motion.py` 与 `motion_service.py`）**：
   - 新增 `AiGenerationOrigin`（放 `schemas/model_adapter.py` 或 `schemas/motion.py`，注册 `SCHEMA_EXPORTS`）：
     - `origin_kind: Literal["ai_prompt_dsl","manual_dsl","mock_text_api"] = "ai_prompt_dsl"`；
     - `profile_key: str = ""`、`plugin_name: str`、`provider: str`、`model_name: str`、`mock: bool`、`device_used: str = "cpu"`、`seed: int = Field(ge=0)`；
     - `prompt_text: str = Field(default="", max_length=20000)`、`prompt_sha256: str`（64 hex，非空校验：若 `prompt_text` 非空须与 `sha256(prompt_text)` 一致，`motion_service` 或 model validator 校验，防伪造哈希）；
     - `dsl_document: dict[str, Any]`（原始 DSL 文档 JSON，`extra` 字段允许由 `AnimationDslDocument` 再校验：在 validator 中用 `AnimationDslDocument.model_validate` 验证通过并规范化存储）；
     - `proposal_sha256: str`（64 hex，等于规范化 `dsl_document` 的 sha256 或与提案返回的 `proposal_sha256` 一致，服务层重算核对）；
     - `context_summary: dict[str, Any] = {}`（编译时服务层权威覆盖为真实场景上下文摘要：场景节点 id/kind/revision 引用摘要、所用音频 clip_instance_id 与源素材 `asset_id/asset_revision`（从 `audio_service`/表查得或读场景音频片段行获取当前版本字段）、fps_num/fps_den——**由后端在保存事务内从当前 DB 读取填充**，不信任前端自报的上下文版本）。
   - `SaveSceneTimelineRequest` 新增 `ai_origin: AiGenerationOrigin | None = None`（默认 `None`，`extra='forbid'` 保持；旧请求不传时序列化与行为不变——注意 `model_dump` 指纹包含 `ai_origin=None` 对同一次请求幂等无影响，旧测试每次用新 `command_id` 或重放同对象，不会跨版本对比 fingerprint）。已 Grep 确认无 `model_dump` 键集合硬编码断言。
   - 新增 `AiGenerationRecord`：`record_id`（`"agr_" + sha256("ai_gen_record:" + req.command_id)[:32]`）、`scene_id`、`origin_kind`、`profile_key`、`plugin_name`、`provider`、`model_name`、`mock`、`device_used`、`seed`、`prompt_text`（不存密钥，prompt 入库前用已配置密钥做脱敏兜底替换）、`prompt_sha256`、`dsl_document`、`proposal_sha256`、`context_summary`（后端填充）、`timeline_revision_before`、`timeline_revision`（本次新 revision）、`applied_event_ids: list[str]`（本次提案新增的事件 id，由 `ai_origin` 应用时给出 `applied_event_ids` 可选字段或差集计算：用本次保存 `events` 中 id 集合减去保存前 DB 事件 id 集合的差集——若用户同时在草稿里手动新增了非 AI 事件也会被算入，因此 `AiGenerationOrigin` 显式带 `candidate_event_ids: list[str]` 并经后端校验这些 id 都在 `req.events` 中，准确记录 AI 提案事件集合）、`command_id`、`created_at`。
   - `SaveSceneTimelineResult` 新增 `ai_generation_record: AiGenerationRecord | None = None`（默认 `None`，旧响应多一个 `null` 字段，Pydantic 响应模型不破坏旧断言——已 Grep 确认无 `set(body.keys())` 严格键集断言）。
   - `motion_service.save_scene_timeline` 内部：事务内完成 `validate_scene_timeline_events` 后，若 `req.ai_origin is not None`：重算 `proposal_sha256` 与 `prompt_sha256` 一致性校验（不符 422 `AI_PROPOSAL_INTEGRITY_MISMATCH`）、重编译/重校验 `dsl_document` 编译所得事件 id 与 `candidate_event_ids` 对账（不一致 422 `AI_PROPOSAL_EVENT_MISMATCH`——防止把未经 DSL 编译验证的手工事件伪装成 AI 生成结果），在写 `scene_timelines` 与 `ssnap.upsert_timeline_snapshot_row` 之后用 `_insert_journal` 写入 `_AI_GEN_OP` 行（其 `result_json` 存 `AiGenerationRecord`），并把结果挂到 `SaveSceneTimelineResult.ai_generation_record`；幂等重放分支从 `operation_journal` 读回该记录挂到 replay 结果上。快照同步逻辑与 `committed/snapshot_synced` 完全沿用原逻辑。
2. **AI 指令 → DSL Mock 提案服务 `backend/app/services/ai_timeline_service.py` + 纯解析器 `backend/app/core/mock_dsl_planner.py`**：
   - `mock_dsl_planner.plan_dsl_from_prompt(prompt: str, *, nodes: Sequence[SceneNode], audio_clip_starts_us: Mapping[str,int], fps_num: int, fps_den: int, seed: int = 42, default_duration_sec: str = "1.0") -> AnimationDslDocument`：
     - 纯确定性规则（无随机网络），支持明确的中英文指令模式组合（以分号/换行/句号/「然后」分隔多条子指令，按顺序排在时间轴上，后一条默认紧接前一条结束时间，若显式给出「第 X 秒/after x s」则对齐到该秒）：
       - 目标：角色/节点名称或 `node_id`（如「小明」「小红」「主角」等真实场景节点名直接匹配，或 `角色名：动作`）；未指定目标时默认取第一个 `character_instance` 节点（无角色节点则取第一个非相机节点，仍无则报 `AI_DSL_UNPARSEABLE`）。
       - 支持动作指令（同时支持中文关键词与英文关键词）：
         - 表情：`开心/happy`、`难过/sad`、`生气/angry`、`惊讶/surprised`、`犹豫/hesitant`、`害怕/afraid`、`害羞/embarrassed`、`正常/normal` → `expression` 事件；
         - 旋转：`旋转45度/rotate 45` → `motion` channel `rotation` `target_rotation`（度）；
         - 位移：`右移50/左移30/上移20/下移40/move right 50` → `motion` `position` `target_x`/`target_y`（注意内部 `target_x` 是绝对位置还是增量？查看阶段 3 `timeline_eval` motion 求值规则确认 `target_x` 语义——已核实 `timeline_eval` 中 `target_x/target_y` 为插值后的绝对目标坐标（`evaluate_param_field(..., node.transform.x, ...)`），故 `右移50` 映射为 `target_x = node.transform.x + 50`（浮点仅作几何坐标非时间），`左移50` 为 `node.transform.x - 50`，上下同理；`target_scale_x` 字段名已核对）；
         - 缩放：`放大1.5倍/缩小到0.8/scale 1.2` → `motion` `scale` `target_scale_x/target_scale_y`；
         - 透明度：`变透明到0.3/淡入到1` → `motion` `opacity` `target_opacity`；
         - 打字机：`打字机/逐字显示/typewriter`（text 目标节点）→ `text` `typewriter` `0 -> null`；
         - 高亮：`高亮/highlight` → `text` `highlight`（`from_char=0, to_char` 按文本长度估算或默认 4，颜色 `#ffcc00`）；
         - 镜头：`镜头右移100/推近到1.3/拉近/zoom 1.3`、`镜头抖动/shake`（可带 `seed` 或默认使用文档 seed）→ `camera` `camera_pan`/`camera_zoom`/`camera_shake`，target 用 `CAMERA_TARGET_ID`（已核实相机常量值为 `scene_camera`）；
         - 唇形：`嘴型A/嘴型O/viseme A` → `lip_sync` `viseme`。
       - 显式时长/起点：`持续1.5秒/for 2s` 改 duration；`第2秒开始/at 2.5s` 改 start；`相对音频<clip前8位或标签>` 或存在指定 `default_audio_clip_instance_id` 时设 `audio_relative`（由请求参数 `anchor_audio_clip_instance_id: str | None = None` 控制，简单可靠，不让 NLP 猜 clip id）。
     - 若 prompt 为空、未命中任何支持的动作模式、或指令文本疑似要求调用真实模型（如含 `真实调用GPT` 等——无需特殊关键字，统一只按支持动作解析），只要解析出 0 个有效 item 就抛 `DomainError("AI_DSL_UNPARSEABLE", ...)`（HTTP 422），返回 `suggestion` 列出支持的指令示例（如「小明 开心 持续0.5秒；小明 旋转45度 持续1秒；镜头推近到1.3」），绝不硬塞无关默认事件冒充理解成功。
   - `ai_timeline_service.propose_ai_timeline(service, scene_id, req: AiTimelineProposalRequest) -> AiTimelineProposalResponse`：
     - `AiTimelineProposalRequest`：`prompt: str = Field(min_length=1, max_length=10000)`、`profile_key: str = "text.mock_dsl"`（映射到内置插件 `mock.dsl_text`；本阶段仅允许 `runtime_kind="mock"` 的 profile 进入生成流程，外部禁用桩 profile 直接走禁用守卫抛 503）、`seed: int | None = None`、`base_timeline_revision: int = Field(ge=0)`（必须与当前 `scene_timelines` revision 一致，否则 409 `REVISION_CONFLICT`）、`anchor_audio_clip_instance_id: str | None = None`、`merge_with_existing: bool = True`。
     - 服务层从 profile 配置读取 `enabled` 与 `plugin_name`（profile_key 默认 `"text.mock_dsl"` 对应插件 `mock.dsl_text`），未启用抛 `MODEL_NOT_ENABLED`（503）提示用户先在「模型与 AI 适配器」面板启用 Mock；通过 `PluginRegistry.create("ai_adapter", plugin_name, params)` 得到 `MockTextModelAdapter` 并调 `generate(structured_prompt_payload_json, AdapterSwitchConfig(enabled=True, provider=..., model=...))` 得到 DSL JSON 字符串（`AdapterSwitchConfig` 的 `api_key` 仅在有已存密钥时从密钥服务读入内存传入适配器参数模型上下文，绝不写日志）——保证真实走「适配器接口 + 注册表 + 开关守卫」链路而非绕过接口直接调 planner。
     - 用 6-T2 编译器编译该 DSL（结合真实场景节点、fps、音频锚点起点映射），与当前已保存时间轴合并做语义预检（`semantic_check=True` 捕获重叠 DomainError 转为结构化报告而非 500）；返回 `AiTimelineProposalResponse`：
       - `proposal_sha256`（规范化 `dsl_document` + `base_timeline_revision` + `scene_id` 的哈希或文档 sha256——用规范化 `dsl_document` 的 sha256 与 `ai_origin.proposal_sha256` 对齐，另带 `context_sha256`）、`dsl_text`（美化 JSON 字符串）、`document`（`AnimationDslDocument`）、`compile`（`DslCompileResult`）、`proposed_events`（本次新增 `TimelineEventEntity`）、`base_timeline_revision`、`existing_event_count`、`projected_event_count`、`can_apply: bool`、`conflicts: list[dict]`（硬重叠/目标错误详情）、`warnings: list[ApiWarning]`、`adapter: ModelGenerationMeta`（`plugin_name/provider/model_name/mock=true/device_used="cpu"/elapsed_ms/prompt_sha256/notice`）、`notice`（「Mock 模拟，未调用真实模型；仅生成候选提案，未修改任何项目数据」）。
     - **纯内存预检**：不写项目 SQLite、不写 JSON 快照、不推进 revision、不产生 `operation_journal` 行。
   - 路由：
     - `POST /api/v1/projects/{project_id}/scenes/{scene_id}/ai-timeline/propose` → `AiTimelineProposalResponse`；
     - `POST /api/v1/projects/{project_id}/scenes/{scene_id}/dsl/compile` → `DslPreviewResponse`（手动/自定义 DSL 文本编译预览同样走该接口，前端审阅面板在「直接编辑 DSL JSON」模式下调用它得到预览）；
     - `GET /api/v1/projects/{project_id}/scenes/{scene_id}/ai-generations?limit=50` → `AiGenerationRecordListResponse`（`records: list[AiGenerationRecord]`、`total`）；
     - `POST /api/v1/projects/{project_id}/scenes/{scene_id}/ai-generations/{record_id}/verify` → `AiGenerationVerifyResult`（`record_id`、`proposal_hash_valid`、`events_present_in_saved_timeline`（按 record 记录的 `applied_event_ids` 检查当前已保存时间轴是否仍包含这些 id 及完整模型一致）、`current_timeline_revision`、`record_timeline_revision`、`detail`）。
   - 错误码 HTTP 映射（仅新增到 `main.py` `_ERROR_STATUS_MAP`，不改任何既有码值）：
     - `MODEL_NOT_ENABLED`: **503**（注意 `AdapterSwitchConfig` 直接函数调用 `ensure_adapter_enabled` 抛出的 `MODEL_NOT_ENABLED` 经 HTTP 也会是 503；先 Grep 旧测试是否经 HTTP 断言 `MODEL_NOT_ENABLED` == 400，若无 400 断言则设 503 安全，若有则设 409 或不加映射用默认并专门映射新错误码 `MODEL_PROFILE_NOT_ENABLED` → 503，实现前核实）；
     - `DSL_DOCUMENT_INVALID`: 422、`DSL_TARGET_AMBIGUOUS`: 422、`DSL_DUPLICATE_EVENT_ID`: 422、`DSL_FIELD_CONFLICT`: 422；
     - `AI_DSL_UNPARSEABLE`: 422、`AI_PROPOSAL_INTEGRITY_MISMATCH`: 422、`AI_PROPOSAL_EVENT_MISMATCH`: 422、`MODEL_DEVICE_UNAVAILABLE`: 422、`MODEL_SECRET_STORE_UNSUPPORTED`: 422、`MODEL_SECRET_DECRYPT_FAILED`: 500。
     - 已核实 `_ERROR_STATUS_MAP` 中原本无 `TIME_PRECISION_OVERFLOW` 与 `MODEL_NOT_ENABLED` 键，且旧测试仅断言直接调用 `ensure_adapter_enabled` 抛 `MODEL_NOT_ENABLED`、无任何旧测试断言二者的 HTTP 状态码；因此作为**新增键**映射 `TIME_PRECISION_OVERFLOW: 422` 与 `MODEL_NOT_ENABLED: 503`（不修改任何既有键值）。
3. **前端实现**：
   - 类型与客户端：`frontend/src/api/types.ts` 新增对应 TS interface（snake_case 与后端一致）；`frontend/src/api/client.ts` 新增 `getModelAdaptersOverview`、`putModelAdapterProfile`、`testModelAdapterProfile`、`generateMockText`（命名 `generateText`）、`generateImage`、`compileSceneDsl`、`proposeAiTimeline`、`listAiGenerations`、`verifyAiGeneration`，`saveSceneTimeline` 请求类型允许可选 `ai_origin`（查 `saveSceneTimeline` 当前签名，扩展可选字段兼容旧调用）。`App.tsx` 传给子组件 `api` 若用 `new ApiClient` 单例则直接可用。
   - **机器级配置面板 `frontend/src/modules/system/ModelAdaptersTab.tsx`**（懒加载）：
     - 挂载在「项目主页」`TabsRouter`：新增 `key: 'adapters'`，`label: '模型与 AI 适配器'`；未打开项目时当 `activeKey === 'adapters'` 直接渲染 `ModelAdaptersTab`（不渲染无项目 fallback Alert，或同时保留顶部轻提示均可，以方便配置为准），其余 activeKey 保持原样返回 `fallback + HealthHardwareTab`（旧 E2E 行为不变）。
     - 顶部菜单「工具/设置」第三项 label 改为 `'外部模型/AI 工具配置（模型与 AI 适配器）'`，key 仍为 `'future-ai-tools'`（不改 key 减少影响面），`case 'future-ai-tools'` 改为 `goHomeTab('adapters')`（不再弹 `Modal.info('未实现（计划阶段 6）')`）。先 Grep 全仓测试是否断言旧 label 或 `'未实现（计划阶段 6）'`（前面 Grep 已确认前端测试零匹配）。
     - 面板内容（`data-testid="model-adapters-tab"`）：
       - 顶部硬件与边界 Alert（`model-adapters-boundary-alert`）：展示 CPU 核数/内存/GPU 名称与显存；显著说明「阶段 6 提供通用适配接口、确定性 Mock 与外部模型禁用守卫；外部模型接口即使启用也不会联网。Mock 输出均标注 mock=true，Mock 图片仅在内存预览，不写入素材库。」
       - 适配器 Profile 列表（Table 或卡片，`data-testid="model-profile-table"`，每行 `data-testid="model-profile-row-${profile_key}"`）：列显示名称/profile_key、插件名与类型 Tag（`Mock 模拟` 蓝 / `外部预留·禁用桩` 橙）、启用开关（Switch，`data-testid="model-profile-enable-${profile_key}"`，切换即提交 PUT 保存 enabled）、模型名、设备选择（cpu/cuda/auto）与显存预算、密钥状态（`未设置` / `已加密保存 ****xxxx`）、操作按钮「配置」(`data-testid="model-profile-edit-${profile_key}"`) 与「本地自检」(`data-testid="model-profile-test-${profile_key}"`)。
       - 「编辑模型适配器配置」Modal（`data-testid="model-profile-modal"`）：`enabled` Switch、`model_name` Input、`base_url` Input、`device` Select（cpu/cuda/auto）、`vram_budget_mb` InputNumber、`allow_cpu_fallback` Switch、`timeout_sec` InputNumber、`seed` InputNumber、`temperature` InputNumber、`api_key_env_var` Input、`api_key` Input.Password（`placeholder="留空表示不修改；输入新值加密保存；勾选下方清除则删除"`，`data-testid="model-api-key-input"`，不回填任何值）、清除密钥 Checkbox（`data-testid="model-api-key-clear"`）；保存按钮 `data-testid="model-profile-save-btn"`。保存成功 `message.success` 并刷新 overview，Modal 内显示返回的 `api_key_masked` 与 `device_resolved`/`device_fallback`。
       - 自检结果区（`data-testid="model-test-result"`，展示 `network_contacted=false` 与返回说明）。
       - Mock 适配器测试体验卡（`data-testid="mock-playground-card"`）：选择已启用的 Mock 文本/图像 profile 或直接填 `text.mock_dsl` / `image.mock` 的 key，输入 prompt 点「运行 Mock 文本」(`data-testid="mock-text-run-btn"`) / 「运行 Mock 生图」(`data-testid="mock-image-run-btn"`)：展示返回的 `mock=true` 标签、`notice` 文案、文本输出（`mock-text-output`）或 PNG 图片预览 `<img>`（`mock-image-preview`）与 sha256；外部桩 profile 也可在此输入点击运行以实测展示 503 禁用错误提示（`model-run-error` 区域显示错误码 `MODEL_FEATURE_NOT_CONFIGURED` 与「不会联网/未接入」说明）。
       - TTS / 强制对齐只读状态卡（复用 `api` 请求 `GET /api/v1/audio-adapters`，显示 `enabled` 与「模型功能尚未配置」并说明沿用阶段 5 禁用接口）。
   - **场景时间轴 AI / DSL 生成入口**（集成进 `MotionExpressionPage.tsx` 的 `TimelineTab`，不新增顶部第 6 子标签，保住 `动作与表情` 5 子标签结构与既有测试）：
     - 在场景时间轴顶部工具区（`add-timeline-event-btn` 附近 Card 上方或工具栏内）新增按钮 `data-testid="open-ai-dsl-btn"`「AI / DSL 生成时间轴」，点击打开 Modal/Drawer（宽 980，`data-testid="ai-dsl-modal"`）。
     - 弹窗内：
       - 适配器选择 Select（`data-testid="ai-dsl-profile-select"`，默认 `text.mock_dsl`；若该 profile 尚未启用，提供「一键启用内置 Mock 剧本适配器」按钮 `data-testid="ai-dsl-enable-mock-btn"` 调 PUT 启用——显式用户点击，不偷偷启用）；显示当前 profile 的 `enabled`/`mock` 状态与「不会调用真实外部模型」说明。
       - 模式 Tabs：`prompt`（「自然语言指令 → Mock DSL」，TextArea `data-testid="ai-prompt-input"` + 「生成候选提案（预检）」按钮 `data-testid="ai-propose-btn"`）与 `dsl`（「直接编辑 / 粘贴 DSL JSON」，TextArea `data-testid="ai-dsl-json-input"`（默认填入一份示例 DSL 模板或最近一次提案的 `dsl_text`）+「编译并预检」按钮 `data-testid="ai-dsl-compile-btn"`）。
       - 预检结果区（`data-testid="ai-dsl-preview-panel"`）：显示 `proposal_sha256`（`ai-proposal-sha-tag`）、新增事件数、合并后事件数、`can_apply`（Tag `ai-can-apply-tag`）、错误/冲突列表（`ai-dsl-issues`）与警告列表；列出每个拟新增事件的摘要表格（id、target、channel、start/end、anchor）。
       - 提示用户：「应用只写入当前时间轴本地草稿并进入撤销栈（可 Ctrl+Z 撤销 / Ctrl+Y 重做），不会立即写库；确认画布预览无误后，点击「保存时间轴」才会连同生成记录一起提交。」
       - 按钮「应用到本地草稿（可撤销）」（`data-testid="ai-apply-draft-btn"`，仅当 `preview_events` 非空且客户端预检通过时可用）：在 `TimelineTab` 内把 `proposed_events` 追加（或按选择替换策略——固定为**追加到当前 draft.events**，若本地 draft 已有未保存更改则基于本地 draft 合并并做 `validateSceneTimelineClient` 预检）通过既有 `applyDraft(nextDraft, null, label='AI/DSL 生成提案应用')` 写入本地草稿与 `sceneTimelineScope` 历史栈；同时把 `pendingAiOriginRef.current` 设为构造好的 `AiGenerationOrigin`（含 `candidate_event_ids`）；设置 `previewTimeUs` 跳到首个提案事件起点便于在下方实时预览画布查看；关闭 Modal（或保留打开均可——关闭方便立刻看到草稿变化与撤销栈），`message.success('已应用到本地时间轴草稿（尚未写入 SQLite，可撤销）')`。
     - `TimelineTab` 的 `saveTimeline`：在 PUT body 中带上 `ai_origin: pendingAiOriginRef.current`（仅当 `pendingAiOriginRef.current !== null` 时附加该键；普通手动编辑保存不传该键，保持原请求形状），保存成功且返回 `ai_generation_record` 时清空 `pendingAiOriginRef.current = null` 并 `message.success` 提示已同步记录生成记录 `record_id`；若保存失败（如 409 重叠或 revision 冲突），保留 `pendingAiOriginRef` 与本地草稿供修正重试。切换场景 / 重载时间轴 / 放弃更改时清空 `pendingAiOriginRef.current`。
     - 在「事件精确参数编辑」Card 下方或旁边新增一张紧凑卡片「AI / DSL 生成记录（已落库）」(`data-testid="ai-generation-records-card"`)：进入场景或保存成功后自动 `listAiGenerations`，展示条数（`data-testid="ai-generation-count"`）与最近记录表格（record_id 前 12 位、模型/plugin、`mock` Tag、prompt 摘要、`timeline_revision_before → timeline_revision`、操作按钮「核验」(`data-testid="ai-gen-verify-${record_id}"`) 点击调 `verify` 并在 `ai-gen-verify-result` 显示核验结论）。不遮挡既有画布与编辑器布局。
4. **前端纯函数模型与 Node 测试**：把提案事件合并入本地草稿与构造 `AiGenerationOrigin` 的纯逻辑抽到 `frontend/src/modules/motion/aiDraftModel.ts`（纯函数：`mergeProposalIntoTimelineDraft(draft, proposedEvents, fpsNum, fpsDen, audioAnchorMap, existingTimelineEventsForOverlapCheck)`、`buildAiGenerationOrigin(...)`），新增 `frontend/src/modules/motion/aiDraftModel.test.ts` 覆盖合并、id 冲突拦截、客户端重叠预检与 `AiGenerationOrigin` 构造。既有 `timelineDraftModel` 不改动（直接调用既有 `SceneTimelineDraft` 结构生成新对象）。

### 6-T4 统一验收、Schema 导出、性能基准、真实 Chrome CDP E2E 与文档收尾

1. **Schema 与契约**：所有阶段 6 新增 Pydantic 模型（以及 `AiGenerationOrigin`）注册 `SCHEMA_EXPORTS`；运行 `backend/scripts/export_schemas.py` 后提交全部新增 `contracts/schemas/*.json` 及 `dsl_compiler_vectors.json`。`run_tests.ps1` 五步门禁全绿（步骤 1 Schema 导出无未提交 diff——在提交前先行导出并 commit，或验收前最终 HEAD 上验证导出后工作区干净；严格照阶段 5 做法：最终报告 commit 包含最新 Schema，在最终 HEAD 复跑 `run_tests.ps1` 后 `git status --short` 必须为空）。
2. **性能基准 `backend/scripts/benchmark_stage6.py`** → `docs/stage-reports/6-benchmark-raw.json`（`pure_cpu=true, gpu_used=false`，临时根在 `%TEMP%` 且 `finally` 清理，核验 `temp_root_removed=true`）：
   - 200 项混合 DSL（seconds + frame + 音频锚点）纯编译 + 语义预检（100 次迭代 mean/p95）；
   - 1000 项 DSL 纯编译（语义关闭，测编译吞吐）；
   - Mock 指令解析 propose 端到端服务调用（含注册表、编译与预检，50 次）；
   - Mock 256×256 PNG 纯内存生成与 base64（50 次）；
   - DPAPI 密钥加密+解密往返与配置 `get/put`（`app.db` 临时实例，50 次）；
   - AI propose HTTP API `TestClient` p95（临时 `DVDS_HOME`）；
   - 设定明确、非虚高的验收门槛（如 200 项编译预检 mean < 200ms、1000 项纯编译 mean < 150ms、propose 服务 mean < 300ms、Mock PNG mean < 50ms），全部实测通过才写入报告。
3. **真实 Chrome CDP E2E**：`scripts/run_stage6_e2e.ps1` + `scripts/stage6_e2e_cdp.mjs`（参照阶段 5 模板复制新建，不改 stage5 脚本；单端口 8000 + Chrome `--remote-debugging-port=9333`，临时 `%TEMP%\dvds_s6_e2e_xxxx` 作为项目目录与 `DVDS_HOME`；AST 审计与清理核验同阶段 5 标准）。
   - E2E 场景覆盖（编号 I.1–I.8）：
     - I.1 创建测试项目（含角色实例「主角」、道具节点、文本节点、音频 WAV 导入与时间轴音频片段作为锚点夹具；夹具预置部分明确记录 `api_fixture_preset_disclosed`）；
     - I.2 无项目状态顶部「工具/设置 → 外部模型/AI 工具配置」进入 `model-adapters-tab`（新建一个独立浏览器阶段：在创建项目前先打开该面板验证未开项目可配置，然后再建项目；之后 `工具/设置` 菜单再次进入项目主页 `adapters` 标签）——真实鼠标键盘配置外部 `text.deepseek`：`enabled` 开关打开、填 `base_url`、`api_key` 输入测试密钥串、保存；断言界面只显示掩码（不包含完整密钥）、数据库 `DVDS_HOME/app.db` 文件二进制内容与 `DVDS_HOME/secrets/model_api_keys.json` 文件字节均不包含该密钥明文字符串、且密钥文件存在（通过 Python 子进程读文件验证）；运行 Mock 文本 playground 与 Mock 生图 playground，截图展示 `mock=true` 与 PNG 图像；点击外部桩 text-generate 展示 `MODEL_FEATURE_NOT_CONFIGURED` 503 错误提示；对 `device=cuda, vram_budget_mb=8192`（本机 GT 730 2GB 不足 8GB）实测 `device_fallback=true` 回退 cpu 的展示。
     - I.3 进入「动作与表情 → 场景时间轴」：未启用 `text.mock_dsl` 时点击 AI 生成 → 提示 `MODEL_NOT_ENABLED` 或显示未启用状态；点击「一键启用内置 Mock 剧本适配器」后输入自然语言指令（含目标角色名、开心表情、旋转、镜头推近与显式持续时间）→ 点「生成候选提案」→ 断言预览面板列出事件且提示未修改数据库（服务端 `scene_timeline` revision 仍不变、draft 仍无未保存标记）→ 点「应用到本地草稿」→ 断言出现 `时间轴未保存更改` Tag、revision Tag 未变、画布游标处预览摘要变化。
     - I.4 Ctrl+Z 撤销应用 → 草稿恢复干净（无 `时间轴未保存更改` Tag、事件数回到原值）；Ctrl+Y 重做恢复提案事件；点击「保存时间轴」→ revision +1、`时间轴草稿已保存`、下方 AI 生成记录卡片出现 1 条记录（`mock` 标签与 revision 推进正确），点击「核验」显示哈希与事件核验通过。截图展示提案应用前后与保存后的生成记录。
     - I.5 直接 DSL JSON 模式：粘贴带非整微秒秒值（如 `"0.0000005"` 秒）且无舍入的 DSL → 编译预检返回/展示 `TIME_PRECISION_OVERFLOW`，应用按钮禁用或不可产生合法提案；粘贴同通道硬重叠两个事件的 DSL → 预检 `can_apply=false` 或冲突提示，时间轴草稿与 DB revision 均不变。换成合法 `audio_relative`（引用已导入音频片段，offset 负值或正值秒）与帧模式 DSL 编译成功。
     - I.6 切换外部禁用桩 profile（如 `text.deepseek`）尝试 AI 提案 → 显示 `MODEL_FEATURE_NOT_CONFIGURED`（503），提案为空且时间轴不变。
     - I.7 关闭项目（先保证草稿已保存或无未保存更改走正常关闭）→ 重新打开项目 → 进入场景时间轴，时间轴事件、revision 与 AI 生成记录完整恢复；执行备份（项目主页备份标签触发或经 UI/API 预置备份后回写说明）→ 应用另一组 AI/DSL 事件推进 revision → 恢复备份 → 断言时间轴与生成记录列表都回退到备份时刻（验证生成记录随 SQLite 备份恢复）。
     - I.8 全链路核验：0 未捕获异常（`Runtime.exceptionThrown`）、0 `console.error`；核验 `interactionAudit` 区分 `real_ui_mouse_keyboard_input` 与 `api_fixture_preset_disclosed`；截图 ≥ 10 张存入 `docs/stage-reports/screenshots-6/`，无 `99_e2e_failure.png`（成功时）与 `*-progress.json` 残留。
   - 运行后检查 runner cleanup：`temp_root_removed=true`、`port_8000_listening_after=false`、`port_9333_listening_after=false`、`leftover_test_processes_after=0`、`localappdata_2dvds` 未新增未触碰（与运行前状态一致）、无残留 `ffmpeg/ffprobe` 进程；用 `Read` **实看至少 4 张关键截图**并记录目检结论。
4. **文档同步更新**：`README.md`、`docs/architecture.md`、`docs/modules.md`、`docs/api.md`（新增模型适配器与 DSL/AI 时间轴 API 清单、错误码、密钥安全与无网络声明）、`docs/animation-dsl.md`（把外部「秒/帧/音频锚点/目标名」剧本 DSL 标记为阶段 6 已实现并写完整规范、示例与精度规则；保留关键帧曲线编辑器与 GSAP 未实现说明）、`docs/data-schema.md`（说明项目 DB 仍为 v6、生成记录存于 `operation_journal` 的 `ai_generation_record` 行、同事务原子性与 save-as 清空账本边界、机器级配置在 `app.db`、密钥在 DPAPI 文件）、`docs/development.md`（新增阶段 6 测试/基准/E2E 命令）、`docs/tech-debt.md`（非关键问题如：Mock NLP 仅覆盖预定义关键词模板、外部真实推理执行器待后续授权阶段接入、多模态文件读取接口未实例化、生成记录随 save-as 账本清空、TTS/对齐真实模型仍未接入等，编号从 **TD-034** 起连续分配）。
5. **三态报告 `docs/stage-reports/6.md`**：按本方案第 4 节 A–K 编号逐项列出三态列（严格只用 `已实测通过` / `已实现未实测` / `未做`，用脚本核验编号齐全、状态合法、引用的测试文件与函数/截图路径存在）。附：
   - 基线 `66050bb` diff 统计、既有测试文件零改动核验（列出 `git diff 66050bb -- backend/tests/test_stage1b* ...` 无输出证据、唯一改动的既有后端文件与前端文件清单）、`0001`–`0006` SQL 与 `migrator.py`/`schemas/api.py`/`plugins/registry.py`/`navConfig.ts` 零改动核验；
   - 五步门禁最终结果与原始计数（pytest 总数、Schema 总数、Node tests/pass/fail、build 状态）；
   - 性能基准表（实测数值与门槛）；
   - E2E 逐项结果、交互审计统计（真实 UI 步骤 vs API 预置步骤明确分开）与 cleanup 结果；
   - 截图目检记录（至少 4 张逐张描述实际看到的 UI 元素与文字）；
   - 遗留边界与阶段 7 前置条件（完整 FFmpeg 需用户配置、本机 GT 730 无现代 NVENC 不可伪造编码实测等）。
   - 本地 commit 后用 `present_files` 交付 `6.md`（附 `6-e2e-raw.json` 与 `6-benchmark-raw.json`）并停止，**绝不提前进入阶段 7**。

## 4. 验收标准（三态编号 A–K）

- **A. 通用适配器契约与插件化**：继承 1A `TextModelAdapter`/`ImageGenerationAdapter`，`ensure_adapter_enabled` 守卫生效；`PluginRegistry` 注册 `ai_adapter` 插件全部满足强类型 `params_model`（`extra='forbid'`）、semver 与主版本 `1` 校验；核心通过注册表工厂实例化；`AdapterSwitchConfig` 与 `DEFAULT_PLUGIN_CATEGORIES`（8 项）零改动。
- **B. 机器级配置与密钥安全**：非密钥配置持久化于临时 `DVDS_HOME/app.db`（默认全部 `enabled=false`）；API Key 经 Windows DPAPI 加密存 `DVDS_HOME/secrets/model_api_keys.json`（原子写入），磁盘、`app.db`、项目目录、项目 SQLite、快照 JSON、API 响应、错误详情与日志均不含明文；API 响应只给 `has_api_key`/`api_key_masked`/`api_key_source`；密钥设置/覆盖/保留/清除分支正确；支持环境变量引用且不回传环境变量值。
- **C. Mock 与外部禁用守卫**：Mock 文本与图像同输入同 seed 确定性一致、响应强制 `mock=true` 与明确提示文案；Mock 图像纯内存 PNG 合法可解码，`persisted=false`，不写磁盘/素材库/资产表；Mock 未启用调用抛 503 `MODEL_NOT_ENABLED`；外部禁用桩即使 `enabled=true` 且配置密钥/base_url 仍一律抛 503 `MODEL_FEATURE_NOT_CONFIGURED`；静态 AST 审计证明适配器与配置服务无网络库或子进程调用；阶段 5 TTS/对齐接口 503 行为零回归。
- **D. 硬件画像与设备预算**：配置支持 `cpu/cuda/auto`、`vram_budget_mb`、`allow_cpu_fallback`；无可用 CUDA 或显存预算不足时按 `allow_cpu_fallback` 明确回退 `cpu`（返回 `device_fallback=true` 与原因）或抛 422 `MODEL_DEVICE_UNAVAILABLE`；面板展示本机真实硬件画像。
- **E. 外部剧本 DSL 编译内核**：支持秒十进制字符串（精确转整数微秒 `seconds_to_us`，非整微秒默认 `TIME_PRECISION_OVERFLOW` 拒绝，显式 `rounding` 或 `align_to='frame'` 才转换）与整数帧 `FrameSpan`；支持 `audio_relative` 偏移、命名目标解析与同名歧义拒绝、确定性事件 ID 与自定义 ID 查重；编译纯函数无副作用；Python 与 TS 同构编译器共享向量输出完全一致。
- **F. 语义预检与纯预览隔离**：编译/提案预检复用 `validate_scene_timeline_events`（目标类型匹配、硬重叠拦截、未解析音频锚点拦截、软重叠 `allow_overlap=True` 产生警告），并检查与已保存事件的合并冲突；纯预览与 propose 接口不写库、不推进任何 `revision`、不写 `operation_journal` 新行。
- **G. AI 提案→本地草稿→手动保存闭环与生成记录**：Mock 指令解析确定性且无法理解的指令报 422 `AI_DSL_UNPARSEABLE` 不编造事件；前端「应用到本地草稿」只改本地 draft 并进 `scene_timeline` 撤销栈（可撤销/重做），不自动写库；用户手动保存携带 `ai_origin` 时在同一事务内推进 `scene_timelines` revision、同步快照并写入完整 `AiGenerationRecord`（含上下文真实版本摘要、proposal/prompt 哈希、候选事件 id 集合），后端校验哈希与事件对账防伪造；查询与核验接口正确。
- **H. 前端配置面板与导航纪律**：顶部「外部模型/AI 工具配置」进入真实 `ModelAdaptersTab`（无项目与有项目均可配置），不再弹未实现占位；模型面板支持 profile 编辑、密钥密码框不回填、自检、Mock 文本/图像试运行与外部 503 演示；场景时间轴内集成「AI / DSL 生成时间轴」审阅弹窗与已落库生成记录卡片；左导航仍严格 6 项且「视频制作」占位，`navConfig.ts` 零改动；动作与表情仍为原 5 个子标签。
- **I. 持久化、恢复与数据安全**：项目 DB 保持 v6，`0001`–`0006` SQL、`migrator.py` 与全部既有测试文件 **0 行改动**；`ai_origin=None` 旧路径保存行为不变；`REVISION_CONFLICT` 与 `command_id` 幂等/冲突语义不回退；关闭重开时间轴与生成记录完整；备份恢复后时间轴与生成记录均回退到备份时刻；不修改桌面原文件，不污染真实 `%LOCALAPPDATA%\2dvds`。
- **J. 性能基准**：`benchmark_stage6.py` 实测 DSL 编译预检、批量编译、propose 服务、Mock PNG 内存生成、DPAPI 加解密、HTTP propose API，全部达到本方案设定的非虚高门槛，`pure_cpu=true, gpu_used=false`，临时根完全清理。
- **K. 门禁、真实 Chrome CDP E2E 与文档交付**：`run_tests.ps1` 五步门禁在最终 HEAD 全绿且 `git status --short` 干净；真实 Chrome E2E 覆盖 I.1–I.8 全部通过，0 uncaught、0 `console.error`，cleanup 核验通过，≥ 4 张关键截图经实看目检；UI 真实操作与 API 预置夹具明确分列；文档与 `docs/stage-reports/6.md` 三态报告完整交付并停下等待验收，不进入阶段 7。

## 5. 基线保护清单与测试白名单

- **测试修改白名单：空集（0 个既有测试文件允许修改）**。所有新增测试放在新文件 `backend/tests/test_stage6_*.py` 与 `frontend/src/modules/motion/*.test.ts`（新文件）。若实施中发现确实必须改某个旧测试，必须先停下核对原因并记录到方案变更说明，绝不放宽旧断言。
- **零改动保护清单**（实施中及收尾逐一 `git diff 66050bb -- <path>` 核验为空）：
  - `backend/app/db/project_migrations/0001_core.sql` … `0006_audio.sql`
  - `backend/app/db/app_migrations/0001_app_core.sql`、`0002_system_fonts.sql`
  - `backend/app/db/migrator.py`（`LATEST_PROJECT_DB_VERSION=6`、`LATEST_APP_DB_VERSION=2` 不变）
  - `backend/app/schemas/api.py`（`AdapterSwitchConfig` 原样保留）
  - `backend/app/plugins/registry.py`（`DEFAULT_PLUGIN_CATEGORIES` 8 项与校验规则原样保留）
  - `backend/app/adapters/ai/base.py`、`backend/app/core/audio_adapters.py`、`backend/app/api/v1/audio_adapters.py`（阶段 5 TTS/对齐禁用执行器与路由不动）
  - `frontend/src/workspace/navConfig.ts` 及所有既有 `frontend/**/*.test.ts` 文件
  - `scripts/run_tests.ps1`、`scripts/run_stage5_e2e.ps1`、`scripts/stage5_e2e_cdp.mjs`
  - 桌面所有原文件
- 允许修改的既有生产/文档文件（精确范围）：
  - 后端：`backend/app/main.py`（仅加新路由 include 与新错误码映射）、`backend/app/schemas/__init__.py`（仅注册新 Schema 导出）、`backend/app/schemas/motion.py`（仅给 `SaveSceneTimelineRequest`/`SaveSceneTimelineResult` 加默认 `None` 可选字段与导入）、`backend/app/services/motion_service.py`（仅在 `save_scene_timeline` 事务内增加 `ai_origin` 处理与结果回填、journal 写入，不改变无 `ai_origin` 分支逻辑）、`backend/app/services/app_db_service.py`（仅新增模型配置 KV 读写方法）。
  - 前端：`frontend/src/api/types.ts`、`frontend/src/api/client.ts`、`frontend/src/App.tsx`（顶部菜单 label/跳转、`ModelAdaptersTab` 懒加载与 `TabsRouter` 的 `adapters` 分支）、`frontend/src/modules/motion/MotionExpressionPage.tsx`（`TimelineTab` 工具栏按钮、AI/DSL Modal 组件挂载、`saveTimeline` 可选携带 `ai_origin`、`pendingAiOriginRef` 管理与生成记录卡片）。
  - 新增模块与脚本：`backend/app/schemas/model_adapter.py`、`backend/app/schemas/dsl.py`、`backend/app/adapters/model/*`、`backend/app/core/dpapi.py`、`backend/app/core/dsl_compiler.py`、`backend/app/core/mock_dsl_planner.py`、`backend/app/services/model_config_service.py`、`backend/app/services/ai_timeline_service.py`、`backend/app/api/v1/model_adapters.py`、`backend/app/api/v1/ai_timeline.py`、`backend/tests/test_stage6_*.py`、`backend/scripts/benchmark_stage6.py`、`backend/scripts/generate_stage6_vectors.py`、`contracts/vectors/dsl_compiler_vectors.json`、`contracts/schemas/*.json`（新增文件）、`frontend/src/modules/system/ModelAdaptersTab.tsx`、`frontend/src/modules/motion/dslCompiler.ts`、`frontend/src/modules/motion/aiDraftModel.ts` 及对应新 `.test.ts`、`scripts/run_stage6_e2e.ps1`、`scripts/stage6_e2e_cdp.mjs`、各文档与 `docs/stage-reports/6*`。

## 6. 每子阶段门禁与提交纪律

- **6-T1 完成门禁**：Schema 导出无遗漏、`pytest` 全量通过（196 + 新增 T1 测试）、外部桩/密钥脱敏/AST 审计全绿 → 本地 commit `阶段6-T1: ...`。
- **6-T2 完成门禁**：`pytest` 全量通过、`npm run typecheck`、`npm run test:core`（74 + 新增 DSL TS 测试）通过、共享向量 Python/Node 双向一致 → 本地 commit `阶段6-T2: ...`。
- **6-T3 完成门禁**：`pytest` 全量通过、`npm run typecheck`、`npm run test:core`、`npm run build` 通过；用 `TestClient` 或本地临时服务手工冒烟 propose→保存→重开→恢复链路 → 本地 commit `阶段6-T3: ...`。
- **6-T4 完成门禁**：五步门禁全绿（最终 HEAD 复跑一次且 `git status --short` 为空）、基准达标、真实 Chrome E2E 全通过、截图目检 ≥ 4 张、三态报告与文档核验 → 本地 commit `阶段6: 完成阶段6统一验收与三态报告` → `present_files` 交付并停止等待用户验收。