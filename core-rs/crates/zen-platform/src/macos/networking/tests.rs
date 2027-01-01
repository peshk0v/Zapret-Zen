use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use super::super::commands::{CommandOutput, CommandRunner};
use super::super::launchd::LaunchdService;
use super::super::pfctl::PfctlFirewall;
use super::*;

static COUNTER: AtomicU64 = AtomicU64::new(0);

#[derive(Default)]
struct FakeRoute {
    gateway: Option<String>,
    interface: Option<String>,
}

struct FakeState {
    calls: Vec<(String, Vec<String>)>,
    services: Vec<(String, Option<String>, bool)>,
    dns: HashMap<String, Vec<String>>,
    routes: HashMap<String, FakeRoute>,
    default_routes: HashMap<String, (String, Option<String>)>,
    ifconfig: HashMap<String, String>,
    launchd: HashMap<String, (bool, bool, Option<u32>)>,
    fail_commands: HashMap<String, CommandOutput>,
    dns_reject_set: bool,
    route_ignore_add: bool,
    id_uid: String,
    id_groups: String,
    sw_vers: String,
    extensions: String,
    pf_enabled: bool,
}

impl FakeState {
    fn new() -> Self {
        let mut dns = HashMap::new();
        dns.insert("Wi-Fi".to_string(), vec!["192.168.1.1".to_string()]);
        dns.insert("Ethernet".to_string(), Vec::new());
        let mut default_routes = HashMap::new();
        default_routes.insert(
            "inet".to_string(),
            ("192.168.1.1".to_string(), Some("en0".to_string())),
        );
        let mut ifconfig = HashMap::new();
        ifconfig.insert(
            "en0".to_string(),
            "flags=8863<UP,BROADCAST> status: active\ninet 192.168.1.10 netmask 0xffffff00\n"
                .to_string(),
        );
        ifconfig.insert(
            "en1".to_string(),
            "flags=8863<UP,BROADCAST> status: active\ninet 10.0.0.5 netmask 0xffffff00\n"
                .to_string(),
        );
        Self {
            calls: Vec::new(),
            services: vec![
                ("Wi-Fi".into(), Some("en0".into()), true),
                ("Ethernet".into(), Some("en1".into()), true),
                ("Thunderbolt Bridge".into(), Some("bridge0".into()), false),
                ("WireGuard".into(), Some("utun4".into()), true),
            ],
            dns,
            routes: HashMap::new(),
            default_routes,
            ifconfig,
            launchd: HashMap::new(),
            fail_commands: HashMap::new(),
            dns_reject_set: false,
            route_ignore_add: false,
            id_uid: "0".into(),
            id_groups: "staff admin".into(),
            sw_vers: "15.1".into(),
            extensions: "0 extension(s)\n".into(),
            pf_enabled: true,
        }
    }

    fn calls_contain(&self, program: &str, args: &[&str]) -> bool {
        self.calls.iter().any(|(name, recorded)| {
            name == program && recorded.iter().map(String::as_str).eq(args.iter().copied())
        })
    }

    fn fail(&mut self, command: &str, stderr: &str) {
        self.fail_commands
            .insert(command.to_string(), CommandOutput::failed(stderr));
    }
}

struct FakeRunner {
    state: Arc<Mutex<FakeState>>,
}

fn networksetup(state: &mut FakeState, args: &[String]) -> CommandOutput {
    let Some(command) = args.first().map(String::as_str) else {
        return CommandOutput::failed("networksetup: missing command");
    };
    match command {
        "-listallnetworkservices" => {
            let mut lines =
                vec!["An asterisk (*) denotes that a network service is disabled.".to_string()];
            for (name, _, enabled) in &state.services {
                lines.push(if *enabled {
                    name.clone()
                } else {
                    format!("*{name}")
                });
            }
            CommandOutput::ok(lines.join("\n") + "\n")
        }
        "-listnetworkserviceorder" => {
            let mut lines =
                vec!["An asterisk (*) denotes that a network service is disabled.".to_string()];
            for (index, (name, device, _)) in state.services.iter().enumerate() {
                lines.push(format!("({}) {name}", index + 1));
                if let Some(device) = device {
                    lines.push(format!("(Hardware Port: {name}, Device: {device})"));
                }
                lines.push(String::new());
            }
            CommandOutput::ok(lines.join("\n"))
        }
        "-getdnsservers" => {
            let service = args.get(1).cloned().unwrap_or_default();
            if !state.services.iter().any(|(name, _, _)| name == &service) {
                return CommandOutput::failed("** Error: The parameters were not valid.");
            }
            let servers = state.dns.get(&service).cloned().unwrap_or_default();
            if servers.is_empty() {
                CommandOutput::ok(format!("There aren't any DNS Servers set on {service}.\n"))
            } else {
                CommandOutput::ok(servers.join("\n") + "\n")
            }
        }
        "-setdnsservers" => {
            let service = args.get(1).cloned().unwrap_or_default();
            let servers: Vec<String> = args
                .iter()
                .skip(2)
                .filter(|value| value.as_str() != "Empty")
                .cloned()
                .collect();
            if !state.dns_reject_set {
                state.dns.insert(service, servers);
            }
            CommandOutput::ok("")
        }
        "-getinfo" => {
            let service = args.get(1).cloned().unwrap_or_default();
            let device = state
                .services
                .iter()
                .find(|(name, _, _)| name == &service)
                .and_then(|(_, device, _)| device.clone());
            let text = device
                .and_then(|device| state.ifconfig.get(&device).cloned())
                .unwrap_or_default();
            let (ipv4, ipv6) = network::parse_ifconfig_addresses(&text);
            CommandOutput::ok(format!(
                "IP address: {}\nIPv6 IP address: {}\n",
                ipv4.unwrap_or_else(|| "none".to_string()),
                ipv6.unwrap_or_else(|| "none".to_string())
            ))
        }
        _ => CommandOutput::ok(""),
    }
}

fn route_command(state: &mut FakeState, args: &[String]) -> CommandOutput {
    let mut index = 0;
    if args.get(index).map(String::as_str) == Some("-n") {
        index += 1;
    }
    let verb = args.get(index).cloned().unwrap_or_default();
    index += 1;
    let mut family = "inet".to_string();
    if verb == "get" {
        if args.get(index).map(String::as_str) == Some("-inet6") {
            family = "inet6".to_string();
            index += 1;
        }
        let destination = args.get(index).cloned().unwrap_or_default();
        if destination == "default" {
            return match state.default_routes.get(&family) {
                Some((gateway, interface)) => CommandOutput::ok(format!(
                    "route to: default\ndestination: default\ngateway: {gateway}\ninterface: {}\n",
                    interface.clone().unwrap_or_default()
                )),
                None => CommandOutput::failed("route: writing to routing socket: not in table"),
            };
        }
        let key = format!("{family}:{destination}");
        if let Some(route) = state.routes.get(&key) {
            let mut output = format!("route to: {destination}\ndestination: {destination}\n");
            if let Some(gateway) = &route.gateway {
                output.push_str(&format!("gateway: {gateway}\n"));
            }
            if let Some(interface) = &route.interface {
                output.push_str(&format!("interface: {interface}\n"));
            }
            return CommandOutput::ok(output);
        }
        return match state.default_routes.get(&family) {
            Some((gateway, interface)) => CommandOutput::ok(format!(
                "route to: {destination}\ndestination: default\ngateway: {gateway}\ninterface: {}\n",
                interface.clone().unwrap_or_default()
            )),
            None => CommandOutput::failed("route: writing to routing socket: not in table"),
        };
    }
    if args.get(index).map(String::as_str) == Some("-inet6") {
        family = "inet6".to_string();
        index += 1;
    }
    index += 1; // -net / -host
    let destination = args.get(index).cloned().unwrap_or_default();
    index += 1;
    let rest = &args[index.min(args.len())..];
    let key = format!("{family}:{destination}");
    match verb.as_str() {
        "add" => {
            if state.route_ignore_add {
                return CommandOutput::ok("");
            }
            let route = if rest.first().map(String::as_str) == Some("-interface") {
                FakeRoute {
                    gateway: None,
                    interface: rest.get(1).cloned(),
                }
            } else {
                FakeRoute {
                    gateway: rest.first().cloned(),
                    interface: None,
                }
            };
            state.routes.insert(key, route);
            CommandOutput::ok("")
        }
        "delete" => {
            if state.routes.remove(&key).is_some() {
                CommandOutput::ok("")
            } else {
                CommandOutput::failed("route: writing to routing socket: not in table")
            }
        }
        _ => CommandOutput::failed(format!("route: unsupported verb {verb}")),
    }
}

fn launchd_command(state: &mut FakeState, args: &[String]) -> CommandOutput {
    let Some(command) = args.first().map(String::as_str) else {
        return CommandOutput::failed("launchctl: missing command");
    };
    let label_from = |target: &str| {
        target
            .rsplit('/')
            .next()
            .unwrap_or(target)
            .trim_end_matches(".plist")
            .to_string()
    };
    match command {
        "print" => {
            let label = args
                .get(1)
                .map(|value| label_from(value))
                .unwrap_or_default();
            match state.launchd.get(&label) {
                Some((true, running, pid)) => {
                    let mut output = String::new();
                    output.push_str(if *running {
                        "state = running\n"
                    } else {
                        "state = waiting\n"
                    });
                    if let Some(pid) = pid {
                        output.push_str(&format!("pid = {pid}\n"));
                    }
                    CommandOutput::ok(output)
                }
                _ => CommandOutput::failed("Could not find service"),
            }
        }
        "bootstrap" => {
            let plist = args.last().cloned().unwrap_or_default();
            let label = label_from(&plist);
            state.launchd.insert(label, (true, false, None));
            CommandOutput::ok("")
        }
        "kickstart" => {
            let label = args
                .last()
                .map(|value| label_from(value))
                .unwrap_or_default();
            state.launchd.insert(label, (true, true, Some(900)));
            CommandOutput::ok("")
        }
        "kill" => {
            let label = args
                .last()
                .map(|value| label_from(value))
                .unwrap_or_default();
            if let Some(entry) = state.launchd.get_mut(&label) {
                entry.1 = false;
                entry.2 = None;
            }
            CommandOutput::ok("")
        }
        "bootout" => {
            let label = args
                .last()
                .map(|value| label_from(value))
                .unwrap_or_default();
            state.launchd.insert(label, (false, false, None));
            CommandOutput::ok("")
        }
        _ => CommandOutput::ok(""),
    }
}

fn scutil_output(state: &FakeState) -> String {
    let mut output = String::from("DNS configuration\n\n");
    let mut index = 1;
    for servers in state.dns.values() {
        if servers.is_empty() {
            continue;
        }
        output.push_str(&format!("resolver #{index}\n"));
        for (position, server) in servers.iter().enumerate() {
            output.push_str(&format!("  nameserver[{position}] : {server}\n"));
        }
        output.push('\n');
        index += 1;
    }
    output
}

impl CommandRunner for FakeRunner {
    fn run(&self, program: &str, args: &[String]) -> Result<CommandOutput> {
        let key = if args.is_empty() {
            program.to_string()
        } else {
            format!("{program} {}", args.join(" "))
        };
        let mut state = self.state.lock().unwrap_or_else(|error| error.into_inner());
        state.calls.push((program.to_string(), args.to_vec()));
        if let Some(output) = state.fail_commands.get(&key) {
            return Ok(output.clone());
        }
        match program {
            "id" => match args.first().map(String::as_str) {
                Some("-u") => Ok(CommandOutput::ok(format!("{}\n", state.id_uid))),
                Some("-Gn") => Ok(CommandOutput::ok(format!("{}\n", state.id_groups))),
                _ => Ok(CommandOutput::ok("")),
            },
            "sw_vers" => Ok(CommandOutput::ok(format!("{}\n", state.sw_vers))),
            "systemextensionsctl" => Ok(CommandOutput::ok(state.extensions.clone())),
            "networksetup" => Ok(networksetup(&mut state, args)),
            "ifconfig" => {
                let device = args.first().cloned().unwrap_or_default();
                match state.ifconfig.get(&device) {
                    Some(text) => Ok(CommandOutput::ok(text.clone())),
                    None => Ok(CommandOutput::failed(format!(
                        "ifconfig: interface {device} does not exist"
                    ))),
                }
            }
            "route" => Ok(route_command(&mut state, args)),
            "launchctl" => Ok(launchd_command(&mut state, args)),
            "scutil" => Ok(CommandOutput::ok(scutil_output(&state))),
            "pfctl" => Ok(CommandOutput::ok(if args.iter().any(|arg| arg == "info") {
                if state.pf_enabled {
                    "Status: Enabled\n"
                } else {
                    "Status: Disabled\n"
                }
            } else {
                ""
            })),
            "dscacheutil" | "killall" => Ok(CommandOutput::ok("")),
            _ => Ok(CommandOutput::ok("")),
        }
    }
}

fn temp_dir(tag: &str) -> PathBuf {
    let id = COUNTER.fetch_add(1, Ordering::Relaxed);
    let path = std::env::temp_dir().join(format!("zen-net-{tag}-{}-{id}", std::process::id()));
    let _ = std::fs::remove_dir_all(&path);
    std::fs::create_dir_all(&path).unwrap();
    path
}

fn setup(tag: &str) -> (Arc<Mutex<FakeState>>, MacosNetworking, PathBuf) {
    let root = temp_dir(tag);
    let state = Arc::new(Mutex::new(FakeState::new()));
    let runner: Arc<dyn CommandRunner> = Arc::new(FakeRunner {
        state: state.clone(),
    });
    let firewall = Arc::new(PfctlFirewall::with_paths(
        runner.clone(),
        root.join("anchors"),
        root.join("pf.conf"),
        Some(root.join("pf.state.json")),
    ));
    let service = LaunchdService::with_base(runner.clone(), root.join("daemons"), "system");
    let networking = MacosNetworking::with_parts(
        runner,
        root.join("networking-state.json"),
        firewall,
        service,
    );
    (state, networking, root)
}

#[test]
fn platform_detection_maps_both_apple_architectures() {
    assert_eq!(MacosArch::parse("aarch64"), MacosArch::Arm64);
    assert_eq!(MacosArch::parse("arm64"), MacosArch::Arm64);
    assert_eq!(MacosArch::parse("x86_64"), MacosArch::X86_64);
    assert_eq!(MacosArch::parse("amd64"), MacosArch::X86_64);
    assert_eq!(MacosArch::parse("riscv64"), MacosArch::Other);
    assert_eq!(MacosArch::Arm64.as_str(), "arm64");
    assert_eq!(MacosArch::X86_64.as_str(), "x86_64");
    assert!(MacosArch::Arm64.is_supported());
    assert!(MacosArch::X86_64.is_supported());
    assert!(!MacosArch::Other.is_supported());

    let detection = detect_platform();
    assert_eq!(detection.os, std::env::consts::OS);
    assert_eq!(detection.is_macos, cfg!(target_os = "macos"));
    assert_eq!(detection.arch, MacosArch::parse(std::env::consts::ARCH));
}

#[test]
fn rosetta_process_resolves_to_arm64_hardware() {
    assert_eq!(resolve_macos_arch("x86_64", true, true), MacosArch::Arm64);
    assert_eq!(resolve_macos_arch("x86_64", false, true), MacosArch::Arm64);
    assert_eq!(
        resolve_macos_arch("x86_64", false, false),
        MacosArch::X86_64
    );
    assert_eq!(
        resolve_macos_arch("aarch64", false, false),
        MacosArch::Arm64
    );
    assert_eq!(
        resolve_macos_arch("riscv64", false, false),
        MacosArch::Other
    );
}

#[test]
fn extension_assessment_is_honest_about_entitlements_and_capabilities() {
    let packet = extension::ExtensionSuitability::from_kind(extension::ExtensionKind::PacketTunnel);
    let proxy =
        extension::ExtensionSuitability::from_kind(extension::ExtensionKind::TransparentProxy);
    let dns = extension::ExtensionSuitability::from_kind(extension::ExtensionKind::DnsProxy);
    assert!(packet.packet_level);
    assert!(packet.can_approach_packet_desync);
    assert!(!proxy.can_approach_packet_desync);
    assert!(proxy.flow_level);
    assert_eq!(proxy.minimum_macos, "11.0");
    assert_eq!(proxy.entitlement_value, "app-proxy-provider");
    assert_eq!(
        proxy.system_extension_entitlement_value,
        "app-proxy-provider-systemextension"
    );
    assert_eq!(dns.entitlement_value, "dns-proxy");
    assert_eq!(packet.provider_class, "NEPacketTunnelProvider");
    assert_eq!(proxy.provider_class, "NETransparentProxyProvider");

    assert_eq!(
        extension::recommended_kind(true, false, false),
        Some(extension::ExtensionKind::PacketTunnel)
    );
    assert_eq!(
        extension::recommended_kind(false, true, false),
        Some(extension::ExtensionKind::TransparentProxy)
    );
    assert_eq!(
        extension::recommended_kind(false, false, true),
        Some(extension::ExtensionKind::DnsProxy)
    );
    assert_eq!(extension::recommended_kind(true, true, false), None);
    assert_eq!(extension::recommended_kind(false, false, false), None);

    let requirements = extension::entitlement_requirements();
    assert!(requirements.paid_developer_program_membership);
    assert!(requirements.developer_id_requires_provisioning_profile);
    assert!(requirements.user_approval_required);
    assert!(requirements.hardened_runtime_and_notarization_required);
    assert_eq!(
        requirements.network_extension_entitlement_key,
        "com.apple.developer.networking.networkextension"
    );
    assert_eq!(
        requirements.system_extension_install_entitlement_key,
        "com.apple.developer.system-extension.install"
    );
    for kind in extension::ExtensionKind::ALL {
        assert!(!kind.entitlement_value().is_empty());
        assert!(!kind.system_extension_entitlement_value().is_empty());
        assert!(!kind.notes().is_empty());
    }
}

#[test]
fn extension_probe_parses_systemextensions_and_versions() {
    let output = "1 extension(s)\n\
                  --- com.apple.system_extension.network_extension\n\
                  enabled\tactive\tTEAM123456\torg.zapretzen.app.network-extension (1.0/1)\tZapretZen\t[activated enabled]\n";
    let entries = extension::parse_systemextensionsctl(output);
    assert_eq!(entries.len(), 1);
    assert_eq!(entries[0].team_id, "TEAM123456");
    assert_eq!(entries[0].bundle_id, "org.zapretzen.app.network-extension");
    assert_eq!(entries[0].version, "1.0/1");
    assert!(entries[0].enabled);
    assert!(entries[0].activated);

    assert_eq!(extension::parse_macos_version("15.1.2\n"), Some((15, 1)));
    assert_eq!(extension::parse_macos_version("garbage"), None);
    assert!(extension::supports_system_extensions(Some((10, 15))));
    assert!(!extension::supports_system_extensions(Some((10, 14))));
    assert!(extension::supports_transparent_proxy(Some((11, 0))));
    assert!(!extension::supports_transparent_proxy(Some((10, 15))));

    let (state, networking, root) = setup("ext");
    {
        let mut guard = state.lock().unwrap();
        guard.extensions = output.to_string();
        guard.id_uid = "501".into();
    }
    let status = networking.status();
    assert_eq!(status["network_extension"]["status"]["installed"], true);
    assert_eq!(status["network_extension"]["status"]["activated"], true);
    assert_eq!(status["elevated"], false);
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn network_service_and_route_parsers_cover_macos_outputs() {
    let services = network::parse_service_list(
        "An asterisk (*) denotes that a network service is disabled.\nWi-Fi\n*Thunderbolt Bridge\n",
    );
    assert_eq!(services.len(), 2);
    assert!(services[0].enabled);
    assert_eq!(services[1].name, "Thunderbolt Bridge");
    assert!(!services[1].enabled);

    let order = network::parse_service_order(
        "(1) Wi-Fi\n(Hardware Port: Wi-Fi, Device: en0)\n\n(2) USB LAN\n(Hardware Port: USB LAN, Device: en5)\n",
    );
    assert_eq!(order[0], ("Wi-Fi".to_string(), Some("en0".to_string())));
    assert_eq!(order[1], ("USB LAN".to_string(), Some("en5".to_string())));

    assert!(network::is_ignored_service("WireGuard VPN"));
    assert!(network::is_ignored_service("Tailscale"));
    assert!(!network::is_ignored_service("Wi-Fi"));

    assert!(network::parse_ifconfig_active(
        "en0: flags=8863<UP,BROADCAST,SMART> status: active\n"
    ));
    assert!(!network::parse_ifconfig_active(
        "en0: flags=8863<UP,BROADCAST,SMART> status: inactive\n"
    ));
    assert!(network::parse_ifconfig_active(
        "en0: flags=8863<UP,BROADCAST,SMART> mtu 1500\n"
    ));
    let (ipv4, ipv6) = network::parse_ifconfig_addresses(
        "inet 192.168.1.10 netmask 0xffffff00\ninet6 fe80::1%en0 prefixlen 64\n",
    );
    assert_eq!(ipv4.as_deref(), Some("192.168.1.10"));
    assert_eq!(ipv6.as_deref(), Some("fe80::1"));
    let (ipv4, ipv6) =
        network::parse_getinfo_addresses("IP address: 10.0.0.5\nIPv6 IP address: none\n");
    assert_eq!(ipv4.as_deref(), Some("10.0.0.5"));
    assert_eq!(ipv6, None);

    let route = routing::parse_route_get(
        "route to: 203.0.113.0\ndestination: 203.0.113.0\ngateway: 192.168.1.1\ninterface: en0\n",
    )
    .unwrap();
    assert!(!route.is_default);
    assert_eq!(route.gateway.as_deref(), Some("192.168.1.1"));
    let default = routing::parse_route_get(
        "route to: 1.2.3.4\ndestination: default\ngateway: 192.168.1.1\ninterface: en0\n",
    )
    .unwrap();
    assert!(default.is_default);

    assert!(network::validate_service_name("Wi-Fi").is_ok());
    assert!(network::validate_service_name("--bad").is_err());
    assert!(network::validate_service_name(" ").is_err());
    assert!(network::parse_service_order("garbage").is_empty());
}

#[test]
fn dns_parsers_validation_and_cache_flush() {
    assert_eq!(
        dns::parse_dns_servers("There aren't any DNS Servers set on Wi-Fi.\n").unwrap(),
        Vec::<String>::new()
    );
    assert_eq!(
        dns::parse_dns_servers("1.1.1.1\n2606:4700:4700::1111\n").unwrap(),
        vec!["1.1.1.1".to_string(), "2606:4700:4700::1111".to_string()]
    );
    assert!(dns::parse_dns_servers("** Error: bad service\n").is_err());
    assert!(dns::parse_dns_servers("not-an-ip\n").is_err());

    let valid = dns::validate_servers(
        &["1.1.1.1".to_string()],
        &["2606:4700:4700::1111".to_string()],
    )
    .unwrap();
    assert_eq!(valid.len(), 2);
    assert!(dns::validate_servers(&[], &[]).is_err());
    assert!(dns::validate_servers(&["not-an-ip".to_string()], &[]).is_err());
    assert!(dns::validate_servers(&["2606:4700:4700::1111".to_string()], &[]).is_err());
    assert!(dns::validate_servers(&[], &["1.1.1.1".to_string()]).is_err());

    let resolvers = dns::parse_scutil_dns(
        "resolver #1\n  nameserver[0] : 192.168.1.1\n  nameserver[1] : 2606:4700:4700::1111\nresolver #2\n  domain : local\n",
    );
    assert_eq!(resolvers.len(), 2);
    assert_eq!(resolvers[0].nameservers.len(), 2);
    assert!(resolvers[1].nameservers.is_empty());

    let (state, networking, root) = setup("flush");
    networking.flush_dns_cache().unwrap();
    {
        let guard = state.lock().unwrap();
        assert!(guard.calls_contain("dscacheutil", &["-flushcache"]));
        assert!(guard.calls_contain("killall", &["-HUP", "mDNSResponder"]));
    }
    state
        .lock()
        .unwrap()
        .fail("dscacheutil -flushcache", "permission denied");
    let error = networking.flush_dns_cache().unwrap_err();
    assert!(
        matches!(error, PlatformError::PermissionDenied { .. }),
        "{error}"
    );
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn dns_snapshot_apply_restore_and_reset_lifecycle() {
    let (state, networking, root) = setup("dns-lifecycle");
    let snapshot = networking.snapshot_dns().unwrap();
    assert_eq!(snapshot.backend, "networksetup");
    let names: Vec<&str> = snapshot
        .services
        .iter()
        .map(|service| service.service.as_str())
        .collect();
    assert_eq!(names, vec!["Wi-Fi", "Ethernet"]);
    assert!(snapshot.services[0].manual);
    assert_eq!(snapshot.services[0].ipv4, vec!["192.168.1.1".to_string()]);
    assert!(!snapshot.services[1].manual);
    assert!(!snapshot.resolvers.is_empty());

    let ipv4 = vec!["1.1.1.1".to_string()];
    let ipv6 = vec!["2606:4700:4700::1111".to_string()];
    networking
        .apply_dns_with_snapshot(&snapshot, &ipv4, &ipv6)
        .unwrap();
    {
        let guard = state.lock().unwrap();
        assert_eq!(
            guard.dns.get("Wi-Fi").unwrap(),
            &vec!["1.1.1.1".to_string(), "2606:4700:4700::1111".to_string()]
        );
        assert_eq!(
            guard.dns.get("Ethernet").unwrap(),
            &vec!["1.1.1.1".to_string(), "2606:4700:4700::1111".to_string()]
        );
        // Disabled and VPN services are never touched.
        assert!(!guard.dns.contains_key("Thunderbolt Bridge"));
        assert!(!guard.dns.contains_key("WireGuard"));
        assert!(guard.calls_contain("dscacheutil", &["-flushcache"]));
    }
    assert!(networking.state_file().is_file());

    // A second apply keeps the original pre-change snapshot in the journal.
    networking.apply_dns(&["8.8.8.8".to_string()], &[]).unwrap();
    let journal = state::load(networking.state_file()).unwrap().unwrap();
    let applied = journal.dns.as_ref().unwrap();
    assert_eq!(
        applied.snapshot.services[0].ipv4,
        vec!["192.168.1.1".to_string()]
    );
    assert_eq!(applied.ipv4, vec!["8.8.8.8".to_string()]);

    networking.restore_dns().unwrap();
    {
        let guard = state.lock().unwrap();
        assert_eq!(
            guard.dns.get("Wi-Fi").unwrap(),
            &vec!["192.168.1.1".to_string()]
        );
        assert!(guard.dns.get("Ethernet").unwrap().is_empty());
    }
    assert!(!networking.state_file().exists());

    // Reset returns every managed service to DHCP/Empty.
    networking.reset_dns().unwrap();
    {
        let guard = state.lock().unwrap();
        assert!(guard.dns.get("Wi-Fi").unwrap().is_empty());
        assert!(guard.dns.get("Ethernet").unwrap().is_empty());
    }
    assert!(!networking.state_file().exists());
    // Restore with nothing pending is a no-op.
    networking.restore_dns().unwrap();
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn dns_apply_rejects_invalid_servers_without_touching_network() {
    let (state, networking, root) = setup("dns-invalid");
    let error = networking
        .apply_dns(&["999.1.1.1".to_string()], &[])
        .unwrap_err();
    assert!(error.to_string().contains("invalid DNS server"));
    let guard = state.lock().unwrap();
    assert_eq!(
        guard.dns.get("Wi-Fi").unwrap(),
        &vec!["192.168.1.1".to_string()]
    );
    assert!(guard.calls_contain("networksetup", &["-getdnsservers", "Wi-Fi"]));
    assert!(
        !guard
            .calls
            .iter()
            .any(|(program, args)| program == "networksetup"
                && args.first().map(String::as_str) == Some("-setdnsservers"))
    );
    drop(guard);
    assert!(!networking.state_file().exists());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn dns_verification_failure_rolls_back_and_clears_journal() {
    let (state, networking, root) = setup("dns-verify");
    state.lock().unwrap().dns_reject_set = true;
    let error = networking
        .apply_dns(&["1.1.1.1".to_string()], &[])
        .unwrap_err();
    assert!(error.to_string().contains("verification failed"), "{error}");
    assert!(!networking.state_file().exists());
    {
        let guard = state.lock().unwrap();
        assert_eq!(
            guard.dns.get("Wi-Fi").unwrap(),
            &vec!["192.168.1.1".to_string()]
        );
        assert!(guard.dns.get("Ethernet").unwrap().is_empty());
    }
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn dns_apply_failure_midway_rolls_back_changed_services() {
    let (state, networking, root) = setup("dns-midway");
    state.lock().unwrap().fail(
        "networksetup -setdnsservers Ethernet 1.1.1.1",
        "** Error: The parameters were not valid.",
    );
    let error = networking
        .apply_dns(&["1.1.1.1".to_string()], &[])
        .unwrap_err();
    assert!(error.to_string().contains("Ethernet"), "{error}");
    assert!(!networking.state_file().exists());
    {
        let guard = state.lock().unwrap();
        assert_eq!(
            guard.dns.get("Wi-Fi").unwrap(),
            &vec!["192.168.1.1".to_string()]
        );
        assert!(guard.dns.get("Ethernet").unwrap().is_empty());
    }
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn dns_permission_failure_is_classified_and_does_not_leave_state() {
    let (state, networking, root) = setup("dns-perm");
    state.lock().unwrap().fail(
        "networksetup -setdnsservers Wi-Fi 1.1.1.1",
        "** Error: You must be root to change DNS settings.",
    );
    let error = networking
        .apply_dns(&["1.1.1.1".to_string()], &[])
        .unwrap_err();
    assert!(
        matches!(error, PlatformError::PermissionDenied { .. }),
        "{error}"
    );
    assert!(error.to_string().contains("permission denied"));
    assert!(!networking.state_file().exists());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn dns_restore_failure_keeps_the_journal_for_retry() {
    let (state, networking, root) = setup("dns-restore-fail");
    let snapshot = networking.snapshot_dns().unwrap();
    networking
        .apply_dns_with_snapshot(&snapshot, &["1.1.1.1".to_string()], &[])
        .unwrap();
    state.lock().unwrap().fail(
        "networksetup -setdnsservers Wi-Fi 192.168.1.1",
        "** Error: You must be root to change DNS settings.",
    );
    let error = networking.restore_dns().unwrap_err();
    assert!(error.to_string().contains("Wi-Fi"), "{error}");
    assert!(networking.state_file().is_file());
    let journal = state::load(networking.state_file()).unwrap().unwrap();
    assert!(journal.dns.is_some());

    state
        .lock()
        .unwrap()
        .fail_commands
        .remove("networksetup -setdnsservers Wi-Fi 192.168.1.1");
    networking.restore_dns().unwrap();
    assert!(!networking.state_file().exists());
    assert_eq!(
        state.lock().unwrap().dns.get("Wi-Fi").unwrap(),
        &vec!["192.168.1.1".to_string()]
    );
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn dns_restore_snapshot_without_journal_restores_directly() {
    let (state, networking, root) = setup("dns-direct");
    let snapshot = networking.snapshot_dns().unwrap();
    {
        let mut guard = state.lock().unwrap();
        guard.dns.insert("Wi-Fi".into(), vec!["8.8.8.8".into()]);
        guard.dns.insert("Ethernet".into(), vec!["8.8.4.4".into()]);
    }
    networking.restore_dns_snapshot(&snapshot).unwrap();
    {
        let guard = state.lock().unwrap();
        assert_eq!(
            guard.dns.get("Wi-Fi").unwrap(),
            &vec!["192.168.1.1".to_string()]
        );
        assert!(guard.dns.get("Ethernet").unwrap().is_empty());
    }
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn dns_snapshot_reports_missing_services_and_errors() {
    let (state, networking, root) = setup("dns-error");
    state.lock().unwrap().fail(
        "networksetup -listallnetworkservices",
        "** Error: You must be root to list network services.",
    );
    let error = networking.snapshot_dns().unwrap_err();
    assert!(
        matches!(error, PlatformError::PermissionDenied { .. }),
        "{error}"
    );
    let _ = std::fs::remove_dir_all(root);

    let (state, networking, root) = setup("dns-empty");
    state.lock().unwrap().services.clear();
    let error = networking.snapshot_dns().unwrap_err();
    assert!(
        error.to_string().contains("no enabled network services"),
        "{error}"
    );
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn routing_validation_rejects_dangerous_or_malformed_routes() {
    let base = RouteSpec {
        destination: "203.0.113.0/24".into(),
        gateway: Some("192.168.1.1".into()),
        interface: None,
        family: RouteFamily::Inet,
    };
    routing::validate_route_spec(&base).unwrap();

    for destination in ["default", "0.0.0.0/0", "::/0", "0.0.0.0", "::"] {
        let bad = RouteSpec {
            destination: destination.into(),
            ..base.clone()
        };
        assert!(
            routing::validate_route_spec(&bad).is_err(),
            "destination {destination} must be rejected"
        );
    }
    let bad_prefix = RouteSpec {
        destination: "203.0.113.0/33".into(),
        ..base.clone()
    };
    assert!(routing::validate_route_spec(&bad_prefix).is_err());
    let family_mismatch = RouteSpec {
        destination: "2001:db8::/32".into(),
        ..base.clone()
    };
    assert!(routing::validate_route_spec(&family_mismatch).is_err());
    let no_next_hop = RouteSpec {
        gateway: None,
        interface: None,
        ..base.clone()
    };
    assert!(routing::validate_route_spec(&no_next_hop).is_err());
    let both = RouteSpec {
        interface: Some("en0".into()),
        ..base.clone()
    };
    assert!(routing::validate_route_spec(&both).is_err());
    let bad_interface = RouteSpec {
        gateway: None,
        interface: Some("en 0; rm".into()),
        ..base.clone()
    };
    assert!(routing::validate_route_spec(&bad_interface).is_err());
    let ipv6_gateway_on_v4 = RouteSpec {
        gateway: Some("2001:db8::1".into()),
        ..base
    };
    assert!(routing::validate_route_spec(&ipv6_gateway_on_v4).is_err());
}

#[test]
fn routing_lifecycle_add_verify_restore_and_idempotent_cleanup() {
    let (state, networking, root) = setup("route-life");
    let route = RouteSpec {
        destination: "203.0.113.0/24".into(),
        gateway: Some("192.168.1.1".into()),
        interface: None,
        family: RouteFamily::Inet,
    };
    networking
        .apply_routes(std::slice::from_ref(&route))
        .unwrap();
    {
        let guard = state.lock().unwrap();
        assert!(guard.routes.contains_key("inet:203.0.113.0/24"));
        assert!(guard.calls_contain(
            "route",
            &["-n", "add", "-net", "203.0.113.0/24", "192.168.1.1"]
        ));
    }
    let journal = state::load(networking.state_file()).unwrap().unwrap();
    assert_eq!(journal.routes, vec![route.clone()]);

    // Applying the same route again is idempotent.
    networking
        .apply_routes(std::slice::from_ref(&route))
        .unwrap();
    assert_eq!(
        state::load(networking.state_file())
            .unwrap()
            .unwrap()
            .routes
            .len(),
        1
    );

    networking.restore_routes().unwrap();
    assert!(state.lock().unwrap().routes.is_empty());
    assert!(!networking.state_file().exists());

    // Restoring again (route already absent) is idempotent.
    networking.restore_routes().unwrap();
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn routing_applies_ipv6_and_interface_routes() {
    let (state, networking, root) = setup("route-v6");
    let route = RouteSpec {
        destination: "fd00::/64".into(),
        gateway: None,
        interface: Some("utun5".into()),
        family: RouteFamily::Inet6,
    };
    networking
        .apply_routes(std::slice::from_ref(&route))
        .unwrap();
    {
        let guard = state.lock().unwrap();
        assert!(guard.routes.contains_key("inet6:fd00::/64"));
        assert!(guard.calls_contain(
            "route",
            &[
                "-n",
                "add",
                "-inet6",
                "-net",
                "fd00::/64",
                "-interface",
                "utun5"
            ]
        ));
    }
    networking.restore_routes().unwrap();
    assert!(state.lock().unwrap().routes.is_empty());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn routing_refuses_to_overwrite_existing_routes() {
    let (state, networking, root) = setup("route-conflict");
    state.lock().unwrap().routes.insert(
        "inet:203.0.113.0/24".into(),
        FakeRoute {
            gateway: Some("192.168.1.254".into()),
            interface: None,
        },
    );
    let route = RouteSpec {
        destination: "203.0.113.0/24".into(),
        gateway: Some("192.168.1.1".into()),
        interface: None,
        family: RouteFamily::Inet,
    };
    let error = networking.apply_routes(&[route]).unwrap_err();
    assert!(
        error.to_string().contains("refusing to overwrite"),
        "{error}"
    );
    assert!(!networking.state_file().exists());
    assert_eq!(
        state.lock().unwrap().routes["inet:203.0.113.0/24"]
            .gateway
            .as_deref(),
        Some("192.168.1.254")
    );
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn routing_rejects_duplicate_destinations_in_one_request() {
    let (_state, networking, root) = setup("route-duplicate");
    let route = RouteSpec {
        destination: "203.0.113.0/24".into(),
        gateway: Some("192.168.1.1".into()),
        interface: None,
        family: RouteFamily::Inet,
    };
    let error = networking
        .apply_routes(&[route.clone(), route])
        .unwrap_err();
    assert!(error.to_string().contains("duplicate route"), "{error}");
    assert!(!networking.state_file().exists());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn routing_failure_midway_rolls_back_added_routes() {
    let (state, networking, root) = setup("route-rollback");
    state.lock().unwrap().fail(
        "route -n add -net 198.51.100.2/32 192.168.1.1",
        "route: writing to routing socket: Network is unreachable",
    );
    let routes = vec![
        RouteSpec {
            destination: "198.51.100.1/32".into(),
            gateway: Some("192.168.1.1".into()),
            interface: None,
            family: RouteFamily::Inet,
        },
        RouteSpec {
            destination: "198.51.100.2/32".into(),
            gateway: Some("192.168.1.1".into()),
            interface: None,
            family: RouteFamily::Inet,
        },
    ];
    let error = networking.apply_routes(&routes).unwrap_err();
    assert!(error.to_string().contains("unreachable"), "{error}");
    assert!(!networking.state_file().exists());
    // First route was added then rolled back.
    assert!(state.lock().unwrap().routes.is_empty());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn routing_verification_failure_rolls_back() {
    let (state, networking, root) = setup("route-verify");
    state.lock().unwrap().route_ignore_add = true;
    let route = RouteSpec {
        destination: "203.0.113.0/24".into(),
        gateway: Some("192.168.1.1".into()),
        interface: None,
        family: RouteFamily::Inet,
    };
    let error = networking.apply_routes(&[route]).unwrap_err();
    assert!(error.to_string().contains("verification failed"), "{error}");
    assert!(!networking.state_file().exists());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn routing_permission_failure_is_classified() {
    let (state, networking, root) = setup("route-perm");
    state.lock().unwrap().fail(
        "route -n add -net 203.0.113.0/24 192.168.1.1",
        "route: writing to routing socket: Operation not permitted",
    );
    let route = RouteSpec {
        destination: "203.0.113.0/24".into(),
        gateway: Some("192.168.1.1".into()),
        interface: None,
        family: RouteFamily::Inet,
    };
    let error = networking.apply_routes(&[route]).unwrap_err();
    assert!(
        matches!(error, PlatformError::PermissionDenied { .. }),
        "{error}"
    );
    assert!(!networking.state_file().exists());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn routing_cleanup_failure_keeps_journal_for_retry() {
    let (state, networking, root) = setup("route-cleanup-fail");
    let route = RouteSpec {
        destination: "203.0.113.0/24".into(),
        gateway: Some("192.168.1.1".into()),
        interface: None,
        family: RouteFamily::Inet,
    };
    networking
        .apply_routes(std::slice::from_ref(&route))
        .unwrap();
    state.lock().unwrap().fail(
        "route -n delete -net 203.0.113.0/24 192.168.1.1",
        "route: writing to routing socket: Operation not permitted",
    );
    let error = networking.restore_routes().unwrap_err();
    assert!(
        matches!(error, PlatformError::PermissionDenied { .. }),
        "{error}"
    );
    assert!(networking.state_file().is_file());
    state
        .lock()
        .unwrap()
        .fail_commands
        .remove("route -n delete -net 203.0.113.0/24 192.168.1.1");
    networking.restore_routes().unwrap();
    assert!(!networking.state_file().exists());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn component_health_start_and_stop_use_launchd_and_verify_state() {
    let state = Arc::new(Mutex::new(FakeState::new()));
    let root = temp_dir("components");
    let runner: Arc<dyn CommandRunner> = Arc::new(FakeRunner {
        state: state.clone(),
    });
    let daemons = root.join("daemons");
    std::fs::create_dir_all(&daemons).unwrap();
    std::fs::write(
        daemons.join("org.zapretzen.networkd.plist"),
        "<plist><dict><key>Label</key><string>org.zapretzen.networkd</string></dict></plist>\n",
    )
    .unwrap();
    let service = LaunchdService::with_base(runner.clone(), &daemons, "system");
    let firewall = Arc::new(PfctlFirewall::with_paths(
        runner.clone(),
        root.join("anchors"),
        root.join("pf.conf"),
        Some(root.join("pf.state.json")),
    ));
    let networking = MacosNetworking::with_parts(
        runner,
        root.join("networking-state.json"),
        firewall,
        service,
    );

    let health = networking
        .component_health("org.zapretzen.networkd")
        .unwrap();
    assert!(!health.loaded);
    assert!(!health.running);

    let health = networking
        .start_component("org.zapretzen.networkd")
        .unwrap();
    assert!(health.loaded);
    assert!(health.running);
    assert_eq!(health.pid, Some(900));

    let health = networking.stop_component("org.zapretzen.networkd").unwrap();
    assert!(!health.running);

    let missing = networking
        .start_component("org.zapretzen.missing")
        .unwrap_err();
    assert!(matches!(missing, PlatformError::NotFound(_)), "{missing}");
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn state_journal_roundtrip_corruption_and_version_checks() {
    let root = temp_dir("journal");
    let path = state::state_file_for_home(&root);
    assert_eq!(
        path,
        root.join("Library")
            .join("Application Support")
            .join("Zapret-Zen")
            .join("networking-state.json")
    );
    assert!(state::load(&path).unwrap().is_none());

    let journal = NetworkJournal {
        routes: vec![RouteSpec {
            destination: "203.0.113.0/24".into(),
            gateway: Some("192.168.1.1".into()),
            interface: None,
            family: RouteFamily::Inet,
        }],
        ..Default::default()
    };
    state::save(&path, &journal).unwrap();
    let loaded = state::load(&path).unwrap().unwrap();
    assert_eq!(loaded.version, state::JOURNAL_VERSION);
    assert_eq!(loaded.routes, journal.routes);
    state::clear(&path).unwrap();
    assert!(!path.exists());
    state::clear(&path).unwrap();

    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(&path, "{not-json").unwrap();
    let error = state::load(&path).unwrap_err();
    assert!(
        error.to_string().contains("corrupt macOS networking state"),
        "{error}"
    );

    std::fs::write(&path, r#"{"version":99,"dns":null,"routes":[]}"#).unwrap();
    let error = state::load(&path).unwrap_err();
    assert!(
        error
            .to_string()
            .contains("unsupported macOS networking state version"),
        "{error}"
    );
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn restore_pending_restores_dns_and_routes_and_allows_retry_after_partial_failure() {
    let (state, networking, root) = setup("pending");
    let snapshot = networking.snapshot_dns().unwrap();
    networking
        .apply_dns_with_snapshot(&snapshot, &["1.1.1.1".to_string()], &[])
        .unwrap();
    let route = RouteSpec {
        destination: "203.0.113.0/24".into(),
        gateway: Some("192.168.1.1".into()),
        interface: None,
        family: RouteFamily::Inet,
    };
    networking
        .apply_routes(std::slice::from_ref(&route))
        .unwrap();
    assert!(networking.state_file().is_file());

    // Simulate a fresh process using the persisted journal.
    let restarted = MacosNetworking::with_parts(
        {
            let runner_state = state.clone();
            Arc::new(FakeRunner {
                state: runner_state,
            })
        },
        root.join("networking-state.json"),
        Arc::new(PfctlFirewall::with_paths(
            {
                let runner_state = state.clone();
                Arc::new(FakeRunner {
                    state: runner_state.clone(),
                }) as Arc<dyn CommandRunner>
            },
            root.join("anchors"),
            root.join("pf.conf"),
            Some(root.join("pf.state.json")),
        )),
        LaunchdService::with_base(
            {
                let runner_state = state.clone();
                Arc::new(FakeRunner {
                    state: runner_state,
                }) as Arc<dyn CommandRunner>
            },
            root.join("daemons"),
            "system",
        ),
    );

    state.lock().unwrap().fail(
        "route -n delete -net 203.0.113.0/24 192.168.1.1",
        "route: writing to routing socket: Operation not permitted",
    );
    let error = restarted.restore_pending().unwrap_err();
    assert!(error.to_string().contains("routes"), "{error}");
    let journal = state::load(restarted.state_file()).unwrap().unwrap();
    assert!(journal.dns.is_none());
    assert_eq!(journal.routes.len(), 1);
    // DNS restoration still ran even though route cleanup failed.
    assert_eq!(
        state.lock().unwrap().dns.get("Wi-Fi").unwrap(),
        &vec!["192.168.1.1".to_string()]
    );
    state
        .lock()
        .unwrap()
        .fail_commands
        .remove("route -n delete -net 203.0.113.0/24 192.168.1.1");
    assert!(restarted.restore_pending().unwrap());
    assert!(!restarted.state_file().exists());
    assert!(state.lock().unwrap().routes.is_empty());
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn status_reports_extension_errors_and_pending_restore_without_failing() {
    let (state, networking, root) = setup("status");
    state
        .lock()
        .unwrap()
        .fail("systemextensionsctl list", "not permitted");
    state
        .lock()
        .unwrap()
        .fail("networksetup -listallnetworkservices", "permission denied");
    let status = networking.status();
    assert_eq!(status["supported"], true);
    assert_eq!(status["capabilities"]["packet_capture"], "utun");
    assert!(status["network_extension"]["status"]["query_error"].is_string());
    assert!(status["errors"].as_array().unwrap().iter().any(|item| {
        item.as_str()
            .is_some_and(|text| text.contains("network services"))
    }));
    assert_eq!(status["pending_restore"], false);

    let snapshot = networking.snapshot_dns().unwrap_or_default();
    let _ = snapshot;
    // Restore a manually written journal to make pending_restore truthful.
    let journal = NetworkJournal {
        dns: Some(state::AppliedDns {
            snapshot: dns::DnsSnapshot {
                backend: dns::BACKEND.to_string(),
                services: vec![dns::DnsServiceState {
                    service: "Wi-Fi".into(),
                    device: Some("en0".into()),
                    ipv4: vec!["192.168.1.1".into()],
                    ipv6: Vec::new(),
                    manual: true,
                }],
                resolvers: Vec::new(),
            },
            ipv4: vec!["1.1.1.1".into()],
            ipv6: Vec::new(),
        }),
        ..Default::default()
    };
    state::save(networking.state_file(), &journal).unwrap();
    let status = networking.status();
    assert_eq!(status["pending_restore"], true);
    let _ = std::fs::remove_dir_all(root);
}

#[test]
fn capabilities_report_utun_capture_without_transparent_proxy() {
    let (_state, networking, root) = setup("caps");
    let capabilities = networking.capabilities_json();
    assert_eq!(capabilities["host_dns"], true);
    assert_eq!(capabilities["host_routing"], true);
    assert_eq!(capabilities["host_firewall"], "pf");
    assert_eq!(capabilities["packet_capture"], "utun");
    assert_eq!(capabilities["capture_engine"], "utunws2");
    assert_eq!(
        capabilities["transparent_proxy"],
        "network-extension-required"
    );
    assert_eq!(capabilities["network_extension_extension_built"], false);
    let _ = std::fs::remove_dir_all(root);
}
