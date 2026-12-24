from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_SKILLS_ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class SkillSpec:
    name: str
    description: str
    triggers: tuple[str, ...]
    preferred_tools: tuple[str, ...] = ()
    guardrails: tuple[str, ...] = ()
    verify_checklist: tuple[str, ...] = ()
    body: str = ""
    path: Path = field(default_factory=Path)


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta: dict[str, str] = {}
    for line in parts[1].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, parts[2].strip()


def _split_list(val: str) -> tuple[str, ...]:
    if not val:
        return ()
    cleaned = val.strip().lstrip("[").rstrip("]")
    return tuple(item.strip().strip('"').strip("'").lower() for item in cleaned.split(",") if item.strip())


def load_skills(root: Path = _SKILLS_ROOT) -> list[SkillSpec]:
    skills: list[SkillSpec] = []
    if not root.exists():
        return skills
    for skill_md in sorted(root.glob("*/SKILL.md")):
        raw = skill_md.read_text(encoding="utf-8", errors="replace")
        meta, body = _parse_frontmatter(raw)
        name = meta.get("name") or skill_md.parent.name
        skills.append(
            SkillSpec(
                name=name,
                description=meta.get("description", ""),
                triggers=_split_list(meta.get("triggers", "")),
                preferred_tools=_split_list(meta.get("preferred_tools", "")),
                guardrails=_split_list(meta.get("guardrails", "")),
                verify_checklist=_split_list(meta.get("verify_checklist", "")),
                body=body,
                path=skill_md,
            )
        )
    return skills


def match_skill(user_text: str, skills: list[SkillSpec] | None = None) -> SkillSpec | None:
    q = re.sub(r"\s+", " ", (user_text or "").lower()).strip()
    if not q:
        return None
    pool = skills if skills is not None else load_skills()
    for s in pool:
        for trig in s.triggers:
            if trig and trig in q:
                return s
    return None
