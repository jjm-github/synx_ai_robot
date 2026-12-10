"""Classify what a pipeline task produces: audio or video.

The Tasks table must tell the user at a glance whether a queued job renders
sound (TTS, voice-over, music, SFX) or picture (shot render, conform, WAN).
The value is stored explicitly when a task is created and can always be
re-derived from the task name/type, workflow profile or the result file.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".aiff", ".aif"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".mpg", ".mpeg"}

_AUDIO_WORDS = re.compile(
    r"(^|[_\s-])(audio|sound|voice|vo|tts|speech|music|sfx|foley|dub|dubbing|"
    r"озвуч\w*|звук\w*|реплик\w*|голос\w*|речь|речи|музык\w*)([_\s-]|$)",
    re.IGNORECASE,
)
_VIDEO_WORDS = re.compile(
    r"(video|movie|film|clip|anim|conform|render|wan|i2v|t2v|"
    r"видео|ролик|анимац\w*|рендер\w*)",
    re.IGNORECASE,
)
_AUDIO_PROFILES = ("tts", "voice", "audio", "sound", "music", "sfx", "foley",
                   "qwen", "fish", "stable_audio", "ace_step")
_VIDEO_PROFILES = ("i2v", "t2v", "video", "wan", "conform", "animate")

_ALIASES = {
    "audio": "audio", "sound": "audio", "voice": "audio", "звук": "audio",
    "аудио": "audio", "озвучка": "audio",
    "video": "video", "movie": "video", "видео": "video", "ролик": "video",
}


def normalize(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    for key, kind in _ALIASES.items():
        if key in text:
            return kind
    return None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _profile_kind(profile: Any) -> str | None:
    text = str(profile or "").strip().lower()
    if not text:
        return None
    if any(word in text for word in _AUDIO_PROFILES):
        return "audio"
    if any(word in text for word in _VIDEO_PROFILES):
        return "video"
    return None


def _ext_kind(path: Any) -> str | None:
    if not path:
        return None
    ext = Path(str(path)).suffix.lower()
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def detect_media_kind(*, task_name: str = "", task_type: str = "",
                      prompt: str = "", media_kind: Any = None,
                      source: Any = None, plan: Any = None,
                      workflow_config: Any = None,
                      result_file: Any = None) -> str:
    """Return ``audio`` or ``video`` for a task.

    Explicit metadata wins, then the result file extension, then the workflow
    profile, then action words in the task name/type. A shot without any sign
    of sound is treated as video.
    """
    explicit = normalize(media_kind)
    if explicit:
        return explicit

    src = _dict(source)
    pln = _dict(plan)
    for container in (src, pln):
        explicit = normalize(container.get("media_kind") or container.get("result_kind")
                             or container.get("target_kind"))
        if explicit:
            return explicit
        kind = _profile_kind(_dict(container.get("workflow_config")).get("profile")
                             or container.get("profile"))
        if kind:
            return kind

    kind = _ext_kind(result_file)
    if kind:
        return kind

    wconf = _dict(workflow_config) or _dict(src.get("workflow_config")) \
        or _dict(pln.get("workflow_config"))
    kind = _profile_kind(wconf.get("profile"))
    if kind:
        return kind

    name_text = " ".join(str(part or "") for part in (task_name, task_type))
    if _AUDIO_WORDS.search(name_text):
        return "audio"
    if _VIDEO_WORDS.search(name_text):
        return "video"

    # Last resort: explicit audio wording in the prompt. Video prompts often
    # mention sound design, so only accept strong audio verbs here.
    if re.search(r"(озвуч\w*|синтез\w* речи|text.to.speech|\btts\b)", str(prompt or ""),
                 re.IGNORECASE):
        return "audio"
    return "video"


def kind_label(kind: Any) -> str:
    return "звук" if normalize(kind) == "audio" else "видео"
