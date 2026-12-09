//! HTTP(S) through the system `curl`, which every supported install already
//! needs for diagnostics.
//!
//! The core does not bundle a TLS stack: spawning `curl` keeps the workspace
//! dependency-free and matches `GitHubNetworkClient`'s timeouts/redirects.

use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::Value;

use crate::probe::find_program;
use crate::{PlatformError, Result};

/// `curl` invocation shared by JSON requests and file downloads.
#[derive(Debug, Clone)]
pub struct HttpClient {
    curl: PathBuf,
}

impl HttpClient {
    /// Locate `curl` on `PATH`.
    pub fn system() -> Result<Self> {
        find_program("curl")
            .map(|curl| Self { curl })
            .ok_or_else(|| PlatformError::NotFound("curl".to_string()))
    }

    /// Use a pinned `curl` (tests or a bundled copy).
    pub fn with_curl(curl: impl Into<PathBuf>) -> Self {
        Self { curl: curl.into() }
    }

    pub fn curl(&self) -> &Path {
        &self.curl
    }

    fn run(&self, url: &str, output: Option<&Path>) -> Result<String> {
        let mut command = Command::new(&self.curl);
        command.args(curl_args(url, output));
        let output = command.output()?;
        if !output.status.success() {
            return Err(PlatformError::CommandFailed {
                command: format!("curl {url}"),
                code: output.status.code().unwrap_or(-1),
                stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
            });
        }
        Ok(String::from_utf8_lossy(&output.stdout).into_owned())
    }

    /// Fetch a UTF-8 body (GitHub JSON, small text files).
    pub fn get_text(&self, url: &str) -> Result<String> {
        self.run(url, None)
    }

    /// Fetch and parse JSON.
    pub fn get_json(&self, url: &str) -> Result<Value> {
        let text = self.get_text(url)?;
        serde_json::from_str(text.trim_start_matches('\u{feff}'))
            .map_err(|error| PlatformError::Other(format!("invalid JSON from {url}: {error}")))
    }

    /// Download a file to `destination` (atomic replace is the caller's job).
    pub fn download(&self, url: &str, destination: &Path) -> Result<()> {
        if let Some(parent) = destination.parent() {
            std::fs::create_dir_all(parent)?;
        }
        self.run(url, Some(destination))?;
        Ok(())
    }
}

/// Arguments passed to `curl`: fail on HTTP errors, follow redirects, bound the
/// request and send the GitHub JSON accept header.
pub fn curl_args(url: &str, output: Option<&Path>) -> Vec<String> {
    let mut args = vec![
        "-fsSL".to_string(),
        "--connect-timeout".to_string(),
        "20".to_string(),
        "--max-time".to_string(),
        "180".to_string(),
        "--retry".to_string(),
        "2".to_string(),
        "--retry-delay".to_string(),
        "1".to_string(),
        "-H".to_string(),
        "Accept: application/vnd.github+json".to_string(),
        "-H".to_string(),
        "User-Agent: zapret-zen".to_string(),
    ];
    if let Some(output) = output {
        args.push("-o".to_string());
        args.push(output.to_string_lossy().into_owned());
    }
    args.push(url.to_string());
    args
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn urls_are_quoted_into_single_arguments() {
        let args = curl_args("https://api.github.com/x?y=1", None);
        assert_eq!(args.last().unwrap(), "https://api.github.com/x?y=1");
        assert!(args.contains(&"-fsSL".to_string()));
        assert!(!args.contains(&"-o".to_string()));
    }

    #[test]
    fn downloads_add_an_output_argument() {
        let args = curl_args("https://x.example/a.zip", Some(Path::new("/tmp/a.zip")));
        let index = args.iter().position(|arg| arg == "-o").unwrap();
        assert_eq!(args[index + 1], "/tmp/a.zip");
        assert_eq!(args.last().unwrap(), "https://x.example/a.zip");
    }
}
