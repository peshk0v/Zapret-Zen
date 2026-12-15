//! Auto-select proposal building: stable smart rule ids, diff, uncovered
//! mapping and policy-aware readiness.
//!
//! Pure logic: the scanner produces a [`SmartSelection`] plus scan rows, and
//! this module turns it into a proposal against the current configuration.
//! Nothing here writes to disk or applies changes; `RoutingService` persists
//! the decision only after explicit confirmation.

use std::collections::{HashMap, HashSet};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::routing::RoutingIssue;
use crate::routing::catalog::{ServiceCatalog, sha256_hex};
use crate::routing::model::{
    AntiFlapPolicy, Route, RouteSource, RouteStrategy, RouteTarget, RoutingConfig,
};
use crate::routing::policy::{ProposalMetrics, StabilityState};
use crate::smart_select::{SmartSelection, StrategyScan};

/// Domains that remain on the global strategy with a reason and suggestion.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UncoveredService {
    pub service_id: String,
    pub part_id: Option<String>,
    pub domains: Vec<String>,
    pub reason: String,
    pub suggestion: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ProposalRouteChange {
    pub before: Route,
    pub after: Route,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ProposalDiff {
    pub added: Vec<Route>,
    pub changed: Vec<ProposalRouteChange>,
    pub removed: Vec<Route>,
    pub global_changed: bool,
    pub warnings: Vec<RoutingIssue>,
}

/// Result of a stable-rule merge: rules that stay untouched plus new smart
/// rules (already filtered against preserved user domains).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct SmartMerge {
    pub preserved: Vec<Route>,
    pub smart: Vec<Route>,
}

impl SmartMerge {
    pub fn into_routes(self) -> Vec<Route> {
        let mut routes = self.preserved;
        routes.extend(self.smart);
        routes
    }
}

/// Full proposal presented to the user before any confirmation.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AutoselectProposal {
    pub base_strategy_id: Option<String>,
    pub base_strategy_changed: bool,
    pub proposed_rules: Vec<Route>,
    pub preserved_rules: Vec<Route>,
    pub diff: ProposalDiff,
    pub uncovered: Vec<UncoveredService>,
    pub reasons: Vec<String>,
    pub ready: bool,
    pub degraded: bool,
    pub candidate_observations: u32,
    pub required_stable_observations: u32,
    pub signature: String,
    pub proposed_metrics: ProposalMetrics,
    pub current_metrics: ProposalMetrics,
}

fn strategy_key(strategy: &RouteStrategy) -> String {
    match strategy {
        RouteStrategy::Zapret {
            strategy_id,
            sections,
        } => format!("zapret\t{strategy_id}\t{}", sections.join(",")),
        RouteStrategy::Direct => "direct".into(),
        RouteStrategy::Vpn { profile_id } => format!("vpn\t{profile_id}"),
    }
}

fn route_domains(route: &Route) -> Vec<String> {
    match &route.target {
        RouteTarget::Domains { hostlist } => hostlist.clone(),
        RouteTarget::ServiceWithExtra { extra_hosts, .. } => extra_hosts.clone(),
        RouteTarget::Service { .. } | RouteTarget::Addresses { .. } => Vec::new(),
    }
}

fn route_equivalent(left: &Route, right: &Route) -> bool {
    left.id == right.id
        && left.enabled == right.enabled
        && left.target == right.target
        && left.strategy == right.strategy
        && left.priority == right.priority
        && left.pinned == right.pinned
        && left.source == right.source
}

fn host_matches(pattern: &str, domain: &str) -> bool {
    let pattern = pattern.trim().trim_end_matches('.').to_ascii_lowercase();
    let domain = domain.trim().trim_end_matches('.').to_ascii_lowercase();
    if pattern.is_empty() || domain.is_empty() {
        return false;
    }
    if pattern == domain {
        return true;
    }
    if let Some(suffix) = pattern.strip_prefix("*.") {
        return domain.ends_with(&format!(".{suffix}")) || domain == suffix;
    }
    false
}

fn service_contains(catalog: &ServiceCatalog, service_id: &str, domain: &str) -> bool {
    catalog.find_service(service_id).is_some_and(|service| {
        service.parts.iter().any(|part| {
            part.domains
                .iter()
                .chain(part.google_domains.iter())
                .chain(part.extra_lists.iter().flat_map(|(_, list)| list.iter()))
                .any(|item| host_matches(item, domain) || item.eq_ignore_ascii_case(domain))
        })
    })
}

fn route_matches_domain(route: &Route, catalog: Option<&ServiceCatalog>, domain: &str) -> bool {
    if !route.enabled {
        return false;
    }
    match &route.target {
        RouteTarget::Domains { hostlist } => {
            hostlist.iter().any(|pattern| host_matches(pattern, domain))
        }
        RouteTarget::Service { service_id } => {
            catalog.is_some_and(|catalog| service_contains(catalog, service_id, domain))
        }
        RouteTarget::ServiceWithExtra {
            service_id,
            extra_hosts,
        } => {
            extra_hosts
                .iter()
                .any(|pattern| host_matches(pattern, domain))
                || catalog.is_some_and(|catalog| service_contains(catalog, service_id, domain))
        }
        RouteTarget::Addresses { .. } => false,
    }
}

fn effective_strategy<'a>(
    config: &'a RoutingConfig,
    catalog: Option<&ServiceCatalog>,
    domain: &str,
) -> Option<&'a RouteStrategy> {
    let mut routes: Vec<(usize, &Route)> = config.routes.iter().enumerate().collect();
    routes.sort_by(|(left_index, left), (right_index, right)| {
        right
            .pinned
            .cmp(&left.pinned)
            .then_with(|| left.priority.cmp(&right.priority))
            .then_with(|| left.source.rank().cmp(&right.source.rank()))
            .then_with(|| left.id.cmp(&right.id))
            .then_with(|| left_index.cmp(right_index))
    });
    for (_, route) in routes {
        if route_matches_domain(route, catalog, domain) {
            return Some(&route.strategy);
        }
    }
    Some(&config.global.strategy)
}

fn valid_latency(value: Option<&Value>) -> Option<f64> {
    match value {
        Some(Value::Number(number)) => number
            .as_f64()
            .filter(|value| value.is_finite() && *value >= 0.0),
        _ => None,
    }
}

fn strategy_scan<'a>(scans: &'a [StrategyScan], strategy_id: &str) -> Option<&'a StrategyScan> {
    scans.iter().find(|scan| scan.strategy_id == strategy_id)
}

struct LatencyAccumulator {
    sum: f64,
    count: usize,
}

impl LatencyAccumulator {
    fn new() -> Self {
        Self { sum: 0.0, count: 0 }
    }

    fn add(&mut self, value: Option<f64>) {
        if let Some(latency) = value {
            self.sum += latency;
            self.count += 1;
        }
    }

    fn average(&self) -> Option<f64> {
        if self.count == 0 {
            None
        } else {
            Some(self.sum / self.count as f64)
        }
    }
}

fn selection_domains(selection: &SmartSelection) -> Vec<String> {
    let mut domains = Vec::new();
    let mut seen = HashSet::new();
    for domain in selection
        .base_covered
        .iter()
        .chain(selection.rules.iter().flat_map(|rule| rule.domains.iter()))
        .chain(selection.uncovered.iter())
    {
        if seen.insert(domain.clone()) {
            domains.push(domain.clone());
        }
    }
    domains
}

fn selection_metrics(selection: &SmartSelection, scans: &[StrategyScan]) -> ProposalMetrics {
    let total_count = selection.all_domains_count();
    let mut latency = LatencyAccumulator::new();
    if let Some(base_id) = selection.base_strategy_id.as_deref() {
        if let Some(scan) = strategy_scan(scans, base_id) {
            for domain in &selection.base_covered {
                latency.add(valid_latency(scan.latencies.get(domain)));
            }
        }
    }
    for rule in &selection.rules {
        if let Some(scan) = strategy_scan(scans, &rule.strategy_id) {
            for domain in &rule.domains {
                latency.add(valid_latency(scan.latencies.get(domain)));
            }
        }
    }
    ProposalMetrics {
        covered_count: selection.covered_count(),
        total_count,
        average_latency_ms: latency.average(),
    }
}

fn current_config_metrics(
    config: &RoutingConfig,
    catalog: Option<&ServiceCatalog>,
    scans: &[StrategyScan],
    domains: &[String],
) -> ProposalMetrics {
    let mut covered_count = 0usize;
    let mut latency = LatencyAccumulator::new();
    for domain in domains {
        let Some(strategy) = effective_strategy(config, catalog, domain) else {
            continue;
        };
        match strategy {
            RouteStrategy::Direct => covered_count += 1,
            RouteStrategy::Vpn { .. } => {}
            RouteStrategy::Zapret { strategy_id, .. } => {
                let Some(scan) = strategy_scan(scans, strategy_id) else {
                    continue;
                };
                if scan.status == "ok" && scan.covered.iter().any(|item| item == domain) {
                    covered_count += 1;
                    latency.add(valid_latency(scan.latencies.get(domain)));
                }
            }
        }
    }
    ProposalMetrics {
        covered_count,
        total_count: domains.len(),
        average_latency_ms: latency.average(),
    }
}

fn incoming_smart_routes(rules: &[crate::smart_select::SmartRoute]) -> Vec<Route> {
    rules
        .iter()
        .map(|rule| Route {
            id: String::new(),
            enabled: true,
            target: RouteTarget::Domains {
                hostlist: rule.domains.clone(),
            },
            strategy: RouteStrategy::zapret(rule.strategy_id.clone(), Vec::new()),
            priority: 100,
            pinned: false,
            source: RouteSource::Smart,
            revision: 1,
        })
        .collect()
}

/// Merge generated smart rules into existing routes.
///
/// `user`/`migration`/`pinned` rules are preserved by default; only an
/// explicit `overwrite_user = true` drops plain user rules (pinned and
/// migration rules still survive). Smart rule ids stay stable per strategy
/// id and conflicting manual domains are removed from generated rules.
pub fn merge_smart_routes(
    existing: &[Route],
    incoming: &[Route],
    overwrite_user: bool,
) -> SmartMerge {
    let mut preserved = Vec::new();
    for route in existing {
        let keep = if overwrite_user {
            route.pinned || route.source == RouteSource::Migration
        } else {
            route.pinned || route.source != RouteSource::Smart
        };
        if keep {
            preserved.push(route.clone());
        }
    }
    let manual_domains: HashSet<String> = preserved
        .iter()
        .flat_map(route_domains)
        .map(|domain| domain.to_ascii_lowercase())
        .collect();
    let mut used_ids: HashSet<String> = preserved.iter().map(|route| route.id.clone()).collect();
    let mut existing_smart_by_strategy: HashMap<String, &Route> = HashMap::new();
    let mut existing_by_id: HashMap<String, &Route> = HashMap::new();
    for route in existing {
        if route.source != RouteSource::Smart || route.pinned {
            continue;
        }
        existing_smart_by_strategy
            .entry(strategy_key(&route.strategy))
            .or_insert(route);
        existing_by_id.insert(route.id.clone(), route);
    }

    let mut next_suffix = 1usize;
    let mut seen_strategies = HashSet::new();
    let mut smart = Vec::new();
    for route in incoming {
        let key = strategy_key(&route.strategy);
        if !seen_strategies.insert(key.clone()) {
            continue;
        }
        let mut domains = route_domains(route);
        if !overwrite_user {
            domains.retain(|domain| !manual_domains.contains(&domain.to_ascii_lowercase()));
        }
        if domains.is_empty() {
            continue;
        }
        let mut id = existing_smart_by_strategy
            .get(&key)
            .map(|existing| existing.id.clone())
            .filter(|id| !used_ids.contains(id));
        if id.is_none() {
            loop {
                let candidate = format!("smart-{next_suffix}");
                next_suffix += 1;
                if !used_ids.contains(&candidate) {
                    id = Some(candidate);
                    break;
                }
            }
        }
        let id = id.expect("id generated above");
        used_ids.insert(id.clone());
        let revision = existing_by_id
            .get(&id)
            .map(|existing| existing.revision.saturating_add(1))
            .unwrap_or(1);
        smart.push(Route {
            id,
            enabled: true,
            target: RouteTarget::Domains { hostlist: domains },
            strategy: route.strategy.clone(),
            priority: 100,
            pinned: false,
            source: RouteSource::Smart,
            revision,
        });
    }
    SmartMerge { preserved, smart }
}

/// Diff current smart rules against the proposed smart rules.
pub fn proposal_diff(
    current_routes: &[Route],
    proposed_smart: &[Route],
    global_changed: bool,
) -> ProposalDiff {
    let current_smart: Vec<&Route> = current_routes
        .iter()
        .filter(|route| route.source == RouteSource::Smart && !route.pinned)
        .collect();
    let mut current_by_id: HashMap<&str, &Route> = HashMap::new();
    for route in current_smart {
        current_by_id.insert(route.id.as_str(), route);
    }
    let mut proposed_by_id: HashMap<&str, &Route> = HashMap::new();
    for route in proposed_smart {
        proposed_by_id.insert(route.id.as_str(), route);
    }
    let mut added = Vec::new();
    let mut changed = Vec::new();
    let mut removed = Vec::new();
    for (id, after) in &proposed_by_id {
        match current_by_id.get(id) {
            None => added.push((*after).clone()),
            Some(before) if !route_equivalent(before, after) => changed.push(ProposalRouteChange {
                before: (*before).clone(),
                after: (*after).clone(),
            }),
            _ => {}
        }
    }
    for (id, before) in &current_by_id {
        if !proposed_by_id.contains_key(id) {
            removed.push((*before).clone());
        }
    }
    added.sort_by(|left, right| left.id.cmp(&right.id));
    removed.sort_by(|left, right| left.id.cmp(&right.id));
    changed.sort_by(|left, right| left.before.id.cmp(&right.before.id));
    ProposalDiff {
        added,
        changed,
        removed,
        global_changed,
        warnings: Vec::new(),
    }
}

/// Map uncovered domains back to catalog services/parts, with reasons and a
/// suggested action. Unknown domains group under an empty service id.
pub fn uncovered_services(
    domains: &[String],
    catalog: Option<&ServiceCatalog>,
) -> Vec<UncoveredService> {
    let mut index: HashMap<&str, (String, Option<String>)> = HashMap::new();
    if let Some(catalog) = catalog {
        for service in &catalog.services {
            for part in &service.parts {
                for domain in part
                    .domains
                    .iter()
                    .chain(part.google_domains.iter())
                    .chain(part.extra_lists.iter().flat_map(|(_, list)| list.iter()))
                {
                    index
                        .entry(domain.as_str())
                        .or_insert_with(|| (service.id.clone(), Some(part.id.clone())));
                }
            }
        }
    }
    type UncoveredGroup = ((String, Option<String>), Vec<String>);
    let mut groups: Vec<UncoveredGroup> = Vec::new();
    for domain in domains {
        let key = index
            .get(domain.as_str())
            .cloned()
            .unwrap_or_else(|| (String::new(), None));
        if let Some((_, existing)) = groups.iter_mut().find(|(group, _)| *group == key) {
            existing.push(domain.clone());
        } else {
            groups.push((key, vec![domain.clone()]));
        }
    }
    groups
        .into_iter()
        .map(|((service_id, part_id), domains)| {
            let known = !service_id.is_empty();
            UncoveredService {
                reason: if known {
                    format!("no working strategy covers service {service_id}")
                } else {
                    "no working strategy covers these domains".into()
                },
                suggestion: if known {
                    "manual_route".into()
                } else {
                    "retry_check".into()
                },
                service_id,
                part_id,
                domains,
            }
        })
        .collect()
}

/// Deterministic proposal signature (base strategy + smart rules).
pub fn proposal_signature(base_strategy_id: Option<&str>, smart_rules: &[Route]) -> String {
    let mut parts: Vec<String> = smart_rules
        .iter()
        .map(|route| {
            let strategy_id = route.strategy.strategy_id().unwrap_or_default();
            let mut domains = route_domains(route);
            domains.sort();
            format!("{strategy_id}\t{}", domains.join(","))
        })
        .collect();
    parts.sort();
    sha256_hex(&format!(
        "base={}\n{}",
        base_strategy_id.unwrap_or_default(),
        parts.join("\n")
    ))
}

/// Build the user-facing proposal from a smart selection without applying it.
#[allow(clippy::too_many_arguments)]
pub fn build_autoselect_proposal(
    config: &RoutingConfig,
    catalog: Option<&ServiceCatalog>,
    selection: &SmartSelection,
    scans: &[StrategyScan],
    policy: &AntiFlapPolicy,
    stability: &mut StabilityState,
    now_unix_ms: u64,
) -> AutoselectProposal {
    let incoming = incoming_smart_routes(&selection.rules);
    let merge = merge_smart_routes(&config.routes, &incoming, false);
    let base = selection.base_strategy_id.clone();
    let current_global_id = config.global.strategy.strategy_id().unwrap_or_default();
    let base_changed = !config.global.manual
        && base
            .as_deref()
            .is_some_and(|candidate| candidate != current_global_id);
    let diff = proposal_diff(&config.routes, &merge.smart, base_changed);
    let uncovered = uncovered_services(&selection.uncovered, catalog);
    let domains = selection_domains(selection);
    let proposed_metrics = selection_metrics(selection, scans);
    let current_metrics = current_config_metrics(config, catalog, scans, &domains);
    let signature = proposal_signature(base.as_deref(), &merge.smart);

    let mut reasons = Vec::new();
    if selection.status != "ok" {
        reasons.push(match selection.status.as_str() {
            "cancelled" => "auto-select was cancelled; nothing was changed".to_string(),
            "no_working_strategy" => {
                "no_working_strategy: no scanned strategy covers the targets; last_stable kept"
                    .into()
            }
            other => format!("auto-select status {other}; nothing was changed"),
        });
    }
    for scan in scans {
        if scan.status == "error" && !scan.error.is_empty() {
            reasons.push(format!(
                "skipped strategy {}: {}",
                scan.strategy_id, scan.error
            ));
        }
    }
    if config.global.manual {
        reasons.push("global.manual is preserved".into());
    }
    if base_changed {
        reasons.push(format!(
            "base strategy change: {} -> {}",
            if current_global_id.is_empty() {
                "none"
            } else {
                current_global_id
            },
            base.as_deref().unwrap_or_default()
        ));
    }
    let incoming_domains: usize = incoming
        .iter()
        .map(|route| route_domains(route).len())
        .sum();
    let smart_domains: usize = merge
        .smart
        .iter()
        .map(|route| route_domains(route).len())
        .sum();
    if incoming_domains > smart_domains {
        reasons.push(format!(
            "kept user routes; removed {} conflicting domain(s) from smart rules",
            incoming_domains - smart_domains
        ));
    }
    if !uncovered.is_empty() {
        let remaining: usize = uncovered.iter().map(|item| item.domains.len()).sum();
        reasons.push(format!(
            "{remaining} uncovered domain(s) remain on the global strategy"
        ));
    }

    let required_observations = policy.required_stable_observations.max(1);
    let mut ready = false;
    let mut degraded = stability.degraded;
    let mut candidate_observations = 0u32;
    if selection.status == "ok" {
        let decision = stability.evaluate(
            policy,
            &signature,
            &proposed_metrics,
            &current_metrics,
            now_unix_ms,
        );
        ready = decision.ready;
        degraded = decision.degraded;
        candidate_observations = decision.observations;
        reasons.extend(decision.reasons.iter().cloned());
    } else {
        stability.candidate_signature = Some(signature.clone());
        stability.candidate_observations = 0;
    }

    AutoselectProposal {
        base_strategy_id: base,
        base_strategy_changed: base_changed,
        proposed_rules: merge.smart,
        preserved_rules: merge.preserved,
        diff,
        uncovered,
        reasons,
        ready,
        degraded,
        candidate_observations,
        required_stable_observations: required_observations,
        signature,
        proposed_metrics,
        current_metrics,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::routing::catalog::{PartKind, Service, ServicePart};
    use crate::routing::model::GlobalRoute;
    use crate::smart_select::select_smart;
    use serde_json::json;

    fn smart_route(id: &str, domains: &[&str], strategy_id: &str) -> Route {
        Route {
            id: id.into(),
            enabled: true,
            target: RouteTarget::Domains {
                hostlist: domains.iter().map(|value| value.to_string()).collect(),
            },
            strategy: RouteStrategy::zapret(strategy_id, Vec::new()),
            priority: 100,
            pinned: false,
            source: RouteSource::Smart,
            revision: 1,
        }
    }

    fn user_route(id: &str, domains: &[&str]) -> Route {
        Route {
            id: id.into(),
            enabled: true,
            target: RouteTarget::Domains {
                hostlist: domains.iter().map(|value| value.to_string()).collect(),
            },
            strategy: RouteStrategy::zapret("user-strategy", Vec::new()),
            priority: 100,
            pinned: false,
            source: RouteSource::User,
            revision: 1,
        }
    }

    fn scan(strategy_id: &str, order: i64, covered: &[&str], latency: f64) -> StrategyScan {
        StrategyScan {
            strategy_id: strategy_id.into(),
            order,
            covered: covered.iter().map(|value| value.to_string()).collect(),
            latencies: covered
                .iter()
                .map(|domain| (domain.to_string(), json!(latency)))
                .collect(),
            status: "ok".into(),
            error: String::new(),
        }
    }

    #[test]
    fn merge_assigns_stable_ids_and_preserves_manual_domains() {
        let existing = vec![
            user_route("user-1", &["manual.example"]),
            smart_route("smart-1", &["old.example"], "s1"),
        ];
        let incoming = vec![
            smart_route("", &["old.example", "new.example"], "s1"),
            smart_route("", &["manual.example", "other.example"], "s2"),
        ];
        let merged = merge_smart_routes(&existing, &incoming, false);
        assert_eq!(merged.preserved.len(), 1);
        assert_eq!(merged.preserved[0].id, "user-1");
        assert_eq!(merged.smart.len(), 2);
        assert_eq!(merged.smart[0].id, "smart-1");
        assert_eq!(merged.smart[1].id, "smart-2");
        assert_eq!(
            route_domains(&merged.smart[0]),
            vec!["old.example", "new.example"]
        );
        assert_eq!(route_domains(&merged.smart[1]), vec!["other.example"]);

        // A second run with the same strategy ids keeps the ids and content.
        let merged_again = merge_smart_routes(&merged.into_routes(), &incoming, false);
        assert_eq!(merged_again.smart[0].id, "smart-1");
        assert_eq!(merged_again.smart[1].id, "smart-2");
        assert_eq!(merged_again.preserved.len(), 1);
    }

    #[test]
    fn merge_skips_used_ids_and_never_touches_pinned_or_migration() {
        let pinned = Route {
            id: "smart-1".into(),
            enabled: true,
            target: RouteTarget::Domains {
                hostlist: vec!["pin.example".into()],
            },
            strategy: RouteStrategy::zapret("s1", Vec::new()),
            priority: 100,
            pinned: true,
            source: RouteSource::Smart,
            revision: 1,
        };
        let mut migration = user_route("mig-1", &["mig.example"]);
        migration.source = RouteSource::Migration;
        let existing = vec![pinned, migration, user_route("user-1", &["user.example"])];
        let incoming = vec![smart_route("", &["a.example"], "s1")];
        let merged = merge_smart_routes(&existing, &incoming, true);
        assert_eq!(merged.preserved.len(), 2);
        assert!(merged.preserved.iter().any(|route| route.id == "smart-1"));
        assert!(merged.preserved.iter().any(|route| route.id == "mig-1"));
        assert_eq!(merged.smart[0].id, "smart-2");
    }

    #[test]
    fn diff_reports_added_changed_removed_without_revision_noise() {
        let current = vec![
            smart_route("smart-1", &["a.example"], "s1"),
            smart_route("smart-2", &["b.example"], "s2"),
            user_route("user-1", &["manual.example"]),
        ];
        let mut updated = smart_route("smart-1", &["a.example", "c.example"], "s1");
        updated.revision = 9;
        let proposed = vec![updated, smart_route("smart-3", &["d.example"], "s3")];
        let diff = proposal_diff(&current, &proposed, true);
        assert_eq!(diff.added.len(), 1);
        assert_eq!(diff.added[0].id, "smart-3");
        assert_eq!(diff.changed.len(), 1);
        assert_eq!(diff.changed[0].before.id, "smart-1");
        assert_eq!(diff.removed.len(), 1);
        assert_eq!(diff.removed[0].id, "smart-2");
        assert!(diff.global_changed);
    }

    #[test]
    fn uncovered_maps_domains_to_catalog_services_and_unknowns() {
        let mut catalog = ServiceCatalog::default();
        catalog.services.push(Service {
            id: "youtube".into(),
            name: "YouTube".into(),
            group: "socials".into(),
            parts: vec![ServicePart {
                id: "main".into(),
                name: "Main".into(),
                kind: PartKind::Domain,
                domains: vec!["youtube.com".into()],
                ..ServicePart::default()
            }],
            ..Service::default()
        });
        let uncovered = uncovered_services(
            &[
                "youtube.com".to_string(),
                "unknown.example".to_string(),
                "another.example".to_string(),
            ],
            Some(&catalog),
        );
        assert_eq!(uncovered.len(), 2);
        let youtube = &uncovered[0];
        assert_eq!(youtube.service_id, "youtube");
        assert_eq!(youtube.part_id.as_deref(), Some("main"));
        assert_eq!(youtube.domains, vec!["youtube.com"]);
        assert_eq!(youtube.suggestion, "manual_route");
        assert_eq!(uncovered[1].service_id, "");
        assert_eq!(
            uncovered[1].domains,
            vec!["unknown.example", "another.example"]
        );
        assert_eq!(uncovered[1].suggestion, "retry_check");
    }

    #[test]
    fn proposal_is_not_ready_before_observations_and_does_not_touch_config() {
        let mut config = RoutingConfig {
            global: GlobalRoute {
                strategy: RouteStrategy::zapret("s1", Vec::new()),
                ..GlobalRoute::default()
            },
            ..RoutingConfig::default()
        };
        config
            .routes
            .push(smart_route("smart-1", &["a.example"], "s1"));
        let scans = vec![
            scan("s1", 0, &["a.example"], 100.0),
            scan("s2", 1, &["a.example", "b.example"], 80.0),
        ];
        let selection = select_smart(
            &scans,
            &["a.example".to_string(), "b.example".to_string()],
            false,
        );
        assert_eq!(selection.status, "ok");
        let mut stability = StabilityState::default();
        let policy = AntiFlapPolicy::default();
        let before = config.clone();
        let first = build_autoselect_proposal(
            &config,
            None,
            &selection,
            &scans,
            &policy,
            &mut stability,
            10_000,
        );
        assert_eq!(config, before);
        assert!(!first.ready);
        assert_eq!(first.candidate_observations, 1);
        assert!(
            first
                .reasons
                .iter()
                .any(|reason| reason.contains("awaiting"))
        );
        assert!(first.base_strategy_changed);

        let second = build_autoselect_proposal(
            &config,
            None,
            &selection,
            &scans,
            &policy,
            &mut stability,
            20_000,
        );
        assert!(second.ready);
        assert_eq!(second.candidate_observations, 2);
        assert!(second.proposed_rules.is_empty());
        assert_eq!(second.base_strategy_id.as_deref(), Some("s2"));
        assert_eq!(second.diff.removed.len(), 1);
    }

    #[test]
    fn no_working_strategy_keeps_a_warning_proposal_not_ready() {
        let config = RoutingConfig::default();
        let scans = vec![scan("s1", 0, &[], 0.0)];
        let selection = select_smart(&scans, &["a.example".to_string()], false);
        assert_eq!(selection.status, "no_working_strategy");
        let mut stability = StabilityState::default();
        let proposal = build_autoselect_proposal(
            &config,
            None,
            &selection,
            &scans,
            &AntiFlapPolicy::default(),
            &mut stability,
            10_000,
        );
        assert!(!proposal.ready);
        assert!(proposal.proposed_rules.is_empty());
        assert!(
            proposal
                .reasons
                .iter()
                .any(|reason| reason.contains("no_working_strategy"))
        );
        assert_eq!(proposal.uncovered.len(), 1);
    }

    #[test]
    fn degradation_makes_the_proposal_ready_but_never_applies_it() {
        let mut config = RoutingConfig {
            global: GlobalRoute {
                strategy: RouteStrategy::zapret("s1", Vec::new()),
                ..GlobalRoute::default()
            },
            ..RoutingConfig::default()
        };
        config
            .routes
            .push(smart_route("smart-1", &["a.example"], "s1"));
        let scans = vec![
            scan("s1", 0, &["a.example"], 100.0),
            scan("s2", 1, &["a.example", "b.example"], 80.0),
        ];
        let selection = select_smart(
            &scans,
            &["a.example".to_string(), "b.example".to_string()],
            false,
        );
        let mut stability = StabilityState::default();
        let policy = AntiFlapPolicy::default();
        for now in 1..=3 {
            stability.record_check(&policy, false, now);
        }
        let before = config.clone();
        let proposal = build_autoselect_proposal(
            &config,
            None,
            &selection,
            &scans,
            &policy,
            &mut stability,
            10_000,
        );
        assert!(proposal.degraded);
        assert!(proposal.ready);
        assert!(
            proposal
                .reasons
                .iter()
                .any(|reason| reason == "degradation_accelerated_proposal")
        );
        assert_eq!(config, before);
    }

    #[test]
    fn broken_strategy_scan_is_reported_and_skipped() {
        let mut config = RoutingConfig {
            global: GlobalRoute {
                strategy: RouteStrategy::zapret("s2", Vec::new()),
                ..GlobalRoute::default()
            },
            ..RoutingConfig::default()
        };
        config
            .routes
            .push(smart_route("smart-1", &["a.example"], "s2"));
        let mut broken = scan("broken", 0, &[], 0.0);
        broken.status = "error".into();
        broken.error = "strategy script is missing, unparsable or has no profile".into();
        let scans = vec![broken, scan("s2", 1, &["a.example"], 80.0)];
        let selection = select_smart(
            &scans,
            &["a.example".to_string(), "b.example".to_string()],
            false,
        );
        // The broken scan is skipped, `s2` is still picked as the best base.
        assert_eq!(selection.base_strategy_id.as_deref(), Some("s2"));
        let mut stability = StabilityState::default();
        let proposal = build_autoselect_proposal(
            &config,
            None,
            &selection,
            &scans,
            &AntiFlapPolicy::default(),
            &mut stability,
            10_000,
        );
        assert!(
            proposal
                .reasons
                .iter()
                .any(|reason| reason.contains("skipped strategy broken"))
        );
        assert_eq!(proposal.base_strategy_id.as_deref(), Some("s2"));
    }
}
