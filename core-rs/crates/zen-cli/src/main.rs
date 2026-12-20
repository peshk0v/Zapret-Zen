//! Sidecar entry point.
//!
//! The Python UI spawns this binary and speaks one JSON object per line. Keeping
//! the core in its own process preserves the isolation the current
//! `BackendWorkerClient` provides: the UI can restart or crash without leaving
//! `winws2` orphans, and the core can outlive a single window.

use std::fs::OpenOptions;
use std::io::{BufRead, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::Value;

use zen_api::{ApiEvent, ApiRequest, ApiResponse, OperationRef, RoutingApi};
use zen_core::paths::AppPaths;
use zen_supervisor::api::{EventSink, RoutingService};
use zen_supervisor::{ActionReply, ActionRequest, Registry, Supervisor};

type SharedWriter = Arc<Mutex<BufWriter<std::io::Stdout>>>;

fn write_json_line(writer: &SharedWriter, value: impl serde::Serialize) {
    let Ok(text) = serde_json::to_string(&value) else {
        return;
    };
    let mut guard = writer.lock().unwrap_or_else(|error| error.into_inner());
    let _ = writeln!(guard, "{text}");
    let _ = guard.flush();
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64)
        .unwrap_or(0)
}

fn is_api_request(value: &Value) -> bool {
    value.get("method").is_some() || value.get("api_version").is_some()
}

fn lock_supervisor(supervisor: &Arc<Mutex<Supervisor>>) -> MutexGuard<'_, Supervisor> {
    supervisor.lock().unwrap_or_else(|error| error.into_inner())
}

/// Background scheduler: run the startup check once and then periodic checks
/// according to `routing_settings.schedule`. Left running until the stop flag
/// is set so the main loop never blocks on a pending check.
fn start_scheduler(
    service: Arc<Mutex<RoutingService>>,
    stop: Arc<AtomicBool>,
) -> thread::JoinHandle<()> {
    thread::spawn(move || {
        while !stop.load(Ordering::Relaxed) {
            for _ in 0..10 {
                if stop.load(Ordering::Relaxed) {
                    return;
                }
                thread::sleep(Duration::from_millis(100));
            }
            let mut guard = match service.lock() {
                Ok(guard) => guard,
                Err(error) => error.into_inner(),
            };
            let _ = guard.run_scheduled_checks(now_ms());
        }
    })
}

fn sidecar_log_path(paths: &AppPaths) -> PathBuf {
    paths.logs_dir.join("sidecar.log")
}

fn append_sidecar_log(path: &Path, message: &str) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0);
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(file, "[{stamp}] pid={} {message}", std::process::id());
    }
}

fn install_panic_hook(log_path: PathBuf) {
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        append_sidecar_log(&log_path, &format!("PANIC: {info}"));
        default_hook(info);
    }));
}

fn main() -> std::process::ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|arg| arg == "apply-update") {
        return run_apply_update(&args[1..]);
    }

    let options = match Options::parse(args.iter().cloned()) {
        Ok(options) => options,
        Err(message) => {
            eprintln!("{message}");
            eprintln!("{}", Options::usage());
            return std::process::ExitCode::from(2);
        }
    };

    let paths = options.paths();
    let log_path = sidecar_log_path(&paths);
    install_panic_hook(log_path.clone());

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

    let mirror_paths = paths.clone();
    let supervisor = match Supervisor::new(paths.clone()) {
        Ok(supervisor) => supervisor,
        Err(error) => {
            append_sidecar_log(&log_path, &format!("init failed: {error}"));
            eprintln!("failed to initialise the core: {error}");
            return std::process::ExitCode::from(1);
        }
    };
    append_sidecar_log(
        &log_path,
        &format!(
            "start platform={} install_root={} data_root={} args={args:?}",
            supervisor.platform.name(),
            paths.install_root.display(),
            paths.data_dir.parent().unwrap_or(&paths.data_dir).display(),
        ),
    );
    // Refresh the dynamic mirror registry in the background so startup and the
    // request loop are never blocked by a slow or blocked mirror host.
    std::thread::spawn(move || {
        let _ = zen_supervisor::app_update::refresh_update_mirrors(&mirror_paths);
    });

    let supervisor = Arc::new(Mutex::new(supervisor));
    let writer: SharedWriter = Arc::new(Mutex::new(BufWriter::new(std::io::stdout())));

    let event_writer = Arc::clone(&writer);
    let event_sink: EventSink = Arc::new(move |event: ApiEvent| {
        write_json_line(&event_writer, event);
    });
    let service = Arc::new(Mutex::new(RoutingService::new(
        Arc::clone(&supervisor),
        Some(event_sink),
    )));

    let stop = Arc::new(AtomicBool::new(false));
    let scheduler = start_scheduler(Arc::clone(&service), Arc::clone(&stop));

    let registry = Registry::new();
    let stdin = std::io::stdin();
    let lines = stdin.lock().lines();

    for line in lines {
        let Ok(line) = line else {
            append_sidecar_log(&log_path, "stdin read error");
            break;
        };
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let raw: Value = match serde_json::from_str(trimmed) {
            Ok(value) => value,
            Err(error) => {
                eprintln!("invalid request: {error}");
                append_sidecar_log(&log_path, &format!("invalid request: {error}"));
                continue;
            }
        };
        append_sidecar_log(
            &log_path,
            &format!("request id={} action={}", raw["id"], raw["method"]),
        );

        if is_api_request(&raw) {
            let request: ApiRequest = match serde_json::from_value(raw.clone()) {
                Ok(request) => request,
                Err(error) => {
                    let id = raw["id"].as_str().unwrap_or("").to_string();
                    let method = raw["method"].as_str().unwrap_or("").to_string();
                    write_json_line(
                        &writer,
                        ApiResponse::failed(
                            id,
                            method,
                            zen_api::ApiError::invalid_params(error.to_string()),
                        ),
                    );
                    continue;
                }
            };
            let response = {
                let mut guard = service.lock().unwrap_or_else(|error| error.into_inner());
                guard.handle_request(request)
            };
            write_json_line(&writer, response);
            continue;
        }

        let request: ActionRequest = match serde_json::from_value(raw) {
            Ok(request) => request,
            Err(error) => {
                eprintln!("invalid request: {error}");
                append_sidecar_log(&log_path, &format!("invalid request: {error}"));
                continue;
            }
        };
        append_sidecar_log(
            &log_path,
            &format!("request id={} action={}", request.id, request.action),
        );

        if request.action == "shutdown" {
            append_sidecar_log(&log_path, "shutdown requested");
            stop.store(true, Ordering::Relaxed);
            cancel_active_operations(&service);
            supervisor
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .stop_all();
            let reply =
                zen_supervisor::ActionReply::ok(request.id, request.action, serde_json::json!({}));
            write_json_line(&writer, reply);
            break;
        }

        if !matches!(
            request.action.as_str(),
            "ping" | "core_version" | "list_actions"
        ) {
            cancel_background_operations(&service);
        }
        let progress_writer = Arc::clone(&writer);
        let mut progress = |payload: serde_json::Value| {
            let reply = ActionReply::progress(request.id.clone(), request.action.clone(), payload);
            write_json_line(&progress_writer, reply);
        };
        let reply = {
            let mut guard = lock_supervisor(&supervisor);
            registry.dispatch(&mut guard, &request, &mut progress)
        };
        write_json_line(&writer, &reply);
        append_sidecar_log(
            &log_path,
            &format!(
                "reply id={} action={} ok={}{}",
                reply.id,
                reply.action,
                reply.ok,
                reply
                    .error
                    .as_deref()
                    .map(|error| format!(" error={error}"))
                    .unwrap_or_default()
            ),
        );
    }

    stop.store(true, Ordering::Relaxed);
    let _ = scheduler.join();
    append_sidecar_log(&log_path, "input closed, stopping components");
    supervisor
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .stop_all();
    append_sidecar_log(&log_path, "exit");
    std::process::ExitCode::SUCCESS
}

fn cancel_active_operations(service: &Arc<Mutex<RoutingService>>) {
    let guard = service.lock().unwrap_or_else(|error| error.into_inner());
    for active in guard.operations().running() {
        let _ = guard.operation_cancel(OperationRef {
            operation_id: active.operation_id,
        });
    }
}

fn cancel_background_operations(service: &Arc<Mutex<RoutingService>>) {
    let guard = service.lock().unwrap_or_else(|error| error.into_inner());
    guard.cancel_background_operations();
}

/// `apply-update`: wait for the running UI to exit, swap in a tar.gz payload
/// and relaunch the application.
///
/// The UI starts this command detached (optionally through `pkexec`), so the
/// files being replaced are no longer mapped by the old process. Linux only:
/// the rename-based swap and `/proc` wait live in `zen-platform`.
fn run_apply_update(args: &[String]) -> std::process::ExitCode {
    let mut archive: Option<PathBuf> = None;
    let mut install_root: Option<PathBuf> = None;
    let mut parent_pid: u32 = 0;
    let mut relaunch: Option<PathBuf> = None;
    let mut log: Option<PathBuf> = None;

    let mut index = 0;
    while index < args.len() {
        let arg = args[index].as_str();
        let mut next = || -> Option<String> {
            index += 1;
            args.get(index).cloned()
        };
        match arg {
            "--archive" => archive = next().map(PathBuf::from),
            "--install-root" => install_root = next().map(PathBuf::from),
            "--parent-pid" => {
                parent_pid = next()
                    .and_then(|value| value.parse::<u32>().ok())
                    .unwrap_or(0);
            }
            "--relaunch" => relaunch = next().map(PathBuf::from),
            "--log" => log = next().map(PathBuf::from),
            "--help" | "-h" => {
                println!("{}", apply_update_usage());
                return std::process::ExitCode::SUCCESS;
            }
            other => {
                eprintln!("apply-update: unknown argument: {other}");
                eprintln!("{}", apply_update_usage());
                return std::process::ExitCode::from(2);
            }
        }
        index += 1;
    }

    let (Some(archive), Some(install_root)) = (archive, install_root) else {
        eprintln!("{}", apply_update_usage());
        return std::process::ExitCode::from(2);
    };

    #[cfg(target_os = "linux")]
    {
        use zen_platform::linux::install;

        if let Some(path) = log.as_deref() {
            install::append_log(path, "apply-update started");
            install::append_log(path, &format!("archive: {}", archive.display()));
            install::append_log(path, &format!("install root: {}", install_root.display()));
        }
        if parent_pid != 0 && !install::wait_for_process_exit(parent_pid) {
            if let Some(path) = log.as_deref() {
                install::append_log(path, "timed out waiting for the old process");
            }
            return std::process::ExitCode::from(3);
        }
        match install::apply_tar_update(&archive, &install_root) {
            Ok(applied) => {
                if let Some(path) = log.as_deref() {
                    install::append_log(path, &format!("update applied to {}", applied.display()));
                }
                if let Some(executable) = relaunch.as_deref() {
                    if let Err(error) = install::relaunch_detached(executable, log.as_deref()) {
                        if let Some(path) = log.as_deref() {
                            install::append_log(path, &format!("relaunch failed: {error}"));
                        }
                        return std::process::ExitCode::from(5);
                    }
                }
                std::process::ExitCode::SUCCESS
            }
            Err(error) => {
                if let Some(path) = log.as_deref() {
                    install::append_log(path, &format!("apply failed: {error}"));
                }
                // The old tree is restored by `apply_tar_update`; relaunch it
                // so the user is not left without a running application.
                if let Some(executable) = relaunch.as_deref() {
                    let _ = install::relaunch_detached(executable, log.as_deref());
                }
                std::process::ExitCode::from(4)
            }
        }
    }

    #[cfg(not(target_os = "linux"))]
    {
        let _ = (archive, install_root, parent_pid, relaunch, log);
        eprintln!("apply-update is only supported on Linux");
        std::process::ExitCode::from(2)
    }
}

fn apply_update_usage() -> &'static str {
    "usage: zapret-zen-core apply-update --archive <tar.gz> --install-root <path> [--parent-pid <pid>] [--relaunch <exe>] [--log <file>]"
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
