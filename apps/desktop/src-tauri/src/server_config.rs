//! Where the desktop app finds the Pacteus server (database + backend) and the token it must present.
//!
//! Resolution order: `PACTEUS_API_URL` / `PACTEUS_API_TOKEN` env vars, then `server.json` in the
//! per-user config directory (written by the in-app "Server" dialog), then the local default.

use serde::{Deserialize, Serialize};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

pub const DEFAULT_API_URL: &str = "http://127.0.0.1:18420";

#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct ServerConfig {
    pub api_base: String,
    #[serde(default)]
    pub token: Option<String>,
}

impl ServerConfig {
    pub fn authorization(&self) -> Option<String> {
        self.token
            .as_deref()
            .filter(|t| !t.is_empty())
            .map(|t| format!("Bearer {t}"))
    }

    pub fn url(&self, path: &str) -> String {
        format!("{}{}", self.api_base, path)
    }
}

/// Trims whitespace and trailing slashes; assumes `http://` when no scheme is given. Empty stays empty.
pub fn normalize_base(raw: &str) -> String {
    let trimmed = raw.trim().trim_end_matches('/');
    if trimmed.is_empty() {
        return String::new();
    }
    if trimmed.contains("://") {
        trimmed.to_string()
    } else {
        format!("http://{trimmed}")
    }
}

fn percent_encode(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for b in input.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// `http(s)://host/…` → `ws(s)://host/path[?token=…]`. Browsers/agents cannot set headers on every
/// WebSocket stack, so the server accepts the token as a query parameter for sockets only.
pub fn ws_url(api_base: &str, path: &str, token: Option<&str>) -> String {
    let base = if let Some(rest) = api_base.strip_prefix("https://") {
        format!("wss://{rest}")
    } else if let Some(rest) = api_base.strip_prefix("http://") {
        format!("ws://{rest}")
    } else {
        api_base.to_string()
    };
    match token.filter(|t| !t.is_empty()) {
        Some(t) => format!("{base}{path}?token={}", percent_encode(t)),
        None => format!("{base}{path}"),
    }
}

pub fn config_path(config_root: &Path) -> PathBuf {
    config_root.join("pacteus").join("server.json")
}

pub fn load(path: &Path) -> Option<ServerConfig> {
    let raw = fs::read_to_string(path).ok()?;
    let mut cfg: ServerConfig = serde_json::from_str(&raw).ok()?;
    cfg.api_base = normalize_base(&cfg.api_base);
    Some(cfg)
}

pub fn save(path: &Path, cfg: &ServerConfig) -> io::Result<()> {
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)?;
    }
    let body = serde_json::to_string_pretty(cfg).map_err(io::Error::other)?;
    // Write to a sibling then rename, so a crash never leaves a half-written token file.
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, body)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600))?;
    }
    fs::rename(&tmp, path)
}

pub fn resolve(path: &Path) -> ServerConfig {
    let stored = load(path);
    let env_url = std::env::var("PACTEUS_API_URL")
        .or_else(|_| std::env::var("PERSONAL_OS_API_URL"))
        .ok()
        .map(|v| normalize_base(&v))
        .filter(|v| !v.is_empty());
    let env_token = std::env::var("PACTEUS_API_TOKEN").ok().filter(|v| !v.is_empty());
    let api_base = env_url
        .or_else(|| stored.as_ref().map(|c| c.api_base.clone()).filter(|v| !v.is_empty()))
        .unwrap_or_else(|| DEFAULT_API_URL.to_string());
    let token = env_token.or_else(|| stored.and_then(|c| c.token).filter(|t| !t.is_empty()));
    ServerConfig { api_base, token }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_bases() {
        assert_eq!(normalize_base(" example.com:8000/ "), "http://example.com:8000");
        assert_eq!(normalize_base("https://p.example.com//"), "https://p.example.com");
        assert_eq!(normalize_base("  "), "");
    }

    #[test]
    fn builds_websocket_urls() {
        assert_eq!(ws_url("http://127.0.0.1:18420", "/api/v1/ingest/ws", None), "ws://127.0.0.1:18420/api/v1/ingest/ws");
        assert_eq!(
            ws_url("https://p.example.com", "/api/v1/events/ws", Some("a b&c")),
            "wss://p.example.com/api/v1/events/ws?token=a%20b%26c"
        );
    }

    #[test]
    fn round_trips_through_disk_with_private_permissions() {
        let dir = std::env::temp_dir().join(format!("pacteus-cfg-{}", std::process::id()));
        let path = config_path(&dir);
        let cfg = ServerConfig { api_base: "https://p.example.com".into(), token: Some("secret".into()) };
        save(&path, &cfg).unwrap();
        assert_eq!(load(&path), Some(cfg.clone()));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        }
        assert_eq!(cfg.authorization().as_deref(), Some("Bearer secret"));
        let _ = fs::remove_dir_all(dir);
    }
}
