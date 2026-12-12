#![allow(dead_code)]
//! Цикл tool-calls (порт агентской части `chat.py`).
//!
//! Инструменты пока живут в Python: Rust вызывает их через bridge-эндпоинт.
//! По мере переноса конкретный инструмент можно реализовать нативно и
//! перехватить до bridge — тогда Python для него не нужен.

use std::collections::HashMap;

use serde_json::{json, Value};

use crate::ai::{AiClient, Usage};

pub struct ToolBridge {
    http: reqwest::Client,
    url: String,
}

#[derive(Debug, Clone, Default)]
pub struct BridgeOutcome {
    pub result: Value,
    pub generated: Vec<Value>,
    pub playlist: Option<String>,
}

impl ToolBridge {
    pub fn new(http: reqwest::Client, backend_url: &str) -> Self {
        Self {
            http,
            url: format!("{backend_url}/api/_bridge/tool"),
        }
    }

    pub async fn execute(
        &self,
        name: &str,
        args: &Value,
        images: &Value,
        session_id: &str,
    ) -> anyhow::Result<BridgeOutcome> {
        let resp = self
            .http
            .post(&self.url)
            .header("X-IIRobot-Bridge", "1")
            .json(&json!({
                "name": name,
                "args": args,
                "images": images,
                "session_id": session_id,
            }))
            .send()
            .await?;

        let status = resp.status();
        let body: Value = resp.json().await.unwrap_or_else(|_| json!({}));
        if !status.is_success() {
            let detail = body
                .get("detail")
                .and_then(|v| v.as_str())
                .unwrap_or("tool bridge failed");
            anyhow::bail!("{detail}");
        }

        let generated = body
            .get("generated")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(BridgeOutcome {
            result: body.get("result").cloned().unwrap_or(Value::Null),
            generated,
            playlist: body
                .get("playlist")
                .and_then(|v| v.as_str())
                .map(String::from),
        })
    }
}

pub struct LoopOutcome {
    pub content: String,
    pub messages: Vec<Value>,
    pub generated: Vec<Value>,
    pub playlist: Option<String>,
    pub usage: Usage,
    pub steps: usize,
}

/// Повторяет логику Python-агента: модель -> вызовы инструментов -> ответ.
/// Повторный одинаковый вызов не выполняется, а получает ошибку-подсказку.
#[allow(clippy::too_many_arguments)]
pub async fn run_tool_loop(
    ai: &AiClient,
    bridge: &ToolBridge,
    mut messages: Vec<Value>,
    tools: &Value,
    max_steps: usize,
    session_id: &str,
    images: &Value,
) -> anyhow::Result<LoopOutcome> {
    let mut usage = Usage::default();
    let mut generated: Vec<Value> = Vec::new();
    let mut playlist: Option<String> = None;
    let mut seen: HashMap<String, usize> = HashMap::new();
    let mut content = String::new();
    let mut steps = 0usize;

    for step in 0..max_steps.max(1) {
        steps = step + 1;
        let (msg, u) = ai
            .chat_message(&Value::Array(messages.clone()), Some(tools), None, None)
            .await?;
        usage.add(u);

        let calls = msg
            .get("tool_calls")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        if calls.is_empty() {
            content = msg
                .get("content")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            break;
        }

        messages.push(json!({
            "role": "assistant",
            "content": msg.get("content").cloned().unwrap_or(json!("")),
            "tool_calls": calls,
        }));

        for call in calls {
            let function = call.get("function").cloned().unwrap_or_default();
            let name = function
                .get("name")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let args: Value = function
                .get("arguments")
                .and_then(|v| v.as_str())
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_else(|| json!({}));

            let signature = format!(
                "{}{}",
                name,
                serde_json::to_string(&args).unwrap_or_default()
            );
            let count = seen.entry(signature).or_insert(0);
            *count += 1;
            let repeats = *count;

            let result = if repeats > 1 {
                json!({
                    "error": "duplicate_tool_call",
                    "message": "Этот вызов уже выполнен. Используй предыдущий результат \
                                и не повторяй его; переходи к следующему шагу.",
                })
            } else {
                match bridge.execute(&name, &args, images, session_id).await {
                    Ok(outcome) => {
                        generated.extend(outcome.generated);
                        if outcome.playlist.is_some() {
                            playlist = outcome.playlist;
                        }
                        outcome.result
                    }
                    Err(err) => json!({ "error": err.to_string() }),
                }
            };

            let payload = serde_json::to_string(&result).unwrap_or_default();
            let truncated: String = payload.chars().take(12_000).collect();
            messages.push(json!({
                "role": "tool",
                "tool_call_id": call.get("id").and_then(|v| v.as_str()).unwrap_or(&name),
                "content": truncated,
            }));
        }
    }

    // Если модель упёрлась в лимит шагов, просим резюме по уже собранному.
    if content.is_empty() {
        messages.push(json!({
            "role": "system",
            "content": "Текущий шаг завершён. Сформулируй ответ пользователю по уже \
                        полученным результатам. Не говори, что инструменты отключены: \
                        они доступны. Если работа не закончена, просто перечисли, что \
                        осталось сделать, и продолжи в следующем сообщении.",
        }));
        if let Ok((msg, u)) = ai.chat_message(&Value::Array(messages.clone()), None, None, None).await {
            usage.add(u);
            content = msg
                .get("content")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
        }
    }

    Ok(LoopOutcome {
        content,
        messages,
        generated,
        playlist,
        usage,
        steps,
    })
}
