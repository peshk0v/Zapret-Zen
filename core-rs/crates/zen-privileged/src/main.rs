//! `zapret-zen-privileged`: the root helper behind `pkexec`.
//!
//! Subcommands mirror `packaging/linux/zapret-zen-privileged`:
//! `run`, `stop`, `status`, `write-hosts`, `quic`, `serve-privileged`.
//! The long-lived worker holds a Unix socket (`0600`, same owner), applies the
//! nftables capture rules, stages the runtime under `/var/cache/zapret-zen`,
//! runs `nfqws2` in its own process group and removes the rules on stop.

#[cfg(target_os = "linux")]
mod linux {
    use std::collections::HashSet;
    use std::fs;
    use std::io::{BufRead, BufReader, Read, Write};
    use std::os::unix::fs::PermissionsExt;
    use std::os::unix::net::{UnixListener, UnixStream};
    use std::os::unix::process::CommandExt;
    use std::path::{Path, PathBuf};
    use std::process::{Child, Command, ExitCode, Stdio};
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::time::{Duration, Instant};

    use serde_json::{Value, json};

    use zen_privileged::{
        CACHE_ROOT, DEFAULT_QNUM, HOSTS_BACKUP, HOSTS_PATH, QUIC_TABLE, TABLE, config_path,
        engine_library_dir, expand_config, nft_script, parse_engine_args, rewrite_staged_config,
        split_ports, staged_root, wants_full_flow,
    };

    static STOP: AtomicBool = AtomicBool::new(false);
    /// The launching GUI/core process is gone: stop the engine but keep serving
    /// so the next launch reuses this worker without a polkit prompt.
    static PARENT_GONE: AtomicBool = AtomicBool::new(false);

    const MAX_REQUEST: u64 = 4 * 1024 * 1024;

    extern "C" fn on_signal(_signal: libc::c_int) {
        STOP.store(true, Ordering::SeqCst);
    }

    fn die(message: &str, code: i32) -> ExitCode {
        eprintln!("zapret-zen-privileged: {message}");
        ExitCode::from(code as u8)
    }

    fn require_root() -> Result<(), ExitCode> {
        if unsafe { libc::geteuid() } != 0 {
            return Err(die("must run as root (use pkexec)", 77));
        }
        Ok(())
    }

    /// Resolve bare tool names against standard sbin/bin directories as well,
    /// because pkexec and desktop sessions may give a PATH without `/usr/sbin`.
    fn resolve_program(program: &str) -> String {
        if program.contains('/') {
            return program.to_string();
        }
        let mut directories: Vec<PathBuf> = Vec::new();
        if let Ok(path) = std::env::var("PATH") {
            for entry in path.split(':') {
                if !entry.is_empty() {
                    directories.push(PathBuf::from(entry));
                }
            }
        }
        for directory in [
            "/usr/sbin",
            "/sbin",
            "/usr/bin",
            "/bin",
            "/usr/local/sbin",
            "/usr/local/bin",
        ] {
            directories.push(PathBuf::from(directory));
        }
        for directory in directories {
            let candidate = directory.join(program);
            if candidate.is_file() {
                return candidate.to_string_lossy().into_owned();
            }
        }
        program.to_string()
    }

    fn run(
        program: &str,
        args: &[&str],
        input: Option<&str>,
    ) -> Result<std::process::Output, String> {
        let resolved = resolve_program(program);
        let mut command = Command::new(&resolved);
        command.args(args);
        command.stdout(Stdio::piped());
        command.stderr(Stdio::piped());
        if input.is_some() {
            command.stdin(Stdio::piped());
        }
        let mut child = command
            .spawn()
            .map_err(|error| format!("cannot run {program}: {error}"))?;
        if let Some(text) = input {
            if let Some(mut stdin) = child.stdin.take() {
                stdin
                    .write_all(text.as_bytes())
                    .map_err(|error| format!("cannot write to {program}: {error}"))?;
            }
        }
        child
            .wait_with_output()
            .map_err(|error| format!("cannot wait for {program}: {error}"))
    }

    fn nft_available() -> bool {
        Command::new(resolve_program("nft"))
            .arg("--version")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .map(|status| status.success())
            .unwrap_or(false)
    }

    fn nft_table_active() -> bool {
        nft_available()
            && run("nft", &["list", "table", "inet", TABLE], None)
                .map(|output| output.status.success())
                .unwrap_or(false)
    }

    fn queue_entries() -> HashSet<u32> {
        let mut entries = HashSet::new();
        let Ok(text) = fs::read_to_string("/proc/net/netfilter/nfnetlink_queue") else {
            return entries;
        };
        for line in text.lines() {
            if let Some(first) = line.split_whitespace().next() {
                if let Ok(value) = first.parse::<u32>() {
                    entries.insert(value);
                }
            }
        }
        entries
    }

    fn ensure_queue_module() {
        if Path::new("/proc/net/netfilter/nfnetlink_queue").exists() {
            return;
        }
        let _ = run("modprobe", &["nfnetlink_queue"], None);
    }

    fn apply_capture(
        tcp: &[String],
        udp: &[String],
        qnum: &str,
        full_flow: bool,
    ) -> Result<(), String> {
        ensure_queue_module();
        if !nft_available() {
            return Err("nftables is required (install the 'nftables' package)".to_string());
        }
        let _ = run("nft", &["delete", "table", "inet", TABLE], None);
        let script = nft_script(tcp, udp, qnum, full_flow);
        let output = run("nft", &["-f", "-"], Some(&script))?;
        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            let stdout = String::from_utf8_lossy(&output.stdout);
            let detail = if stderr.trim().is_empty() {
                stdout.trim()
            } else {
                stderr.trim()
            };
            return Err(format!("nft failed: {detail}"));
        }
        let _ = run(
            "sysctl",
            &["-w", "net.netfilter.nf_conntrack_tcp_be_liberal=1"],
            None,
        );
        Ok(())
    }

    fn teardown_capture() {
        if nft_available() {
            let _ = run("nft", &["delete", "table", "inet", TABLE], None);
        }
    }

    fn quic_block_active() -> bool {
        nft_available()
            && run("nft", &["list", "table", "inet", QUIC_TABLE], None)
                .map(|output| output.status.success())
                .unwrap_or(false)
    }

    fn set_quic_blocked(blocked: bool) -> Result<(), String> {
        if !nft_available() {
            return Err("nftables is required (install the 'nftables' package)".to_string());
        }
        let _ = run("nft", &["delete", "table", "inet", QUIC_TABLE], None);
        if !blocked {
            return Ok(());
        }
        let rules: [&[&str]; 3] = [
            &["add", "table", "inet", QUIC_TABLE],
            &[
                "add",
                "chain",
                "inet",
                QUIC_TABLE,
                "out",
                "{type filter hook output priority filter;}",
            ],
            &[
                "add", "rule", "inet", QUIC_TABLE, "out", "udp", "dport", "{443}", "drop",
            ],
        ];
        for rule in rules {
            let output = run("nft", rule, None)?;
            if !output.status.success() {
                let _ = run("nft", &["delete", "table", "inet", QUIC_TABLE], None);
                let stderr = String::from_utf8_lossy(&output.stderr);
                return Err(format!("nft failed: {}", stderr.trim()));
            }
        }
        Ok(())
    }

    fn write_hosts_text(content: &str) -> Result<(), String> {
        let hosts = Path::new(HOSTS_PATH);
        let backup = Path::new(HOSTS_BACKUP);
        if !backup.exists() {
            let _ = fs::copy(hosts, backup);
        }
        let parent = hosts.parent().unwrap_or_else(|| Path::new("/etc"));
        let temp = parent.join(format!(".hosts.zapret-zen.{}", std::process::id()));
        if let Err(error) = fs::write(&temp, content) {
            let _ = fs::remove_file(&temp);
            return Err(format!("cannot write hosts: {error}"));
        }
        let permissions = fs::metadata(hosts)
            .map(|metadata| metadata.permissions())
            .unwrap_or_else(|_| fs::Permissions::from_mode(0o644));
        let _ = fs::set_permissions(&temp, permissions);
        fs::rename(&temp, hosts).map_err(|error| {
            let _ = fs::remove_file(&temp);
            format!("cannot replace hosts: {error}")
        })
    }

    fn copy_tree(source: &Path, target: &Path) -> std::io::Result<()> {
        fs::create_dir_all(target)?;
        for entry in fs::read_dir(source)? {
            let entry = entry?;
            let path = entry.path();
            let destination = target.join(entry.file_name());
            if path.is_dir() {
                copy_tree(&path, &destination)?;
            } else if path.is_file() {
                fs::copy(&path, &destination)?;
            }
        }
        Ok(())
    }

    fn chmod_tree(root: &Path) {
        let Ok(entries) = fs::read_dir(root) else {
            return;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            let Ok(metadata) = fs::symlink_metadata(&path) else {
                continue;
            };
            if metadata.is_dir() {
                let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o755));
                chmod_tree(&path);
            } else if metadata.is_file() {
                let executable = metadata.permissions().mode() & 0o111 != 0;
                let mode = if executable { 0o755 } else { 0o644 };
                let _ = fs::set_permissions(&path, fs::Permissions::from_mode(mode));
            }
        }
    }

    /// Copy the active runtime into the system cache with `o+x` permissions.
    fn stage_runtime(command: &[String], active_root: &Path) -> (Vec<String>, Option<PathBuf>) {
        let cache = Path::new(CACHE_ROOT);
        if active_root.starts_with(cache) {
            return (command.to_vec(), None);
        }
        let destination = staged_root(std::process::id());
        let result = (|| -> std::io::Result<()> {
            fs::create_dir_all(cache)?;
            fs::set_permissions(cache, fs::Permissions::from_mode(0o755))?;
            if destination.exists() {
                fs::remove_dir_all(&destination)?;
            }
            copy_tree(active_root, &destination)?;
            fs::set_permissions(&destination, fs::Permissions::from_mode(0o755))?;
            chmod_tree(&destination);
            Ok(())
        })();
        if let Err(error) = result {
            eprintln!("zapret-zen-privileged: runtime staging failed: {error}");
            return (command.to_vec(), None);
        }
        let original = active_root.to_string_lossy().to_string();
        let staged = destination.to_string_lossy().to_string();
        let rewritten: Vec<String> = command
            .iter()
            .map(|argument| argument.replace(&original, &staged))
            .collect();
        if let Some(path) = config_path(&rewritten) {
            rewrite_staged_config(&path, active_root, &destination);
        }
        (rewritten, Some(destination))
    }

    fn engine_env(command: &[String]) -> Vec<(String, String)> {
        let mut env: Vec<(String, String)> = std::env::vars().collect();
        if let Some(lib) = engine_library_dir(command) {
            let previous = std::env::var("LD_LIBRARY_PATH").unwrap_or_default();
            let value = if previous.is_empty() {
                lib.to_string_lossy().to_string()
            } else {
                format!("{}:{previous}", lib.to_string_lossy())
            };
            env.push(("LD_LIBRARY_PATH".to_string(), value));
        }
        env
    }

    fn kill_group(pid: u32, signal: i32) {
        unsafe {
            libc::killpg(pid as libc::pid_t, signal);
        }
    }

    fn spawn_engine(
        command: &[String],
        bin_dir: Option<&Path>,
        log: Option<&Path>,
    ) -> Result<Child, String> {
        let program = command.first().ok_or_else(|| "empty command".to_string())?;
        let executable = Path::new(program);
        if executable.file_name().and_then(|name| name.to_str()) != Some("nfqws2") {
            return Err(format!(
                "refusing to execute {}; only nfqws2 is allowed",
                executable.display()
            ));
        }
        if !executable.is_file() {
            return Err(format!("nfqws2 not found: {}", executable.display()));
        }
        let mut process = Command::new(program);
        process.args(&command[1..]);
        if let Some(directory) = bin_dir {
            process.current_dir(directory);
        }
        for (key, value) in engine_env(command) {
            process.env(key, value);
        }
        if let Some(path) = log {
            if let Some(parent) = path.parent() {
                let _ = fs::create_dir_all(parent);
            }
            let file = fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(path)
                .map_err(|error| format!("cannot open engine log: {error}"))?;
            let clone = file
                .try_clone()
                .map_err(|error| format!("cannot clone engine log: {error}"))?;
            process.stdout(Stdio::from(file));
            process.stderr(Stdio::from(clone));
        }
        unsafe {
            process.pre_exec(|| {
                libc::setsid();
                Ok(())
            });
        }
        process
            .spawn()
            .map_err(|error| format!("failed to start nfqws2: {error}"))
    }

    fn log_launch(
        log: Option<&Path>,
        resolved: &[String],
        tcp: &[String],
        udp: &[String],
        qnum: &str,
        full_flow: bool,
        launch: &[String],
    ) {
        let Some(path) = log else {
            return;
        };
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let Ok(mut file) = fs::OpenOptions::new().create(true).append(true).open(path) else {
            return;
        };
        let _ = writeln!(
            file,
            "[zapret-zen] helper launch qnum={qnum} full_flow={} tcp={} udp={}",
            u8::from(full_flow),
            if tcp.is_empty() {
                "-".into()
            } else {
                tcp.join(",")
            },
            if udp.is_empty() {
                "-".into()
            } else {
                udp.join(",")
            },
        );
        let _ = writeln!(file, "[zapret-zen] exec {}", launch.join(" "));
        let _ = writeln!(file, "[zapret-zen] argv {}", resolved.join(" "));
        for line in nft_script(tcp, udp, qnum, full_flow).lines() {
            let _ = writeln!(file, "[zapret-zen] nft {line}");
        }
    }

    fn run_engine(
        command: &[String],
        log: Option<PathBuf>,
        capture_tcp: &str,
        capture_udp: &str,
    ) -> Result<i32, String> {
        if command.is_empty() {
            return Err("run: empty command".to_string());
        }
        let resolved = expand_config(command)?;
        let parsed = parse_engine_args(&resolved);
        let tcp = if split_ports(capture_tcp).is_empty() {
            parsed.tcp.clone()
        } else {
            split_ports(capture_tcp)
        };
        let udp = if split_ports(capture_udp).is_empty() {
            parsed.udp.clone()
        } else {
            split_ports(capture_udp)
        };
        let mut launch = command.to_vec();
        let mut bin_dir = parsed.bin_dir.clone();
        let mut staged = None;
        if let Some(directory) = bin_dir.clone() {
            if let Some(root) = directory.parent() {
                let (rewritten, staged_root) = stage_runtime(&launch, root);
                if staged_root.is_some() {
                    launch = rewritten;
                    bin_dir = Path::new(&launch[0]).parent().map(Path::to_path_buf);
                    staged = staged_root;
                }
            }
        }
        let full_flow = wants_full_flow(&resolved);
        log_launch(
            log.as_deref(),
            &resolved,
            &tcp,
            &udp,
            &parsed.qnum,
            full_flow,
            &launch,
        );
        apply_capture(&tcp, &udp, &parsed.qnum, full_flow)?;
        let mut child = spawn_engine(&launch, bin_dir.as_deref(), log.as_deref())?;
        unsafe {
            libc::signal(libc::SIGTERM, on_signal as *const () as libc::sighandler_t);
            libc::signal(libc::SIGINT, on_signal as *const () as libc::sighandler_t);
        }
        let pid = child.id();
        let exit = loop {
            if STOP.load(Ordering::SeqCst) {
                kill_group(pid, libc::SIGTERM);
            }
            match child.try_wait() {
                Ok(Some(status)) => break status.code().unwrap_or(1),
                Ok(None) => std::thread::sleep(Duration::from_millis(100)),
                Err(_) => break 1,
            }
        };
        teardown_capture();
        if let Some(root) = staged {
            let _ = fs::remove_dir_all(root);
        }
        Ok(exit)
    }

    struct EngineState {
        child: Option<Child>,
        pid: u32,
        staged_root: Option<PathBuf>,
        tcp: Vec<String>,
        udp: Vec<String>,
        qnum: String,
    }

    impl EngineState {
        fn new() -> Self {
            Self {
                child: None,
                pid: 0,
                staged_root: None,
                tcp: Vec::new(),
                udp: Vec::new(),
                qnum: DEFAULT_QNUM.to_string(),
            }
        }

        /// Remove capture rules and staged runtime files owned by this worker.
        fn cleanup_runtime(&mut self) {
            teardown_capture();
            if let Some(root) = self.staged_root.take() {
                let _ = fs::remove_dir_all(root);
            }
        }

        /// `true` while the engine child is alive; reaps an exited child.
        ///
        /// A dead engine must not leave `queue ... bypass` nftables rules behind:
        /// packets would keep being queued to a listener that no longer exists
        /// (and `status` would keep claiming the component is running).
        fn is_running(&mut self) -> bool {
            let exited = match self.child.as_mut() {
                Some(child) => match child.try_wait() {
                    Ok(Some(_)) => true,
                    Ok(None) => false,
                    Err(_) => true,
                },
                None => return false,
            };
            if exited {
                self.child = None;
                self.pid = 0;
                self.cleanup_runtime();
                return false;
            }
            self.pid != 0
        }

        fn stop(&mut self) {
            if let Some(mut child) = self.child.take() {
                let pid = child.id();
                kill_group(pid, libc::SIGTERM);
                let deadline = Instant::now() + Duration::from_secs(3);
                loop {
                    match child.try_wait() {
                        Ok(Some(_)) => break,
                        _ if Instant::now() >= deadline => {
                            kill_group(pid, libc::SIGKILL);
                            let _ = child.wait();
                            break;
                        }
                        _ => std::thread::sleep(Duration::from_millis(50)),
                    }
                }
            }
            self.cleanup_runtime();
            self.pid = 0;
        }

        fn start(&mut self, payload: &Value) -> Result<Value, String> {
            self.stop();
            let argv = payload
                .get("argv")
                .and_then(Value::as_array)
                .ok_or_else(|| "start: argv is empty".to_string())?;
            let command: Vec<String> = argv
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect();
            if command.is_empty() {
                return Err("start: argv is empty".to_string());
            }
            let resolved = expand_config(&command)?;
            let parsed = parse_engine_args(&resolved);
            let capture_tcp = payload
                .get("capture_tcp")
                .and_then(Value::as_str)
                .unwrap_or("");
            let capture_udp = payload
                .get("capture_udp")
                .and_then(Value::as_str)
                .unwrap_or("");
            self.tcp = if split_ports(capture_tcp).is_empty() {
                parsed.tcp.clone()
            } else {
                split_ports(capture_tcp)
            };
            self.udp = if split_ports(capture_udp).is_empty() {
                parsed.udp.clone()
            } else {
                split_ports(capture_udp)
            };
            self.qnum = parsed.qnum.clone();
            let full_flow = wants_full_flow(&resolved);
            let mut launch = command.clone();
            let mut bin_dir = parsed.bin_dir.clone();
            if let Some(directory) = bin_dir.clone() {
                if let Some(root) = directory.parent() {
                    let (rewritten, staged) = stage_runtime(&launch, root);
                    if staged.is_some() {
                        launch = rewritten;
                        self.staged_root = staged;
                        bin_dir = Path::new(&launch[0]).parent().map(Path::to_path_buf);
                    }
                }
            }
            if let Err(error) = apply_capture(&self.tcp, &self.udp, &self.qnum, full_flow) {
                self.cleanup_runtime();
                return Err(error);
            }
            let log = payload
                .get("log")
                .and_then(Value::as_str)
                .filter(|value| !value.trim().is_empty())
                .map(PathBuf::from);
            let cwd = bin_dir.or_else(|| {
                payload
                    .get("cwd")
                    .and_then(Value::as_str)
                    .filter(|value| !value.trim().is_empty())
                    .map(PathBuf::from)
            });
            let child = match spawn_engine(&launch, cwd.as_deref(), log.as_deref()) {
                Ok(child) => child,
                Err(error) => {
                    self.cleanup_runtime();
                    return Err(error);
                }
            };
            self.pid = child.id();
            self.child = Some(child);
            Ok(json!({"ok": true, "pid": self.pid}))
        }

        fn status(&mut self) -> Value {
            let running = self.is_running();
            let qnum = self.qnum.parse::<u32>().unwrap_or(0);
            json!({
                "ok": true,
                "running": running && self.pid != 0,
                "pid": if running { self.pid } else { 0 },
                "tcp": self.tcp.join(","),
                "udp": self.udp.join(","),
                "qnum": qnum,
                "rules_active": nft_table_active(),
                "queue_bound": qnum != 0 && queue_entries().contains(&qnum),
                "quic_blocked": quic_block_active(),
            })
        }
    }

    fn peer_uid(stream: &UnixStream) -> Option<u32> {
        use std::os::fd::AsRawFd;
        let mut credentials: libc::ucred = unsafe { std::mem::zeroed() };
        let mut length = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
        let result = unsafe {
            libc::getsockopt(
                stream.as_raw_fd(),
                libc::SOL_SOCKET,
                libc::SO_PEERCRED,
                &mut credentials as *mut _ as *mut libc::c_void,
                &mut length,
            )
        };
        if result == 0 {
            Some(credentials.uid)
        } else {
            None
        }
    }

    fn dispatch(state: &mut EngineState, request: &Value) -> Value {
        let action = request.get("action").and_then(Value::as_str).unwrap_or("");
        let result = match action {
            "ping" => Ok(json!({"ok": true})),
            "status" => Ok(state.status()),
            "start" => state.start(request),
            "stop" => {
                state.stop();
                Ok(json!({"ok": true}))
            }
            "write-hosts" => match request.get("text").and_then(Value::as_str) {
                Some(text) if text.len() <= 2 * 1024 * 1024 => {
                    write_hosts_text(text).map(|()| json!({"ok": true}))
                }
                Some(_) => Err("write-hosts: content is too large".to_string()),
                None => Err("write-hosts: text is required".to_string()),
            },
            "quic" => match request.get("blocked").and_then(Value::as_bool) {
                Some(blocked) => set_quic_blocked(blocked).map(|()| json!({"ok": true})),
                None => Err("quic: blocked must be a boolean".to_string()),
            },
            "shutdown" => Ok(json!({"ok": true})),
            other => Err(format!("unknown action: {other}")),
        };
        match result {
            Ok(value) => value,
            Err(error) => json!({"ok": false, "error": error}),
        }
    }

    fn handle_connection(state: &mut EngineState, uid: u32, mut stream: UnixStream) {
        if peer_uid(&stream) != Some(uid) {
            return;
        }
        let reader_stream = match stream.try_clone() {
            Ok(clone) => clone,
            Err(_) => return,
        };
        let mut reader = BufReader::new(reader_stream.take(MAX_REQUEST));
        let mut line = String::new();
        if reader.read_line(&mut line).is_err() || line.trim().is_empty() {
            return;
        }
        let Ok(request) = serde_json::from_str::<Value>(line.trim()) else {
            return;
        };
        let shutdown = request.get("action").and_then(Value::as_str) == Some("shutdown");
        let reply = dispatch(state, &request);
        let text = serde_json::to_string(&reply).unwrap_or_else(|_| "{\"ok\":false}".to_string());
        let _ = stream.write_all(text.as_bytes());
        let _ = stream.write_all(b"\n");
        let _ = stream.flush();
        if shutdown {
            state.stop();
            STOP.store(true, Ordering::SeqCst);
        }
    }

    fn chown_socket(path: &Path, uid: u32) -> Result<(), String> {
        use std::ffi::CString;
        let gid = unsafe {
            let entry = libc::getpwuid(uid);
            if entry.is_null() {
                uid
            } else {
                (*entry).pw_gid
            }
        };
        let text = CString::new(path.to_string_lossy().as_bytes())
            .map_err(|_| "socket path contains NUL".to_string())?;
        let result = unsafe { libc::chown(text.as_ptr(), uid, gid) };
        if result == 0 {
            Ok(())
        } else {
            Err(format!(
                "cannot chown {}: {}",
                path.display(),
                std::io::Error::last_os_error()
            ))
        }
    }

    fn socket_is_live(path: &Path) -> bool {
        UnixStream::connect(path).is_ok()
    }

    /// Run the long-lived worker.
    ///
    /// `parent_pid` (optional) ties the worker to the GUI process; `0` keeps it
    /// alive between GUI runs so a second launch reuses the socket instead of
    /// asking polkit for a password again. `idle_timeout` (seconds, `0` = never)
    /// retires an idle worker that is not running the engine. The worker also
    /// exits when its socket disappears, which happens on logout because
    /// `/run/user/<uid>` is removed by systemd.
    fn serve(
        socket_path: &str,
        uid: u32,
        parent_pid: u32,
        idle_timeout: u64,
    ) -> Result<(), String> {
        let path = PathBuf::from(socket_path);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)
                .map_err(|error| format!("cannot prepare socket {}: {error}", path.display()))?;
        }
        // Another worker may already serve this socket (GUI restart or two
        // launchers racing). Reuse it instead of replacing the listener.
        if socket_is_live(&path) {
            return Ok(());
        }
        if path.exists() || path.symlink_metadata().is_ok() {
            let _ = fs::remove_file(&path);
        }
        let old_umask = unsafe { libc::umask(0o077) };
        let listener = UnixListener::bind(&path);
        unsafe { libc::umask(old_umask) };
        let listener =
            listener.map_err(|error| format!("cannot bind {}: {error}", path.display()))?;
        let _ = fs::set_permissions(&path, fs::Permissions::from_mode(0o600));
        chown_socket(&path, uid)?;
        unsafe {
            libc::signal(libc::SIGTERM, on_signal as *const () as libc::sighandler_t);
            libc::signal(libc::SIGINT, on_signal as *const () as libc::sighandler_t);
        }
        listener
            .set_nonblocking(true)
            .map_err(|error| format!("cannot configure socket: {error}"))?;

        if parent_pid > 0 {
            std::thread::spawn(move || {
                let path = format!("/proc/{parent_pid}");
                while !STOP.load(Ordering::SeqCst) {
                    if !Path::new(&path).exists() {
                        PARENT_GONE.store(true, Ordering::SeqCst);
                        return;
                    }
                    std::thread::sleep(Duration::from_secs(1));
                }
            });
        }

        let timeout = (idle_timeout > 0).then(|| Duration::from_secs(idle_timeout));
        let mut last_activity = Instant::now();
        let mut state = EngineState::new();
        while !STOP.load(Ordering::SeqCst) {
            match listener.accept() {
                Ok((stream, _)) => {
                    last_activity = Instant::now();
                    handle_connection(&mut state, uid, stream);
                }
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    // The GUI/core that started the engine exited or crashed:
                    // release nfqws2 and the nft rules, but keep the worker for
                    // the next launch.
                    if PARENT_GONE.swap(false, Ordering::SeqCst) {
                        state.stop();
                    }
                    // Reap an engine that exited on its own and immediately
                    // drop its nftables rules. Without this, packets keep being
                    // queued to a dead NFQUEUE listener until the idle timeout
                    // (two hours by default) or a manual restart.
                    let _ = state.is_running();
                    // Logout removes /run/user/<uid> together with this socket;
                    // a vanished path means there is nothing left to serve.
                    if !path.exists() {
                        STOP.store(true, Ordering::SeqCst);
                    }
                    if let Some(timeout) = timeout {
                        if last_activity.elapsed() >= timeout && !state.is_running() {
                            STOP.store(true, Ordering::SeqCst);
                        }
                    }
                    std::thread::sleep(Duration::from_millis(100));
                }
                Err(_) => break,
            }
        }
        state.stop();
        let _ = fs::remove_file(&path);
        Ok(())
    }

    enum CommandLine {
        Run {
            log: Option<PathBuf>,
            capture_tcp: String,
            capture_udp: String,
            command: Vec<String>,
        },
        Stop,
        Status,
        Serve {
            socket: String,
            uid: u32,
            parent_pid: u32,
            idle_timeout: u64,
        },
        WriteHosts {
            source: PathBuf,
        },
        Quic {
            on: bool,
        },
        SelfTest,
    }

    fn parse_args(args: &[String]) -> Result<CommandLine, String> {
        let mut iter = args.iter().skip(1);
        let Some(command) = iter.next() else {
            return Err("missing subcommand".to_string());
        };
        match command.as_str() {
            "run" => {
                let mut log = None;
                let mut capture_tcp = String::new();
                let mut capture_udp = String::new();
                let mut rest = Vec::new();
                while let Some(argument) = iter.next() {
                    match argument.as_str() {
                        "--" => {
                            rest.extend(iter.cloned());
                            break;
                        }
                        "--log" => log = iter.next().map(PathBuf::from),
                        "--capture-tcp" => capture_tcp = iter.next().cloned().unwrap_or_default(),
                        "--capture-udp" => capture_udp = iter.next().cloned().unwrap_or_default(),
                        other => rest.push(other.to_string()),
                    }
                }
                Ok(CommandLine::Run {
                    log,
                    capture_tcp,
                    capture_udp,
                    command: rest,
                })
            }
            "stop" => Ok(CommandLine::Stop),
            "self-test" => Ok(CommandLine::SelfTest),
            "status" => Ok(CommandLine::Status),
            "serve-privileged" | "serve" => {
                let mut socket = String::new();
                let mut uid = 0u32;
                let mut parent_pid = 0u32;
                let mut idle_timeout = 0u64;
                while let Some(argument) = iter.next() {
                    match argument.as_str() {
                        "--socket" => socket = iter.next().cloned().unwrap_or_default(),
                        "--uid" => {
                            uid = iter
                                .next()
                                .and_then(|value| value.parse().ok())
                                .unwrap_or(0)
                        }
                        "--parent-pid" => {
                            parent_pid = iter
                                .next()
                                .and_then(|value| value.parse().ok())
                                .unwrap_or(0)
                        }
                        "--idle-timeout" => {
                            idle_timeout = iter
                                .next()
                                .and_then(|value| value.parse().ok())
                                .unwrap_or(0)
                        }
                        _ => {}
                    }
                }
                if socket.is_empty() {
                    return Err("serve-privileged: --socket is required".to_string());
                }
                Ok(CommandLine::Serve {
                    socket,
                    uid,
                    parent_pid,
                    idle_timeout,
                })
            }
            "write-hosts" => {
                let mut source = None;
                while let Some(argument) = iter.next() {
                    if argument == "--source" {
                        source = iter.next().map(PathBuf::from);
                    }
                }
                match source {
                    Some(source) => Ok(CommandLine::WriteHosts { source }),
                    None => Err("write-hosts: --source is required".to_string()),
                }
            }
            "quic" => {
                let mut on = None;
                while let Some(argument) = iter.next() {
                    if argument == "--state" {
                        on = iter.next().map(|value| value == "on");
                    }
                }
                match on {
                    Some(on) => Ok(CommandLine::Quic { on }),
                    None => Err("quic: --state on|off is required".to_string()),
                }
            }
            other => Err(format!("unknown subcommand: {other}")),
        }
    }

    pub fn main_impl() -> ExitCode {
        let args: Vec<String> = std::env::args().collect();
        let command = match parse_args(&args) {
            Ok(command) => command,
            Err(error) => return die(&error, 2),
        };
        if matches!(command, CommandLine::SelfTest) {
            let script = nft_script(&["443".to_string()], &[], "200", false);
            println!(
                "{}",
                json!({
                    "ok": true,
                    "version": env!("CARGO_PKG_VERSION"),
                    "table": TABLE,
                    "queue_rule": script.contains("queue num 200 bypass"),
                    "full_flow_switch": wants_full_flow(&[
                        "nfqws2".to_string(),
                        "--lua-desync=nz_first2:syn".to_string(),
                    ]),
                })
            );
            return ExitCode::SUCCESS;
        }
        if let Err(code) = require_root() {
            return code;
        }
        match command {
            CommandLine::Run {
                log,
                capture_tcp,
                capture_udp,
                command,
            } => match run_engine(&command, log, &capture_tcp, &capture_udp) {
                Ok(code) => ExitCode::from(code.clamp(0, 255) as u8),
                Err(error) => die(&error, 3),
            },
            CommandLine::Stop => {
                teardown_capture();
                ExitCode::SUCCESS
            }
            CommandLine::Status => {
                if nft_table_active() {
                    ExitCode::SUCCESS
                } else {
                    ExitCode::from(1)
                }
            }
            CommandLine::Serve {
                socket,
                uid,
                parent_pid,
                idle_timeout,
            } => match serve(&socket, uid, parent_pid, idle_timeout) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => die(&error, 70),
            },
            CommandLine::WriteHosts { source } => match fs::read_to_string(&source) {
                Ok(text) => match write_hosts_text(&text) {
                    Ok(()) => ExitCode::SUCCESS,
                    Err(error) => die(&error, 1),
                },
                Err(error) => die(&format!("hosts source not found: {error}"), 1),
            },
            CommandLine::Quic { on } => match set_quic_blocked(on) {
                Ok(()) => ExitCode::SUCCESS,
                Err(error) => die(&error, 1),
            },
            CommandLine::SelfTest => ExitCode::SUCCESS,
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn engine_state_reaps_exited_child_and_cleans_runtime() {
            let mut state = EngineState::new();
            let staged = std::env::temp_dir()
                .join(format!("zapret-zen-privileged-test-{}", std::process::id()));
            let _ = fs::remove_dir_all(&staged);
            fs::create_dir_all(&staged).unwrap();
            state.staged_root = Some(staged.clone());
            let child = Command::new("true").spawn().unwrap();
            state.pid = child.id();
            state.child = Some(child);

            // Wait for the short-lived child to become reapable.
            let deadline = Instant::now() + Duration::from_secs(5);
            while state.is_running() && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(10));
            }

            assert!(!state.is_running());
            assert_eq!(state.pid, 0);
            assert!(state.child.is_none());
            assert!(!staged.exists());
        }
    }
}

fn main() -> std::process::ExitCode {
    #[cfg(target_os = "linux")]
    {
        linux::main_impl()
    }
    #[cfg(not(target_os = "linux"))]
    {
        eprintln!("zapret-zen-privileged is a Linux helper");
        std::process::ExitCode::from(2)
    }
}
