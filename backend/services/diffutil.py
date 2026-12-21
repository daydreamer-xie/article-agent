"""差异计算：字符级 diff、修改率、历史修改偏好提炼。"""
from __future__ import annotations

import difflib
import re
from typing import Any


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def compute_diff(before: str, after: str, limit_ops: int = 200) -> dict[str, Any]:
    before = before or ""
    after = after or ""
    sm = difflib.SequenceMatcher(None, before, after, autojunk=False)
    ops: list[dict[str, Any]] = []
    inserted = deleted = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            seg = before[i1:i2]
            ops.append({"t": "=", "text": seg[:200] + ("…" if len(seg) > 200 else "")})
        elif tag == "insert":
            seg = after[j1:j2]
            inserted += len(seg)
            ops.append({"t": "+", "text": seg[:300] + ("…" if len(seg) > 300 else "")})
        elif tag == "delete":
            seg = before[i1:i2]
            deleted += len(seg)
            ops.append({"t": "-", "text": seg[:300] + ("…" if len(seg) > 300 else "")})
        else:  # replace
            old, new = before[i1:i2], after[j1:j2]
            deleted += len(old)
            inserted += len(new)
            ops.append({"t": "-", "text": old[:300] + ("…" if len(old) > 300 else "")})
            ops.append({"t": "+", "text": new[:300] + ("…" if len(new) > 300 else "")})
    total = max(len(_norm(before)), len(_norm(after)), 1)
    changed = inserted + deleted
    ratio = round(min(changed / total, 1.0), 4)
    substantive = _norm(before) != _norm(after)
    return {
        "ops": ops[:limit_ops],
        "inserted": inserted,
        "deleted": deleted,
        "changed_chars": changed,
        "total_chars": total,
        "edit_ratio": ratio,
        "changed": substantive,
        "similarity": round(sm.ratio(), 4),
    }


def short_summary(diff: dict[str, Any], max_items: int = 6) -> str:
    """把 diff 压缩成可读摘要，用于人工复核记录与 few-shot 提示。"""
    parts: list[str] = []
    for op in diff.get("ops", []):
        if op["t"] == "=":
            continue
        sign = "删除" if op["t"] == "-" else "新增"
        text = (op.get("text") or "").strip().replace("\n", " ")
        if not text:
            continue
        parts.append(f"{sign}「{text[:60]}」")
        if len(parts) >= max_items:
            break
    return "；".join(parts)


def build_preference_examples(records: list[dict[str, Any]], limit: int = 8) -> str:
    """将历史人工修改整理为 few-shot 文本，供大模型学习编辑偏好。"""
    lines: list[str] = []
    for rec in records[:limit]:
        diff = rec.get("diff") or {}
        summary = short_summary(diff if isinstance(diff, dict) else {})
        if not summary:
            continue
        notes = (rec.get("notes") or "").strip()
        line = f"- 修改点：{summary}"
        if notes:
            line += f"（编辑说明：{notes[:80]}）"
        lines.append(line)
    return "\n".join(lines)
