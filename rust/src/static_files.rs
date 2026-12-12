//! Статика и HTML-оболочка. Файлы те же (`static/`), поведение то же:
//! `/` отдаёт index.html с инъекцией сохранённой темы, `/static/*` — без кэша.

use std::path::{Component, Path as FsPath, PathBuf};

use axum::body::Body;
use axum::extract::{Path, State};
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use serde_json::{json, Value};

use crate::config::{self, Paths};
use crate::state::AppState;

fn content_type(path: &FsPath) -> &'static str {
    match path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "html" | "htm" => "text/html; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "js" | "mjs" => "text/javascript; charset=utf-8",
        "json" => "application/json; charset=utf-8",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "gif" => "image/gif",
        "ico" => "image/x-icon",
        "woff" => "font/woff",
        "woff2" => "font/woff2",
        "ttf" => "font/ttf",
        "otf" => "font/otf",
        "mp4" => "video/mp4",
        "webm" => "video/webm",
        "mp3" => "audio/mpeg",
        "wav" => "audio/wav",
        "pdf" => "application/pdf",
        "txt" | "md" => "text/plain; charset=utf-8",
        _ => "application/octet-stream",
    }
}

fn no_store() -> [(header::HeaderName, &'static str); 1] {
    [(
        header::CACHE_CONTROL,
        "no-store, no-cache, must-revalidate, max-age=0",
    )]
}

/// Не пропускаем `..` и абсолютные пути: только относительные компоненты.
fn safe_join(base: &FsPath, rel: &str) -> Option<PathBuf> {
    let rel = rel.trim_start_matches('/');
    let rel_path = FsPath::new(rel);
    if rel_path
        .components()
        .any(|c| !matches!(c, Component::Normal(_) | Component::CurDir))
    {
        return None;
    }
    Some(base.join(rel_path))
}

pub async fn static_file(State(st): State<AppState>, Path(rel): Path<String>) -> Response {
    let base = st.0.paths.static_dir();
    let Some(path) = safe_join(&base, &rel) else {
        return StatusCode::NOT_FOUND.into_response();
    };
    if !path.is_file() {
        return StatusCode::NOT_FOUND.into_response();
    }
    match tokio::fs::read(&path).await {
        Ok(bytes) => {
            let ct = content_type(&path);
            (no_store(), [(header::CONTENT_TYPE, ct)], bytes).into_response()
        }
        Err(_) => StatusCode::NOT_FOUND.into_response(),
    }
}

pub async fn console(State(st): State<AppState>) -> Response {
    let path = st.0.paths.static_dir().join("console.html");
    match tokio::fs::read(&path).await {
        Ok(bytes) => (
            [(header::CONTENT_TYPE, "text/html; charset=utf-8")],
            bytes,
        )
            .into_response(),
        Err(_) => StatusCode::NOT_FOUND.into_response(),
    }
}

/// Как Python `json.dumps(value, ensure_ascii=False)`: пробелы после `,` и `:`.
/// Нужно, чтобы инъекция `SYNX_UI_STATE` в index.html совпадала байт в байт.
fn js_json(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&n.to_string()),
        Value::String(_) => out.push_str(&serde_json::to_string(value).unwrap_or_default()),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                js_json(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            out.push('{');
            for (i, (k, v)) in map.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                out.push_str(&serde_json::to_string(k).unwrap_or_default());
                out.push_str(": ");
                js_json(v, out);
            }
            out.push('}');
        }
    }
}

fn ui_state(p: &Paths) -> Value {
    let theme = config::read_json_file(&p.data_dir.join("ui_theme.json")).unwrap_or(json!({}));
    let mut state = serde_json::Map::new();

    let theme_id = theme
        .get("id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if !theme_id.is_empty() {
        state.insert("theme".into(), Value::String(theme_id));
    }

    let colors = theme.get("colors").cloned().unwrap_or(json!({}));
    let keys = ["bg", "field", "text", "sel"];
    let valid = keys.iter().all(|k| {
        colors
            .get(*k)
            .and_then(|v| v.as_str())
            .map(is_hex_color)
            .unwrap_or(false)
    });
    if valid {
        let joined = keys
            .iter()
            .map(|k| colors.get(*k).and_then(|v| v.as_str()).unwrap_or(""))
            .collect::<Vec<_>>()
            .join(",");
        state.insert("theme_colors".into(), Value::String(joined));
    }

    let panels =
        config::read_json_file(&p.data_dir.join("ui_chat_panels.json")).unwrap_or(json!({}));
    if panels
        .get("sidebar_collapsed")
        .and_then(|v| v.as_bool())
        .unwrap_or(false)
    {
        state.insert("sidebar_collapsed".into(), Value::Bool(true));
    }

    Value::Object(state)
}

pub fn is_hex_color(s: &str) -> bool {
    s.len() == 7
        && s.starts_with('#')
        && s[1..].chars().all(|c| c.is_ascii_hexdigit())
}

pub async fn index(State(st): State<AppState>) -> Response {
    let path = st.0.paths.static_dir().join("index.html");
    let html = match tokio::fs::read_to_string(&path).await {
        Ok(h) => h,
        Err(_) => return StatusCode::NOT_FOUND.into_response(),
    };
    let state = ui_state(&st.0.paths);
    let mut state_json = String::new();
    js_json(&state, &mut state_json);
    let inject = format!("<script>window.SYNX_UI_STATE = {state_json};</script>\n  ");
    let marker = r#"<script src="/static/theme.js"></script>"#;
    let html = if html.contains(marker) {
        html.replacen(marker, &format!("{inject}{marker}"), 1)
    } else {
        html
    };
    (
        no_store(),
        [(header::CONTENT_TYPE, "text/html; charset=utf-8")],
        Body::from(html),
    )
        .into_response()
}
