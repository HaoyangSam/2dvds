"""阶段 2-T1：角色 Schema、部件树校验、显示尺寸向量、IR 纯函数与原子批迁移测试（全部 tmp_path 隔离）。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.atomic_io import content_sha256_hex
from app.core.config import AppConfig
from app.core.errors import DomainError
from app.core.transform import compute_display_size, evaluate_hierarchy, local_matrix, scales_for_display_size
from app.db.connection import DB_FILENAME, open_connection
from app.db.migrator import (
    DEFAULT_MIGRATIONS_DIR,
    LATEST_PROJECT_DB_VERSION,
    PROJECT_MIGRATIONS_DIR,
    apply_migrations,
    current_db_version,
)
from app.renderers.character_ir import component_draw_order, compile_character_ir, validate_component_tree
from app.schemas.base import new_id, utc_now
from app.schemas.character import (
    CharacterComponent,
    CharacterDefinition,
    CharacterSnapshotFile,
    SaveCharacterRequest,
    character_snapshot_relative_path,
)
from app.schemas.geometry import HierarchyNode
from app.schemas.persistence import CreateProjectRequest
from app.schemas.project import ProjectMediaSettings
from app.services.project_service import ProjectService

REPO_ROOT = Path(__file__).resolve().parents[2]


def _comp(
    cid: str,
    asset_id: str,
    *,
    parent_id: str | None = None,
    layer_order: int = 0,
    visible: bool = True,
    scale_x: float = 1.0,
    anchor_x: float = 0.5,
) -> CharacterComponent:
    from app.schemas.geometry import GeometrySize, LayerState, Transform2D

    return CharacterComponent(
        component_id=cid,
        part_type="body",
        name=f"部件 {cid[-4:]}",
        parent_component_id=parent_id,
        asset_id=asset_id,
        asset_revision=1,
        geometry=GeometrySize(base_width=200, base_height=100),
        transform=Transform2D(x=10, y=20, scale_x=scale_x, anchor_x=anchor_x, rotation=15),
        layer=LayerState(layer_order=layer_order, visible=visible),
    )


def _sample_definition() -> CharacterDefinition:
    now = utc_now()
    cid_root = "cmp_" + "a" * 32
    cid_child_b = "cmp_" + "b" * 32
    cid_child_a = "cmp_" + "c" * 32  # id 字典序 c > b，配合 layer_order 验证排序
    cid_grand = "cmp_" + "d" * 32
    aid = "ast_" + "1" * 32
    return CharacterDefinition(
        id=new_id("chr"),
        name="测试角色",
        family_id=new_id("fam"),
        lod_label="lod0",
        schema_version=1,
        revision=1,
        created_at=now,
        updated_at=now,
        components=[
            _comp(cid_root, aid, layer_order=0),
            _comp(cid_child_b, aid, parent_id=cid_root, layer_order=5, visible=False),
            _comp(cid_child_a, aid, parent_id=cid_root, layer_order=5, scale_x=-1.0),
            _comp(cid_grand, aid, parent_id=cid_child_a, layer_order=1),
        ],
    )


def test_character_schemas_strict_and_snapshot_envelope() -> None:
    defn = _sample_definition()
    payload = defn.model_dump(mode="json")
    with pytest.raises(ValidationError):
        CharacterDefinition.model_validate({**payload, "rogue_field": 1})
    # 部件几何与透明度边界
    bad = _sample_definition().components[0].model_dump(mode="json")
    with pytest.raises(ValidationError):
        CharacterComponent.model_validate({**bad, "opacity": 1.5})
    with pytest.raises(ValidationError):
        CharacterComponent.model_validate({**bad, "geometry": {"base_width": 0, "base_height": 100}})
    # command_id 与相对路径约束
    with pytest.raises(ValidationError):
        SaveCharacterRequest(base_revision=1, command_id="bad!", name="x", components=[])
    assert character_snapshot_relative_path(defn.id) == f"characters/{defn.id}.json"

    env = CharacterSnapshotFile.model_validate(
        {
            "_snapshot": {
                "object_type": "character",
                "object_id": defn.id,
                "schema_version": 1,
                "revision": 1,
                "content_sha256": content_sha256_hex(defn.model_dump(mode="json")),
            },
            "data": defn.model_dump(mode="json"),
        }
    )
    dumped = env.model_dump(mode="json", by_alias=True)
    assert dumped["_snapshot"]["object_type"] == "character" and dumped["data"]["id"] == defn.id
    assert "snapshot_info" not in dumped


def test_component_tree_validation_rejects_cycles_missing_parent_and_duplicates() -> None:
    d = _sample_definition()
    validate_component_tree(d.components)

    ids = [c.component_id for c in d.components]
    # 自环
    cyc_self = [d.components[0].model_copy(update={"parent_component_id": ids[0]}), *d.components[1:]]
    with pytest.raises(DomainError) as e1:
        validate_component_tree(cyc_self)
    assert e1.value.code == "HIERARCHY_CYCLE"
    # A -> B -> A 环（把根挂到自己的孙子下）
    cyc_ab = [d.components[0].model_copy(update={"parent_component_id": ids[3]}), *d.components[1:]]
    with pytest.raises(DomainError) as e2:
        validate_component_tree(cyc_ab)
    assert e2.value.code == "HIERARCHY_CYCLE"
    # 缺失父级
    miss = [d.components[0].model_copy(update={"parent_component_id": "cmp_" + "9" * 32}), *d.components[1:]]
    with pytest.raises(DomainError) as e3:
        validate_component_tree(miss)
    assert e3.value.code == "HIERARCHY_PARENT_NOT_FOUND"
    # 重复 component_id
    dup = [d.components[0], *d.components[1:].copy(), d.components[0]]
    with pytest.raises(DomainError) as e4:
        validate_component_tree(dup)
    assert e4.value.code == "HIERARCHY_DUPLICATE_ID"


def test_display_size_vectors_shared_contract_and_base_geometry_preserved() -> None:
    vec_path = REPO_ROOT / "contracts" / "vectors" / "display_size_vectors.json"
    vectors = json.loads(vec_path.read_text(encoding="utf-8"))
    from app.schemas.geometry import GeometrySize, Transform2D

    for case in vectors["cases"]:
        g = GeometrySize(**case["geometry"])
        t = Transform2D(**case["transform"])
        sx, sy = scales_for_display_size(g, t, **case["input"])
        exp = case["expected"]
        assert abs(sx - exp["scale_x"]) < vectors["tolerance"], case["name"]
        assert abs(sy - exp["scale_y"]) < vectors["tolerance"], case["name"]
        ds = compute_display_size(g, t.model_copy(update={"scale_x": sx, "scale_y": sy}))
        assert abs(ds.display_width - exp["display_width"]) < vectors["tolerance"]
        assert abs(ds.display_height - exp["display_height"]) < vectors["tolerance"]
        assert g.base_width == exp["base_width"] and g.base_height == exp["base_height"]


def test_compile_character_ir_order_visibility_determinism_and_purity() -> None:
    defn = _sample_definition()
    media = ProjectMediaSettings()
    before_json = defn.model_dump_json()
    before_media_json = media.model_dump_json()

    ir1 = compile_character_ir(defn, media, time_us=5000, seed=42)
    ir2 = compile_character_ir(defn, media, time_us=5000, seed=42)
    assert ir1.model_dump_json() == ir2.model_dump_json()
    assert content_sha256_hex(ir1.model_dump(mode="json")) == content_sha256_hex(ir2.model_dump(mode="json"))
    assert defn.model_dump_json() == before_json and media.model_dump_json() == before_media_json

    ids = [n.id for n in ir1.nodes]
    comps = {c.component_id: c for c in defn.components}
    # 同级 layer_order 相同（b 与 c 均为 5）按 component_id 字典序 b 先 c 后；父先子后使 d（c 的子级）在 c 之后
    expected_order = component_draw_order(defn.components)
    assert ids == expected_order
    assert ids == ["cmp_" + "a" * 32, "cmp_" + "b" * 32, "cmp_" + "c" * 32, "cmp_" + "d" * 32]
    # layer_order 优先于 id：把 b 的 layer_order 改为 10 后，c(layer 5) 先于 b(layer 10)，而 c 的子 d 紧随父 c
    reordered = [
        comps[cid].model_copy(update={"layer": comps[cid].layer.model_copy(update={"layer_order": 10})})
        if cid == "cmp_" + "b" * 32 else comps[cid]
        for cid in [c.component_id for c in defn.components]
    ]
    assert component_draw_order(reordered) == [
        "cmp_" + "a" * 32,
        "cmp_" + "c" * 32,
        "cmp_" + "d" * 32,
        "cmp_" + "b" * 32,
    ]
    by_node = {n.id: n for n in ir1.nodes}
    # 可见性继承：父 b 不可见 → 子不可见（此处 b 无子，另测根隐藏子隐藏）
    hidden_defn = defn.model_copy(
        update={
            "components": [
                comps["cmp_" + "a" * 32].model_copy(update={"layer": comps["cmp_" + "a" * 32].layer.model_copy(update={"visible": False})}),
                *defn.components[1:],
            ]
        }
    )
    hidden_ir = compile_character_ir(hidden_defn, media)
    assert all(not n.visible for n in hidden_ir.nodes), "父级隐藏时整棵子树有效可见性应为 False"
    # b 部件自身 visible=False 但子级若在 b 下应继承 False
    b_only_ir = compile_character_ir(defn, media)
    assert by_node["cmp_" + "b" * 32].visible is False
    assert by_node["cmp_" + "a" * 32].visible is True
    assert b_only_ir.scene_id.startswith("character_preview:")
    for node in ir1.nodes:
        assert node.kind == "character_part"
        assert node.asset_ref is not None and node.asset_ref.kind == "project_asset"
        expected_world = local_matrix(comps[node.id].transform, comps[node.id].geometry)
        assert abs(node.local_matrix.a - expected_world[0]) < 1e-9
    # 与 1A evaluate_hierarchy 世界矩阵逐节点一致
    worlds = evaluate_hierarchy(
        [
            HierarchyNode(id=c.component_id, parent_id=c.parent_component_id, transform=c.transform, geometry=c.geometry, layer_order=c.layer.layer_order)
            for c in defn.components
        ]
    )
    for node in ir1.nodes:
        m = worlds[node.id]
        got = (node.world_matrix.a, node.world_matrix.b, node.world_matrix.c, node.world_matrix.d, node.world_matrix.e, node.world_matrix.f)
        assert all(abs(a - b) < 1e-9 for a, b in zip(got, m))


def test_migrations_atomic_batch_rolls_back_whole_batch_vs_per_file(tmp_path: Path) -> None:
    # 构造临时迁移目录：0001 + 0002 + 0003 真迁移 + 0004 故障注入
    for target_sub in ("batch_dir",):
        mig_dir = tmp_path / target_sub
        mig_dir.mkdir()
        for rel in (PROJECT_MIGRATIONS_DIR / "0001_core.sql", PROJECT_MIGRATIONS_DIR / "0002_assets_fonts.sql", PROJECT_MIGRATIONS_DIR / "0003_characters.sql"):
            (mig_dir / rel.name).write_bytes(rel.read_bytes())
        (mig_dir / "0004_bad.sql").write_text(
            "CREATE TABLE partial_junk_table (id INTEGER NOT NULL);\n"
            "INSERT INTO no_such_table_xyz VALUES (1);\n",
            encoding="utf-8",
        )
    mig_dir = tmp_path / "batch_dir"
    assert (PROJECT_MIGRATIONS_DIR / "0003_characters.sql").is_file()

    # 1) atomic_batch=True：从空库一次升级 1..4，在第 4 个文件失败 → 0..3 全部回滚
    db_atomic = tmp_path / "atomic.sqlite3"
    with closing(open_connection(db_atomic)) as conn:
        with pytest.raises(sqlite3.OperationalError):
            apply_migrations(conn, mig_dir, atomic_batch=True)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "partial_junk_table" not in tables and "assets" not in tables and "characters" not in tables
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 0
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # 2) 默认 atomic_batch=False：保持 1A 单文件事务语义，0001..0003 各自提交、0004 单独回滚
    db_per_file = tmp_path / "per_file.sqlite3"
    with closing(open_connection(db_per_file)) as conn:
        with pytest.raises(sqlite3.OperationalError):
            apply_migrations(conn, mig_dir, atomic_batch=False)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "characters" in tables and "partial_junk_table" not in tables
        assert current_db_version(conn, mig_dir) == 3
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == 3


def test_project_service_initializes_db_version_3_and_character_dirs(tmp_path: Path) -> None:
    cfg = AppConfig(dvds_home=str(tmp_path / "home"), enable_file_logging=False)
    svc = ProjectService(cfg)
    proj = tmp_path / "p2_t1"
    opened = svc.create_project(CreateProjectRequest(directory=str(proj), name="阶段2迁移验证"))
    assert opened.db_schema_version == LATEST_PROJECT_DB_VERSION and opened.project.schema_version == 1
    assert LATEST_PROJECT_DB_VERSION == 5
    assert (proj / "characters").is_dir() and (proj / "assets" / "characters" / "parts").is_dir()
    with closing(open_connection(proj / DB_FILENAME)) as conn:
        assert current_db_version(conn, PROJECT_MIGRATIONS_DIR) == LATEST_PROJECT_DB_VERSION
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"characters", "character_components", "scenes", "scene_nodes", "scene_timelines"} <= tables
    svc.close_project()
