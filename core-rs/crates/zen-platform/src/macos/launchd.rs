//! `launchd` service and autostart control for macOS.
//!
//! A user agent lives in `~/Library/LaunchAgents`, a root daemon in
//! `/Library/LaunchDaemons`. Registration uses the modern
//! `launchctl bootstrap/bootout/kickstart` verbs with a `load`/`unload`
//! fallback for older macOS releases. The plist base directory, the launchd
//! domain and the command runner are all injectable so tests assert the
//! generated plist text and command lines without touching the host.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use crate::traits::{PlatformError, Result, ServiceControl};

use super::commands::{CommandOutput, CommandRunner, SystemCommandRunner};

pub const AGENT_LABEL: &str = "zapret-zen";

/// The default launchd domain for a user agent, e.g. `gui/501`.
pub fn default_user_domain() -> String {
    format!("gui/{}", current_uid())
}

pub fn current_uid() -> u32 {
    std::process::Command::new("id")
        .arg("-u")
        .output()
        .map(|output| {
            String::from_utf8_lossy(&output.stdout)
                .trim()
                .parse()
                .unwrap_or(1000)
        })
        .unwrap_or(1000)
}

/// The subdirectory under `~/Library` where user LaunchAgents live.
pub fn agents_dir_for_home(home: &Path) -> PathBuf {
    home.join("Library").join("LaunchAgents")
}

/// The base plist directory for `~/Library/LaunchAgents` (user mode).
pub fn user_agents_dir() -> Option<PathBuf> {
    super::cache::home_dir().map(|home| agents_dir_for_home(&home))
}

/// Render a launchd plist.
///
/// `program` and `args` form `ProgramArguments` (the first argument is the
/// executable). `run_at_load` and `keep_alive` map to the boolean keys of the
/// same names.
pub fn render_plist(
    label: &str,
    program: &Path,
    args: &[String],
    run_at_load: bool,
    keep_alive: bool,
) -> String {
    let mut arguments = vec![format!(
        "<string>{}</string>",
        plist_escape(&program.to_string_lossy())
    )];
    arguments.extend(
        args.iter()
            .map(|arg| format!("<string>{}</string>", plist_escape(arg))),
    );
    format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n\
         <!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \
         \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n\
         <plist version=\"1.0\">\n\
         <dict>\n\
         \t<key>Label</key>\n\t<string>{}</string>\n\
         \t<key>ProgramArguments</key>\n\t<array>\n{}\t</array>\n\
         \t<key>RunAtLoad</key>\n\t<{}/>\n\
         \t<key>KeepAlive</key>\n\t<{}/>\n\
         </dict>\n\
         </plist>\n",
        plist_escape(label),
        arguments
            .iter()
            .map(|line| format!("\t\t{line}\n"))
            .collect::<String>(),
        bool_plist(run_at_load),
        bool_plist(keep_alive),
    )
}

fn bool_plist(value: bool) -> &'static str {
    if value { "true" } else { "false" }
}

/// Escape the characters that are not allowed bare inside an XML `<string>`.
fn plist_escape(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

/// A `launchctl` controller for one domain (user agent or system daemon).
pub struct LaunchdService {
    runner: Arc<dyn CommandRunner>,
    /// Base directory holding the `.plist` files (injectable in tests).
    plists_dir: PathBuf,
    /// launchd domain: `gui/<uid>` for a user agent, `system` for a daemon.
    domain: String,
}

impl LaunchdService {
    /// A user-mode LaunchAgent controller.
    pub fn new_user() -> Self {
        let domain = default_user_domain();
        Self {
            runner: Arc::new(SystemCommandRunner),
            plists_dir: user_agents_dir().unwrap_or_else(|| PathBuf::from("Library/LaunchAgents")),
            domain,
        }
    }

    /// A root-mode LaunchDaemon controller.
    pub fn new_system() -> Self {
        Self {
            runner: Arc::new(SystemCommandRunner),
            plists_dir: PathBuf::from("/Library/LaunchDaemons"),
            domain: "system".to_string(),
        }
    }

    /// Pick the controller matching the current privileges.
    pub fn new() -> Self {
        if super::privileges::is_elevated() {
            Self::new_system()
        } else {
            Self::new_user()
        }
    }

    /// Test/portable constructor with an explicit plist directory and domain.
    pub fn with_base(
        runner: Arc<dyn CommandRunner>,
        plists_dir: impl Into<PathBuf>,
        domain: impl Into<String>,
    ) -> Self {
        Self {
            runner,
            plists_dir: plists_dir.into(),
            domain: domain.into(),
        }
    }

    fn run(&self, program: &str, args: &[&str]) -> Result<CommandOutput> {
        let args: Vec<String> = args.iter().map(|value| value.to_string()).collect();
        self.runner.run(program, &args)
    }

    fn run_ok(&self, args: &[&str]) -> Result<()> {
        let output = self.run("launchctl", args)?;
        if output.success {
            return Ok(());
        }
        Err(PlatformError::Other(format!(
            "launchctl {} failed: {}",
            args.join(" "),
            output.stderr.trim()
        )))
    }

    pub fn plist_path(&self, name: &str) -> PathBuf {
        let file = if name.ends_with(".plist") {
            name.to_string()
        } else {
            format!("{name}.plist")
        };
        self.plists_dir.join(file)
    }

    fn label_of(name: &str) -> String {
        name.strip_suffix(".plist").unwrap_or(name).to_string()
    }

    fn target(&self, name: &str) -> String {
        format!("{}/{}", self.domain, Self::label_of(name))
    }

    /// Register a plist file with `launchctl bootstrap`, `load` as fallback.
    fn bootstrap(&self, plist: &Path) -> Result<()> {
        let plist = plist.to_string_lossy().into_owned();
        let bootstrap_args = ["bootstrap", self.domain.as_str(), plist.as_str()];
        if self.run_ok(&bootstrap_args).is_ok() {
            return Ok(());
        }
        // Legacy fallback: `load` works on every macOS and does not need a
        // domain argument.
        self.run_ok(&["load", plist.as_str()])
    }

    /// Remove a job with `launchctl bootout`, `unload` as fallback.
    fn bootout(&self, name: &str) -> Result<()> {
        let target = self.target(name);
        let bootout_args = ["bootout", self.domain.as_str(), target.as_str()];
        if self.run_ok(&bootout_args).is_ok() {
            return Ok(());
        }
        let plist = self.plist_path(name).to_string_lossy().into_owned();
        self.run_ok(&["unload", plist.as_str()])
    }
}

impl Default for LaunchdService {
    fn default() -> Self {
        Self::new()
    }
}

impl ServiceControl for LaunchdService {
    fn service_exists(&self, name: &str) -> bool {
        self.plist_path(name).is_file()
    }

    fn service_state(&self, name: &str) -> Result<String> {
        let target = self.target(name);
        let output = self.run("launchctl", &["print", target.as_str()])?;
        let text = output.stdout.to_ascii_lowercase();
        Ok(if text.contains("state = running") {
            "RUNNING".to_string()
        } else if output.success && text.contains("state =") {
            "STOPPED".to_string()
        } else {
            String::new()
        })
    }

    fn service_image_path(&self, name: &str) -> Result<Option<String>> {
        let plist = self.plist_path(name);
        if plist.exists() {
            let text = std::fs::read_to_string(&plist)?;
            return Ok(parse_program_arguments(&text));
        }
        // Fall back to querying launchd directly.
        let target = self.target(name);
        let output = self.run("launchctl", &["print", target.as_str()])?;
        Ok(extract_path(&output.stdout))
    }

    fn stop_service(&self, name: &str) -> Result<()> {
        let target = self.target(name);
        // `kill SIGTERM` asks the job to exit gracefully; the `-k` not used so
        // it does not restart a KeepAlive job.
        let args = vec!["kill", "SIGTERM", target.as_str()];
        if self.run_ok(&args).is_ok() {
            return Ok(());
        }
        // Fallback: bootout the job entirely.
        self.bootout(name)
    }

    fn delete_service(&self, name: &str) -> Result<()> {
        let _ = self.bootout(name);
        let path = self.plist_path(name);
        if path.exists() {
            std::fs::remove_file(&path).map_err(PlatformError::Io)?;
        }
        Ok(())
    }

    fn install_service(&self, name: &str, definition: &str) -> Result<()> {
        std::fs::create_dir_all(&self.plists_dir).map_err(PlatformError::Io)?;
        let path = self.plist_path(name);
        std::fs::write(&path, definition).map_err(PlatformError::Io)?;
        self.bootstrap(&path)
    }
}

/// Extract the first `<string>` inside the `ProgramArguments` array.
pub fn parse_program_arguments(plist: &str) -> Option<String> {
    let marker = "<key>ProgramArguments</key>";
    let start = plist.find(marker)? + marker.len();
    let tail = &plist[start..];
    let array = tail.find("<array>")?;
    let after_array = &tail[array..];
    let string_start = after_array.find("<string>")? + "<string>".len();
    let rest = &after_array[string_start..];
    let string_end = rest.find("</string>")?;
    Some(rest[..string_end].to_string())
}

/// Pick the executable path out of `launchctl print` output, if present.
fn extract_path(stdout: &str) -> Option<String> {
    let line = stdout.lines().find(|line| line.contains("path ="))?;
    let value = line.split('=').nth(1)?.trim().trim_matches('"');
    (!value.is_empty()).then(|| value.to_string())
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::Mutex;
    use std::sync::atomic::{AtomicU64, Ordering};

    use super::*;

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    fn temp_dir(tag: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let path =
            std::env::temp_dir().join(format!("zen-launchd-{tag}-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    #[derive(Default)]
    struct FakeRunner {
        calls: Mutex<Vec<Vec<String>>>,
        responses: Mutex<HashMap<String, CommandOutput>>,
    }

    impl FakeRunner {
        fn calls(&self) -> Vec<Vec<String>> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl CommandRunner for FakeRunner {
        fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
            self.calls.lock().unwrap().push(args.to_vec());
            let key = format!("{} {}", program, args.join(" "));
            Ok(self
                .responses
                .lock()
                .unwrap()
                .get(&key)
                .cloned()
                .unwrap_or_else(|| CommandOutput::ok("")))
        }
    }

    #[test]
    fn plist_rendering_covers_the_documented_keys() {
        let plist = render_plist(
            AGENT_LABEL,
            Path::new("/usr/local/bin/zapret-zen-core"),
            &["--service".to_string()],
            true,
            true,
        );
        assert!(plist.starts_with("<?xml version=\"1.0\""));
        assert!(plist.contains("<key>Label</key>"));
        assert!(plist.contains("<string>zapret-zen</string>"));
        assert!(plist.contains("<key>ProgramArguments</key>"));
        assert!(plist.contains("<string>/usr/local/bin/zapret-zen-core</string>"));
        assert!(plist.contains("<string>--service</string>"));
        assert!(plist.contains("<key>RunAtLoad</key>"));
        assert!(plist.contains("<key>KeepAlive</key>"));
        assert!(plist.contains("<true/>"));
    }

    #[test]
    fn plist_escapes_xml_special_characters() {
        let plist = render_plist("a<b", Path::new("/x"), &[], false, false);
        assert!(plist.contains("<string>a&lt;b</string>"));
    }

    #[test]
    fn install_bootstraps_the_plist_and_writes_the_file() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_dir("install");
        let service = LaunchdService::with_base(runner.clone(), &dir, "gui/501");
        service
            .install_service(
                AGENT_LABEL,
                &render_plist(AGENT_LABEL, Path::new("/bin/true"), &[], true, false),
            )
            .unwrap();
        let path = dir.join("zapret-zen.plist");
        assert!(path.is_file());
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ")
                    == format!("bootstrap gui/501 {}", path.to_string_lossy()))
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn install_falls_back_to_load_when_bootstrap_fails() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_dir("load-fallback");
        let service = LaunchdService::with_base(runner.clone(), &dir, "system");
        let plist = render_plist(AGENT_LABEL, Path::new("/bin/true"), &[], true, false);
        let path = dir.join("zapret-zen.plist");
        runner.responses.lock().unwrap().insert(
            format!("launchctl bootstrap system {}", path.to_string_lossy()),
            CommandOutput::failed("bootstrap failed"),
        );
        service.install_service(AGENT_LABEL, &plist).unwrap();
        let calls = runner.calls();
        assert!(
            calls.iter().any(|args| {
                args.first().map(String::as_str) == Some("load") && args.len() == 2
            })
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn delete_bootouts_then_removes_the_file() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_dir("delete");
        let service = LaunchdService::with_base(runner.clone(), &dir, "system");
        let path = dir.join("zapret-zen.plist");
        std::fs::write(&path, "<plist/>\n").unwrap();
        service.delete_service(AGENT_LABEL).unwrap();
        assert!(!path.exists());
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == "bootout system system/zapret-zen")
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn stop_sends_a_graceful_sigterm() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_dir("stop");
        let service = LaunchdService::with_base(runner.clone(), &dir, "gui/501");
        service.stop_service(AGENT_LABEL).unwrap();
        let calls = runner.calls();
        assert!(
            calls
                .iter()
                .any(|args| args.join(" ") == "kill SIGTERM gui/501/zapret-zen")
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn state_is_mapped_to_the_tokens() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_dir("state");
        runner.responses.lock().unwrap().insert(
            "launchctl print gui/501/zapret-zen".to_string(),
            CommandOutput::ok("state = running\npid = 123\n"),
        );
        let service = LaunchdService::with_base(runner.clone(), &dir, "gui/501");
        assert_eq!(service.service_state(AGENT_LABEL).unwrap(), "RUNNING");
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn program_arguments_are_parsed_from_the_plist() {
        let plist = render_plist(
            AGENT_LABEL,
            Path::new("/usr/local/bin/zapret-zen-core"),
            &["--service".to_string()],
            true,
            false,
        );
        assert_eq!(
            parse_program_arguments(&plist).as_deref(),
            Some("/usr/local/bin/zapret-zen-core")
        );
        assert_eq!(parse_program_arguments("<plist/>"), None);
    }

    #[test]
    fn image_path_reads_the_written_plist_when_present() {
        let runner = Arc::new(FakeRunner::default());
        let dir = temp_dir("image");
        let service = LaunchdService::with_base(runner.clone(), &dir, "system");
        let path = dir.join("zapret-zen.plist");
        std::fs::write(
            &path,
            render_plist(AGENT_LABEL, Path::new("/opt/zen/core"), &[], true, false),
        )
        .unwrap();
        assert_eq!(
            service.service_image_path(AGENT_LABEL).unwrap().as_deref(),
            Some("/opt/zen/core")
        );
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn user_agents_dir_is_under_library() {
        let home = PathBuf::from("/Users/alice");
        assert_eq!(
            agents_dir_for_home(&home),
            PathBuf::from("/Users/alice/Library/LaunchAgents")
        );
    }
}
