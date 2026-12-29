"""项目 JSON 快照导出与对账辅助（默认使用原子写；DB 是事实源）。"""
from __future__ import annotations

from pathlib import Path

from app.core.atomic_io import content_sha256_hex, read_json_file, write_json_atomic
from app.schemas.project import ProjectEntity

PROJECT_SNAPSHOT_FILENAME = "project.json"
OBJECT_TYPE_PROJECT = "project"


def expected_project_content_sha(project: ProjectEntity) -> str:
    return content_sha256_hex(project.model_dump(mode="json"))


def build_snapshot_envelope(project: ProjectEntity, content_sha: str) -> dict:
    from app.schemas.persistence import ProjectSnapshotFile, ProjectSnapshotHeader

    envelope = ProjectSnapshotFile(
        snapshot_info=ProjectSnapshotHeader(
            object_type=OBJECT_TYPE_PROJECT,
            object_id=project.id,
            schema_version=project.schema_version,
            revision=project.revision,
            content_sha256=content_sha,
        ),
        data=project,
    )
    return envelope.model_dump(mode="json", by_alias=True)


def export_project_snapshot(project_dir: Path, project: ProjectEntity) -> str:
    """把给定 revision 的 ProjectEntity 原子写入 project.json，返回内容 SHA-256。"""
    data_dict = project.model_dump(mode="json")
    sha = content_sha256_hex(data_dict)
    envelope = build_snapshot_envelope(project, sha)
    write_json_atomic(project_dir / PROJECT_SNAPSHOT_FILENAME, envelope)
    return sha


def is_snapshot_file_consistent(project_dir: Path, expected_revision: int, expected_sha: str) -> bool:
    path = project_dir / PROJECT_SNAPSHOT_FILENAME
    if not path.is_file():
        return False
    try:
        parsed = read_json_file(path)
        header = parsed.get("_snapshot", {})
        if header.get("revision") != expected_revision or header.get("content_sha256") != expected_sha:
            return False
        from app.schemas.persistence import ProjectSnapshotFile

        validated = ProjectSnapshotFile.model_validate(parsed)
        return validated.snapshot_info.content_sha256 == expected_project_content_sha(validated.data)
    except Exception:
        return False
