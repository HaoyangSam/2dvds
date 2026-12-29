"""生成阶段 4 纯内核跨语言共享向量（grapheme 切分与纯排版规则）。

运行：backend/.venv/Scripts/python.exe backend/scripts/export_stage4_vectors.py
输出：contracts/vectors/grapheme_vectors.json、contracts/vectors/text_layout_vectors.json
Node 测试与 pytest 同时读取该向量，验证 Python 与 TypeScript 同源纯函数结果一致。
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.text_graphemes import grapheme_clusters
from app.core.text_layout import layout_text_lines


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    vroot = repo_root / "contracts" / "vectors"
    vroot.mkdir(parents=True, exist_ok=True)

    g_cases = [
        ("ascii_words_punct", "Hello, World! 2026 v4.5"),
        ("chinese_mixed_punct", "你好，拳域！数字123与英文ABC混排。"),
        ("combining_accent", "Cafe\u0301 e\u0301\u0300"),
        ("emoji_skin_tone", "👍🏽👍🏻👍"),
        ("zwj_family", "👨‍👩‍👧‍👦和👨‍👩‍👧一起"),
        ("zwj_profession", "👩‍💻👨‍🚀"),
        ("vs16_heart", "❤️❤♥️"),
        ("flags_pairs", "🇨🇳🇯🇵🇺🇸"),
        ("flags_odd_trailing_ri", "🇨🇳🇯"),
        ("rainbow_flag_zwj", "🏳️‍🌈旗帜"),
        ("crlf_lf_cr_mix", "第一行\r\n第二行\n第三行\r第四行"),
        ("hangul_jamo", "각한"),
        ("keycap_sequence", "1️⃣2⃣3"),
        ("empty_string", ""),
        ("leading_newline_and_trailing", "\nabc\n"),
    ]
    g_vectors = [
        {
            "name": n,
            "input": s,
            "expected_clusters": grapheme_clusters(s),
            "expected_count": len(grapheme_clusters(s)),
        }
        for n, s in g_cases
    ]
    (vroot / "grapheme_vectors.json").write_text(
        json.dumps({"version": 1, "vectors": g_vectors}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    wm2 = {
        "…": 10, "中": 20, "文": 20, "字": 20, "标": 20, "点": 20, "，": 20, "。": 20, "！": 20, "：": 20,
        "第": 20, "一": 20, "二": 20, "三": 20, "四": 20, "行": 20, "内": 20, "容": 20, "自": 20, "动": 20,
        "宽": 20, "度": 20, "不": 20, "换": 20, "甲": 20, "乙": 20, "组": 20, "合": 20, "短": 20, "句": 20, "本": 20,
        "a": 10, "b": 10, "c": 10, "d": 10, "e": 10, "f": 10, "x": 10, "y": 10, "z": 10,
        " ": 5, "-": 8, ",": 5, ".": 5, "!": 6,
        "0": 9, "1": 9, "2": 9, "3": 9, "️": 0, "‍": 0,
        "👨‍👩‍👧‍👦": 32, "👋🏽": 24, "e\u0301": 11,
    }

    def measure(s: str) -> float:
        return float(wm2.get(s, 10))

    l_cases = [
        ("cn_wrap_fixed", "中文文字标点，你好世界中文再一行", dict(box_width=85, box_height=200, font_size_px=20, line_height_ratio=1.25, letter_spacing_px=0, align_horizontal="left", align_vertical="top", wrap=True, overflow_policy="warn", box_mode="fixed")),
        ("mixed_cn_en_digits_wrap", "中文字abc 123标点，文字", dict(box_width=70, box_height=300, font_size_px=20, line_height_ratio=1.2, letter_spacing_px=0, align_horizontal="left", align_vertical="top", wrap=True, overflow_policy="warn", box_mode="fixed")),
        ("letter_spacing_right_middle", "ab中cd", dict(box_width=300, box_height=150, font_size_px=20, line_height_ratio=1.5, letter_spacing_px=4, align_horizontal="right", align_vertical="middle", wrap=True, overflow_policy="warn", box_mode="fixed")),
        ("center_bottom_wrap_false_warn_overflow", "很长很长的一行文字abcdefghij中文溢出测试", dict(box_width=80, box_height=120, font_size_px=20, line_height_ratio=1.2, letter_spacing_px=2, align_horizontal="center", align_vertical="bottom", wrap=False, overflow_policy="warn", box_mode="fixed")),
        ("ellipsis_horizontal", "中文字标点abc123文字再补充", dict(box_width=75, box_height=200, font_size_px=20, line_height_ratio=1.2, letter_spacing_px=0, align_horizontal="left", align_vertical="top", wrap=False, overflow_policy="ellipsis", box_mode="fixed")),
        ("ellipsis_vertical_cut", "第一行内容文字\n第二行内容文字\n第三行内容文字\n第四行内容文字", dict(box_width=200, box_height=50, font_size_px=20, line_height_ratio=1.2, letter_spacing_px=0, align_horizontal="left", align_vertical="top", wrap=True, overflow_policy="ellipsis", box_mode="fixed")),
        ("ellipsis_tiny_box_fallback", "abc", dict(box_width=4, box_height=30, font_size_px=20, line_height_ratio=1.2, letter_spacing_px=0, align_horizontal="left", align_vertical="top", wrap=False, overflow_policy="ellipsis", box_mode="fixed")),
        ("box_auto_wrap_true_no_wrap", "自动宽度文字abc，不换行\n第二行", dict(box_width=60, box_height=30, font_size_px=20, line_height_ratio=1.4, letter_spacing_px=1, align_horizontal="center", align_vertical="bottom", wrap=True, overflow_policy="warn", box_mode="auto")),
        ("crlf_and_trailing_newline", "甲\r\n乙\r\n", dict(box_width=150, box_height=200, font_size_px=20, line_height_ratio=1.2, letter_spacing_px=0, align_horizontal="left", align_vertical="top", wrap=True, overflow_policy="warn", box_mode="fixed")),
        ("grapheme_safe_wrap_emoji_combining", "👨‍👩‍👧‍👦e\u0301👋🏽中文组合", dict(box_width=40, box_height=300, font_size_px=20, line_height_ratio=1.2, letter_spacing_px=0, align_horizontal="left", align_vertical="top", wrap=True, overflow_policy="warn", box_mode="fixed")),
        ("box_taller_than_content_top_vs_bottom", "短句", dict(box_width=200, box_height=100, font_size_px=20, line_height_ratio=1.5, letter_spacing_px=0, align_horizontal="right", align_vertical="bottom", wrap=True, overflow_policy="warn", box_mode="fixed")),
        ("no_overflow_ellipsis_keeps_text", "短文本", dict(box_width=300, box_height=100, font_size_px=20, line_height_ratio=1.2, letter_spacing_px=0, align_horizontal="center", align_vertical="middle", wrap=True, overflow_policy="ellipsis", box_mode="fixed")),
    ]
    l_vectors = [
        {
            "name": name,
            "input": text,
            "params": params,
            "expected": layout_text_lines(text, measure_fn=measure, **params).model_dump(mode="json"),
        }
        for name, text, params in l_cases
    ]
    (vroot / "text_layout_vectors.json").write_text(
        json.dumps({"version": 1, "default_width": 10, "width_map": wm2, "vectors": l_vectors}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"exported {len(g_vectors)} grapheme vectors and {len(l_vectors)} layout vectors")


if __name__ == "__main__":
    main()
