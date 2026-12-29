"""导出核心 Pydantic JSON Schema 到 contracts/schemas（只写已知模型文件）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.schemas import build_json_schemas  # noqa: E402


def main() -> int:
    target_dir = REPO_ROOT / "contracts" / "schemas"
    target_dir.mkdir(parents=True, exist_ok=True)
    schemas = build_json_schemas()
    for filename, schema in sorted(schemas.items()):
        path = target_dir / filename
        content = json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        path.write_text(content, encoding="utf-8", newline="\n")
    print(f"Exported {len(schemas)} JSON Schema files to {target_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
