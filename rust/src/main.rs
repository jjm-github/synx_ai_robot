//! iiRobot gateway — точка входа Rust-фасада.
//!
//! Схема миграции:
//!   браузер/окно -> Rust (axum) -> нативные роуты
//!                              \-> Python-сайдкар (всё, что ещё не перенесено)
//!
//! Флаг `--backend-url` позволяет поднять шлюз поверх уже запущенного Python,
//! `--no-sidecar` — не запускать Python вовсе.

mod agent;
mod ai;
mod api;
mod config;
mod db;
mod media_kind;
mod proxy;
mod sidecar;
mod state;
mod static_files;

use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr};
use std::time::Duration;

use axum::routing::{any, get};
use axum::Router;
use tracing_subscriber::EnvFilter;

use crate::state::AppState;

struct Args {
    port: u16,
    backend_port: u16,
    backend_url: Option<String>,
    no_sidecar: bool,
    parent_pid: Option<u32>,
    open: bool,
}

fn parse_args() -> Args {
    let mut args = Args {
        port: 0,
        backend_port: 0,
        backend_url: None,
        no_sidecar: false,
        parent_pid: None,
        open: false,
    };
    let mut it = std::env::args().skip(1);
    while let Some(flag) = it.next() {
        match flag.as_str() {
            "--port" => {
                args.port = it.next().and_then(|v| v.parse().ok()).unwrap_or(0);
            }
            "--backend-port" => {
                args.backend_port = it.next().and_then(|v| v.parse().ok()).unwrap_or(0);
            }
            "--backend-url" => {
                args.backend_url = it.next();
            }
            "--no-sidecar" => args.no_sidecar = true,
            "--parent-pid" => {
                args.parent_pid = it.next().and_then(|v| v.parse().ok());
            }
            "--open" => args.open = true,
            "-h" | "--help" => {
                println!(
                    "iirobot-gateway [--port N] [--backend-port N] [--backend-url URL] \
                     [--no-sidecar] [--parent-pid PID] [--open]"
                );
                std::process::exit(0);
            }
            other => eprintln!("unknown argument: {other}"),
        }
    }
    args
}

fn open_browser(url: &str) {
    let _ = if cfg!(target_os = "windows") {
        std::process::Command::new("cmd")
            .args(["/C", "start", "", url])
            .spawn()
    } else if cfg!(target_os = "macos") {
        std::process::Command::new("open").arg(url).spawn()
    } else {
        std::process::Command::new("xdg-open").arg(url).spawn()
    };
}

/// Ждём исчезновения родителя (окно pywebview), чтобы не оставлять сироту.
async fn watch_parent(pid: u32) {
    #[cfg(target_os = "linux")]
    {
        let marker = format!("/proc/{pid}");
        loop {
            if !std::path::Path::new(&marker).exists() {
                return;
            }
            tokio::time::sleep(Duration::from_secs(2)).await;
        }
    }
    #[cfg(not(target_os = "linux"))]
    {
        let _ = pid;
        std::future::pending::<()>().await;
    }
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .with_target(false)
        .init();

    let args = parse_args();
    let paths = config::Paths::discover();
    config::ensure_files(&paths)?;
    db::init(&paths.db_path)?;
    tracing::info!(root = %paths.root.display(), db = %paths.db_path.display(), "iiRobot gateway");

    let http = reqwest::Client::builder()
        .pool_idle_timeout(Duration::from_secs(60))
        .connect_timeout(Duration::from_secs(5))
        .build()?;

    // --- Python-бэкенд -----------------------------------------------------
    let (backend_url, child) = if let Some(url) = args.backend_url.clone() {
        (url.trim_end_matches('/').to_string(), None)
    } else if args.no_sidecar {
        ("http://127.0.0.1:8766".to_string(), None)
    } else {
        // Внутренний порт локального движка — отдельный диапазон (8890+),
        // чтобы не пересекаться с движками бот-воркеров (8790–8792).
        let internal_port = sidecar::free_port(if args.backend_port == 0 {
            8890
        } else {
            args.backend_port
        })?;
        let url = format!("http://127.0.0.1:{internal_port}");
        let child = sidecar::spawn(&paths, internal_port)?;
        tracing::info!(port = internal_port, "python sidecar started");
        (url, Some(child))
    };

    let state = AppState::new(paths.clone(), http.clone(), backend_url.clone());
    if let Some(mut child) = child {
        let log = sidecar::log_path(&paths);
        if let Err(err) = sidecar::wait_ready_child(
            &http,
            &backend_url,
            &mut child,
            &log,
            sidecar::backend_timeout(),
        )
        .await
        {
            let _ = child.kill();
            let _ = child.wait();
            anyhow::bail!("{err}");
        }
        state.set_child(child);
    }

    // --- публичный порт ----------------------------------------------------
    let port = if args.port == 0 {
        sidecar::free_port(8765)?
    } else {
        args.port
    };

    let router = Router::new()
        .route("/", get(static_files::index))
        .route("/console", get(static_files::console))
        .route("/static/{*path}", get(static_files::static_file))
        .merge(api::native_routes())
        .fallback(any(proxy::forward))
        .with_state(state.clone());

    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let listener = tokio::net::TcpListener::bind(addr).await?;
    let url = format!("http://127.0.0.1:{port}");

    println!("iiRobot gateway: {url}");
    let _ = std::io::stdout().flush();
    if args.open {
        open_browser(&url);
    }

    let parent = args.parent_pid;
    let shutdown = async move {
        #[cfg(unix)]
        {
            let mut term = tokio::signal::unix::signal(
                tokio::signal::unix::SignalKind::terminate(),
            )
            .expect("install SIGTERM handler");
            tokio::select! {
                _ = tokio::signal::ctrl_c() => {},
                _ = term.recv() => {},
                _ = async {
                    match parent {
                        Some(pid) => watch_parent(pid).await,
                        None => std::future::pending::<()>().await,
                    }
                } => {},
            }
        }
        #[cfg(not(unix))]
        {
            tokio::select! {
                _ = tokio::signal::ctrl_c() => {},
                _ = async {
                    match parent {
                        Some(pid) => watch_parent(pid).await,
                        None => std::future::pending::<()>().await,
                    }
                } => {},
            }
        }
    };

    let result = axum::serve(listener, router)
        .with_graceful_shutdown(shutdown)
        .await;

    state.stop_backend();
    result.map_err(Into::into)
}
