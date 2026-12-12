from __future__ import annotations

from urllib.parse import quote
from typing import Any


def _q(s: str) -> str:
    return quote(str(s or ""), safe="-_.~")


def version_url(base_url: str, project_alias: str, kind: str, name: str,
                version_code: str, task_type: str | None = None,
                task_name: str | None = None) -> str:
    base = base_url.rstrip("/") + f"/p/{_q(project_alias)}"
    ent = f"{kind}-{name}"
    ver = f"{kind}-{name}-{version_code}"
    if task_type and task_name:
        task = f"{kind}-{name}-{task_type}-{task_name}"
        return f"{base}?tab=tasks&t={_q(task)}&v={_q(ver)}"
    return f"{base}?s={_q(ent)}&v={_q(ver)}"


def task_version_url(cfg: dict[str, Any], task: dict[str, Any]) -> str | None:
    src = task.get("source_json") or {}
    if isinstance(src, str):
        import json
        try:
            src = json.loads(src)
        except Exception:
            src = {}
    code = task.get("version_code")
    if not code:
        return task.get("synx_url")
    alias = src.get("project_alias") or task.get("project_id")
    kind = src.get("entity_kind") or "shot"
    name = src.get("entity_name") or task.get("shot")
    if not alias or not name:
        return None
    return version_url(cfg["synx"]["base_url"], alias, kind, name, code,
                       task.get("task_type"), task.get("task_name"))


def entity_url(base_url: str, project_alias: str, kind: str, name: str) -> str:
    """Красивая ссылка на карточку сущности (PRETTY_LINKS)."""
    base = base_url.rstrip("/")
    return f"{base}/p/{_q(project_alias)}/e/{_q(kind)}/{_q(name)}"


def comment_url(base_url: str, project_alias: str, entity_kind: str,
                entity_name: str, comment_id: str, thread_kind: str,
                target_id: str | None = None, version_code: str | None = None,
                task_type: str | None = None,
                task_name: str | None = None) -> str:
    """Ссылка на конкретный комментарий в чате проекта.

    Формат совпадает с тем, что строит synx_engine для событий:
    `?c=<comment>&ck=<kind>&ci=<target>` (+ `v=` для версии).
    """
    base = f"{base_url.rstrip('/')}/p/{_q(project_alias)}"
    parts = [f"c={_q(comment_id)}", f"ck={_q(thread_kind)}"]
    if target_id:
        parts.append(f"ci={_q(target_id)}")
    if thread_kind == "version" and version_code:
        parts.append(f"v={_q(entity_kind)}-{_q(entity_name)}-{_q(version_code)}")
    elif thread_kind == "task" and task_type and task_name:
        parts.append(f"t={_q(entity_kind)}-{_q(entity_name)}-{_q(task_type)}-{_q(task_name)}")
    return base + "?" + "&".join(parts)


def task_url(base_url: str, project_alias: str, kind: str, name: str,
             task_type: str, task_name: str) -> str:
    base = base_url.rstrip("/")
    return (f"{base}/p/{_q(project_alias)}/e/{_q(kind)}/{_q(name)}"
            f"/t/{_q(task_type)}/{_q(task_name)}")
