"""插件注册内核、外部模型默认关闭守卫、渲染器抽象接口契约测试。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.adapters.ai.base import ensure_adapter_enabled
from app.adapters.tts.base import VoiceConfig
from app.core.errors import DomainError
from app.plugins.registry import CORE_PLUGIN_API_VERSION, DEFAULT_PLUGIN_CATEGORIES, PluginRegistration, PluginRegistry
from app.renderers.base import RendererBackend, RendererCapabilities, RenderFrameResult
from app.renderers.ir import RenderNode, RenderSceneSnapshot
from app.schemas.api import AdapterSwitchConfig
from app.schemas.base import BaseSchema
from app.schemas.project import ProjectMediaSettings


class NodParams(BaseSchema):
    duration_frames: int = 12
    amplitude: float = 1.0


class NodHandler:
    """纯测试用动作插件，验证引擎无需为核心 switch 添加新分支即可加载新插件。"""

    def __init__(self, params: NodParams) -> None:
        self.params = params

    def plan_keyframes(self) -> list[float]:
        return [0.0, self.params.amplitude, 0.0]


def make_plugin(name: str = "builtin.nod", **overrides) -> PluginRegistration:
    kwargs = dict(
        category="action_template",
        name=name,
        plugin_version="1.0.0",
        api_version=CORE_PLUGIN_API_VERSION,
        params_model=NodParams,
        factory=lambda p: NodHandler(p),
    )
    kwargs.update(overrides)
    return PluginRegistration(**kwargs)


def test_default_plugin_categories_registered_scope() -> None:
    assert len(DEFAULT_PLUGIN_CATEGORIES) == 8
    assert {"action_template", "ai_adapter", "tts_adapter", "alignment_adapter", "render_backend"} <= set(DEFAULT_PLUGIN_CATEGORIES)


def test_plugin_registry_lifecycle_and_dynamic_extension() -> None:
    reg = PluginRegistry()
    reg.register(make_plugin())
    listed = reg.list_plugins("action_template")
    assert len(listed) == 1 and listed[0].name == "builtin.nod"

    handler = reg.create("action_template", "builtin.nod", {"duration_frames": 24, "amplitude": 2.5})
    assert isinstance(handler, NodHandler)
    assert handler.params.duration_frames == 24
    assert handler.plan_keyframes() == [0.0, 2.5, 0.0]

    # 未知额外参数拒绝（强类型 params_model 而非自由字典）
    with pytest.raises(ValidationError):
        reg.validate_params("action_template", "builtin.nod", {"amplitude": 1.0, "unknown_k": 3})

    reg.unregister("action_template", "builtin.nod")
    with pytest.raises(DomainError) as e:
        reg.get("action_template", "builtin.nod")
    assert e.value.code == "PLUGIN_NOT_FOUND"


def test_plugin_registry_rejects_conflicts_and_version_mismatch() -> None:
    reg = PluginRegistry()
    reg.register(make_plugin())

    with pytest.raises(DomainError) as dup:
        reg.register(make_plugin())
    assert dup.value.code == "PLUGIN_DUPLICATE"

    with pytest.raises(DomainError) as ver:
        reg.register(make_plugin(name="builtin.other", api_version="2.0.0"))
    assert ver.value.code == "PLUGIN_API_VERSION_MISMATCH"

    with pytest.raises(DomainError) as cat:
        reg.register(make_plugin(name="builtin.x", category="not_a_category"))
    assert cat.value.code == "PLUGIN_CATEGORY_UNKNOWN"

    with pytest.raises(DomainError) as badname:
        reg.register(make_plugin(name="Bad Name!!"))
    assert badname.value.code == "PLUGIN_NAME_INVALID"

    class LooseParams(BaseSchema):
        model_config = {"extra": "ignore"}

    with pytest.raises(DomainError) as loose:
        reg.register(make_plugin(name="builtin.loose", params_model=LooseParams))
    assert loose.value.code == "PLUGIN_PARAMS_NOT_STRICT"


def test_external_adapters_default_disabled_and_device_field() -> None:
    cfg = AdapterSwitchConfig()
    assert cfg.enabled is False
    assert cfg.api_key == ""
    with pytest.raises(DomainError) as e:
        ensure_adapter_enabled(cfg)
    assert e.value.code == "MODEL_NOT_ENABLED"
    assert "未启用" in e.value.message
    # api_key 在 JSON Schema 中标记 writeOnly（后端响应脱敏配合）
    assert AdapterSwitchConfig.model_json_schema()["properties"]["api_key"].get("writeOnly") is True
    vc = VoiceConfig()
    assert vc.device == "cpu"


def test_renderer_backend_interface_and_ir_purity() -> None:
    class TestOnlyPureRenderer(RendererBackend):
        @property
        def name(self) -> str:
            return "test_pure_contract"

        def capabilities(self) -> RendererCapabilities:
            return RendererCapabilities(backend_name=self.name, supports_svg=True, supports_text=False, max_parallel_workers=1)

        def render_frame(self, snapshot: RenderSceneSnapshot, frame_index: int) -> RenderFrameResult:
            import hashlib

            payload = snapshot.model_dump_json().encode("utf-8")
            return RenderFrameResult(
                frame_index=frame_index,
                width=snapshot.media.width,
                height=snapshot.media.height,
                pixel_format=snapshot.media.color.pixel_format,
                frame_payload_sha256=hashlib.sha256(payload).hexdigest(),
                renderer_name=self.name,
            )

    snap = RenderSceneSnapshot(
        scene_id="scn_1",
        time_us=0,
        frame_index=0,
        media=ProjectMediaSettings(),
        seed=42,
        nodes=[RenderNode(id="bg", kind="background", local_matrix={"a": 1, "b": 0, "c": 0, "d": 1, "e": 0, "f": 0}, world_matrix={"a": 1, "b": 0, "c": 0, "d": 1, "e": 0, "f": 0})],
    )
    before = snap.model_dump()
    renderer = TestOnlyPureRenderer()
    r1 = renderer.render_frame(snap, 0)
    r2 = renderer.render_frame(snap, 0)
    assert r1 == r2 and r1.pixel_format == "yuv420p"
    assert snap.model_dump() == before, "渲染器契约不得修改输入快照"
