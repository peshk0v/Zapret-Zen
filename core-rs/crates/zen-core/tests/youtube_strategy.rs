//! End-to-end check: the patched Default-family strategy files actually parse
//! and translate into a Linux `nfqws2` launch that carries every ported fix
//! (nz_first2, quic_upgrade, ctrack timeouts, voice fallback). Guards the files
//! shipped under `strategies/` against regressions.

use std::collections::HashMap;
use std::path::PathBuf;

use zen_core::command::{CapturePlan, CommandPlan};
use zen_core::dialect::{self, Dialect, DialectOptions};
use zen_core::strategy;

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .expect("repo root")
}

fn parse_and_translate(relative: &str) -> CommandPlan {
    let root = repo_root();
    let path = root.join(relative);
    let text = std::fs::read_to_string(&path)
        .unwrap_or_else(|error| panic!("cannot read {}: {error}", path.display()));

    let mut variables = HashMap::new();
    let bin = root.join("strategies/netzapret/bin/");
    let lists = root.join("strategies/netzapret/lists/");
    let lua = root.join("strategies/netzapret/lua/");
    variables.insert("%BIN%".into(), format!("{}/", bin.display()));
    variables.insert("%LISTS%".into(), format!("{}/", lists.display()));
    variables.insert("%LUA%".into(), format!("{}/", lua.display()));
    let parsed = strategy::parse_strategy_text(&text, &variables)
        .unwrap_or_else(|| panic!("no engine line in {}", path.display()));

    let plan = CommandPlan {
        executable: PathBuf::from("winws2.exe"),
        capture: CapturePlan::from_argv(&parsed.argv),
        argv: parsed.argv,
        warnings: Vec::new(),
    };
    dialect::translate(
        plan,
        Dialect::Linux,
        &DialectOptions {
            qnum: Some(200),
            nfqws2_path: None,
            base_dir: Some(root.join("strategies/netzapret")),
            check_paths: true,
        },
    )
}

#[test]
fn default_v2_carries_every_ported_youtube_fix() {
    let plan = parse_and_translate("strategies/netzapret/Default v2 (game filter).bat");

    let has = |needle: &str| plan.argv.iter().any(|arg| arg.contains(needle));
    assert!(
        has("nz-video.lua"),
        "nz-video.lua must be loaded: {:?}",
        plan.argv
    );
    assert!(
        has("nz-quic-upgrade.lua"),
        "nz-quic-upgrade.lua must be loaded"
    );
    assert!(
        has("--ctrack-timeouts=60:43200:60:300"),
        "conntrack timeouts must be present"
    );
    assert!(
        has("nz_first2:reset:far=35"),
        "YT FIX must be on the profiles"
    );
    assert!(
        has("quic_upgrade"),
        "QUIC upgrade must follow the QUIC fake"
    );
    assert!(
        has("74.125.0.0/16,173.194.0.0/16"),
        "Google video-node range missing"
    );
    assert!(
        has("209.85.128.0/17,172.217.0.0/16"),
        "backup Google range missing"
    );
    assert!(
        has("--lua-desync=fake:blob=quic_google:"),
        "QUIC fake must use the real Google blob"
    );

    assert!(
        !plan.argv.iter().any(|arg| arg.starts_with("--wf-")),
        "Linux launch must drop Windows capture args"
    );
    assert!(plan.argv.first().is_some_and(|arg| arg == "--qnum=200"));

    // The Discord voice fallback references its dedicated narrow subnet list.
    assert!(
        has("nz-discord-voice-net.txt"),
        "voice fallback list must be referenced"
    );

    // Safe exclusions are negative filters, so Roblox downloads and the user's
    // exclude lists are not desynced even when a list is empty (an empty
    // positive --hostlist/--ipset would match every packet).
    assert!(
        plan.argv.iter().any(
            |arg| arg.starts_with("--hostlist-exclude=") && arg.contains("nz-safe-exclude.txt")
        ),
        "built-in safe exclusions list must be a hostlist-exclude filter"
    );
    assert!(
        plan.argv
            .iter()
            .any(|arg| arg.starts_with("--hostlist-exclude=")
                && arg.contains("list-exclude-user.txt")),
        "user hostlist exclude must be a hostlist-exclude filter"
    );
    assert!(
        plan.argv.iter().any(
            |arg| arg.starts_with("--ipset-exclude=") && arg.contains("ipset-exclude-user.txt")
        ),
        "user ipset exclude must be an ipset-exclude filter"
    );
    assert!(
        !plan
            .argv
            .iter()
            .any(|arg| arg.starts_with("--name=") && arg.contains("Защита:")),
        "early pass protection profiles must not exist"
    );
    assert!(
        !plan
            .argv
            .iter()
            .any(|arg| arg.starts_with("--hostlist=") && arg.contains("list-exclude-user.txt"))
            && !plan
                .argv
                .iter()
                .any(|arg| arg.starts_with("--ipset=") && arg.contains("ipset-exclude-user.txt")),
        "empty user exclude lists must not be positive filters"
    );
    assert!(
        plan.argv
            .iter()
            .any(|arg| arg == "--payload=stun,discord_ip_discovery"),
        "Discord voice fallback must not fake arbitrary media payloads"
    );
    // The global options must stay attached to the first profile: a `--new`
    // before it creates an unnamed empty-filter profile that makes nfqws2
    // ignore every profile after it.
    let first_name = plan
        .argv
        .iter()
        .position(|arg| arg.starts_with("--name="))
        .expect("a named profile must exist");
    let first_new = plan
        .argv
        .iter()
        .position(|arg| arg == "--new")
        .unwrap_or(plan.argv.len());
    assert!(
        first_name < first_new,
        "global options were separated from the first profile"
    );
    let section = |name: &str| -> Vec<String> {
        let start = plan
            .argv
            .iter()
            .position(|arg| arg.starts_with("--name=") && arg.contains(name))
            .unwrap_or_else(|| panic!("profile not found: {name}"));
        let end = plan.argv[start + 1..]
            .iter()
            .position(|arg| arg == "--new")
            .map(|offset| start + 1 + offset)
            .unwrap_or(plan.argv.len());
        plan.argv[start..end].to_vec()
    };
    for name in [
        "Discord UDP (обычно не нужно)",
        "Cloudflare UDP",
        "Amazon UDP",
    ] {
        let profile = section(name);
        assert!(
            profile.iter().any(|arg| arg == "--filter-udp=443"),
            "{name} must be limited to QUIC"
        );
        assert!(
            !profile.iter().any(|arg| arg == "--filter-udp=443-65535"),
            "{name} must not touch every UDP port"
        );
    }
}

#[test]
fn linux_translation_adds_ctrack_timeouts_and_keeps_ignored_engines_clean() {
    // The optimizer adds the timeouts for the (default) enabled conntrack path
    // even when the preset posts no --ctrack-disable switch, precisely the
    // "Default + YouTube no QUIC" preset shape.
    let plain = parse_and_translate("strategies/netzapret/Default v1 (game filter).bat");
    assert!(
        plain
            .argv
            .contains(&"--ctrack-timeouts=60:43200:60:300".to_string())
    );
    assert!(plain.argv.iter().any(|arg| arg.contains("nz_first2:reset")));
}
