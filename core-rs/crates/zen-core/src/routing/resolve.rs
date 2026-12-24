//! Deterministic routing resolution and conflict handling.
//!
//! The resolver expands typed routes (domain lists, service targets), validates
//! them, and removes overlapping domains from lower-priority routes. The winner
//! order is deterministic and independent of array order when priorities are
//! equal: `pinned` → lower `priority` → higher domain specificity → source
//! (`user`/`migration` before `smart`) → route id → original index.

use std::collections::{HashMap, HashSet};
use std::net::IpAddr;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::routing::catalog::ServiceCatalog;
use crate::routing::model::{
    GlobalRoute, ROUTING_SCHEMA_VERSION, Route, RouteSource, RouteStrategy, RouteTarget,
    RoutingCapabilities, RoutingConfig, ServiceRoutingMode, ServiceRuleOverride,
};
use crate::routing::{
    RoutingIssue, normalize_hosts, profile_matches_sections, strategy_profiles, valid_host,
};

/// Errors and warnings collected while resolving a configuration.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ValidationReport {
    #[serde(default)]
    pub errors: Vec<RoutingIssue>,
    #[serde(default)]
    pub warnings: Vec<RoutingIssue>,
}

impl ValidationReport {
    pub fn is_ok(&self) -> bool {
        self.errors.is_empty()
    }
}

/// Effective route after validation and conflict removal.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResolvedRoute {
    pub route_id: String,
    pub strategy: RouteStrategy,
    pub domains: Vec<String>,
    pub ips: Vec<String>,
    pub priority: i32,
    pub pinned: bool,
    pub source: RouteSource,
}

/// Effective configuration: global route plus non-overlapping individual
/// routes, all under the global route fallback.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ResolvedRouting {
    pub schema_version: u32,
    pub revision: u64,
    pub global: GlobalRoute,
    pub routes: Vec<ResolvedRoute>,
    pub report: ValidationReport,
    pub capabilities: RoutingCapabilities,
}

#[derive(Debug, Clone)]
struct Candidate {
    index: usize,
    id: String,
    strategy: RouteStrategy,
    domains: Vec<String>,
    ips: Vec<String>,
    priority: i32,
    pinned: bool,
    source: RouteSource,
    sections: Vec<String>,
}

#[derive(Debug, Clone)]
struct DomainClaim {
    index: usize,
    route_id: String,
    host: String,
    priority: i32,
    pinned: bool,
    source: RouteSource,
    specificity: u32,
    sections: Vec<String>,
}

fn normalize_domains(values: &[String]) -> (Vec<String>, Vec<String>) {
    let raw = Value::Array(values.iter().cloned().map(Value::String).collect());
    let normalized = normalize_hosts(&raw);
    let mut valid = Vec::new();
    let mut invalid = Vec::new();
    for host in normalized {
        if valid_host(&host) {
            if !valid.contains(&host) {
                valid.push(host);
            }
        } else {
            invalid.push(host);
        }
    }
    (valid, invalid)
}

fn valid_ip_or_cidr(value: &str) -> bool {
    let candidate = value.trim();
    if candidate.is_empty() {
        return false;
    }
    let (address, prefix) = match candidate.split_once('/') {
        Some((address, prefix)) => (address, Some(prefix)),
        None => (candidate, None),
    };
    let Ok(addr) = address.parse::<IpAddr>() else {
        return false;
    };
    match prefix {
        None => true,
        Some(prefix) => {
            let Ok(prefix) = prefix.parse::<u8>() else {
                return false;
            };
            match addr {
                IpAddr::V4(_) => prefix <= 32,
                IpAddr::V6(_) => prefix <= 128,
            }
        }
    }
}

fn normalize_ips(values: &[String]) -> (Vec<String>, Vec<String>) {
    let mut valid = Vec::new();
    let mut invalid = Vec::new();
    for raw in values {
        let trimmed = raw.trim().to_ascii_lowercase();
        if trimmed.is_empty() {
            continue;
        }
        if valid_ip_or_cidr(&trimmed) {
            if !valid.contains(&trimmed) {
                valid.push(trimmed);
            }
        } else {
            invalid.push(trimmed);
        }
    }
    (valid, invalid)
}

fn normalize_sections(sections: &[String]) -> Vec<String> {
    let mut result = Vec::new();
    for section in sections {
        let token = section.trim().to_ascii_lowercase();
        if !token.is_empty() && !result.contains(&token) {
            result.push(token);
        }
    }
    result
}

fn domain_specificity(host: &str) -> u32 {
    let wildcard = host.contains('*');
    let base = host
        .trim_start_matches("*.")
        .trim_start_matches('.')
        .trim_end_matches('.');
    let labels = base.split('.').filter(|label| !label.is_empty()).count() as u32;
    let kind = if wildcard { 1 } else { 2 };
    labels.saturating_mul(10).saturating_add(kind)
}

fn base_domain(host: &str) -> &str {
    host.trim_start_matches("*.")
        .trim_start_matches('.')
        .trim_end_matches('.')
}

fn domains_overlap(left: &str, right: &str) -> bool {
    if left == "*" || right == "*" {
        return true;
    }
    let a = base_domain(left);
    let b = base_domain(right);
    if a.is_empty() || b.is_empty() {
        return false;
    }
    a == b || a.ends_with(&format!(".{b}")) || b.ends_with(&format!(".{a}"))
}

fn sections_overlap(left: &[String], right: &[String]) -> bool {
    if left.is_empty() || right.is_empty() {
        return true;
    }
    left.iter().any(|section| right.contains(section))
}

fn override_for<'a>(
    overrides: &'a [ServiceRuleOverride],
    service_id: &str,
) -> Option<&'a ServiceRuleOverride> {
    overrides.iter().find(|item| item.service_id == service_id)
}

fn apply_domain_override(
    base: Vec<String>,
    overrides: &[ServiceRuleOverride],
    service_id: &str,
) -> Vec<String> {
    let Some(override_) = override_for(overrides, service_id) else {
        return base;
    };
    let removed: HashSet<String> = normalize_domains(&override_.removed_domains)
        .0
        .into_iter()
        .collect();
    let mut result: Vec<String> = base
        .into_iter()
        .filter(|domain| !removed.contains(domain))
        .collect();
    for domain in normalize_domains(&override_.added_domains).0 {
        if !result.contains(&domain) {
            result.push(domain);
        }
    }
    result
}

fn apply_ip_override(
    base: Vec<String>,
    overrides: &[ServiceRuleOverride],
    service_id: &str,
) -> Vec<String> {
    let Some(override_) = override_for(overrides, service_id) else {
        return base;
    };
    let removed: HashSet<String> = normalize_ips(&override_.removed_ips)
        .0
        .into_iter()
        .collect();
    let mut result: Vec<String> = base
        .into_iter()
        .filter(|ip| !removed.contains(ip))
        .collect();
    for ip in normalize_ips(&override_.added_ips).0 {
        if !result.contains(&ip) {
            result.push(ip);
        }
    }
    result
}

fn expand_target(
    route: &Route,
    config: &RoutingConfig,
    catalog: Option<&ServiceCatalog>,
    report: &mut ValidationReport,
) -> Option<(Vec<String>, Vec<String>)> {
    match &route.target {
        RouteTarget::Domains { hostlist } => {
            let (valid, invalid) = normalize_domains(hostlist);
            if !invalid.is_empty() {
                report.warnings.push(RoutingIssue::warning(
                    &route.id,
                    "invalid-domain",
                    format!("ignored invalid domains: {}", invalid.join(", ")),
                ));
            }
            if valid.is_empty() {
                report.errors.push(RoutingIssue::error(
                    &route.id,
                    "empty-hostlist",
                    "route has no usable domains".to_string(),
                ));
                return None;
            }
            Some((valid, Vec::new()))
        }
        RouteTarget::Addresses { ips } => {
            let (valid, invalid) = normalize_ips(ips);
            if !invalid.is_empty() {
                report.warnings.push(RoutingIssue::warning(
                    &route.id,
                    "invalid-ip",
                    format!("ignored invalid addresses: {}", invalid.join(", ")),
                ));
            }
            if valid.is_empty() {
                report.errors.push(RoutingIssue::error(
                    &route.id,
                    "empty-addresses",
                    "route has no usable addresses".to_string(),
                ));
                return None;
            }
            Some((Vec::new(), valid))
        }
        RouteTarget::Service { service_id } | RouteTarget::ServiceWithExtra { service_id, .. } => {
            let Some(catalog) = catalog else {
                report.errors.push(RoutingIssue::error(
                    &route.id,
                    "unknown-service",
                    format!("service {service_id:?} is not available (no catalog)"),
                ));
                return None;
            };
            let Some(service) = catalog.find_service(service_id) else {
                report.errors.push(RoutingIssue::error(
                    &route.id,
                    "unknown-service",
                    format!("service {service_id:?} is not available"),
                ));
                return None;
            };
            let owns_overrides = config
                .service_modes
                .get(service_id)
                .is_some_and(|entry| entry.mode == ServiceRoutingMode::Own);
            if !owns_overrides && override_for(&config.overrides, service_id).is_some() {
                report.warnings.push(RoutingIssue::warning(
                    &route.id,
                    "override-ignored",
                    format!(
                        "manual overrides for service {service_id:?} are ignored outside Own mode"
                    ),
                ));
            }
            let mut domains = if owns_overrides {
                apply_domain_override(service.domains(), &config.overrides, service_id)
            } else {
                service.domains()
            };
            let ips = if owns_overrides {
                apply_ip_override(service.ips(), &config.overrides, service_id)
            } else {
                service.ips()
            };
            if let RouteTarget::ServiceWithExtra { extra_hosts, .. } = &route.target {
                let (extra, invalid) = normalize_domains(extra_hosts);
                if !invalid.is_empty() {
                    report.warnings.push(RoutingIssue::warning(
                        &route.id,
                        "invalid-domain",
                        format!("ignored invalid domains: {}", invalid.join(", ")),
                    ));
                }
                for domain in extra {
                    if !domains.contains(&domain) {
                        domains.push(domain);
                    }
                }
            }
            if domains.iter().any(|domain| !valid_host(domain)) {
                let (valid, invalid) = normalize_domains(&domains);
                if !invalid.is_empty() {
                    report.warnings.push(RoutingIssue::warning(
                        &route.id,
                        "invalid-domain",
                        format!("ignored invalid domains: {}", invalid.join(", ")),
                    ));
                }
                domains = valid;
            }
            if domains.is_empty() && ips.is_empty() {
                report.errors.push(RoutingIssue::error(
                    &route.id,
                    "empty-hostlist",
                    format!("service {service_id:?} has no usable domains or addresses"),
                ));
                return None;
            }
            Some((domains, ips))
        }
    }
}

fn validate_route(
    route: &Route,
    strategies: Option<&HashMap<String, Vec<String>>>,
    report: &mut ValidationReport,
) -> Option<Vec<String>> {
    match &route.strategy {
        RouteStrategy::Direct => Some(Vec::new()),
        RouteStrategy::Vpn { .. } => {
            report.errors.push(RoutingIssue::error(
                &route.id,
                "vpn-reserved",
                "VPN routes are reserved and not implemented".to_string(),
            ));
            None
        }
        RouteStrategy::Zapret {
            strategy_id,
            sections,
        } => {
            if strategy_id.trim().is_empty() {
                report.errors.push(RoutingIssue::error(
                    &route.id,
                    "empty-strategy",
                    "route has no strategy".to_string(),
                ));
                return None;
            }
            let sections = normalize_sections(sections);
            if let Some(strategies) = strategies {
                let Some(argv) = strategies.get(strategy_id) else {
                    report.errors.push(RoutingIssue::error(
                        &route.id,
                        "unknown-strategy",
                        format!("strategy {strategy_id:?} is not available"),
                    ));
                    return None;
                };
                let profiles = strategy_profiles(argv);
                if profiles.is_empty() {
                    report.errors.push(RoutingIssue::error(
                        &route.id,
                        "strategy-has-no-profile",
                        format!("strategy {strategy_id:?} has no parsable profile"),
                    ));
                    return None;
                }
                if !sections.is_empty()
                    && !profiles
                        .iter()
                        .any(|profile| profile_matches_sections(profile, &sections))
                {
                    report.errors.push(RoutingIssue::error(
                        &route.id,
                        "unknown-section",
                        format!(
                            "sections do not match any profile of {strategy_id:?}: {}",
                            sections.join(", ")
                        ),
                    ));
                    return None;
                }
            }
            Some(sections)
        }
    }
}

/// Resolve a typed configuration into effective routes.
pub fn resolve(
    config: &RoutingConfig,
    strategies: Option<&HashMap<String, Vec<String>>>,
    catalog: Option<&ServiceCatalog>,
) -> ResolvedRouting {
    let mut report = ValidationReport::default();
    let mut seen_ids: HashSet<String> = HashSet::new();
    let mut candidates: Vec<Candidate> = Vec::new();

    for (index, route) in config.routes.iter().enumerate() {
        if !route.enabled {
            continue;
        }
        if route.id.trim().is_empty() {
            report.errors.push(
                RoutingIssue::error("", "empty-id", "route id is empty".to_string())
                    .with_index(index),
            );
            continue;
        }
        if !seen_ids.insert(route.id.clone()) {
            report.errors.push(
                RoutingIssue::error(
                    &route.id,
                    "duplicate-id",
                    format!("route id {:?} is repeated", route.id),
                )
                .with_index(index),
            );
            continue;
        }
        if let RouteTarget::Service { service_id }
        | RouteTarget::ServiceWithExtra { service_id, .. } = &route.target
        {
            if config
                .service_modes
                .get(service_id)
                .is_some_and(|entry| entry.mode == ServiceRoutingMode::General)
            {
                report.warnings.push(
                    RoutingIssue::warning(
                        &route.id,
                        "general-mode-ignored",
                        format!(
                            "service {service_id:?} is in General mode; its individual route is ignored"
                        ),
                    )
                    .with_index(index),
                );
                continue;
            }
        }
        let mut effective = route.clone();
        if let RouteTarget::Service { service_id }
        | RouteTarget::ServiceWithExtra { service_id, .. } = &route.target
        {
            let owns_overrides = config
                .service_modes
                .get(service_id)
                .is_some_and(|entry| entry.mode == ServiceRoutingMode::Own);
            if owns_overrides {
                if let Some(override_) = override_for(&config.overrides, service_id) {
                    if let Some(strategy) = override_.strategy.clone() {
                        if let RouteStrategy::Vpn { .. } = strategy {
                            report.errors.push(RoutingIssue::error(
                                &route.id,
                                "vpn-reserved",
                                "VPN routes are reserved and not implemented".to_string(),
                            ));
                            continue;
                        }
                        effective.strategy = strategy;
                    }
                    if let Some(priority) = override_.priority {
                        effective.priority = priority;
                    }
                }
            }
        }
        let Some(sections) = validate_route(&effective, strategies, &mut report) else {
            continue;
        };
        let Some((domains, ips)) = expand_target(&effective, config, catalog, &mut report) else {
            continue;
        };
        candidates.push(Candidate {
            index,
            id: route.id.clone(),
            strategy: effective.strategy.clone(),
            domains,
            ips,
            priority: effective.priority,
            pinned: route.pinned,
            source: route.source,
            sections,
        });
    }

    let mut claims: Vec<DomainClaim> = Vec::new();
    for candidate in &candidates {
        for host in &candidate.domains {
            claims.push(DomainClaim {
                index: candidate.index,
                route_id: candidate.id.clone(),
                host: host.clone(),
                priority: candidate.priority,
                pinned: candidate.pinned,
                source: candidate.source,
                specificity: domain_specificity(host),
                sections: candidate.sections.clone(),
            });
        }
    }
    claims.sort_by(|left, right| {
        (!left.pinned)
            .cmp(&(!right.pinned))
            .then(left.priority.cmp(&right.priority))
            .then(right.specificity.cmp(&left.specificity))
            .then(left.source.rank().cmp(&right.source.rank()))
            .then(left.route_id.cmp(&right.route_id))
            .then(left.index.cmp(&right.index))
            .then(left.host.cmp(&right.host))
    });

    let mut accepted: Vec<DomainClaim> = Vec::new();
    let mut overlap_warned: HashSet<(String, String)> = HashSet::new();
    for claim in claims {
        let exact_conflict = accepted.iter().find(|owner| {
            owner.index != claim.index
                && sections_overlap(&owner.sections, &claim.sections)
                && base_domain(&owner.host) == base_domain(&claim.host)
                && owner.host == claim.host
        });
        if let Some(owner) = exact_conflict {
            report.warnings.push(RoutingIssue::warning(
                &claim.route_id,
                "duplicate-domain",
                format!(
                    "{} is already routed by {:?} and is ignored here",
                    claim.host, owner.route_id
                ),
            ));
            continue;
        }
        // Parent/wildcard patterns overlap a narrower route: keep both so the
        // broader route still covers everything else, but report the overlap.
        // The winning order below puts the narrower route first for the engine.
        if let Some(owner) = accepted.iter().find(|owner| {
            owner.index != claim.index
                && sections_overlap(&owner.sections, &claim.sections)
                && domains_overlap(&owner.host, &claim.host)
        }) {
            let pair = (claim.route_id.clone(), owner.route_id.clone());
            if overlap_warned.insert(pair) {
                report.warnings.push(RoutingIssue::warning(
                    &owner.route_id,
                    "overlapping-domain",
                    format!(
                        "{} overlaps {} of route {:?}; the narrower route must win first",
                        owner.host, claim.host, claim.route_id
                    ),
                ));
            }
        }
        accepted.push(claim);
    }

    let accepted_keys: HashSet<(usize, String, String)> = accepted
        .iter()
        .map(|claim| (claim.index, claim.route_id.clone(), claim.host.clone()))
        .collect();
    let mut resolved_candidates: Vec<ResolvedRoute> = Vec::new();
    for candidate in &candidates {
        let domains: Vec<String> = candidate
            .domains
            .iter()
            .filter(|host| {
                accepted_keys.contains(&(candidate.index, candidate.id.clone(), (*host).clone()))
            })
            .cloned()
            .collect();
        if domains.is_empty() && candidate.ips.is_empty() {
            report.warnings.push(RoutingIssue::warning(
                &candidate.id,
                "no-domains-left",
                "all domains of this route are already routed earlier".to_string(),
            ));
            continue;
        }
        resolved_candidates.push(ResolvedRoute {
            route_id: candidate.id.clone(),
            strategy: candidate.strategy.clone(),
            domains,
            ips: candidate.ips.clone(),
            priority: candidate.priority,
            pinned: candidate.pinned,
            source: candidate.source,
        });
    }
    let max_specificity = |route: &ResolvedRoute| -> u32 {
        route
            .domains
            .iter()
            .map(|host| domain_specificity(host))
            .max()
            .unwrap_or(0)
    };
    let mut routes = resolved_candidates;
    routes.sort_by(|left, right| {
        (!left.pinned)
            .cmp(&(!right.pinned))
            .then(left.priority.cmp(&right.priority))
            .then(max_specificity(right).cmp(&max_specificity(left)))
            .then(left.source.rank().cmp(&right.source.rank()))
            .then(left.route_id.cmp(&right.route_id))
    });

    let mut global = config.global.clone();
    let (exclude_hosts, invalid_hosts) = normalize_domains(&global.exclude_hosts);
    if !invalid_hosts.is_empty() {
        report.warnings.push(RoutingIssue::warning(
            "",
            "invalid-domain",
            format!(
                "ignored invalid global exclude domains: {}",
                invalid_hosts.join(", ")
            ),
        ));
    }
    global.exclude_hosts = exclude_hosts;
    let (exclude_ips, invalid_ips) = normalize_ips(&global.exclude_ips);
    if !invalid_ips.is_empty() {
        report.warnings.push(RoutingIssue::warning(
            "",
            "invalid-ip",
            format!(
                "ignored invalid global exclude addresses: {}",
                invalid_ips.join(", ")
            ),
        ));
    }
    global.exclude_ips = exclude_ips;

    ResolvedRouting {
        schema_version: ROUTING_SCHEMA_VERSION,
        revision: config.revision,
        global,
        routes,
        report,
        capabilities: RoutingCapabilities::default(),
    }
}

impl RoutingConfig {
    /// Resolve this configuration using the optional strategy registry and
    /// service catalog.
    pub fn resolve(
        &self,
        strategies: Option<&HashMap<String, Vec<String>>>,
        catalog: Option<&ServiceCatalog>,
    ) -> ResolvedRouting {
        resolve(self, strategies, catalog)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::routing::catalog::{PartKind, Service, ServiceCatalog, ServicePart};
    use crate::routing::model::{Route, RouteTarget, RoutingConfig};

    fn strategies() -> HashMap<String, Vec<String>> {
        let mut map = HashMap::new();
        map.insert(
            "s".to_string(),
            vec![
                "--wf-tcp-out=443".to_string(),
                "--filter-tcp=443".to_string(),
                "--name=route".to_string(),
            ],
        );
        map.insert(
            "udp".to_string(),
            vec!["--filter-udp=443".to_string(), "--name=udp".to_string()],
        );
        map
    }

    fn route(id: &str, hostlist: &[&str], strategy: &str) -> Route {
        Route {
            id: id.into(),
            enabled: true,
            target: RouteTarget::Domains {
                hostlist: hostlist.iter().map(|value| value.to_string()).collect(),
            },
            strategy: RouteStrategy::zapret(strategy, Vec::new()),
            ..Route::default()
        }
    }

    #[test]
    fn general_mode_ignores_individual_service_route() {
        let catalog = ServiceCatalog {
            services: vec![Service {
                id: "svc".into(),
                name: "Svc".into(),
                parts: vec![ServicePart {
                    id: "site".into(),
                    kind: PartKind::Domain,
                    domains: vec!["a.example".into()],
                    ..ServicePart::default()
                }],
                ..Service::default()
            }],
            ..ServiceCatalog::default()
        };
        let mut config = RoutingConfig {
            routes: vec![Route {
                id: "service:svc".into(),
                enabled: true,
                target: RouteTarget::Service {
                    service_id: "svc".into(),
                },
                strategy: RouteStrategy::zapret("s", Vec::new()),
                pinned: true,
                ..Route::default()
            }],
            ..RoutingConfig::default()
        };
        config.service_modes.insert(
            "svc".into(),
            crate::routing::model::ServiceModeEntry {
                mode: ServiceRoutingMode::General,
                ..Default::default()
            },
        );
        let resolved = resolve(&config, Some(&strategies()), Some(&catalog));
        assert!(resolved.routes.is_empty());
        assert!(
            resolved
                .report
                .warnings
                .iter()
                .any(|issue| issue.code == "general-mode-ignored")
        );
    }

    #[test]
    fn exact_subdomain_and_wildcard_conflicts_are_deterministic() {
        let config = RoutingConfig {
            routes: vec![
                route("parent", &["example.com"], "s"),
                route("exact", &["www.example.com"], "s"),
                route("wildcard", &["*.example.com"], "s"),
            ],
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), None);
        let ids: Vec<&str> = resolved
            .routes
            .iter()
            .map(|route| route.route_id.as_str())
            .collect();
        assert_eq!(ids, vec!["exact", "parent", "wildcard"]);
        assert!(
            resolved
                .report
                .warnings
                .iter()
                .any(|issue| issue.code == "overlapping-domain")
        );
    }

    #[test]
    fn exact_duplicate_domain_is_dropped_and_warned() {
        let config = RoutingConfig {
            routes: vec![
                route("first", &["shared.example"], "s"),
                route("second", &["shared.example"], "s"),
            ],
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), None);
        assert_eq!(resolved.routes.len(), 1);
        assert_eq!(resolved.routes[0].route_id, "first");
        assert!(
            resolved
                .report
                .warnings
                .iter()
                .any(|issue| issue.code == "duplicate-domain")
        );
    }

    #[test]
    fn pinned_and_manual_priority_and_source_decide_winners() {
        let mut high = route("high", &["shared.example"], "s");
        high.priority = 10;
        let mut low = route("low", &["shared.example"], "s");
        low.priority = 200;
        let config = RoutingConfig {
            routes: vec![low, high],
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), None);
        assert_eq!(resolved.routes[0].route_id, "high");
        assert_eq!(resolved.routes[0].domains, vec!["shared.example"]);

        let mut pinned = route("pinned", &["shared.example"], "s");
        pinned.priority = 999;
        pinned.pinned = true;
        let config = RoutingConfig {
            routes: vec![route("low", &["shared.example"], "s"), pinned],
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), None);
        assert_eq!(resolved.routes[0].route_id, "pinned");

        let mut smart = route("smart-1", &["shared.example"], "s");
        smart.source = RouteSource::Smart;
        let manual = route("manual", &["shared.example"], "s");
        let config = RoutingConfig {
            routes: vec![smart, manual],
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), None);
        assert_eq!(resolved.routes[0].route_id, "manual");
    }

    #[test]
    fn disjoint_sections_do_not_conflict() {
        let mut tcp = route("tcp", &["shared.example"], "s");
        tcp.strategy = RouteStrategy::zapret("s", vec!["tcp:443".into()]);
        let mut udp = route("udp", &["shared.example"], "udp");
        udp.strategy = RouteStrategy::zapret("udp", vec!["udp:443".into()]);
        let config = RoutingConfig {
            routes: vec![tcp, udp],
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), None);
        assert_eq!(resolved.routes.len(), 2);
        assert!(resolved.report.warnings.is_empty());
    }

    #[test]
    fn disabled_invalid_and_vpn_routes_are_reported_without_shadowing() {
        let mut broken = route("broken", &["a.example"], "s");
        broken.strategy = RouteStrategy::Vpn {
            profile_id: "wg0".into(),
        };
        let valid = route("valid", &["a.example"], "s");
        let mut disabled = route("disabled", &["b.example"], "s");
        disabled.enabled = false;
        let config = RoutingConfig {
            routes: vec![broken, disabled, valid],
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), None);
        assert_eq!(resolved.routes.len(), 1);
        assert_eq!(resolved.routes[0].route_id, "valid");
        assert_eq!(resolved.routes[0].domains, vec!["a.example"]);
        assert!(
            resolved
                .report
                .errors
                .iter()
                .any(|issue| issue.code == "vpn-reserved")
        );
        assert!(
            !resolved
                .report
                .warnings
                .iter()
                .any(|issue| issue.rule_id == "valid" && issue.code == "duplicate-domain")
        );
    }

    #[test]
    fn service_targets_expand_parts_and_overrides() {
        let mut catalog = ServiceCatalog::default();
        catalog.services.push(Service {
            id: "svc".into(),
            name: "Svc".into(),
            group: "general".into(),
            parts: vec![
                ServicePart {
                    id: "site".into(),
                    name: "Site".into(),
                    kind: PartKind::Domain,
                    domains: vec!["one.example".into(), "two.example".into()],
                    ips: vec!["10.0.0.0/24".into()],
                    test_targets: vec![],
                    ..ServicePart::default()
                },
                ServicePart {
                    id: "voice".into(),
                    name: "Voice".into(),
                    kind: PartKind::Address,
                    ips: vec!["10.1.0.0/24".into()],
                    ..ServicePart::default()
                },
            ],
            ..Service::default()
        });
        let config = RoutingConfig {
            routes: vec![Route {
                id: "svc".into(),
                target: RouteTarget::ServiceWithExtra {
                    service_id: "svc".into(),
                    extra_hosts: vec!["extra.example".into()],
                },
                strategy: RouteStrategy::Direct,
                ..Route::default()
            }],
            overrides: vec![ServiceRuleOverride {
                service_id: "svc".into(),
                added_domains: vec!["added.example".into()],
                removed_domains: vec!["two.example".into()],
                added_ips: vec!["10.2.0.0/24".into()],
                removed_ips: vec!["10.0.0.0/24".into()],
                ..ServiceRuleOverride::default()
            }],
            service_modes: std::collections::BTreeMap::from([(
                "svc".into(),
                crate::routing::model::ServiceModeEntry {
                    mode: ServiceRoutingMode::Own,
                    ..Default::default()
                },
            )]),
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), Some(&catalog));
        assert_eq!(resolved.routes.len(), 1);
        let route = &resolved.routes[0];
        assert_eq!(
            route.domains,
            vec!["one.example", "added.example", "extra.example"]
        );
        assert_eq!(route.ips, vec!["10.1.0.0/24", "10.2.0.0/24"]);
    }

    #[test]
    fn auto_mode_ignores_service_overrides_and_warns() {
        let mut catalog = ServiceCatalog::default();
        catalog.services.push(Service {
            id: "svc".into(),
            name: "Svc".into(),
            parts: vec![ServicePart {
                id: "site".into(),
                kind: PartKind::Domain,
                domains: vec!["one.example".into()],
                ..ServicePart::default()
            }],
            ..Service::default()
        });
        let config = RoutingConfig {
            routes: vec![Route {
                id: "svc".into(),
                target: RouteTarget::Service {
                    service_id: "svc".into(),
                },
                strategy: RouteStrategy::Direct,
                ..Route::default()
            }],
            overrides: vec![ServiceRuleOverride {
                service_id: "svc".into(),
                added_domains: vec!["added.example".into()],
                removed_domains: vec!["one.example".into()],
                ..ServiceRuleOverride::default()
            }],
            ..RoutingConfig::default()
        };
        let resolved = resolve(&config, Some(&strategies()), Some(&catalog));
        assert_eq!(resolved.routes.len(), 1);
        assert_eq!(resolved.routes[0].domains, vec!["one.example"]);
        assert!(
            resolved
                .report
                .warnings
                .iter()
                .any(|issue| issue.code == "override-ignored")
        );
    }

    #[test]
    fn invalid_sections_and_unknown_services_are_errors() {
        let mut bad_section = route("bad", &["a.example"], "s");
        bad_section.strategy = RouteStrategy::zapret("s", vec!["udp:443".into()]);
        let config = RoutingConfig {
            routes: vec![
                bad_section,
                Route {
                    id: "missing".into(),
                    target: RouteTarget::Service {
                        service_id: "nope".into(),
                    },
                    strategy: RouteStrategy::Direct,
                    ..Route::default()
                },
            ],
            ..RoutingConfig::default()
        };
        let resolved = resolve(
            &config,
            Some(&strategies()),
            Some(&ServiceCatalog::embedded()),
        );
        assert!(
            resolved
                .report
                .errors
                .iter()
                .any(|issue| issue.code == "unknown-section")
        );
        assert!(
            resolved
                .report
                .errors
                .iter()
                .any(|issue| issue.code == "unknown-service")
        );
        assert!(resolved.routes.is_empty());
    }

    #[test]
    fn result_is_independent_of_route_array_order_for_equal_priorities() {
        let first = route("alpha", &["shared.example"], "s");
        let second = route("beta", &["shared.example"], "s");
        for routes in [vec![first.clone(), second.clone()], vec![second, first]] {
            let config = RoutingConfig {
                routes,
                ..RoutingConfig::default()
            };
            let resolved = resolve(&config, Some(&strategies()), None);
            assert_eq!(resolved.routes.len(), 1);
            assert_eq!(resolved.routes[0].route_id, "alpha");
        }
    }
}
