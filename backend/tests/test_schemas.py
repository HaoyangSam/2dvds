"""核心 Schema 契约与导出同步测试。"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, get_args, get_origin

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.core.errors import DomainError
from app.renderers.ir import RenderNode, RenderSceneSnapshot
from app.schemas import SCHEMA_EXPORTS, build_json_schemas
from app.schemas.asset import AssetEntity, AssetVersion, ResourceRef, validate_project_relative_path
from app.schemas.base import EntityMeta, new_id, utc_now
from app.schemas.font import FontEntity, FontLicenseInfo
from app.schemas.geometry import DisplaySize, GeometrySize, Transform2D
from app.schemas.project import ProjectEntity, ProjectMediaSettings, VideoColorSettings
from app.schemas.text import TextEntity, TextStyle
from app.schemas.timeline import (
    CameraTimelineEvent,
    TimelineEventEntity,
    TransformMotionEvent,
)
from app.schemas.time import AudioAnchor, MicrosecondSpan, RationalValue

EVENT_ADAPTER: TypeAdapter = TypeAdapter(TimelineEventEntity)


def _contains_any_dict(annotation: Any, depth: int = 0) -> bool:
    if depth > 12:
        return True
    if annotation is dict or annotation is Any:
        return True
    origin = get_origin(annotation)
    if origin is dict:
        return True
    if origin is Annotated:
        return _contains_any_dict(get_args(annotation)[0], depth + 1)
    args = get_args(annotation)
    if args and origin is not None:
        return any(_contains_any_dict(a, depth + 1) for a in args)
    return False


def _iter_model_classes(target: Any, seen: set[type]) -> set[type]:
    if isinstance(target, type):
        if not issubclass(target, BaseModel):
            return set()
        if target in seen:
            return set()
        seen.add(target)
        out = {target}
        for field in target.model_fields.values():
            for cls in _annotation_classes(field.annotation):
                out |= _iter_model_classes(cls, seen)
        return out
    out: set[type] = set()
    for cls in _annotation_classes(target):
        out |= _iter_model_classes(cls, seen)
    return out


def _annotation_classes(annotation: Any) -> list[type]:
    if isinstance(annotation, type):
        return [annotation]
    found: list[type] = []
    for arg in get_args(annotation):
        found.extend(_annotation_classes(arg))
    return found


def test_core_schemas_forbid_extra_fields_and_nan_inf() -> None:
    now = utc_now()
    meta = {"id": new_id("proj"), "name": "测试项目", "schema_version": 1, "revision": 1, "created_at": now, "updated_at": now}
    with pytest.raises(ValidationError):
        ProjectEntity(**meta, unexpected_field=1)
    with pytest.raises(ValidationError):
        ProjectEntity(**meta, description=float("nan"))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Transform2D(x=float("inf"))
    # 嵌套模型也拒绝未知字段
    with pytest.raises(ValidationError):
        ProjectEntity(**meta, settings={"width": 1920, "height": 1080, "bogus": True})
    # 赋值校验开启：不能绕过校验写入非法值
    t = Transform2D()
    with pytest.raises(ValidationError):
        t.anchor_x = 5.0


def test_no_any_dict_fields_and_no_free_dict_params() -> None:
    checked: set[type] = set()
    for target in SCHEMA_EXPORTS.values():
        checked |= _iter_model_classes(target, checked)
    # 测试中的未来插件字典不在核心 Schema；核心所有模型字段均不允许 dict / dict[str, Any] / Any
    for model in sorted(checked, key=lambda c: c.__name__):
        for field_name, field in model.model_fields.items():
            assert not _contains_any_dict(field.annotation, 0), f"{model.__name__}.{field_name} 含未类型化 Any/dict 注解"
            origin = get_origin(field.annotation)
            assert origin is not dict and field.annotation is not dict, f"{model.__name__}.{field_name} 为裸 dict 字段"

    for event_cls in (TransformMotionEvent,):
        annotation = event_cls.model_fields["params"].annotation
        assert isinstance(annotation, type) and issubclass(annotation, BaseModel)
        assert annotation is not BaseModel


def test_timeline_discriminated_union_and_defensive_validators() -> None:
    common = {"id": new_id("evt"), "target_instance_id": "inst_1", "track_id": "trk_1", "span": {"mode": "frame", "start_frame": 1, "duration_frames": 10}}

    ev = EVENT_ADAPTER.validate_python({**common, "event_kind": "motion", "channel": "position", "params": {"kind": "transform", "target_x": 200}})
    assert isinstance(ev, TransformMotionEvent)
    assert ev.span.mode == "frame" and ev.span.start_frame == 1

    expr = EVENT_ADAPTER.validate_python({**common, "event_kind": "expression", "channel": "expression", "params": {"kind": "expression", "expression": "happy"}})
    assert expr.params.expression == "happy"

    # event_kind 与 params.kind 不一致：解析即拒绝
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python({**common, "event_kind": "expression", "channel": "expression", "params": {"kind": "transform", "target_x": 10}})
    # 直接实例化子类时 params 类型不符（如塞入 expression 参数模型或字典）同样拒绝
    from app.schemas.timeline import ExpressionEventParams

    with pytest.raises(ValidationError):
        TransformMotionEvent(id=common["id"], target_instance_id="inst_1", track_id="trk_1", channel="position", span={"mode": "frame", "start_frame": 0, "duration_frames": 1}, params=ExpressionEventParams(expression="happy"))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TransformMotionEvent(id=common["id"], target_instance_id="inst_1", track_id="trk_1", channel="position", span={"mode": "frame", "start_frame": 0, "duration_frames": 1}, params={"kind": "expression", "expression": "happy"})  # type: ignore[arg-type]
    # 跨字段模型校验器直接防御非预期 params.kind（对通过 model_construct 构造的非法内部状态再序列化校验）
    bad_state = TransformMotionEvent.model_construct(id=common["id"], target_instance_id="inst_1", track_id="trk_1", channel="expression", span=MicrosecondSpan(start_us=0, duration_us=1), params=ExpressionEventParams(expression="happy"))
    with pytest.raises(ValidationError):
        TransformMotionEvent.model_validate(bad_state.model_dump())

    # channel 与事件类型不匹配
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python({**common, "event_kind": "expression", "channel": "position", "params": {"kind": "expression", "expression": "happy"}})

    # camera Literal 三种取值合法，camera_shake 无 seed 拒绝
    pan = EVENT_ADAPTER.validate_python({**common, "event_kind": "camera", "channel": "camera", "params": {"kind": "camera_pan", "target_x": 50}})
    assert pan.params.kind == "camera_pan"
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python({**common, "event_kind": "camera", "channel": "camera", "params": {"kind": "camera_shake"}})
    with pytest.raises(ValidationError):
        CameraTimelineEvent.model_validate({**common, "event_kind": "camera", "channel": "camera", "params": {"kind": "camera_invalid"}})

    # 帧事件 mode=frame 不允许混入 start_us 字段（extra=forbid）
    with pytest.raises(ValidationError):
        EVENT_ADAPTER.validate_python({**common, "event_kind": "motion", "channel": "position", "span": {"mode": "frame", "start_frame": 0, "duration_frames": 1, "start_us": 0}, "params": {"kind": "transform", "target_x": 1}})


def test_audio_anchor_rules() -> None:
    AudioAnchor(anchor_mode="absolute")
    AudioAnchor(anchor_mode="audio_relative", audio_clip_instance_id="clip_1")
    with pytest.raises(ValidationError):
        AudioAnchor(anchor_mode="audio_relative")
    with pytest.raises(ValidationError):
        AudioAnchor(anchor_mode="absolute", audio_clip_instance_id="clip_1")


def test_color_settings_separation_and_even_dimensions() -> None:
    media = ProjectMediaSettings()
    assert media.color.working_color_space == "srgb"
    assert media.color.output_primaries == "bt709"
    assert media.color.output_transfer == "iec61966-2-1"
    assert media.color.output_matrix == "bt709"
    assert media.color.pixel_format == "yuv420p"
    # 修改输出传递函数不影响工作色彩空间，也不篡改其他独立字段
    updated = media.color.model_copy(update={"output_transfer": "bt709"})
    assert updated.working_color_space == "srgb"
    assert updated.output_primaries == "bt709"
    with pytest.raises(ValidationError):
        VideoColorSettings(output_transfer="srgb")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ProjectMediaSettings(width=1281, height=720)
    with pytest.raises(ValidationError):
        ProjectMediaSettings(width=1280, height=721)


def test_entity_meta_timezone_and_updated_order() -> None:
    now = utc_now()
    with pytest.raises(ValidationError):
        EntityMeta(id=new_id("x"), name="x", schema_version=1, revision=1, created_at=now.replace(tzinfo=None), updated_at=now)
    with pytest.raises(ValidationError):
        EntityMeta(id=new_id("x"), name="x", schema_version=1, revision=1, created_at=now, updated_at=now - timedelta(seconds=1))
    assert new_id("scene") != new_id("scene")


def test_text_font_geometry_and_license_no_verdict_fields() -> None:
    assert "box_width" not in TextStyle.model_fields and "box_height" not in TextStyle.model_fields
    assert "geometry" in TextEntity.model_fields
    # 许可模型绝不提供商业授权/允许分发结论字段，传入也拒绝
    assert "commercial_license_granted" not in FontLicenseInfo.model_fields
    assert "allow_distribution" not in FontLicenseInfo.model_fields
    with pytest.raises(ValidationError):
        FontLicenseInfo(commercial_license_granted=True)  # type: ignore[call-arg]
    lic = FontLicenseInfo(fs_type=8, fs_type_flags=["Restricted License"], user_reviewed_at=utc_now())
    assert lic.fs_type == 8
    with pytest.raises(ValidationError):
        FontLicenseInfo(user_reviewed_at=utc_now().replace(tzinfo=None))

    with pytest.raises(ValidationError):
        FontEntity(source_type="project_imported", font_asset_id=None, family_name="F")  # 缺 EntityMeta 外，校验字体关联
    with pytest.raises(ValidationError):
        FontEntity(id=new_id("font"), name="可变字体", schema_version=1, revision=1, created_at=utc_now(), updated_at=utc_now(), source_type="system", family_name="VF", is_variable=True)


def test_asset_paths_tags_and_resource_ref() -> None:
    for bad in ["../secret.png", "a/b\\c.png", "C:/x.png", "/abs.png", "a//b.png", "./a.png"]:
        with pytest.raises(ValueError):
            validate_project_relative_path(bad)
    assert validate_project_relative_path("assets/images/a.png") == "assets/images/a.png"
    with pytest.raises(ValidationError):
        AssetVersion(asset_revision=1, relative_path="a.png", sha256="0" * 64, byte_size=1, unexpected=2)  # type: ignore[call-arg]
    good_sha = "ab" * 32
    AssetEntity(id=new_id("asset"), name="A", schema_version=1, revision=1, created_at=utc_now(), updated_at=utc_now(), asset_type="image", current_revision=1, sha256=good_sha, byte_size=100, mime_type="image/png", source="user_import")
    with pytest.raises(ValidationError):
        AssetEntity(id=new_id("asset"), name="A", schema_version=1, revision=1, created_at=utc_now(), updated_at=utc_now(), asset_type="image", current_revision=1, sha256=good_sha, byte_size=100, mime_type="image/png", source="user_import", tags=["猫", "猫"])
    ResourceRef(kind="project_asset", asset_id=new_id("asset"), asset_revision=1)
    with pytest.raises(ValidationError):
        ResourceRef(kind="project_asset", asset_id="a")  # 缺 asset_revision
    with pytest.raises(ValidationError):
        ResourceRef(kind="system_reference", asset_id="x")


def test_rational_value_reduced() -> None:
    assert RationalValue(numerator=100100, denominator=3).to_fraction().numerator == 100100
    with pytest.raises(ValidationError):
        RationalValue(numerator=2, denominator=4)
    with pytest.raises(ValidationError):
        RationalValue(numerator=1, denominator=0)


def test_display_size_value_object() -> None:
    d = DisplaySize(display_width=200, display_height=100)
    assert d.display_width == 200
    with pytest.raises(ValidationError):
        DisplaySize(display_width=-1, display_height=100)


def test_json_schemas_synced_and_strict() -> None:
    contracts_dir = Path(__file__).resolve().parents[2] / "contracts" / "schemas"
    generated = build_json_schemas()
    on_disk = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in sorted(contracts_dir.glob("*.json"))}
    assert set(on_disk.keys()) == set(generated.keys()), "contracts/schemas 文件集合与 build_json_schemas() 不同步"
    assert on_disk == generated, "contracts/schemas 内容与当前 Pydantic 模型不同步，请运行 scripts/export_schemas.py"

    # 所有继承 BaseSchema 的对象模型在 JSON Schema 中 additionalProperties=False
    assert generated["ProjectEntity.json"].get("additionalProperties") is False
    # 判别联合在 JSON Schema 中包含 discriminator 与 mapping
    ev_schema = generated["TimelineEventEntity.json"]
    assert ev_schema.get("discriminator", {}).get("propertyName") == "event_kind"
    span_schema = generated["TimeSpan.json"]
    assert span_schema.get("discriminator", {}).get("propertyName") == "mode"


def test_error_domain_to_dict_structure() -> None:
    err = DomainError("SOME_CODE", "msg", suggestion="do x", details={"k": 1})
    payload = err.to_dict()
    assert payload["code"] == "SOME_CODE" and payload["details"]["k"] == 1
