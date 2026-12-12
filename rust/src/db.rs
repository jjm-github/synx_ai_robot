//! SQLite-слой. Схема и запросы повторяют `db.py`, чтобы Rust и Python могли
//! работать с одной базой `data/robot.sqlite3` без миграций.

use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::types::ValueRef;
use rusqlite::{Connection, Row};
use serde_json::{Map, Value};

pub fn now() -> String {
    chrono::Local::now().format("%Y-%m-%dT%H:%M:%S").to_string()
}

pub fn connect(path: &Path) -> rusqlite::Result<Connection> {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let conn = Connection::open(path)?;
    conn.busy_timeout(Duration::from_secs(30))?;
    conn.query_row("PRAGMA journal_mode=WAL", [], |_| Ok(()))?;
    conn.execute_batch("PRAGMA foreign_keys=ON;")?;
    Ok(conn)
}

const SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS publications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    project_alias TEXT,
    entity_id TEXT NOT NULL,
    shot TEXT,
    thread_kind TEXT,
    task_id TEXT,
    version_id TEXT,
    version_number INTEGER,
    comment_id TEXT NOT NULL UNIQUE,
    author TEXT,
    body TEXT,
    created_at TEXT,
    attachments_json TEXT DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'new',
    analysis_json TEXT,
    analysis_md TEXT,
    analysis_md_path TEXT,
    needs_action INTEGER,
    publication_type TEXT,
    analysis_source TEXT,
    answered_by_version INTEGER DEFAULT 0,
    answer_version_number INTEGER,
    answer_version_code TEXT,
    is_mention INTEGER DEFAULT 0,
    analysis_tokens INTEGER DEFAULT 0,
    created_db TEXT NOT NULL,
    updated_db TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pub_status ON publications(status);
CREATE INDEX IF NOT EXISTS idx_pub_entity ON publications(entity_id);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    publication_id INTEGER,
    synx_task_id TEXT,
    project_id TEXT,
    entity_id TEXT,
    shot TEXT,
    task_name TEXT,
    task_type TEXT,
    media_kind TEXT,
    bot TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT 'queued',
    progress REAL DEFAULT 0,
    tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    elapsed_sec REAL DEFAULT 0,
    prompt TEXT,
    negative TEXT,
    plan_json TEXT,
    plan_md TEXT,
    plan_md_path TEXT,
    workflow_json TEXT,
    source_json TEXT,
    work_dir TEXT,
    render_dir TEXT,
    result_file TEXT,
    version_id TEXT,
    version_code TEXT,
    synx_url TEXT,
    error TEXT,
    paused INTEGER DEFAULT 0,
    skipped INTEGER DEFAULT 0,
    priority INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, id);
CREATE INDEX IF NOT EXISTS idx_tasks_active ON tasks(status, paused, skipped);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    kind TEXT,
    message TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    context_md TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL,
    content TEXT,
    images_json TEXT DEFAULT '[]',
    generated_json TEXT DEFAULT '[]',
    playlist_text TEXT,
    progress_json TEXT DEFAULT '[]',
    usage_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_session ON chat_messages(session_id, id);

CREATE TABLE IF NOT EXISTS chat_focus (
    session_id TEXT PRIMARY KEY,
    project TEXT,
    shot TEXT,
    version TEXT,
    last_text TEXT,
    publish_intent INTEGER DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_views (
    session_id TEXT NOT NULL DEFAULT 'default',
    project_id TEXT NOT NULL,
    last_seen_id INTEGER DEFAULT 0,
    last_seen_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_id, project_id)
);
"#;

/// Идемпотентная инициализация схемы + добавление колонок, появившихся позже
/// (повторяет `db.init()`).
pub fn init(path: &Path) -> rusqlite::Result<()> {
    let mut c = connect(path)?;
    c.execute_batch(SCHEMA)?;

    let tx = c.transaction()?;
    add_missing_columns(
        &tx,
        "tasks",
        &[
            ("render_dir", "TEXT"),
            ("plan_md", "TEXT"),
            ("plan_md_path", "TEXT"),
            ("version_code", "TEXT"),
            ("synx_url", "TEXT"),
            ("media_kind", "TEXT"),
            ("priority", "INTEGER DEFAULT 0"),
        ],
    )?;
    add_missing_columns(
        &tx,
        "publications",
        &[
            ("analysis_md", "TEXT"),
            ("analysis_md_path", "TEXT"),
            ("needs_action", "INTEGER"),
            ("publication_type", "TEXT"),
            ("analysis_source", "TEXT"),
            ("answered_by_version", "INTEGER DEFAULT 0"),
            ("answer_version_number", "INTEGER"),
            ("answer_version_code", "TEXT"),
            ("is_mention", "INTEGER DEFAULT 0"),
        ],
    )?;
    add_missing_columns(
        &tx,
        "chat_focus",
        &[("publish_intent", "INTEGER DEFAULT 0")],
    )?;
    add_missing_columns(&tx, "chat_sessions", &[("context_md", "TEXT")])?;
    add_missing_columns(
        &tx,
        "chat_messages",
        &[
            ("playlist_text", "TEXT"),
            ("progress_json", "TEXT DEFAULT '[]'"),
        ],
    )?;
    tx.execute(
        "INSERT OR IGNORE INTO chat_sessions (id,title,created_at,updated_at) VALUES ('default','Основной чат',?,?)",
        rusqlite::params![now(), now()],
    )?;
    tx.commit()?;
    Ok(())
}

fn add_missing_columns(
    c: &rusqlite::Transaction<'_>,
    table: &str,
    columns: &[(&str, &str)],
) -> rusqlite::Result<()> {
    let existing: Vec<String> = {
        let mut stmt = c.prepare(&format!("PRAGMA table_info({table})"))?;
        let rows = stmt.query_map([], |r| r.get::<_, String>(1))?;
        rows.collect::<rusqlite::Result<Vec<_>>>()?
    };
    for (col, typ) in columns {
        if !existing.iter().any(|c| c == col) {
            c.execute_batch(&format!("ALTER TABLE {table} ADD COLUMN {col} {typ}"))?;
        }
    }
    Ok(())
}

/// Универсальное превращение строки SQLite в JSON-объект.
pub fn row_to_json(row: &Row<'_>) -> rusqlite::Result<Value> {
    let mut map = Map::new();
    for (idx, name) in row.as_ref().column_names().iter().enumerate() {
        let value = match row.get_ref(idx)? {
            ValueRef::Null => Value::Null,
            ValueRef::Integer(i) => Value::from(i),
            ValueRef::Real(f) => serde_json::Number::from_f64(f)
                .map(Value::Number)
                .unwrap_or(Value::Null),
            ValueRef::Text(bytes) => {
                Value::String(String::from_utf8_lossy(bytes).into_owned())
            }
            ValueRef::Blob(bytes) => Value::String(format!("<blob {} bytes>", bytes.len())),
        };
        map.insert(name.to_string(), value);
    }
    Ok(Value::Object(map))
}

pub fn all(path: &Path, sql: &str, params: &[&dyn rusqlite::ToSql]) -> rusqlite::Result<Vec<Value>> {
    let c = connect(path)?;
    let mut stmt = c.prepare(sql)?;
    let rows = stmt.query_map(params, |r| row_to_json(r))?;
    rows.collect()
}

pub fn one(
    path: &Path,
    sql: &str,
    params: &[&dyn rusqlite::ToSql],
) -> rusqlite::Result<Option<Value>> {
    Ok(all(path, sql, params)?.into_iter().next())
}

pub fn execute(
    path: &Path,
    sql: &str,
    params: &[&dyn rusqlite::ToSql],
) -> rusqlite::Result<i64> {
    let c = connect(path)?;
    c.execute(sql, params)?;
    Ok(c.last_insert_rowid())
}

// ---- прикладные запросы (порт db.py) -------------------------------------

pub fn list_chat_sessions(path: &Path) -> rusqlite::Result<Vec<Value>> {
    all(
        path,
        "SELECT * FROM chat_sessions ORDER BY updated_at DESC, created_at DESC",
        &[],
    )
}

pub fn create_chat_session(path: &Path, title: &str) -> rusqlite::Result<Value> {
    let sid: String = uuid::Uuid::new_v4()
        .simple()
        .to_string()
        .chars()
        .take(16)
        .collect();
    let ts = now();
    execute(
        path,
        "INSERT INTO chat_sessions (id,title,created_at,updated_at) VALUES (?,?,?,?)",
        &[&sid, &title, &ts, &ts],
    )?;
    Ok(one(path, "SELECT * FROM chat_sessions WHERE id=?", &[&sid])?
        .unwrap_or(Value::Null))
}

pub fn delete_chat_session(path: &Path, session_id: &str) -> rusqlite::Result<()> {
    execute(path, "DELETE FROM chat_messages WHERE session_id=?", &[&session_id])?;
    execute(path, "DELETE FROM chat_sessions WHERE id=?", &[&session_id])?;
    Ok(())
}

#[allow(dead_code)]
pub fn clear_chat(path: &Path, session_id: &str) -> rusqlite::Result<()> {
    execute(path, "DELETE FROM chat_messages WHERE session_id=?", &[&session_id])?;
    Ok(())
}

pub fn list_chat_messages(
    path: &Path,
    session_id: &str,
    limit: i64,
) -> rusqlite::Result<Vec<Value>> {
    let rows = all(
        path,
        "SELECT * FROM (SELECT * FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        &[&session_id, &limit],
    )?;
    Ok(rows
        .into_iter()
        .map(|mut row| {
            if let Some(obj) = row.as_object_mut() {
                for (src, dst, empty) in [
                    ("images_json", "images", "[]"),
                    ("generated_json", "generated", "[]"),
                    ("usage_json", "usage", "{}"),
                    ("progress_json", "progress", "[]"),
                ] {
                    let parsed = obj
                        .get(src)
                        .and_then(|v| v.as_str())
                        .and_then(|s| serde_json::from_str::<Value>(s).ok())
                        .unwrap_or_else(|| serde_json::from_str(empty).unwrap());
                    obj.insert(dst.to_string(), parsed);
                }
            }
            row
        })
        .collect())
}

#[allow(dead_code)]
pub fn chat_context(path: &Path, session_id: &str) -> rusqlite::Result<String> {
    let row = one(
        path,
        "SELECT context_md FROM chat_sessions WHERE id=?",
        &[&session_id],
    )?;
    Ok(row
        .and_then(|v| v.get("context_md").and_then(|c| c.as_str()).map(String::from))
        .unwrap_or_default())
}

pub fn set_chat_context(path: &Path, session_id: &str, markdown: &str) -> rusqlite::Result<()> {
    let ts = now();
    execute(
        path,
        "INSERT OR IGNORE INTO chat_sessions (id,title,created_at,updated_at) VALUES (?,?,?,?)",
        &[&session_id, &"Новый чат", &ts, &ts],
    )?;
    execute(
        path,
        "UPDATE chat_sessions SET context_md=?, updated_at=? WHERE id=?",
        &[&markdown, &ts, &session_id],
    )?;
    Ok(())
}

#[allow(dead_code)]
pub fn set_meta(path: &Path, key: &str, value: &str) -> rusqlite::Result<()> {
    execute(
        path,
        "INSERT INTO meta (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        &[&key, &value],
    )?;
    Ok(())
}

pub fn get_meta(path: &Path, key: &str) -> rusqlite::Result<Option<String>> {
    let row = one(path, "SELECT value FROM meta WHERE key=?", &[&key])?;
    Ok(row.and_then(|v| v.get("value").and_then(|x| x.as_str()).map(String::from)))
}

pub fn recent_events(path: &Path, limit: i64) -> rusqlite::Result<Vec<Value>> {
    all(
        path,
        "SELECT * FROM events ORDER BY id DESC LIMIT ?",
        &[&limit],
    )
}

#[allow(dead_code)]
pub fn db_path_display(p: &PathBuf) -> String {
    p.to_string_lossy().into_owned()
}

// ---- задачи (порт db.py) --------------------------------------------------

fn is_object(v: &Value) -> bool {
    v.is_object()
}

fn parse_task_json(row: &mut Value) {
    if let Some(obj) = row.as_object_mut() {
        for key in ["plan_json", "workflow_json", "source_json"] {
            let parsed = obj
                .get(key)
                .and_then(|v| v.as_str())
                .and_then(|s| serde_json::from_str::<Value>(s).ok());
            if let Some(value) = parsed {
                obj.insert(key.to_string(), value);
            }
        }
    }
}

/// Добавляет поля, которые показывает таблица задач (порт `_enrich_task`).
pub fn enrich_task(row: &mut Value) {
    let obj = match row.as_object_mut() {
        Some(o) => o,
        None => return,
    };
    let src = obj
        .get("source_json")
        .filter(|v| is_object(v))
        .cloned()
        .unwrap_or_else(|| Value::Object(Default::default()));
    let plan = obj
        .get("plan_json")
        .filter(|v| is_object(v))
        .cloned()
        .unwrap_or_else(|| Value::Object(Default::default()));
    let shot = obj
        .get("shot")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();

    let pick = |values: &[&Value]| -> String {
        values
            .iter()
            .find_map(|v| v.as_str().filter(|s| !s.is_empty()))
            .unwrap_or("")
            .to_string()
    };
    let display_name = {
        let candidate = pick(&[
            src.get("display_name").unwrap_or(&Value::Null),
            plan.get("display_name").unwrap_or(&Value::Null),
            &Value::String(shot.clone()),
        ]);
        candidate
    };
    let shot_value = Value::String("shot".to_string());
    let entity_kind = pick(&[
        src.get("entity_kind").unwrap_or(&Value::Null),
        plan.get("entity_kind").unwrap_or(&Value::Null),
        if shot.is_empty() {
            &Value::Null
        } else {
            &shot_value
        },
    ]);

    let task_name = obj.get("task_name").and_then(|v| v.as_str()).unwrap_or("");
    let task_type = obj.get("task_type").and_then(|v| v.as_str()).unwrap_or("");
    let prompt = obj.get("prompt").and_then(|v| v.as_str()).unwrap_or("");
    let media = crate::media_kind::detect_media_kind(
        task_name,
        task_type,
        prompt,
        obj.get("media_kind"),
        &src,
        &plan,
        obj.get("workflow_json"),
        obj.get("result_file"),
    );
    let label = if media == "audio" { "звук" } else { "видео" };

    obj.insert("display_name".into(), Value::String(display_name));
    obj.insert("entity_kind".into(), Value::String(entity_kind));
    obj.insert("media_kind".into(), Value::String(media));
    obj.insert("media_label".into(), Value::String(label.into()));
}

pub fn list_tasks(path: &Path, limit: i64) -> rusqlite::Result<Vec<Value>> {
    let mut rows = all(path, "SELECT * FROM tasks ORDER BY id DESC LIMIT ?", &[&limit])?;
    for row in rows.iter_mut() {
        parse_task_json(row);
        enrich_task(row);
    }
    Ok(rows)
}

pub fn get_task(path: &Path, tid: i64) -> rusqlite::Result<Option<Value>> {
    let Some(mut row) = one(path, "SELECT * FROM tasks WHERE id=?", &[&tid])? else {
        return Ok(None);
    };
    parse_task_json(&mut row);
    enrich_task(&mut row);
    Ok(Some(row))
}

/// Активная задача: как в Python, без `_enrich_task`.
pub fn active_task(path: &Path) -> rusqlite::Result<Option<Value>> {
    let Some(mut row) = one(
        path,
        "SELECT * FROM tasks WHERE status='running' ORDER BY id DESC LIMIT 1",
        &[],
    )?
    else {
        return Ok(None);
    };
    parse_task_json(&mut row);
    Ok(Some(row))
}

fn to_sql_value(v: &Value) -> rusqlite::types::Value {
    use rusqlite::types::Value as Sql;
    match v {
        Value::Null => Sql::Null,
        Value::Bool(b) => Sql::Integer(i64::from(*b)),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Sql::Integer(i)
            } else {
                Sql::Real(n.as_f64().unwrap_or(0.0))
            }
        }
        Value::String(s) => Sql::Text(s.clone()),
        other => Sql::Text(other.to_string()),
    }
}

pub fn update_task(
    path: &Path,
    tid: i64,
    fields: &[(&str, Value)],
) -> rusqlite::Result<()> {
    if fields.is_empty() {
        return Ok(());
    }
    let mut sql = String::from("UPDATE tasks SET ");
    let mut values: Vec<rusqlite::types::Value> = Vec::new();
    for (idx, (key, value)) in fields.iter().enumerate() {
        if !key.chars().all(|c| c.is_ascii_lowercase() || c == '_') {
            return Err(rusqlite::Error::InvalidParameterName(key.to_string()));
        }
        if idx > 0 {
            sql.push_str(", ");
        }
        sql.push_str(key);
        sql.push_str("=?");
        values.push(to_sql_value(value));
    }
    sql.push_str(", updated_at=? WHERE id=?");
    values.push(to_sql_value(&Value::String(now())));
    values.push(to_sql_value(&Value::from(tid)));

    let c = connect(path)?;
    c.execute(&sql, rusqlite::params_from_iter(values))?;
    Ok(())
}

pub fn delete_task(path: &Path, tid: i64) -> rusqlite::Result<()> {
    execute(path, "DELETE FROM tasks WHERE id=?", &[&tid])?;
    Ok(())
}

pub fn delete_done(path: &Path) -> rusqlite::Result<i64> {
    let c = connect(path)?;
    let n = c.execute("DELETE FROM tasks WHERE status='done'", [])?;
    Ok(n as i64)
}

pub fn add_event(
    path: &Path,
    task_id: Option<i64>,
    kind: &str,
    message: &str,
) -> rusqlite::Result<()> {
    execute(
        path,
        "INSERT INTO events (task_id, kind, message, created_at) VALUES (?,?,?,?)",
        &[&task_id, &kind, &message, &now()],
    )?;
    Ok(())
}
