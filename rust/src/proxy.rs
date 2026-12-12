//! Прозрачный реверс-прокси на Python-бэкенд.
//!
//! Это основа поэтапной миграции: Rust слушает публичный порт и отдаёт
//! нативные роуты, а всё, что ещё не переписано, уходит в Python один в один
//! (метод, путь, query, тело, статус, заголовки).

use axum::body::Body;
use axum::extract::{Request, State};
use axum::http::{HeaderMap, HeaderName, HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Response};
use serde_json::json;

use crate::state::AppState;

const MAX_BODY: usize = 1 << 30; // 1 GiB — с запасом на видео/PDF

fn is_hop_by_hop(name: &str) -> bool {
    matches!(
        name,
        "connection"
            | "keep-alive"
            | "proxy-authenticate"
            | "proxy-authorization"
            | "te"
            | "trailer"
            | "transfer-encoding"
            | "upgrade"
            | "host"
            | "content-length"
            | "accept-encoding"
    )
}

pub async fn forward(State(st): State<AppState>, req: Request) -> Response {
    let backend = st.backend_url();
    let method = req.method().clone();
    let path_q = req
        .uri()
        .path_and_query()
        .map(|p| p.as_str().to_string())
        .unwrap_or_else(|| "/".to_string());
    let url = format!("{backend}{path_q}");

    let headers = req.headers().clone();
    let body = match axum::body::to_bytes(req.into_body(), MAX_BODY).await {
        Ok(b) => b,
        Err(err) => {
            return (
                StatusCode::BAD_REQUEST,
                axum::Json(json!({"error": format!("body read failed: {err}")})),
            )
                .into_response();
        }
    };

    let method = match reqwest::Method::from_bytes(method.as_str().as_bytes()) {
        Ok(m) => m,
        Err(_) => return (StatusCode::METHOD_NOT_ALLOWED, "bad method").into_response(),
    };

    let mut rb = st.0.http.request(method, &url);
    for (name, value) in headers.iter() {
        let n = name.as_str().to_ascii_lowercase();
        if is_hop_by_hop(&n) {
            continue;
        }
        rb = rb.header(name.as_str(), value.as_bytes());
    }
    if !body.is_empty() {
        rb = rb.body(body);
    }

    let resp = match rb.send().await {
        Ok(r) => r,
        Err(err) => {
            return (
                StatusCode::BAD_GATEWAY,
                axum::Json(json!({
                    "error": "python_backend_unavailable",
                    "detail": err.to_string(),
                    "backend": backend,
                })),
            )
                .into_response();
        }
    };

    let status = resp.status();
    let resp_headers = resp.headers().clone();
    let stream = resp.bytes_stream();

    let mut out = Response::new(Body::from_stream(stream));
    *out.status_mut() = status;
    let out_headers: &mut HeaderMap = out.headers_mut();
    for (name, value) in resp_headers.iter() {
        let n = name.as_str().to_ascii_lowercase();
        if matches!(n.as_str(), "connection" | "keep-alive" | "transfer-encoding" | "content-encoding" | "content-length") {
            continue;
        }
        if let (Ok(hn), Ok(hv)) = (
            HeaderName::from_bytes(name.as_str().as_bytes()),
            HeaderValue::from_bytes(value.as_bytes()),
        ) {
            out_headers.append(hn, hv);
        }
    }
    // Свой локальный UI не кэшируем (как middleware в Python).
    if path_q == "/" || path_q.starts_with("/static/") {
        out_headers.insert(
            header::CACHE_CONTROL,
            HeaderValue::from_static("no-store, no-cache, must-revalidate, max-age=0"),
        );
    }
    out
}
