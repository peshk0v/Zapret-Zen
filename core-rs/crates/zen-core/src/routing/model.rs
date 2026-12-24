//! Versioned routing domain models.
//!
//! These types are the single source of truth for the routing configuration.
//! The legacy `routing_rules` array remains readable/writable through
//! [`crate::routing::legacy`] until the UI migrates to the API.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::routing::RoutingRule;

pub const ROUTING_SCHEMA_VERSION: u32 = 1;
pub const SERVICE_CATALOG_SCHEMA_VERSION: u32 = 1;
pub const ROUTING_HISTORY_SCHEMA_VERSION: u32 = 1;

fn default_enabled() -> bool {
    true
}

fn default_revision() -> u32 {
    1
}

/// How traffic matched by a route is handled.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "kebab-case")]
pub enum RouteStrategy {
    /// Pass through a zapret strategy profile (optionally limited to sections).
    Zapret {
        #[serde(default)]
        strategy_id: String,
        #[serde(default)]
        sections: Vec<String>,
    },
    /// Exclude from zapret processing.
    Direct,
    /// Reserved for a future VPN backend. Fail-closed: the resolver reports
    /// `vpn-reserved` instead of silently treating it as Zapret or Direct.
    Vpn {
        #[serde(default)]
        profile_id: String,
    },
}

impl Default for RouteStrategy {
    fn default() -> Self {
        Self::Zapret {
            strategy_id: String::new(),
            sections: Vec::new(),
        }
    }
}

impl RouteStrategy {
    pub fn zapret(strategy_id: impl Into<String>, sections: Vec<String>) -> Self {
        Self::Zapret {
            strategy_id: strategy_id.into(),
            sections,
        }
    }

    pub fn is_reserved(&self) -> bool {
        matches!(self, Self::Vpn { .. })
    }

    pub fn is_direct(&self) -> bool {
        matches!(self, Self::Direct)
    }

    pub fn strategy_id(&self) -> Option<&str> {
        match self {
            Self::Zapret { strategy_id, .. } => Some(strategy_id.as_str()),
            _ => None,
        }
    }

    pub fn sections(&self) -> &[String] {
        match self {
            Self::Zapret { sections, .. } => sections,
            _ => &[],
        }
    }
}

/// Where a route's traffic comes from.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "kebab-case")]
pub enum RouteTarget {
    Service {
        service_id: String,
    },
    Domains {
        #[serde(default)]
        hostlist: Vec<String>,
    },
    Addresses {
        #[serde(default)]
        ips: Vec<String>,
    },
    ServiceWithExtra {
        service_id: String,
        #[serde(default)]
        extra_hosts: Vec<String>,
    },
}

impl Default for RouteTarget {
    fn default() -> Self {
        Self::Domains {
            hostlist: Vec::new(),
        }
    }
}

/// Origin of a rule. User/migration rules outrank generated `smart` rules.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "kebab-case")]
pub enum RouteSource {
    #[default]
    User,
    Smart,
    Migration,
}

impl RouteSource {
    pub fn rank(self) -> u8 {
        match self {
            Self::User => 0,
            Self::Migration => 1,
            Self::Smart => 2,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::User => "user",
            Self::Smart => "smart",
            Self::Migration => "migration",
        }
    }

    pub fn parse(value: &str) -> Option<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "user" | "manual" | "" => Some(Self::User),
            "smart" | "auto" => Some(Self::Smart),
            "migration" | "migrated" | "legacy" => Some(Self::Migration),
            _ => None,
        }
    }
}

/// One individual route (higher priority than the global route).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Route {
    pub id: String,
    pub enabled: bool,
    pub target: RouteTarget,
    pub strategy: RouteStrategy,
    /// Lower value wins conflicts.
    pub priority: i32,
    /// Pinned by the user; automatic selection never overwrites it.
    pub pinned: bool,
    pub source: RouteSource,
    pub revision: u32,
}

impl Default for Route {
    fn default() -> Self {
        Self {
            id: String::new(),
            enabled: true,
            target: RouteTarget::default(),
            strategy: RouteStrategy::default(),
            priority: 100,
            pinned: false,
            source: RouteSource::User,
            revision: default_revision(),
        }
    }
}

/// Route used for everything not covered by an individual route.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct GlobalRoute {
    pub strategy: RouteStrategy,
    /// Manual selection; automatic selection never overwrites it.
    pub manual: bool,
    pub exclude_hosts: Vec<String>,
    pub exclude_ips: Vec<String>,
    pub revision: u32,
}

impl Default for GlobalRoute {
    fn default() -> Self {
        Self {
            strategy: RouteStrategy::default(),
            manual: false,
            exclude_hosts: Vec::new(),
            exclude_ips: Vec::new(),
            revision: default_revision(),
        }
    }
}

/// How a service selects its effective route in the UI.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum ServiceRoutingMode {
    /// Automatic selection: the app picks a strategy and never overwrites
    /// user/pinned routes.
    #[default]
    Auto,
    /// Use the shared/general application route.
    General,
    /// Use an individual route with its own strategy.
    Own,
}

impl ServiceRoutingMode {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Auto => "auto",
            Self::General => "general",
            Self::Own => "own",
        }
    }
}

/// Stored service routing selection.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ServiceModeEntry {
    pub mode: ServiceRoutingMode,
    pub strategy_id: String,
    pub sections: Vec<String>,
}

/// User override for a service's domain/IP set.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ServiceRuleOverride {
    pub service_id: String,
    pub added_domains: Vec<String>,
    pub removed_domains: Vec<String>,
    pub added_ips: Vec<String>,
    pub removed_ips: Vec<String>,
    pub strategy: Option<RouteStrategy>,
    pub priority: Option<i32>,
}

/// Versioned routing configuration stored in `settings.json` (via migration
/// from legacy `routing_rules` until the API switches persistence).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct RoutingConfig {
    pub schema_version: u32,
    pub revision: u64,
    pub global: GlobalRoute,
    pub routes: Vec<Route>,
    pub overrides: Vec<ServiceRuleOverride>,
    pub selected_service_ids: Vec<String>,
    /// Per-service routing mode selections (Auto / General / Own).
    pub service_modes: BTreeMap<String, ServiceModeEntry>,
}

impl Default for RoutingConfig {
    fn default() -> Self {
        Self {
            schema_version: ROUTING_SCHEMA_VERSION,
            revision: 0,
            global: GlobalRoute::default(),
            routes: Vec::new(),
            overrides: Vec::new(),
            selected_service_ids: Vec::new(),
            service_modes: BTreeMap::new(),
        }
    }
}

/// Periodic/startup check schedule.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct CheckSchedule {
    pub run_on_startup: bool,
    pub periodic_enabled: bool,
    pub interval_minutes: u32,
}

impl Default for CheckSchedule {
    fn default() -> Self {
        Self {
            run_on_startup: true,
            periodic_enabled: true,
            interval_minutes: 60,
        }
    }
}

/// Anti-flap thresholds (centralised, configurable).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct AntiFlapPolicy {
    /// Minimum coverage improvement (fraction, 0.05 = 5%).
    pub coverage_margin: f64,
    /// Minimum average latency improvement in milliseconds.
    pub latency_margin_ms: f64,
    /// Consecutive stable observations needed before a switch is proposed.
    pub required_stable_observations: u32,
    /// Consecutive failures considered degradation.
    pub failure_threshold: u32,
    /// Minimum interval between automatic proposals, seconds.
    pub min_switch_interval_secs: u64,
    /// Settle window after applying a configuration, seconds.
    pub settle_window_secs: u64,
}

impl Default for AntiFlapPolicy {
    fn default() -> Self {
        Self {
            coverage_margin: 0.05,
            latency_margin_ms: 50.0,
            required_stable_observations: 2,
            failure_threshold: 3,
            min_switch_interval_secs: 1800,
            settle_window_secs: 300,
        }
    }
}

/// Retention of `data/routing_history.json`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct HistoryRetention {
    pub max_age_days: u32,
    pub max_entries: usize,
}

impl Default for HistoryRetention {
    fn default() -> Self {
        Self {
            max_age_days: 30,
            max_entries: 1000,
        }
    }
}

/// Centralised behaviour settings for routing.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct RoutingSettings {
    /// Automatically apply safe proposal improvements (pinned/user rules are
    /// never overwritten). Can be disabled in Advanced Settings.
    pub auto_apply: bool,
    /// Periodic optimization can be disabled independently from availability
    /// checks.
    pub periodic_optimization_enabled: bool,
    pub schedule: CheckSchedule,
    pub policy: AntiFlapPolicy,
    pub history: HistoryRetention,
}

impl Default for RoutingSettings {
    fn default() -> Self {
        Self {
            auto_apply: true,
            periodic_optimization_enabled: true,
            schedule: CheckSchedule::default(),
            policy: AntiFlapPolicy::default(),
            history: HistoryRetention::default(),
        }
    }
}

/// Capabilities advertised to clients (VPN is reserved, not implemented).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RoutingCapabilities {
    pub zapret: bool,
    pub direct: bool,
    pub vpn: bool,
    pub autoselect: bool,
    pub import_export: bool,
    pub schedule: bool,
}

impl Default for RoutingCapabilities {
    fn default() -> Self {
        Self {
            zapret: true,
            direct: true,
            vpn: false,
            autoselect: true,
            import_export: true,
            schedule: true,
        }
    }
}

impl RoutingConfig {
    /// Convert one legacy `RoutingRule` into a typed route.
    pub fn route_from_legacy(rule: &RoutingRule) -> Route {
        let source = if rule.id.starts_with("smart-") {
            RouteSource::Smart
        } else {
            RouteSource::User
        };
        Route {
            id: rule.id.clone(),
            enabled: rule.enabled,
            target: RouteTarget::Domains {
                hostlist: rule.hostlist.clone(),
            },
            strategy: RouteStrategy::zapret(rule.strategy_id.clone(), rule.sections.clone()),
            priority: 100,
            pinned: false,
            source,
            revision: default_revision(),
        }
    }

    /// Convert a route back to the legacy mapping understood by the current
    /// Python UI (`routing_rules`). Routes without domain targets or with
    /// non-Zapret strategies cannot be represented and are omitted.
    pub fn route_to_legacy(route: &Route) -> Option<serde_json::Value> {
        let (RouteTarget::Domains { hostlist }
        | RouteTarget::ServiceWithExtra {
            extra_hosts: hostlist,
            ..
        }) = &route.target
        else {
            return None;
        };
        let RouteStrategy::Zapret {
            strategy_id,
            sections,
        } = &route.strategy
        else {
            return None;
        };
        Some(serde_json::json!({
            "id": route.id,
            "enabled": route.enabled,
            "hostlist": hostlist,
            "strategy_id": strategy_id,
            "sections": sections,
        }))
    }

    pub fn schema_version(&self) -> u32 {
        self.schema_version
    }

    /// Convenience for the default `enabled` field in external JSON.
    pub fn default_enabled() -> bool {
        default_enabled()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_match_the_approved_policy() {
        let settings = RoutingSettings::default();
        assert!(settings.auto_apply);
        assert!(settings.periodic_optimization_enabled);
        assert!(settings.schedule.run_on_startup);
        assert!(settings.schedule.periodic_enabled);
        assert_eq!(settings.schedule.interval_minutes, 60);
        assert_eq!(settings.history.max_age_days, 30);
        assert_eq!(settings.history.max_entries, 1000);
        let policy = settings.policy;
        assert!((policy.coverage_margin - 0.05).abs() < f64::EPSILON);
        assert_eq!(policy.latency_margin_ms, 50.0);
        assert_eq!(policy.required_stable_observations, 2);
        assert_eq!(policy.failure_threshold, 3);
        assert_eq!(policy.min_switch_interval_secs, 1800);
        assert_eq!(policy.settle_window_secs, 300);
        assert!(!RoutingCapabilities::default().vpn);
    }

    #[test]
    fn typed_config_round_trips_through_serde() {
        let config = RoutingConfig {
            revision: 4,
            global: GlobalRoute {
                strategy: RouteStrategy::zapret("base|general.bat", vec!["tcp:443".into()]),
                manual: true,
                ..GlobalRoute::default()
            },
            routes: vec![Route {
                id: "dns".into(),
                target: RouteTarget::Addresses {
                    ips: vec!["10.0.0.0/24".into()],
                },
                strategy: RouteStrategy::Direct,
                priority: 10,
                pinned: true,
                source: RouteSource::Migration,
                ..Route::default()
            }],
            ..RoutingConfig::default()
        };
        let text = serde_json::to_string(&config).unwrap();
        let decoded: RoutingConfig = serde_json::from_str(&text).unwrap();
        assert_eq!(decoded, config);
        assert_eq!(decoded.schema_version, ROUTING_SCHEMA_VERSION);
        assert!(decoded.global.manual);
        assert!(decoded.routes[0].pinned);
        assert_eq!(decoded.routes[0].source, RouteSource::Migration);
        assert!(matches!(decoded.routes[0].strategy, RouteStrategy::Direct));
    }

    #[test]
    fn vpn_route_is_marked_as_reserved() {
        let strategy = RouteStrategy::Vpn {
            profile_id: "wg0".into(),
        };
        assert!(strategy.is_reserved());
        assert!(!strategy.is_direct());
        assert_eq!(strategy.strategy_id(), None);
    }

    #[test]
    fn route_source_parses_known_aliases() {
        assert_eq!(RouteSource::parse("manual"), Some(RouteSource::User));
        assert_eq!(RouteSource::parse("smart"), Some(RouteSource::Smart));
        assert_eq!(RouteSource::parse("legacy"), Some(RouteSource::Migration));
        assert_eq!(RouteSource::parse("other"), None);
    }
}
