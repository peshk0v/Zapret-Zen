//! Sidecar entry point.
//!
//! The Python UI spawns this binary and speaks one JSON object per line. Keeping
//! the core in its own process preserves the isolation the current
//! `BackendWorkerClient` provides: the UI can restart or crash without leaving
//! `winws2` orphans, and the core can outlive a single window.

use std::io::{BufRead, BufWriter, Write};
use std::path::PathBuf;

use zen_core::paths::AppPaths;
use zen_supervisor::{ActionRequest, Registry, Supervisor};

fn main() -> std::process::ExitCode {
    let options = match Options::parse(std::env::args().skip(1)) {
        Ok(options) => options,
        Err(message) => {
            eprintln!("{message}");
            eprintln!("{}", Options::usage());
            return std::process::ExitCode::from(2);
        }
    };

    let paths = options.paths();

    if options.service {
        return run_service(paths);
    }

    if options.self_test {
        return match Supervisor::new(paths) {
            Ok(supervisor) => {
                println!(
                    "{{\"ok\":true,\"core\":\"{}\",\"protocol\":{},\"platform\":\"{}\"}}",
                    zen_core::CORE_VERSION,
                    zen_supervisor::PROTOCOL_VERSION,
                    supervisor.platform.name()
                );
                std::process::ExitCode::SUCCESS
            }
            Err(error) => {
                eprintln!("self-test failed: {error}");
                std::process::ExitCode::from(1)
            }
        };
    }

    let mut supervisor = match Supervisor::new(paths) {
        Ok(supervisor) => supervisor,
        Err(error) => {
            eprintln!("failed to initialise the core: {error}");
            return std::process::ExitCode::from(1);
        }
    };
    let registry = Registry::new();

    let stdin = std::io::stdin();
    let stdout = std::io::stdout();
    let mut writer = BufWriter::new(stdout.lock());

    for line in stdin.lock().lines() {
        let Ok(line) = line else {
            break;
        };
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let request: ActionRequest = match serde_json::from_str(trimmed) {
            Ok(request) => request,
            Err(error) => {
                eprintln!("invalid request: {error}");
                continue;
            }
        };

        if request.action == "shutdown" {
            supervisor.stop_all();
            let reply =
                zen_supervisor::ActionReply::ok(request.id, request.action, serde_json::json!({}));
            let _ = writeln!(
                writer,
                "{}",
                serde_json::to_string(&reply).unwrap_or_default()
            );
            let _ = writer.flush();
            break;
        }

        let mut progress = |payload: serde_json::Value| {
            let reply = zen_supervisor::ActionReply::progress(
                request.id.clone(),
                request.action.clone(),
                payload,
            );
            let _ = writeln!(
                writer,
                "{}",
                serde_json::to_string(&reply).unwrap_or_default()
            );
            let _ = writer.flush();
        };
        let reply = registry.dispatch(&mut supervisor, &request, &mut progress);
        let _ = writeln!(
            writer,
            "{}",
            serde_json::to_string(&reply).unwrap_or_default()
        );
        let _ = writer.flush();
    }

    supervisor.stop_all();
    std::process::ExitCode::SUCCESS
}

/// systemd `ExecStart`: start the zapret component and stay resident.
///
/// A signal terminates the process without running `Drop`; the nftables
/// watchdog removes the capture rules and the engine process group in that case.
fn run_service(paths: AppPaths) -> std::process::ExitCode {
    let mut supervisor = match Supervisor::new(paths) {
        Ok(supervisor) => supervisor,
        Err(error) => {
            eprintln!("service: failed to initialise the core: {error}");
            return std::process::ExitCode::from(1);
        }
    };
    if let Err(error) = supervisor.set_zapret_enabled(true) {
        eprintln!("service: cannot enable zapret: {error}");
        return std::process::ExitCode::from(1);
    }
    match supervisor.start(zen_core::components::ZAPRET) {
        Ok(state) if state.is_running() => {
            println!(
                "service: zapret running (pid {})",
                state.pid.unwrap_or_default()
            );
        }
        Ok(state) => {
            eprintln!("service: zapret did not start: {}", state.last_error.trim());
            return std::process::ExitCode::from(1);
        }
        Err(error) => {
            eprintln!("service: zapret did not start: {error}");
            return std::process::ExitCode::from(1);
        }
    }
    loop {
        std::thread::park();
    }
}

struct Options {
    install_root: PathBuf,
    data_root: Option<PathBuf>,
    self_test: bool,
    service: bool,
}

impl Options {
    fn parse(args: impl Iterator<Item = String>) -> Result<Self, String> {
        let mut install_root = default_install_root();
        let mut data_root = None;
        let mut self_test = false;
        let mut service = false;
        let mut args = args.peekable();

        while let Some(arg) = args.next() {
            match arg.as_str() {
                "--install-root" => {
                    install_root = args
                        .next()
                        .map(PathBuf::from)
                        .ok_or("--install-root needs a path")?;
                }
                "--data-root" => {
                    data_root = Some(PathBuf::from(
                        args.next().ok_or("--data-root needs a path")?,
                    ));
                }
                "--portable" => {
                    data_root = Some(install_root.clone());
                }
                "--self-test" => self_test = true,
                "--service" => service = true,
                "--help" | "-h" => return Err("help requested".into()),
                other => return Err(format!("unknown argument: {other}")),
            }
        }

        Ok(Self {
            install_root,
            data_root,
            self_test,
            service,
        })
    }

    fn paths(&self) -> AppPaths {
        match &self.data_root {
            Some(root) => AppPaths::new(self.install_root.clone(), root.clone()),
            None => AppPaths::installed(self.install_root.clone()),
        }
    }

    fn usage() -> &'static str {
        "usage: zapret-zen-core [--install-root <path>] [--data-root <path>] [--portable] [--self-test] [--service]"
    }
}

/// The install root is the directory that contains `core-rs/`, `runtime/`, etc.
fn default_install_root() -> PathBuf {
    if let Some(root) = std::env::var_os("ZEN_INSTALL_ROOT") {
        return PathBuf::from(root);
    }
    std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."))
}
