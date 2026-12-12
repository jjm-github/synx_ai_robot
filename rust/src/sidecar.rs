//! Запуск Python-бэкенда как дочернего процесса («сайдкар»).
//! Пока модуль не перенесён, он живёт здесь и отвечает на внутреннем порту.

use std::fs::OpenOptions;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use crate::config::Paths;

pub fn free_port(start: u16) -> std::io::Result<u16> {
    for port in start..start.saturating_add(200) {
        if TcpListener::bind(("127.0.0.1", port)).is_ok() {
            return Ok(port);
        }
    }
    Err(std::io::Error::new(
        std::io::ErrorKind::AddrInUse,
        "no free localhost port",
    ))
}

fn python_exe(root: &Path) -> PathBuf {
    if let Some(p) = std::env::var_os("IIROBOT_PYTHON") {
        return PathBuf::from(p);
    }
    let venv = if cfg!(windows) {
        root.join(".venv/Scripts/python.exe")
    } else {
        root.join(".venv/bin/python")
    };
    if venv.is_file() {
        return venv;
    }
    PathBuf::from(if cfg!(windows) { "python" } else { "python3" })
}

pub fn log_path(paths: &Paths) -> PathBuf {
    paths.data_dir.join("logs").join("sidecar.log")
}

/// Запускает `main.py --server-only` на внутреннем порту.
/// Весь вывод Python пишется в `data/logs/sidecar.log`, чтобы причина падения
/// была видна, даже когда шлюз запускают без терминала.
pub fn spawn(paths: &Paths, port: u16) -> std::io::Result<Child> {
    let python = python_exe(&paths.root);
    let log = log_path(paths);
    if let Some(parent) = log.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let file = OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(&log)?;
    let err_file = file.try_clone()?;

    // В замороженной сборке (PyInstaller/.app) нет main.py: main.py
    // передаёт IIROBOT_SIDECAR_EXE = этот же бинарник, он умеет
    // --server-only. В обычной установке запускаем .venv/bin/python main.py.
    let frozen_exe = std::env::var_os("IIROBOT_SIDECAR_EXE");
    let mut cmd = if let Some(exe) = frozen_exe {
        let mut c = Command::new(exe);
        c.current_dir(&paths.root)
            .arg("--server-only")
            .arg("--port")
            .arg(port.to_string())
            .arg("--host")
            .arg("127.0.0.1");
        c
    } else {
        let mut c = Command::new(&python);
        c.current_dir(&paths.root)
            .arg("main.py")
            .arg("--server-only")
            .arg("--port")
            .arg(port.to_string())
            .arg("--host")
            .arg("127.0.0.1");
        c
    };
    cmd.env("IIROBOT_NO_GATEWAY", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::from(file))
        .stderr(Stdio::from(err_file));

    let frozen = std::env::var_os("IIROBOT_SIDECAR_EXE").is_some();
    if !frozen && !python.is_file() && python.parent().is_none() {
        // Относительное имя (`python3`) — проверим хотя бы наличие в PATH.
        let found = std::env::var_os("PATH")
            .map(|paths| {
                std::env::split_paths(&paths)
                    .any(|dir| dir.join(&python).is_file())
            })
            .unwrap_or(false);
        if !found {
            return Err(std::io::Error::new(
                std::io::ErrorKind::NotFound,
                format!(
                    "python not found: {} (set IIROBOT_PYTHON or create .venv)",
                    python.display()
                ),
            ));
        }
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // CREATE_NO_WINDOW: не показывать чёрную консоль рядом с окном робота.
        cmd.creation_flags(0x0800_0000);
    }
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::process::CommandExt;
        // Если Rust-шлюз умрёт (в т.ч. от SIGKILL), ядро само прибьёт Python.
        unsafe {
            cmd.pre_exec(|| {
                libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM);
                Ok(())
            });
        }
    }
    cmd.spawn()
}

/// Последние строки лога сайдкара — для сообщения об ошибке.
pub fn log_tail(path: &Path, max_chars: usize) -> String {
    let text = std::fs::read_to_string(path).unwrap_or_default();
    if text.trim().is_empty() {
        return "(sidecar log is empty)".to_string();
    }
    let tail: String = text
        .chars()
        .rev()
        .take(max_chars)
        .collect::<String>()
        .chars()
        .rev()
        .collect();
    tail.trim().to_string()
}

pub fn backend_timeout() -> Duration {
    let secs = std::env::var("IIROBOT_BACKEND_TIMEOUT")
        .ok()
        .and_then(|v| v.parse::<u64>().ok())
        .filter(|v| *v > 0)
        .unwrap_or(90);
    Duration::from_secs(secs)
}

/// Ждём, пока Python поднимет `/api/health`.
///
/// Если процесс уже завершился — сразу возвращаем ошибку с хвостом лога,
/// не тратя таймаут. Если процесс жив, но медленно грузится — ждём до лимита.
pub async fn wait_ready_child(
    client: &reqwest::Client,
    url: &str,
    child: &mut Child,
    log: &Path,
    timeout: Duration,
) -> Result<(), String> {
    let deadline = Instant::now() + timeout;
    let health = format!("{url}/api/health");
    let mut last;
    loop {
        match client.get(&health).send().await {
            Ok(resp) if resp.status().is_success() => return Ok(()),
            Ok(resp) => last = format!("status {}", resp.status()),
            Err(e) => last = e.to_string(),
        }

        match child.try_wait() {
            Ok(Some(status)) => {
                return Err(format!(
                    "python sidecar exited ({status}) before becoming ready\n\
                     --- {} ---\n{}",
                    log.display(),
                    log_tail(log, 6000)
                ));
            }
            Ok(None) => {}
            Err(e) => return Err(format!("cannot poll python sidecar: {e}")),
        }

        if Instant::now() >= deadline {
            return Err(format!(
                "python backend did not answer in {}s (last: {last}). \
                 It is still running; increase IIROBOT_BACKEND_TIMEOUT if the \
                 machine is slow.\n--- {} ---\n{}",
                timeout.as_secs(),
                log.display(),
                log_tail(log, 6000)
            ));
        }
        tokio::time::sleep(Duration::from_millis(250)).await;
    }
}
