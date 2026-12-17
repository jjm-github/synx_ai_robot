"""Политика инструментов в режиме бота (synx-сессия).

Бот — production-ассистент, а не генератор: в режиме `synx:*` ему доступны
только безопасные операции с проектом. Политика применяется дважды:

* при формировании списка tools для модели (она их даже не видит);
* при исполнении — если модель всё же вызвала запрещённый инструмент,
  `_execute_tool` вернёт ошибку и ничего не произойдёт.
"""
from __future__ import annotations

from typing import Any

BOT_SESSION_PREFIX = "synx:"

# Чтение проекта.
READ_TOOLS = {
    "synx_projects",
    "synx_asset_types",
    "synx_task_types",
    "synx_bots",
    "synx_entities",
    "synx_shots",
    "synx_tasks",
    "synx_versions",
    "synx_find_version",
    "synx_entity_comments",
    "synx_project_news",
    "synx_make_playlist",
}

# Новые комментарии/упоминания за период + ссылки.
COMMENT_TOOLS = {
    "synx_new_comments",
}

# Создание сущностей, задач и ответы в комментариях.
WRITE_TOOLS = {
    "synx_create_entity",
    "synx_create_task",
    "synx_entity_comment",
    "synx_task_comment",
    # текст публикуется версией под задачей; медиа-публикации запрещены
    "publish_text_document",
}

# Ссылки и картинки в чате (только в режиме бота).
CHAT_TOOLS = {
    "synx_link",
    "chat_show_image",
}

# Безопасное чтение вне synx. Файлы не даём: в bots.json лежат пароли
# других ботов, а воркеру они не нужны.
LOCAL_READ_TOOLS = {
    "web_search",
    "web_fetch",
    "web_image_search",
}

BOT_ALLOWED = (READ_TOOLS | COMMENT_TOOLS | WRITE_TOOLS | CHAT_TOOLS
               | LOCAL_READ_TOOLS)

# Явный запрет — для документации и тестов. Всё, чего нет в BOT_ALLOWED,
# и так недоступно, но список фиксирует намерение.
BOT_DENIED = {
    # ComfyUI и генерации
    "generate_image",
    "generate_from_synx_version",
    "queue_generation_tasks",
    "comfyui_open",
    "comfyui_start",
    "comfyui_stop",
    "comfyui_status",
    # медиа-публикации и PDF-сборки
    "publish_images_as_version",
    "publish_pdf_as_version",
    "publish_daily_pdf",
    "publish_shot_script",
    "make_pdf_from_images",
    "make_text_pdf",
    "pdf_render_pages",
    "verify_pdf",
    "repair_pdf_task",
    "ffmpeg",
    # опасное на машине
    "run_shell",
    "fs_list",
    "fs_read",
    "fs_write",
    "fs_delete",
    "open_url",
    "mcp_list_tools",
    "mcp_call",
    # разрушительные операции в проекте
    "synx_delete_entity",
    "synx_update_entity",
    "synx_set_task_status",
    "synx_assign_task",
    "synx_link_assets",
    "synx_link_shot_assets",
    "synx_attach_files",
    # сценарии/паспорта/массовые операции
    "create_shots_from_script",
    "create_tasks_for_all_shots",
    "check_shot_script",
    "queue_script_task",
    "start_passport_batch",
    "export_obsidian_map",
}


def is_bot_session(session_id: str | None) -> bool:
    return bool(session_id) and str(session_id).startswith(BOT_SESSION_PREFIX)


def allowed(name: str) -> bool:
    return name in BOT_ALLOWED


def guard(name: str, session_id: str | None) -> dict[str, Any] | None:
    """Вернуть ошибку, если инструмент запрещён в этой сессии."""
    if not is_bot_session(session_id):
        return None
    if allowed(name):
        return None
    return {
        "error": "tool_not_allowed",
        "message": (f"Инструмент «{name}» недоступен в режиме бота. "
                    "Доступны работа с проектом, комментариями, текстовыми "
                    "версиями и ссылками; генерации, ComfyUI, shell и запись "
                    "файлов отключены."),
    }


def tools_for(session_id: str | None, tools: list[dict[str, Any]],
              bot_only: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Отфильтровать схемы инструментов под режим сессии."""
    if not is_bot_session(session_id):
        return tools
    allowed_schemas = [
        t for t in tools
        if allowed(str((t.get("function") or {}).get("name") or ""))
    ]
    for extra in bot_only or []:
        name = str((extra.get("function") or {}).get("name") or "")
        if allowed(name) and not any(
            (t.get("function") or {}).get("name") == name for t in allowed_schemas
        ):
            allowed_schemas.append(extra)
    return allowed_schemas
