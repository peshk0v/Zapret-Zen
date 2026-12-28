//! HTTP(S) through the system `curl`, which every supported install already
//! needs for diagnostics.
//!
//! The core does not bundle a TLS stack: spawning `curl` keeps the workspace
//! dependency-free and matches `GitHubNetworkClient`'s timeouts/redirects.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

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
        self.run_with(url, output, 20, 180, None)
    }

    fn run_with(
        &self,
        url: &str,
        output: Option<&Path>,
        connect_secs: u64,
        max_secs: u64,
        max_bytes: Option<usize>,
    ) -> Result<String> {
        let mut command = Command::new(&self.curl);
        command.args(curl_args_with(
            url,
            output,
            connect_secs,
            max_secs,
            max_bytes,
        ));
        // On Windows spawning `curl` through `Command::output()` would raise a
        // visible console window next to the app and make it a target of
        // CTRL_CLOSE_EVENT (exit 0xC000013A) if that window is ever closed.
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        let output = command.output()?;
        if !output.status.success() {
            return Err(PlatformError::CommandFailed {
                command: format!("curl {url}"),
                code: output.status.code().unwrap_or(-1),
                stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
            });
        }
        if let Some(limit) = max_bytes {
            if output.stdout.len() > limit {
                return Err(PlatformError::Other(format!(
                    "response from {url} exceeds {limit} bytes"
                )));
            }
        }
        Ok(String::from_utf8_lossy(&output.stdout).into_owned())
    }

    /// Fetch a UTF-8 body (GitHub JSON, small text files).
    pub fn get_text(&self, url: &str) -> Result<String> {
        self.run(url, None)
    }

    /// Fetch a small UTF-8 body with explicit timeouts and a size cap.
    ///
    /// Used by the background mirror-registry refresh: short timeouts keep a
    /// blocked mirror from lingering, and the cap rejects a hostile response
    /// before it is parsed.
    pub fn get_text_limited(
        &self,
        url: &str,
        connect_secs: u64,
        max_secs: u64,
        max_bytes: usize,
    ) -> Result<String> {
        self.run_with(url, None, connect_secs, max_secs, Some(max_bytes))
    }

    /// Fetch and parse JSON.
    pub fn get_json(&self, url: &str) -> Result<Value> {
        let text = self.get_text(url)?;
        serde_json::from_str(text.trim_start_matches('\u{feff}'))
            .map_err(|error| PlatformError::Other(format!("invalid JSON from {url}: {error}")))
    }

    /// Best-effort total size via a HEAD request; `None` when unknown/blocked.
    fn remote_content_length(&self, url: &str) -> Option<u64> {
        let mut command = Command::new(&self.curl);
        command.args([
            "-fsSIL",
            "--connect-timeout",
            "10",
            "--max-time",
            "15",
            "-H",
            "User-Agent: zapret-zen",
            url,
        ]);
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        let output = command.output().ok()?;
        if !output.status.success() {
            return None;
        }
        let text = String::from_utf8_lossy(&output.stdout);
        let mut length = None;
        for line in text.lines() {
            if let Some((name, value)) = line.split_once(':') {
                if name.trim().eq_ignore_ascii_case("content-length") {
                    if let Ok(parsed) = value.trim().parse::<u64>() {
                        length = Some(parsed);
                    }
                }
            }
        }
        length
    }

    /// Download a file, reporting received bytes and optional total size.
    /// The callback returns `false` to cancel the transfer.
    pub fn download_with_progress(
        &self,
        url: &str,
        destination: &Path,
        progress: &mut dyn FnMut(u64, Option<u64>) -> bool,
    ) -> Result<()> {
        if let Some(parent) = destination.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let total = self.remote_content_length(url);
        if !progress(0, total) {
            return Err(PlatformError::Other("download cancelled".to_string()));
        }
        let mut command = Command::new(&self.curl);
        // AppImages are larger than metadata: keep connect bounded but allow a
        // slow download to finish while the UI can cancel it at any time.
        command.args(curl_args_with(url, Some(destination), 20, 900, None));
        command.stdout(Stdio::null());
        command.stderr(Stdio::piped());
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        let mut child = command.spawn()?;
        loop {
            if let Some(status) = child.try_wait()? {
                let mut stderr = String::new();
                if let Some(mut pipe) = child.stderr.take() {
                    use std::io::Read;
                    let _ = pipe.read_to_string(&mut stderr);
                }
                if !status.success() {
                    return Err(PlatformError::CommandFailed {
                        command: format!("curl {url}"),
                        code: status.code().unwrap_or(-1),
                        stderr,
                    });
                }
                let received = std::fs::metadata(destination)
                    .map(|meta| meta.len())
                    .unwrap_or(0);
                let _ = progress(received, total);
                return Ok(());
            }
            let received = std::fs::metadata(destination)
                .map(|meta| meta.len())
                .unwrap_or(0);
            if !progress(received, total) {
                let _ = child.kill();
                let _ = child.wait();
                let _ = std::fs::remove_file(destination);
                return Err(PlatformError::Other("download cancelled".to_string()));
            }
            std::thread::sleep(std::time::Duration::from_millis(120));
        }
    }

    /// Download a file to `destination` (atomic replace is the caller's job).
    pub fn download(&self, url: &str, destination: &Path) -> Result<()> {
        self.download_with_progress(url, destination, &mut |_, _| true)
    }
}

/// Arguments passed to `curl`: fail on HTTP errors, follow redirects, bound the
/// request and send the GitHub JSON accept header.
pub fn curl_args(url: &str, output: Option<&Path>) -> Vec<String> {
    curl_args_with(url, output, 20, 180, None)
}

/// [`curl_args`] with configurable timeouts and an optional body size cap.
pub fn curl_args_with(
    url: &str,
    output: Option<&Path>,
    connect_secs: u64,
    max_secs: u64,
    max_bytes: Option<usize>,
) -> Vec<String> {
    let mut args = vec![
        "-fsSL".to_string(),
        "--connect-timeout".to_string(),
        connect_secs.to_string(),
        "--max-time".to_string(),
        max_secs.to_string(),
        "--retry".to_string(),
        "2".to_string(),
        "--retry-delay".to_string(),
        "1".to_string(),
        "-H".to_string(),
        "Accept: application/vnd.github+json".to_string(),
        "-H".to_string(),
        "User-Agent: zapret-zen".to_string(),
    ];
    if let Some(limit) = max_bytes {
        args.push("--max-filesize".to_string());
        args.push(limit.to_string());
    }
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
    fn limited_requests_carry_timeouts_and_a_size_cap() {
        let args = curl_args_with(
            "https://x.example/update_mirrors.json",
            None,
            5,
            9,
            Some(1024),
        );
        let limit = args.iter().position(|arg| arg == "--max-filesize").unwrap();
        assert_eq!(args[limit + 1], "1024");
        let connect = args
            .iter()
            .position(|arg| arg == "--connect-timeout")
            .unwrap();
        assert_eq!(args[connect + 1], "5");
        let total = args.iter().position(|arg| arg == "--max-time").unwrap();
        assert_eq!(args[total + 1], "9");
        assert_eq!(
            args.last().unwrap(),
            "https://x.example/update_mirrors.json"
        );
    }

    #[test]
    fn downloads_add_an_output_argument() {
        let args = curl_args("https://x.example/a.zip", Some(Path::new("/tmp/a.zip")));
        let index = args.iter().position(|arg| arg == "-o").unwrap();
        assert_eq!(args[index + 1], "/tmp/a.zip");
        assert_eq!(args.last().unwrap(), "https://x.example/a.zip");
    }
}
