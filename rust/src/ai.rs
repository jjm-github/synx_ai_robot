//! Клиент LLM (порт `ai.py::AIClient`). Тот же протокол OpenAI
//! `/chat/completions`, тот же payload и те же поля usage.

use std::time::Duration;

use crate::config::{self, Paths};

#[derive(Debug, Clone, Default, Copy)]
pub struct Usage {
    pub input: i64,
    pub output: i64,
}

impl Usage {
    pub fn add(&mut self, other: Usage) {
        self.input += other.input;
        self.output += other.output;
    }
}

#[derive(Clone)]
pub struct AiClient {
    http: reqwest::Client,
    pub base_url: String,
    pub api_key: String,
    pub model: String,
    pub temperature: f64,
    pub max_tokens: i64,
    pub timeout: Duration,
    #[allow(dead_code)]
    pub system_prompt: String,
}

impl AiClient {
    pub fn from_config(paths: &Paths, http: reqwest::Client) -> Self {
        let cfg = config::load_config(paths);
        let ai = cfg.get("ai").cloned().unwrap_or_default();
        let text = |key: &str, default: &str| {
            ai.get(key)
                .and_then(|v| v.as_str())
                .unwrap_or(default)
                .to_string()
        };
        Self {
            http,
            base_url: text("base_url", "").trim_end_matches('/').to_string(),
            api_key: text("api_key", ""),
            model: text("model", ""),
            temperature: ai.get("temperature").and_then(|v| v.as_f64()).unwrap_or(0.2),
            max_tokens: ai.get("max_tokens").and_then(|v| v.as_i64()).unwrap_or(4000),
            timeout: Duration::from_secs(
                ai.get("timeout").and_then(|v| v.as_u64()).unwrap_or(180),
            ),
            system_prompt: text("system_prompt", ""),
        }
    }

    pub fn ready(&self) -> bool {
        !self.api_key.is_empty() && !self.base_url.is_empty() && !self.model.is_empty()
    }

    /// Один вызов модели. `tools` — JSON-массив схем инструментов.
    pub async fn chat_message(
        &self,
        messages: &serde_json::Value,
        tools: Option<&serde_json::Value>,
        max_tokens: Option<i64>,
        extra: Option<&serde_json::Map<String, serde_json::Value>>,
    ) -> anyhow::Result<(serde_json::Value, Usage)> {
        if !self.ready() {
            anyhow::bail!("AI provider is not configured: set base_url, api_key and model");
        }
        let url = format!("{}/chat/completions", self.base_url);
        let mut payload = serde_json::json!({
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": max_tokens.unwrap_or(self.max_tokens),
        });
        if let Some(tools) = tools {
            payload["tools"] = tools.clone();
            payload["tool_choice"] = serde_json::json!("auto");
        }
        if let Some(extra) = extra {
            if let Some(obj) = payload.as_object_mut() {
                for (k, v) in extra {
                    obj.insert(k.clone(), v.clone());
                }
            }
        }

        let resp = self
            .http
            .post(&url)
            .bearer_auth(&self.api_key)
            .header(reqwest::header::CONTENT_TYPE, "application/json")
            .timeout(self.timeout)
            .json(&payload)
            .send()
            .await?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        if !status.is_success() {
            let head: String = body.chars().take(1500).collect();
            anyhow::bail!("AI HTTP {status}: {head}");
        }
        let data: serde_json::Value = serde_json::from_str(&body)
            .map_err(|e| anyhow::anyhow!("AI invalid JSON: {e}: {}", head(&body, 1200)))?;
        let msg = data
            .get("choices")
            .and_then(|c| c.get(0))
            .and_then(|c| c.get("message"))
            .cloned()
            .ok_or_else(|| {
                anyhow::anyhow!("unexpected AI response: {}", head(&body, 1200))
            })?;
        let usage = data.get("usage").cloned().unwrap_or_default();
        Ok((
            msg,
            Usage {
                input: usage.get("prompt_tokens").and_then(|v| v.as_i64()).unwrap_or(0),
                output: usage
                    .get("completion_tokens")
                    .and_then(|v| v.as_i64())
                    .unwrap_or(0),
            },
        ))
    }

    /// Простой текстовый вызов без инструментов.
    pub async fn chat(&self, messages: &serde_json::Value) -> anyhow::Result<(String, Usage)> {
        let (msg, usage) = self.chat_message(messages, None, None, None).await?;
        let content = msg
            .get("content")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        Ok((content, usage))
    }

    /// `POST /api/ai/test` — проверка провайдера.
    pub async fn test(&self) -> anyhow::Result<serde_json::Value> {
        let messages = serde_json::json!([
            {"role": "system", "content": "Reply with exactly: OK"},
            {"role": "user", "content": "test"},
        ]);
        let (text, usage) = self.chat(&messages).await?;
        let reply: String = text.chars().take(200).collect();
        Ok(serde_json::json!({
            "ok": true,
            "reply": reply,
            "usage": {"input": usage.input, "output": usage.output},
            "model": self.model,
        }))
    }
}

fn head(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// Достаёт JSON из ответа модели: снимает ```json-обёртку и берёт внешние скобки.
/// Порт `ai._extract_json`.
#[allow(dead_code)]
pub fn extract_json(text: &str) -> anyhow::Result<serde_json::Value> {
    let trimmed = text.trim();
    let stripped = trimmed
        .strip_prefix("```json")
        .or_else(|| trimmed.strip_prefix("```JSON"))
        .or_else(|| trimmed.strip_prefix("```"))
        .unwrap_or(trimmed)
        .trim();
    let stripped = stripped.strip_suffix("```").unwrap_or(stripped).trim();
    if let Ok(v) = serde_json::from_str::<serde_json::Value>(stripped) {
        return Ok(v);
    }
    let start = stripped.find('{');
    let end = stripped.rfind('}');
    if let (Some(s), Some(e)) = (start, end) {
        if e > s {
            if let Ok(v) = serde_json::from_str::<serde_json::Value>(&stripped[s..=e]) {
                return Ok(v);
            }
        }
    }
    anyhow::bail!("AI did not return JSON: {}", head(trimmed, 500))
}
