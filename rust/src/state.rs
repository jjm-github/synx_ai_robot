//! Общее состояние процесса: пути, HTTP-клиент для прокси и дескриптор
//! Python-бэкенда.

use std::sync::{Arc, Mutex};
use std::time::Instant;

use crate::config::Paths;

pub struct Backend {
    pub url: String,
    pub child: Option<std::process::Child>,
}

pub struct Inner {
    pub paths: Paths,
    pub http: reqwest::Client,
    pub backend: Mutex<Backend>,
    pub started: Instant,
}

#[derive(Clone)]
pub struct AppState(pub Arc<Inner>);

impl AppState {
    pub fn new(paths: Paths, http: reqwest::Client, backend_url: String) -> Self {
        Self(Arc::new(Inner {
            paths,
            http,
            backend: Mutex::new(Backend {
                url: backend_url,
                child: None,
            }),
            started: Instant::now(),
        }))
    }

    pub fn backend_url(&self) -> String {
        self.0
            .backend
            .lock()
            .map(|b| b.url.clone())
            .unwrap_or_default()
    }

    pub fn set_child(&self, child: std::process::Child) {
        if let Ok(mut b) = self.0.backend.lock() {
            b.child = Some(child);
        }
    }

    /// Завершает Python-сайдкар (если он наш).
    pub fn stop_backend(&self) {
        if let Ok(mut b) = self.0.backend.lock() {
            if let Some(mut child) = b.child.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}
