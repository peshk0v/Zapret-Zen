//! Native module `zapret_zen_core`.
//!
//! Scope of the first increment: pure, deterministic functions that the UI and
//! the Python backend worker can call today, with byte-identical behaviour to
//! their Python counterparts. Long-running work (component supervision) stays in
//! the `zapret-zen-core` sidecar, not in the UI process.

use std::collections::HashMap;

use pyo3::prelude::*;

use zen_core::lists;
use zen_core::ports;
use zen_core::strategy;
use zen_supervisor::action_error_source;

/// Version of the native core.
#[pyfunction]
fn core_version() -> &'static str {
    zen_core::CORE_VERSION
}

/// `winws2.exe` arguments parsed out of a general `.bat` file, or `None`.
#[pyfunction]
fn parse_strategy(text: &str, variables: HashMap<String, String>) -> Option<Vec<String>> {
    strategy::parse_strategy_text(text, &variables).map(|command| command.argv)
}

/// Merge two list files with the conflict table applied.
#[pyfunction]
#[pyo3(signature = (filename, existing, incoming, opposite = Vec::new()))]
fn merge_lists(
    filename: &str,
    existing: Vec<String>,
    incoming: Vec<String>,
    opposite: Vec<String>,
) -> Vec<String> {
    lists::merge_with_conflict_resolution(filename, &existing, &incoming, &opposite)
}

/// `--wf-udp-out=` style ranges minus the excluded ports.
#[pyfunction]
fn subtract_port_ranges(value: &str, excluded: &str) -> String {
    let ranges = ports::parse_port_ranges(value);
    let excluded = ports::parse_port_ranges(excluded);
    ports::format_port_ranges(&ports::subtract_port_ranges(&ranges, &excluded))
}

/// Rewrite every UDP filter argument in a command line.
#[pyfunction]
fn exclude_udp_ports(args: Vec<String>, excluded: &str) -> Vec<String> {
    ports::exclude_udp_ports(&args, &ports::parse_port_ranges(excluded))
}

#[pyfunction]
fn normalize_domain(value: &str) -> String {
    lists::normalize_domain(value)
}

#[pyfunction]
fn normalize_ip(value: &str) -> String {
    lists::normalize_ip(value)
}

/// Keys the Rust settings model understands.
#[pyfunction]
fn known_settings_keys() -> Vec<String> {
    zen_core::settings::AppSettings::known_keys()
}

/// Default settings serialized as JSON (the Python side owns presentation).
#[pyfunction]
fn default_settings_json() -> String {
    serde_json::to_string(&zen_core::settings::AppSettings::default()).unwrap_or_default()
}

/// Replace the managed block in a `hosts` file.
#[pyfunction]
fn apply_hosts_block(content: &str, entries: Vec<String>) -> String {
    zen_core::hosts::apply_managed_block(content, &entries)
}

/// Which subsystem an action error belongs to (`backend_worker._action_error_source`).
#[pyfunction]
fn action_source(action: &str) -> &'static str {
    action_error_source(action)
}

#[pymodule]
fn zapret_zen_core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("__version__", zen_core::CORE_VERSION)?;
    module.add("PROTOCOL_VERSION", zen_supervisor::PROTOCOL_VERSION)?;
    module.add_function(wrap_pyfunction!(core_version, module)?)?;
    module.add_function(wrap_pyfunction!(parse_strategy, module)?)?;
    module.add_function(wrap_pyfunction!(merge_lists, module)?)?;
    module.add_function(wrap_pyfunction!(subtract_port_ranges, module)?)?;
    module.add_function(wrap_pyfunction!(exclude_udp_ports, module)?)?;
    module.add_function(wrap_pyfunction!(normalize_domain, module)?)?;
    module.add_function(wrap_pyfunction!(normalize_ip, module)?)?;
    module.add_function(wrap_pyfunction!(known_settings_keys, module)?)?;
    module.add_function(wrap_pyfunction!(default_settings_json, module)?)?;
    module.add_function(wrap_pyfunction!(apply_hosts_block, module)?)?;
    module.add_function(wrap_pyfunction!(action_source, module)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wrappers_expose_core_behaviour() {
        assert_eq!(core_version(), zen_core::CORE_VERSION);
        assert_eq!(
            normalize_domain("HTTPS://WWW.Example.COM/x"),
            "example.com".to_string()
        );
        let merged = merge_lists(
            "list-general.txt",
            vec!["a".into()],
            vec!["b".into(), "a".into()],
            Vec::new(),
        );
        assert_eq!(merged, vec!["a".to_string(), "b".to_string()]);
        assert_eq!(
            subtract_port_ranges("100-200", "150-160"),
            "100-149,161-200"
        );
        assert_eq!(action_source("start_component"), "backend");
    }

    #[test]
    fn strategy_wrapper_returns_argv() {
        let mut variables = HashMap::new();
        variables.insert("%BIN%".to_string(), "C:\\bin\\".to_string());
        let argv = parse_strategy(
            "\"%BIN%winws2.exe\" --filter-tcp=443 --dpi-desync=split2\n",
            variables,
        )
        .expect("argv");
        assert_eq!(argv, vec!["--filter-tcp=443", "--dpi-desync=split2"]);
    }
}
