//! Классификация результата задачи: звук или видео. Порт `media_kind.py`.
//! Нужна таблице задач, чтобы `media_kind`/`media_label` совпадали с Python.

use serde_json::Value;

const AUDIO_EXTS: &[&str] = &[
    "wav", "mp3", "flac", "ogg", "m4a", "aac", "opus", "aiff", "aif",
];
const VIDEO_EXTS: &[&str] = &["mp4", "mov", "webm", "mkv", "avi", "m4v", "mpg", "mpeg"];

const AUDIO_EXACT: &[&str] = &[
    "audio", "sound", "voice", "vo", "tts", "speech", "music", "sfx", "foley", "dub",
    "dubbing", "речь", "речи",
];
const AUDIO_STEMS: &[&str] = &["озвуч", "звук", "реплик", "голос", "музык"];

const VIDEO_WORDS: &[&str] = &[
    "video", "movie", "film", "clip", "anim", "conform", "render", "wan", "i2v", "t2v",
    "видео", "ролик", "анимац", "рендер",
];

const AUDIO_PROFILES: &[&str] = &[
    "tts", "voice", "audio", "sound", "music", "sfx", "foley", "qwen", "fish",
    "stable_audio", "ace_step",
];
const VIDEO_PROFILES: &[&str] = &[
    "i2v", "t2v", "video", "wan", "conform", "animate",
];

/// Порядок важен: Python проверяет алиасы по очереди.
const ALIASES: &[(&str, &str)] = &[
    ("audio", "audio"),
    ("sound", "audio"),
    ("voice", "audio"),
    ("звук", "audio"),
    ("аудио", "audio"),
    ("озвучка", "audio"),
    ("video", "video"),
    ("movie", "video"),
    ("видео", "video"),
    ("ролик", "video"),
];

pub fn normalize(value: Option<&Value>) -> Option<&'static str> {
    let text = match value {
        Some(Value::String(s)) => s.to_lowercase(),
        Some(Value::Number(n)) => n.to_string(),
        _ => return None,
    };
    let text = text.trim().to_string();
    if text.is_empty() {
        return None;
    }
    ALIASES
        .iter()
        .find(|(key, _)| text.contains(key))
        .map(|(_, kind)| *kind)
}

fn dict(value: &Value) -> &serde_json::Map<String, Value> {
    static EMPTY: std::sync::OnceLock<serde_json::Map<String, Value>> = std::sync::OnceLock::new();
    value
        .as_object()
        .unwrap_or_else(|| EMPTY.get_or_init(serde_json::Map::new))
}

fn is_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::String(s) => !s.is_empty(),
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn get_str<'a>(map: &'a serde_json::Map<String, Value>, key: &str) -> Option<&'a Value> {
    map.get(key).filter(|v| is_truthy(v))
}

fn profile_kind(profile: Option<&Value>) -> Option<&'static str> {
    let text = match profile {
        Some(Value::String(s)) => s.to_lowercase(),
        _ => return None,
    };
    let text = text.trim().to_string();
    if text.is_empty() {
        return None;
    }
    if AUDIO_PROFILES.iter().any(|w| text.contains(w)) {
        return Some("audio");
    }
    if VIDEO_PROFILES.iter().any(|w| text.contains(w)) {
        return Some("video");
    }
    None
}

fn ext_kind(path: Option<&Value>) -> Option<&'static str> {
    let text = path?.as_str()?;
    let ext = std::path::Path::new(text)
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_lowercase();
    if AUDIO_EXTS.contains(&ext.as_str()) {
        return Some("audio");
    }
    if VIDEO_EXTS.contains(&ext.as_str()) {
        return Some("video");
    }
    None
}

fn tokens(text: &str) -> Vec<String> {
    text.to_lowercase()
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|t| !t.is_empty())
        .map(String::from)
        .collect()
}

fn audio_word(text: &str) -> bool {
    tokens(text).iter().any(|t| {
        AUDIO_EXACT.contains(&t.as_str()) || AUDIO_STEMS.iter().any(|s| t.starts_with(s))
    })
}

fn video_word(text: &str) -> bool {
    let lower = text.to_lowercase();
    VIDEO_WORDS.iter().any(|w| lower.contains(w))
}

fn audio_in_prompt(prompt: &str) -> bool {
    let lower = prompt.to_lowercase();
    lower.contains("озвуч")
        || (lower.contains("синтез") && lower.contains("речи"))
        || lower.contains("text-to-speech")
        || lower.contains("text to speech")
        || lower.contains("text_to_speech")
        || tokens(prompt).iter().any(|t| t == "tts")
}

#[allow(clippy::too_many_arguments)]
pub fn detect_media_kind(
    task_name: &str,
    task_type: &str,
    prompt: &str,
    media_kind: Option<&Value>,
    source: &Value,
    plan: &Value,
    workflow_config: Option<&Value>,
    result_file: Option<&Value>,
) -> String {
    if let Some(kind) = normalize(media_kind) {
        return kind.to_string();
    }

    let src = dict(source);
    let pln = dict(plan);
    for container in [src, pln] {
        if let Some(kind) = normalize(
            get_str(container, "media_kind")
                .or_else(|| get_str(container, "result_kind"))
                .or_else(|| get_str(container, "target_kind")),
        ) {
            return kind.to_string();
        }
        let wf = container
            .get("workflow_config")
            .map(dict)
            .and_then(|m| get_str(m, "profile"))
            .or_else(|| get_str(container, "profile"));
        if let Some(kind) = profile_kind(wf) {
            return kind.to_string();
        }
    }
    if let Some(kind) = ext_kind(result_file) {
        return kind.to_string();
    }

    let wconf = workflow_config
        .map(dict)
        .or_else(|| src.get("workflow_config").map(dict))
        .or_else(|| pln.get("workflow_config").map(dict));
    if let Some(kind) = profile_kind(wconf.and_then(|m| get_str(m, "profile"))) {
        return kind.to_string();
    }

    let name_text = format!("{task_name} {task_type}");
    if audio_word(&name_text) {
        return "audio".to_string();
    }
    if video_word(&name_text) {
        return "video".to_string();
    }
    if audio_in_prompt(prompt) {
        return "audio".to_string();
    }
    "video".to_string()
}

#[allow(dead_code)]
pub fn kind_label(kind: Option<&Value>) -> &'static str {
    if normalize(kind) == Some("audio") {
        "звук"
    } else {
        "видео"
    }
}
