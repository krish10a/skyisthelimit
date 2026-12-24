from __future__ import annotations

import csv
import json
import os
import subprocess
from pathlib import Path
from typing import Any

_SETTINGS_URIS: dict[str, str] = {
    "wifi": "ms-settings:network-wifi",
    "bluetooth": "ms-settings:bluetooth",
    "display": "ms-settings:display",
    "sound": "ms-settings:sound",
    "privacy": "ms-settings:privacy",
    "apps": "ms-settings:appsfeatures",
    "update": "ms-settings:windowsupdate",
}


def resolve_settings_uri(name: str) -> str:
    key = (name or "").strip().lower()
    if key.startswith("ms-settings:"):
        return key
    if key in _SETTINGS_URIS:
        return _SETTINGS_URIS[key]
    raise ValueError(f"UNKNOWN_SETTINGS_URI: {name}")


def win_settings_open(name: str) -> dict[str, Any]:
    uri = resolve_settings_uri(name)
    if os.name == "nt":
        subprocess.Popen(["explorer.exe", uri])
    return {"ok": True, "uri": uri}


def office_read_write(
    path: str,
    action: str = "read",
    rows: list[dict[str, Any]] | None = None,
    max_rows: int = 200,
) -> dict[str, Any]:
    p = Path(path).expanduser()
    ext = p.suffix.lower()

    if action == "read":
        if not p.exists():
            return {"ok": False, "error": "FILE_NOT_FOUND", "path": str(p)}
        if ext == ".csv":
            with p.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = list(csv.DictReader(fh))
            return {"ok": True, "format": "csv", "count": len(reader), "rows": reader[:max_rows]}
        if ext == ".tsv":
            with p.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = list(csv.DictReader(fh, delimiter="\t"))
            return {"ok": True, "format": "tsv", "count": len(reader), "rows": reader[:max_rows]}
        if ext == ".json":
            data = json.loads(p.read_text(encoding="utf-8"))
            return {"ok": True, "format": "json", "data": data}
        if ext == ".xlsx":
            try:
                import openpyxl  # type: ignore[import-untyped]
                wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
                ws = wb.active
                vals = [[c for c in row] for _, row in zip(range(max_rows), ws.iter_rows(values_only=True))]
                wb.close()
                return {"ok": True, "format": "xlsx", "count": len(vals), "rows": vals}
            except ImportError:
                return {"ok": False, "error": "OPENPYXL_NOT_INSTALLED"}
        return {"ok": False, "error": f"UNSUPPORTED_FORMAT: {ext}"}

    if action == "write":
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = rows or []
        if ext == ".csv":
            fieldnames = list(payload[0].keys()) if payload else []
            with p.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                if fieldnames:
                    writer.writeheader()
                    writer.writerows(payload)
            return {"ok": True, "format": "csv", "written": len(payload), "path": str(p)}
        if ext == ".json":
            p.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "format": "json", "written": len(payload), "path": str(p)}
        return {"ok": False, "error": f"UNSUPPORTED_WRITE_FORMAT: {ext}"}

    return {"ok": False, "error": f"UNKNOWN_ACTION: {action}"}


def fs_batch_summary(root: str, pattern: str = "*", max_items: int = 200) -> dict[str, Any]:
    rp = Path(root).expanduser()
    if not rp.exists():
        return {"ok": False, "error": "ROOT_NOT_FOUND"}
    items: list[dict[str, Any]] = []
    for p in rp.glob(pattern):
        if len(items) >= max_items:
            break
        try:
            st = p.stat()
            items.append({"name": p.name, "path": str(p), "is_dir": p.is_dir(), "size": st.st_size})
        except OSError:
            continue
    return {"ok": True, "root": str(rp), "count": len(items), "items": items}
