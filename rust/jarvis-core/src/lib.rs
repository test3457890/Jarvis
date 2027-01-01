//! Jarvis Core Rust Foundation
//!
//! Zero-dependency native Rust library providing fast, deterministic validation for:
//! - Loopback-only local endpoint verification (strictly 127.0.0.1 with explicit port, no credentials)
//! - Workspace path traversal and Windows reserved device name checks
//! - Redacted JSONL audit log verification and summary counters

use std::path::Path;

const WINDOWS_RESERVED: &[&str] = &[
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
];

/// Validate that a URL is strictly a numeric loopback HTTP endpoint (`http://127.0.0.1:<port>`)
/// with no embedded credentials, query string, fragment, or extra path segments.
pub fn validate_loopback_http(url: &str) -> Result<String, &'static str> {
    if url.bytes().any(|b| b < 33) {
        return Err("URL contains control or whitespace characters");
    }
    let rest = url
        .strip_prefix("http://127.0.0.1:")
        .ok_or("Endpoint must use http://127.0.0.1:<port>")?;
    if rest.contains('@') || rest.contains('?') || rest.contains('#') {
        return Err("Credentials, query strings, and fragments are forbidden");
    }
    let port_part = rest.strip_suffix('/').unwrap_or(rest);
    if port_part.contains('/') || port_part.is_empty() {
        return Err("Extra path segments are forbidden");
    }
    let port: u16 = port_part.parse().map_err(|_| "Invalid port number")?;
    if port == 0 {
        return Err("Port 0 is invalid");
    }
    Ok(format!("http://127.0.0.1:{}", port))
}

/// Check whether a relative workspace path is safe against traversal, `.git` access,
/// drive prefixes, and Windows reserved device names.
pub fn validate_relative_workspace_path(rel: &str) -> Result<(), &'static str> {
    if rel.is_empty() || rel.len() > 512 {
        return Err("Path must be between 1 and 512 characters");
    }
    if rel.starts_with('/') || rel.starts_with('\\') || rel.contains(':') {
        return Err("Absolute paths and drive prefixes are forbidden");
    }
    for segment in rel.split(['/', '\\']) {
        if segment.is_empty() || segment == "." || segment == ".." {
            return Err("Path traversal or empty segment detected");
        }
        if segment.eq_ignore_ascii_case(".git") {
            return Err("Access to .git directory is forbidden");
        }
        let stem = segment.split('.').next().unwrap_or("");
        if WINDOWS_RESERVED
            .iter()
            .any(|r| r.eq_ignore_ascii_case(stem))
        {
            return Err("Windows reserved device name is forbidden");
        }
    }
    Ok(())
}

#[derive(Debug, Default, PartialEq, Eq)]
pub struct AuditSummary {
    pub total_lines: usize,
    pub valid_json_objects: usize,
    pub malformed_lines: usize,
    pub blocked_events: usize,
}

/// Inspect a JSONL audit log stream (such as `%APPDATA%\Jarvis\actions.log`) and count
/// valid entries, malformed lines, and defensive block events.
pub fn summarize_audit_log(contents: &str) -> AuditSummary {
    let mut summary = AuditSummary::default();
    for line in contents.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        summary.total_lines += 1;
        if trimmed.starts_with('{') && trimmed.ends_with('}') && trimmed.contains("\"action\"") {
            summary.valid_json_objects += 1;
            if trimmed.contains("blocked") || trimmed.contains("rate_limited") {
                summary.blocked_events += 1;
            }
        } else {
            summary.malformed_lines += 1;
        }
    }
    summary
}

pub fn summarize_audit_file(path: &Path) -> std::io::Result<AuditSummary> {
    let data = std::fs::read_to_string(path)?;
    Ok(summarize_audit_log(&data))
}

/// Detect paths pointing to sensitive credential stores, SSH/GPG/cloud keys, identity vault, or browser profiles.
pub fn is_sensitive_path(path: &str) -> bool {
    let lower = path.replace('\\', "/").to_ascii_lowercase();
    let blocked_tokens = [
        "/.ssh/", "/.gnupg/", "/.aws/", "/.kube/",
        "secrets.bin", "secrets.backup.bin", "owner.db", "encrypted_evidence", "id_rsa", "id_ed25519",
        "/google/chrome/user data", "/microsoft/edge/user data",
        "/.env", ".pem", ".key", ".vault",
        "identity_vault", "vault.records.enc", "sentinel_shield.db", "notifications.db", "incident_state.json",
    ];
    blocked_tokens.iter().any(|tok| lower.contains(tok))
}

/// Detect full US SSN patterns (DDD-DD-DDDD) or common secret prefixes before outbound transmission.
pub fn contains_outbound_ssn_or_secret(text: &str) -> bool {
    let bytes = text.as_bytes();
    // Check DDD-DD-DDDD pattern
    if bytes.len() >= 11 {
        for i in 0..=(bytes.len() - 11) {
            let s = &bytes[i..i + 11];
            let is_ssn = s[0].is_ascii_digit()
                && s[1].is_ascii_digit()
                && s[2].is_ascii_digit()
                && s[3] == b'-'
                && s[4].is_ascii_digit()
                && s[5].is_ascii_digit()
                && s[6] == b'-'
                && s[7].is_ascii_digit()
                && s[8].is_ascii_digit()
                && s[9].is_ascii_digit()
                && s[10].is_ascii_digit();
            if is_ssn {
                let left_ok = i == 0 || !bytes[i - 1].is_ascii_digit();
                let right_ok = i + 11 == bytes.len() || !bytes[i + 11].is_ascii_digit();
                if left_ok && right_ok {
                    return true;
                }
            }
        }
    }
    let prefixes = [
        "-----BEGIN ", "AKIA", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "AIza",
    ];
    prefixes.iter().any(|p| text.contains(p))
}

/// Classify a shell command's defensive risk: "BLOCKED" for privilege elevation or encoded payloads,
/// "T3" for destructive operations, or "T2" for standard reviewable commands.
pub fn classify_command_risk(cmd: &str) -> &'static str {
    let lower = cmd.to_ascii_lowercase();
    for forbidden in ["sudo ", "runas ", "doas ", "pkexec ", " -enc ", " -encodedcommand ", "base64 -d"] {
        if lower.contains(forbidden) || lower.starts_with(forbidden.trim_start()) {
            return "BLOCKED";
        }
    }
    for destructive in ["rm -rf", "del /f", "format ", "shutdown", "remove-item -recurse", "rmdir /s"] {
        if lower.contains(destructive) {
            return "T3";
        }
    }
    "T2"
}

/// Validate a Docker container invocation against Jarvis's hardened sandbox policy:
/// rejects `--privileged`, Docker socket mounts, host networking/PID namespaces,
/// and requires `--read-only`, `--cap-drop=ALL`, and a non-root `--user`.
pub fn validate_container_run_args(args: &[&str]) -> Result<(), &'static str> {
    let mut has_read_only = false;
    let mut has_cap_drop_all = false;
    let mut has_non_root = false;

    for (i, raw) in args.iter().enumerate() {
        let lower = raw.to_ascii_lowercase();
        if lower == "--privileged" || lower.starts_with("--privileged=") {
            return Err("Privileged containers are forbidden");
        }
        if lower.contains("docker.sock") || lower.contains("docker_engine") {
            return Err("Mounting the Docker socket is forbidden");
        }
        if lower == "--network=host" || lower == "--pid=host" {
            return Err("Host network and PID namespaces are forbidden");
        }
        if lower == "--read-only" {
            has_read_only = true;
        }
        if lower == "--cap-drop=all" {
            has_cap_drop_all = true;
        }
        if lower == "--user" {
            if let Some(next) = args.get(i + 1) {
                if !next.starts_with("0:") && *next != "0" && !next.eq_ignore_ascii_case("root") {
                    has_non_root = true;
                }
            }
        }
    }
    if !has_read_only {
        return Err("Container must enforce --read-only root filesystem");
    }
    if !has_cap_drop_all {
        return Err("Container must enforce --cap-drop=ALL");
    }
    if !has_non_root {
        return Err("Container must specify a non-root --user");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_valid_loopback_endpoints() {
        assert_eq!(
            validate_loopback_http("http://127.0.0.1:8081").unwrap(),
            "http://127.0.0.1:8081"
        );
        assert_eq!(
            validate_loopback_http("http://127.0.0.1:11434/").unwrap(),
            "http://127.0.0.1:11434"
        );
    }

    #[test]
    fn rejects_unsafe_endpoints() {
        for bad in [
            "https://127.0.0.1:8081",
            "http://localhost:8081",
            "http://example.com:8081",
            "http://user:pass@127.0.0.1:8081",
            "http://127.0.0.1:8081/v1",
            "http://127.0.0.1:0",
            "http://127.0.0.1:99999",
            "http://127.0.0.1:8081?x=1",
        ] {
            assert!(validate_loopback_http(bad).is_err(), "should reject {}", bad);
        }
    }

    #[test]
    fn validates_workspace_paths() {
        assert!(validate_relative_workspace_path("src/app.py").is_ok());
        assert!(validate_relative_workspace_path("budget/test_budget.py").is_ok());
        for bad in [
            "../secret.txt",
            "a/../../b.py",
            ".git/config",
            "C:\\Windows\\win.ini",
            "folder/CON.txt",
            "NUL",
            "/etc/passwd",
        ] {
            assert!(
                validate_relative_workspace_path(bad).is_err(),
                "should reject {}",
                bad
            );
        }
    }

    #[test]
    fn summarizes_audit_logs() {
        let log = r#"{"time":"2026-11-27 12:00:00","action":"lockdown_blocked","detail":{"skill":"power"}}
{"time":"2026-11-27 12:01:00","action":"code_edit_applied","detail":{"files":["a.py"]}}
corrupted line
{"time":"2026-11-27 12:02:00","action":"network_blocked","detail":{"purpose":"test"}}
"#;
        let s = summarize_audit_log(log);
        assert_eq!(s.total_lines, 4);
        assert_eq!(s.valid_json_objects, 3);
        assert_eq!(s.malformed_lines, 1);
        assert_eq!(s.blocked_events, 2);
    }

    #[test]
    fn detects_sensitive_paths_and_command_risk() {
        assert!(is_sensitive_path("C:\\Users\\alice\\.ssh\\id_rsa"));
        assert!(is_sensitive_path("/home/alice/.aws/credentials"));
        assert!(is_sensitive_path("C:\\Users\\alice\\AppData\\Roaming\\Jarvis\\secrets.bin"));
        assert!(!is_sensitive_path("C:\\Users\\alice\\Documents\\notes.txt"));

        assert_eq!(classify_command_risk("sudo rm -rf /"), "BLOCKED");
        assert_eq!(classify_command_risk("powershell -enc AAAA"), "BLOCKED");
        assert_eq!(classify_command_risk("Remove-Item -Recurse temp"), "T3");
        assert_eq!(classify_command_risk("git status"), "T2");
    }

    #[test]
    fn enforces_hardened_container_policy() {
        let safe = [
            "docker", "run", "--rm", "--read-only", "--user", "65534:65534",
            "--cap-drop=ALL", "--network", "none", "python:3.12-slim", "python", "-V",
        ];
        assert!(validate_container_run_args(&safe).is_ok());

        let priv_bad = ["docker", "run", "--privileged", "--read-only", "--cap-drop=ALL", "--user", "65534:65534"];
        assert!(validate_container_run_args(&priv_bad).is_err());

        let sock_bad = ["docker", "run", "-v", "/var/run/docker.sock:/var/run/docker.sock", "--read-only", "--cap-drop=ALL", "--user", "65534:65534"];
        assert!(validate_container_run_args(&sock_bad).is_err());

        let root_bad = ["docker", "run", "--read-only", "--cap-drop=ALL", "--user", "0:0"];
        assert!(validate_container_run_args(&root_bad).is_err());
    }

    #[test]
    fn protects_sentinel_vault_and_blocks_outbound_ssn() {
        assert!(is_sensitive_path("/home/user/.config/jarvis/identity_vault/vault.records.enc"));
        assert!(is_sensitive_path("/home/user/.config/jarvis/owner_auth/owner.db"));
        assert!(is_sensitive_path("/home/user/.config/jarvis/secrets.backup.bin"));
        assert!(is_sensitive_path("C:\\Users\\owner\\AppData\\Roaming\\Jarvis\\sentinel\\sentinel_shield.db"));
        assert!(contains_outbound_ssn_or_secret("lookup 900-00-0000 online"));
        assert!(contains_outbound_ssn_or_secret("token ghp_abcdefghijklmnopqrstuvwxyz1234"));
        assert!(!contains_outbound_ssn_or_secret("safe public query Alex Rivera"));
    }
}
