//! Конфигурация приложения: те же файлы и те же умолчания, что в Python-версии
//! (`config.py`). Пока модуль переносится, оба процесса читают/пишут одни и те
//! же `config.json`, `bots.json`, `prompts/system.md`, поэтому формат менять
//! нельзя.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

pub const APP_VERSION: &str = "1.1.0";

#[derive(Clone, Debug)]
pub struct Paths {
    pub root: PathBuf,
    pub data_dir: PathBuf,
    pub config_path: PathBuf,
    pub bots_path: PathBuf,
    pub prompt_path: PathBuf,
    pub workflows_dir: PathBuf,
    pub db_path: PathBuf,
}

fn env_path(key: &str) -> Option<PathBuf> {
    env::var_os(key)
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
}

fn expand_home(p: PathBuf) -> PathBuf {
    if let Ok(stripped) = p.strip_prefix("~") {
        if let Some(home) = env::var_os("HOME").or_else(|| env::var_os("USERPROFILE")) {
            return PathBuf::from(home).join(stripped);
        }
    }
    p
}

/// Ищем корень репозитория: каталог, где лежат `config.py` и `static/`.
/// Порядок: IIROBOT_ROOT, каталог exe и его предки, текущий каталог и его предки.
fn find_root() -> PathBuf {
    if let Some(p) = env_path("IIROBOT_ROOT") {
        return p;
    }
    let mut starts: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = env::current_exe() {
        if let Some(dir) = exe.parent() {
            starts.push(dir.to_path_buf());
        }
    }
    if let Ok(cwd) = env::current_dir() {
        starts.push(cwd);
    }
    for start in starts {
        for dir in start.ancestors() {
            if dir.join("config.py").is_file() && dir.join("static").is_dir() {
                return dir.to_path_buf();
            }
        }
    }
    env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

impl Paths {
    pub fn discover() -> Self {
        let root = find_root();
        let data_dir = expand_home(
            env_path("IIROBOT_DATA_DIR").unwrap_or_else(|| root.join("data")),
        );
        let config_path = expand_home(
            env_path("IIROBOT_CONFIG").unwrap_or_else(|| root.join("config.json")),
        );
        let bots_path =
            expand_home(env_path("IIROBOT_BOTS").unwrap_or_else(|| root.join("bots.json")));
        let prompt_path = expand_home(
            env_path("IIROBOT_PROMPT").unwrap_or_else(|| root.join("prompts").join("system.md")),
        );
        let workflows_dir = expand_home(
            env_path("IIROBOT_WORKFLOWS").unwrap_or_else(|| root.join("workflows")),
        );
        let db_path = data_dir.join("robot.sqlite3");
        Self {
            root,
            data_dir,
            config_path,
            bots_path,
            prompt_path,
            workflows_dir,
            db_path,
        }
    }

    pub fn static_dir(&self) -> PathBuf {
        self.root.join("static")
    }
}

pub fn default_config() -> Value {
    let is_windows = cfg!(windows);
    let projects_root = if is_windows { "C:/Projects" } else { "/mnt/projects" };
    let home = env::var("HOME")
        .or_else(|_| env::var("USERPROFILE"))
        .unwrap_or_default();
    let comfy_root = if is_windows {
        PathBuf::from(&home).join("ComfyUI")
    } else {
        PathBuf::from(&home).join("opt/ComfyUI")
    };
    let comfy_python = if is_windows {
        ".venv/Scripts/python.exe"
    } else {
        ".venv/bin/python"
    };
    let data_dir = env_path("IIROBOT_DATA_DIR")
        .unwrap_or_else(|| find_root().join("data"));
    let plans_dir = data_dir.join("plans");
    let work_root = data_dir.join("work");

    json!({
        "ai": {
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4.1-mini",
            "temperature": 0.2,
            "max_tokens": 4000,
            "timeout": 180,
            "max_tool_steps": 100,
        },
        "synx": {
            "base_url": "https://synks.ru",
            "login": "p.robot",
            "password": "",
            "token": "",
            "projects": ["colossus", "liberia"],
            "scan_workers": 12,
            "include_task_comments": true,
            "auto_scan": false,
            "auto_analyze": false,
            "auto_analyze_limit": 100,
            "scan_interval_sec": 300,
            "event_interval_sec": 30,
            "event_limit": 200,
        },
        "comfy": {
            "root": comfy_root.to_string_lossy(),
            "base_url": "http://127.0.0.1:8199",
            "input_dir": "~/opt/ComfyUI/input",
            "output_dir": "~/opt/ComfyUI/output",
            "workflow_path": "",
            "timeout_sec": 1800,
            "auto_start": true,
            "start_timeout_sec": 120,
            "launch_python": comfy_python,
            "launch_args": ["main.py", "--listen", "{host}", "--port", "{port}"],
            "log_path": "data/logs/comfyui.log",
            "models": {
                "unet_flux3": "flux3-image-klein-int8-convrot.safetensors",
                "clip_flux3": "qwen3vl_4b_int8_convrot.safetensors",
                "vae_flux3": "flux2-vae.safetensors",
                "unet_wan22": "Wan2_2-TI2V-5B_fp8_e4m3fn_scaled_KJ.safetensors",
                "clip_wan": "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
                "vae_wan": "wan2.2_vae.safetensors",
            },
        },
        "filesystem": { "roots": [projects_root] },
        "paths": {
            "projects_root": projects_root,
            "layouts": {
                "colossus": "shots/{sequence}/{shot}",
                "liberia": "assets/{shot}",
            },
            "default_layout": "assets/{shot}",
            "plans_dir": plans_dir.to_string_lossy(),
            "obsidian_vault": "",
        },
        "pipeline": {
            "auto_publish": false,
            "poll_seconds": 5,
            "work_root": work_root.to_string_lossy(),
            "max_tasks": 0,
        },
        "voice": {
            "enabled": true,
            "llm_correct": true,
            "correct": {
                "provider": "ollama",
                "base_url": "http://127.0.0.1:11434",
                "model": "qwen2.5:7b-instruct-q4_K_M",
                "keep_alive": "5m",
                "timeout": 30,
                "temperature": 0,
                "num_predict": 1024,
            },
            "audio_device": "",
            "sample_rate": 16000,
            "models_dir": "data/voice/models",
        },
        "presence": { "enabled": true, "interval_sec": 25, "source": "desktop" },
        "ui": { "window_width": 1500, "window_height": 960 },
        "bot_memory": {
            "enabled": true,
            "keep_recent": 16,
            "summarize_after": 20,
            "max_chars": 4000,
        },
    })
}

pub fn default_bots() -> Value {
    json!([
        {"login": "a.smirnov", "password": "", "role": "artist", "enabled": true, "user_id": "f8cca8d7dad633f3"},
        {"login": "e.matveev", "password": "", "role": "artist", "enabled": true, "user_id": "3ac60808d106f1fc"},
        {"login": "j.klimova", "password": "", "role": "artist", "enabled": true, "user_id": "5ecfc9a099490b19"},
        {"login": "m.karpov", "password": "", "role": "artist", "enabled": true, "user_id": "644d321747632cb8"},
        {"login": "s.smirnov", "password": "", "role": "coordinator", "enabled": true, "user_id": "91cfde78c826bce4"},
    ])
}

pub const DEFAULT_SYSTEM_PROMPT: &str = "Ты — production-ассистент студии Synx.\n";

/// Рекурсивное слияние: значения из `current` перекрывают умолчания,
/// отсутствующие ключи берутся из `default` (аналог `_merge` в Python).
pub fn merge(default: &Value, current: &Value) -> Value {
    match (default, current) {
        (Value::Object(d), Value::Object(c)) => {
            let mut out: Map<String, Value> = d.clone();
            for (k, v) in c {
                let merged = merge(out.get(k).unwrap_or(&Value::Null), v);
                out.insert(k.clone(), merged);
            }
            Value::Object(out)
        }
        (_, Value::Null) => default.clone(),
        _ => current.clone(),
    }
}

pub fn ensure_files(p: &Paths) -> std::io::Result<()> {
    fs::create_dir_all(&p.root)?;
    fs::create_dir_all(&p.data_dir)?;
    fs::create_dir_all(&p.workflows_dir)?;
    if let Some(parent) = p.prompt_path.parent() {
        fs::create_dir_all(parent)?;
    }
    if !p.config_path.exists() {
        save_config(p, &default_config())?;
    }
    if !p.bots_path.exists() {
        fs::write(
            &p.bots_path,
            serde_json::to_string_pretty(&default_bots()).unwrap_or_else(|_| "[]".into()),
        )?;
    }
    if !p.prompt_path.exists() {
        fs::write(&p.prompt_path, DEFAULT_SYSTEM_PROMPT)?;
    }
    Ok(())
}

pub fn load_system_prompt(p: &Paths) -> String {
    let _ = ensure_files(p);
    fs::read_to_string(&p.prompt_path).unwrap_or_default()
}

pub fn save_system_prompt(p: &Paths, text: &str) -> std::io::Result<()> {
    fs::write(&p.prompt_path, text)
}

pub fn load_config(p: &Paths) -> Value {
    let _ = ensure_files(p);
    let current: Value = fs::read_to_string(&p.config_path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| json!({}));
    let mut cfg = merge(&default_config(), &current);
    if let Some(ai) = cfg.get_mut("ai").and_then(|v| v.as_object_mut()) {
        ai.insert(
            "system_prompt".to_string(),
            Value::String(load_system_prompt(p)),
        );
    }
    cfg
}

/// Сохраняет конфиг ровно в том виде, в каком пришёл (как Python `save_config`),
/// вынося `ai.system_prompt` в отдельный файл.
pub fn save_config(p: &Paths, cfg: &Value) -> std::io::Result<Value> {
    let mut cfg = cfg.clone();
    if let Some(ai) = cfg.get_mut("ai").and_then(|v| v.as_object_mut()) {
        if let Some(prompt) = ai.remove("system_prompt") {
            if let Some(text) = prompt.as_str() {
                save_system_prompt(p, text)?;
            }
        }
    }
    let _ = ensure_files(p);
    let text = serde_json::to_string_pretty(&cfg).unwrap_or_else(|_| "{}".into());
    fs::write(&p.config_path, text)?;
    Ok(load_config(p))
}

pub fn load_bots(p: &Paths) -> Value {
    let _ = ensure_files(p);
    match fs::read_to_string(&p.bots_path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
    {
        Some(v @ Value::Array(_)) => v,
        _ => default_bots(),
    }
}

pub fn save_bots(p: &Paths, bots: &Value) -> std::io::Result<Value> {
    let text = serde_json::to_string_pretty(bots).unwrap_or_else(|_| "[]".into());
    fs::write(&p.bots_path, text)?;
    Ok(load_bots(p))
}

pub fn read_json_file(path: &Path) -> Option<Value> {
    fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
}

pub fn write_json_file(path: &Path, value: &Value) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    fs::write(path, serde_json::to_string(value).unwrap_or_else(|_| "{}".into()))
}
