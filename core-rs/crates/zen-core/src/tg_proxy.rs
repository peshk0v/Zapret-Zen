//! `tg-ws-proxy-rs` argument building and connection links.
//!
//! Pure logic only: no sockets, no processes, no files. The supervisor turns
//! the result into a [`zen_platform::SpawnSpec`] and polls readiness with
//! `zen_platform::net::is_port_listening`; this module never touches the host.
//!
//! The argv shape mirrors the Rust `tg-ws-proxy-rs` v2.7.3 binary. The Python
//! fallback in `src/zapret_zen/services/components.py` (`_start_tg_ws_proxy`,
//! `_parse_tg_dc_ip_settings`, `tg_proxy_connect_links`) is the reference for
//! secret normalization, DC-IP parsing and the `dd` link prefix.

use std::path::PathBuf;

use crate::settings::AppSettings;

/// Component id, a contract with the Python UI.
pub const TG_WS_PROXY_BINARY: &str = "tg-ws-proxy-rs";
/// Worker treated as truly empty when `--dc-ip` is omitted.
pub const EMPTY_DC_SENTINEL: &str = "__empty__";
/// Upstream order when cfproxy is preferred (`tg_proxy_cfproxy_priority`).
pub const PINNED_UPSTREAM_CFPROXY: &str = "cfproxy,ws,tcp";
/// Default pool size, matching `int(tg_proxy_pool_size or 4)`.
pub const DEFAULT_POOL_SIZE: i64 = 4;
/// Default listen port, matching `AppSettings`.
pub const DEFAULT_PORT: u16 = 1443;
/// Loopback host used when the setting is blank.
pub const DEFAULT_HOST: &str = "127.0.0.1";

/// Everything [`build_argv`] needs, decoupled from the settings store so tests
/// can drive it directly.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TgProxyOptions {
    pub host: String,
    pub port: u16,
    pub secret: String,
    pub dc_ip: String,
    pub cfproxy_enabled: bool,
    pub cfproxy_priority: bool,
    pub cfproxy_domain: String,
    pub fronting_domain: String,
    pub pool_size: i64,
    pub log_file: Option<PathBuf>,
}

impl TgProxyOptions {
    /// Snapshot the `tg_proxy_*` settings as build inputs.
    pub fn from_settings(settings: &AppSettings, log_file: Option<PathBuf>) -> Self {
        Self {
            host: settings.tg_proxy_host.clone(),
            port: settings.tg_proxy_port,
            secret: settings.tg_proxy_secret.clone(),
            dc_ip: settings.tg_proxy_dc_ip.clone(),
            cfproxy_enabled: settings.tg_proxy_cfproxy_enabled,
            cfproxy_priority: settings.tg_proxy_cfproxy_priority,
            cfproxy_domain: settings.tg_proxy_cfproxy_domain.clone(),
            fronting_domain: settings.tg_proxy_fake_tls_domain.clone(),
            pool_size: settings.tg_proxy_pool_size,
            log_file,
        }
    }

    /// Address the worker binds and the supervisor probes for readiness.
    pub fn listen_addr(&self) -> (String, u16) {
        let host = self.host.trim();
        let host = if host.is_empty() {
            DEFAULT_HOST.to_string()
        } else {
            host.to_string()
        };
        let port = if self.port == 0 {
            DEFAULT_PORT
        } else {
            self.port
        };
        (host, port)
    }
}

/// Result of [`build_argv`]: the normalized secret, the argv after the program
/// name, and non-fatal findings.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TgProxyInvocation {
    pub secret: String,
    pub args: Vec<String>,
    pub warnings: Vec<String>,
}

/// Trim, lowercase and drop a leading `dd` from a raw proxy secret.
///
/// `(" ddABC ", ...)` becomes `("abc", None)`; an empty result yields a warning
/// because the caller has to generate a secret before starting the worker.
pub fn normalize_secret(raw: &str) -> (String, Option<String>) {
    let mut secret = raw.trim().to_lowercase();
    if secret.starts_with("dd") && secret.chars().count() > 2 {
        secret = secret[2..].to_string();
    }
    if secret.is_empty() {
        return (
            String::new(),
            Some("tg proxy secret is empty; generate one before starting the proxy".to_string()),
        );
    }
    (secret, None)
}

/// `_parse_tg_dc_ip_settings`: split on newline/comma/semicolon and trim.
///
/// An empty value returns the sentinel list so the worker keeps the DC map
/// truly empty instead of applying its hard-coded defaults.
pub fn parse_dc_ip_settings(value: &str) -> Vec<String> {
    let mut result: Vec<String> = Vec::new();
    for raw in value.split(['\n', ',', ';']) {
        let item = raw.trim();
        if !item.is_empty() {
            result.push(item.to_string());
        }
    }
    if result.is_empty() {
        result.push(EMPTY_DC_SENTINEL.to_string());
    }
    result
}

/// Build the argv tail for `tg-ws-proxy-rs`.
///
/// Ordering is fixed: `--host`, `--port`, `--secret`, repeated `--dc-ip`,
/// then optional `--cf-domain` / `--pinned-upstream`, `--fronting-domain`,
/// `--pool-size` and `--log-file`.
pub fn build_argv(options: &TgProxyOptions) -> TgProxyInvocation {
    let mut warnings = Vec::new();
    let mut args: Vec<String> = Vec::new();

    let (host, port) = options.listen_addr();
    if options.host.trim().is_empty() {
        warnings.push(format!("tg proxy host is empty; using {host}"));
    }
    if options.port == 0 {
        warnings.push(format!("tg proxy port is 0; using {DEFAULT_PORT}"));
    }
    args.push("--host".into());
    args.push(host);
    args.push("--port".into());
    args.push(port.to_string());

    let (secret, secret_warning) = normalize_secret(&options.secret);
    if let Some(warning) = secret_warning {
        warnings.push(warning);
    }
    args.push("--secret".into());
    args.push(secret.clone());

    for dc in parse_dc_ip_settings(&options.dc_ip) {
        // `tg-ws-proxy-rs` rejects the `__empty__` sentinel; omitting the
        // flag is what keeps its DC map empty.
        if dc == EMPTY_DC_SENTINEL {
            continue;
        }
        args.push("--dc-ip".into());
        args.push(dc);
    }

    // Bridge-less mode: without cfproxy there is nothing to front, so neither
    // `--cf-domain` nor `--pinned-upstream` is passed.
    if options.cfproxy_enabled {
        let domains = parse_domains(&options.cfproxy_domain);
        for domain in &domains {
            args.push("--cf-domain".into());
            args.push(domain.clone());
        }
        // Pinning cfproxy without any configured CF domain makes
        // `tg-ws-proxy-rs` refuse to start; the default ladder is correct then.
        if options.cfproxy_priority && !domains.is_empty() {
            args.push("--pinned-upstream".into());
            args.push(PINNED_UPSTREAM_CFPROXY.into());
        }
    }

    let fronting = options.fronting_domain.trim();
    if !fronting.is_empty() {
        args.push("--fronting-domain".into());
        args.push(fronting.to_string());
    }

    let pool_size = resolve_pool_size(options.pool_size, &mut warnings);
    args.push("--pool-size".into());
    args.push(pool_size.to_string());

    if let Some(log_file) = &options.log_file {
        if !log_file.as_os_str().is_empty() {
            args.push("--log-file".into());
            args.push(log_file.to_string_lossy().into_owned());
        }
    }

    TgProxyInvocation {
        secret,
        args,
        warnings,
    }
}

/// Parse one or more cf domains separated by commas, semicolons or newlines.
fn parse_domains(value: &str) -> Vec<String> {
    value
        .split([',', ';', '\n'])
        .map(str::trim)
        .filter(|item| !item.is_empty())
        .map(str::to_string)
        .collect()
}

/// `max(0, int(tg_proxy_pool_size or 4))` from the Python reference.
fn resolve_pool_size(raw: i64, warnings: &mut Vec<String>) -> i64 {
    if raw < 0 {
        warnings.push(format!("tg proxy pool size {raw} is negative; using 0"));
        return 0;
    }
    if raw == 0 { DEFAULT_POOL_SIZE } else { raw }
}

/// `tg_proxy_connect_links`: `tg://` for desktop clients and `https://t.me/`
/// for mobile clients, both with the `dd` (Fake TLS) secret prefix.
pub fn connect_links(host: &str, port: u16, secret: &str) -> [String; 2] {
    let (secret, _) = normalize_secret(secret);
    let host = host.trim();
    let dd_secret = format!("dd{secret}");
    [
        format!("tg://proxy?server={host}&port={port}&secret={dd_secret}"),
        format!("https://t.me/proxy?server={host}&port={port}&secret={dd_secret}"),
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    fn options() -> TgProxyOptions {
        TgProxyOptions {
            host: "127.0.0.1".into(),
            port: 1443,
            secret: "00112233445566778899aabbccddeeff".into(),
            dc_ip: "2:149.154.167.220\n4:149.154.167.220".into(),
            cfproxy_enabled: true,
            cfproxy_priority: true,
            cfproxy_domain: String::new(),
            fronting_domain: String::new(),
            pool_size: 4,
            log_file: None,
        }
    }

    fn arg_value<'a>(args: &'a [String], flag: &str) -> Option<&'a str> {
        args.iter()
            .position(|arg| arg == flag)
            .and_then(|index| args.get(index + 1))
            .map(String::as_str)
    }

    fn flag_count(args: &[String], flag: &str) -> usize {
        args.iter().filter(|arg| arg.as_str() == flag).count()
    }

    #[test]
    fn empty_dc_ip_uses_the_sentinel() {
        assert_eq!(parse_dc_ip_settings(""), vec![EMPTY_DC_SENTINEL]);
        assert_eq!(parse_dc_ip_settings("  ,\n;"), vec![EMPTY_DC_SENTINEL]);

        let mut opts = options();
        opts.dc_ip = String::new();
        let invocation = build_argv(&opts);
        assert_eq!(arg_value(&invocation.args, "--dc-ip"), None);
        assert_eq!(flag_count(&invocation.args, "--dc-ip"), 0);
    }

    #[test]
    fn several_dc_ip_entries_are_repeated() {
        let parsed = parse_dc_ip_settings("2:149.154.167.51, 4:149.154.167.91;1:1.2.3.4");
        assert_eq!(
            parsed,
            vec!["2:149.154.167.51", "4:149.154.167.91", "1:1.2.3.4"]
        );

        let invocation = build_argv(&options());
        assert_eq!(flag_count(&invocation.args, "--dc-ip"), 2);
        assert_eq!(
            arg_value(&invocation.args, "--dc-ip"),
            Some("2:149.154.167.220")
        );
    }

    #[test]
    fn several_cf_domains_from_commas() {
        let mut opts = options();
        opts.cfproxy_domain = "a.example.com, b.example.com".into();
        let invocation = build_argv(&opts);
        let domains: Vec<&str> = invocation
            .args
            .windows(2)
            .filter(|pair| pair[0] == "--cf-domain")
            .map(|pair| pair[1].as_str())
            .collect();
        assert_eq!(domains, vec!["a.example.com", "b.example.com"]);
    }

    #[test]
    fn empty_secret_produces_a_warning() {
        let mut opts = options();
        opts.secret = "   ".into();
        let invocation = build_argv(&opts);
        assert_eq!(invocation.secret, "");
        assert!(
            invocation
                .warnings
                .iter()
                .any(|warning| warning.contains("secret is empty"))
        );
        assert_eq!(arg_value(&invocation.args, "--secret"), Some(""));
    }

    #[test]
    fn cfproxy_disabled_omits_cf_domain_and_pinning() {
        let mut opts = options();
        opts.cfproxy_enabled = false;
        opts.cfproxy_domain = "front.example.com".into();
        let invocation = build_argv(&opts);
        assert_eq!(flag_count(&invocation.args, "--cf-domain"), 0);
        assert_eq!(flag_count(&invocation.args, "--pinned-upstream"), 0);
    }

    #[test]
    fn cfproxy_priority_pins_the_upstream_order() {
        let mut opts = options();
        opts.cfproxy_domain = "front.example.com".into();
        let invocation = build_argv(&opts);
        assert_eq!(
            arg_value(&invocation.args, "--cf-domain"),
            Some("front.example.com")
        );
        assert_eq!(
            arg_value(&invocation.args, "--pinned-upstream"),
            Some(PINNED_UPSTREAM_CFPROXY)
        );

        opts.cfproxy_priority = false;
        let unpinned = build_argv(&opts);
        assert_eq!(flag_count(&unpinned.args, "--pinned-upstream"), 0);
        assert_eq!(flag_count(&unpinned.args, "--cf-domain"), 1);
    }

    #[test]
    fn empty_cfproxy_domain_does_not_pin_cfproxy() {
        let mut opts = options();
        opts.cfproxy_domain = String::new();
        let invocation = build_argv(&opts);
        assert_eq!(flag_count(&invocation.args, "--cf-domain"), 0);
        assert_eq!(flag_count(&invocation.args, "--pinned-upstream"), 0);
    }

    #[test]
    fn links_contain_the_dd_prefix() {
        let links = connect_links("127.0.0.1", 1443, "0011223344556677");
        assert!(links[0].starts_with("tg://proxy?"));
        assert!(links[1].starts_with("https://t.me/proxy?"));
        for link in &links {
            assert!(link.contains("server=127.0.0.1"));
            assert!(link.contains("port=1443"));
            assert!(link.contains("secret=dd0011223344556677"));
        }
    }

    #[test]
    fn secret_already_prefixed_with_dd_is_not_double_prefixed() {
        let links = connect_links("127.0.0.1", 1443, " ddAABBCC ");
        assert!(links[0].contains("secret=ddaabbcc"));
        assert!(!links[0].contains("dddd"));
        assert!(!links[1].contains("dddd"));
    }

    #[test]
    fn fronting_domain_and_log_file_are_passed_when_set() {
        let mut opts = options();
        opts.fronting_domain = "www.example.com".into();
        opts.log_file = Some(PathBuf::from("/tmp/tg.log"));
        let invocation = build_argv(&opts);
        assert_eq!(
            arg_value(&invocation.args, "--fronting-domain"),
            Some("www.example.com")
        );
        assert_eq!(
            arg_value(&invocation.args, "--log-file"),
            Some("/tmp/tg.log")
        );

        opts.fronting_domain = String::new();
        opts.log_file = None;
        let bare = build_argv(&opts);
        assert_eq!(flag_count(&bare.args, "--fronting-domain"), 0);
        assert_eq!(flag_count(&bare.args, "--log-file"), 0);
    }

    #[test]
    fn pool_size_defaults_and_clamps() {
        let mut opts = options();
        opts.pool_size = 0;
        assert_eq!(arg_value(&build_argv(&opts).args, "--pool-size"), Some("4"));

        opts.pool_size = 8;
        assert_eq!(arg_value(&build_argv(&opts).args, "--pool-size"), Some("8"));

        opts.pool_size = -3;
        let clamped = build_argv(&opts);
        assert_eq!(arg_value(&clamped.args, "--pool-size"), Some("0"));
        assert!(
            clamped
                .warnings
                .iter()
                .any(|item| item.contains("negative"))
        );
    }

    #[test]
    fn argv_order_matches_the_contract() {
        let invocation = build_argv(&options());
        assert_eq!(invocation.args[0], "--host");
        assert_eq!(invocation.args[1], "127.0.0.1");
        assert_eq!(invocation.args[2], "--port");
        assert_eq!(invocation.args[3], "1443");
        assert_eq!(invocation.args[4], "--secret");
    }

    #[test]
    fn from_settings_maps_every_field() {
        let settings = AppSettings {
            tg_proxy_secret: " DDabcdef ".into(),
            tg_proxy_cfproxy_domain: "cf.example.com".into(),
            tg_proxy_fake_tls_domain: "front.example.com".into(),
            tg_proxy_pool_size: 6,
            ..AppSettings::default()
        };

        let opts = TgProxyOptions::from_settings(&settings, None);
        assert_eq!(opts.host, settings.tg_proxy_host);
        assert_eq!(opts.port, settings.tg_proxy_port);
        assert_eq!(opts.secret, settings.tg_proxy_secret);
        assert_eq!(opts.cfproxy_domain, "cf.example.com");
        assert_eq!(opts.fronting_domain, "front.example.com");
        assert_eq!(opts.pool_size, 6);

        let invocation = build_argv(&opts);
        assert_eq!(invocation.secret, "abcdef");
    }

    #[test]
    fn listen_addr_falls_back_to_loopback_and_default_port() {
        let opts = TgProxyOptions {
            host: "  ".into(),
            port: 0,
            ..options()
        };
        assert_eq!(opts.listen_addr(), (DEFAULT_HOST.to_string(), DEFAULT_PORT));
    }
}
