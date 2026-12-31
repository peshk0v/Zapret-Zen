//! Component supervisor: owns the settings store, the platform object and the
//! lifecycle of child processes.
//!
//! Stage 5 of the migration adds the zapret-specific start path: runtime build,
//! strategy compile, `winws2` launch, readiness polling, WinDivert service
//! tracking and a stop path that releases the driver before deleting the active
//! runtime directory.
//!
//! Everything OS-specific goes through [`zen_platform::PlatformSystem`]; this
//! module never calls `taskkill`, `sc`, `netsh` or any Win32 API directly.

use std::collections::{HashMap, HashSet};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};
use zen_core::collections::Collections;
use zen_core::command::{self, CommandOptions, YOUTUBE_WS_FILENAME};
use zen_core::components::{
    ComponentDefinition, ComponentState, DNS_MANAGER, STATUS_RUNNING, STATUS_STOPPED, TG_WS_PROXY,
    ZAPRET, load_components,
};
use zen_core::dialect::{self, Dialect, DialectOptions};
use zen_core::jsonio::{python_str, python_truthy, read_json_value};
use zen_core::paths::AppPaths;
#[cfg(target_os = "linux")]
use zen_core::ports;
use zen_core::qnum::{self, QnumAllocator};
use zen_core::routing;
use zen_core::routing::catalog::{ServiceCatalog, load_catalog};
use zen_core::runtime::{self, PrepareSelection};
use zen_core::service_rules;
use zen_core::settings::{AppSettings, DEFAULT_YOUTUBE_WS_MODE, SettingsStore, YOUTUBE_WS_MODES};
use zen_core::tg_proxy::{self, TG_WS_PROXY_BINARY, TgProxyOptions};
use zen_platform::http::HttpClient;
use zen_platform::net::is_port_listening;
use zen_platform::probe::{self, ProbeRunner, SystemRunner};
use zen_platform::{
    CaptureConfig, CaptureLaunchSpec, ChildHandle, FirewallRule, PlatformError, PlatformSystem,
    SpawnSpec,
};

#[cfg(target_os = "linux")]
use crate::privileged;
use crate::protocol::ActionError;

pub const DEFAULT_STOP_GRACE: Duration = Duration::from_secs(4);

const WINWS2_IMAGE: &str = "winws2.exe";
const LEGACY_WINWS2_IMAGE: &str = "winws.exe";
const NFQWS2_IMAGE: &str = zen_core::command::NFQWS2_EXE;
const UTUNWS2_IMAGE: &str = zen_core::command::UTUNWS2_EXE;
const LINUX_READY_ATTEMPTS: usize = 40;
const LINUX_READY_INTERVAL: Duration = Duration::from_millis(250);
const DRIVER_SERVICES: [&str; 3] = ["zapret", "WinDivert", "WinDivert14"];
const QUIC_RULE_NAME: &str = "Zapret-Zen Block QUIC";
const READINESS_ATTEMPTS: usize = 24;
const READINESS_INTERVAL: Duration = Duration::from_millis(250);
const TG_PROXY_READY_ATTEMPTS: usize = 16;
const TG_PROXY_READY_INTERVAL: Duration = Duration::from_millis(350);
const TG_PROXY_CONNECT_TIMEOUT: Duration = Duration::from_millis(300);
const TG_PROXY_STDOUT_LOG: &str = "tg-ws-proxy.log";
const TG_PROXY_RS_LOG: &str = "tg-ws-proxy-rs.log";
const DEFAULT_GAME_FILTER_RANGE: &str = "1024-65535";
const SESSION_MARKER_PREFIX: &str = "[session-start ";
/// Every `nft`/`iptables`/`sysctl` the Linux platform runs, with its `stderr`.
const CAPTURE_LOG: &str = "zapret-capture.log";
const USER_LIST_FILES: [&str; 4] = [
    "ipset-all-user.txt",
    "ipset-exclude-user.txt",
    "list-general-user.txt",
    "list-exclude-user.txt",
];

#[derive(Debug, Clone)]
struct GeneralOption {
    id: String,
    name: String,
    bundle_id: String,
    bundle_title: String,
    path: PathBuf,
}

/// Readiness polling for `tg-ws-proxy-rs`. The defaults match the Python
/// supervisor (16 x 350 ms); tests shrink it so a failed start does not wait
/// seconds.
#[derive(Debug, Clone, Copy)]
struct TgProxyReadiness {
    attempts: usize,
    interval: Duration,
}

impl Default for TgProxyReadiness {
    fn default() -> Self {
        Self {
            attempts: TG_PROXY_READY_ATTEMPTS,
            interval: TG_PROXY_READY_INTERVAL,
        }
    }
}

/// `curl`/`ping` paths used by diagnostics. `None` means "resolve from
/// `PATH` on every probe", the Python behaviour; tests inject fixed paths so
/// the verdict never depends on the host.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ProbeTools {
    pub curl: Option<PathBuf>,
    pub ping: Option<PathBuf>,
}

pub struct Supervisor {
    pub paths: AppPaths,
    pub settings: SettingsStore,
    pub platform: Box<dyn PlatformSystem>,
    states: HashMap<String, ComponentState>,
    children: HashMap<String, ChildHandle>,
    current_zapret_runtime: Option<PathBuf>,
    app_started_services: HashSet<String>,
    tg_proxy_readiness: TgProxyReadiness,
    diagnostic_override: bool,
    diagnostic_apply_routing: bool,
    probe_runner: Arc<dyn ProbeRunner>,
    probe_tools: Option<ProbeTools>,
    ws_session_mode: Option<String>,
    last_routing_report: Value,
    /// Warnings from the last `winws2`/`nfqws2` command compilation. Smart
    /// diagnostics use them to detect lost Windows-only arguments.
    pub(crate) last_engine_warnings: Vec<String>,
    /// User-facing explanation when a degraded Windows strategy was skipped on
    /// Linux and the supervisor auto-switched to a clean one (or refused to
    /// start when none exists).
    last_strategy_warning: Option<String>,
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    privileged_pid: Option<u32>,
    /// Error from restoring host networking state at startup, exposed through
    /// the `network_status` action instead of being hidden.
    network_restore_error: Option<String>,
}

impl Drop for Supervisor {
    fn drop(&mut self) {
        // Clean app shutdown restores DNS/routes/PF changes left by this run.
        // Platforms without host networking configuration return Ok(()) here.
        let _ = self.platform.cleanup_network_state();
    }
}

#[cfg(target_os = "linux")]
fn detect_host_install_method(
    install_root: &Path,
    executable: &Path,
    env_format: &str,
    env_aur: bool,
) -> zen_core::install::InstallMethod {
    zen_platform::linux::install::detect_install_method(
        install_root,
        executable,
        env_format,
        env_aur,
    )
}

/// Non-Linux builds classify a requested Linux root from the environment only;
/// the running platform is never `linux` there, so this is a test hook.
#[cfg(not(target_os = "linux"))]
fn detect_host_install_method(
    _install_root: &Path,
    _executable: &Path,
    env_format: &str,
    env_aur: bool,
) -> zen_core::install::InstallMethod {
    use zen_core::install::InstallMethod;
    if env_aur {
        return InstallMethod::LinuxAur;
    }
    InstallMethod::parse(env_format)
        .filter(|method| method.is_linux())
        .unwrap_or(InstallMethod::LinuxTarGz)
}

fn host_target_arch() -> zen_core::install::TargetArch {
    zen_core::install::TargetArch::parse(std::env::consts::ARCH)
        .unwrap_or(zen_core::install::TargetArch::X86_64)
}

#[cfg(target_os = "linux")]
fn host_aur_package(install_root: &Path) -> String {
    zen_platform::linux::install::aur_package_name(install_root).unwrap_or_default()
}

#[cfg(not(target_os = "linux"))]
fn host_aur_package(_install_root: &Path) -> String {
    std::env::var("ZAPRET_ZEN_AUR_PACKAGE").unwrap_or_default()
}

impl Supervisor {
    pub fn new(paths: AppPaths) -> Result<Self, ActionError> {
        let command_log = paths.logs_dir.join(CAPTURE_LOG);
        Self::with_platform(paths, zen_platform::system_with_command_log(command_log))
    }

    /// Inject the platform implementation. Production code uses [`Self::new`];
    /// tests pass a fake to drive the state machine without touching the host.
    pub fn with_platform(
        paths: AppPaths,
        platform: Box<dyn PlatformSystem>,
    ) -> Result<Self, ActionError> {
        paths.ensure_layout()?;
        let settings = SettingsStore::open(paths.settings_path())?;
        let network_restore_error = platform
            .restore_pending_network_state()
            .err()
            .map(|error| error.to_string());
        Ok(Self {
            paths,
            settings,
            platform,
            states: HashMap::new(),
            children: HashMap::new(),
            current_zapret_runtime: None,
            app_started_services: HashSet::new(),
            tg_proxy_readiness: TgProxyReadiness::default(),
            diagnostic_override: false,
            diagnostic_apply_routing: false,
            probe_runner: Arc::new(SystemRunner),
            probe_tools: None,
            ws_session_mode: None,
            last_routing_report: json!({
                "applied": [],
                "skipped": [],
                "warnings": [],
            }),
            last_engine_warnings: Vec::new(),
            last_strategy_warning: None,
            privileged_pid: None,
            network_restore_error,
        })
    }

    /// Startup networking restore failure, if any (surfaced by `network_status`).
    pub fn startup_network_error(&self) -> Option<&str> {
        self.network_restore_error.as_deref()
    }

    /// Re-read `settings.json` so changes made by another writer (the Python
    /// UI through PyO3) are seen before the supervisor acts on them.
    pub(crate) fn reload_settings(&mut self) -> Result<(), ActionError> {
        self.settings
            .reload()
            .map_err(|error| ActionError::new(error.to_string()))
    }

    pub fn components(&self) -> Vec<ComponentDefinition> {
        let mut components = load_components(&self.paths.components_path());
        let settings = self.settings.get();
        for component in &mut components {
            component.enabled = settings
                .enabled_component_ids
                .iter()
                .any(|id| id == &component.id);
            component.autostart = settings
                .autostart_component_ids
                .iter()
                .any(|id| id == &component.id);
        }
        components
    }

    pub fn states(&self) -> Vec<ComponentState> {
        let mut states: Vec<ComponentState> = self
            .components()
            .into_iter()
            .map(|component| {
                self.states
                    .get(&component.id)
                    .cloned()
                    .unwrap_or_else(|| ComponentState::stopped(component.id))
            })
            .collect();
        // A sidecar can be asked to start a component before components.json
        // exists (for example the dedicated TG supervisor). Keep those states
        // visible so `list_components` still reports them.
        let known: std::collections::HashSet<String> = states
            .iter()
            .map(|state| state.component_id.clone())
            .collect();
        for (component_id, state) in &self.states {
            if !known.contains(component_id) {
                states.push(state.clone());
            }
        }
        // Reflect processes that died on their own.
        for state in &mut states {
            if !state.is_running() {
                continue;
            }
            let alive = if state.component_id == ZAPRET {
                // A helper-started engine is owned by `zapret-zen-privileged`,
                // so there is no ChildHandle here; trust its recorded pid.
                match self.privileged_pid {
                    Some(pid) => pid_alive(pid),
                    None => self
                        .children
                        .get(&state.component_id)
                        .map(|child| self.platform.is_alive(child))
                        .unwrap_or(false),
                }
            } else {
                self.children
                    .get(&state.component_id)
                    .map(|child| self.platform.is_alive(child))
                    .unwrap_or(false)
            };
            if !alive {
                state.status = STATUS_STOPPED.into();
                state.pid = None;
            }
        }
        states
    }

    pub fn state(&self, component_id: &str) -> ComponentState {
        self.states()
            .into_iter()
            .find(|state| state.component_id == component_id)
            .unwrap_or_else(|| ComponentState::stopped(component_id))
    }

    /// Session snapshot consumed by the UI bridge (`backend_worker._snapshot`).
    pub fn snapshot(&self) -> Value {
        let settings = self.settings.get();
        json!({
            "components": self.components(),
            "states": self.states(),
            "settings": settings.ui_snapshot(),
            "routing_report": self.last_routing_report,
            "strategy_warning": self.last_strategy_warning,
            "core": {
                "version": zen_core::CORE_VERSION,
                "protocol": crate::PROTOCOL_VERSION,
                "platform": self.platform.name(),
                "elevated": self.platform.is_elevated(),
            },
        })
    }

    /// `backend_worker._handle_apply_settings`: merge the payload into the
    /// settings store, then stop/restart what the change affects.
    ///
    /// The DNS manager is still a Python/Windows component; a DNS change while
    /// it runs is refused explicitly instead of leaving it stale.
    pub fn apply_settings(&mut self, payload: &Value) -> Result<Value, ActionError> {
        self.reload_settings()?;
        let client_revision = payload
            .get("client_revision")
            .and_then(|value| {
                value
                    .as_i64()
                    .or_else(|| value.as_str().and_then(|text| text.trim().parse().ok()))
            })
            .unwrap_or(0);
        let before = self.settings.get().clone();
        let mut values = self.settings.values().clone();
        if let Some(object) = payload.as_object() {
            for (key, value) in object {
                if key != "client_revision" {
                    values.insert(key.clone(), value.clone());
                }
            }
        }
        let mut next = AppSettings::from_values(&values);
        next.normalize();
        if before.routing_rules != next.routing_rules
            && !payload
                .as_object()
                .is_some_and(|object| object.contains_key("routing_revision"))
        {
            next.routing_revision = before.routing_revision.saturating_add(1);
        }
        let zapret_changed = (
            &before.zapret_ipset_mode,
            &before.zapret_game_filter_mode,
            &before.zapret_udp_exclude_ports,
            &before.selected_zapret_general,
            &before.youtube_ws_mode,
            &before.routing_rules,
            &before.selected_service_ids,
        ) != (
            &next.zapret_ipset_mode,
            &next.zapret_game_filter_mode,
            &next.zapret_udp_exclude_ports,
            &next.selected_zapret_general,
            &next.youtube_ws_mode,
            &next.routing_rules,
            &next.selected_service_ids,
        );
        let tg_changed = (
            &before.tg_proxy_host,
            before.tg_proxy_port,
            &before.tg_proxy_secret,
            &before.tg_proxy_dc_ip,
            before.tg_proxy_cfproxy_enabled,
            before.tg_proxy_cfproxy_priority,
            &before.tg_proxy_cfproxy_domain,
            &before.tg_proxy_fake_tls_domain,
            before.tg_proxy_buf_kb,
            before.tg_proxy_pool_size,
        ) != (
            &next.tg_proxy_host,
            next.tg_proxy_port,
            &next.tg_proxy_secret,
            &next.tg_proxy_dc_ip,
            next.tg_proxy_cfproxy_enabled,
            next.tg_proxy_cfproxy_priority,
            &next.tg_proxy_cfproxy_domain,
            &next.tg_proxy_fake_tls_domain,
            next.tg_proxy_buf_kb,
            next.tg_proxy_pool_size,
        );
        let dns_changed = (
            &before.selected_dns_preset,
            before.dns_custom_server,
            &before.dns_custom_doh,
        ) != (
            &next.selected_dns_preset,
            next.dns_custom_server,
            &next.dns_custom_doh,
        );
        let dns_running = self.state(DNS_MANAGER).is_running();
        if dns_changed && dns_running {
            return Err(ActionError::new(
                "DNS settings changed while dns-manager is running; the Rust supervisor cannot restart the DNS manager yet",
            ));
        }

        let zapret_was_running = self.state(ZAPRET).is_running();
        let tg_was_running = self.state(TG_WS_PROXY).is_running();
        if zapret_changed && zapret_was_running {
            self.stop(ZAPRET)?;
        }

        let theme_changed = before.theme != next.theme;
        let language_changed = before.language != next.language;
        let autostart_changed = before.autostart_windows != next.autostart_windows;
        let quic_changed = before.zapret_block_quic != next.zapret_block_quic;
        let quic_after = next.zapret_block_quic;
        self.settings.update(|settings| *settings = next)?;

        if tg_changed && tg_was_running {
            let _ = self.stop(TG_WS_PROXY);
            let _ = self.start(TG_WS_PROXY);
        }
        let mut zapret_restarted = false;
        if zapret_changed {
            self.rebuild_runtime()?;
            if zapret_was_running {
                zapret_restarted = self.start(ZAPRET)?.is_running();
            }
        }
        if quic_changed {
            self.set_quic_blocked(quic_after);
        }
        let mut snapshot = self.snapshot();
        snapshot["theme_changed"] = json!(theme_changed);
        snapshot["language_changed"] = json!(language_changed);
        snapshot["autostart_changed"] = json!(autostart_changed);
        snapshot["client_revision"] = json!(client_revision);
        snapshot["zapret_restarted"] = json!(zapret_restarted);
        Ok(snapshot)
    }

    /// Rebuild the visible runtime without launching the engine
    /// (`_finish_zapret_reconfiguration` with `restart=false`).
    pub fn rebuild_runtime(&mut self) -> Result<(), ActionError> {
        self.reload_settings()?;
        let capabilities = self.platform.capabilities();
        let runtime_pack = capabilities.runtime_pack;
        let Some(option) = self.resolve_selected_general() else {
            return Ok(());
        };
        let selection = PrepareSelection {
            bundle_root: option
                .path
                .parent()
                .map(Path::to_path_buf)
                .unwrap_or_else(|| self.paths.zapret_runtime(runtime_pack)),
            bundle_id: option.bundle_id.clone(),
            script_name: option.name.clone(),
            service_ids: self.settings.get().selected_service_ids.clone(),
        };
        let cache_root = self.platform.runtime_cache_root()?;
        let protected_runtime = self.current_zapret_runtime.clone();
        let plan = runtime::prepare_runtime_with_layout_protected(
            &self.paths,
            &selection,
            runtime_pack,
            cache_root.as_deref(),
            protected_runtime.as_deref(),
        )
        .map_err(|error| ActionError::new(error.to_string()))?;
        let active_root = plan.active_root;
        let hosts_entries = plan.hosts_entries;
        self.platform.prepare_runtime_directory(&active_root)?;
        self.prepare_runtime_switches(&active_root)?;
        self.ensure_zapret_user_lists(&active_root.join("lists"))?;
        self.materialize_visible_runtime(&active_root)?;
        let _ = self.apply_system_hosts_entries(&hosts_entries);
        // Rebuilding refreshes the visible runtime snapshot only. The active
        // runtime directory remains owned by a running engine (if any);
        // `current_zapret_runtime` must never point at a tree no process is
        // using. A freshly generated, unowned tree is removed after the
        // snapshot was materialized.
        if protected_runtime.as_deref() != Some(active_root.as_path()) {
            let _ = std::fs::remove_dir_all(&active_root);
        }
        self.log_lifecycle(format!(
            "runtime rebuilt strategy={} bundle={} visible={}",
            option.id,
            option.bundle_id,
            self.paths.merged_runtime_dir.join("zapret").display()
        ));
        Ok(())
    }

    /// Rebuild the merged lists and ask a running engine to reload them in
    /// place: `SIGHUP` for `nfqws2`, `--wn-signal=hup:<pid>` for `winws2`.
    ///
    /// The engine keeps running; only the list files in its active runtime
    /// directory are replaced and the engine re-reads them. Returns `Ok(false)`
    /// when Zapret is not running (the caller then only refreshes the visible
    /// runtime for the next start).
    pub fn reload_running_engine_lists(&mut self) -> Result<bool, ActionError> {
        if !self.state(ZAPRET).is_running() {
            return Ok(false);
        }
        let Some(active_root) = self.current_zapret_runtime.clone() else {
            return Ok(false);
        };
        if !active_root.is_dir() {
            return Ok(false);
        }
        let capabilities = self.platform.capabilities();
        let runtime_pack = capabilities.runtime_pack;
        let Some(option) = self.resolve_selected_general() else {
            return Ok(false);
        };
        let selection = PrepareSelection {
            bundle_root: option
                .path
                .parent()
                .map(Path::to_path_buf)
                .unwrap_or_else(|| self.paths.zapret_runtime(runtime_pack)),
            bundle_id: option.bundle_id.clone(),
            script_name: option.name.clone(),
            service_ids: self.settings.get().selected_service_ids.clone(),
        };
        let cache_root = self.platform.runtime_cache_root()?;
        let plan = runtime::prepare_runtime_with_layout_protected(
            &self.paths,
            &selection,
            runtime_pack,
            cache_root.as_deref(),
            Some(active_root.as_path()),
        )
        .map_err(|error| ActionError::new(error.to_string()))?;
        // Replace the list files of the running runtime. The engine binary,
        // scripts and Lua files stay untouched.
        runtime::copy_tree_filtered(&plan.active_root.join("lists"), &active_root.join("lists"))
            .map_err(|error| ActionError::new(error.to_string()))?;
        if plan.active_root != active_root {
            let _ = std::fs::remove_dir_all(&plan.active_root);
        }
        let pid = self
            .children
            .get(ZAPRET)
            .map(|handle| handle.pid)
            .or_else(|| self.state(ZAPRET).pid)
            .ok_or_else(|| ActionError::new("running engine has no pid"))?;
        let engine = active_root.join("bin").join(capabilities.engine);
        self.platform
            .reload_engine(&ChildHandle { pid }, &engine)
            .map_err(|error| ActionError::new(error.to_string()))?;
        self.log_lifecycle(format!(
            "engine lists reloaded pid={} active_root={}",
            pid,
            active_root.display()
        ));
        Ok(true)
    }

    /// `StorageManager._detect_tgws_version`.
    pub fn detect_tgws_version(&self) -> String {
        let root = self.paths.runtime_dir.join("tg-ws-proxy");
        if let Some(text) = read_text_lossy(&root.join("proxy").join("__init__.py")) {
            for line in text.lines() {
                let line = line.trim();
                if line.starts_with("__version__") && line.contains('=') {
                    let value = line
                        .split_once('=')
                        .map(|(_, value)| value)
                        .unwrap_or("")
                        .trim()
                        .trim_matches('"')
                        .trim_matches('\'');
                    if !value.is_empty() {
                        return value.to_string();
                    }
                }
            }
        }
        if let Some(text) = read_text_lossy(&root.join("pyproject.toml")) {
            for line in text.lines() {
                let line = line.trim();
                if line.starts_with("version") && line.contains('=') {
                    let value = line
                        .split_once('=')
                        .map(|(_, value)| value)
                        .unwrap_or("")
                        .trim()
                        .trim_matches('"')
                        .trim_matches('\'');
                    if !value.is_empty() {
                        return value.to_string();
                    }
                }
            }
        }
        "unknown".to_string()
    }

    /// `StorageManager._detect_zapret_version`.
    pub fn detect_zapret_version(&self) -> String {
        let root = self
            .paths
            .zapret_runtime(self.platform.capabilities().runtime_pack);
        if let Some(text) = read_text_lossy(&root.join("service.bat")) {
            for line in text.lines() {
                if !line.contains("LOCAL_VERSION") {
                    continue;
                }
                let value = line
                    .split_once('=')
                    .map(|(_, value)| value)
                    .unwrap_or("")
                    .replace("set", "")
                    .replace("LOCAL_VERSION", "")
                    .replace('=', "")
                    .trim()
                    .trim_matches('"')
                    .to_string();
                if !value.is_empty() {
                    return value;
                }
            }
        }
        if let Some(text) = read_text_lossy(&root.join(".service").join("version.txt")) {
            let value = text.trim().trim_start_matches('v').to_string();
            if !value.is_empty() {
                return value;
            }
        }
        "unknown".to_string()
    }

    fn fetch_latest_release_version(repository: &str) -> Option<String> {
        let client = HttpClient::system().ok()?;
        let payload = client
            .get_json(&format!(
                "https://api.github.com/repos/{repository}/releases/latest"
            ))
            .ok()?;
        let raw = payload
            .get("tag_name")
            .or_else(|| payload.get("name"))
            .map(python_str)
            .unwrap_or_default();
        let version = raw.trim().trim_start_matches('v').to_string();
        (!version.is_empty()).then_some(version)
    }

    /// `ProcessManager.check_component_updates` (network failures are skipped,
    /// exactly like Python).
    pub fn check_component_updates(&self) -> Value {
        let mut updates = serde_json::Map::new();
        if self.platform.name() != "linux" {
            if let Some(latest) =
                Self::fetch_latest_release_version("Flowseal/zapret-discord-youtube")
            {
                let current = self.detect_zapret_version();
                if !latest.is_empty()
                    && current != "unknown"
                    && !current.is_empty()
                    && latest != current
                {
                    updates.insert(
                        "zapret".into(),
                        json!({
                            "latest_version": latest,
                            "current_version": current,
                            "component_name": "Zapret",
                        }),
                    );
                }
            }
        }
        if let Some(latest) = Self::fetch_latest_release_version("Flowseal/tg-ws-proxy") {
            let current = self.detect_tgws_version();
            if !latest.is_empty()
                && current != "unknown"
                && !current.is_empty()
                && latest != current
            {
                updates.insert(
                    "tg_ws_proxy".into(),
                    json!({
                        "latest_version": latest,
                        "current_version": current,
                        "component_name": "TG WS Proxy",
                    }),
                );
            }
        }
        Value::Object(updates)
    }

    /// `UpdatesManager` installation context (`app_update_context`).
    ///
    /// Mirrors `detect_install_context`: the method comes from the package
    /// markers/owner databases, elevation from `pkexec` and the current UID,
    /// and writability from a short create/delete probe.
    /// Package classification used by both the update context and the check.
    pub fn host_install_method(&self) -> zen_core::install::InstallMethod {
        use zen_core::install::InstallMethod;
        if self.platform.name() != "linux" {
            return InstallMethod::Windows;
        }
        let install_root = &self.paths.install_root;
        let executable =
            std::env::current_exe().unwrap_or_else(|_| install_root.join("zapret-zen"));
        let mut env_format = std::env::var("ZAPRET_ZEN_PACKAGE_FORMAT").unwrap_or_default();
        if env_format.trim().is_empty()
            && matches!(
                std::env::var("ZAPRET_ZEN_APPIMAGE")
                    .unwrap_or_default()
                    .trim()
                    .to_ascii_lowercase()
                    .as_str(),
                "1" | "true" | "yes" | "on"
            )
        {
            env_format = "appimage".to_string();
        }
        let env_aur = matches!(
            std::env::var("ZAPRET_ZEN_AUR_INSTALL")
                .unwrap_or_default()
                .trim()
                .to_ascii_lowercase()
                .as_str(),
            "1" | "true" | "yes" | "on"
        );
        detect_host_install_method(install_root, &executable, &env_format, env_aur)
    }

    pub fn app_update_context(&self) -> Value {
        use zen_core::install::{self, InstallMethod};

        let platform = self.platform.name();
        let install_root = self.paths.install_root.clone();
        let executable =
            std::env::current_exe().unwrap_or_else(|_| install_root.join("zapret-zen"));
        let method = self.host_install_method();
        let aur_package = if method == InstallMethod::LinuxAur {
            host_aur_package(&install_root)
        } else {
            String::new()
        };
        let elevation_tool = zen_platform::probe::find_program("pkexec")
            .map(|path| path.to_string_lossy().into_owned())
            .unwrap_or_default();
        let is_elevated = self.platform.is_elevated();
        let install_root_writable = zen_platform::probe::dir_is_writable(&install_root)
            && install_root
                .parent()
                .is_none_or(zen_platform::probe::dir_is_writable);
        let reason = if method == InstallMethod::LinuxAur {
            format!(
                "Zapret-Zen is installed from the AUR ({}) and is upgraded by the system package manager. Run `yay -Syu` or `paru -Syu`.",
                if aur_package.is_empty() {
                    "AUR package"
                } else {
                    aur_package.as_str()
                }
            )
        } else if matches!(method, InstallMethod::LinuxDeb | InstallMethod::LinuxRpm)
            && elevation_tool.is_empty()
            && !is_elevated
        {
            "Installing the downloaded package requires polkit (`pkexec`), which was not found. Install polkit or update through the system package manager.".to_string()
        } else {
            String::new()
        };
        let arch = host_target_arch();
        install::app_update_context(&install::UpdateContextInput {
            method,
            arch,
            platform,
            install_root: &install_root.to_string_lossy(),
            executable: &executable.to_string_lossy(),
            aur_package: &aur_package,
            elevation_tool: &elevation_tool,
            is_elevated,
            install_root_writable,
            reason: &reason,
        })
    }

    /// Latest tg-ws-proxy release: `(tag, zipball_url)`.
    fn fetch_latest_tgws_release(&self) -> Option<(String, String)> {
        let client = HttpClient::system().ok()?;
        let payload = client
            .get_json("https://api.github.com/repos/Flowseal/tg-ws-proxy/releases/latest")
            .ok()?;
        let tag = payload
            .get("tag_name")
            .or_else(|| payload.get("name"))
            .map(python_str)
            .unwrap_or_default()
            .trim()
            .trim_start_matches('v')
            .to_string();
        let source = payload
            .get("zipball_url")
            .map(python_str)
            .filter(|url| !url.trim().is_empty())
            .unwrap_or_else(|| {
                "https://codeload.github.com/Flowseal/tg-ws-proxy/zip/refs/heads/main".to_string()
            });
        Some((tag, source))
    }

    fn find_extracted_tgws_root(root: &Path) -> Option<PathBuf> {
        if root.join("proxy").join("tg_ws_proxy.py").is_file() {
            return Some(root.to_path_buf());
        }
        if let Ok(entries) = std::fs::read_dir(root) {
            let mut dirs: Vec<PathBuf> = entries
                .flatten()
                .map(|entry| entry.path())
                .filter(|path| path.is_dir())
                .collect();
            dirs.sort();
            for dir in &dirs {
                if dir.join("proxy").join("tg_ws_proxy.py").is_file() {
                    return Some(dir.clone());
                }
            }
            for dir in dirs {
                if let Some(found) = Self::find_extracted_tgws_root(&dir) {
                    return Some(found);
                }
            }
        }
        None
    }

    fn mark_executables(root: &Path) {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            if let Ok(entries) = std::fs::read_dir(root) {
                for entry in entries.flatten() {
                    let path = entry.path();
                    if path.is_dir() {
                        Self::mark_executables(&path);
                        continue;
                    }
                    let name = path
                        .file_name()
                        .and_then(|name| name.to_str())
                        .unwrap_or("");
                    let extension = path
                        .extension()
                        .and_then(|value| value.to_str())
                        .unwrap_or("");
                    if name != "nfqws2" && extension != "sh" && extension != "py" {
                        continue;
                    }
                    if let Ok(metadata) = std::fs::metadata(&path) {
                        let mode = metadata.permissions().mode();
                        let _ = std::fs::set_permissions(
                            &path,
                            std::fs::Permissions::from_mode(mode | 0o111),
                        );
                    }
                }
            }
        }
        #[cfg(not(unix))]
        {
            let _ = root;
        }
    }

    /// `probe_tg_ws_proxy_worker`: start the shipped rs binary on a free port
    /// and wait for the listener. Source layouts without a binary pass.
    fn probe_tg_ws_proxy_runtime(root: &Path) -> (bool, String) {
        let mut binary = None;
        for name in ["tg-ws-proxy-rs.exe", "tg-ws-proxy-rs"] {
            let candidate = root.join(name);
            if candidate.is_file() {
                binary = Some(candidate);
                break;
            }
        }
        let Some(binary) = binary else {
            return (true, String::new());
        };
        let listener = match std::net::TcpListener::bind("127.0.0.1:0") {
            Ok(listener) => listener,
            Err(error) => {
                return (
                    false,
                    format!("Could not reserve a local port for the probe: {error}"),
                );
            }
        };
        let port = match listener.local_addr() {
            Ok(address) => address.port(),
            Err(error) => return (false, format!("Could not read the probe port: {error}")),
        };
        drop(listener);
        let secret = format!(
            "{:016x}{:016x}",
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|value| value.as_nanos() as u64)
                .unwrap_or(0),
            std::process::id()
        );
        let mut child = match std::process::Command::new(&binary)
            .args([
                "--host",
                "127.0.0.1",
                "--port",
                &port.to_string(),
                "--secret",
                &secret,
            ])
            .current_dir(root)
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .spawn()
        {
            Ok(child) => child,
            Err(error) => {
                return (
                    false,
                    format!("tg-ws-proxy-rs probe did not launch: {error}"),
                );
            }
        };
        for _ in 0..24 {
            if let Ok(Some(status)) = child.try_wait() {
                return (
                    false,
                    format!("tg-ws-proxy-rs probe exited with code {:?}.", status.code()),
                );
            }
            if is_port_listening("127.0.0.1", port, Duration::from_millis(200)) {
                let _ = child.kill();
                let _ = child.wait();
                return (true, String::new());
            }
            std::thread::sleep(Duration::from_millis(250));
        }
        let _ = child.kill();
        let _ = child.wait();
        (
            false,
            format!("tg-ws-proxy-rs probe did not open port {port}."),
        )
    }

    fn fetch_latest_zapret_release(&self) -> Option<(String, Vec<Value>, String)> {
        let client = HttpClient::system().ok()?;
        let payload = client
            .get_json(
                "https://api.github.com/repos/Flowseal/zapret-discord-youtube/releases/latest",
            )
            .ok()?;
        let version = payload
            .get("tag_name")
            .or_else(|| payload.get("name"))
            .map(python_str)
            .unwrap_or_default()
            .trim()
            .trim_start_matches('v')
            .to_string();
        let assets = payload
            .get("assets")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let zipball = payload
            .get("zipball_url")
            .map(python_str)
            .unwrap_or_default();
        Some((version, assets, zipball))
    }

    fn zapret_asset_rank(name: &str, version: &str) -> i32 {
        let lowered = name.to_ascii_lowercase();
        if !lowered.ends_with(".zip") {
            return -1;
        }
        let expected = if version.is_empty() {
            String::new()
        } else {
            format!(
                "zapret-discord-youtube-{}.zip",
                version.to_ascii_lowercase()
            )
        };
        if !expected.is_empty() && lowered == expected {
            return 0;
        }
        if lowered.contains("-latest.zip") {
            return 1;
        }
        2
    }

    fn find_extracted_zapret_root(&self, root: &Path) -> Option<PathBuf> {
        let engine = self.platform.capabilities().engine;
        let looks_like_core = |candidate: &Path| {
            candidate.join("bin").is_dir()
                && (candidate.join("bin").join(engine).is_file()
                    || candidate.join("lua").join("zapret-lib.lua").is_file())
        };
        if looks_like_core(root) {
            return Some(root.to_path_buf());
        }
        if let Ok(entries) = std::fs::read_dir(root) {
            let mut dirs: Vec<PathBuf> = entries
                .flatten()
                .map(|entry| entry.path())
                .filter(|path| path.is_dir())
                .collect();
            dirs.sort();
            for dir in &dirs {
                if looks_like_core(dir) {
                    return Some(dir.clone());
                }
            }
            for dir in dirs {
                if let Some(found) = self.find_extracted_zapret_root(&dir) {
                    return Some(found);
                }
            }
        }
        None
    }

    fn patch_zapret_local_version(runtime_root: &Path, version: &str) {
        let version_file = runtime_root.join(".service").join("version.txt");
        if version_file.is_file() {
            let _ = std::fs::write(&version_file, format!("{version}\n"));
        }
        let service_bat = runtime_root.join("service.bat");
        let Some(content) = read_text_lossy(&service_bat) else {
            return;
        };
        let mut changed = false;
        let updated: Vec<String> = content
            .lines()
            .map(|line| {
                let lowered = line.to_ascii_lowercase();
                if !lowered.contains("local_version") || !line.contains('=') {
                    return line.to_string();
                }
                let Some((prefix, _)) = line.split_once('=') else {
                    return line.to_string();
                };
                let quote = line.trim_end().ends_with('"');
                let value = if quote {
                    format!("{prefix}=\"{version}\"")
                } else {
                    format!("{prefix}={version}")
                };
                changed = true;
                value
            })
            .collect();
        if changed {
            let _ = std::fs::write(&service_bat, updated.join("\n") + "\n");
        }
    }

    /// `RuntimeUpdateManager.update_zapret_runtime` (Linux is package-managed).
    pub fn update_zapret_runtime(&mut self) -> Result<Value, ActionError> {
        if self.platform.name() == "linux" {
            return Ok(json!({
                "status": "unsupported",
                "error": "На Linux движок nfqws2 собирается из исходников zapret2. Обновите пакет zapret-zen (AUR/deb/rpm), а не Windows-архив.",
            }));
        }
        let (latest, assets, zipball) = self
            .fetch_latest_zapret_release()
            .ok_or_else(|| ActionError::new("No zapret archive URL found"))?;
        let current = self.detect_zapret_version();
        if !latest.is_empty() && current == latest {
            return Ok(json!({"status": "up-to-date", "version": current}));
        }
        let mut candidates: Vec<(String, String)> = Vec::new();
        let mut ranked: Vec<(i32, usize, String, String)> = Vec::new();
        for (index, asset) in assets.iter().enumerate() {
            let name = asset.get("name").map(python_str).unwrap_or_default();
            let url = asset
                .get("browser_download_url")
                .map(python_str)
                .unwrap_or_default();
            let rank = Self::zapret_asset_rank(&name, &latest);
            if rank >= 0 && !url.is_empty() {
                ranked.push((rank, index, url, name));
            }
        }
        ranked.sort_by_key(|(rank, index, _, _)| (*rank, *index));
        if let Some((_, _, url, name)) = ranked.into_iter().next() {
            candidates.push((
                url,
                if name.is_empty() {
                    "zapret-release.zip".into()
                } else {
                    name
                },
            ));
        }
        if !zipball.is_empty() {
            candidates.push((zipball, "zapret-source.zip".to_string()));
        }
        if candidates.is_empty() {
            return Ok(json!({"status": "error", "error": "No zapret archive URL found"}));
        }

        let temp_root = self
            .paths
            .cache_dir
            .join(format!("zapret-update-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&temp_root);
        std::fs::create_dir_all(&temp_root)?;
        let result = (|| -> Result<Value, ActionError> {
            let client =
                HttpClient::system().map_err(|error| ActionError::new(error.to_string()))?;
            let mut source_root = None;
            let mut last_error = String::new();
            for (index, (url, name)) in candidates.iter().enumerate() {
                let archive = temp_root.join(format!(
                    "{index}_{}",
                    Path::new(name)
                        .file_name()
                        .map(|name| name.to_string_lossy().into_owned())
                        .unwrap_or_else(|| "zapret.zip".to_string())
                ));
                let extract_root = temp_root.join(format!("extract_{index}"));
                if client.download(url, &archive).is_err() {
                    last_error = format!("download failed: {url}");
                    continue;
                }
                if zen_platform::archive::extract_zip(&archive, &extract_root).is_err() {
                    last_error = format!("Invalid zapret archive structure: {name}");
                    continue;
                }
                Self::mark_executables(&extract_root);
                if let Some(found) = self.find_extracted_zapret_root(&extract_root) {
                    source_root = Some(found);
                    break;
                }
                last_error = format!("Invalid zapret archive structure: {name}");
            }
            let Some(source_root) = source_root else {
                return Ok(json!({
                    "status": "error",
                    "error": if last_error.is_empty() {
                        "Invalid zapret archive".to_string()
                    } else {
                        last_error
                    },
                }));
            };

            let runtime_root = self
                .paths
                .zapret_runtime(self.platform.capabilities().runtime_pack);
            let was_running = self.state(ZAPRET).is_running();
            if was_running {
                let _ = self.stop(ZAPRET);
            }

            let preserved_files: Vec<(String, Vec<u8>)> = [
                "utils/game_filter.enabled",
                "utils/youtube_ws.enabled",
                "utils/check_updates.enabled",
            ]
            .iter()
            .filter_map(|relative| {
                std::fs::read(runtime_root.join(relative))
                    .ok()
                    .map(|data| ((*relative).to_string(), data))
            })
            .collect();
            let mut preserved_lists: Vec<(String, Vec<u8>)> = Vec::new();
            if let Ok(entries) = std::fs::read_dir(runtime_root.join("lists")) {
                for entry in entries.flatten() {
                    let name = entry.file_name().to_string_lossy().into_owned();
                    if !name.ends_with("-user.txt") {
                        continue;
                    }
                    if let Ok(data) = std::fs::read(entry.path()) {
                        preserved_lists.push((name, data));
                    }
                }
            }

            if runtime_root.exists() {
                self.backup_directory(&runtime_root, "pre-update-zapret")?;
                std::fs::remove_dir_all(&runtime_root)?;
            }
            copy_directory(&source_root, &runtime_root)?;
            for (relative, data) in &preserved_files {
                let target = runtime_root.join(relative);
                if let Some(parent) = target.parent() {
                    let _ = std::fs::create_dir_all(parent);
                }
                let _ = std::fs::write(target, data);
            }
            for (name, data) in &preserved_lists {
                let _ = std::fs::write(runtime_root.join("lists").join(name), data);
            }
            let ws_mode = self.youtube_ws_mode();
            if !ws_mode.is_empty() {
                let _ = ensure_youtube_ws_file(
                    &runtime_root.join("utils").join(YOUTUBE_WS_FILENAME),
                    &ws_mode,
                );
            }
            if !latest.is_empty() {
                Self::patch_zapret_local_version(&runtime_root, &latest);
            }
            self.rebuild_runtime()?;
            if was_running {
                let _ = self.start(ZAPRET);
            }
            Ok(json!({
                "status": "updated",
                "version": if latest.is_empty() { current } else { latest },
            }))
        })();
        let _ = std::fs::remove_dir_all(&temp_root);
        result
    }

    /// `RuntimeUpdateManager.update_tg_ws_proxy_runtime`.
    pub fn update_tg_ws_proxy_runtime(&mut self) -> Result<Value, ActionError> {
        let (latest, source_url) = self
            .fetch_latest_tgws_release()
            .ok_or_else(|| ActionError::new("No tg-ws-proxy source archive found"))?;
        let current = self.detect_tgws_version();
        if !latest.is_empty() && current == latest {
            return Ok(json!({"status": "up-to-date", "version": current}));
        }
        let temp_root = self
            .paths
            .cache_dir
            .join(format!("tgws-update-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&temp_root);
        std::fs::create_dir_all(&temp_root)?;
        let result = (|| -> Result<Value, ActionError> {
            let client =
                HttpClient::system().map_err(|error| ActionError::new(error.to_string()))?;
            let archive = temp_root.join("tg-ws-proxy.zip");
            client
                .download(&source_url, &archive)
                .map_err(|error| ActionError::new(error.to_string()))?;
            let extract_root = temp_root.join("extract");
            zen_platform::archive::extract_zip(&archive, &extract_root)
                .map_err(|error| ActionError::new(error.to_string()))?;
            let source_root = Self::find_extracted_tgws_root(&extract_root)
                .ok_or_else(|| ActionError::new("Invalid tg-ws-proxy archive structure"))?;
            Self::mark_executables(&source_root);

            let runtime_root = self.paths.runtime_dir.join("tg-ws-proxy");
            let was_running = self.state(TG_WS_PROXY).is_running();
            if was_running {
                let _ = self.stop(TG_WS_PROXY);
            }
            let backup = if runtime_root.exists() {
                Some(self.backup_directory(&runtime_root, "pre-update-tgws")?)
            } else {
                None
            };
            if runtime_root.exists() {
                std::fs::remove_dir_all(&runtime_root)?;
            }
            copy_directory(&source_root, &runtime_root)?;
            let (probe_ok, probe_error) = Self::probe_tg_ws_proxy_runtime(&runtime_root);
            if !probe_ok {
                if let Some(backup) = &backup {
                    let _ = std::fs::remove_dir_all(&runtime_root);
                    let source = backup.join("tg-ws-proxy");
                    if source.is_dir() {
                        copy_directory(&source, &runtime_root)?;
                    }
                    if was_running {
                        let _ = self.start(TG_WS_PROXY);
                    }
                    return Ok(json!({
                        "status": "rolled-back",
                        "version": current,
                        "error": probe_error,
                    }));
                }
            }
            if !probe_ok {
                return Ok(json!({
                    "status": "error",
                    "version": if latest.is_empty() { current } else { latest },
                    "error": probe_error,
                }));
            }
            self.rebuild_runtime()?;
            if was_running {
                let _ = self.start(TG_WS_PROXY);
            }
            Ok(json!({
                "status": "updated",
                "version": if latest.is_empty() { current } else { latest },
            }))
        })();
        let _ = std::fs::remove_dir_all(&temp_root);
        result
    }

    /// `MergeEngine.rebuild`: merge enabled mod payloads over `base_config.json`
    /// and write `merged_runtime/config.json` plus `merge_state.json`.
    pub fn rebuild_merge(&mut self) -> Result<Value, ActionError> {
        let merged_dir = self.paths.merged_runtime_dir.clone();
        self.backup_directory(&merged_dir, "pre-rebuild")?;
        let base = read_json_value(
            &self.paths.default_packs_dir.join("base_config.json"),
            Value::Object(serde_json::Map::new()),
        );
        let installed =
            read_json_value(&self.paths.installed_mods_path(), Value::Array(Vec::new()));
        let mut layers = Vec::new();
        let mut active_layers = vec!["base".to_string()];
        if let Some(items) = installed.as_array() {
            for item in items {
                let Some(object) = item.as_object() else {
                    continue;
                };
                if !object.get("enabled").is_some_and(python_truthy) {
                    continue;
                }
                let path = object
                    .get("path")
                    .map(python_str)
                    .unwrap_or_default()
                    .trim()
                    .to_string();
                if path.is_empty() {
                    continue;
                }
                let payload = read_json_value(
                    &Path::new(&path).join("payload.json"),
                    Value::Object(serde_json::Map::new()),
                );
                if !payload.is_object() {
                    continue;
                }
                let layer = object
                    .get("id")
                    .map(python_str)
                    .filter(|id| !id.is_empty())
                    .unwrap_or_else(|| path.clone());
                active_layers.push(layer);
                layers.push(payload);
            }
        }
        let merged = zen_core::merge::merge_object(Some(&base), &layers);
        let merged_path = merged_dir.join("config.json");
        zen_core::jsonio::write_json_pretty(&merged_path, &merged)
            .map_err(|error| ActionError::new(error.to_string()))?;
        let state = json!({
            "profile_id": self.settings.get().active_profile_id,
            "merged_path": merged_path.to_string_lossy(),
            "active_layers": active_layers,
            "rebuilt_at": zen_core::time::utc_now().isoformat(),
        });
        zen_core::jsonio::write_json_pretty(&self.paths.data_dir.join("merge_state.json"), &state)
            .map_err(|error| ActionError::new(error.to_string()))?;
        Ok(state)
    }

    /// `StorageManager.create_backup`: copy the directory under
    /// `backups/<stamp>-<reason>/` and keep the five newest backups.
    pub(crate) fn backup_directory(
        &self,
        source: &Path,
        reason: &str,
    ) -> Result<PathBuf, ActionError> {
        let stamp = zen_core::time::utc_now().backup_stamp();
        let backup_dir = self.paths.backups_dir.join(format!("{stamp}-{reason}"));
        if source.is_dir() {
            let name = source
                .file_name()
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from("merged_runtime"));
            copy_directory(source, &backup_dir.join(name))?;
        } else if source.exists() {
            std::fs::create_dir_all(&backup_dir)?;
            let name = source
                .file_name()
                .map(PathBuf::from)
                .unwrap_or_else(|| PathBuf::from("backup"));
            std::fs::copy(source, backup_dir.join(name))?;
        }
        self.cleanup_backups(5);
        Ok(backup_dir)
    }

    fn cleanup_backups(&self, max_keep: usize) {
        let Ok(entries) = std::fs::read_dir(&self.paths.backups_dir) else {
            return;
        };
        let mut names: Vec<String> = entries
            .flatten()
            .filter(|entry| entry.path().is_dir())
            .filter_map(|entry| entry.file_name().into_string().ok())
            .collect();
        names.sort();
        names.reverse();
        for name in names.into_iter().skip(max_keep) {
            let _ = std::fs::remove_dir_all(self.paths.backups_dir.join(name));
        }
    }

    /// `ModsManager.list_installed`: register mods found on disk, then return
    /// the sanitized `installed_mods.json` entries.
    pub fn installed_mods_payload(&self) -> Vec<Value> {
        let path = self.paths.installed_mods_path();
        let mut installed = read_json_value(&path, serde_json::Value::Array(Vec::new()));
        let mut items: Vec<Value> = installed
            .as_array()
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .filter(|item| item.is_object())
            .collect();
        let mut registered: HashSet<String> = items
            .iter()
            .filter_map(|item| item.get("id").map(python_str))
            .collect();
        // Profiles moved from the 3.0 XDG layout (`~/.local/share/Zapret-Zen`,
        // `%APPDATA%` on portable installs) to `~/.zapret-zen`/AppData. The
        // absolute `path` stored by 3.0 then points at a directory that may be
        // gone. Match the entry by id against the current mods directory and
        // persist the repaired path, so an upgrade does not lose installed
        // modifications.
        let mut repaired = false;
        for item in items.iter_mut() {
            let id = item.get("id").map(python_str).unwrap_or_default();
            if id.is_empty() {
                continue;
            }
            let current = item.get("path").map(python_str).unwrap_or_default();
            let current_path = Path::new(&current);
            let candidate = self.paths.mods_dir.join(&id);
            let inside_profile =
                !current.is_empty() && current_path.starts_with(&self.paths.mods_dir);
            if candidate.is_dir() && (!current_path.is_dir() || !inside_profile) {
                if let Some(object) = item.as_object_mut() {
                    object.insert(
                        "path".to_string(),
                        Value::String(candidate.to_string_lossy().into_owned()),
                    );
                    repaired = true;
                }
            }
        }
        let mut discovered = false;
        if let Ok(entries) = std::fs::read_dir(&self.paths.mods_dir) {
            let mut names: Vec<String> = entries
                .flatten()
                .filter(|entry| entry.path().is_dir())
                .filter_map(|entry| entry.file_name().into_string().ok())
                .collect();
            names.sort();
            for name in names {
                if registered.contains(&name) {
                    continue;
                }
                let dir = self.paths.mods_dir.join(&name);
                let meta_path = dir.join("mod.json");
                let Some(text) = read_text_lossy(&meta_path) else {
                    continue;
                };
                let Ok(meta) = serde_json::from_str::<Value>(&text) else {
                    continue;
                };
                if !meta.is_object() {
                    continue;
                }
                let core = meta
                    .get("core")
                    .map(python_str)
                    .unwrap_or_else(|| "zapret2".to_string())
                    .trim()
                    .to_ascii_lowercase();
                if core != "zapret2" {
                    continue;
                }
                let mut general_scripts: Vec<String> = Vec::new();
                if let Ok(files) = std::fs::read_dir(&dir) {
                    for file in files.flatten() {
                        let path = file.path();
                        if !path.is_file() {
                            continue;
                        }
                        let Some(file_name) = path.file_name().and_then(|value| value.to_str())
                        else {
                            continue;
                        };
                        if file_name.to_ascii_lowercase().ends_with(".bat")
                            && !file_name.to_ascii_lowercase().starts_with("service")
                        {
                            general_scripts.push(file_name.to_string());
                        }
                    }
                }
                general_scripts.sort();
                let lists_exist = std::fs::read_dir(dir.join("lists"))
                    .map(|mut entries| entries.next().is_some())
                    .unwrap_or(false);
                if general_scripts.is_empty() && !lists_exist {
                    continue;
                }
                let emoji = {
                    const CHOICES: [&str; 12] = [
                        "✨", "🪄", "🔥", "⚡", "🧩", "🎮", "🌐", "🛡️", "🚀", "💎", "📦", "🧪",
                    ];
                    let index = name
                        .bytes()
                        .fold(0usize, |acc, byte| acc.wrapping_add(byte as usize))
                        % CHOICES.len();
                    CHOICES[index]
                };
                let entry = json!({
                    "id": name,
                    "version": meta.get("version").map(python_str).unwrap_or_else(|| "0".to_string()),
                    "path": dir.to_string_lossy(),
                    "name": meta.get("name").map(python_str).unwrap_or_else(|| name.clone()),
                    "author": meta.get("author").map(python_str).unwrap_or_else(|| "неизвестен".to_string()),
                    "description": meta.get("description").map(python_str).unwrap_or_default(),
                    "source_url": meta.get("source_url").map(python_str).unwrap_or_default(),
                    "enabled": false,
                    "source_type": "zapret_bundle",
                    "general_scripts": general_scripts,
                    "emoji": emoji,
                    "installed_at": "",
                });
                items.push(entry);
                registered.insert(name);
                discovered = true;
            }
        }
        if discovered || repaired {
            installed = serde_json::Value::Array(items.clone());
            let text = serde_json::to_string_pretty(&installed).unwrap_or_default() + "\n";
            let _ = std::fs::write(&path, text);
        }
        items
            .into_iter()
            .map(|item| sanitize_installed_mod(&item))
            .collect()
    }

    /// `ModsManager.fetch_index` over the local cache (no network).
    pub fn mods_index_payload(&self) -> Vec<Value> {
        let raw = read_json_value(
            &self.paths.cache_dir.join("mods_index.json"),
            serde_json::Value::Array(Vec::new()),
        );
        raw.as_array()
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .filter(|item| item.is_object())
            .filter(|item| {
                item.get("id")
                    .map(python_str)
                    .is_none_or(|id| id != "unified-by-peshk0v")
            })
            .map(|item| sanitize_index_item(&item))
            .collect()
    }

    /// `backend_worker._mods_payload`.
    pub fn mods_payload(&self) -> Value {
        json!({
            "index": self.mods_index_payload(),
            "installed": self.installed_mods_payload(),
            "pending_mod_welcome": self.settings.get().pending_mod_welcome,
        })
    }

    /// Collection store bound to this install (runtime pack and TG proxy host).
    pub fn collections(&self) -> Collections {
        Collections::new(self.paths.clone())
            .with_runtime_pack(self.platform.capabilities().runtime_pack)
            .with_tg_proxy_host(self.settings.get().tg_proxy_host.clone())
    }

    /// `FilesManager.collect_mod_hosts_entries`: enabled mods first, then the
    /// selected and always-applied service hosts.
    pub fn collect_mod_hosts_entries(&self) -> Vec<String> {
        let installed = read_json_value(
            &self.paths.installed_mods_path(),
            serde_json::Value::Array(Vec::new()),
        );
        let mut entries: Vec<String> = Vec::new();
        let mut seen: HashSet<String> = HashSet::new();
        if let Some(items) = installed.as_array() {
            for item in items {
                if !item.get("enabled").is_some_and(python_truthy) {
                    continue;
                }
                let mod_path = PathBuf::from(item.get("path").map(python_str).unwrap_or_default());
                if !mod_path.exists() {
                    continue;
                }
                for candidate in [
                    mod_path.join("hosts"),
                    mod_path.join("lists").join("hosts.txt"),
                    mod_path.join("lists").join("hosts"),
                ] {
                    if !candidate.is_file() {
                        continue;
                    }
                    let Some(text) = read_text_lossy(&candidate) else {
                        continue;
                    };
                    for raw in text.lines() {
                        let line = raw.trim();
                        if line.is_empty() || line.starts_with('#') {
                            continue;
                        }
                        let key = line
                            .split_whitespace()
                            .collect::<Vec<_>>()
                            .join(" ")
                            .to_ascii_lowercase();
                        if seen.insert(key) {
                            entries.push(line.to_string());
                        }
                    }
                }
            }
        }
        let selected = self.settings.get().selected_service_ids.clone();
        for entry in zen_core::runtime::collect_service_hosts(&self.paths, &selected) {
            let key = entry
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ")
                .to_ascii_lowercase();
            if seen.insert(key) {
                entries.push(entry);
            }
        }
        entries
    }

    /// `ZapretRuntimeBuilder.apply_system_hosts`: replace the managed block in
    /// the system hosts file with the collected mod/service entries.
    fn apply_system_hosts_entries(&self, entries: &[String]) -> Result<(), ActionError> {
        let current = self.platform.read_hosts().unwrap_or_default();
        if entries.is_empty() && !current.contains(zen_core::hosts::MARKER_START) {
            return Ok(());
        }
        let updated = zen_core::hosts::apply_managed_block(&current, entries);
        if updated == current {
            return Ok(());
        }
        self.platform
            .write_hosts(&updated)
            .map_err(|error| ActionError::new(format!("cannot write system hosts: {error}")))
    }

    /// `ProcessManager.list_zapret_generals`: the payload consumed by the UI.
    pub fn general_options_payload(&self) -> Vec<Value> {
        self.general_options()
            .into_iter()
            .map(|option| {
                json!({
                    "id": option.id,
                    "name": option.name,
                    "bundle": option.bundle_title,
                    "bundle_id": option.bundle_id,
                    "path": option.path.to_string_lossy(),
                })
            })
            .collect()
    }

    /// `_sync_telegram_component_from_services`: keep the tg-ws-proxy
    /// component enabled/autostart in sync with the selected services.
    pub fn sync_telegram_component(&mut self) -> Result<(), ActionError> {
        let settings = self.settings.get();
        let selected: HashSet<String> = settings.selected_service_ids.iter().cloned().collect();
        let mut enabled: HashSet<String> = settings.enabled_component_ids.iter().cloned().collect();
        let mut autostart: HashSet<String> =
            settings.autostart_component_ids.iter().cloned().collect();
        if selected.contains("telegram-desktop") {
            enabled.insert(TG_WS_PROXY.to_string());
            autostart.insert(TG_WS_PROXY.to_string());
        } else {
            enabled.remove(TG_WS_PROXY);
            autostart.remove(TG_WS_PROXY);
        }
        if enabled.contains(ZAPRET) {
            autostart.insert(ZAPRET.to_string());
        } else {
            autostart.remove(ZAPRET);
        }
        let enabled_changed: Vec<String> = {
            let mut current = settings.enabled_component_ids.clone();
            current.sort();
            let mut next: Vec<String> = enabled.into_iter().collect();
            next.sort();
            if current == next { Vec::new() } else { next }
        };
        let autostart_changed: Vec<String> = {
            let mut current = settings.autostart_component_ids.clone();
            current.sort();
            let mut next: Vec<String> = autostart.into_iter().collect();
            next.sort();
            if current == next { Vec::new() } else { next }
        };
        if enabled_changed.is_empty() && autostart_changed.is_empty() {
            return Ok(());
        }
        self.settings.update(|settings| {
            if !enabled_changed.is_empty() {
                settings.enabled_component_ids = enabled_changed.clone();
            }
            if !autostart_changed.is_empty() {
                settings.autostart_component_ids = autostart_changed.clone();
            }
        })?;
        Ok(())
    }

    /// Active runtime directory of the current `winws2`/`nfqws2` process.
    pub(crate) fn current_runtime(&self) -> Option<&PathBuf> {
        self.current_zapret_runtime.as_ref()
    }

    /// `youtube_ws_mode()`: a diagnostic session freezes the mode for the whole
    /// run so strategies are compared over the same target set.
    pub fn youtube_ws_mode(&self) -> String {
        match &self.ws_session_mode {
            Some(mode) => mode.clone(),
            None => normalize_youtube_ws_mode(&self.settings.get().youtube_ws_mode),
        }
    }

    /// `begin_youtube_ws_session`: optionally apply `mode`, then freeze it.
    pub fn begin_youtube_ws_session(&mut self, mode: Option<&str>) -> Result<String, ActionError> {
        let frozen = match mode {
            Some(requested) => {
                let normalized = normalize_youtube_ws_mode(requested);
                if normalized != self.settings.get().youtube_ws_mode {
                    self.settings
                        .update(|settings| settings.youtube_ws_mode = normalized.clone())?;
                }
                self.apply_youtube_ws_mode();
                normalized
            }
            None => normalize_youtube_ws_mode(&self.settings.get().youtube_ws_mode),
        };
        self.ws_session_mode = Some(frozen.clone());
        Ok(frozen)
    }

    /// `end_youtube_ws_session`: drop the frozen mode.
    pub fn end_youtube_ws_session(&mut self) {
        self.ws_session_mode = None;
    }

    /// Replace the probe runner. Tests use a fake so no network is touched.
    pub fn set_probe_runner(&mut self, runner: Arc<dyn ProbeRunner>) {
        self.probe_runner = runner;
    }

    /// Pin `curl`/`ping` paths instead of resolving them from `PATH`.
    pub fn set_probe_tools(&mut self, tools: Option<ProbeTools>) {
        self.probe_tools = tools;
    }

    /// The runner diagnostics hand to [`probe::check_target_measured`].
    pub(crate) fn probe_runner(&self) -> Arc<dyn ProbeRunner> {
        Arc::clone(&self.probe_runner)
    }

    /// `shutil.which("curl")` / `shutil.which("ping")` unless pinned.
    pub(crate) fn probe_tools(&self) -> ProbeTools {
        self.probe_tools.clone().unwrap_or_else(|| ProbeTools {
            curl: probe::find_program("curl"),
            ping: probe::find_program("ping"),
        })
    }

    /// `_diagnostic_runtime_override`: diagnostics compare clean strategies and
    /// never apply the stored routes.
    pub fn set_diagnostic_override(&mut self, enabled: bool) {
        self.diagnostic_override = enabled;
    }

    /// Availability checks evaluate the effective route (domain/service rules)
    /// while strategy-matrix diagnostics keep clean strategies.
    pub fn set_diagnostic_apply_routing(&mut self, enabled: bool) {
        self.diagnostic_apply_routing = enabled;
    }

    /// Stop zapret if it runs, then start it again (`_restart_zapret_if_running`).
    pub fn restart_zapret_if_running(&mut self) -> Result<bool, ActionError> {
        let was_running = self.state(ZAPRET).is_running();
        if !was_running {
            return Ok(false);
        }
        self.stop(ZAPRET)?;
        let state = self.start(ZAPRET)?;
        Ok(state.is_running())
    }

    /// Enable/disable the zapret component the same way
    /// `_set_zapret_enabled_from_components` does in the Python worker.
    pub fn set_zapret_enabled(&mut self, enabled: bool) -> Result<(), ActionError> {
        let mut ids = self.settings.get().enabled_component_ids.clone();
        let was_enabled = ids.iter().any(|id| id == ZAPRET);
        let changed = enabled != was_enabled;
        if changed {
            if enabled {
                ids.push(ZAPRET.to_string());
            } else {
                ids.retain(|id| id != ZAPRET);
            }
            ids.sort();
        }
        let mode_changed = enabled && self.settings.get().selected_runtime_mode != "zapret";
        if changed || mode_changed {
            self.settings.update(|settings| {
                settings.enabled_component_ids = ids.clone();
                if enabled {
                    settings.selected_runtime_mode = "zapret".to_string();
                }
            })?;
        }
        Ok(())
    }

    /// `_set_zapret_enabled_from_components` + `_handler_set_selected_services`.
    pub fn set_selected_services(&mut self, requested: &[String]) -> Result<Value, ActionError> {
        let catalog = load_catalog(&self.paths);
        let selected: HashSet<String> = requested
            .iter()
            .map(|id| id.trim().to_string())
            .filter(|id| {
                !id.is_empty()
                    && (service_rules::SERVICE_PRESET_ORDER.contains(&id.as_str())
                        || catalog.find_service(id).is_some())
            })
            .collect();
        let ordered = order_selected_service_ids(&selected, &catalog);
        let settings = self.settings.get();
        let before: HashSet<String> = settings.selected_service_ids.iter().cloned().collect();
        let mut enabled: HashSet<String> = settings.enabled_component_ids.iter().cloned().collect();
        let mut autostart: HashSet<String> =
            settings.autostart_component_ids.iter().cloned().collect();
        let has_zapret_services = selected
            .iter()
            .any(|id| id != "telegram-desktop" && id != "ai");

        if has_zapret_services {
            enabled.insert(ZAPRET.to_string());
            autostart.insert(ZAPRET.to_string());
        } else {
            enabled.remove(ZAPRET);
            autostart.remove(ZAPRET);
        }
        if selected.contains("telegram-desktop") {
            enabled.insert(TG_WS_PROXY.to_string());
            autostart.insert(TG_WS_PROXY.to_string());
        } else {
            enabled.remove(TG_WS_PROXY);
            autostart.remove(TG_WS_PROXY);
        }

        if before.contains("telegram-desktop") && !selected.contains("telegram-desktop") {
            if self.state(TG_WS_PROXY).is_running() {
                let _ = self.stop(TG_WS_PROXY);
            }
        } else if !before.contains("telegram-desktop")
            && selected.contains("telegram-desktop")
            && self.states().iter().any(|state| state.is_running())
        {
            let _ = self.start(TG_WS_PROXY);
        }
        if !has_zapret_services && self.state(ZAPRET).is_running() {
            let _ = self.stop(ZAPRET);
        }

        let was_running = self.state(ZAPRET).is_running();
        if was_running {
            let _ = self.stop(ZAPRET);
        }
        let mut enabled_list: Vec<String> = enabled.into_iter().collect();
        enabled_list.sort();
        let mut autostart_list: Vec<String> = autostart.into_iter().collect();
        autostart_list.sort();
        self.settings.update(|settings| {
            settings.selected_service_ids = ordered.clone();
            settings.enabled_component_ids = enabled_list.clone();
            settings.autostart_component_ids = autostart_list.clone();
        })?;
        // Service hosts (for example Roblox's tr.rbxcdn.com entries) must be
        // applied as soon as the service selection changes, not only after the
        // engine starts. This keeps Windows, Linux and macOS consistent.
        let hosts_entries = self.collect_mod_hosts_entries();
        let _ = self.apply_system_hosts_entries(&hosts_entries);
        let mut restarted = false;
        if was_running {
            self.rebuild_merge()?;
            self.rebuild_runtime()?;
            restarted = self.start(ZAPRET)?.is_running();
        }
        Ok(json!({
            "selected_service_ids": ordered,
            "zapret_restarted": restarted,
        }))
    }

    /// `ProcessManager.toggle_component_enabled`.
    pub fn toggle_component_enabled(&mut self, component_id: &str) -> Result<Value, ActionError> {
        let current_enabled = self
            .settings
            .get()
            .enabled_component_ids
            .iter()
            .any(|id| id == component_id);
        if component_id == ZAPRET {
            let target = !current_enabled;
            self.set_zapret_enabled(target)?;
            if target && self.states().iter().any(ComponentState::is_running) {
                let _ = self.start(ZAPRET);
            }
        } else {
            let mut enabled: Vec<String> = self.settings.get().enabled_component_ids.clone();
            if current_enabled {
                enabled.retain(|id| id != component_id);
            } else {
                enabled.push(component_id.to_string());
                enabled.sort();
            }
            self.settings
                .update(|settings| settings.enabled_component_ids = enabled)?;
        }
        if component_id == TG_WS_PROXY {
            let enabled = !current_enabled;
            let selected: HashSet<String> = self
                .settings
                .get()
                .selected_service_ids
                .iter()
                .cloned()
                .collect();
            let mut services: HashSet<String> = selected.clone();
            let mut autostart: Vec<String> = self.settings.get().autostart_component_ids.clone();
            if enabled {
                services.insert("telegram-desktop".to_string());
                if !autostart.iter().any(|id| id == TG_WS_PROXY) {
                    autostart.push(TG_WS_PROXY.to_string());
                }
            } else {
                services.remove("telegram-desktop");
                autostart.retain(|id| id != TG_WS_PROXY);
                if self.state(TG_WS_PROXY).is_running() {
                    let _ = self.stop(TG_WS_PROXY);
                }
            }
            let ordered = order_selected_service_ids(&services, &load_catalog(&self.paths));
            autostart.sort();
            self.settings.update(|settings| {
                settings.selected_service_ids = ordered.clone();
                settings.autostart_component_ids = autostart.clone();
            })?;
        }
        let component = self
            .components()
            .into_iter()
            .find(|component| component.id == component_id);
        Ok(component
            .and_then(|component| serde_json::to_value(component).ok())
            .unwrap_or(Value::Null))
    }

    /// `prompt_telegram_proxy_link`: ensure a secret, then hand the link to
    /// Telegram Desktop (or the browser as a fallback).
    pub fn open_telegram_proxy(&mut self) -> Result<Value, ActionError> {
        let mut secret = self
            .settings
            .get()
            .tg_proxy_secret
            .trim()
            .trim_start_matches("dd")
            .to_string();
        if secret.is_empty() {
            let nanos = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|value| value.as_nanos())
                .unwrap_or_default();
            secret = format!("{nanos:032x}");
            let stored = secret.clone();
            self.settings
                .update(|settings| settings.tg_proxy_secret = stored)?;
        }
        let host = self.settings.get().tg_proxy_host.clone();
        let port = self.settings.get().tg_proxy_port;
        let [tg_link, web_link] = zen_core::tg_proxy::connect_links(&host, port, &secret);

        let running_before = ["Telegram", "telegram-desktop", "Telegram.exe"]
            .iter()
            .any(|image| self.platform.image_running(image).unwrap_or(false));
        let candidates = zen_platform::desktop::telegram_desktop_candidates();
        let candidate_found = !candidates.is_empty();
        let mut launch_requested = false;
        let mut link_opened = false;
        for candidate in &candidates {
            if zen_platform::desktop::launch_with_url(candidate, &tg_link) {
                link_opened = true;
                launch_requested = !running_before;
                break;
            }
        }
        if !link_opened {
            link_opened = zen_platform::desktop::open_url(&web_link);
        }
        let running_after = ["Telegram", "telegram-desktop", "Telegram.exe"]
            .iter()
            .any(|image| self.platform.image_running(image).unwrap_or(false));
        Ok(json!({
            "telegram_proxy": {
                "running_before": running_before,
                "running_after": running_after,
                "desktop_candidate_found": candidate_found,
                "launch_requested": launch_requested,
                "link_opened": link_opened,
                "missing": !running_after && !candidate_found && !link_opened,
            }
        }))
    }

    /// `DiagnosticsManager.run_all`: the self-check shown by the UI popup.
    pub fn run_self_check(&self) -> Vec<Value> {
        let mut results = Vec::new();
        let checks: [(&str, &PathBuf); 12] = [
            ("install_root", &self.paths.install_root),
            ("core_dir", &self.paths.core_dir),
            ("runtime_dir", &self.paths.runtime_dir),
            ("configs_dir", &self.paths.configs_dir),
            ("default_packs_dir", &self.paths.default_packs_dir),
            ("mods_dir", &self.paths.mods_dir),
            ("merged_runtime_dir", &self.paths.merged_runtime_dir),
            ("backups_dir", &self.paths.backups_dir),
            ("cache_dir", &self.paths.cache_dir),
            ("logs_dir", &self.paths.logs_dir),
            ("data_dir", &self.paths.data_dir),
            ("ui_assets_dir", &self.paths.ui_assets_dir),
        ];
        let missing: Vec<&str> = checks
            .iter()
            .filter(|(_, path)| !path.exists())
            .map(|(name, _)| *name)
            .collect();
        if missing.is_empty() {
            results.push(json!({
                "name": "Directories",
                "status": "ok",
                "message": "All required directories exist",
                "details": {},
            }));
        } else {
            results.push(json!({
                "name": "Directories",
                "status": "error",
                "message": "Missing required directories",
                "details": {"missing": missing},
            }));
        }

        let components = self.components();
        results.push(if components.is_empty() {
            json!({
                "name": "Components",
                "status": "warning",
                "message": "No components configured",
                "details": {},
            })
        } else {
            json!({
                "name": "Components",
                "status": "ok",
                "message": format!("{} components configured", components.len()),
                "details": {},
            })
        });

        let installed = self.installed_mods_payload();
        let enabled: Vec<String> = installed
            .iter()
            .filter(|item| item.get("enabled").is_some_and(python_truthy))
            .filter_map(|item| item.get("id").map(python_str))
            .collect();
        results.push(json!({
            "name": "Mods",
            "status": "ok",
            "message": format!("Installed: {}, enabled: {}", installed.len(), enabled.len()),
            "details": {"enabled": enabled},
        }));

        let engine = self.platform.capabilities().engine;
        let runtime_check = |root: &Path| {
            root.join("bin").join(engine).is_file()
                && root.join("lists").is_dir()
                && std::fs::read_dir(root)
                    .map(|entries| {
                        entries.flatten().any(|entry| {
                            let name = entry.file_name().to_string_lossy().to_ascii_lowercase();
                            name.starts_with("general") && name.ends_with(".bat")
                        })
                    })
                    .unwrap_or(false)
        };
        let visible = self.paths.merged_runtime_dir.join("zapret");
        if visible.exists() && runtime_check(&visible) {
            results.push(json!({
                "name": "Merged runtime",
                "status": "ok",
                "message": "Merged Zapret runtime is available",
                "details": {"path": visible.to_string_lossy()},
            }));
        } else if let Some(active) = std::fs::read_dir(&self.paths.merged_runtime_dir)
            .ok()
            .and_then(|entries| {
                entries.flatten().map(|entry| entry.path()).find(|path| {
                    path.is_dir()
                        && path
                            .file_name()
                            .map(|name| name.to_string_lossy().starts_with("active_zapret"))
                            .unwrap_or(false)
                        && runtime_check(path)
                })
            })
        {
            results.push(json!({
                "name": "Merged runtime",
                "status": "ok",
                "message": "Active Zapret runtime is available",
                "details": {"path": active.to_string_lossy()},
            }));
        } else {
            let base = self
                .paths
                .zapret_runtime(self.platform.capabilities().runtime_pack);
            if base.exists() {
                results.push(json!({
                    "name": "Merged runtime",
                    "status": "ok",
                    "message": "Base Zapret runtime is available; merged runtime will be built on start",
                    "details": {"path": base.to_string_lossy()},
                }));
            } else {
                results.push(json!({
                    "name": "Merged runtime",
                    "status": "warning",
                    "message": "Merged runtime has not been built yet",
                    "details": {},
                }));
            }
        }
        results
    }

    /// `_prepare_general_autotest_runtime`.
    pub fn prepare_general_autotest_runtime(&mut self) -> Result<Value, ActionError> {
        let settings = self.settings.get();
        let restore = json!({
            "was_running": self.state(ZAPRET).is_running(),
            "selected_runtime_mode": settings.selected_runtime_mode,
            "zapret_running": self.state(ZAPRET).is_running(),
            "enabled_component_ids": settings.enabled_component_ids,
        });
        if self.state(ZAPRET).is_running() {
            let _ = self.stop(ZAPRET);
        }
        Ok(restore)
    }

    /// `_restore_general_autotest_runtime`.
    pub fn restore_general_autotest_runtime(
        &mut self,
        restore: &Value,
    ) -> Result<bool, ActionError> {
        if !restore.get("was_running").is_some_and(python_truthy) {
            return Ok(false);
        }
        let mode = restore
            .get("selected_runtime_mode")
            .map(python_str)
            .unwrap_or_default();
        if mode.trim().is_empty() {
            return Ok(false);
        }
        if restore.get("zapret_running").is_some_and(python_truthy) || mode == "zapret" {
            self.rebuild_merge()?;
            self.rebuild_runtime()?;
            let _ = self.start(ZAPRET);
            return Ok(true);
        }
        Ok(false)
    }

    pub fn start(&mut self, component_id: &str) -> Result<ComponentState, ActionError> {
        if component_id == ZAPRET {
            return self.start_zapret(component_id);
        }
        if component_id == TG_WS_PROXY {
            return self.start_tg_ws_proxy(component_id);
        }
        if self.state(component_id).is_running() {
            return Ok(self.state(component_id));
        }
        match component_id {
            DNS_MANAGER => {
                if self.platform.name() == "macos" {
                    self.start_dns_manager(component_id)
                } else {
                    Err(ActionError::unsupported(
                        "DNS manager; still provided by the Python runtime",
                    ))
                }
            }
            _ => self.start_generic(component_id),
        }
    }

    pub fn stop(&mut self, component_id: &str) -> Result<ComponentState, ActionError> {
        if component_id == ZAPRET {
            return Ok(self.stop_zapret());
        }
        if component_id == DNS_MANAGER && self.platform.name() == "macos" {
            if let Err(error) = self.platform.dns_restore_pending() {
                let state = ComponentState::error(component_id, error.to_string());
                self.states.insert(component_id.to_string(), state);
                return Err(ActionError::new(error.to_string()));
            }
            let state = ComponentState::stopped(component_id);
            self.states.insert(component_id.to_string(), state);
            return Ok(self.states[component_id].clone());
        }
        if let Some(child) = self.children.remove(component_id) {
            self.platform.terminate(&child, DEFAULT_STOP_GRACE)?;
        }
        if component_id == TG_WS_PROXY {
            // A proxy left by a crashed instance still holds the listen port;
            // Python always killed these images before/after a restart.
            for name in tg_proxy_binary_names(self.platform.name() == "windows") {
                let _ = self.platform.kill_image(&name);
            }
            let _ = self.platform.kill_image("TgWsProxy_windows.exe");
        }
        let state = ComponentState::stopped(component_id);
        self.states.insert(component_id.to_string(), state.clone());
        Ok(state)
    }

    /// Start the macOS DNS manager: snapshot, apply and verify through the
    /// platform backend. Never reports `running` unless the backend succeeded.
    fn start_dns_manager(&mut self, component_id: &str) -> Result<ComponentState, ActionError> {
        if self.platform.dns_journal_active().unwrap_or(false) {
            let state = ComponentState {
                component_id: component_id.to_string(),
                status: STATUS_RUNNING.to_string(),
                pid: None,
                last_error: String::new(),
            };
            self.states.insert(component_id.to_string(), state.clone());
            return Ok(state);
        }
        let settings = self.settings.get().clone();
        let mut ipv4: Vec<String> = Vec::new();
        let mut ipv6: Vec<String> = Vec::new();
        if settings.dns_custom_server {
            let doh = settings.dns_custom_doh.trim();
            if doh.is_empty() {
                let state =
                    ComponentState::error(component_id, "Custom DNS-over-HTTPS address is empty.");
                self.states.insert(component_id.to_string(), state.clone());
                return Ok(state);
            }
            let host = doh
                .split("://")
                .nth(1)
                .unwrap_or(doh)
                .split('/')
                .next()
                .unwrap_or("")
                .trim();
            let mut resolved = false;
            if !host.is_empty() {
                use std::net::ToSocketAddrs;
                if let Ok(addrs) = (host, 443u16).to_socket_addrs() {
                    for addr in addrs {
                        let ip = addr.ip();
                        let text = ip.to_string();
                        if ip.is_ipv4() {
                            if !ipv4.contains(&text) {
                                ipv4.push(text);
                            }
                        } else if !ipv6.contains(&text) {
                            ipv6.push(text);
                        }
                        resolved = true;
                    }
                }
            }
            if !resolved || (ipv4.is_empty() && ipv6.is_empty()) {
                let state = ComponentState::error(
                    component_id,
                    format!("Could not resolve DNS-over-HTTPS host: {doh}"),
                );
                self.states.insert(component_id.to_string(), state.clone());
                return Ok(state);
            }
        } else {
            let presets = zen_core::dns::presets(&self.paths);
            let selected = if settings.selected_dns_preset.trim().is_empty() {
                presets
                    .first()
                    .and_then(|item| item.get("id"))
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string()
            } else {
                settings.selected_dns_preset.trim().to_string()
            };
            if selected.is_empty() {
                let state = ComponentState::error(component_id, "No DNS preset selected.");
                self.states.insert(component_id.to_string(), state.clone());
                return Ok(state);
            }
            let Some(preset) = presets
                .iter()
                .find(|item| item.get("id").and_then(Value::as_str) == Some(selected.as_str()))
            else {
                let state =
                    ComponentState::error(component_id, format!("Unknown DNS preset: {selected}"));
                self.states.insert(component_id.to_string(), state.clone());
                return Ok(state);
            };
            let split = |key: &str| -> Vec<String> {
                preset
                    .get(key)
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .split(',')
                    .map(str::trim)
                    .filter(|item| !item.is_empty())
                    .map(str::to_string)
                    .collect()
            };
            ipv4 = split("ipv4");
            ipv6 = split("ipv6");
        }
        let snapshot = match self.platform.dns_snapshot() {
            Ok(value) => value,
            Err(error) => {
                let state = ComponentState::error(component_id, error.to_string());
                self.states.insert(component_id.to_string(), state.clone());
                return Ok(state);
            }
        };
        if snapshot
            .get("services")
            .and_then(Value::as_array)
            .map(|items| items.is_empty())
            .unwrap_or(true)
        {
            let state = ComponentState::error(
                component_id,
                "No active network services found for DNS snapshot",
            );
            self.states.insert(component_id.to_string(), state.clone());
            return Ok(state);
        }
        if let Err(error) = self.platform.dns_apply(&snapshot, &ipv4, &ipv6) {
            let state = ComponentState::error(component_id, error.to_string());
            self.states.insert(component_id.to_string(), state.clone());
            return Ok(state);
        }
        let state = ComponentState {
            component_id: component_id.to_string(),
            status: STATUS_RUNNING.to_string(),
            pid: None,
            last_error: String::new(),
        };
        self.states.insert(component_id.to_string(), state.clone());
        Ok(state)
    }

    pub fn stop_all(&mut self) {
        let ids: Vec<String> = self.children.keys().cloned().collect();
        for id in ids {
            let _ = self.stop(&id);
        }
        if self.current_zapret_runtime.is_some()
            || self
                .states
                .get(ZAPRET)
                .is_some_and(ComponentState::is_running)
        {
            let _ = self.stop(ZAPRET);
        }
    }

    /// Rewrite `utils/youtube_ws.enabled` in the active and visible runtime
    /// without restarting `winws2`.
    pub fn apply_youtube_ws_mode(&self) -> String {
        let mode = self.youtube_ws_mode();
        let mut targets: Vec<PathBuf> = Vec::new();
        if let Some(root) = &self.current_zapret_runtime {
            targets.push(root.clone());
        }
        targets.push(self.paths.merged_runtime_dir.join("zapret"));
        targets.sort();
        targets.dedup();
        for root in targets {
            if !root.exists() {
                continue;
            }
            let path = root.join("utils").join(YOUTUBE_WS_FILENAME);
            let _ = ensure_youtube_ws_file(&path, &mode);
        }
        mode
    }

    /// `ProcessManager.set_quic_blocked`: the rule name and shape are the
    /// Python contract with the firewall.
    pub fn set_quic_blocked(&self, blocked: bool) -> bool {
        let exists = self.platform.rule_exists(QUIC_RULE_NAME).unwrap_or(false);
        if blocked == exists {
            return true;
        }
        let rule = FirewallRule {
            name: QUIC_RULE_NAME.to_string(),
            direction: "out".to_string(),
            action: "block".to_string(),
            protocol: "udp".to_string(),
            remote_ports: "443".to_string(),
        };
        if blocked {
            self.platform.add_rule(&rule).is_ok()
        } else {
            self.platform.delete_rule(QUIC_RULE_NAME).is_ok()
        }
    }

    fn start_generic(&mut self, component_id: &str) -> Result<ComponentState, ActionError> {
        let component = self
            .components()
            .into_iter()
            .find(|component| component.id == component_id)
            .ok_or_else(|| ActionError::new(format!("unknown component: {component_id}")))?;
        let (program, args) = component
            .command
            .split_first()
            .ok_or_else(|| ActionError::new(format!("component {component_id} has no command")))?;

        let spec = SpawnSpec {
            program: Path::new(program).to_path_buf(),
            args: args.to_vec(),
            cwd: Some(self.paths.install_root.clone()),
            env: Vec::new(),
            stdout_log: Some(self.paths.logs_dir.join(format!("{component_id}.log"))),
            new_process_group: true,
        };
        let handle = self.platform.spawn(&spec)?;
        let state = ComponentState::running(component_id, handle.pid);
        self.children.insert(component_id.to_string(), handle);
        self.states.insert(component_id.to_string(), state.clone());
        Ok(state)
    }

    /// Start `tg-ws-proxy-rs`: always restart, then wait for the listen port.
    ///
    /// Follows `_start_tg_ws_proxy`: secrets are normalized and persisted, the
    /// worker is relaunched even when a previous instance looks alive, and the
    /// component is reported `running` only once the TCP port accepts a
    /// connection.
    fn start_tg_ws_proxy(&mut self, component_id: &str) -> Result<ComponentState, ActionError> {
        self.stop(component_id)?;

        let stdout_log = self.paths.logs_dir.join(TG_PROXY_STDOUT_LOG);
        let rs_log = self.paths.logs_dir.join(TG_PROXY_RS_LOG);
        let mut options = TgProxyOptions::from_settings(self.settings.get(), Some(rs_log.clone()));

        let (normalized, _) = tg_proxy::normalize_secret(&options.secret);
        let secret = if normalized.is_empty() {
            generate_secret()
        } else {
            normalized
        };
        if secret != self.settings.get().tg_proxy_secret {
            self.settings.update(|settings| {
                settings.tg_proxy_secret = secret.clone();
            })?;
        }
        options.secret = secret;

        let invocation = tg_proxy::build_argv(&options);

        let program = self.resolve_tg_proxy_binary();
        let spec = SpawnSpec {
            program,
            args: invocation.args.clone(),
            cwd: Some(self.paths.install_root.clone()),
            env: Vec::new(),
            stdout_log: Some(stdout_log.clone()),
            new_process_group: true,
        };
        let handle = match self.platform.spawn(&spec) {
            Ok(handle) => handle,
            Err(error) => {
                let message = format!("Failed to launch {TG_WS_PROXY_BINARY}: {error}");
                let state = ComponentState::error(component_id, message);
                self.states.insert(component_id.to_string(), state.clone());
                return Ok(state);
            }
        };
        self.children.insert(component_id.to_string(), handle);

        let (host, port) = options.listen_addr();
        if !self.wait_tg_proxy_ready(&host, port, &handle) {
            self.children.remove(component_id);
            let _ = self.platform.terminate(&handle, DEFAULT_STOP_GRACE);
            let hint = tg_proxy_log_hint(&[stdout_log, rs_log]);
            let message = if hint.is_empty() {
                format!("TG WS Proxy worker did not open {host}:{port}.")
            } else {
                hint
            };
            let state = ComponentState::error(component_id, message);
            self.states.insert(component_id.to_string(), state.clone());
            return Ok(state);
        }

        let state = ComponentState::running(component_id, handle.pid);
        self.states.insert(component_id.to_string(), state.clone());
        Ok(state)
    }

    /// Poll the listen port `attempts x interval`, stopping early when the
    /// child exits.
    fn wait_tg_proxy_ready(&self, host: &str, port: u16, handle: &ChildHandle) -> bool {
        let readiness = self.tg_proxy_readiness;
        for _ in 0..readiness.attempts {
            if is_port_listening(host, port, TG_PROXY_CONNECT_TIMEOUT) {
                return true;
            }
            if !self.platform.is_alive(handle) {
                return false;
            }
            std::thread::sleep(readiness.interval);
        }
        is_port_listening(host, port, TG_PROXY_CONNECT_TIMEOUT)
    }

    /// Component command first, then a binary under the install/runtime dir.
    ///
    /// A missing file still yields the primary candidate so `spawn` produces
    /// the platform's own error instead of a hard-coded message.
    fn resolve_tg_proxy_binary(&self) -> PathBuf {
        let mut configured: Option<PathBuf> = None;
        if let Some(component) = self
            .components()
            .into_iter()
            .find(|component| component.id == TG_WS_PROXY)
        {
            if let Some(program) = component.command.first().map(|item| item.trim()) {
                if !program.is_empty() {
                    let path = Path::new(program);
                    if path.is_absolute() {
                        return path.to_path_buf();
                    }
                    let relative = self.paths.install_root.join(path);
                    if relative.exists() {
                        return relative;
                    }
                    // Keep the configured name as a PATH fallback, but still
                    // look in runtime/ below: packaged builds store the binary
                    // in `runtime/`, not next to the executable.
                    configured = Some(path.to_path_buf());
                }
            }
        }

        let names = tg_proxy_binary_names(self.platform.name() == "windows");
        let mut candidates: Vec<PathBuf> = Vec::new();
        for name in &names {
            candidates.push(self.paths.runtime_dir.join(name));
            candidates.push(self.paths.install_root.join(name));
            candidates.push(self.paths.tg_ws_proxy_runtime().join(name));
            candidates.push(self.paths.runtime_dir.join(TG_WS_PROXY_BINARY).join(name));
        }
        if let Some(found) = candidates.iter().find(|path| path.is_file()) {
            return found.clone();
        }
        configured.unwrap_or_else(|| self.paths.runtime_dir.join(names[0].clone()))
    }

    fn start_zapret(&mut self, component_id: &str) -> Result<ComponentState, ActionError> {
        // Always restart: the Python path does the same to avoid conflicts with
        // processes started outside the app.
        self.stop(component_id)?;
        self.last_engine_warnings.clear();
        self.last_strategy_warning = None;
        if let Err(error) = self.settings.reload() {
            return Ok(self.fail_zapret_start(component_id, None, error.to_string()));
        }

        let capabilities = self.platform.capabilities();
        if capabilities.capture == "none" {
            return Ok(self.fail_zapret_start(
                component_id,
                None,
                format!(
                    "Unsupported: packet capture engine is not supported on {}: no {} capture transport is available.",
                    self.platform.name(),
                    capabilities.engine
                ),
            ));
        }
        let runtime_pack = capabilities.runtime_pack;
        let dialect = match capabilities.capture {
            "netfilter" => Dialect::Linux,
            "utun" => Dialect::Macos,
            _ => Dialect::Windows,
        };
        let pack_root = self.paths.zapret_runtime(runtime_pack);
        if dialect.is_posix_engine() && !pack_root.is_dir() {
            let (label, script) = if dialect == Dialect::Macos {
                ("macOS", "scripts/build_macos_utunws2.sh")
            } else {
                ("Linux", "scripts/build_nfqws2.sh")
            };
            return Ok(self.fail_zapret_start(
                component_id,
                None,
                format!(
                    "Unsupported: {label} runtime pack is missing: {}. Run {script} to build the engine and its Lua files.",
                    pack_root.display()
                ),
            ));
        }
        let Some(mut option) = self.resolve_selected_general() else {
            let state = ComponentState::error(component_id, "No general script found.");
            self.states.insert(component_id.to_string(), state.clone());
            return Ok(state);
        };

        if !pack_root.is_dir() {
            return Ok(self.fail_zapret_start(
                component_id,
                None,
                format!("Runtime pack is missing: {}", pack_root.display()),
            ));
        }
        self.log_lifecycle(format!(
            "start requested strategy={} bundle={}",
            option.id, option.bundle_id
        ));

        // On Linux a Windows `.bat` preset can still "start" after translation
        // while `nfqws2` silently drops `--wf-raw-part` (Discord media/STUN/
        // WireGuard) and other WinDivert-only arguments. Do not bring such a
        // strategy up automatically: either switch to a clean one or refuse.
        // Diagnostics intentionally scan degraded strategies to rank them, so
        // the guard is disabled while `diagnostic_override` is set.
        if dialect.is_posix_engine() && !self.diagnostic_override {
            let platform_label = if dialect == Dialect::Macos {
                "macOS"
            } else {
                "Linux"
            };
            let losses = self.option_windows_only_losses(&option, dialect);
            if !losses.is_empty() {
                if let Some(fallback) = self.find_clean_general_fallback(&option, dialect) {
                    let message = format!(
                        "Стратегия '{}' содержит Windows-only аргументы ({}); на {} она не запускается. Автоматически выбрана '{}'.",
                        option.name,
                        losses.join("; "),
                        platform_label,
                        fallback.name
                    );
                    self.last_strategy_warning = Some(message);
                    self.settings.update(|settings| {
                        settings.selected_zapret_general = fallback.id.clone()
                    })?;
                    option = fallback;
                } else {
                    let message = format!(
                        "Стратегия '{}' содержит Windows-only аргументы ({}); на {} она не может работать, а чистой {}-стратегии не найдено. Запустите умный подбор.",
                        option.name,
                        losses.join("; "),
                        platform_label,
                        platform_label
                    );
                    self.last_strategy_warning = Some(message.clone());
                    let state = ComponentState::error(component_id, message);
                    self.states.insert(component_id.to_string(), state.clone());
                    return Ok(state);
                }
            }
        }

        let selection = PrepareSelection {
            bundle_root: option
                .path
                .parent()
                .map(Path::to_path_buf)
                .unwrap_or_else(|| self.paths.zapret_runtime(runtime_pack)),
            bundle_id: option.bundle_id.clone(),
            script_name: option.name.clone(),
            service_ids: self.settings.get().selected_service_ids.clone(),
        };
        let cache_root = match self.platform.runtime_cache_root() {
            Ok(root) => root,
            Err(error) => {
                return Ok(self.fail_zapret_start(component_id, None, error.to_string()));
            }
        };
        let protected_runtime = self.current_zapret_runtime.clone();
        let plan = match runtime::prepare_runtime_with_layout_protected(
            &self.paths,
            &selection,
            runtime_pack,
            cache_root.as_deref(),
            protected_runtime.as_deref(),
        ) {
            Ok(plan) => plan,
            Err(error) => {
                return Ok(self.fail_zapret_start(component_id, None, error.to_string()));
            }
        };
        let active_root = plan.active_root;
        let hosts_entries = plan.hosts_entries;
        self.current_zapret_runtime = Some(active_root.clone());
        self.log_lifecycle(format!(
            "runtime generated active_root={} strategy={} files={}",
            active_root.display(),
            option.id,
            plan.files.len()
        ));

        if let Err(error) = self.platform.prepare_runtime_directory(&active_root) {
            return Ok(self.fail_zapret_start(component_id, Some(&active_root), error.to_string()));
        }
        if let Err(error) = self.prepare_runtime_switches(&active_root) {
            return Ok(self.fail_zapret_start(component_id, Some(&active_root), error.to_string()));
        }
        if let Err(error) = self.ensure_zapret_user_lists(&active_root.join("lists")) {
            return Ok(self.fail_zapret_start(component_id, Some(&active_root), error.to_string()));
        }
        if let Err(error) = self.materialize_visible_runtime(&active_root) {
            return Ok(self.fail_zapret_start(component_id, Some(&active_root), error.to_string()));
        }
        let _ = self.apply_system_hosts_entries(&hosts_entries);

        let bin_dir = active_root.join("bin");
        let lists_dir = active_root.join("lists");
        let active_script = active_root.join(&option.name);
        if !active_script.is_file() {
            return Ok(self.fail_zapret_start(
                component_id,
                Some(&active_root),
                format!(
                    "Selected general was not materialized: {}",
                    active_script.display()
                ),
            ));
        }

        let posix_engine = match dialect {
            Dialect::Linux => bin_dir.join(NFQWS2_IMAGE),
            Dialect::Macos => bin_dir.join(UTUNWS2_IMAGE),
            Dialect::Windows => bin_dir.join(WINWS2_IMAGE),
        };
        if dialect == Dialect::Linux && !posix_engine.is_file() {
            return Ok(self.fail_zapret_start(
                component_id,
                Some(&active_root),
                format!(
                    "Unsupported: nfqws2 was not found in {}. Run scripts/build_nfqws2.sh to build the zapret2 runtime pack.",
                    posix_engine.display()
                ),
            ));
        }
        if dialect == Dialect::Macos && !posix_engine.is_file() {
            return Ok(self.fail_zapret_start(
                component_id,
                Some(&active_root),
                format!(
                    "Unsupported: utunws2 was not found in {}. Run scripts/build_macos_utunws2.sh to build the macOS zapret2 runtime pack.",
                    posix_engine.display()
                ),
            ));
        }
        if dialect == Dialect::Windows && !posix_engine.is_file() {
            return Ok(self.fail_zapret_start(
                component_id,
                Some(&active_root),
                format!(
                    "winws2.exe was not materialized: {}",
                    posix_engine.display()
                ),
            ));
        }

        let settings_json = serde_json::to_string(self.settings.values())?;
        let settings = self.settings.get().clone();
        let (adapter_indexes, remote_ips) = if dialect == Dialect::Windows {
            self.platform.vpn_priority_context().unwrap_or_default()
        } else {
            (Vec::new(), Vec::new())
        };
        let options = CommandOptions {
            script_path: Some(active_script.clone()),
            script_dir: Some(active_root.clone()),
            bin_dir: Some(bin_dir.clone()),
            lists_dir: Some(lists_dir),
            lua_dir: Some(active_root.join("lua")),
            youtube_ws_mode: Some(self.youtube_ws_mode()),
            game_filter_mode: Some(settings.zapret_game_filter_mode.clone()),
            adapter_indexes,
            remote_ips,
            diagnostic_runtime_override: self.diagnostic_override,
            ..CommandOptions::default()
        };
        let mut command_plan =
            match command::compile(&self.paths, &settings_json, &option.name, dialect, &options) {
                Ok(plan) => plan,
                Err(error) => {
                    return Ok(self.fail_zapret_start(
                        component_id,
                        Some(&active_root),
                        error.to_string(),
                    ));
                }
            };
        if !self.diagnostic_override || self.diagnostic_apply_routing {
            if let Err(error) = self.compose_routing(
                &mut command_plan,
                dialect,
                &settings_json,
                &bin_dir,
                &active_root,
                options.lists_dir.as_deref(),
                &active_root.join("lua"),
                &settings,
            ) {
                return Ok(self.fail_zapret_start(
                    component_id,
                    Some(&active_root),
                    error.to_string(),
                ));
            }
        }
        let qnum = if dialect == Dialect::Linux {
            let mut used = Vec::new();
            for candidate in qnum::DEFAULT_QNUM..=qnum::LAST_QNUM {
                if self.platform.queue_in_use(candidate).unwrap_or(false) {
                    used.push(candidate);
                }
            }
            match QnumAllocator::default().allocate_avoiding(&used) {
                Some(qnum) => qnum,
                None => {
                    return Ok(self.fail_zapret_start(
                        component_id,
                        Some(&active_root),
                        format!(
                            "no free NFQUEUE number in {}..={}; another capture tool owns every queue",
                            qnum::DEFAULT_QNUM,
                            qnum::LAST_QNUM
                        ),
                    ));
                }
            }
        } else {
            qnum::DEFAULT_QNUM
        };
        let mut command_plan = if dialect.is_posix_engine() {
            dialect::translate(
                command_plan,
                dialect,
                &DialectOptions {
                    qnum: (dialect == Dialect::Linux).then_some(qnum),
                    nfqws2_path: posix_engine.is_file().then_some(posix_engine.clone()),
                    base_dir: Some(bin_dir.clone()),
                    check_paths: true,
                },
            )
        } else {
            command_plan
        };
        // `--user` must live inside the @config file when one is generated:
        // zapret2 ignores every other argument when it reads an option file.
        if dialect == Dialect::Macos
            && !command_plan
                .argv
                .iter()
                .any(|arg| arg == "--user" || arg.starts_with("--user="))
        {
            if let Ok(user) = std::env::var("USER") {
                let user = user.trim();
                if !user.is_empty() && user != "root" {
                    command_plan.argv.insert(0, format!("--user={user}"));
                }
            }
        }
        self.last_engine_warnings = command_plan.warnings.clone();
        if command_plan.argv.is_empty() {
            return Ok(self.fail_zapret_start(
                component_id,
                Some(&active_root),
                "Failed to parse winws2 command from selected general file.",
            ));
        }

        let log_path = self.paths.logs_dir.join("zapret.log");
        if dialect.is_posix_engine() {
            append_launch_banner(
                &log_path,
                self.platform.capture_backend(),
                qnum,
                &command_plan,
            );
        }
        let log_offset = append_session_marker(&log_path);
        let program = if command_plan.executable.is_absolute() {
            command_plan.executable.clone()
        } else {
            let candidate = bin_dir.join(&command_plan.executable);
            if candidate.exists() {
                candidate
            } else {
                command_plan.executable.clone()
            }
        };
        self.log_lifecycle(format!(
            "preflight active_root={} script={} script_exists={} executable={} executable_exists={} argv_args={}",
            active_root.display(),
            active_script.display(),
            active_script.is_file(),
            program.display(),
            program.is_file(),
            command_plan.argv.len()
        ));
        let engine_args = match zen_core::engine_args::maybe_launch_via_file(
            &active_root,
            &program,
            &command_plan.argv,
        ) {
            Ok(args) => args,
            Err(error) => {
                self.log_lifecycle(format!(
                    "configuration rejected before launch active_root={} reason={}",
                    active_root.display(),
                    error
                ));
                return Ok(self.fail_zapret_start(
                    component_id,
                    Some(&active_root),
                    error.to_string(),
                ));
            }
        };
        if let Some((_, args_path)) = &engine_args {
            if let Err(error) = zen_core::engine_args::validate_args_file(args_path) {
                self.log_lifecycle(format!(
                    "engine config validation failed path={} reason={}",
                    args_path.display(),
                    error
                ));
                return Ok(self.fail_zapret_start(
                    component_id,
                    Some(&active_root),
                    error.to_string(),
                ));
            }
            self.log_lifecycle(format!(
                "launch mode=config_file path={} size_bytes={}",
                args_path.display(),
                std::fs::metadata(args_path)
                    .map(|meta| meta.len())
                    .unwrap_or(0)
            ));
        } else {
            self.log_lifecycle(format!(
                "launch mode=direct argv_args={} command_length={}",
                command_plan.argv.len(),
                zen_core::engine_args::command_line_length(&program, &command_plan.argv)
            ));
        }
        let launch_argv = engine_args
            .as_ref()
            .map(|(launch, _)| {
                launch
                    .get(1..)
                    .map(|rest| rest.to_vec())
                    .unwrap_or_default()
            })
            .unwrap_or_else(|| command_plan.argv.clone());
        let use_privileged = dialect == Dialect::Linux && !self.platform.is_elevated();
        let engine_pid: u32;
        #[cfg_attr(not(target_os = "linux"), allow(unused_assignments))]
        let mut handle: Option<ChildHandle> = None;
        if dialect == Dialect::Macos {
            let spec = CaptureLaunchSpec {
                program: program.clone(),
                args: launch_argv.clone(),
                cwd: bin_dir.clone(),
                log_path: log_path.clone(),
                plan: command_plan.capture.clone(),
            };
            match self.platform.launch_capture_engine(&spec) {
                Ok(pid) => {
                    self.privileged_pid = Some(pid);
                    engine_pid = pid;
                }
                Err(error) => {
                    let message =
                        admin_required_message(&error).unwrap_or_else(|| error.to_string());
                    return Ok(self.fail_zapret_start(component_id, Some(&active_root), message));
                }
            }
        } else if use_privileged {
            #[cfg(target_os = "linux")]
            {
                let mut argv = vec![program.to_string_lossy().into_owned()];
                argv.extend(launch_argv.clone());
                let capture = &command_plan.capture;
                let tcp = ports::format_port_ranges(
                    &capture
                        .tcp_out
                        .iter()
                        .chain(capture.tcp_in.iter())
                        .copied()
                        .collect::<Vec<_>>(),
                );
                let udp = ports::format_port_ranges(
                    &capture
                        .udp_out
                        .iter()
                        .chain(capture.udp_in.iter())
                        .copied()
                        .collect::<Vec<_>>(),
                );
                match privileged::start_engine(&argv, &tcp, &udp, &bin_dir, &log_path) {
                    Ok(pid) => {
                        self.privileged_pid = Some(pid);
                        engine_pid = pid;
                    }
                    Err(error) => {
                        return Ok(self.fail_zapret_start(component_id, Some(&active_root), error));
                    }
                }
            }
            #[cfg(not(target_os = "linux"))]
            {
                return Ok(self.fail_zapret_start(
                    component_id,
                    Some(&active_root),
                    "privileged engine launch is not supported on this platform",
                ));
            }
        } else {
            if dialect == Dialect::Linux {
                if let Err(error) = self.platform.check_capture_privileges() {
                    return Ok(self.fail_zapret_start(
                        component_id,
                        Some(&active_root),
                        error.to_string(),
                    ));
                }
                let capture = CaptureConfig::new(qnum, command_plan.capture.clone());
                if let Err(error) = self.platform.apply_capture(&capture) {
                    return Ok(self.fail_zapret_start(
                        component_id,
                        Some(&active_root),
                        format!("cannot install NFQUEUE rules: {error}"),
                    ));
                }
            }

            let mut env: Vec<(String, String)> = Vec::new();
            if let Some(lib_dir) = bin_dir.parent().map(|root| root.join("lib")) {
                if lib_dir.is_dir() {
                    env.push((
                        "LD_LIBRARY_PATH".to_string(),
                        lib_dir.to_string_lossy().into_owned(),
                    ));
                }
            }
            let spec = SpawnSpec {
                program,
                args: launch_argv,
                cwd: Some(bin_dir.clone()),
                env,
                stdout_log: Some(log_path.clone()),
                new_process_group: true,
            };
            let spawned = match self.platform.spawn(&spec) {
                Ok(handle) => handle,
                Err(error) => {
                    let message =
                        admin_required_message(&error).unwrap_or_else(|| error.to_string());
                    return Ok(self.fail_zapret_start(component_id, Some(&active_root), message));
                }
            };
            if dialect == Dialect::Linux {
                let _ = self.platform.set_capture_pid(spawned.pid);
            }
            engine_pid = spawned.pid;
            self.children.insert(component_id.to_string(), spawned);
            handle = Some(spawned);
        }
        self.log_lifecycle(format!(
            "engine spawned pid={} active_root={} owner=supervisor",
            engine_pid,
            active_root.display()
        ));

        let ready = if use_privileged {
            self.wait_privileged_ready(qnum)
        } else if dialect == Dialect::Linux {
            let handle = handle.as_ref().expect("direct engine handle");
            self.wait_linux_ready(handle, &log_path, log_offset)
        } else if dialect == Dialect::Macos {
            self.wait_macos_ready(engine_pid)
        } else {
            let image = command_plan
                .executable
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or(WINWS2_IMAGE)
                .to_string();
            let mut ready = false;
            for _ in 0..READINESS_ATTEMPTS {
                if self.platform.image_running(&image).unwrap_or(false) {
                    ready = true;
                    break;
                }
                // A launch rejected by configuration validation exits at once.
                // Stop polling instead of waiting the full readiness timeout.
                if let Some(child) = handle.as_ref() {
                    if !self.platform.is_alive(child) {
                        break;
                    }
                }
                std::thread::sleep(READINESS_INTERVAL);
            }
            ready
        };

        if !ready {
            let log_hint = recent_log_error(&log_path);
            let message = if !log_hint.is_empty() {
                log_hint
            } else if dialect == Dialect::Linux {
                format!(
                    "nfqws2 did not bind NFQUEUE {qnum}. Check that nftables/iptables is available and the log for the queue error."
                )
            } else if dialect == Dialect::Macos {
                "utunws2 did not stay running after utun/PF setup. Check zapret.log and the administrator authorization."
                    .to_string()
            } else if log_contains_all(&log_path, &["windivert", "capture is started"]) {
                "winws2 started but exited immediately. This script may not target the tested sites."
                    .to_string()
            } else {
                "winws2 did not start. Run app as Administrator and check antivirus exclusions for WinDivert."
                    .to_string()
            };
            self.log_lifecycle(format!(
                "engine readiness failed pid={} active_root={} reason={}",
                engine_pid,
                active_root.display(),
                message
            ));
            return Ok(self.fail_zapret_start(component_id, Some(&active_root), message));
        }

        if dialect == Dialect::Windows {
            let _ = std::fs::write(
                active_root.join(".driver_path_in_use"),
                format!("{}\n", unix_timestamp()),
            );
            self.track_active_driver_services();
        }

        self.log_lifecycle(format!(
            "engine ready pid={} active_root={} owner=supervisor",
            engine_pid,
            active_root.display()
        ));
        let state = ComponentState::running(component_id, engine_pid);
        self.states.insert(component_id.to_string(), state.clone());
        Ok(state)
    }

    /// Compose the stored `routing_rules` into the base command and merge the
    /// capture plan of every applied route (Python `_apply_routing_rules`).
    #[allow(clippy::too_many_arguments)]
    fn compose_routing(
        &mut self,
        command_plan: &mut command::CommandPlan,
        dialect: Dialect,
        settings_json: &str,
        bin_dir: &Path,
        active_root: &Path,
        lists_dir: Option<&Path>,
        lua_dir: &Path,
        settings: &AppSettings,
    ) -> Result<(), ActionError> {
        let rules = settings.routing_rules.clone();
        let normalized = routing::normalize_rules(&serde_json::Value::Array(rules.clone()));
        if rules.is_empty() || normalized.is_empty() {
            self.last_routing_report = json!({
                "applied": [],
                "skipped": [],
                "warnings": [],
            });
            return Ok(());
        }
        let options_by_id: HashMap<String, PathBuf> = self
            .general_options()
            .into_iter()
            .map(|option| (option.id, option.path))
            .collect();
        let mut strategies: HashMap<String, Vec<String>> = HashMap::new();
        let mut route_plans: Vec<(String, command::CommandPlan)> = Vec::new();
        for rule in &normalized {
            if !rule.enabled || rule.strategy_id.is_empty() {
                continue;
            }
            if strategies.contains_key(&rule.strategy_id) {
                continue;
            }
            let Some(original_script) =
                options_by_id.get(&rule.strategy_id).cloned().or_else(|| {
                    legacy_linux_strategy_alias(&rule.strategy_id, dialect)
                        .and_then(|alias| options_by_id.get(&alias).cloned())
                })
            else {
                continue;
            };
            if !original_script.is_file() {
                continue;
            }
            // Compile from the active runtime so `%~dp0`, lists and Lua point
            // at the files that were actually materialized (with services and
            // user overrides applied), not at the source bundle.
            let script = original_script
                .file_name()
                .map(|name| active_root.join(name))
                .filter(|candidate| candidate.is_file())
                .unwrap_or_else(|| original_script.clone());
            let route_options = CommandOptions {
                script_path: Some(script),
                script_dir: Some(active_root.to_path_buf()),
                bin_dir: Some(bin_dir.to_path_buf()),
                lists_dir: lists_dir.map(Path::to_path_buf),
                lua_dir: Some(lua_dir.to_path_buf()),
                include_service_extensions: Some(false),
                apply_vpn_priority: Some(false),
                youtube_ws_mode: Some(settings.youtube_ws_mode.clone()),
                game_filter_mode: Some(settings.zapret_game_filter_mode.clone()),
                ..CommandOptions::default()
            };
            let name = original_script
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or_default();
            match command::compile(&self.paths, settings_json, name, dialect, &route_options) {
                Ok(plan) => {
                    strategies.insert(rule.strategy_id.clone(), plan.argv.clone());
                    route_plans.push((rule.strategy_id.clone(), plan));
                }
                Err(error) => {
                    self.log_routing(&format!(
                        "route strategy {} failed to compile: {error}",
                        rule.strategy_id
                    ));
                }
            }
        }
        let composed = routing::compose_with_report(
            &command_plan.argv.clone(),
            &serde_json::Value::Array(rules.clone()),
            &strategies,
        );
        for issue in composed.warnings.iter().chain(composed.skipped.iter()) {
            self.log_routing(&format!(
                "{} [{}] {}: {}",
                issue.rule_id, issue.code, issue.level, issue.message
            ));
        }
        self.last_routing_report = json!({
            "applied": &composed.applied,
            "skipped": &composed.skipped,
            "warnings": &composed.warnings,
        });
        if composed.applied.is_empty() {
            return Ok(());
        }
        let applied_ids: HashSet<&str> = composed.applied.iter().map(String::as_str).collect();
        let applied_strategies: HashSet<String> = normalized
            .iter()
            .filter(|rule| applied_ids.contains(rule.id.as_str()))
            .map(|rule| rule.strategy_id.clone())
            .collect();
        command_plan.argv = composed.argv;
        for (strategy_id, plan) in route_plans {
            if applied_strategies.contains(&strategy_id) {
                merge_capture(&mut command_plan.capture, &plan.capture);
            }
        }
        Ok(())
    }

    fn log_routing(&self, message: &str) {
        let path = self.paths.logs_dir.join("routing.log");
        if let Some(parent) = path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        if let Ok(mut file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
        {
            let _ = writeln!(file, "{message}");
        }
    }

    /// Append a concise lifecycle line to `zapret.log` as `[zapret-zen] ...`.
    /// The leading bracket keeps readiness/log-error scanners from treating
    /// our diagnostics as engine output.
    fn log_lifecycle(&self, message: impl AsRef<str>) {
        append_lifecycle_line(&self.paths.logs_dir.join("zapret.log"), message.as_ref());
    }

    fn fail_zapret_start(
        &mut self,
        component_id: &str,
        active_root: Option<&Path>,
        message: impl Into<String>,
    ) -> ComponentState {
        let message = message.into();
        self.log_lifecycle(format!(
            "start failed active_root={} reason={}",
            active_root
                .map(|root| root.display().to_string())
                .unwrap_or_else(|| "-".to_string()),
            message
        ));
        if let Some(child) = self.children.remove(component_id) {
            let _ = self.platform.terminate(&child, DEFAULT_STOP_GRACE);
        }
        #[cfg(target_os = "linux")]
        if self.privileged_pid.take().is_some() {
            let _ = privileged::stop_engine();
        }
        if self.platform.name() == "macos" && self.privileged_pid.take().is_some() {
            let _ = self.platform.kill_image(UTUNWS2_IMAGE);
        }
        let _ = self.platform.teardown_capture();
        if self.platform.name() == "windows" {
            self.cleanup_zapret_driver_services(active_root);
            let _ = self.platform.kill_image(WINWS2_IMAGE);
            let _ = self.platform.kill_image(LEGACY_WINWS2_IMAGE);
        } else if self.platform.name() == "macos" {
            let _ = self.platform.kill_image(UTUNWS2_IMAGE);
        } else {
            let _ = self.platform.kill_image(NFQWS2_IMAGE);
        }
        if let Some(root) = active_root {
            self.reset_active_runtime_dir(root);
        }
        self.current_zapret_runtime = None;
        let state = ComponentState::error(component_id, message);
        self.states.insert(component_id.to_string(), state.clone());
        state
    }

    fn stop_zapret(&mut self) -> ComponentState {
        let active_root = self.current_zapret_runtime.take();
        self.log_lifecycle(format!(
            "stop requested active_root={} pid={:?}",
            active_root
                .as_ref()
                .map(|root| root.display().to_string())
                .unwrap_or_else(|| "-".to_string()),
            self.children.get(ZAPRET).map(|child| child.pid)
        ));
        #[cfg(target_os = "linux")]
        if self.privileged_pid.take().is_some() {
            let _ = privileged::stop_engine();
        }
        if self.platform.name() == "macos" && self.privileged_pid.take().is_some() {
            let _ = self.platform.kill_image(UTUNWS2_IMAGE);
        }
        if let Some(child) = self.children.remove(ZAPRET) {
            let _ = self.platform.terminate(&child, DEFAULT_STOP_GRACE);
        }
        let _ = self.platform.teardown_capture();
        if self.platform.name() == "windows" {
            self.cleanup_zapret_driver_services(active_root.as_deref());
            for _ in 0..8 {
                let _ = self.platform.kill_image(WINWS2_IMAGE);
                // Cleanup remnants of zapret v1: the app no longer starts it, but a
                // process from an older build may still hold WinDivert.
                let _ = self.platform.kill_image(LEGACY_WINWS2_IMAGE);
                if !self.platform.image_running(WINWS2_IMAGE).unwrap_or(false) {
                    break;
                }
                std::thread::sleep(Duration::from_millis(350));
            }
        } else if self.platform.name() == "macos" {
            let _ = self.platform.kill_image(UTUNWS2_IMAGE);
        } else {
            let _ = self.platform.kill_image(NFQWS2_IMAGE);
        }
        if let Some(root) = &active_root {
            self.reset_active_runtime_dir(root);
        }

        let running = self.platform.image_running(NFQWS2_IMAGE).unwrap_or(false)
            || self.platform.image_running(WINWS2_IMAGE).unwrap_or(false)
            || self.platform.image_running(UTUNWS2_IMAGE).unwrap_or(false);
        let mut state = ComponentState::stopped(ZAPRET);
        if running {
            state.status = STATUS_RUNNING.into();
            state.last_error = if self.platform.name() == "windows" {
                "Failed to stop winws2.exe".to_string()
            } else if self.platform.name() == "macos" {
                "Failed to stop utunws2".to_string()
            } else {
                "Failed to stop nfqws2".to_string()
            };
        }
        self.states.insert(ZAPRET.to_string(), state.clone());
        state
    }

    /// Linux readiness for a helper-started engine: the daemon must still own a
    /// live pid and report the NFQUEUE as bound.
    /// Non-Linux hosts never start the privileged helper.
    #[cfg(not(target_os = "linux"))]
    fn wait_privileged_ready(&self, _qnum: u16) -> bool {
        false
    }

    #[cfg(target_os = "linux")]
    fn wait_privileged_ready(&self, qnum: u16) -> bool {
        for _ in 0..LINUX_READY_ATTEMPTS {
            let Ok(status) = privileged::status() else {
                return false;
            };
            if status.get("pid").and_then(Value::as_u64).unwrap_or(0) == 0 {
                return false;
            }
            let bound = status
                .get("queue_bound")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            let status_qnum = status.get("qnum").and_then(Value::as_u64).unwrap_or(0);
            if bound && status_qnum == u64::from(qnum) {
                return true;
            }
            std::thread::sleep(LINUX_READY_INTERVAL);
        }
        false
    }

    /// macOS readiness: the privileged helper returned only after `utun50`
    /// exists and the PF anchor is loaded; make sure the engine is still alive
    /// and did not exit immediately after dropping privileges.
    fn wait_macos_ready(&self, pid: u32) -> bool {
        for _ in 0..8 {
            if !pid_alive(pid) {
                return false;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        pid_alive(pid)
    }

    /// Linux readiness: the process must still be alive and the log must show
    /// that it attached to the NFQUEUE. `nfqws2` has no `--check-listener`
    /// equivalent, so the log is the contract.
    fn wait_linux_ready(&self, handle: &ChildHandle, log_path: &Path, log_offset: u64) -> bool {
        for _ in 0..LINUX_READY_ATTEMPTS {
            if !self.platform.is_alive(handle) {
                return false;
            }
            if log_has_queue_binding(log_path, log_offset) {
                return true;
            }
            std::thread::sleep(LINUX_READY_INTERVAL);
        }
        self.platform.is_alive(handle) && log_has_queue_binding(log_path, log_offset)
    }

    fn general_options(&self) -> Vec<GeneralOption> {
        let mut options = Vec::new();
        let runtime_pack = self.platform.capabilities().runtime_pack;
        let posix = matches!(self.platform.capabilities().capture, "netfilter" | "utun");
        for bundle in runtime::get_zapret_bundles_for_pack(&self.paths, runtime_pack, true) {
            if is_foreign_strategy_bundle(&bundle.id, posix) {
                continue;
            }
            let Ok(entries) = std::fs::read_dir(&bundle.path) else {
                continue;
            };
            for entry in entries.flatten() {
                let path = entry.path();
                if !path.is_file() {
                    continue;
                }
                let Some(name) = path
                    .file_name()
                    .and_then(|name| name.to_str())
                    .map(str::to_string)
                else {
                    continue;
                };
                let lowered = name.to_ascii_lowercase();
                let is_script = lowered.ends_with(".bat")
                    || lowered.ends_with(".sh")
                    || lowered.ends_with(".conf");
                if !is_script || lowered.starts_with("service") {
                    continue;
                }
                options.push(GeneralOption {
                    id: format!("{}|{}", bundle.id, name),
                    name,
                    bundle_id: bundle.id.clone(),
                    bundle_title: bundle.title.clone(),
                    path,
                });
            }
        }
        options.sort_by_key(general_sort_key);
        options
    }

    fn resolve_selected_general(&self) -> Option<GeneralOption> {
        let options = self.general_options();
        let selected = self.settings.get().selected_zapret_general.clone();
        options
            .iter()
            .find(|option| option.id == selected)
            .cloned()
            .or_else(|| options.into_iter().next())
    }

    /// Windows-only arguments that get dropped when `option` is compiled for
    /// `nfqws2`. Empty means the strategy works as written on POSIX.
    fn option_windows_only_losses(&self, option: &GeneralOption, dialect: Dialect) -> Vec<String> {
        if !dialect.is_posix_engine() {
            return Vec::new();
        }
        let Ok(settings_json) = serde_json::to_string(self.settings.values()) else {
            return Vec::new();
        };
        let settings = self.settings.get();
        let runtime_pack = self.platform.capabilities().runtime_pack;
        let runtime_root = self.paths.zapret_runtime(runtime_pack);
        let bundle_root = option
            .path
            .parent()
            .map(Path::to_path_buf)
            .unwrap_or_else(|| runtime_root.clone());
        let pick = |name: &str| {
            let in_bundle = bundle_root.join(name);
            if in_bundle.is_dir() {
                in_bundle
            } else {
                runtime_root.join(name)
            }
        };
        let bin_dir = pick("bin");
        let lists_dir = pick("lists");
        let lua_dir = pick("lua");
        let options = CommandOptions {
            script_path: Some(option.path.clone()),
            script_dir: Some(bundle_root),
            bin_dir: Some(bin_dir.clone()),
            lists_dir: Some(lists_dir),
            lua_dir: Some(lua_dir),
            youtube_ws_mode: Some(self.youtube_ws_mode()),
            game_filter_mode: Some(settings.zapret_game_filter_mode.clone()),
            diagnostic_runtime_override: self.diagnostic_override,
            check_paths: Some(false),
            ..CommandOptions::default()
        };
        let Ok(plan) =
            command::compile(&self.paths, &settings_json, &option.name, dialect, &options)
        else {
            return Vec::new();
        };
        let translated = dialect::translate(
            plan,
            dialect,
            &DialectOptions {
                qnum: (dialect == Dialect::Linux).then_some(qnum::DEFAULT_QNUM),
                nfqws2_path: Some(if dialect == Dialect::Macos {
                    bin_dir.join(UTUNWS2_IMAGE)
                } else {
                    bin_dir.join(NFQWS2_IMAGE)
                }),
                base_dir: Some(bin_dir),
                check_paths: false,
            },
        );
        zen_core::diagnostics::windows_only_losses(&translated.warnings)
    }

    /// First enabled strategy that survives Linux translation without losing
    /// Windows-only arguments. The selected option itself is skipped.
    fn find_clean_general_fallback(
        &self,
        selected: &GeneralOption,
        dialect: Dialect,
    ) -> Option<GeneralOption> {
        self.general_options()
            .into_iter()
            .filter(|candidate| candidate.id != selected.id)
            .find(|candidate| {
                self.option_windows_only_losses(candidate, dialect)
                    .is_empty()
            })
    }

    fn prepare_runtime_switches(&self, root: &Path) -> Result<(), ActionError> {
        let settings = self.settings.get();
        let fortnite = settings
            .selected_service_ids
            .iter()
            .any(|id| id == "fortnite");
        let utils_dir = root.join("utils");
        let lists_dir = root.join("lists");
        std::fs::create_dir_all(&utils_dir)?;
        std::fs::create_dir_all(&lists_dir)?;

        let youtube_mode = self.youtube_ws_mode();
        ensure_youtube_ws_file(&utils_dir.join(YOUTUBE_WS_FILENAME), &youtube_mode)?;

        let mut ipset_mode = settings.zapret_ipset_mode.trim().to_ascii_lowercase();
        if fortnite {
            ipset_mode = "any".to_string();
        }
        let ipset_all = lists_dir.join("ipset-all.txt");
        match ipset_mode.as_str() {
            "none" => std::fs::write(&ipset_all, "203.0.113.113/32\n")?,
            "any" => std::fs::write(&ipset_all, "")?,
            _ => {
                if !ipset_all.exists() {
                    std::fs::write(&ipset_all, "")?;
                }
            }
        }

        let mut game_mode =
            normalize_game_filter_mode(&settings.zapret_game_filter_mode).to_string();
        if fortnite {
            game_mode = "all".to_string();
        }
        let game_flag = utils_dir.join("game_filter.enabled");
        if game_mode != "disabled" {
            let (runtime_mode, tcp_range, udp_range) = read_runtime_game_filter(root);
            let (tcp_range, udp_range) = if runtime_mode == game_mode {
                (tcp_range, udp_range)
            } else {
                (String::new(), String::new())
            };
            std::fs::write(
                &game_flag,
                build_game_filter_text(&game_mode, &tcp_range, &udp_range),
            )?;
        } else if game_flag.exists() {
            std::fs::remove_file(&game_flag)?;
        }
        Ok(())
    }

    fn ensure_zapret_user_lists(&self, lists_dir: &Path) -> Result<(), ActionError> {
        std::fs::create_dir_all(lists_dir)?;
        for filename in USER_LIST_FILES {
            let source = self.paths.configs_dir.join(filename);
            let target = lists_dir.join(filename);
            if let Some(content) = read_text_lossy(&source) {
                std::fs::write(&target, content)?;
                continue;
            }
            if !target.exists() {
                std::fs::write(&target, "")?;
            }
        }
        Ok(())
    }

    fn materialize_visible_runtime(&self, active_root: &Path) -> Result<(), ActionError> {
        let target = self.paths.merged_runtime_dir.join("zapret");
        if target.exists() {
            let _ = std::fs::remove_dir_all(&target);
        }
        runtime::copy_tree_filtered(active_root, &target)
            .map_err(|error| ActionError::new(error.to_string()))
    }

    fn track_active_driver_services(&mut self) {
        for name in DRIVER_SERVICES {
            if self.platform.service_exists(name) {
                self.app_started_services.insert(name.to_string());
            }
        }
    }

    fn cleanup_zapret_driver_services(&mut self, runtime_root: Option<&Path>) {
        if self.platform.name() != "windows" {
            self.app_started_services.clear();
            return;
        }
        let install_root = self.paths.install_root.clone();
        let reference_root = runtime_root.unwrap_or(&install_root);
        for name in DRIVER_SERVICES {
            if !self.platform.service_exists(name) {
                self.app_started_services.remove(name);
                continue;
            }
            if !name.eq_ignore_ascii_case("zapret") {
                let Ok(Some(image_path)) = self.platform.service_image_path(name) else {
                    continue;
                };
                if image_path.is_empty() || !path_mentions_runtime(&image_path, reference_root) {
                    continue;
                }
            }
            let _ = self.platform.stop_service(name);
            for _ in 0..10 {
                let state = self.platform.service_state(name).unwrap_or_default();
                if state.is_empty() || state.eq_ignore_ascii_case("STOPPED") {
                    break;
                }
                std::thread::sleep(Duration::from_millis(500));
            }
            let _ = self.platform.delete_service(name);
            self.app_started_services.remove(name);
        }
    }

    fn driver_service_references_runtime(&self, runtime_root: &Path) -> bool {
        for name in DRIVER_SERVICES {
            if !self.platform.service_exists(name) {
                continue;
            }
            if let Ok(Some(image_path)) = self.platform.service_image_path(name) {
                if path_mentions_runtime(&image_path, runtime_root) {
                    return true;
                }
            }
        }
        false
    }

    fn reset_active_runtime_dir(&mut self, active_root: &Path) {
        let marker = active_root.join(".driver_path_in_use");
        if marker.exists() && active_root.join("bin").join("WinDivert64.sys").exists() {
            self.cleanup_zapret_driver_services(Some(active_root));
            if self.driver_service_references_runtime(active_root) {
                return;
            }
        }
        for _ in 0..6 {
            match std::fs::remove_dir_all(active_root) {
                Ok(()) => return,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => return,
                Err(_) => std::thread::sleep(Duration::from_millis(350)),
            }
        }
        let _ = std::fs::remove_dir_all(active_root);
    }
}

/// Bundled strategy packs for the other platform must not appear in the list:
/// on Linux the Windows `netzapret` copy duplicates `netzapret-linux` and
/// would otherwise win ties in smart auto-select.
fn is_foreign_strategy_bundle(bundle_id: &str, linux: bool) -> bool {
    if linux {
        matches!(bundle_id, "zapret" | "netzapret")
    } else {
        bundle_id.ends_with("-linux")
    }
}

/// Old Linux settings may still point at `netzapret|X` (the Windows bundle ID)
/// after the platform bundle filter. Resolve it to the Linux copy when it exists.
fn legacy_linux_strategy_alias(strategy_id: &str, dialect: Dialect) -> Option<String> {
    if !dialect.is_posix_engine() {
        return None;
    }
    if let Some(name) = strategy_id.strip_prefix("netzapret|") {
        return Some(format!("netzapret-linux|{name}"));
    }
    if let Some(name) = strategy_id.strip_prefix("zapret|") {
        return Some(format!("base|{name}"));
    }
    None
}

fn general_sort_key(option: &GeneralOption) -> (u8, i32, String) {
    let lowered = option.name.to_ascii_lowercase();
    let number = alt_number(&lowered)
        .or_else(|| (lowered == "general.bat").then_some(0))
        .unwrap_or(-1);
    let modified_rank = if option.bundle_id == "windows-strategies" {
        1
    } else {
        0
    };
    (modified_rank, -number, lowered)
}

fn alt_number(lowered: &str) -> Option<i32> {
    let index = lowered.find("alt")?;
    let digits: String = lowered[index + 3..]
        .trim_start()
        .chars()
        .take_while(|ch| ch.is_ascii_digit())
        .collect();
    if digits.is_empty() {
        None
    } else {
        digits.parse().ok()
    }
}

fn normalize_youtube_ws_mode(mode: &str) -> String {
    let normalized = mode.trim().to_ascii_lowercase();
    if YOUTUBE_WS_MODES.contains(&normalized.as_str()) {
        normalized
    } else {
        DEFAULT_YOUTUBE_WS_MODE.to_string()
    }
}

fn ensure_youtube_ws_file(path: &Path, mode: &str) -> Result<bool, ActionError> {
    let normalized = normalize_youtube_ws_mode(mode);
    let desired = format!("mode={normalized}\n");
    if read_text_lossy(path).is_some_and(|existing| existing == desired) {
        return Ok(false);
    }
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    std::fs::write(path, desired)?;
    Ok(true)
}

fn normalize_game_filter_mode(mode: &str) -> &'static str {
    match mode.trim().to_ascii_lowercase().as_str() {
        "all" | "tcpudp" => "all",
        "tcp" => "tcp",
        "udp" => "udp",
        _ => "disabled",
    }
}

fn read_runtime_game_filter(root: &Path) -> (String, String, String) {
    let path = root.join("utils").join("game_filter.enabled");
    let Some(text) = read_text_lossy(&path) else {
        return ("disabled".to_string(), String::new(), String::new());
    };
    parse_game_filter(&text)
}

fn parse_game_filter(text: &str) -> (String, String, String) {
    let mut mode = "disabled".to_string();
    let mut tcp_range = DEFAULT_GAME_FILTER_RANGE.to_string();
    let mut udp_range = DEFAULT_GAME_FILTER_RANGE.to_string();
    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with(';') || line.starts_with('#') {
            continue;
        }
        let (key, value) = match line.split_once('=') {
            Some((key, value)) => (key.trim().to_ascii_lowercase(), value.trim()),
            None => (line.to_ascii_lowercase(), ""),
        };
        match key.as_str() {
            "mode" => mode = normalize_game_filter_mode(value).to_string(),
            "all" | "tcpudp" => mode = "all".to_string(),
            "tcp" => {
                if value.is_empty() {
                    mode = "tcp".to_string();
                } else if let Some(validated) = validate_port_ranges(value) {
                    tcp_range = validated;
                }
            }
            "udp" => {
                if value.is_empty() {
                    mode = "udp".to_string();
                } else if let Some(validated) = validate_port_ranges(value) {
                    udp_range = validated;
                }
            }
            _ => {}
        }
    }
    (mode, tcp_range, udp_range)
}

fn validate_port_ranges(value: &str) -> Option<String> {
    let text: String = value.chars().filter(|ch| !ch.is_whitespace()).collect();
    if text.is_empty() {
        return None;
    }
    let text = text.replace(';', ",");
    for item in text.split(',') {
        let parts: Vec<&str> = item.split('-').collect();
        if parts.len() > 2 {
            return None;
        }
        for part in &parts {
            if part.is_empty() || part.len() > 5 || !part.chars().all(|ch| ch.is_ascii_digit()) {
                return None;
            }
        }
        let start: u32 = parts[0].parse().ok()?;
        let end: u32 = parts.get(1).copied().unwrap_or(parts[0]).parse().ok()?;
        if start < 1 || end > 65535 || start > end {
            return None;
        }
    }
    Some(text)
}

fn build_game_filter_text(mode: &str, tcp: &str, udp: &str) -> String {
    let tcp = validate_port_ranges(tcp).unwrap_or_else(|| DEFAULT_GAME_FILTER_RANGE.to_string());
    let udp = validate_port_ranges(udp).unwrap_or_else(|| DEFAULT_GAME_FILTER_RANGE.to_string());
    format!("mode={mode}\ntcp={tcp}\nudp={udp}\n")
}

fn read_text_lossy(path: &Path) -> Option<String> {
    std::fs::read(path)
        .ok()
        .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
}

fn recent_log_error(path: &Path) -> String {
    let Some(text) = read_text_lossy(path) else {
        return String::new();
    };
    let lines: Vec<&str> = text.lines().collect();
    for line in lines.iter().rev().take(80) {
        let line = line.trim();
        if line.is_empty() || line.starts_with('[') {
            continue;
        }
        let lowered = line.to_ascii_lowercase();
        if lowered.contains("windivert initialized") || lowered.contains("capture is started") {
            continue;
        }
        if lowered.contains("error") || lowered.contains("failed") || lowered.contains("windivert")
        {
            return line.to_string();
        }
    }
    String::new()
}

/// Last non-empty log line, ignoring bracketed prefixes, for workers whose log
/// has no `error`/`failed` marker.
fn recent_log_line(path: &Path) -> Option<String> {
    let text = read_text_lossy(path)?;
    text.lines()
        .rev()
        .map(str::trim)
        .find(|line| !line.is_empty() && !line.starts_with('['))
        .map(str::to_string)
}

/// Best error hint from the tg-ws-proxy stdout and `--log-file` logs.
fn tg_proxy_log_hint(paths: &[PathBuf]) -> String {
    for path in paths.iter().rev() {
        let hint = recent_log_error(path);
        if !hint.is_empty() {
            return hint;
        }
    }
    for path in paths.iter().rev() {
        if let Some(line) = recent_log_line(path) {
            return line;
        }
    }
    String::new()
}

/// Names to probe for the Rust proxy binary, with the platform executable
/// suffix when needed.
#[cfg(target_os = "linux")]
fn pid_alive(pid: u32) -> bool {
    Path::new(&format!("/proc/{pid}")).exists()
}

#[cfg(target_os = "macos")]
fn pid_alive(pid: u32) -> bool {
    std::process::Command::new("/bin/kill")
        .arg("-0")
        .arg(pid.to_string())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

#[cfg(not(any(target_os = "linux", target_os = "macos")))]
fn pid_alive(_pid: u32) -> bool {
    false
}

fn tg_proxy_binary_names(windows: bool) -> Vec<String> {
    if windows {
        vec![
            format!("{TG_WS_PROXY_BINARY}.exe"),
            TG_WS_PROXY_BINARY.to_string(),
        ]
    } else {
        vec![TG_WS_PROXY_BINARY.to_string()]
    }
}

/// 128-bit secret as 32 lowercase hex characters.
///
/// Derives entropy from `RandomState` (seeded from the OS) rather than adding a
/// random-number dependency to the supervisor crate.
fn generate_secret() -> String {
    use std::collections::hash_map::RandomState;
    use std::hash::{BuildHasher, Hasher};

    let state = RandomState::new();
    let mut secret = String::with_capacity(32);
    for counter in 0u64..2 {
        let mut hasher = state.build_hasher();
        hasher.write_u64(counter);
        hasher.write_u64(u64::from(std::process::id()));
        hasher.write_u64(unix_timestamp());
        secret.push_str(&format!("{:016x}", hasher.finish()));
    }
    secret
}

fn log_contains_all(path: &Path, phrases: &[&str]) -> bool {
    let Some(text) = read_text_lossy(path) else {
        return false;
    };
    let lowered = text.to_ascii_lowercase();
    phrases
        .iter()
        .all(|phrase| lowered.contains(&phrase.to_ascii_lowercase()))
}

/// `nfqws2` prints the queue it attached to; this is the Linux readiness signal.
///
/// Only bytes written after the current session marker count: a queue line from
/// a previous run must not make a fresh process look ready.
fn log_has_queue_binding(path: &Path, offset: u64) -> bool {
    let Some(bytes) = std::fs::read(path).ok() else {
        return false;
    };
    let start = usize::try_from(offset)
        .unwrap_or(usize::MAX)
        .min(bytes.len());
    let lowered = String::from_utf8_lossy(&bytes[start..]).to_ascii_lowercase();
    ["queue", "qnum", "nfqueue", "listening"]
        .iter()
        .any(|phrase| lowered.contains(phrase))
}

/// Record what is about to be launched, before the session marker.
///
/// Written ahead of the marker on purpose: the readiness scan only looks at
/// bytes after it, so our own diagnostic lines must not look like an NFQUEUE
/// binding. Every line starts with `[`, which `recent_log_error` skips too.
///
/// The firewall side of the same launch goes to `zapret-capture.log`, one
/// command per line with its `stderr` - `nfqws2` never starts when a queue rule
/// is rejected, so the engine log alone cannot explain it.
fn append_launch_banner(path: &Path, backend: &str, qnum: u16, plan: &command::CommandPlan) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
    else {
        return;
    };
    let (dialect_name, queue) = if backend == "utun" {
        ("macos", String::new())
    } else {
        ("linux", format!(" qnum={qnum}"))
    };
    let _ = writeln!(
        file,
        "[zapret-zen] launch dialect={dialect_name} capture_backend={backend}{queue}"
    );
    let _ = writeln!(file, "[zapret-zen] plan {}", plan.capture);
    let _ = writeln!(file, "[zapret-zen] exec {}", plan.executable.display());
    for argument in &plan.argv {
        let _ = writeln!(file, "[zapret-zen] argv {argument}");
    }
    for warning in &plan.warnings {
        let _ = writeln!(file, "[zapret-zen] warning {warning}");
    }
}

/// Append one lifecycle diagnostic line, sanitizing embedded newlines.
fn append_lifecycle_line(path: &Path, message: &str) {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
    else {
        return;
    };
    let single_line = message.replace(['\r', '\n'], " ");
    let _ = writeln!(file, "[zapret-zen] {single_line}");
}

/// Append the session marker and return the file length after it.
fn append_session_marker(path: &Path) -> u64 {
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
    else {
        return 0;
    };
    let _ = writeln!(file, "{SESSION_MARKER_PREFIX}{}]", unix_timestamp());
    file.metadata().map(|metadata| metadata.len()).unwrap_or(0)
}

fn unix_timestamp() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0)
}

fn admin_required_message(error: &PlatformError) -> Option<String> {
    match error {
        PlatformError::Io(error) if error.raw_os_error() == Some(740) => {
            Some("Administrator rights are required for winws2/WinDivert.".to_string())
        }
        _ => None,
    }
}

fn path_mentions_runtime(image_path: &str, runtime_root: &Path) -> bool {
    let raw = image_path.trim().trim_matches('"').to_ascii_lowercase();
    if raw.is_empty() {
        return false;
    }
    let runtime =
        std::fs::canonicalize(runtime_root).unwrap_or_else(|_| runtime_root.to_path_buf());
    raw.contains(&runtime.to_string_lossy().to_ascii_lowercase())
}

fn merge_capture(target: &mut command::CapturePlan, source: &command::CapturePlan) {
    for (destination, values) in [
        (&mut target.tcp_out, &source.tcp_out),
        (&mut target.udp_out, &source.udp_out),
        (&mut target.tcp_in, &source.tcp_in),
        (&mut target.udp_in, &source.udp_in),
    ] {
        for range in values {
            if !destination.contains(range) {
                destination.push(*range);
            }
        }
    }
    for raw in &source.raw_parts {
        if !target.raw_parts.contains(raw) {
            target.raw_parts.push(raw.clone());
        }
    }
}

fn string_field(item: &Value, key: &str) -> String {
    item.get(key).map(python_str).unwrap_or_default()
}

fn string_list_field(item: &Value, key: &str) -> Vec<String> {
    item.get(key)
        .and_then(Value::as_array)
        .map(|items| items.iter().map(python_str).collect())
        .unwrap_or_default()
}

fn source_type(item: &Value) -> String {
    let value = string_field(item, "source_type");
    if value.is_empty() {
        "generic".to_string()
    } else {
        value
    }
}

fn index_category(item: &Value) -> String {
    let value = string_field(item, "category");
    if value.is_empty() {
        "general".to_string()
    } else {
        value
    }
}

pub(crate) fn copy_directory(source: &Path, target: &Path) -> Result<(), ActionError> {
    std::fs::create_dir_all(target)?;
    for entry in std::fs::read_dir(source)?.flatten() {
        let path = entry.path();
        let destination = target.join(entry.file_name());
        if path.is_dir() {
            copy_directory(&path, &destination)?;
        } else if path.is_file() {
            std::fs::copy(&path, &destination)?;
        }
    }
    Ok(())
}

fn sanitize_installed_mod(item: &Value) -> Value {
    json!({
        "id": string_field(item, "id"),
        "version": string_field(item, "version"),
        "path": string_field(item, "path"),
        "name": string_field(item, "name"),
        "author": string_field(item, "author"),
        "description": string_field(item, "description"),
        "source_url": string_field(item, "source_url"),
        "enabled": item.get("enabled").is_some_and(python_truthy),
        "source_type": source_type(item),
        "general_scripts": string_list_field(item, "general_scripts"),
        "emoji": string_field(item, "emoji"),
        "installed_at": string_field(item, "installed_at"),
    })
}

fn sanitize_index_item(item: &Value) -> Value {
    json!({
        "id": string_field(item, "id"),
        "name": string_field(item, "name"),
        "description": string_field(item, "description"),
        "author": string_field(item, "author"),
        "version": string_field(item, "version"),
        "source_url": string_field(item, "source_url"),
        "category": index_category(item),
        "tags": string_list_field(item, "tags"),
        "dependencies": string_list_field(item, "dependencies"),
        "conflicts": string_list_field(item, "conflicts"),
        "changelog": string_field(item, "changelog"),
    })
}

fn order_selected_service_ids(selected: &HashSet<String>, catalog: &ServiceCatalog) -> Vec<String> {
    let mut ordered = Vec::new();
    for id in service_rules::SERVICE_PRESET_ORDER {
        if selected.contains(id) && !ordered.iter().any(|item| item == id) {
            ordered.push(id.to_string());
        }
    }
    for service in &catalog.services {
        if selected.contains(&service.id) && !ordered.contains(&service.id) {
            ordered.push(service.id.clone());
        }
    }
    ordered
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    use super::*;
    use crate::testing::FakePlatform;

    fn temp_paths(tag: &str) -> AppPaths {
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let root =
            std::env::temp_dir().join(format!("zen-supervisor-{tag}-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        AppPaths::portable(root)
    }

    fn write_components(paths: &AppPaths) {
        let path = paths.components_path();
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(
            path,
            r#"[{"id":"zapret","name":"Zapret","command":["cmd.exe","/c","general.bat"]}]"#,
        )
        .unwrap();
    }

    fn write_runtime(paths: &AppPaths) {
        let base = paths.base_zapret_runtime();
        for folder in ["bin", "lists", "lua", "utils"] {
            std::fs::create_dir_all(base.join(folder)).unwrap();
        }
        std::fs::write(
            base.join("general.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80 --new\n",
        )
        .unwrap();
        std::fs::write(base.join("bin").join(WINWS2_IMAGE), b"").unwrap();
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn privileged_engine_state_does_not_need_a_child_handle() {
        let (mut supervisor, _fake) = supervisor("privileged-state");
        supervisor.privileged_pid = Some(std::process::id());
        supervisor.states.insert(
            ZAPRET.to_string(),
            ComponentState::running(ZAPRET, std::process::id()),
        );
        assert_eq!(supervisor.state(ZAPRET).status, STATUS_RUNNING);

        supervisor.privileged_pid = Some(u32::MAX - 1);
        let state = supervisor.state(ZAPRET);
        assert_eq!(state.status, STATUS_STOPPED);
        assert!(state.pid.is_none());
    }

    fn supervisor(tag: &str) -> (Supervisor, FakePlatform) {
        let paths = temp_paths(tag);
        write_components(&paths);
        write_runtime(&paths);
        let fake = FakePlatform::new();
        let supervisor =
            Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
        (supervisor, fake)
    }

    fn write_linux_runtime(paths: &AppPaths) {
        let base = paths.zapret_runtime(zen_core::paths::LINUX_RUNTIME_PACK);
        for folder in ["bin", "lists", "lua", "utils"] {
            std::fs::create_dir_all(base.join(folder)).unwrap();
        }
        std::fs::write(
            base.join("general.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80,443 --filter-tcp=443 --new\n",
        )
        .unwrap();
        std::fs::write(base.join("bin").join(NFQWS2_IMAGE), b"").unwrap();
    }

    fn supervisor_linux(tag: &str) -> (Supervisor, FakePlatform) {
        let paths = temp_paths(tag);
        write_components(&paths);
        write_linux_runtime(&paths);
        let fake = FakePlatform::linux();
        let supervisor =
            Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
        (supervisor, fake)
    }

    fn write_degraded_script(supervisor: &Supervisor) -> PathBuf {
        let runtime = supervisor
            .paths
            .zapret_runtime(zen_core::paths::LINUX_RUNTIME_PACK);
        let path = runtime.join("degraded.bat");
        std::fs::write(
            &path,
            "\"%BIN%winws2.exe\" --wf-tcp-out=80,443 --wf-raw-part=@discord.txt --filter-tcp=443 --name=bad\n",
        )
        .unwrap();
        path
    }

    #[test]
    fn degraded_linux_strategy_switches_to_clean_fallback() {
        let (mut supervisor, fake) = supervisor_linux("degraded-fallback");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        queue_log_on_spawn(&fake, &supervisor);
        write_degraded_script(&supervisor);
        supervisor
            .settings
            .update(|settings| {
                settings.selected_zapret_general = "base|degraded.bat".into();
            })
            .unwrap();

        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, STATUS_RUNNING);
        assert_eq!(
            supervisor.settings.get().selected_zapret_general,
            "base|general.bat"
        );
        let warning = supervisor.snapshot()["strategy_warning"]
            .as_str()
            .unwrap_or_default()
            .to_string();
        assert!(warning.contains("degraded.bat"), "{warning}");
        assert!(warning.contains("general.bat"), "{warning}");
        let spawned = fake.state.spawned.lock().unwrap();
        assert_eq!(spawned.len(), 1);
        assert!(
            !spawned[0]
                .args
                .iter()
                .any(|arg| arg.contains("--wf-raw-part")),
            "degraded strategy must not be launched"
        );
        assert!(spawned[0].args.iter().any(|arg| arg == "--filter-tcp=443"));
    }

    #[test]
    fn degraded_linux_strategy_without_clean_fallback_is_refused() {
        let (mut supervisor, fake) = supervisor_linux("degraded-refuse");
        let runtime = supervisor
            .paths
            .zapret_runtime(zen_core::paths::LINUX_RUNTIME_PACK);
        std::fs::remove_file(runtime.join("general.bat")).unwrap();
        write_degraded_script(&supervisor);
        supervisor
            .settings
            .update(|settings| {
                settings.selected_zapret_general = "base|degraded.bat".into();
            })
            .unwrap();

        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(
            state.last_error.contains("Windows-only"),
            "{}",
            state.last_error
        );
        assert!(fake.state.spawned.lock().unwrap().is_empty());
        let warning = supervisor.snapshot()["strategy_warning"]
            .as_str()
            .unwrap_or_default()
            .to_string();
        assert!(warning.contains("degraded.bat"), "{warning}");
    }

    #[test]
    fn linux_general_options_skip_windows_strategy_bundle() {
        let (supervisor, _fake) = supervisor_linux("bundle-filter");
        let strategies = supervisor.paths.strategies_dir();
        for bundle in ["netzapret", "netzapret-linux"] {
            let dir = strategies.join(bundle);
            std::fs::create_dir_all(&dir).unwrap();
            std::fs::write(
                dir.join("general.bat"),
                "\"%BIN%winws2.exe\" --filter-tcp=443 --new\n",
            )
            .unwrap();
        }
        let ids: Vec<String> = supervisor
            .general_options()
            .into_iter()
            .map(|option| option.id)
            .collect();
        assert!(ids.iter().any(|id| id.starts_with("netzapret-linux|")));
        assert!(!ids.iter().any(|id| id.starts_with("netzapret|")));
    }

    #[test]
    fn legacy_netzapret_rule_maps_to_linux_bundle() {
        assert_eq!(
            legacy_linux_strategy_alias("netzapret|Default v3 (game filter).bat", Dialect::Linux)
                .as_deref(),
            Some("netzapret-linux|Default v3 (game filter).bat")
        );
        assert_eq!(
            legacy_linux_strategy_alias("netzapret|X", Dialect::Windows),
            None
        );
    }

    #[test]
    fn diagnostic_override_still_starts_degraded_linux_strategy() {
        let (mut supervisor, fake) = supervisor_linux("degraded-diagnostic");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        queue_log_on_spawn(&fake, &supervisor);
        write_degraded_script(&supervisor);
        supervisor
            .settings
            .update(|settings| {
                settings.selected_zapret_general = "base|degraded.bat".into();
            })
            .unwrap();
        supervisor.set_diagnostic_override(true);

        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, STATUS_RUNNING);
        assert_eq!(
            supervisor.settings.get().selected_zapret_general,
            "base|degraded.bat"
        );
        assert!(supervisor.snapshot()["strategy_warning"].is_null());
    }

    #[test]
    fn installed_mods_repairs_a_stale_legacy_path() {
        let (supervisor, _fake) = supervisor("legacy-mods");
        let mod_root = supervisor.paths.mods_dir.join("legacy-pack");
        std::fs::create_dir_all(mod_root.join("lists")).unwrap();
        std::fs::write(
            mod_root.join("mod.json"),
            r#"{"name":"Legacy","version":"1","core":"zapret2"}"#,
        )
        .unwrap();
        std::fs::write(
            mod_root.join("lists").join("list-general.txt"),
            "example.com\n",
        )
        .unwrap();

        // What a 3.0 profile looked like after updating: the mod was copied to
        // ~/.zapret-zen/mods, but installed_mods.json still names the old XDG
        // directory.
        let stale = PathBuf::from("/nonexistent/old-profile/mods/legacy-pack");
        let installed = serde_json::json!([{
            "id": "legacy-pack",
            "name": "Legacy",
            "path": stale.to_string_lossy(),
            "enabled": true,
            "source_type": "zapret_bundle",
        }]);
        std::fs::write(
            supervisor.paths.installed_mods_path(),
            serde_json::to_string_pretty(&installed).unwrap() + "\n",
        )
        .unwrap();

        let payload = supervisor.installed_mods_payload();
        let entry = payload
            .iter()
            .find(|item| string_field(item, "id") == "legacy-pack")
            .expect("mod stays installed");
        assert_eq!(PathBuf::from(string_field(entry, "path")), mod_root);

        let persisted = read_json_value(&supervisor.paths.installed_mods_path(), Value::Null);
        assert_eq!(
            PathBuf::from(string_field(&persisted[0], "path")),
            supervisor.paths.mods_dir.join("legacy-pack")
        );
    }

    #[test]
    fn app_update_context_reports_the_windows_install() {
        let (supervisor, _) = supervisor("ctx-windows");
        let context = supervisor.app_update_context();
        assert_eq!(context["method"], "windows");
        assert_eq!(context["managed_by_package_manager"], false);
        assert_eq!(context["self_update_allowed"], true);
        assert_eq!(context["supports_silent_staging"], true);
        assert_eq!(context["requires_elevation"], false);
        let expected_arch = if cfg!(target_arch = "aarch64") {
            "aarch64"
        } else {
            "x86_64"
        };
        assert_eq!(context["target_arch"], expected_arch);
    }

    fn queue_log_on_spawn(fake: &FakePlatform, supervisor: &Supervisor) {
        *fake.state.spawn_log.lock().unwrap() = Some((
            supervisor.paths.logs_dir.join("zapret.log"),
            "nfqws2: attached to queue 200".to_string(),
        ));
    }

    #[test]
    fn snapshot_has_the_python_shape() {
        let (supervisor, _) = supervisor("snapshot");
        let snapshot = supervisor.snapshot();
        assert!(snapshot.get("components").unwrap().is_array());
        assert!(snapshot.get("states").unwrap().is_array());
        assert!(snapshot["settings"].get("youtube_ws_mode").is_some());
        assert_eq!(snapshot["core"]["protocol"], 1);
    }

    #[test]
    fn zapret_start_transitions_to_running() {
        let (mut supervisor, fake) = supervisor("start");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, STATUS_RUNNING);
        assert_eq!(state.pid, Some(4242));
        let spawned = fake.state.spawned.lock().unwrap();
        assert_eq!(spawned.len(), 1);
        assert!(spawned[0].program.ends_with(WINWS2_IMAGE));
        assert!(spawned[0].cwd.as_ref().unwrap().ends_with("bin"));
        assert_eq!(spawned[0].args, vec!["--wf-tcp-out=80", "--new"]);
    }

    #[test]
    fn failed_readiness_uses_the_log_hint() {
        let (mut supervisor, fake) = supervisor("readiness");
        fake.state.ready_after_spawn.store(false, Ordering::SeqCst);
        std::fs::write(
            supervisor.paths.logs_dir.join("zapret.log"),
            "windivert failed to open the filter\n",
        )
        .unwrap();
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(state.last_error.contains("windivert failed"));
        assert!(fake.state.terminated.lock().unwrap().contains(&4242));
    }

    #[test]
    fn stop_terminates_and_removes_the_active_runtime() {
        let (mut supervisor, fake) = supervisor("stop");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let running = supervisor.start(ZAPRET).expect("start");
        assert_eq!(running.status, STATUS_RUNNING);

        let state = supervisor.stop(ZAPRET).expect("stop");
        assert_eq!(state.status, STATUS_STOPPED);
        assert!(fake.state.terminated.lock().unwrap().contains(&4242));
        assert!(
            fake.state
                .killed_images
                .lock()
                .unwrap()
                .iter()
                .any(|image| image == WINWS2_IMAGE)
        );
        let leftovers: Vec<PathBuf> = std::fs::read_dir(&supervisor.paths.merged_runtime_dir)
            .unwrap()
            .flatten()
            .map(|entry| entry.path())
            .filter(|path| {
                path.file_name()
                    .is_some_and(|name| name.to_string_lossy().starts_with("_active_"))
            })
            .collect();
        assert!(leftovers.is_empty(), "leftovers: {leftovers:?}");
    }

    #[test]
    fn state_reflects_a_process_that_died() {
        let (mut supervisor, fake) = supervisor("dead");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let _ = supervisor.start(ZAPRET).expect("start");
        fake.state.image_running.store(false, Ordering::SeqCst);
        assert_eq!(supervisor.state(ZAPRET).status, STATUS_STOPPED);
    }

    #[test]
    fn quic_rule_is_added_and_removed() {
        let (supervisor, fake) = supervisor("quic");
        assert!(supervisor.set_quic_blocked(true));
        assert!(fake.state.rules.lock().unwrap().contains(QUIC_RULE_NAME));
        assert!(supervisor.set_quic_blocked(false));
        assert!(!fake.state.rules.lock().unwrap().contains(QUIC_RULE_NAME));
    }

    #[test]
    fn apply_youtube_ws_mode_updates_the_visible_runtime() {
        let (mut supervisor, fake) = supervisor("youtube");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let _ = supervisor.start(ZAPRET).expect("start");
        let mode = supervisor.apply_youtube_ws_mode();
        assert_eq!(mode, DEFAULT_YOUTUBE_WS_MODE);
        let path = supervisor
            .paths
            .merged_runtime_dir
            .join("zapret")
            .join("utils")
            .join(YOUTUBE_WS_FILENAME);
        assert_eq!(
            std::fs::read_to_string(path).unwrap(),
            format!("mode={DEFAULT_YOUTUBE_WS_MODE}\n")
        );
    }

    #[test]
    fn unknown_component_is_reported() {
        let (mut supervisor, _) = supervisor("unknown");
        let error = supervisor.start("nope").unwrap_err();
        assert!(error.message.contains("unknown component"));
    }

    #[test]
    fn stop_of_a_stopped_component_is_idempotent() {
        let (mut supervisor, _) = supervisor("stop-idempotent");
        let state = supervisor.stop(ZAPRET).unwrap();
        assert_eq!(state.status, "stopped");
    }

    #[test]
    fn settings_file_is_not_written_on_open() {
        let paths = temp_paths("settings");
        write_components(&paths);
        let expected: PathBuf = paths.settings_path();
        let _ = Supervisor::with_platform(paths, Box::new(FakePlatform::new())).unwrap();
        assert!(!expected.exists(), "settings are written lazily");
    }

    #[test]
    fn linux_start_uses_nfqws2_and_installs_capture_rules() {
        let (mut supervisor, fake) = supervisor_linux("linux-start");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        queue_log_on_spawn(&fake, &supervisor);

        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, STATUS_RUNNING);
        assert_eq!(state.pid, Some(4242));

        let spawned = fake.state.spawned.lock().unwrap();
        assert_eq!(spawned.len(), 1);
        assert!(spawned[0].program.ends_with(NFQWS2_IMAGE));
        assert!(spawned[0].args.iter().any(|arg| arg == "--qnum=200"));
        assert!(spawned[0].args.iter().any(|arg| arg == "--filter-tcp=443"));
        assert!(!spawned[0].args.iter().any(|arg| arg.starts_with("--wf-")));
        drop(spawned);

        let captures = fake.state.captures.lock().unwrap();
        assert_eq!(captures.len(), 1);
        assert_eq!(captures[0].qnum, 200);
        assert_eq!(captures[0].plan.tcp_out, vec![(80, 80), (443, 443)]);
        drop(captures);
        assert_eq!(*fake.state.capture_pid.lock().unwrap(), Some(4242));

        let stopped = supervisor.stop(ZAPRET).expect("stop");
        assert_eq!(stopped.status, STATUS_STOPPED);
        assert!(fake.state.captures.lock().unwrap().is_empty());
        assert!(fake.state.capture_teardowns.load(Ordering::SeqCst) >= 2);
    }

    fn routing_supervisor(tag: &str) -> (Supervisor, FakePlatform) {
        let (mut supervisor, fake) = supervisor_linux(tag);
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        queue_log_on_spawn(&fake, &supervisor);
        let runtime = supervisor
            .paths
            .zapret_runtime(zen_core::paths::LINUX_RUNTIME_PACK);
        std::fs::write(
            runtime.join("general.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80,443 --filter-tcp=443 --name=base\n",
        )
        .unwrap();
        std::fs::write(
            runtime.join("zapret-zen-youtube.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80,443,8443 --filter-tcp=443 --hostlist=list-google.txt --name=youtube\n",
        )
        .unwrap();
        supervisor
            .settings
            .update(|settings| {
                settings.routing_rules = vec![json!({
                    "id": "yt",
                    "enabled": true,
                    "hostlist": ["googlevideo.com"],
                    "strategy_id": "base|zapret-zen-youtube.bat",
                    "sections": [],
                })];
            })
            .unwrap();
        (supervisor, fake)
    }

    #[test]
    fn linux_start_applies_routing_profiles_before_the_base() {
        let (mut supervisor, fake) = routing_supervisor("linux-routing");
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, STATUS_RUNNING);

        let spawned = fake.state.spawned.lock().unwrap();
        let args = &spawned[0].args;
        let route = args
            .iter()
            .position(|argument| argument == "--name=routing:yt")
            .expect("route profile");
        let base = args
            .iter()
            .position(|argument| argument.starts_with("--name=") && argument != "--name=routing:yt")
            .expect("base profile");
        assert!(route < base, "route must come before the base profile");
        assert!(
            args.iter()
                .any(|argument| argument == "--hostlist-domains=googlevideo.com")
        );
        assert!(
            !args
                .iter()
                .any(|argument| argument.starts_with("--hostlist=list-")),
            "include lists of the route strategy must be replaced: {args:?}"
        );
        assert!(args.iter().any(|argument| argument == "--new"));
        drop(spawned);

        let captures = fake.state.captures.lock().unwrap();
        assert!(
            captures[0].plan.tcp_out.contains(&(8443, 8443)),
            "route capture ports must be queued: {:?}",
            captures[0].plan.tcp_out
        );
    }

    #[test]
    fn diagnostic_override_skips_routing_profiles() {
        let (mut supervisor, fake) = routing_supervisor("linux-routing-diagnostic");
        supervisor.set_diagnostic_override(true);
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, STATUS_RUNNING);
        let spawned = fake.state.spawned.lock().unwrap();
        assert!(
            !spawned[0]
                .args
                .iter()
                .any(|argument| argument.starts_with("--name=routing:"))
        );
    }

    #[test]
    fn diagnostic_apply_routing_keeps_routing_profiles_with_override() {
        let (mut supervisor, fake) = routing_supervisor("linux-routing-diagnostic-effective");
        supervisor.set_diagnostic_override(true);
        supervisor.set_diagnostic_apply_routing(true);
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, STATUS_RUNNING);
        let spawned = fake.state.spawned.lock().unwrap();
        assert!(
            spawned[0]
                .args
                .iter()
                .any(|argument| argument.starts_with("--name=routing:"))
        );
    }

    #[test]
    fn routing_report_is_exposed_in_the_snapshot() {
        let (mut supervisor, _fake) = routing_supervisor("linux-routing-report");
        let _ = supervisor.start(ZAPRET).expect("start");
        let snapshot = supervisor.snapshot();
        assert_eq!(snapshot["routing_report"]["applied"], json!(["yt"]));
        assert!(snapshot["routing_report"]["warnings"].is_array());
        assert!(snapshot["routing_report"]["skipped"].is_array());
    }

    #[test]
    fn capture_ports_come_only_from_applied_rules() {
        let (mut supervisor, fake) = routing_supervisor("linux-routing-capture");
        let runtime = supervisor
            .paths
            .zapret_runtime(zen_core::paths::LINUX_RUNTIME_PACK);
        std::fs::write(
            runtime.join("bad-route.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=9999 --filter-tcp=443 --name=bad\n",
        )
        .unwrap();
        supervisor
            .settings
            .update(|settings| {
                settings.routing_rules.push(json!({
                    "id": "bad",
                    "enabled": true,
                    "hostlist": ["bad.example"],
                    "strategy_id": "base|bad-route.bat",
                    "sections": ["nope"],
                }));
            })
            .unwrap();
        let _ = supervisor.start(ZAPRET).expect("start");
        let captures = fake.state.captures.lock().unwrap();
        assert!(
            !captures[0].plan.tcp_out.contains(&(9999, 9999)),
            "rejected rule must not contribute capture ports: {:?}",
            captures[0].plan.tcp_out
        );
        assert!(captures[0].plan.tcp_out.contains(&(8443, 8443)));
    }

    #[test]
    fn apply_settings_reloads_external_routing_rules_before_merging() {
        let (mut supervisor, _fake) = supervisor("settings-reload");
        supervisor
            .settings
            .update(|settings| settings.theme = "light".into())
            .unwrap();
        let path = supervisor.paths.settings_path();
        let mut raw: Value =
            serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        raw["routing_rules"] = json!([{
            "id": "external",
            "enabled": true,
            "hostlist": ["external.example"],
            "strategy_id": "base|general.bat",
            "sections": [],
        }]);
        raw["routing_revision"] = json!(5);
        std::fs::write(&path, serde_json::to_string_pretty(&raw).unwrap()).unwrap();

        let payload = supervisor
            .apply_settings(&json!({"language": "ru"}))
            .unwrap();
        assert_eq!(payload["routing_report"]["applied"], json!([]));
        let after: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(after["routing_rules"][0]["id"], "external");
        assert_eq!(after["routing_revision"], 5);
        assert_eq!(supervisor.settings.get().routing_rules[0]["id"], "external");
    }

    #[test]
    fn apply_settings_rebuilds_when_routing_rules_change() {
        let (mut supervisor, _fake) = routing_supervisor("apply-routing");
        let running = supervisor.start(ZAPRET).expect("start");
        assert_eq!(running.status, STATUS_RUNNING);
        let payload = supervisor
            .apply_settings(&json!({"routing_rules": []}))
            .unwrap();
        assert_eq!(payload["zapret_restarted"], true);
        assert_eq!(supervisor.settings.get().routing_rules.len(), 0);
        assert_eq!(supervisor.settings.get().routing_revision, 1);
    }

    #[test]
    fn system_hosts_are_applied_on_start() {
        let (mut supervisor, fake) = supervisor("apply-hosts");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        supervisor
            .settings
            .update(|settings| settings.selected_service_ids = vec!["roblox".into()])
            .unwrap();
        let _ = supervisor.start(ZAPRET).expect("start");
        let hosts = fake.state.hosts.lock().unwrap().clone();
        assert!(hosts.contains("# === Zapret Zen START ==="));
        assert!(hosts.contains("tr.rbxcdn.com"));
    }

    #[test]
    fn selecting_roblox_applies_hosts_without_starting_zapret() {
        let (mut supervisor, fake) = supervisor("apply-hosts-selection");
        *fake.state.hosts.lock().unwrap() = "127.0.0.1 localhost\n".to_string();
        supervisor
            .set_selected_services(&["roblox".into()])
            .expect("select roblox");
        let hosts = fake.state.hosts.lock().unwrap().clone();
        assert!(hosts.contains("# === Zapret Zen START ==="));
        assert!(hosts.contains("23.47.124.101 tr.rbxcdn.com"));
        assert!(hosts.contains("23.47.124.78 tr.rbxcdn.com"));
        assert!(!fake.state.image_running.load(Ordering::SeqCst));

        supervisor
            .set_selected_services(&[])
            .expect("clear selection");
        let hosts = fake.state.hosts.lock().unwrap().clone();
        assert!(!hosts.contains("# === Zapret Zen START ==="));
        assert!(hosts.contains("127.0.0.1 localhost"));
    }

    #[test]
    fn windows_start_passes_vpn_context_to_the_command() {
        let (mut supervisor, fake) = supervisor("vpn-context");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        *fake.state.vpn_context.lock().unwrap() = (vec![7, 3], vec!["10.0.0.22".into()]);
        let _ = supervisor.start(ZAPRET).expect("start");
        let spawned = fake.state.spawned.lock().unwrap();
        let args = &spawned[0].args;
        assert!(
            args.iter().any(|arg| arg.starts_with("--wf-raw-part=")
                && arg.contains("ifIdx != 3")
                && arg.contains("ifIdx != 7")),
            "missing VPN raw filter: {args:?}"
        );
        assert!(
            args.iter()
                .any(|arg| arg.starts_with("--ipset-exclude=")
                    && arg.ends_with("ipset-vpn-exclude.txt")),
            "missing VPN ipset exclude: {args:?}"
        );
    }

    #[cfg(target_os = "windows")]
    #[test]
    fn unlaunchable_routing_command_fails_before_spawning_the_engine() {
        let (mut supervisor, fake) = routing_supervisor("long-args");
        let domains: Vec<String> = (0..3000).map(|index| format!("d{index}.example")).collect();
        supervisor
            .settings
            .update(|settings| {
                settings.routing_rules = vec![json!({
                    "id": "big",
                    "enabled": true,
                    "hostlist": domains,
                    "strategy_id": "base|zapret-zen-youtube.bat",
                    "sections": [],
                })];
            })
            .unwrap();
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(
            state.last_error.contains("too long"),
            "unexpected error: {}",
            state.last_error
        );
        assert!(
            fake.state.spawned.lock().unwrap().is_empty(),
            "engine must not be spawned for an impossible command line"
        );
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn long_routing_command_stays_on_argv_on_posix() {
        let (mut supervisor, fake) = routing_supervisor("long-args");
        let domains: Vec<String> = (0..3000).map(|index| format!("d{index}.example")).collect();
        supervisor
            .settings
            .update(|settings| {
                settings.routing_rules = vec![json!({
                    "id": "big",
                    "enabled": true,
                    "hostlist": domains,
                    "strategy_id": "base|zapret-zen-youtube.bat",
                    "sections": [],
                })];
            })
            .unwrap();
        let _ = supervisor.start(ZAPRET).expect("start");
        let spawned = fake.state.spawned.lock().unwrap();
        assert!(
            !spawned[0].args.iter().any(|arg| arg.starts_with('@')),
            "Linux must pass the long command directly: {:?}",
            spawned[0].args
        );
        assert!(
            spawned[0]
                .args
                .iter()
                .any(|arg| arg.starts_with("--hostlist-domains=") && arg.contains("d0.example")),
            "missing routing hostlist: {:?}",
            spawned[0].args
        );
        assert!(
            spawned[0]
                .args
                .iter()
                .any(|arg| arg == "--name=routing:big")
        );
    }

    #[test]
    fn linux_start_skips_queues_that_are_already_open() {
        let (mut supervisor, fake) = supervisor_linux("linux-qnum");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        fake.state
            .used_queues
            .lock()
            .unwrap()
            .extend([200_u16, 201]);
        queue_log_on_spawn(&fake, &supervisor);

        let _ = supervisor.start(ZAPRET).expect("start");
        let spawned = fake.state.spawned.lock().unwrap();
        assert!(spawned[0].args.iter().any(|arg| arg == "--qnum=202"));
    }

    #[test]
    fn linux_start_without_the_runtime_pack_fails_before_spawning() {
        let paths = temp_paths("linux-no-pack");
        write_components(&paths);
        let fake = FakePlatform::linux();
        let mut supervisor =
            Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(state.last_error.contains("runtime pack is missing"));
        assert!(fake.state.spawned.lock().unwrap().is_empty());
    }

    #[test]
    fn linux_start_without_nfqws2_points_at_the_build_script() {
        let paths = temp_paths("linux-no-engine");
        write_components(&paths);
        write_linux_runtime(&paths);
        let base = paths.zapret_runtime(zen_core::paths::LINUX_RUNTIME_PACK);
        std::fs::remove_file(base.join("bin").join(NFQWS2_IMAGE)).unwrap();
        let fake = FakePlatform::linux();
        let mut supervisor =
            Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(state.last_error.contains("build_nfqws2.sh"));
        assert!(fake.state.spawned.lock().unwrap().is_empty());
    }

    #[test]
    fn linux_readiness_needs_the_queue_binding_in_the_log() {
        let (mut supervisor, fake) = supervisor_linux("linux-readiness");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let state = supervisor.start(ZAPRET).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(state.last_error.contains("NFQUEUE"));
        assert!(fake.state.capture_teardowns.load(Ordering::SeqCst) >= 1);
        assert!(fake.state.terminated.lock().unwrap().contains(&4242));
    }

    // -- tg-ws-proxy -------------------------------------------------------

    /// A loopback listener on an ephemeral port; the thread accepts until the
    /// stop flag is set.
    struct Loopback {
        port: u16,
        stop: std::sync::Arc<std::sync::atomic::AtomicBool>,
        thread: Option<std::thread::JoinHandle<()>>,
    }

    impl Loopback {
        fn start() -> Self {
            use std::sync::Arc;
            use std::sync::atomic::AtomicBool;

            let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind loopback");
            listener.set_nonblocking(true).expect("nonblocking");
            let port = listener.local_addr().expect("local addr").port();
            let stop = Arc::new(AtomicBool::new(false));
            let thread_stop = stop.clone();
            let thread = std::thread::spawn(move || {
                while !thread_stop.load(Ordering::SeqCst) {
                    match listener.accept() {
                        Ok(_) => {}
                        Err(_) => std::thread::sleep(Duration::from_millis(5)),
                    }
                }
            });
            Self {
                port,
                stop,
                thread: Some(thread),
            }
        }
    }

    impl Drop for Loopback {
        fn drop(&mut self) {
            self.stop.store(true, Ordering::SeqCst);
            if let Some(thread) = self.thread.take() {
                let _ = thread.join();
            }
        }
    }

    /// A closed loopback port: bind, note the port, then drop the listener.
    fn closed_loopback_port() -> u16 {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind");
        let port = listener.local_addr().expect("local addr").port();
        drop(listener);
        port
    }

    fn write_tg_components(paths: &AppPaths) {
        let path = paths.components_path();
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(
            path,
            r#"[
                {"id":"zapret","name":"Zapret","command":["cmd.exe","/c","general.bat"]},
                {"id":"tg-ws-proxy","name":"TG WS Proxy","command":["tg-ws-proxy-rs"]}
            ]"#,
        )
        .unwrap();
    }

    fn tg_supervisor(tag: &str) -> (Supervisor, FakePlatform) {
        let paths = temp_paths(tag);
        write_tg_components(&paths);
        let fake = FakePlatform::new();
        let mut supervisor =
            Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
        // Keep failed-start tests fast while leaving the production default at
        // 16 x 350 ms.
        supervisor.tg_proxy_readiness = TgProxyReadiness {
            attempts: 2,
            interval: Duration::from_millis(10),
        };
        (supervisor, fake)
    }

    #[test]
    fn tg_proxy_start_transitions_to_running() {
        let (mut supervisor, fake) = tg_supervisor("tg-running");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let loopback = Loopback::start();
        supervisor
            .settings
            .update(|settings| settings.tg_proxy_port = loopback.port)
            .unwrap();

        let state = supervisor.start(TG_WS_PROXY).expect("start");
        assert_eq!(state.status, STATUS_RUNNING);
        assert_eq!(state.pid, Some(4242));

        let spawned = fake.state.spawned.lock().unwrap();
        assert_eq!(spawned.len(), 1);
        assert_eq!(
            spawned[0].program,
            PathBuf::from("tg-ws-proxy-rs"),
            "component command wins"
        );
        assert!(spawned[0].new_process_group);
        assert_eq!(
            spawned[0].stdout_log.as_ref().unwrap(),
            &supervisor.paths.logs_dir.join(TG_PROXY_STDOUT_LOG)
        );
        assert!(spawned[0].args.contains(&"--host".to_string()));
        assert!(spawned[0].args.contains(&loopback.port.to_string()));
        assert!(spawned[0].args.contains(&"--pool-size".to_string()));
        assert!(spawned[0].args.contains(&"--log-file".to_string()));
        drop(spawned);

        // A generated secret is persisted so links stay stable across restarts.
        let secret = supervisor.settings.get().tg_proxy_secret.clone();
        assert_eq!(secret.len(), 32);
        assert!(secret.chars().all(|ch| ch.is_ascii_hexdigit()));
    }

    #[test]
    fn tg_proxy_failed_readiness_reports_the_log_hint_and_terminates() {
        let (mut supervisor, fake) = tg_supervisor("tg-readiness");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let port = closed_loopback_port();
        supervisor
            .settings
            .update(|settings| settings.tg_proxy_port = port)
            .unwrap();
        std::fs::write(
            supervisor.paths.logs_dir.join(TG_PROXY_STDOUT_LOG),
            "bind failed: address already in use\n",
        )
        .unwrap();

        let state = supervisor.start(TG_WS_PROXY).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(state.last_error.contains("bind failed"));
        assert!(fake.state.terminated.lock().unwrap().contains(&4242));
        assert!(!fake.state.spawned.lock().unwrap().is_empty());
    }

    #[test]
    fn tg_proxy_failed_readiness_without_a_log_uses_the_port_message() {
        let (mut supervisor, fake) = tg_supervisor("tg-readiness-nolog");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let port = closed_loopback_port();
        supervisor
            .settings
            .update(|settings| settings.tg_proxy_port = port)
            .unwrap();

        let state = supervisor.start(TG_WS_PROXY).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(state.last_error.contains(&format!("127.0.0.1:{port}")));
    }

    #[test]
    fn tg_proxy_stop_terminates_and_clears_state() {
        let (mut supervisor, fake) = tg_supervisor("tg-stop");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let loopback = Loopback::start();
        supervisor
            .settings
            .update(|settings| settings.tg_proxy_port = loopback.port)
            .unwrap();
        let running = supervisor.start(TG_WS_PROXY).expect("start");
        assert_eq!(running.status, STATUS_RUNNING);

        let state = supervisor.stop(TG_WS_PROXY).expect("stop");
        assert_eq!(state.status, STATUS_STOPPED);
        assert_eq!(state.pid, None);
        assert!(fake.state.terminated.lock().unwrap().contains(&4242));
        assert!(!supervisor.state(TG_WS_PROXY).is_running());
    }

    #[test]
    fn tg_proxy_start_restarts_an_existing_instance() {
        let (mut supervisor, fake) = tg_supervisor("tg-restart");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let loopback = Loopback::start();
        supervisor
            .settings
            .update(|settings| settings.tg_proxy_port = loopback.port)
            .unwrap();
        let _ = supervisor.start(TG_WS_PROXY).expect("first start");
        let _ = supervisor.start(TG_WS_PROXY).expect("second start");
        assert_eq!(fake.state.spawned.lock().unwrap().len(), 2);
    }

    #[test]
    fn tg_proxy_state_reflects_a_stale_process_as_stopped() {
        let (mut supervisor, fake) = tg_supervisor("tg-stale");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let loopback = Loopback::start();
        supervisor
            .settings
            .update(|settings| settings.tg_proxy_port = loopback.port)
            .unwrap();
        let _ = supervisor.start(TG_WS_PROXY).expect("start");
        assert_eq!(supervisor.state(TG_WS_PROXY).status, STATUS_RUNNING);

        // Simulate the process dying on its own.
        fake.state.image_running.store(false, Ordering::SeqCst);
        assert_eq!(supervisor.state(TG_WS_PROXY).status, STATUS_STOPPED);
    }

    #[test]
    fn tg_proxy_binary_falls_back_to_the_runtime_dir() {
        let paths = temp_paths("tg-binary");
        std::fs::create_dir_all(&paths.data_dir).unwrap();
        std::fs::write(
            paths.components_path(),
            r#"[{"id":"zapret","name":"Zapret","command":[]}]"#,
        )
        .unwrap();
        let fake = FakePlatform::linux();
        let supervisor = Supervisor::with_platform(paths, Box::new(fake)).expect("supervisor");
        let resolved = supervisor.resolve_tg_proxy_binary();
        assert_eq!(
            resolved,
            supervisor.paths.runtime_dir.join(TG_WS_PROXY_BINARY)
        );
    }

    #[test]
    fn configured_tg_binary_still_resolves_from_runtime_dir() {
        let paths = temp_paths("tg-binary-command-runtime");
        write_tg_components(&paths);
        std::fs::create_dir_all(&paths.runtime_dir).unwrap();
        let binary = paths.runtime_dir.join(TG_WS_PROXY_BINARY);
        std::fs::write(&binary, b"").unwrap();
        let fake = FakePlatform::linux();
        let supervisor = Supervisor::with_platform(paths, Box::new(fake)).expect("supervisor");
        assert_eq!(supervisor.resolve_tg_proxy_binary(), binary);
    }

    #[test]
    fn tg_proxy_binary_prefers_an_existing_runtime_file() {
        let paths = temp_paths("tg-binary-exists");
        std::fs::create_dir_all(&paths.data_dir).unwrap();
        std::fs::write(
            paths.components_path(),
            r#"[{"id":"zapret","name":"Zapret","command":[]}]"#,
        )
        .unwrap();
        let binary = paths.runtime_dir.join(TG_WS_PROXY_BINARY);
        std::fs::create_dir_all(&paths.runtime_dir).unwrap();
        std::fs::write(&binary, b"").unwrap();
        let fake = FakePlatform::linux();
        let supervisor = Supervisor::with_platform(paths, Box::new(fake)).expect("supervisor");
        assert_eq!(supervisor.resolve_tg_proxy_binary(), binary);
    }

    #[test]
    fn tg_proxy_secret_is_normalized_and_not_double_prefixed() {
        let (mut supervisor, fake) = tg_supervisor("tg-secret");
        fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let loopback = Loopback::start();
        supervisor
            .settings
            .update(|settings| {
                settings.tg_proxy_port = loopback.port;
                settings.tg_proxy_secret = " DDAABBCCDD ".into();
            })
            .unwrap();

        let _ = supervisor.start(TG_WS_PROXY).expect("start");
        let secret = supervisor.settings.get().tg_proxy_secret.clone();
        assert_eq!(secret, "aabbccdd");

        let spawned = fake.state.spawned.lock().unwrap();
        let secret_index = spawned[0]
            .args
            .iter()
            .position(|arg| arg == "--secret")
            .expect("--secret");
        assert_eq!(spawned[0].args[secret_index + 1], "aabbccdd");
    }

    #[test]
    fn tg_proxy_spawn_failure_returns_an_error_state() {
        let paths = temp_paths("tg-spawn-error");
        write_tg_components(&paths);
        let fake = FakePlatform::new();
        let mut supervisor = Supervisor::with_platform(paths, Box::new(fake)).expect("supervisor");
        // No component command -> resolved through the runtime dir, which does
        // not exist; the fake still spawns, so force a missing port instead.
        let port = closed_loopback_port();
        supervisor
            .settings
            .update(|settings| settings.tg_proxy_port = port)
            .unwrap();
        supervisor.tg_proxy_readiness = TgProxyReadiness {
            attempts: 1,
            interval: Duration::from_millis(1),
        };
        let state = supervisor.start(TG_WS_PROXY).expect("start");
        assert_eq!(state.status, zen_core::components::STATUS_ERROR);
        assert!(state.last_error.contains(&port.to_string()));
    }

    #[test]
    fn tg_proxy_binary_names_follow_the_platform() {
        assert_eq!(
            tg_proxy_binary_names(true),
            vec![
                format!("{TG_WS_PROXY_BINARY}.exe"),
                TG_WS_PROXY_BINARY.to_string()
            ]
        );
        assert_eq!(
            tg_proxy_binary_names(false),
            vec![TG_WS_PROXY_BINARY.to_string()]
        );
    }

    #[test]
    fn generated_secret_is_32_hex_characters() {
        let secret = generate_secret();
        assert_eq!(secret.len(), 32);
        assert!(secret.chars().all(|ch| ch.is_ascii_hexdigit()));
    }

    // The banner must stay out of the readiness window: every line is written
    // before the session marker and is skipped by the error scanner.
    #[test]
    fn launch_banner_records_the_plan_before_the_session_marker() {
        let path = std::env::temp_dir().join(format!(
            "zen-banner-{}-{}.log",
            std::process::id(),
            unix_timestamp()
        ));
        let _ = std::fs::remove_file(&path);

        let plan = command::CommandPlan {
            executable: PathBuf::from("/opt/zapret-zen/bin/nfqws2"),
            argv: vec!["--qnum=201".to_string(), "--filter-tcp=443".to_string()],
            capture: zen_core::command::CapturePlan {
                tcp_out: vec![(80, 80), (443, 443)],
                tcp_in: vec![(80, 80), (443, 443)],
                ..zen_core::command::CapturePlan::default()
            },
            warnings: vec!["youtube ws mode 'ws-disorder' is Windows-only".to_string()],
        };
        append_launch_banner(&path, "nftables", 201, &plan);
        let offset = append_session_marker(&path);

        let text = std::fs::read_to_string(&path).unwrap();
        assert!(text.contains("capture_backend=nftables qnum=201"), "{text}");
        assert!(text.contains("tcp_out=80,443"), "{text}");
        assert!(text.contains("tcp_in=80,443"), "{text}");
        assert!(
            text.contains("[zapret-zen] argv --filter-tcp=443"),
            "{text}"
        );
        assert!(text.contains("[zapret-zen] warning "), "{text}");
        assert!(!log_has_queue_binding(&path, offset));
        assert!(recent_log_error(&path).is_empty());
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn zapret_asset_ranking_prefers_the_versioned_archive() {
        assert_eq!(
            Supervisor::zapret_asset_rank("zapret-discord-youtube-1.9.7.zip", "1.9.7"),
            0
        );
        assert_eq!(
            Supervisor::zapret_asset_rank("zapret-discord-youtube-latest.zip", "1.9.7"),
            1
        );
        assert_eq!(Supervisor::zapret_asset_rank("other.zip", "1.9.7"), 2);
        assert_eq!(Supervisor::zapret_asset_rank("notes.txt", "1.9.7"), -1);
    }

    #[test]
    fn zapret_local_version_is_patched_in_both_places() {
        let root = std::env::temp_dir().join(format!("zen-zapret-version-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join(".service")).unwrap();
        std::fs::write(root.join(".service").join("version.txt"), "old\n").unwrap();
        std::fs::write(
            root.join("service.bat"),
            "set \"LOCAL_VERSION=old\"\r\nother line\r\n",
        )
        .unwrap();
        Supervisor::patch_zapret_local_version(&root, "1.9.7");
        assert_eq!(
            std::fs::read_to_string(root.join(".service").join("version.txt")).unwrap(),
            "1.9.7\n"
        );
        let bat = std::fs::read_to_string(root.join("service.bat")).unwrap();
        assert!(bat.contains("LOCAL_VERSION=\"1.9.7\""), "{bat}");
        assert!(bat.contains("other line"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn selected_services_keep_catalog_ids() {
        let paths = temp_paths("catalog-selection");
        let mut supervisor =
            Supervisor::with_platform(paths, Box::new(FakePlatform::new())).unwrap();
        let result = supervisor
            .set_selected_services(&[
                "dropbox".into(),
                "amazon".into(),
                "discord".into(),
                "platform".into(),
            ])
            .unwrap();
        let selected: Vec<String> = result["selected_service_ids"]
            .as_array()
            .unwrap()
            .iter()
            .map(|value| value.as_str().unwrap().to_string())
            .collect();
        assert!(selected.contains(&"dropbox".to_string()));
        assert!(selected.contains(&"amazon".to_string()));
        assert!(selected.contains(&"discord".to_string()));
        assert!(!selected.contains(&"platform".to_string()));
        assert_eq!(selected.len(), 3);
        assert_eq!(supervisor.settings.get().selected_service_ids, selected);
    }

    #[test]
    fn tgws_archive_root_and_probe_are_detected() {
        let root = std::env::temp_dir().join(format!("zen-tgws-root-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let extracted = root.join("tg-ws-proxy-main");
        std::fs::create_dir_all(extracted.join("proxy")).unwrap();
        std::fs::write(extracted.join("proxy").join("tg_ws_proxy.py"), "").unwrap();
        let found = Supervisor::find_extracted_tgws_root(&root).unwrap();
        assert_eq!(found, extracted);
        assert_eq!(
            Supervisor::probe_tg_ws_proxy_runtime(&extracted),
            (true, String::new())
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn component_versions_are_detected_from_the_runtime() {
        let paths = temp_paths("versions");
        let pack = paths.base_zapret_runtime();
        std::fs::create_dir_all(pack.join(".service")).unwrap();
        std::fs::write(pack.join("service.bat"), "set LOCAL_VERSION=1.9.7\r\n").unwrap();
        let tg = paths.runtime_dir.join("tg-ws-proxy").join("proxy");
        std::fs::create_dir_all(&tg).unwrap();
        std::fs::write(tg.join("__init__.py"), "__version__ = \"2.4.0\"\n").unwrap();
        let supervisor = Supervisor::with_platform(paths, Box::new(FakePlatform::new())).unwrap();
        assert_eq!(supervisor.detect_zapret_version(), "1.9.7");
        assert_eq!(supervisor.detect_tgws_version(), "2.4.0");
    }

    #[test]
    fn rebuild_merge_applies_enabled_layers_and_keeps_backups() {
        let paths = temp_paths("merge");
        std::fs::create_dir_all(
            paths
                .default_packs_dir
                .join("base_config.json")
                .parent()
                .unwrap(),
        )
        .unwrap();
        std::fs::write(
            paths.default_packs_dir.join("base_config.json"),
            r#"{"name":"base","list":[1],"nested":{"keep":true}}"#,
        )
        .unwrap();
        std::fs::create_dir_all(paths.merged_runtime_dir.join("zapret")).unwrap();
        std::fs::write(paths.merged_runtime_dir.join("config.json"), "{}").unwrap();
        let enabled_dir = paths.mods_dir.join("m1");
        std::fs::create_dir_all(&enabled_dir).unwrap();
        std::fs::write(
            enabled_dir.join("payload.json"),
            r#"{"name":"mod","list":[2],"nested":{"extra":1}}"#,
        )
        .unwrap();
        let disabled_dir = paths.mods_dir.join("m2");
        std::fs::create_dir_all(&disabled_dir).unwrap();
        std::fs::write(disabled_dir.join("payload.json"), r#"{"name":"off"}"#).unwrap();
        std::fs::create_dir_all(&paths.data_dir).unwrap();
        std::fs::write(
            paths.installed_mods_path(),
            serde_json::to_string(&json!([
                {"id":"m1","path":enabled_dir.to_string_lossy(),"enabled":true},
                {"id":"m2","path":disabled_dir.to_string_lossy(),"enabled":false}
            ]))
            .unwrap(),
        )
        .unwrap();
        for index in 0..7 {
            std::fs::create_dir_all(paths.backups_dir.join(format!("2020010{index}-000000-old")))
                .unwrap();
        }

        let mut supervisor =
            Supervisor::with_platform(paths.clone(), Box::new(FakePlatform::new())).unwrap();
        let state = supervisor.rebuild_merge().unwrap();
        assert_eq!(state["active_layers"], json!(["base", "m1"]));
        let merged: Value = serde_json::from_str(
            &std::fs::read_to_string(paths.merged_runtime_dir.join("config.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(merged["name"], "mod");
        assert_eq!(merged["list"], json!([1, 2]));
        assert_eq!(merged["nested"]["keep"], true);
        assert_eq!(merged["nested"]["extra"], 1);
        let stored: Value = serde_json::from_str(
            &std::fs::read_to_string(paths.data_dir.join("merge_state.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(stored["merged_path"], state["merged_path"]);
        let backups = std::fs::read_dir(&paths.backups_dir).unwrap().count();
        assert_eq!(backups, 5);
    }
}
