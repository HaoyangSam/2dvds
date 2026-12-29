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

## 二进制文件安全对账（1A-3 通用机制，1B 接字体）

- 上传/导入写入先落临时文件，再按 `file_operation_journal` 预写账本（`pending` → 移动正式文件 → 写资产表并改 `committed`）执行。
- 项目打开对账发现的残留文件分两类处理：
  - 账本证明由软件本次/中断写入创建且 `sha256 == expected_sha256`：提供“恢复入库”或“移入 `backups/orphan_quarantine/` 隔离”选项，由用户确认。
  - 用户手动拷入的文件：不删、不改名，只作为未索引文件提示或等待用户导入。
