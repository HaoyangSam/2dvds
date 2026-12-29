# 素材与项目目录规范

## 项目目录规划（1B 起随项目管理落盘）

```
<project_root>/
├── project.sqlite3            # 结构化数据唯一事实源（1A-2）
├── project.json               # 最新 revision 的只读导出快照（1A-2）
├── assets/
│   ├── images/                # 位图/插画
│   ├── svg/                   # 矢量素材
│   ├── audio/                 # 导入或外部生成的音频文件（后续阶段）
│   ├── fonts/                 # 仅用户显式导入项目的字体文件（系统字体不复制进来）
│   └── effects/               # 特效参数或外部资源
├── characters/                # 角色定义 JSON 导出及部件引用（角色实体内部引用 asset_id + revision）
│   └── parts/                 # 可选的角色部件素材目录（按角色归类，避免无意义深层嵌套）
├── scenes/                    # 场景快照/交换文件
├── backups/                   # 手动/自动备份、pre_restore 保护备份
│   ├── orphan_quarantine/     # 对账后由用户选择移入隔离的软件中断残留文件（不直接删除）
│   └── recovery_drafts/       # 用户导出的恢复草稿参考副本（1A-3）
└── cache/                     # 可再生的预览/解码缓存（另存为时不复制）
```

## 素材路径与引用规则（Schema 已实现校验）

- 项目内部相对路径统一使用正斜杠 `/`，禁止盘符（`C:`）、绝对路径（`/...`）、反斜杠、空段、`.` 与 `..` 段（`validate_project_relative_path` 已实现并测试）。
- 文件 SHA-256 为小写 64 位十六进制；`AssetEntity` 的 `type` 固定为 `"asset"`，素材种类由 `asset_type`（`image | svg | audio | font | effect | other`）表达，避免 `type` 字段一词多义。
- 资产内容更新产生新的不可变 `AssetVersion`（递增 `asset_revision`），引用方（`ResourceRef` / `AssetReference`）绑定具体 `asset_revision`，避免替换底图后旧场景静默变脸。
- `tags` 自动去除首尾空白、忽略空串并拒绝重复项。

## 二进制文件安全对账（1A-3 机制，1B 已接入字体导入）

- 上传/导入写入先落临时文件，再按 `file_operation_journal` 预写账本（`pending` → 移动正式文件 → 写资产表并改 `committed`）执行。
- 项目打开对账发现的残留文件分两类处理：
  - 账本证明由软件本次/中断写入创建且 `sha256 == expected_sha256`：提供“恢复入库”或“移入 `backups/orphan_quarantine/` 隔离”选项，由用户确认。
  - 用户手动拷入的文件：不删、不改名，只作为未索引文件提示或等待用户导入。

## 阶段 1B 实际落盘与资产表接入规则（已实测）

1. **项目新建/迁移打开时创建的目录**：`assets/fonts`、`characters/parts`、`cache/.incoming`、`scenes`（扁平够用，其余 `assets/images` 等按需再建）。
2. **字体导入落盘与命名**：
   - 仅接受 `.ttf`、`.otf`、`.woff`、`.woff2` 单字体文件；`.ttc` 上传明确拒绝（422 `FONT_COLLECTION_IMPORT_UNSUPPORTED`），系统 `.ttc` 可扫描 `face_index` 引用与预览；`.fon` 不支持（系统扫描标记 `supported=0`，上传按不支持扩展名拒绝）。
   - 上传原始文件名仅取 basename 记入 `assets.original_filename` / `project_fonts.original_filename` 供显示追溯（如伪造 `C:\fakepath\../../evil.ttf` 上传，落盘名仍是后端生成的 `asset_<32hex>_v1.ttf`，绝不逃出 `assets/fonts/`）；数据库与 `project.json` **不存任何本机源路径或用户临时目录路径**。
   - 流式写入 `cache/.incoming/<uuid>.tmp`，校验通过后经 `file_operation_journal` 预写 `pending` 与 `os.replace` 原子移动到 **`assets/fonts/<font_asset_id>_v1.<ext>`**。
   - 同事务写入 `assets`（`asset_type='font'`）、`asset_revisions`（`asset_revision=1`）与 `project_fonts`（`source_type='project_imported'`），并在 `asset_references` 写 `ref_role='font_file'` 关联；移除项目字体登记只删 `project_fonts` 行，**保留 `assets` 历史资产记录与磁盘文件**（满足资产不可变与非引用安全审计）。
3. **系统字体与 `assets` 表的关系**：系统字体仅在 `project_fonts` 写一行身份引用（`source_type='system'`，`font_asset_id=NULL`、`relative_path=NULL`），**不写入 `assets` 表**，也不向项目 `assets/fonts/` 复制任何文件；系统绝对路径只存于本机 `DVDS_HOME/app.db` 的 `system_fonts.font_file_path`。
4. **哈希去重**：同一内容（相同 SHA-256）的字体再次上传时，命中 `assets.sha256`（`idx_assets_sha256` 索引），直接复用已有 `asset_id` 并关联或返回原 `font_id`（`deduplicated=True`），磁盘上不产生重复字体文件。

---

## 阶段 2：光栅图片素材规范与不可变版本

1. **支持格式与真实性校验**：仅 `.png`、`.jpg`、`.jpeg`、`.webp`。后端使用 Pillow `Image.open(...).verify()` 二次校验并重新打开读取真实 `width/height/mime_type`，拒绝改扩展名的文本/伪头、截断损坏文件与超大尺寸/超字节数（默认上限 50MB）。SVG 与音频文件本阶段不提供上传导入（安全与范围限制）。
2. **落盘位置**：`assets/images/<asset_id>_v<asset_revision>.<ext>`（项目相对路径写入 `asset_revisions.relative_path`）。目录首次导入图片时按需创建；`ProjectService` 初始化建项目目录列表中**不包含** `assets/images`（保护 1A 目录断言兼容）。
3. **不可变历史版本与钉住引用**：
   - 首次导入创建 `asset_id` 与 `asset_revision=1`；重复上传相同 SHA-256 字节返回 `deduplicated=true`，不新建资产行也不写重复文件。
   - 「替换为新版本」生成 `asset_revision+1` 独立文件并更新 `assets.current_revision`，旧版本文件和 `asset_revisions` 行永久保留。
   - 角色部件的 `asset_id + asset_revision` 不会自动跟随 `current_revision` 改变。前端在 `asset_references` / `current_revision` 对比发现存在更新版本时显示「有新版本」提示，只有用户点击「升级到最新素材版本」并手动保存角色后才更新绑定并同步 `asset_references`。
4. **移除与清理边界**：被引用的素材（含角色部件引用或字体引用）禁止移除登记（`409 ASSET_IN_USE`）；无引用素材移除登记只删除 `assets` 相关元数据记录，磁盘原图片文件保留不物理删除，由孤儿文件扫描/隔离机制处理。字体文件导入仍必须走 1B「字体管理」的许可确认门禁（许可勾选、系统字体只引用不复制、`.ttc` 上传限制不变），素材库不绕过字体许可流程。
5. **内容读取与前端缓存**：`/content?asset_revision=N` 支持 ETag（内容 SHA-256）与 `304 Not Modified`，避免重复下载不可变版本字节；前端预览 Blob 使用 LRU 缓存（默认预算 32MB / 256 条），缓存键与内容版本绑定，防止旧图串到新版本上。


## 阶段 3：场景与表情对素材版本的引用规范

1. **场景钉住不可变版本**：背景图（`background_image`）与道具图（`prop_image`）节点均持久化具体 `(asset_id, asset_revision)`，指向 `asset_revisions` 真实存在的版本文件 `assets/images/<asset_id>_v<rev>.<ext>`。素材「替换为新版本」只推进 `assets.current_revision` 并新增不可变文件，不改场景任何节点的 `asset_revision`，也不改 `asset_references` 目标版本。
2. **升级与保存边界**：前端对比节点绑定版本与 `assets.current_revision`，在场景节点上显示「有新版本」提示（`scene-node-new-version-tag`）；只有用户点击「升级到最新素材版本」按钮才把本地草稿中的 `asset_revision` 改为新版本，手动保存场景成功后才把 DB 与 `asset_references` 更新到 v2。预览仍在钉住版本上正常显示（v1 文件不删不改，`/content?asset_revision=1` 返回 200 且 SHA-256 与 v1 一致，ETag 匹配 `If-None-Match` 返回 304）。
3. **引用查询标签与角色区分**：
   - 场景背景/道具引用在 `/assets/{asset_id}/references` 中 `source_type` 分别为 `scene_background` / `scene_prop`，`ref_role` 分别为 `background_image` / `prop_image`；`label` 形如 `场景「<场景名>」背景节点「<节点名>」` 或 `场景「<场景名>」道具节点「<节点名>」`。
   - 表情映射覆盖换图引用 `source_type='expression_part'`、`ref_role='component_image'`，`label` 形如 `角色「<角色名>」部件「<部件名>」（表情映射）`。
4. **移除与删除边界**：只要素材仍被任一场景节点、角色部件、表情映射换图或项目字体引用，移除登记返回 `409 ASSET_IN_USE`。场景删除/解除引用后若已无引用可移除登记，移除登记只清理元数据与引用记录，**绝不物理删除 `assets/images/` 下不可变文件**（已实测移除后原文件仍在盘）。场景引用的图片被外部移走或篡改时，`/assets/integrity` 报告对应 `asset_id` 的 `issue_kind='missing_file'` 或 `'sha256_mismatch'`。所有图片路径仅存项目相对路径，另存副本中全部历史版本文件逐一保留且 SHA-256 不变。
