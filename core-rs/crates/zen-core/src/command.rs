//! Strategy compiler: a zapret2 `.bat` file becomes an executable, an argument
//! vector and a capture plan.
//!
//! The compiler never interprets the strategy itself: `--lua-desync`,
//! `--template`, `--payload` and friends are opaque tokens. It only expands the
//! `%...%` variables the Python launcher provides, appends service presets and
//! applies the VPN safeguards. Turning the result into a Linux invocation is
//! `dialect.rs`'s job.

use std::collections::HashMap;
use std::fmt;
use std::path::{Path, PathBuf};

use serde::ser::SerializeMap;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::dialect::{self, Dialect, DialectOptions};
use crate::error::{CoreError, Result};
use crate::jsonio::{python_str, read_text_lossy};
use crate::paths::AppPaths;
use crate::ports::{self, PortRange};
use crate::service_rules;
use crate::strategy;

pub const WINWS2_EXE: &str = strategy::WINWS2_EXE;
pub const NFQWS2_EXE: &str = "nfqws2";
pub const UTUNWS2_EXE: &str = "utunws2";

pub const DEFAULT_GAME_FILTER_RANGE: &str = "1024-65535";
pub const GAME_FILTER_PLACEHOLDER: &str = "12";

pub const YOUTUBE_WS_FILENAME: &str = "youtube_ws.enabled";
pub const DEFAULT_YOUTUBE_WS_MODE: &str = "ws-disorder";
pub const YOUTUBE_WS_MODES: [&str; 4] = ["disabled", "ws-fake", "ws-disorder", "ws-disorder2"];

const YOUTUBE_WS_IPCACHE: &str = "--ipcache-hostname=1";

const YOUTUBE_WS_OPTIONS: [&str; 4] = [
    "--wf-tcp-empty=1",
    YOUTUBE_WS_IPCACHE,
    r#"--lua-init=@"..\lua\wssize-compensate.lua""#,
    r#"--lua-init=@"..\lua\wssize-retry.lua""#,
];

const YOUTUBE_WS_PROFILE_HEAD: [&str; 10] = [
    "--name=GooglevideoWS",
    "--filter-tcp=443",
    "--hostlist-domains=googlevideo.com",
    "--payload=all",
    "--in-range=-s1",
    "--lua-desync=wssize_first_retry",
    "--lua-desync=wssize_compensate",
    "--in-range=x",
    "--lua-desync=wssize:wsize=1:scale=1",
    "--payload=tls_client_hello",
];

const WS_FAKE_ACTIONS: [&str; 2] = [
    "--lua-desync=fake:blob=gz:tcp_seq=-10000:tcp_ack=-66000:ip_id=zero:repeats=5",
    "--lua-desync=multidisorder:pos=1,midsld:ip_id=zero",
];

const WS_DISORDER_ACTIONS: [&str; 1] = ["--lua-desync=multidisorder:pos=1,midsld-1:ip_id=zero"];

const WS_DISORDER2_ACTIONS: [&str; 1] =
    ["--lua-desync=multidisorder:pos=1,sld+2,midsld+2,endhost-3:ip_id=zero"];

const WS_FAKE_EXTRA: [&str; 1] = ["--blob=gz:0x00000000"];

/// Which `--wf-*` argument a port list belongs to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CaptureField {
    TcpOut,
    UdpOut,
    TcpIn,
    UdpIn,
}

/// Ports and WinDivert raw filters extracted from a command line.
///
/// On Windows the plan stays inside `argv`; a Linux backend turns the port
/// lists into nftables/iptables rules.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct CapturePlan {
    pub tcp_out: Vec<PortRange>,
    pub udp_out: Vec<PortRange>,
    pub tcp_in: Vec<PortRange>,
    pub udp_in: Vec<PortRange>,
    pub raw_parts: Vec<String>,
}

impl CapturePlan {
    pub(crate) fn add(&mut self, field: CaptureField, ranges: Vec<PortRange>) {
        let target = match field {
            CaptureField::TcpOut => &mut self.tcp_out,
            CaptureField::UdpOut => &mut self.udp_out,
            CaptureField::TcpIn => &mut self.tcp_in,
            CaptureField::UdpIn => &mut self.udp_in,
        };
        for range in ranges {
            if !target.contains(&range) {
                target.push(range);
            }
        }
    }

    /// Capture arguments exactly as they appear in a Windows command line.
    pub fn from_argv(argv: &[String]) -> Self {
        let mut capture = Self::default();
        for arg in argv {
            for (prefix, field) in [
                ("--wf-tcp-out=", CaptureField::TcpOut),
                ("--wf-udp-out=", CaptureField::UdpOut),
                ("--wf-tcp-in=", CaptureField::TcpIn),
                ("--wf-udp-in=", CaptureField::UdpIn),
            ] {
                if let Some(value) = arg.strip_prefix(prefix) {
                    capture.add(field, ports::parse_port_ranges(value));
                }
            }
            if let Some(value) = arg.strip_prefix("--wf-raw-part=") {
                if !capture.raw_parts.iter().any(|item| item == value) {
                    capture.raw_parts.push(value.to_string());
                }
            }
        }
        capture
    }
}

impl Serialize for CapturePlan {
    fn serialize<S>(&self, serializer: S) -> std::result::Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        let mut map = serializer.serialize_map(Some(5))?;
        map.serialize_entry("tcp_out", &ports::format_port_ranges(&self.tcp_out))?;
        map.serialize_entry("udp_out", &ports::format_port_ranges(&self.udp_out))?;
        map.serialize_entry("tcp_in", &ports::format_port_ranges(&self.tcp_in))?;
        map.serialize_entry("udp_in", &ports::format_port_ranges(&self.udp_in))?;
        map.serialize_entry("raw_parts", &self.raw_parts)?;
        map.end()
    }
}

impl fmt::Display for CapturePlan {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            formatter,
            "tcp_out={} udp_out={} tcp_in={} udp_in={} raw_parts={:?}",
            ports::format_port_ranges(&self.tcp_out),
            ports::format_port_ranges(&self.udp_out),
            ports::format_port_ranges(&self.tcp_in),
            ports::format_port_ranges(&self.udp_in),
            self.raw_parts,
        )
    }
}

/// Result of compiling one strategy for one dialect.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CommandPlan {
    pub executable: PathBuf,
    pub argv: Vec<String>,
    pub capture: CapturePlan,
    pub warnings: Vec<String>,
}

/// Extra inputs the Python facade cannot derive from the script alone.
///
/// Every field has a Python counterpart: directories of the active runtime,
/// the VPN context detected by `VpnDetector`, and the Linux engine settings.
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct CommandOptions {
    pub script_path: Option<PathBuf>,
    pub script_dir: Option<PathBuf>,
    pub bin_dir: Option<PathBuf>,
    pub lists_dir: Option<PathBuf>,
    pub lua_dir: Option<PathBuf>,
    /// When set, the command is extended instead of being parsed from a script.
    pub base_command: Option<Vec<String>>,
    pub include_service_extensions: Option<bool>,
    pub apply_vpn_priority: Option<bool>,
    pub adapter_indexes: Vec<i64>,
    pub remote_ips: Vec<String>,
    pub udp_exclude_ports: Option<String>,
    pub qnum: Option<u16>,
    pub nfqws2_path: Option<PathBuf>,
    pub executable: Option<PathBuf>,
    pub youtube_ws_mode: Option<String>,
    pub game_filter_mode: Option<String>,
    pub diagnostic_runtime_override: bool,
    pub check_paths: Option<bool>,
}

impl CommandOptions {
    fn include_service_extensions(&self) -> bool {
        self.include_service_extensions.unwrap_or(true)
    }

    fn apply_vpn_priority(&self) -> bool {
        self.apply_vpn_priority.unwrap_or(true)
    }

    fn dialect_options(&self, dialect: Dialect) -> DialectOptions {
        DialectOptions {
            qnum: self.qnum,
            nfqws2_path: self.nfqws2_path.clone(),
            base_dir: None,
            check_paths: self.check_paths.unwrap_or(dialect.is_posix_engine()),
        }
    }
}

struct CompileContext {
    script_path: PathBuf,
    script_dir: PathBuf,
    bin_dir: PathBuf,
    lists_dir: PathBuf,
    lua_dir: PathBuf,
}

fn resolve_context(
    paths: &AppPaths,
    script_name: &str,
    options: &CommandOptions,
) -> CompileContext {
    let script_path = options
        .script_path
        .clone()
        .or_else(|| {
            options
                .script_dir
                .as_ref()
                .map(|directory| directory.join(script_name))
        })
        .unwrap_or_else(|| {
            let runtime_pack = if cfg!(target_os = "linux") {
                crate::paths::LINUX_RUNTIME_PACK
            } else if cfg!(target_os = "macos") {
                crate::paths::MACOS_RUNTIME_PACK
            } else {
                crate::paths::WINDOWS_RUNTIME_PACK
            };
            let strategy = paths.strategy_pack(runtime_pack).join(script_name);
            if strategy.is_file() {
                strategy
            } else {
                paths.base_zapret_runtime().join(script_name)
            }
        });
    let script_dir = script_path
        .parent()
        .map(Path::to_path_buf)
        .unwrap_or_default();
    let bin_dir = options
        .bin_dir
        .clone()
        .unwrap_or_else(|| script_dir.join("bin"));
    let lists_dir = options
        .lists_dir
        .clone()
        .unwrap_or_else(|| script_dir.join("lists"));
    let lua_dir = options
        .lua_dir
        .clone()
        .unwrap_or_else(|| script_dir.join("lua"));
    CompileContext {
        script_path,
        script_dir,
        bin_dir,
        lists_dir,
        lua_dir,
    }
}

fn settings_string(settings: &Value, key: &str) -> String {
    match settings.get(key) {
        None | Some(Value::Null) => String::new(),
        Some(value) => python_str(value),
    }
}

fn selected_service_ids(settings: &Value) -> Vec<String> {
    settings
        .get("selected_service_ids")
        .and_then(Value::as_array)
        .map(|items| items.iter().map(python_str).collect())
        .unwrap_or_default()
}

fn normalize_game_filter_mode(mode: &str) -> &'static str {
    match mode.trim().to_ascii_lowercase().as_str() {
        "all" | "tcpudp" => "all",
        "tcp" => "tcp",
        "udp" => "udp",
        _ => "disabled",
    }
}

/// `validate_port_ranges` from `zapret_v2_state.py`.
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

fn game_filter_vars(mode: &str, tcp: Option<&str>, udp: Option<&str>) -> (String, String, String) {
    let tcp_range = tcp
        .and_then(validate_port_ranges)
        .unwrap_or_else(|| DEFAULT_GAME_FILTER_RANGE.to_string());
    let udp_range = udp
        .and_then(validate_port_ranges)
        .unwrap_or_else(|| DEFAULT_GAME_FILTER_RANGE.to_string());
    match normalize_game_filter_mode(mode) {
        "all" => (tcp_range.clone(), tcp_range, udp_range),
        "tcp" => (
            tcp_range.clone(),
            tcp_range,
            GAME_FILTER_PLACEHOLDER.to_string(),
        ),
        "udp" => (
            udp_range.clone(),
            GAME_FILTER_PLACEHOLDER.to_string(),
            udp_range,
        ),
        _ => (
            GAME_FILTER_PLACEHOLDER.to_string(),
            GAME_FILTER_PLACEHOLDER.to_string(),
            GAME_FILTER_PLACEHOLDER.to_string(),
        ),
    }
}

fn runtime_game_filter(script_dir: &Path) -> (String, String, String) {
    let path = script_dir.join("utils").join("game_filter.enabled");
    if !path.exists() {
        return ("disabled".to_string(), String::new(), String::new());
    }
    match read_text_lossy(&path) {
        Ok(text) => parse_game_filter(&text),
        Err(_) => ("disabled".to_string(), String::new(), String::new()),
    }
}

fn get_game_filter_values(
    script_dir: &Path,
    settings: &Value,
    options: &CommandOptions,
) -> (String, String, String) {
    let requested_raw = options
        .game_filter_mode
        .clone()
        .unwrap_or_else(|| settings_string(settings, "zapret_game_filter_mode"));
    let mut requested = normalize_game_filter_mode(&requested_raw);
    let fortnite = selected_service_ids(settings)
        .iter()
        .any(|id| id == "fortnite");
    if fortnite && !options.diagnostic_runtime_override {
        requested = "all";
    }
    let (runtime_mode, tcp_range, udp_range) = runtime_game_filter(script_dir);
    if requested != "disabled" {
        if runtime_mode == requested && !tcp_range.is_empty() && !udp_range.is_empty() {
            return game_filter_vars(requested, Some(&tcp_range), Some(&udp_range));
        }
        return game_filter_vars(requested, None, None);
    }
    if runtime_mode != "disabled" {
        return game_filter_vars(&runtime_mode, Some(&tcp_range), Some(&udp_range));
    }
    game_filter_vars("disabled", None, None)
}

fn normalize_youtube_ws_mode(mode: &str) -> String {
    let normalized = mode.trim().to_ascii_lowercase();
    if YOUTUBE_WS_MODES.contains(&normalized.as_str()) {
        normalized
    } else {
        DEFAULT_YOUTUBE_WS_MODE.to_string()
    }
}

fn parse_youtube_ws_mode(text: &str) -> String {
    let mut requested = String::new();
    for raw in text.lines() {
        let line = raw.trim();
        let Some(value) = line.strip_prefix("mode=") else {
            continue;
        };
        if value.is_empty()
            || !value
                .chars()
                .next()
                .is_some_and(|ch| ch.is_ascii_lowercase())
            || !value
                .chars()
                .all(|ch| ch.is_ascii_lowercase() || ch.is_ascii_digit() || ch == '-')
        {
            continue;
        }
        requested = value.to_string();
    }
    if YOUTUBE_WS_MODES.contains(&requested.as_str()) {
        requested
    } else {
        DEFAULT_YOUTUBE_WS_MODE.to_string()
    }
}

fn read_youtube_ws_mode(path: &Path) -> String {
    if !path.exists() {
        return DEFAULT_YOUTUBE_WS_MODE.to_string();
    }
    match read_text_lossy(path) {
        Ok(text) => parse_youtube_ws_mode(&text),
        Err(_) => DEFAULT_YOUTUBE_WS_MODE.to_string(),
    }
}

/// Expand the YouTube WS preset into global options and one profile.
///
/// The `GooglevideoWS` profile is a Windows technique. nfqws2 applies exactly
/// one profile per flow - the first one whose filters match - and the WS
/// profile is written in front of the generic profiles, so on Linux it won the
/// race for `*.googlevideo.com` and pre-empted the `Youtube` profile, whose
/// `multisplit:seqovl=...:seqovl_pattern=tls_google` split is what actually
/// defeats the DPI for the video CDN. Its `wssize` instances rewrite the
/// client window and only lift it when the reply direction is seen, so on a
/// capture plan without inbound ports they throttle the download.
///
/// `posix` therefore keeps only the hostname cache, which is useful on its own
/// (`--ipcache-hostname` lets hostlists match by IP for zero-phase strategies),
/// and leaves `googlevideo.com` to the strategy's own TLS-desync profile.
fn resolve_youtube_ws_args(mode: &str, posix: bool) -> (Vec<String>, Vec<String>) {
    let normalized = normalize_youtube_ws_mode(mode);
    let (actions, extra): (&[&str], &[&str]) = match normalized.as_str() {
        "ws-fake" => (&WS_FAKE_ACTIONS, &WS_FAKE_EXTRA),
        "ws-disorder" => (&WS_DISORDER_ACTIONS, &[]),
        "ws-disorder2" => (&WS_DISORDER2_ACTIONS, &[]),
        _ => return (Vec::new(), Vec::new()),
    };
    if posix {
        return (vec![YOUTUBE_WS_IPCACHE.to_string()], Vec::new());
    }
    let mut options: Vec<String> = YOUTUBE_WS_OPTIONS
        .iter()
        .map(|value| value.to_string())
        .collect();
    options.extend(extra.iter().map(|value| value.to_string()));
    let mut profile: Vec<String> = YOUTUBE_WS_PROFILE_HEAD
        .iter()
        .map(|value| value.to_string())
        .collect();
    profile.extend(actions.iter().map(|value| value.to_string()));
    profile.push("--new".to_string());
    (options, profile)
}

fn with_separator(path: &Path, separator: char) -> String {
    format!("{}{separator}", path.to_string_lossy())
}

fn strategy_variables(
    context: &CompileContext,
    settings: &Value,
    options: &CommandOptions,
    dialect: Dialect,
) -> HashMap<String, String> {
    let separator = dialect.separator();
    let posix = dialect.is_posix_engine();
    let (game_filter, game_filter_tcp, game_filter_udp) =
        get_game_filter_values(&context.script_dir, settings, options);
    let youtube_mode = options
        .youtube_ws_mode
        .as_deref()
        .map(normalize_youtube_ws_mode)
        .unwrap_or_else(|| {
            read_youtube_ws_mode(&context.script_dir.join("utils").join(YOUTUBE_WS_FILENAME))
        });
    let (youtube_options, youtube_profile) = resolve_youtube_ws_args(&youtube_mode, posix);
    let mut variables = HashMap::new();
    variables.insert(
        "%~dp0".to_string(),
        with_separator(&context.script_dir, separator),
    );
    variables.insert(
        "%CD%".to_string(),
        context.script_dir.to_string_lossy().into_owned(),
    );
    variables.insert(
        "%BIN%".to_string(),
        with_separator(&context.bin_dir, separator),
    );
    variables.insert(
        "%LISTS%".to_string(),
        with_separator(&context.lists_dir, separator),
    );
    variables.insert(
        "%LUA%".to_string(),
        with_separator(&context.lua_dir, separator),
    );
    variables.insert("%GameFilter%".to_string(), game_filter);
    variables.insert("%GameFilterTCP%".to_string(), game_filter_tcp);
    variables.insert("%GameFilterUDP%".to_string(), game_filter_udp);
    variables.insert("%YoutubeWSOptions%".to_string(), youtube_options.join(" "));
    variables.insert("%YoutubeWSProfile%".to_string(), youtube_profile.join(" "));
    variables
}

fn compiled_executable(
    context: &CompileContext,
    options: &CommandOptions,
    dialect: Dialect,
) -> PathBuf {
    options.executable.clone().unwrap_or_else(|| {
        let engine = if dialect == Dialect::Windows {
            WINWS2_EXE
        } else {
            NFQWS2_EXE
        };
        context.bin_dir.join(engine)
    })
}

fn apply_vpn_priority(
    argv: &mut Vec<String>,
    settings: &Value,
    options: &CommandOptions,
    lists_dir: &Path,
    warnings: &mut Vec<String>,
) {
    let excluded_text = options
        .udp_exclude_ports
        .clone()
        .unwrap_or_else(|| settings_string(settings, "zapret_udp_exclude_ports"));
    let excluded = ports::parse_port_ranges(&excluded_text);
    if !excluded.is_empty() {
        *argv = ports::exclude_udp_ports(argv, &excluded);
    }

    let mut adapter_indexes: Vec<i64> = options
        .adapter_indexes
        .iter()
        .copied()
        .filter(|index| *index >= 0)
        .collect();
    adapter_indexes.sort_unstable();
    adapter_indexes.dedup();

    let mut remote_ips: Vec<String> = options
        .remote_ips
        .iter()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
        .collect();
    remote_ips.sort();
    remote_ips.dedup();

    if adapter_indexes.is_empty() && remote_ips.is_empty() {
        return;
    }

    if !remote_ips.is_empty() {
        let path = lists_dir.join("ipset-vpn-exclude.txt");
        let text = format!("{}\n", remote_ips.join("\n"));
        if let Err(error) = std::fs::write(&path, text) {
            warnings.push(format!(
                "failed to write VPN exclude list {}: {error}",
                path.display()
            ));
        }
        argv.push(format!("--ipset-exclude={}", path.display()));
    }

    if !adapter_indexes.is_empty() {
        let raw_filter = adapter_indexes
            .iter()
            .map(|index| format!("(ifIdx != {index} and subIfIdx != {index})"))
            .collect::<Vec<_>>()
            .join(" and ");
        let combined = format!("({raw_filter})");
        argv.push(format!("--wf-raw-part={combined}"));
    }
}

/// Compile a strategy into a dialect-neutral plan.
pub fn compile(
    paths: &AppPaths,
    settings_json: &str,
    script_name: &str,
    dialect: Dialect,
    options: &CommandOptions,
) -> Result<CommandPlan> {
    let settings: Value = serde_json::from_str(settings_json.trim_start_matches('\u{feff}'))
        .unwrap_or_else(|_| Value::Object(serde_json::Map::new()));
    let context = resolve_context(paths, script_name, options);
    let mut warnings = Vec::new();

    let (executable, mut argv) = if let Some(base) = &options.base_command {
        match base.split_first() {
            Some((executable, argv)) => (PathBuf::from(executable), argv.to_vec()),
            None => (compiled_executable(&context, options, dialect), Vec::new()),
        }
    } else {
        let text = read_text_lossy(&context.script_path)?;
        let variables = strategy_variables(&context, &settings, options, dialect);
        let executable = compiled_executable(&context, options, dialect);
        match strategy::parse_strategy_text(&text, &variables) {
            Some(command) => (executable, command.argv),
            None => {
                warnings.push(format!(
                    "no {} launch line in {}",
                    WINWS2_EXE,
                    context.script_path.display()
                ));
                (executable, Vec::new())
            }
        }
    };

    if !executable.as_os_str().is_empty() && !executable.exists() {
        warnings.push(format!(
            "executable does not exist: {}",
            executable.display()
        ));
    }

    if options.include_service_extensions() {
        let selected = selected_service_ids(&settings);
        let lists_dir = context.lists_dir.to_string_lossy();
        let catalog = crate::routing::catalog::load_catalog(paths);
        argv.extend(catalog.command_extensions_with_legacy(
            &selected,
            service_rules::load_rules(),
            &lists_dir,
        ));
    }

    if options.apply_vpn_priority() {
        apply_vpn_priority(
            &mut argv,
            &settings,
            options,
            &context.lists_dir,
            &mut warnings,
        );
    }

    // Shipped NetZapret presets repeat the full active-runtime path for every
    // blob/lua/list reference. With the engine working directory fixed to
    // `bin/`, rewriting those prefixes to relative paths keeps the longest
    // preset (~31k characters) below the Windows CreateProcess limit instead
    // of relying on `@command.args`, which winws2 limits to 16 KiB and a
    // single file.
    #[cfg(target_os = "windows")]
    if dialect == Dialect::Windows {
        crate::engine_args::compact_runtime_paths(&mut argv, &context.script_dir, &context.bin_dir);
    }

    let capture = CapturePlan::from_argv(&argv);
    Ok(CommandPlan {
        executable,
        argv,
        capture,
        warnings,
    })
}

/// `compose_command(paths_json, settings_json, script_name, dialect, options_json)`
/// as exposed to Python.
pub fn compose_command(
    paths_json: &str,
    settings_json: &str,
    script_name: &str,
    dialect_name: &str,
    options_json: &str,
) -> Result<String> {
    let paths: AppPaths = serde_json::from_str(paths_json.trim_start_matches('\u{feff}'))
        .map_err(|error| CoreError::InvalidInput(format!("invalid paths JSON: {error}")))?;
    let dialect = Dialect::parse(dialect_name)?;
    let options: CommandOptions = if options_json.trim().is_empty() {
        CommandOptions::default()
    } else {
        serde_json::from_str(options_json.trim_start_matches('\u{feff}'))
            .map_err(|error| CoreError::InvalidInput(format!("invalid options JSON: {error}")))?
    };
    let plan = compile(&paths, settings_json, script_name, dialect, &options)?;
    let context = resolve_context(&paths, script_name, &options);
    let mut dialect_options = options.dialect_options(dialect);
    // Relative strategy paths (`..\lua\...`) are resolved from the process
    // working directory, which is `bin` for both winws2 and nfqws2.
    dialect_options.base_dir = Some(context.bin_dir);
    let plan = dialect::translate(plan, dialect, &dialect_options);
    serde_json::to_string(&plan)
        .map_err(|error| CoreError::InvalidInput(format!("cannot serialize plan: {error}")))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    struct Fixture {
        root: PathBuf,
    }

    impl Fixture {
        fn new() -> Self {
            let id = COUNTER.fetch_add(1, Ordering::Relaxed);
            let root =
                std::env::temp_dir().join(format!("zen-command-{}-{id}", std::process::id()));
            let _ = std::fs::remove_dir_all(&root);
            for folder in ["bin", "lists", "lua", "utils"] {
                std::fs::create_dir_all(root.join(folder)).unwrap();
            }
            std::fs::write(root.join("bin").join(WINWS2_EXE), b"").unwrap();
            std::fs::write(root.join("bin").join(NFQWS2_EXE), b"").unwrap();
            Self { root }
        }

        fn write(&self, relative: &str, text: &str) {
            let path = self.root.join(relative);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, text).unwrap();
        }

        fn options(&self) -> CommandOptions {
            CommandOptions {
                script_path: Some(self.root.join("general.bat")),
                bin_dir: Some(self.root.join("bin")),
                lists_dir: Some(self.root.join("lists")),
                lua_dir: Some(self.root.join("lua")),
                ..CommandOptions::default()
            }
        }

        fn compile(
            &self,
            dialect: Dialect,
            settings: &str,
            options: &CommandOptions,
        ) -> CommandPlan {
            compile(
                &AppPaths::portable(&self.root),
                settings,
                "general.bat",
                dialect,
                options,
            )
            .expect("plan")
        }

        fn compile_linux(&self, settings: &str, options: &CommandOptions) -> CommandPlan {
            let base = self.compile(Dialect::Linux, settings, options);
            let mut dialect_options = options.dialect_options(Dialect::Linux);
            dialect_options.base_dir = Some(self.root.join("bin"));
            dialect::translate(base, Dialect::Linux, &dialect_options)
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.root);
        }
    }

    /// Build the expected Windows path for a file under `fixture.root`, using
    /// backslashes as separators no matter which host runs the test.
    #[cfg(not(target_os = "windows"))]
    fn win_path(fixture: &Fixture, folder: &str, file: &str) -> String {
        format!("{}\\{file}", fixture.root.join(folder).to_string_lossy())
    }

    #[test]
    fn expands_launcher_variables_and_continuations() {
        let fixture = Fixture::new();
        fixture.write(
            "general.bat",
            include_str!("../tests/fixtures/command/continuation.bat"),
        );
        let plan = fixture.compile(
            Dialect::Windows,
            r#"{"zapret_game_filter_mode":"disabled"}"#,
            &fixture.options(),
        );
        assert_eq!(plan.executable, fixture.root.join("bin").join(WINWS2_EXE));
        #[cfg(target_os = "windows")]
        let expected = vec![
            "--wf-tcp-out=80,443,12".to_string(),
            "--lua-init=@..\\lua\\blobs.lua".to_string(),
            "--hostlist=..\\lists\\list-general.txt".to_string(),
        ];
        #[cfg(not(target_os = "windows"))]
        let expected = vec![
            "--wf-tcp-out=80,443,12".to_string(),
            format!("--lua-init=@{}", win_path(&fixture, "lua", "blobs.lua")),
            format!(
                "--hostlist={}",
                win_path(&fixture, "lists", "list-general.txt")
            ),
        ];
        assert_eq!(plan.argv, expected);
        assert_eq!(plan.capture.tcp_out, vec![(80, 80), (443, 443), (12, 12)]);
    }

    #[test]
    fn linux_dialect_keeps_profile_args_and_uses_forward_slashes() {
        let fixture = Fixture::new();
        fixture.write(
            "general.bat",
            include_str!("../tests/fixtures/command/continuation.bat"),
        );
        let mut options = fixture.options();
        options.qnum = Some(200);
        let plan = fixture.compile_linux(r#"{"zapret_game_filter_mode":"disabled"}"#, &options);
        // qnum is injected, `--wf-*` leaves argv, profile args survive.
        assert_eq!(plan.argv[0], "--qnum=200");
        assert!(!plan.argv.iter().any(|arg| arg.starts_with("--wf-")));
        assert!(plan.argv.iter().any(|arg| arg.starts_with("--lua-init=@")));
        let lua_init = plan
            .argv
            .iter()
            .find(|arg| arg.starts_with("--lua-init=@"))
            .expect("lua-init");
        assert!(!lua_init.contains('\\'));
        assert!(
            lua_init.ends_with(r"/lua/blobs.lua"),
            "expected forward-slash path, got {lua_init}"
        );
        // Capture moved out of argv into the plan.
        assert_eq!(plan.capture.tcp_out, vec![(80, 80), (443, 443), (12, 12)]);
    }

    #[test]
    fn drops_comments_and_supports_quoted_values_with_spaces() {
        let fixture = Fixture::new();
        fixture.write(
            "general.bat",
            include_str!("../tests/fixtures/command/quotes-and-comments.bat"),
        );
        let plan = fixture.compile(Dialect::Windows, "{}", &fixture.options());
        assert_eq!(plan.argv, vec!["--name=Domain Quic", "--filter-udp=443"]);
    }

    #[test]
    fn no_launch_line_yields_a_warning_and_no_argv() {
        let fixture = Fixture::new();
        fixture.write(
            "general.bat",
            include_str!("../tests/fixtures/command/no-winws2.bat"),
        );
        let plan = fixture.compile(Dialect::Windows, "{}", &fixture.options());
        assert!(plan.argv.is_empty());
        assert_eq!(plan.warnings.len(), 1);
        assert!(plan.warnings[0].contains("no winws2.exe launch line"));
    }

    #[test]
    fn missing_executable_is_reported_without_losing_argv() {
        let fixture = Fixture::new();
        std::fs::remove_file(fixture.root.join("bin").join(WINWS2_EXE)).unwrap();
        fixture.write("general.bat", "\"%BIN%winws2.exe\" --filter-tcp=443\n");
        let plan = fixture.compile(Dialect::Windows, "{}", &fixture.options());
        assert_eq!(plan.argv, vec!["--filter-tcp=443"]);
        assert!(
            plan.warnings
                .iter()
                .any(|line| line.contains("executable does not exist"))
        );
    }

    #[test]
    fn fortnite_forces_the_full_game_filter_range() {
        let fixture = Fixture::new();
        fixture.write(
            "general.bat",
            "\"%BIN%winws2.exe\" --wf-tcp-out=%GameFilterTCP% --wf-udp-out=%GameFilterUDP%\n",
        );
        let plan = fixture.compile(
            Dialect::Windows,
            r#"{"zapret_game_filter_mode":"disabled","selected_service_ids":["fortnite"]}"#,
            &fixture.options(),
        );
        assert_eq!(
            plan.argv,
            vec![
                "--wf-tcp-out=1024-65535".to_string(),
                "--wf-udp-out=1024-65535".to_string(),
            ]
        );
    }

    #[test]
    fn runtime_game_filter_ranges_win_when_the_mode_matches() {
        let fixture = Fixture::new();
        fixture.write(
            "utils/game_filter.enabled",
            "mode=all\ntcp=2000-3000\nudp=4000-5000\n",
        );
        fixture.write(
            "general.bat",
            "\"%BIN%winws2.exe\" --wf-tcp-out=%GameFilterTCP% --wf-udp-out=%GameFilterUDP%\n",
        );
        let plan = fixture.compile(
            Dialect::Windows,
            r#"{"zapret_game_filter_mode":"tcpudp"}"#,
            &fixture.options(),
        );
        assert_eq!(
            plan.argv,
            vec![
                "--wf-tcp-out=2000-3000".to_string(),
                "--wf-udp-out=4000-5000".to_string(),
            ]
        );
    }

    #[test]
    fn youtube_ws_modes_expand_into_options_and_profile() {
        let fixture = Fixture::new();
        fixture.write("utils/youtube_ws.enabled", "mode=ws-fake\n");
        fixture.write(
            "general.bat",
            "\"%BIN%winws2.exe\" %YoutubeWSOptions% %YoutubeWSProfile%\n",
        );
        let plan = fixture.compile(Dialect::Windows, "{}", &fixture.options());
        assert!(plan.argv.iter().any(|arg| arg == "--wf-tcp-empty=1"));
        assert!(plan.argv.iter().any(|arg| arg == "--blob=gz:0x00000000"));
        assert!(plan.argv.iter().any(|arg| arg == "--name=GooglevideoWS"));
        assert!(plan.argv.iter().any(|arg| arg
            == "--lua-desync=fake:blob=gz:tcp_seq=-10000:tcp_ack=-66000:ip_id=zero:repeats=5"));
        assert_eq!(plan.argv.last().map(String::as_str), Some("--new"));

        let (options, profile) = resolve_youtube_ws_args("ws-disorder2", false);
        assert!(profile.iter().any(|arg| arg.contains("endhost-3")));
        assert!(!options.iter().any(|arg| arg == "--blob=gz:0x00000000"));
        assert!(
            options
                .iter()
                .any(|arg| arg.contains("wssize-compensate.lua"))
        );
    }

    // nfqws2 applies one profile per flow - the first one whose filters match.
    // The GooglevideoWS profile is written in front of the generic ones, so on
    // Linux it must not be emitted at all: it would take `*.googlevideo.com`
    // away from the strategy profile whose `seqovl`+`tls_google` split works.
    #[test]
    fn linux_leaves_googlevideo_to_the_strategy_profile() {
        let fixture = Fixture::new();
        fixture.write("utils/youtube_ws.enabled", "mode=ws-disorder\n");
        fixture.write(
            "general.bat",
            "\"%BIN%winws2.exe\" %YoutubeWSOptions% \
             --name=Youtube --filter-tcp=443 --lua-desync=multisplit:pos=1:seqovl=681 \
             %YoutubeWSProfile%\n",
        );
        let plan = fixture.compile(Dialect::Linux, "{}", &fixture.options());
        assert!(!plan.argv.iter().any(|arg| arg.contains("GooglevideoWS")));
        assert!(!plan.argv.iter().any(|arg| arg.contains("wssize")));
        assert!(!plan.argv.iter().any(|arg| arg == "--wf-tcp-empty=1"));
        assert!(plan.argv.iter().any(|arg| arg == YOUTUBE_WS_IPCACHE));
        assert!(
            !plan
                .warnings
                .iter()
                .any(|line| line.contains("youtube ws mode")),
            "the default WS mode must not warn on every Linux launch: {:?}",
            plan.warnings
        );
    }

    #[test]
    fn linux_plan_checks_nfqws2_not_winws2() {
        let fixture = Fixture::new();
        std::fs::remove_file(fixture.root.join("bin").join(WINWS2_EXE)).unwrap();
        fixture.write("general.bat", "\"%BIN%winws2.exe\" --filter-tcp=443\n");
        let plan = fixture.compile(Dialect::Linux, "{}", &fixture.options());
        assert!(plan.executable.ends_with(NFQWS2_EXE));
        assert!(
            !plan
                .warnings
                .iter()
                .any(|line| line.contains("executable does not exist")),
            "{:?}",
            plan.warnings
        );
    }

    #[test]
    fn windows_still_expands_the_youtube_ws_profile() {
        let fixture = Fixture::new();
        fixture.write("utils/youtube_ws.enabled", "mode=ws-disorder\n");
        fixture.write(
            "general.bat",
            "\"%BIN%winws2.exe\" %YoutubeWSOptions% %YoutubeWSProfile%\n",
        );
        let plan = fixture.compile(Dialect::Windows, "{}", &fixture.options());
        assert!(plan.argv.iter().any(|arg| arg == "--name=GooglevideoWS"));
        assert!(plan.argv.iter().any(|arg| arg == "--wf-tcp-empty=1"));
        assert!(plan.warnings.is_empty());
    }

    #[test]
    fn disabled_youtube_ws_adds_nothing() {
        let fixture = Fixture::new();
        fixture.write("utils/youtube_ws.enabled", "mode=disabled\n");
        fixture.write(
            "general.bat",
            "\"%BIN%winws2.exe\" %YoutubeWSOptions% %YoutubeWSProfile% --new\n",
        );
        let plan = fixture.compile(Dialect::Windows, "{}", &fixture.options());
        assert_eq!(plan.argv, vec!["--new"]);
    }

    #[test]
    fn youtube_mode_falls_back_to_the_default() {
        assert_eq!(
            parse_youtube_ws_mode("mode=nope\n"),
            DEFAULT_YOUTUBE_WS_MODE
        );
        assert_eq!(parse_youtube_ws_mode(""), DEFAULT_YOUTUBE_WS_MODE);
        assert_eq!(parse_youtube_ws_mode("mode=ws-disorder2\n"), "ws-disorder2");
    }

    #[test]
    fn service_extensions_are_appended_with_the_lists_directory() {
        let fixture = Fixture::new();
        fixture.write("general.bat", "\"%BIN%winws2.exe\" --new\n");
        let plan = fixture.compile(
            Dialect::Windows,
            r#"{"selected_service_ids":["league-of-legends"]}"#,
            &fixture.options(),
        );
        assert!(plan.argv.contains(&"--name=League of Legends".to_string()));
        #[cfg(target_os = "windows")]
        let expected_ipset = "--ipset=..\\lists/ipset-lol.txt".to_string();
        #[cfg(not(target_os = "windows"))]
        let expected_ipset = {
            let lists_path = fixture.root.join("lists");
            let lists = lists_path.to_string_lossy();
            format!("--ipset={lists}/ipset-lol.txt")
        };
        assert!(plan.argv.contains(&expected_ipset));
        assert_eq!(plan.argv.iter().filter(|arg| *arg == "--new").count(), 2);
    }

    #[test]
    fn vpn_priority_rewrites_udp_ports_and_adds_raw_part() {
        let fixture = Fixture::new();
        fixture.write(
            "general.bat",
            "\"%BIN%winws2.exe\" --wf-udp-out=443,51820,50000-50100 --filter-udp=443 --new\n",
        );
        let options = CommandOptions {
            adapter_indexes: vec![7, 3, 7],
            remote_ips: vec![" 10.0.0.2 ".into(), "10.0.0.1".into(), "10.0.0.2".into()],
            udp_exclude_ports: Some("443,51820".into()),
            ..fixture.options()
        };
        let plan = fixture.compile(Dialect::Windows, "{}", &options);
        assert_eq!(plan.argv[0], "--wf-udp-out=50000-50100");
        assert_eq!(plan.argv[1], "--filter-udp=12");
        assert!(plan.argv.contains(&"--wf-raw-part=((ifIdx != 3 and subIfIdx != 3) and (ifIdx != 7 and subIfIdx != 7))".to_string()));
        let exclude_path = fixture.root.join("lists").join("ipset-vpn-exclude.txt");
        assert_eq!(
            std::fs::read_to_string(exclude_path).unwrap(),
            "10.0.0.1\n10.0.0.2\n"
        );
        assert!(plan.capture.raw_parts[0].contains("ifIdx != 3"));
    }

    #[test]
    fn service_and_vpn_options_can_be_disabled() {
        let fixture = Fixture::new();
        fixture.write("general.bat", "\"%BIN%winws2.exe\" --new\n");
        let options = CommandOptions {
            include_service_extensions: Some(false),
            apply_vpn_priority: Some(false),
            adapter_indexes: vec![1],
            remote_ips: vec!["10.0.0.1".into()],
            ..fixture.options()
        };
        let plan = fixture.compile(
            Dialect::Windows,
            r#"{"selected_service_ids":["league-of-legends"],"zapret_udp_exclude_ports":"443"}"#,
            &options,
        );
        assert_eq!(plan.argv, vec!["--new"]);
        assert!(
            !fixture
                .root
                .join("lists")
                .join("ipset-vpn-exclude.txt")
                .exists()
        );
    }

    #[test]
    fn base_command_is_extended_without_reading_the_script() {
        let fixture = Fixture::new();
        let options = CommandOptions {
            base_command: Some(vec!["C:\\bin\\winws2.exe".into(), "--new".into()]),
            include_service_extensions: Some(true),
            apply_vpn_priority: Some(false),
            ..fixture.options()
        };
        let plan = fixture.compile(
            Dialect::Windows,
            r#"{"selected_service_ids":["league-of-legends"]}"#,
            &options,
        );
        assert_eq!(plan.executable, PathBuf::from("C:\\bin\\winws2.exe"));
        assert_eq!(plan.argv[0], "--new");
        assert!(plan.argv.contains(&"--name=League of Legends".to_string()));
    }

    #[test]
    fn capture_plan_reports_every_direction() {
        let argv: Vec<String> = [
            "--wf-tcp-out=80,443",
            "--wf-udp-out=443-500",
            "--wf-tcp-in=8080",
            "--wf-udp-in=9000-9001",
            "--wf-raw-part=tcp.DstPort == 8443",
        ]
        .iter()
        .map(|value| value.to_string())
        .collect();
        let capture = CapturePlan::from_argv(&argv);
        assert_eq!(capture.tcp_out, vec![(80, 80), (443, 443)]);
        assert_eq!(capture.udp_out, vec![(443, 500)]);
        assert_eq!(capture.tcp_in, vec![(8080, 8080)]);
        assert_eq!(capture.udp_in, vec![(9000, 9001)]);
        assert_eq!(capture.raw_parts, vec!["tcp.DstPort == 8443"]);
    }

    #[test]
    fn serialize_plan_uses_compact_port_strings() {
        let plan = CommandPlan {
            executable: PathBuf::from("winws2.exe"),
            argv: vec!["--wf-tcp-out=80,443".into()],
            capture: CapturePlan {
                tcp_out: vec![(80, 80), (443, 443)],
                ..CapturePlan::default()
            },
            warnings: Vec::new(),
        };
        let json = serde_json::to_value(&plan).unwrap();
        assert_eq!(json["capture"]["tcp_out"], "80,443");
        assert_eq!(json["capture"]["udp_out"], "");
        assert_eq!(json["capture"]["raw_parts"], serde_json::json!([]));
    }

    #[test]
    fn port_validation_matches_python() {
        assert_eq!(
            validate_port_ranges(" 80, 443 "),
            Some("80,443".to_string())
        );
        assert_eq!(validate_port_ranges("80;443"), Some("80,443".to_string()));
        assert_eq!(validate_port_ranges("0"), None);
        assert_eq!(validate_port_ranges("70000"), None);
        assert_eq!(validate_port_ranges("100-99"), None);
        assert_eq!(validate_port_ranges("123456"), None);
        assert_eq!(validate_port_ranges("80-"), None);
    }

    #[test]
    fn game_filter_parser_matches_python_semantics() {
        assert_eq!(
            parse_game_filter("mode=all\ntcp=1-2\nudp=3-4\n"),
            ("all".into(), "1-2".into(), "3-4".into())
        );
        assert_eq!(
            parse_game_filter("tcp=2000-3000\n"),
            (
                "disabled".into(),
                "2000-3000".into(),
                DEFAULT_GAME_FILTER_RANGE.into()
            )
        );
        assert_eq!(
            game_filter_vars("tcp", Some("1-2"), None),
            ("1-2".into(), "1-2".into(), "12".into())
        );
        assert_eq!(
            game_filter_vars("disabled", None, None),
            ("12".into(), "12".into(), "12".into())
        );
    }
}
