//! Desktop integration: locating Telegram Desktop and opening URLs.

use std::path::PathBuf;
use std::process::{Command, Stdio};

/// Known Telegram Desktop locations for the current OS.
pub fn telegram_desktop_candidates() -> Vec<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if cfg!(windows) {
        for variable in ["APPDATA", "LOCALAPPDATA"] {
            if let Ok(base) = std::env::var(variable) {
                candidates.push(
                    PathBuf::from(base)
                        .join("Telegram Desktop")
                        .join("Telegram.exe"),
                );
            }
        }
        for variable in ["ProgramFiles", "ProgramFiles(x86)"] {
            if let Ok(base) = std::env::var(variable) {
                candidates.push(
                    PathBuf::from(base)
                        .join("Telegram Desktop")
                        .join("Telegram.exe"),
                );
            }
        }
        if let Ok(base) = std::env::var("LOCALAPPDATA") {
            candidates.push(
                PathBuf::from(&base)
                    .join("Microsoft")
                    .join("WindowsApps")
                    .join("Telegram.exe"),
            );
            candidates.push(
                PathBuf::from(base)
                    .join("Microsoft")
                    .join("WindowsApps")
                    .join("Telegram Desktop.exe"),
            );
        }
        if let Ok(path) = std::env::var("PATH") {
            for directory in path.split(';') {
                for name in ["Telegram.exe", "telegram.exe", "Telegram Desktop.exe"] {
                    let candidate = PathBuf::from(directory).join(name);
                    if candidate.is_file() {
                        candidates.push(candidate);
                    }
                }
            }
        }
    } else {
        if let Ok(path) = std::env::var("PATH") {
            for directory in path.split(':') {
                for name in ["telegram-desktop", "Telegram", "telegram"] {
                    let candidate = PathBuf::from(directory).join(name);
                    if candidate.is_file() {
                        candidates.push(candidate);
                    }
                }
            }
        }
        candidates.extend([
            PathBuf::from("/var/lib/flatpak/exports/bin/org.telegram.desktop"),
            PathBuf::from("/snap/bin/telegram-desktop"),
        ]);
        if let Ok(home) = std::env::var("HOME") {
            candidates.push(
                PathBuf::from(&home).join(".local/share/flatpak/exports/bin/org.telegram.desktop"),
            );
            candidates.push(PathBuf::from(home).join(".local/bin/Telegram"));
        }
    }
    let mut unique = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for candidate in candidates {
        if !candidate.exists() {
            continue;
        }
        let key = candidate.to_string_lossy().to_ascii_lowercase();
        if seen.insert(key) {
            unique.push(candidate);
        }
    }
    unique
}

/// Launch `program` with `url` detached from the app.
pub fn launch_with_url(program: &std::path::Path, url: &str) -> bool {
    Command::new(program)
        .arg(url)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .is_ok()
}

/// Open a URL with the platform handler.
pub fn open_url(url: &str) -> bool {
    #[cfg(target_os = "windows")]
    let mut command = {
        let mut command = Command::new("cmd");
        command.args(["/C", "start", "", url]);
        command
    };
    #[cfg(target_os = "macos")]
    let mut command = {
        let mut command = Command::new("open");
        command.arg(url);
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut command = {
        let mut command = Command::new("xdg-open");
        command.arg(url);
        command
    };
    command
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .is_ok()
}

/// Is a Telegram Desktop window/process running (best effort)?
pub fn looks_like_telegram(image: &str) -> bool {
    let lowered = image.to_ascii_lowercase();
    lowered.contains("telegram")
}
