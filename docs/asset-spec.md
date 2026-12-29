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
