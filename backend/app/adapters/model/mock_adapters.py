"""确定性纯本地 Mock 模型适配器（继承 1A ABC；纯 CPU、纯内存、零网络、零落盘）。"""
from __future__ import annotations

import base64
import hashlib
import io
import json

from PIL import Image, ImageDraw

from app.adapters.ai.base import ImageGenerationAdapter, TextModelAdapter, ensure_adapter_enabled
from app.adapters.model.common import MockImageParams, MockTextParams
from app.core.errors import DomainError
from app.schemas.api import AdapterSwitchConfig


class MockTextModelAdapter(TextModelAdapter):
    """确定性文本 Mock：所有输出可由 (prompt, seed) 完全复现，并显式标注 Mock。"""

    def __init__(self, params: MockTextParams) -> None:
        self._params = params

    def generate(self, prompt: str, config: AdapterSwitchConfig) -> str:
        ensure_adapter_enabled(config)
        if self._params.purpose == "dsl":
            from app.core.mock_dsl_planner import plan_dsl_from_prompt_payload

            doc = plan_dsl_from_prompt_payload(prompt)
            return json.dumps(doc.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        seed = self._params.seed
        digest = hashlib.sha256(f"{prompt}|{seed}".encode("utf-8")).hexdigest()
        return (
            f"[Mock 文本模拟] 已接收指令（字数={len(prompt)}，prompt_seed_sha256前16位={digest[:16]}，seed={seed}）。"
            "该输出由本地规则生成，未调用任何真实模型或外部接口。"
        )


class MockImageGenerationAdapter(ImageGenerationAdapter):
    """确定性图像 Mock：在内存 BytesIO 中生成几何色块 PNG 并返回 data URI，绝不写文件。"""

    def __init__(self, params: MockImageParams) -> None:
        self._params = params

    def generate_image(self, prompt: str, config: AdapterSwitchConfig) -> str:
        ensure_adapter_enabled(config)
        p = self._params
        w, h = p.width, p.height
        digest = hashlib.sha256(f"{prompt}|{p.seed}".encode("utf-8")).digest()
        bg = (60 + digest[0] % 120, 60 + digest[1] % 120, 60 + digest[2] % 120)
        img = Image.new("RGB", (w, h), color=bg)
        draw = ImageDraw.Draw(img)
        grid = 4
        cw, ch = max(1, w // grid), max(1, h // grid)
        for row in range(grid):
            for col in range(grid):
                k = (row * grid + col) * 3
                c0, c1, c2 = digest[k % len(digest)], digest[(k + 1) % len(digest)], digest[(k + 2) % len(digest)]
                color = (80 + c0 % 160, 80 + c1 % 160, 80 + c2 % 160)
                x0, y0 = col * cw + 2, row * ch + 2
                x1, y1 = min(w - 2, (col + 1) * cw - 2), min(h - 2, (row + 1) * ch - 2)
                draw.rectangle([x0, y0, x1, y1], fill=color)
        draw.rectangle([0, 0, w - 1, h - 1], outline=(24, 24, 32), width=2)
        # 中央绘制简明的 MOCK 几何条纹标识（无需外部字体）
        cx, cy = w // 2, h // 2
        bar = max(2, w // 32)
        for i, seg in enumerate(((-3, -1), (1, 3))):
            _ = seg
            draw.rectangle([cx - bar * 4, cy - bar * (i * 2 - 1), cx + bar * 4, cy - bar * (i * 2 - 1) + bar], fill=(255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
