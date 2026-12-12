//! Нативные роуты Rust-фасада. Каждый перенесённый эндпоинт повторяет контракт
//! Python-версии байт в байт по JSON, чтобы `static/app.js` не менялся.

use std::path::{Path, PathBuf};

use axum::extract::{Path as UrlPath, Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde::Deserialize;
use serde_json::{json, Value};

use crate::config;
use crate::db;
use crate::state::AppState;
use crate::static_files::is_hex_color;

type ApiError = (StatusCode, Json<Value>);
type ApiResult = Result<Response, ApiError>;

fn err(status: StatusCode, msg: impl Into<String>) -> ApiError {
    (status, Json(json!({"detail": msg.into()})))
}

fn internal<E: std::fmt::Display>(e: E) -> ApiError {
    err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string())
}

/// Выполняет блокирующую работу с SQLite в отдельном потоке.
async fn db_task<T, F>(path: PathBuf, f: F) -> Result<T, ApiError>
where
    T: Send + 'static,
    F: FnOnce(&Path) -> rusqlite::Result<T> + Send + 'static,
{
    tokio::task::spawn_blocking(move || f(&path))
        .await
        .map_err(internal)?
        .map_err(internal)
}

fn ok(v: Value) -> Response {
    Json(v).into_response()
}

// ---- health / meta --------------------------------------------------------

pub async fn health(State(st): State<AppState>) -> Response {
    ok(json!({
        "ok": true,
        "db": st.0.paths.db_path.to_string_lossy(),
        "pipeline": {"backend": st.backend_url(), "native": true},
        "uptime_sec": st.0.started.elapsed().as_secs(),
    }))
}

pub async fn meta(State(st): State<AppState>) -> Response {
    let p = st.0.paths.clone();
    let last_scan = db_task(p.db_path.clone(), |d| db::get_meta(d, "last_scan"))
        .await
        .ok()
        .flatten();
    let last_event = db_task(p.db_path.clone(), |d| db::get_meta(d, "last_event_sync"))
        .await
        .ok()
        .flatten();
    ok(json!({
        "last_scan": last_scan,
        "last_event_sync": last_event,
        "version": config::APP_VERSION,
        "db": p.db_path.to_string_lossy(),
        "data": p.data_dir.to_string_lossy(),
    }))
}

// ---- config / bots / prompt ----------------------------------------------

pub async fn get_config(State(st): State<AppState>) -> Response {
    ok(config::load_config(&st.0.paths))
}

pub async fn put_config(State(st): State<AppState>, Json(body): Json<Value>) -> ApiResult {
    let cfg = body
        .get("config")
        .cloned()
        .ok_or_else(|| err(StatusCode::UNPROCESSABLE_ENTITY, "config is required"))?;
    let p = st.0.paths.clone();
    let saved = tokio::task::spawn_blocking(move || config::save_config(&p, &cfg))
        .await
        .map_err(internal)?
        .map_err(internal)?;
    Ok(ok(saved))
}

pub async fn get_bots(State(st): State<AppState>) -> Response {
    ok(json!({"bots": config::load_bots(&st.0.paths)}))
}

pub async fn put_bots(State(st): State<AppState>, Json(body): Json<Value>) -> ApiResult {
    let bots = body
        .get("bots")
        .cloned()
        .ok_or_else(|| err(StatusCode::UNPROCESSABLE_ENTITY, "bots is required"))?;
    let p = st.0.paths.clone();
    let saved = tokio::task::spawn_blocking(move || config::save_bots(&p, &bots))
        .await
        .map_err(internal)?
        .map_err(internal)?;
    Ok(ok(json!({"bots": saved})))
}

pub async fn get_prompt(State(st): State<AppState>) -> Response {
    let prompt = config::load_system_prompt(&st.0.paths);
    ok(json!({"system_prompt": prompt}))
}

pub async fn put_prompt(State(st): State<AppState>, Json(body): Json<Value>) -> ApiResult {
    let text = body
        .get("system_prompt")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let p = st.0.paths.clone();
    tokio::task::spawn_blocking(move || config::save_system_prompt(&p, &text))
        .await
        .map_err(internal)?
        .map_err(internal)?;
    Ok(ok(json!({"ok": true})))
}

// ---- UI state -------------------------------------------------------------

#[derive(Deserialize)]
pub struct ZoomBody {
    zoom: f64,
}

pub async fn zoom_get(State(st): State<AppState>) -> Response {
    let data = config::read_json_file(&st.0.paths.data_dir.join("ui_zoom.json")).unwrap_or(json!({}));
    let zoom = data.get("zoom").and_then(|v| v.as_f64()).unwrap_or(1.0);
    ok(json!({ "zoom": zoom }))
}

pub async fn zoom_set(State(st): State<AppState>, Json(body): Json<ZoomBody>) -> ApiResult {
    let zoom = body.zoom.clamp(0.7, 1.6);
    let path = st.0.paths.data_dir.join("ui_zoom.json");
    tokio::task::spawn_blocking(move || config::write_json_file(&path, &json!({"zoom": zoom})))
        .await
        .map_err(internal)?
        .map_err(internal)?;
    Ok(ok(json!({ "zoom": zoom })))
}

pub async fn theme_get(State(st): State<AppState>) -> Response {
    let data = config::read_json_file(&st.0.paths.data_dir.join("ui_theme.json"))
        .unwrap_or_else(|| json!({"id": "", "colors": {}}));
    ok(data)
}

pub async fn theme_set(State(st): State<AppState>, Json(body): Json<Value>) -> ApiResult {
    let mut colors = serde_json::Map::new();
    for key in ["bg", "field", "text", "sel"] {
        let value = body
            .get("colors")
            .and_then(|c| c.get(key))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if is_hex_color(&value) {
            colors.insert(key.to_string(), Value::String(value));
        }
    }
    let id: String = body
        .get("id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .chars()
        .take(80)
        .collect();
    let data = json!({"id": id, "colors": Value::Object(colors)});
    let path = st.0.paths.data_dir.join("ui_theme.json");
    let payload = data.clone();
    tokio::task::spawn_blocking(move || config::write_json_file(&path, &payload))
        .await
        .map_err(internal)?
        .map_err(internal)?;
    Ok(ok(data))
}

pub async fn panels_get(State(st): State<AppState>) -> Response {
    let data = config::read_json_file(&st.0.paths.data_dir.join("ui_chat_panels.json"))
        .unwrap_or(json!({}));
    ok(json!({
        "composer_height": data.get("composer_height").and_then(|v| v.as_f64()).unwrap_or(0.0),
        "sidebar_collapsed": data.get("sidebar_collapsed").and_then(|v| v.as_bool()).unwrap_or(false),
    }))
}

pub async fn panels_set(State(st): State<AppState>, Json(body): Json<Value>) -> ApiResult {
    let path = st.0.paths.data_dir.join("ui_chat_panels.json");
    let mut data = config::read_json_file(&path).unwrap_or(json!({}));
    if let Some(h) = body.get("composer_height").and_then(|v| v.as_f64()) {
        data["composer_height"] = json!(h.clamp(0.0, 2000.0));
    }
    if let Some(c) = body.get("sidebar_collapsed").and_then(|v| v.as_bool()) {
        data["sidebar_collapsed"] = json!(c);
    }
    if data.get("composer_height").is_none() {
        data["composer_height"] = json!(0);
    }
    if data.get("sidebar_collapsed").is_none() {
        data["sidebar_collapsed"] = json!(false);
    }
    let payload = data.clone();
    tokio::task::spawn_blocking(move || config::write_json_file(&path, &payload))
        .await
        .map_err(internal)?
        .map_err(internal)?;
    Ok(ok(data))
}

// ---- chat sessions --------------------------------------------------------

#[derive(Deserialize)]
pub struct SessionBody {
    #[serde(default)]
    title: Option<String>,
}

#[derive(Deserialize)]
pub struct SessionQuery {
    #[serde(default = "default_session")]
    session_id: String,
}

fn default_session() -> String {
    "default".to_string()
}

fn default_limit() -> i64 {
    200
}

pub async fn sessions_list(State(st): State<AppState>) -> ApiResult {
    let rows = db_task(st.0.paths.db_path.clone(), |d| db::list_chat_sessions(d)).await?;
    Ok(ok(json!({ "sessions": rows })))
}

pub async fn sessions_create(State(st): State<AppState>, body: Option<Json<SessionBody>>) -> ApiResult {
    let title = body
        .and_then(|Json(b)| b.title)
        .filter(|t| !t.trim().is_empty())
        .unwrap_or_else(|| "Новый чат".to_string());
    let row = db_task(st.0.paths.db_path.clone(), move |d| {
        db::create_chat_session(d, &title)
    })
    .await?;
    Ok(ok(json!({ "session": row })))
}

pub async fn sessions_delete(
    State(st): State<AppState>,
    UrlPath(session_id): UrlPath<String>,
) -> ApiResult {
    db_task(st.0.paths.db_path.clone(), move |d| {
        db::delete_chat_session(d, &session_id)
    })
    .await?;
    Ok(ok(json!({"ok": true})))
}

pub async fn messages(State(st): State<AppState>, Query(q): Query<SessionQuery>) -> ApiResult {
    // Python-версия отдаёт последние 200 сообщений и игнорирует `limit`,
    // поэтому здесь тоже фиксируем 200 — иначе поедет интерфейс чата.
    let rows = db_task(st.0.paths.db_path.clone(), move |d| {
        db::list_chat_messages(d, &q.session_id, 200)
    })
    .await?;
    Ok(ok(json!({ "messages": rows })))
}

#[derive(Deserialize)]
pub struct ContextBody {
    #[serde(default)]
    session_id: Option<String>,
    #[serde(default)]
    markdown: Option<String>,
}

pub async fn context_set(State(st): State<AppState>, Json(body): Json<ContextBody>) -> ApiResult {
    let session = body.session_id.unwrap_or_else(default_session);
    let markdown = body.markdown.unwrap_or_default();
    let len = markdown.chars().count();
    let md = markdown.clone();
    db_task(st.0.paths.db_path.clone(), move |d| {
        db::set_chat_context(d, &session, &md)
    })
    .await?;
    Ok(ok(json!({"ok": true, "length": len})))
}

#[derive(Deserialize)]
pub struct ContextQuery {
    #[serde(default = "default_session")]
    session_id: String,
}

pub async fn context_clear(State(st): State<AppState>, Query(q): Query<ContextQuery>) -> ApiResult {
    db_task(st.0.paths.db_path.clone(), move |d| {
        db::set_chat_context(d, &q.session_id, "")
    })
    .await?;
    Ok(ok(json!({"ok": true})))
}

// ---- log ------------------------------------------------------------------

#[derive(Deserialize)]
pub struct LogQuery {
    #[serde(default = "default_limit")]
    limit: i64,
}

pub async fn log(State(st): State<AppState>, Query(q): Query<LogQuery>) -> ApiResult {
    let rows = db_task(st.0.paths.db_path.clone(), move |d| {
        db::recent_events(d, q.limit)
    })
    .await?;
    Ok(ok(json!({ "events": rows })))
}

// ---- AI ------------------------------------------------------------------

pub async fn ai_test(State(st): State<AppState>) -> ApiResult {
    let client = crate::ai::AiClient::from_config(&st.0.paths, st.0.http.clone());
    match client.test().await {
        Ok(body) => Ok(ok(body)),
        Err(e) => Err(err(StatusCode::BAD_REQUEST, e.to_string())),
    }
}

// ---- задачи ---------------------------------------------------------------

#[derive(Deserialize)]
pub struct TaskListQuery {
    #[serde(default = "default_task_limit")]
    limit: i64,
}

fn default_task_limit() -> i64 {
    500
}

pub async fn tasks(State(st): State<AppState>, Query(q): Query<TaskListQuery>) -> ApiResult {
    let rows = db_task(st.0.paths.db_path.clone(), move |d| db::list_tasks(d, q.limit)).await?;
    Ok(ok(json!({ "tasks": rows })))
}

pub async fn tasks_active(State(st): State<AppState>) -> ApiResult {
    let row = db_task(st.0.paths.db_path.clone(), |d| db::active_task(d)).await?;
    Ok(ok(json!({ "task": row })))
}

async fn set_task_state(
    st: &AppState,
    tid: i64,
    fields: &[(&'static str, Value)],
    kind: &'static str,
    message: &'static str,
) -> Result<(), ApiError> {
    let owned: Vec<(&'static str, Value)> = fields.to_vec();
    db_task(st.0.paths.db_path.clone(), move |d| {
        db::update_task(d, tid, &owned)?;
        db::add_event(d, Some(tid), kind, message)
    })
    .await?;
    Ok(())
}

pub async fn task_pause(State(st): State<AppState>, UrlPath(tid): UrlPath<i64>) -> ApiResult {
    set_task_state(
        &st,
        tid,
        &[
            ("paused", json!(1)),
            ("status", json!("paused")),
            ("stage", json!("paused")),
        ],
        "pause",
        "task paused",
    )
    .await?;
    Ok(ok(json!({"ok": true})))
}

pub async fn task_resume(State(st): State<AppState>, UrlPath(tid): UrlPath<i64>) -> ApiResult {
    set_task_state(
        &st,
        tid,
        &[
            ("paused", json!(0)),
            ("status", json!("queued")),
            ("stage", json!("queued")),
        ],
        "resume",
        "task resumed",
    )
    .await?;
    Ok(ok(json!({"ok": true})))
}

pub async fn task_skip(State(st): State<AppState>, UrlPath(tid): UrlPath<i64>) -> ApiResult {
    set_task_state(
        &st,
        tid,
        &[
            ("skipped", json!(1)),
            ("status", json!("skipped")),
            ("stage", json!("skipped")),
        ],
        "skip",
        "task skipped",
    )
    .await?;
    Ok(ok(json!({"ok": true})))
}

pub async fn task_unskip(State(st): State<AppState>, UrlPath(tid): UrlPath<i64>) -> ApiResult {
    set_task_state(
        &st,
        tid,
        &[
            ("skipped", json!(0)),
            ("status", json!("queued")),
            ("stage", json!("queued")),
        ],
        "unskip",
        "task unskipped",
    )
    .await?;
    Ok(ok(json!({"ok": true})))
}

#[derive(Deserialize)]
pub struct DeleteTaskQuery {
    #[serde(default)]
    delete_files: bool,
}

pub async fn task_delete(
    State(st): State<AppState>,
    UrlPath(tid): UrlPath<i64>,
    Query(q): Query<DeleteTaskQuery>,
) -> ApiResult {
    let task = db_task(st.0.paths.db_path.clone(), move |d| db::get_task(d, tid)).await?;
    let Some(task) = task else {
        return Err(err(StatusCode::NOT_FOUND, "task not found"));
    };
    if q.delete_files {
        if let Some(dir) = task.get("work_dir").and_then(|v| v.as_str()) {
            if !dir.is_empty() {
                let _ = std::fs::remove_dir_all(dir);
            }
        }
    }
    db_task(st.0.paths.db_path.clone(), move |d| db::delete_task(d, tid)).await?;
    Ok(ok(json!({"ok": true})))
}

pub async fn tasks_delete_done(State(st): State<AppState>) -> ApiResult {
    let n = db_task(st.0.paths.db_path.clone(), |d| db::delete_done(d)).await?;
    Ok(ok(json!({"ok": true, "deleted": n})))
}

// ---- чат -------------------------------------------------------------------

#[derive(Deserialize)]
pub struct ChatClearQuery {
    #[serde(default = "default_session")]
    session_id: String,
}

pub async fn chat_clear(State(st): State<AppState>, Query(q): Query<ChatClearQuery>) -> ApiResult {
    db_task(st.0.paths.db_path.clone(), move |d| {
        db::clear_chat(d, &q.session_id)
    })
    .await?;
    Ok(ok(json!({"ok": true})))
}

// ---- сборка роутера -------------------------------------------------------

pub fn native_routes() -> axum::Router<AppState> {
    use axum::routing::{delete, get, post};

    axum::Router::new()
        .route("/api/health", get(health))
        .route("/api/meta", get(meta))
        .route("/api/config", get(get_config).put(put_config))
        .route("/api/bots", get(get_bots).put(put_bots))
        .route("/api/system-prompt", get(get_prompt).put(put_prompt))
        .route("/api/ui/zoom", get(zoom_get).post(zoom_set))
        .route("/api/ui/theme", get(theme_get).post(theme_set))
        .route("/api/ui/chat-panels", get(panels_get).post(panels_set))
        .route("/api/chat/sessions", get(sessions_list).post(sessions_create))
        .route("/api/chat/sessions/{session_id}", delete(sessions_delete))
        .route("/api/chat/messages", get(messages))
        .route("/api/chat/context", post(context_set).delete(context_clear))
        .route("/api/chat/clear", post(chat_clear))
        .route("/api/log", get(log))
        .route("/api/ai/test", post(ai_test))
        .route("/api/tasks", get(tasks))
        .route("/api/tasks/active", get(tasks_active))
        .route("/api/tasks/delete-done", post(tasks_delete_done))
        .route("/api/tasks/{tid}/pause", post(task_pause))
        .route("/api/tasks/{tid}/resume", post(task_resume))
        .route("/api/tasks/{tid}/skip", post(task_skip))
        .route("/api/tasks/{tid}/unskip", post(task_unskip))
        .route("/api/tasks/{tid}", delete(task_delete))
}
