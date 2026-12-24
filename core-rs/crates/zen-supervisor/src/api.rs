//! Routing API v1 service implementation and async operation management.
//!
//! `RoutingService` owns the typed configuration persistence in
//! `settings.json`, the history file and the operation registry. Long-running
//! checks/auto-selection run on worker threads holding an
//! `Arc<Mutex<Supervisor>>`; status and cancellation are served from the
//! operation registry without locking the engine.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use zen_api::*;
use zen_core::components::ZAPRET;
use zen_core::diagnostics::convert_test_target;
use zen_core::paths::AppPaths;
use zen_core::routing::catalog::{ServiceCatalog, catalog_checksum, sha256_hex};
use zen_core::routing::history::{
    HistoryAction, HistoryStore, RoutingHistoryEntry, StableSnapshot,
};
use zen_core::routing::legacy::config_from_settings_values;
use zen_core::routing::model::{
    AntiFlapPolicy, ROUTING_SCHEMA_VERSION, Route, RouteSource, RouteStrategy, RouteTarget,
    RoutingConfig, RoutingSettings, ServiceModeEntry, ServiceRoutingMode,
};
use zen_core::routing::policy::StabilityState;
use zen_core::routing::proposal::{self, merge_smart_routes};
use zen_core::routing::resolve::resolve;
use zen_core::smart_select::{SmartRoute, SmartSelection, StrategyScan as CoreStrategyScan};
use zen_core::{routing, strategy};

use crate::diagnostics::DiagnosticEvent;
use crate::protocol::ActionError;
use crate::supervisor::Supervisor;

pub type EventSink = Arc<dyn Fn(ApiEvent) + Send + Sync>;

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64)
        .unwrap_or(0)
}

fn map_error(error: impl ToString) -> ApiError {
    ApiError::new(ApiErrorCode::Internal, error.to_string())
}

fn api_lock(supervisor: &Arc<Mutex<Supervisor>>) -> Result<MutexGuard<'_, Supervisor>, ApiError> {
    supervisor
        .lock()
        .map_err(|_| ApiError::new(ApiErrorCode::Internal, "supervisor lock is poisoned"))
}

fn string_vec(value: Option<&Value>) -> Vec<String> {
    value
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(|item| item.as_str().map(str::to_string))
                .collect()
        })
        .unwrap_or_default()
}

fn u32_field(value: &Value, key: &str) -> u32 {
    value
        .get(key)
        .and_then(Value::as_u64)
        .unwrap_or(0)
        .min(u64::from(u32::MAX)) as u32
}

fn route_to_view(route: &Route) -> RouteRuleView {
    let (hostlist, service_id) = match &route.target {
        RouteTarget::Domains { hostlist } => (hostlist.clone(), String::new()),
        RouteTarget::ServiceWithExtra {
            service_id,
            extra_hosts,
        } => (extra_hosts.clone(), service_id.clone()),
        RouteTarget::Service { service_id } => (Vec::new(), service_id.clone()),
        RouteTarget::Addresses { .. } => (Vec::new(), String::new()),
    };
    RouteRuleView {
        id: route.id.clone(),
        enabled: route.enabled,
        hostlist,
        service_id,
        strategy: route.strategy.clone(),
        priority: route.priority,
        pinned: route.pinned,
        source: route.source,
    }
}

fn view_to_route(view: &RouteRuleView, revision: u32) -> Route {
    let service_id = view.service_id.trim();
    let target = if service_id.is_empty() {
        RouteTarget::Domains {
            hostlist: view.hostlist.clone(),
        }
    } else if view.hostlist.is_empty() {
        RouteTarget::Service {
            service_id: service_id.to_string(),
        }
    } else {
        RouteTarget::ServiceWithExtra {
            service_id: service_id.to_string(),
            extra_hosts: view.hostlist.clone(),
        }
    };
    Route {
        id: view.id.clone(),
        enabled: view.enabled,
        target,
        strategy: view.strategy.clone(),
        priority: view.priority,
        pinned: view.pinned,
        source: view.source,
        revision,
    }
}

fn config_view(config: &RoutingConfig, settings: &RoutingSettings) -> RoutingConfigView {
    RoutingConfigView {
        schema_version: config.schema_version,
        revision: config.revision,
        global: GlobalRouteView::from(&config.global),
        rules: config.routes.iter().map(route_to_view).collect(),
        selected_service_ids: config.selected_service_ids.clone(),
        service_modes: config.service_modes.clone(),
        settings: settings.clone(),
    }
}

fn service_part_view(part: &zen_core::routing::catalog::ServicePart) -> ServicePartView {
    ServicePartView {
        id: part.id.clone(),
        name: part.name.clone(),
        kind: match part.kind {
            zen_core::routing::catalog::PartKind::Domain => "domain".into(),
            zen_core::routing::catalog::PartKind::Address => "address".into(),
            zen_core::routing::catalog::PartKind::Mixed => "mixed".into(),
        },
        domains: part
            .domains
            .iter()
            .chain(part.google_domains.iter())
            .cloned()
            .collect(),
        ips: part.ips.clone(),
        test_targets: part
            .test_targets
            .iter()
            .map(|target| CheckTarget {
                name: target.name.clone(),
                url: target.url.clone(),
            })
            .collect(),
    }
}

fn service_view(service: &zen_core::routing::catalog::Service, selected: &[String]) -> ServiceView {
    ServiceView {
        id: service.id.clone(),
        name: service.name.clone(),
        group: service.group.clone(),
        icon: service.icon.clone(),
        always_apply: service.always_apply,
        selected: selected.iter().any(|id| id == &service.id),
        parts: service.parts.iter().map(service_part_view).collect(),
    }
}

fn load_catalog(paths: &AppPaths) -> ServiceCatalog {
    let base = ServiceCatalog::embedded();
    let user_path = ServiceCatalog::user_layer_path(&paths.data_dir);
    let user = ServiceCatalog::load_user_layer(&user_path).unwrap_or_default();
    let mut catalog = ServiceCatalog::merge_with_user_layer(&base, &user);
    zen_core::routing::catalog::merge_installed_mod_services(&mut catalog, paths);
    catalog
}

/// Build strategy views and the `id -> argv` map used for validation/resolution.
fn strategy_views(supervisor: &Supervisor) -> (Vec<StrategyView>, HashMap<String, Vec<String>>) {
    let options = supervisor.general_options_payload();
    let mut views = Vec::new();
    let mut registry = HashMap::new();
    for option in options {
        let id = option
            .get("id")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        let name = option
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        let bundle = option
            .get("bundle")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string();
        let path = PathBuf::from(
            option
                .get("path")
                .and_then(Value::as_str)
                .unwrap_or_default(),
        );
        let available = path.is_file();
        let mut sections = Vec::new();
        if available {
            let text = std::fs::read_to_string(&path).ok();
            if let Some(text) = text {
                let dir = path.parent().unwrap_or_else(|| std::path::Path::new(""));
                let mut vars: HashMap<String, String> = HashMap::new();
                let sep = std::path::MAIN_SEPARATOR;
                vars.insert("%~dp0".into(), format!("{}{sep}", dir.display()));
                vars.insert("%CD%".into(), dir.display().to_string());
                vars.insert(
                    "%BIN%".into(),
                    format!("{}{sep}", dir.join("bin").display()),
                );
                vars.insert(
                    "%LISTS%".into(),
                    format!("{}{sep}", dir.join("lists").display()),
                );
                vars.insert(
                    "%LUA%".into(),
                    format!("{}{sep}", dir.join("lua").display()),
                );
                if let Some(command) = strategy::parse_strategy_text(&text, &vars) {
                    sections = routing::strategy_sections(&command.argv);
                    registry.insert(id.clone(), command.argv);
                }
            }
        }
        views.push(StrategyView {
            id,
            name,
            bundle,
            sections,
            available,
        });
    }
    (views, registry)
}

/// Load the canonical typed config from settings, migrating legacy
/// `routing_rules` when the Python UI edited them.
fn sync_config(supervisor: &mut Supervisor) -> Result<RoutingConfig, ApiError> {
    supervisor.reload_settings().map_err(map_error)?;
    let settings = supervisor.settings.get().clone();
    let values = supervisor.settings.values().clone();
    let typed = values
        .get("routing_config")
        .filter(|value| !value.is_null())
        .and_then(|value| serde_json::from_value::<RoutingConfig>(value.clone()).ok());
    let mut config = match typed {
        Some(mut config) => {
            // The typed configuration is authoritative. Legacy `routing_rules`
            // are only used for the initial migration when no typed config
            // exists, so typed-only fields (service targets, overrides, pinned,
            // priority, source, service modes) are never discarded.
            if config.selected_service_ids != settings.selected_service_ids {
                config.selected_service_ids = settings.selected_service_ids.clone();
            }
            if !config.global.manual {
                let selected = settings.selected_zapret_general.trim();
                if !selected.is_empty() {
                    let current = config.global.strategy.strategy_id().unwrap_or_default();
                    if current != selected
                        && !matches!(
                            config.global.strategy,
                            RouteStrategy::Direct | RouteStrategy::Vpn { .. }
                        )
                    {
                        let sections = config.global.strategy.sections().to_vec();
                        config.global.strategy = RouteStrategy::zapret(selected, sections);
                    }
                }
            }
            if settings.routing_revision > config.revision {
                config.revision = settings.routing_revision;
            }
            config
        }
        None => config_from_settings_values(&values),
    };
    config.schema_version = ROUTING_SCHEMA_VERSION;
    Ok(config)
}

fn persist_config(
    supervisor: &mut Supervisor,
    config: &RoutingConfig,
    settings_override: Option<&RoutingSettings>,
) -> Result<(), ApiError> {
    let serialized = serde_json::to_value(config).map_err(map_error)?;
    // Project the *resolved* typed routes into the legacy engine-facing rule
    // list. `route_to_legacy` alone drops `Service`, `ServiceWithExtra` and
    // override-expanded targets, so pinned/Own routes never reached nfqws.
    let (_, strategies) = strategy_views(supervisor);
    let catalog = load_catalog(&supervisor.paths);
    let resolved = resolve(config, Some(&strategies), Some(&catalog));
    let legacy = Value::Array(
        resolved
            .routes
            .iter()
            .filter_map(|route| {
                if route.domains.is_empty() && route.ips.is_empty() {
                    return None;
                }
                let RouteStrategy::Zapret {
                    strategy_id,
                    sections,
                } = &route.strategy
                else {
                    return None;
                };
                if strategy_id.trim().is_empty() {
                    return None;
                }
                let mut mapping = json!({
                    "id": route.route_id,
                    "enabled": true,
                    "hostlist": route.domains,
                    "strategy_id": strategy_id,
                    "sections": sections,
                });
                if !route.ips.is_empty() {
                    mapping["ips"] = json!(route.ips);
                }
                Some(mapping)
            })
            .collect(),
    );
    let selected = match &config.global.strategy {
        RouteStrategy::Zapret { strategy_id, .. } if !strategy_id.is_empty() => {
            Some(strategy_id.clone())
        }
        _ => None,
    };
    let services = config.selected_service_ids.clone();
    let revision = config.revision;
    let settings_override = settings_override.cloned();
    supervisor
        .settings
        .update(|settings| {
            settings.routing_config = serialized.clone();
            settings.routing_rules = legacy.as_array().cloned().unwrap_or_default();
            if let Some(selected) = &selected {
                settings.selected_zapret_general = selected.clone();
            }
            settings.selected_service_ids = services.clone();
            settings.routing_revision = revision;
            if let Some(routing_settings) = &settings_override {
                settings.routing_settings = routing_settings.clone();
            }
        })
        .map_err(map_error)?;
    Ok(())
}

#[derive(Debug, Clone)]
struct OperationEntry {
    snapshot: OperationSnapshot,
    cancel: Arc<AtomicBool>,
    background: bool,
    seq: u64,
}

#[derive(Debug, Clone)]
struct AutoApplyRequest {
    rules: Vec<RouteRuleView>,
    base_strategy_id: Option<String>,
}

/// Thread-safe registry of async operations (status/cancel do not lock the
/// supervisor).
pub struct OperationManager {
    next: AtomicU64,
    inner: Mutex<HashMap<String, OperationEntry>>,
}

impl Default for OperationManager {
    fn default() -> Self {
        Self::new()
    }
}

impl OperationManager {
    pub fn new() -> Self {
        Self {
            next: AtomicU64::new(1),
            inner: Mutex::new(HashMap::new()),
        }
    }

    #[cfg(test)]
    fn create(&self, kind: OperationKind) -> (OperationSnapshot, Arc<AtomicBool>) {
        self.create_with_origin(kind, false)
    }

    fn create_with_origin(
        &self,
        kind: OperationKind,
        background: bool,
    ) -> (OperationSnapshot, Arc<AtomicBool>) {
        let number = self.next.fetch_add(1, Ordering::Relaxed);
        let id = format!("op-{number}");
        let cancel = Arc::new(AtomicBool::new(false));
        let snapshot = OperationSnapshot {
            operation_id: id.clone(),
            kind,
            state: OperationState::Running,
            progress: None,
            result: None,
            error: None,
            started_at_unix_ms: now_ms(),
            finished_at_unix_ms: None,
        };
        let mut inner = self.inner.lock().unwrap_or_else(|error| error.into_inner());
        inner.insert(
            id,
            OperationEntry {
                snapshot: snapshot.clone(),
                cancel: Arc::clone(&cancel),
                background,
                seq: 0,
            },
        );
        (snapshot, cancel)
    }

    fn update_progress(&self, id: &str, progress: OperationProgress) -> Option<u64> {
        let mut inner = self.inner.lock().unwrap_or_else(|error| error.into_inner());
        let entry = inner.get_mut(id)?;
        if entry.snapshot.state != OperationState::Running {
            return None;
        }
        entry.seq = entry.seq.saturating_add(1);
        entry.snapshot.progress = Some(progress);
        Some(entry.seq)
    }

    fn finish(
        &self,
        id: &str,
        state: OperationState,
        result: Option<OperationResult>,
        error: Option<ApiError>,
    ) -> Option<OperationSnapshot> {
        let mut inner = self.inner.lock().unwrap_or_else(|error| error.into_inner());
        let entry = inner.get_mut(id)?;
        // A late result must never overwrite an already finished operation.
        if entry.snapshot.state != OperationState::Running {
            return None;
        }
        entry.snapshot.state = state;
        entry.snapshot.result = result;
        entry.snapshot.error = error;
        entry.snapshot.finished_at_unix_ms = Some(now_ms());
        Some(entry.snapshot.clone())
    }

    pub fn get(&self, id: &str) -> Option<OperationSnapshot> {
        let inner = self.inner.lock().unwrap_or_else(|error| error.into_inner());
        inner.get(id).map(|entry| entry.snapshot.clone())
    }

    fn cancel(&self, id: &str) -> Result<OperationHandle, ApiError> {
        let inner = self.inner.lock().unwrap_or_else(|error| error.into_inner());
        let Some(entry) = inner.get(id) else {
            return Err(ApiError::new(
                ApiErrorCode::OperationNotFound,
                format!("operation {id:?} was not found"),
            ));
        };
        if entry.snapshot.state != OperationState::Running {
            return Err(ApiError::new(
                ApiErrorCode::OperationAlreadyFinished,
                format!("operation {id:?} has already finished"),
            ));
        }
        entry.cancel.store(true, Ordering::Relaxed);
        Ok(OperationHandle {
            operation_id: entry.snapshot.operation_id.clone(),
            kind: entry.snapshot.kind,
            state: entry.snapshot.state,
        })
    }

    pub fn cancel_background(&self) -> usize {
        let inner = self.inner.lock().unwrap_or_else(|error| error.into_inner());
        let mut cancelled = 0usize;
        for entry in inner.values() {
            if entry.background
                && entry.snapshot.state == OperationState::Running
                && !entry.cancel.swap(true, Ordering::Relaxed)
            {
                cancelled += 1;
            }
        }
        cancelled
    }

    pub fn active(&self) -> Option<OperationHandle> {
        self.running().into_iter().next()
    }

    pub fn running(&self) -> Vec<OperationHandle> {
        let inner = self.inner.lock().unwrap_or_else(|error| error.into_inner());
        inner
            .values()
            .filter(|entry| entry.snapshot.state == OperationState::Running)
            .map(|entry| OperationHandle {
                operation_id: entry.snapshot.operation_id.clone(),
                kind: entry.snapshot.kind,
                state: entry.snapshot.state,
            })
            .collect()
    }
}

fn publish_progress(
    operations: &OperationManager,
    sink: &Option<EventSink>,
    id: &str,
    progress: OperationProgress,
) {
    let data = serde_json::to_value(&progress).unwrap_or(Value::Null);
    if let Some(seq) = operations.update_progress(id, progress) {
        if let Some(sink) = sink {
            sink(
                ApiEvent::operation("operation.progress", id)
                    .with_seq(seq)
                    .with_data(data),
            );
        }
    }
}

fn publish_finish(
    operations: &OperationManager,
    sink: &Option<EventSink>,
    id: &str,
    state: OperationState,
    result: Option<OperationResult>,
    error: Option<ApiError>,
) {
    let result_data = result
        .as_ref()
        .and_then(|value| serde_json::to_value(value).ok());
    let error_data = error
        .as_ref()
        .and_then(|value| serde_json::to_value(value).ok());
    if operations.finish(id, state, result, error).is_none() {
        return;
    }
    let (event, data) = match state {
        OperationState::Succeeded => ("operation.completed", result_data.unwrap_or(Value::Null)),
        OperationState::Failed => ("operation.failed", error_data.unwrap_or(Value::Null)),
        OperationState::Cancelled => ("operation.cancelled", result_data.unwrap_or(Value::Null)),
        OperationState::Running => return,
    };
    if let Some(sink) = sink {
        sink(ApiEvent::operation(event, id).with_data(data));
    }
}

fn parse_check_result(value: &Value, fallback_strategy: &str) -> CheckResult {
    let strategy_id = value
        .get("id")
        .and_then(Value::as_str)
        .filter(|id| !id.is_empty())
        .unwrap_or(fallback_strategy)
        .to_string();
    CheckResult {
        status: value
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or("error")
            .to_string(),
        strategy_id,
        passed_targets: u32_field(value, "passed_targets"),
        total_targets: u32_field(value, "total_targets"),
        failed_targets: string_vec(value.get("failed_targets")),
        blocked_targets: string_vec(value.get("blocked_targets")),
        skipped_targets: string_vec(value.get("skipped_targets")),
        effective_route: value
            .get("effective_route")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        checked_at_unix_ms: None,
        issues: Vec::new(),
    }
}

fn scan_view_from_row(row: &Value) -> StrategyScanView {
    let latencies = row
        .get("latency_ms")
        .and_then(Value::as_object)
        .map(|object| {
            object
                .iter()
                .filter_map(|(key, value)| value.as_f64().map(|number| (key.clone(), number)))
                .collect::<BTreeMap<_, _>>()
        })
        .unwrap_or_default();
    StrategyScanView {
        strategy_id: row
            .get("id")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        status: row
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        error: row
            .get("error")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        covered: string_vec(row.get("covered")),
        covered_count: row
            .get("covered_count")
            .and_then(Value::as_u64)
            .unwrap_or(0) as usize,
        average_latency_ms: row.get("average_latency_ms").and_then(Value::as_f64),
        latencies,
    }
}

fn autoselect_result_from_json(value: &Value) -> AutoselectResult {
    let rules = value
        .get("rules")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(|item| {
                    let id = item.get("id")?.as_str()?.to_string();
                    let strategy_id = item
                        .get("strategy_id")
                        .and_then(Value::as_str)
                        .unwrap_or_default()
                        .to_string();
                    Some(RouteRuleView {
                        id,
                        enabled: item.get("enabled").and_then(Value::as_bool).unwrap_or(true),
                        hostlist: string_vec(item.get("hostlist")),
                        service_id: String::new(),
                        strategy: RouteStrategy::zapret(
                            strategy_id,
                            string_vec(item.get("sections")),
                        ),
                        priority: 100,
                        pinned: false,
                        source: RouteSource::Smart,
                    })
                })
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();
    let scans = value
        .get("matrix")
        .and_then(Value::as_array)
        .map(|items| items.iter().map(scan_view_from_row).collect())
        .unwrap_or_default();
    let mut status = value
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or("error")
        .to_string();
    let error_message = value.get("error").and_then(Value::as_str).unwrap_or("");
    if status == "error"
        && (error_message.starts_with("No strategies available")
            || error_message.starts_with("No routable domains"))
    {
        status = "no_working_strategy".into();
    }
    AutoselectResult {
        status,
        cancelled: value
            .get("cancelled")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        base_strategy_id: value
            .get("base_strategy_id")
            .and_then(Value::as_str)
            .map(str::to_string),
        base_name: value
            .get("base_name")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        base_bundle: value
            .get("base_bundle")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        base_covered: string_vec(value.get("base_covered")),
        rules,
        uncovered: string_vec(value.get("uncovered")),
        domains: string_vec(value.get("domains")),
        scanned: string_vec(value.get("scanned")),
        strategies_total: u32_field(value, "strategies_total"),
        covered_count: u32_field(value, "covered_count"),
        domains_count: u32_field(value, "domains_count"),
        average_latency_ms: value.get("average_latency_ms").and_then(Value::as_f64),
        ipset_mode: value
            .get("ipset_mode")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        game_filter_mode: value
            .get("game_mode")
            .or_else(|| value.get("game_filter_mode"))
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        scans,
        reasons: Vec::new(),
        proposal: None,
    }
}

fn api_proposal_from_core(proposal: &proposal::AutoselectProposal) -> AutoselectProposal {
    AutoselectProposal {
        base_strategy_id: proposal.base_strategy_id.clone(),
        base_strategy_changed: proposal.base_strategy_changed,
        proposed_rules: proposal.proposed_rules.iter().map(route_to_view).collect(),
        preserved_rules: proposal.preserved_rules.iter().map(route_to_view).collect(),
        diff: ProposalDiff {
            added: proposal.diff.added.iter().map(route_to_view).collect(),
            changed: proposal
                .diff
                .changed
                .iter()
                .map(|change| RouteRuleDiff {
                    before: route_to_view(&change.before),
                    after: route_to_view(&change.after),
                })
                .collect(),
            removed: proposal.diff.removed.iter().map(route_to_view).collect(),
            global_changed: proposal.diff.global_changed,
            warnings: proposal.diff.warnings.clone(),
        },
        uncovered: proposal
            .uncovered
            .iter()
            .map(|item| UncoveredService {
                service_id: item.service_id.clone(),
                part_id: item.part_id.clone(),
                domains: item.domains.clone(),
                reason: item.reason.clone(),
                suggestion: item.suggestion.clone(),
            })
            .collect(),
        reasons: proposal.reasons.clone(),
        ready: proposal.ready,
        degraded: proposal.degraded,
        candidate_observations: proposal.candidate_observations,
        required_stable_observations: proposal.required_stable_observations,
        signature: proposal.signature.clone(),
    }
}

fn selection_from_result(result: &AutoselectResult) -> SmartSelection {
    SmartSelection {
        status: result.status.clone(),
        cancelled: result.cancelled,
        base_strategy_id: result.base_strategy_id.clone(),
        base_covered: result.base_covered.clone(),
        rules: result
            .rules
            .iter()
            .map(|rule| SmartRoute {
                strategy_id: rule.strategy.strategy_id().unwrap_or_default().to_string(),
                domains: rule.hostlist.clone(),
                average_latency: None,
            })
            .collect(),
        uncovered: result.uncovered.clone(),
        scanned: result.scanned.clone(),
        average_latency: result.average_latency_ms,
    }
}

fn core_scans_from_views(scans: &[StrategyScanView]) -> Vec<CoreStrategyScan> {
    scans
        .iter()
        .enumerate()
        .map(|(index, scan)| CoreStrategyScan {
            strategy_id: scan.strategy_id.clone(),
            order: index as i64,
            covered: scan.covered.clone(),
            latencies: scan
                .latencies
                .iter()
                .map(|(domain, value)| (domain.clone(), json!(value)))
                .collect(),
            status: scan.status.clone(),
            error: scan.error.clone(),
        })
        .collect()
}

fn targets_from_params(targets: Option<&Vec<CheckTarget>>) -> Option<Vec<Value>> {
    targets.map(|targets| {
        targets
            .iter()
            .map(|target| convert_test_target(&target.name, &target.url))
            .collect()
    })
}

fn diff_configs(current: &RoutingConfig, next: &RoutingConfig) -> ProposalDiff {
    let current_views: HashMap<String, RouteRuleView> = current
        .routes
        .iter()
        .map(route_to_view)
        .map(|view| (view.id.clone(), view))
        .collect();
    let next_views: HashMap<String, RouteRuleView> = next
        .routes
        .iter()
        .map(route_to_view)
        .map(|view| (view.id.clone(), view))
        .collect();
    let mut added = Vec::new();
    let mut changed = Vec::new();
    let mut removed = Vec::new();
    for (id, after) in &next_views {
        match current_views.get(id) {
            None => added.push(after.clone()),
            Some(before) if before != after => changed.push(RouteRuleDiff {
                before: before.clone(),
                after: after.clone(),
            }),
            _ => {}
        }
    }
    for (id, before) in &current_views {
        if !next_views.contains_key(id) {
            removed.push(before.clone());
        }
    }
    added.sort_by(|left, right| left.id.cmp(&right.id));
    removed.sort_by(|left, right| left.id.cmp(&right.id));
    changed.sort_by(|left, right| left.before.id.cmp(&right.before.id));
    ProposalDiff {
        added,
        changed,
        removed,
        global_changed: GlobalRouteView::from(&current.global)
            != GlobalRouteView::from(&next.global),
        warnings: Vec::new(),
    }
}

fn proposed_catalog_merge(document: &ServiceCatalog) -> ServiceCatalog {
    ServiceCatalog::merge_with_user_layer(&ServiceCatalog::embedded(), document)
}

fn catalog_diff(current: &ServiceCatalog, next: &ServiceCatalog) -> CatalogDiff {
    let current_map: HashMap<&str, &zen_core::routing::catalog::Service> = current
        .services
        .iter()
        .map(|service| (service.id.as_str(), service))
        .collect();
    let next_map: HashMap<&str, &zen_core::routing::catalog::Service> = next
        .services
        .iter()
        .map(|service| (service.id.as_str(), service))
        .collect();
    let mut diff = CatalogDiff::default();
    for (id, service) in &next_map {
        match current_map.get(id) {
            None => diff.added.push((*id).to_string()),
            Some(before) if *before != *service => diff.changed.push((*id).to_string()),
            _ => {}
        }
    }
    for id in current_map.keys() {
        if !next_map.contains_key(id) {
            diff.removed.push((*id).to_string());
        }
    }
    diff.added.sort();
    diff.changed.sort();
    diff.removed.sort();
    diff
}

fn issue_error(message: impl Into<String>) -> RoutingIssue {
    RoutingIssue {
        rule_id: String::new(),
        code: "validation".into(),
        message: message.into(),
        level: "error".into(),
        index: -1,
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct SchedulerState {
    #[serde(default)]
    startup_checked: bool,
    #[serde(default)]
    last_check_ms: Option<u64>,
    #[serde(default)]
    pending_recheck: bool,
}

/// Routing API v1 implementation.
pub struct RoutingService {
    supervisor: Arc<Mutex<Supervisor>>,
    paths: AppPaths,
    operations: Arc<OperationManager>,
    event_sink: Option<EventSink>,
    stability: Arc<Mutex<StabilityState>>,
    stability_path: PathBuf,
    scheduler_path: PathBuf,
    startup_checked: bool,
    last_check_ms: Option<u64>,
    last_settings_reload_ms: u64,
    background_operation: bool,
    pending_auto_apply: Arc<Mutex<Option<AutoApplyRequest>>>,
    pending_recheck: Arc<AtomicBool>,
}

impl RoutingService {
    pub fn new(supervisor: Arc<Mutex<Supervisor>>, event_sink: Option<EventSink>) -> Self {
        let paths = {
            let guard = supervisor.lock().unwrap_or_else(|error| error.into_inner());
            guard.paths.clone()
        };
        let stability_path = StabilityState::path_in(&paths.data_dir);
        let stability = StabilityState::load(&stability_path).unwrap_or_default();
        let scheduler_path = paths.data_dir.join("routing_scheduler.json");
        let scheduler = std::fs::read_to_string(&scheduler_path)
            .ok()
            .and_then(|text| {
                serde_json::from_str::<SchedulerState>(text.trim_start_matches('\u{feff}')).ok()
            })
            .unwrap_or_default();
        Self {
            supervisor,
            paths,
            operations: Arc::new(OperationManager::new()),
            event_sink,
            stability: Arc::new(Mutex::new(stability)),
            stability_path,
            scheduler_path,
            startup_checked: scheduler.startup_checked,
            last_check_ms: scheduler.last_check_ms,
            last_settings_reload_ms: 0,
            background_operation: false,
            pending_auto_apply: Arc::new(Mutex::new(None)),
            pending_recheck: Arc::new(AtomicBool::new(scheduler.pending_recheck)),
        }
    }

    fn save_scheduler_state(&self) {
        let state = SchedulerState {
            startup_checked: self.startup_checked,
            last_check_ms: self.last_check_ms,
            pending_recheck: self.pending_recheck.load(Ordering::Relaxed),
        };
        if let Ok(text) = serde_json::to_string_pretty(&state) {
            let _ = std::fs::write(&self.scheduler_path, format!("{text}\n"));
        }
    }

    pub fn operations(&self) -> Arc<OperationManager> {
        Arc::clone(&self.operations)
    }

    pub fn cancel_background_operations(&self) -> usize {
        self.operations.cancel_background()
    }

    fn emit(&self, event: ApiEvent) {
        if let Some(sink) = &self.event_sink {
            sink(event);
        }
    }

    fn state_from(
        &self,
        supervisor: &Supervisor,
        config: &RoutingConfig,
        catalog: &ServiceCatalog,
    ) -> Result<RoutingState, ApiError> {
        let (_, strategies) = strategy_views(supervisor);
        let resolved = resolve(config, Some(&strategies), Some(catalog));
        let mut issues = resolved.report.errors.clone();
        issues.extend(resolved.report.warnings.clone());
        let settings = supervisor.settings.get().routing_settings.clone();
        let history_path = HistoryStore::path_in(&self.paths.data_dir);
        let last_stable = HistoryStore::open(&history_path)
            .ok()
            .and_then(|store| store.history().last_stable.clone());
        let (last_check_at_unix_ms, degraded) = {
            let state = self
                .stability
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            (state.last_check_at_unix_ms, state.degraded)
        };
        Ok(RoutingState {
            revision: config.revision,
            config: config_view(config, &settings),
            issues,
            engine_running: supervisor.state(ZAPRET).is_running(),
            applied_revision: last_stable.as_ref().map(|item| item.config.revision),
            last_applied_at_unix_ms: last_stable.as_ref().map(|item| item.applied_at),
            last_stable_revision: last_stable.as_ref().map(|item| item.config.revision),
            last_check_at_unix_ms,
            degraded,
            active_operation: self.operations.active(),
            uncovered: Vec::new(),
        })
    }

    #[allow(clippy::too_many_arguments)]
    fn append_history(
        &self,
        supervisor: &Supervisor,
        actor: &str,
        action: HistoryAction,
        summary: String,
        before_revision: u64,
        after_revision: u64,
        details: Value,
    ) -> Result<u64, ApiError> {
        let retention = supervisor.settings.get().routing_settings.history.clone();
        let path = HistoryStore::path_in(&self.paths.data_dir);
        let mut store = HistoryStore::open(&path).map_err(map_error)?;
        let entry = RoutingHistoryEntry {
            at_unix_ms: now_ms(),
            actor: actor.into(),
            action: action.clone(),
            summary: summary.clone(),
            before_revision,
            after_revision,
            details,
            ..RoutingHistoryEntry::default()
        };
        let id = store.append(entry, &retention, None).map_err(map_error)?;
        self.emit(ApiEvent::new(
            "history.appended",
            json!({
                "id": id,
                "actor": actor,
                "action": action,
                "summary": summary,
                "before_revision": before_revision,
                "after_revision": after_revision,
            }),
        ));
        Ok(id)
    }

    #[allow(clippy::too_many_arguments)]
    fn commit_config_locked(
        &self,
        supervisor: &mut Supervisor,
        before: &RoutingConfig,
        next: &RoutingConfig,
        cursor_settings: Option<&RoutingSettings>,
        actor: &str,
        action: HistoryAction,
        summary: &str,
        details: Value,
    ) -> Result<RoutingMutation, ApiError> {
        let (_, strategies) = strategy_views(supervisor);
        let catalog = load_catalog(&self.paths);
        let resolved = resolve(next, Some(&strategies), Some(&catalog));
        if !resolved.report.errors.is_empty() {
            return Err(ApiError::validation_failed(resolved.report.errors));
        }
        let previous_settings = supervisor.settings.get().routing_settings.clone();
        let was_running = supervisor.state(ZAPRET).is_running();
        persist_config(supervisor, next, cursor_settings)?;
        let apply_result: Result<(), ApiError> = (|| {
            if was_running {
                supervisor.stop(ZAPRET).map_err(map_error)?;
            }
            supervisor.rebuild_runtime().map_err(map_error)?;
            if was_running {
                let state = supervisor.start(ZAPRET).map_err(map_error)?;
                if !state.is_running() {
                    return Err(
                        ApiError::new(ApiErrorCode::EngineError, state.last_error).retryable(true)
                    );
                }
            }
            Ok(())
        })();
        if let Err(error) = apply_result {
            let _ = persist_config(supervisor, before, Some(&previous_settings));
            if was_running {
                let _ = supervisor.stop(ZAPRET);
            }
            let _ = supervisor.rebuild_runtime();
            if was_running {
                let _ = supervisor.start(ZAPRET);
            }
            return Err(error);
        }
        let history_path = HistoryStore::path_in(&self.paths.data_dir);
        if let Ok(mut store) = HistoryStore::open(&history_path) {
            let hash = sha256_hex(&serde_json::to_string(next).unwrap_or_default());
            let _ = store.set_last_stable(StableSnapshot {
                config: next.clone(),
                applied_at: now_ms(),
                engine_config_hash: hash,
                healthy_after_apply: true,
            });
        }
        {
            let mut stability = self
                .stability
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            stability.record_applied(now_ms());
            let _ = stability.save(&self.stability_path);
        }
        let history_entry_id = self.append_history(
            supervisor,
            actor,
            action,
            summary.to_string(),
            before.revision,
            next.revision,
            details,
        )?;
        // A changed routing configuration invalidates availability results;
        // the scheduler will recheck once the engine is not running.
        self.pending_recheck.store(true, Ordering::Relaxed);
        self.save_scheduler_state();
        let state = self.state_from(supervisor, next, &catalog)?;
        self.emit(ApiEvent::new(
            "routing.changed",
            json!({ "revision": state.revision, "state": &state }),
        ));
        Ok(RoutingMutation {
            state,
            runtime_rebuilt: true,
            restart_required: false,
            history_entry_id,
        })
    }

    fn mutate<F>(
        &mut self,
        expected_revision: Option<u64>,
        action: HistoryAction,
        summary: impl Into<String>,
        details: Value,
        change: F,
    ) -> Result<RoutingMutation, ApiError>
    where
        F: FnOnce(&mut RoutingConfig) -> Result<(), ApiError>,
    {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let before = sync_config(&mut supervisor)?;
        if let Some(expected) = expected_revision {
            if expected != before.revision {
                return Err(ApiError::new(
                    ApiErrorCode::RevisionConflict,
                    "routing configuration revision changed",
                )
                .with_details(json!({ "current_revision": before.revision })));
            }
        }
        let mut next = before.clone();
        change(&mut next)?;
        next.schema_version = ROUTING_SCHEMA_VERSION;
        next.revision = before.revision.saturating_add(1);
        self.commit_config_locked(
            &mut supervisor,
            &before,
            &next,
            None,
            "user",
            action,
            &summary.into(),
            details,
        )
    }

    fn take_pending_auto_apply(&self) -> Option<AutoApplyRequest> {
        let mut guard = self
            .pending_auto_apply
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        guard.take()
    }

    fn apply_auto_request(
        &mut self,
        request: AutoApplyRequest,
    ) -> Result<RoutingMutation, ApiError> {
        let rules = request.rules;
        let base = request.base_strategy_id;
        let count = rules.len();
        self.mutate(
            None,
            HistoryAction::AutoselectApplied,
            "safe routing improvements applied automatically",
            json!({ "auto_applied": true, "rules": count }),
            move |config| {
                apply_autoselect_to_config(config, rules, base, true, false);
                Ok(())
            },
        )
    }

    /// One scheduler tick: startup check once, then periodic checks according
    /// to `routing_settings.schedule`.
    pub fn run_scheduled_checks(
        &mut self,
        now_unix_ms: u64,
    ) -> Result<Option<OperationHandle>, ApiError> {
        if let Some(request) = self.take_pending_auto_apply() {
            let allow_auto_apply = {
                let supervisor_arc = Arc::clone(&self.supervisor);
                match api_lock(&supervisor_arc) {
                    Ok(guard) => {
                        let settings = guard.settings.get().routing_settings.clone();
                        settings.auto_apply && settings.periodic_optimization_enabled
                    }
                    Err(_) => false,
                }
            };
            if allow_auto_apply {
                if let Err(error) = self.apply_auto_request(request) {
                    self.emit(ApiEvent::new(
                        "routing.problems_detected",
                        json!({
                            "severity": "warning",
                            "issues": [error.message],
                            "auto_apply": true,
                            "checked_at": now_ms(),
                        }),
                    ));
                }
            }
        }
        if self.operations.active().is_some() {
            return Ok(None);
        }
        let should_reload_settings = self.last_settings_reload_ms == 0
            || now_unix_ms.saturating_sub(self.last_settings_reload_ms) >= 5_000;
        let mut reloaded_settings = false;
        let (configured, schedule, zapret_running, optimization_enabled) = {
            let supervisor_arc = Arc::clone(&self.supervisor);
            let mut guard = api_lock(&supervisor_arc)?;
            if should_reload_settings {
                guard.reload_settings().map_err(map_error)?;
                reloaded_settings = true;
            }
            let settings = guard.settings.get().clone();
            let configured =
                !settings.routing_config.is_null() || !settings.routing_rules.is_empty();
            let running = guard.state(ZAPRET).is_running();
            (
                configured,
                settings.routing_settings.schedule,
                running,
                settings.routing_settings.periodic_optimization_enabled,
            )
        };
        if reloaded_settings {
            self.last_settings_reload_ms = now_unix_ms;
        }
        if !configured {
            return Ok(None);
        }
        let pending_rollback = {
            let mut stability = self
                .stability
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            let pending = stability.take_pending_rollback();
            if pending {
                let _ = stability.save(&self.stability_path);
            }
            pending
        };
        if pending_rollback {
            let should_rollback = {
                let supervisor_arc = Arc::clone(&self.supervisor);
                let mut guard = api_lock(&supervisor_arc)?;
                let current = sync_config(&mut guard).ok();
                let history_path = HistoryStore::path_in(&self.paths.data_dir);
                let target = HistoryStore::open(&history_path).ok().and_then(|store| {
                    store
                        .history()
                        .previous_stable
                        .clone()
                        .or_else(|| store.history().last_stable.clone())
                });
                match (current, target) {
                    (Some(current), Some(target)) => target.config != current,
                    _ => false,
                }
            };
            if should_rollback {
                match self.rollback_last_stable(RollbackLastStableParams {
                    expected_revision: None,
                }) {
                    Ok(_) => {
                        self.emit(ApiEvent::new(
                            "routing.problems_detected",
                            json!({
                                "severity": "warning",
                                "rolled_back": true,
                                "issues": ["post-apply verification failed; configuration rolled back"],
                                "checked_at": now_ms(),
                            }),
                        ));
                    }
                    Err(error) => {
                        self.emit(ApiEvent::new(
                            "routing.problems_detected",
                            json!({
                                "severity": "error",
                                "rolled_back": false,
                                "issues": [error.message],
                                "checked_at": now_ms(),
                            }),
                        ));
                    }
                }
                return Ok(None);
            }
        }
        if self.pending_recheck.load(Ordering::Relaxed) && !zapret_running {
            self.background_operation = true;
            let result = self.check_start(CheckParams::default());
            self.background_operation = false;
            return result.map(Some);
        }
        let pending_degraded = {
            let mut stability = self
                .stability
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            if zapret_running || !optimization_enabled {
                false
            } else {
                let pending = stability.take_pending_degraded_proposal();
                if pending {
                    let _ = stability.save(&self.stability_path);
                }
                pending
            }
        };
        if pending_degraded {
            self.background_operation = true;
            let result = self.autoselect_start(AutoselectParams::default());
            self.background_operation = false;
            return result.map(Some);
        }
        if schedule.run_on_startup && !self.startup_checked {
            if zapret_running {
                // Do not consume the startup slot while traffic is active;
                // retry on the next tick once the engine is stopped.
                return Ok(None);
            }
            self.background_operation = true;
            let result = self.check_start(CheckParams::default());
            self.background_operation = false;
            if result.is_ok() {
                self.startup_checked = true;
                self.last_check_ms = Some(now_unix_ms);
                self.save_scheduler_state();
            }
            return result.map(Some);
        }
        if schedule.periodic_enabled && schedule.interval_minutes > 0 {
            let interval_ms = u64::from(schedule.interval_minutes) * 60_000;
            let due = self
                .last_check_ms
                .is_none_or(|last| now_unix_ms.saturating_sub(last) >= interval_ms);
            if due {
                if zapret_running {
                    // Preserve the due slot; retry after the engine stops.
                    return Ok(None);
                }
                self.background_operation = true;
                let result = self.check_start(CheckParams::default());
                self.background_operation = false;
                if result.is_ok() {
                    self.last_check_ms = Some(now_unix_ms);
                    self.save_scheduler_state();
                }
                return result.map(Some);
            }
        }
        Ok(None)
    }

    fn check_result_from_json(value: Value, fallback_strategy: &str) -> (CheckResult, bool) {
        let cancelled = value.get("status").and_then(Value::as_str) == Some("cancelled");
        (parse_check_result(&value, fallback_strategy), cancelled)
    }

    fn autoselect_start_with_params(
        &mut self,
        params: AutoselectParams,
    ) -> Result<OperationHandle, ApiError> {
        self.pending_recheck.store(false, Ordering::Relaxed);
        self.save_scheduler_state();
        let (snapshot, cancel) = self
            .operations
            .create_with_origin(OperationKind::Autoselect, self.background_operation);
        let id = snapshot.operation_id.clone();
        let kind_value = serde_json::to_value(OperationKind::Autoselect).unwrap_or(Value::Null);
        self.emit(
            ApiEvent::operation("operation.started", &id).with_data(json!({ "kind": kind_value })),
        );
        let handle = OperationHandle {
            operation_id: id.clone(),
            kind: OperationKind::Autoselect,
            state: OperationState::Running,
        };
        let supervisor = Arc::clone(&self.supervisor);
        let operations = Arc::clone(&self.operations);
        let sink = self.event_sink.clone();
        let paths = self.paths.clone();
        let stability = Arc::clone(&self.stability);
        let stability_path = self.stability_path.clone();
        let pending_auto_apply = Arc::clone(&self.pending_auto_apply);
        let targets_values = targets_from_params(params.targets.as_ref());
        thread::spawn(move || {
            let mut events = |event: DiagnosticEvent| match event {
                DiagnosticEvent::Progress {
                    current,
                    total,
                    name,
                } => {
                    publish_progress(
                        &operations,
                        &sink,
                        &id,
                        OperationProgress::Autoselect(AutoselectProgress {
                            stage: "scan".into(),
                            strategy_index: current as u32,
                            strategy_total: total as u32,
                            strategy_id: name.clone(),
                            strategy_name: name,
                            scan: None,
                        }),
                    );
                }
                DiagnosticEvent::ScanResult(row) => {
                    let scan = scan_view_from_row(&row);
                    publish_progress(
                        &operations,
                        &sink,
                        &id,
                        OperationProgress::Autoselect(AutoselectProgress {
                            stage: "scan_result".into(),
                            strategy_index: 0,
                            strategy_total: 0,
                            strategy_id: scan.strategy_id.clone(),
                            strategy_name: scan.strategy_id.clone(),
                            scan: Some(scan),
                        }),
                    );
                }
                _ => {}
            };
            let cancel_for_stop = Arc::clone(&cancel);
            let stop = || cancel_for_stop.load(Ordering::Relaxed);
            let outcome = match supervisor.lock() {
                Ok(mut guard) => guard.run_smart_autoselect_with_targets(
                    params.ipset_mode.as_deref(),
                    params.game_filter_mode.as_deref(),
                    targets_values.as_deref(),
                    Some(&stop),
                    Some(&mut events),
                ),
                Err(_) => Err(ActionError::new("supervisor lock is poisoned")),
            };
            let cancelled_flag = cancel.load(Ordering::Relaxed);
            match outcome {
                Ok(value) => {
                    let mut result = autoselect_result_from_json(&value);
                    let cancelled =
                        cancelled_flag || result.cancelled || result.status == "cancelled";
                    if cancelled {
                        publish_finish(
                            &operations,
                            &sink,
                            &id,
                            OperationState::Cancelled,
                            Some(OperationResult::Autoselect(result)),
                            None,
                        );
                    } else if result.status == "error" {
                        let message = value
                            .get("error")
                            .and_then(Value::as_str)
                            .unwrap_or("auto-select failed")
                            .to_string();
                        publish_finish(
                            &operations,
                            &sink,
                            &id,
                            OperationState::Failed,
                            None,
                            Some(ApiError::new(ApiErrorCode::EngineError, message)),
                        );
                    } else {
                        let config_and_policy = match supervisor.lock() {
                            Ok(mut guard) => {
                                let settings = guard.settings.get().clone();
                                let policy = settings.routing_settings.policy.clone();
                                let auto_apply = settings.routing_settings.auto_apply;
                                match sync_config(&mut guard) {
                                    Ok(config) => (Some(config), policy, auto_apply),
                                    Err(_) => (None, policy, auto_apply),
                                }
                            }
                            Err(_) => (None, AntiFlapPolicy::default(), false),
                        };
                        if let (Some(config), policy, auto_apply) = config_and_policy {
                            let catalog = load_catalog(&paths);
                            let selection = selection_from_result(&result);
                            let core_scans = core_scans_from_views(&result.scans);
                            let core_proposal = {
                                let mut state =
                                    stability.lock().unwrap_or_else(|error| error.into_inner());
                                let proposal = proposal::build_autoselect_proposal(
                                    &config,
                                    Some(&catalog),
                                    &selection,
                                    &core_scans,
                                    &policy,
                                    &mut state,
                                    now_ms(),
                                );
                                let _ = state.save(&stability_path);
                                proposal
                            };
                            result.reasons = core_proposal.reasons.clone();
                            let api_proposal = api_proposal_from_core(&core_proposal);
                            if auto_apply && api_proposal.ready && result.status == "ok" {
                                let mut slot = pending_auto_apply
                                    .lock()
                                    .unwrap_or_else(|error| error.into_inner());
                                *slot = Some(AutoApplyRequest {
                                    rules: result.rules.clone(),
                                    base_strategy_id: result.base_strategy_id.clone(),
                                });
                            }
                            result.proposal = Some(Box::new(api_proposal.clone()));
                            if let Some(sink) = &sink {
                                sink(ApiEvent::new(
                                    "routing.proposal_ready",
                                    json!({
                                        "operation_id": id,
                                        "ready": api_proposal.ready,
                                        "proposal": &api_proposal,
                                    }),
                                ));
                                if result.status == "no_working_strategy" {
                                    sink(ApiEvent::new(
                                        "routing.problems_detected",
                                        json!({
                                            "severity": "warning",
                                            "issues": result.reasons,
                                            "checked_at": now_ms(),
                                        }),
                                    ));
                                }
                            }
                        }
                        publish_finish(
                            &operations,
                            &sink,
                            &id,
                            OperationState::Succeeded,
                            Some(OperationResult::Autoselect(result)),
                            None,
                        );
                    }
                }
                Err(error) => publish_finish(
                    &operations,
                    &sink,
                    &id,
                    OperationState::Failed,
                    None,
                    Some(ApiError::new(ApiErrorCode::EngineError, error.to_string())),
                ),
            }
        });
        Ok(handle)
    }
}

impl RoutingApi for RoutingService {
    fn api_info(&self) -> Result<ApiInfo, ApiError> {
        let catalog = load_catalog(&self.paths);
        Ok(ApiInfo {
            api_version: API_VERSION,
            core_version: zen_core::CORE_VERSION.to_string(),
            protocol_version: crate::PROTOCOL_VERSION,
            catalog_version: if catalog.source.version.is_empty() {
                catalog.schema_version.to_string()
            } else {
                catalog.source.version.clone()
            },
            capabilities: Capabilities::default(),
        })
    }

    fn get_config(&mut self) -> Result<RoutingConfigView, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let config = sync_config(&mut supervisor)?;
        let settings = supervisor.settings.get().routing_settings.clone();
        Ok(config_view(&config, &settings))
    }

    fn get_state(&mut self) -> Result<RoutingState, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let config = sync_config(&mut supervisor)?;
        let catalog = load_catalog(&self.paths);
        self.state_from(&supervisor, &config, &catalog)
    }

    fn list_services(&mut self) -> Result<Vec<ServiceView>, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        supervisor.reload_settings().map_err(map_error)?;
        let selected = supervisor.settings.get().selected_service_ids.clone();
        drop(supervisor);
        let catalog = load_catalog(&self.paths);
        Ok(catalog
            .services
            .iter()
            .map(|service| service_view(service, &selected))
            .collect())
    }

    fn list_strategies(&self) -> Result<Vec<StrategyView>, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let supervisor = api_lock(&supervisor_arc)?;
        let (views, _) = strategy_views(&supervisor);
        Ok(views)
    }

    fn list_routes(&mut self) -> Result<Vec<RouteRuleView>, ApiError> {
        let config = self.get_config()?;
        Ok(config.rules)
    }

    fn set_global(&mut self, params: SetGlobalParams) -> Result<RoutingMutation, ApiError> {
        if let RouteStrategy::Vpn { .. } = params.strategy {
            return Err(ApiError::new(
                ApiErrorCode::ValidationFailed,
                "VPN routes are reserved and not implemented",
            ));
        }
        let manual = params.manual;
        let strategy = params.strategy.clone();
        self.mutate(
            params.expected_revision,
            HistoryAction::BaseStrategyChanged,
            "global route changed",
            json!({ "manual": manual }),
            move |config| {
                config.global.strategy = strategy;
                config.global.manual = manual;
                Ok(())
            },
        )
    }

    fn upsert_rule(&mut self, params: UpsertRuleParams) -> Result<RoutingMutation, ApiError> {
        let rule = params.rule;
        if rule.id.trim().is_empty() {
            return Err(ApiError::invalid_params("rule id is required"));
        }
        let id = rule.id.clone();
        self.mutate(
            params.expected_revision,
            HistoryAction::RuleUpdated,
            format!("rule {id:?} updated"),
            json!({ "rule_id": id }),
            move |config| {
                if let Some(existing) = config.routes.iter_mut().find(|item| item.id == rule.id) {
                    let revision = existing.revision.saturating_add(1);
                    *existing = view_to_route(&rule, revision);
                } else {
                    config.routes.push(view_to_route(&rule, 1));
                }
                Ok(())
            },
        )
    }

    fn remove_rule(&mut self, params: RuleRef) -> Result<RoutingMutation, ApiError> {
        if params.rule_id.trim().is_empty() {
            return Err(ApiError::invalid_params("rule_id is required"));
        }
        let id = params.rule_id;
        self.mutate(
            params.expected_revision,
            HistoryAction::RuleRemoved,
            format!("rule {id:?} removed"),
            json!({ "rule_id": id }),
            move |config| {
                let before = config.routes.len();
                config.routes.retain(|item| item.id != id);
                if config.routes.len() == before {
                    return Err(ApiError::new(
                        ApiErrorCode::NotFound,
                        format!("rule {id:?} was not found"),
                    ));
                }
                Ok(())
            },
        )
    }

    fn set_rule_enabled(
        &mut self,
        params: SetRuleEnabledParams,
    ) -> Result<RoutingMutation, ApiError> {
        let id = params.rule_id;
        let enabled = params.enabled;
        if id.trim().is_empty() {
            return Err(ApiError::invalid_params("rule_id is required"));
        }
        let action = if enabled {
            HistoryAction::RuleEnabled
        } else {
            HistoryAction::RuleDisabled
        };
        self.mutate(
            params.expected_revision,
            action,
            format!("rule {id:?} enabled={enabled}"),
            json!({ "rule_id": id, "enabled": enabled }),
            move |config| {
                let Some(rule) = config.routes.iter_mut().find(|item| item.id == id) else {
                    return Err(ApiError::new(
                        ApiErrorCode::NotFound,
                        format!("rule {id:?} was not found"),
                    ));
                };
                rule.enabled = enabled;
                rule.revision = rule.revision.saturating_add(1);
                Ok(())
            },
        )
    }

    fn reorder_rules(&mut self, params: ReorderRulesParams) -> Result<RoutingMutation, ApiError> {
        let ordered = params.ordered_rule_ids;
        self.mutate(
            params.expected_revision,
            HistoryAction::RulesReordered,
            "rules reordered",
            json!({ "ordered_rule_ids": ordered }),
            move |config| {
                let mut seen = HashSet::new();
                for id in &ordered {
                    if !config.routes.iter().any(|rule| &rule.id == id) {
                        return Err(ApiError::new(
                            ApiErrorCode::NotFound,
                            format!("rule {id:?} was not found"),
                        ));
                    }
                    if !seen.insert(id.clone()) {
                        return Err(ApiError::invalid_params("duplicate rule id in order"));
                    }
                }
                let mut reordered = Vec::with_capacity(config.routes.len());
                for id in &ordered {
                    if let Some(index) = config.routes.iter().position(|rule| &rule.id == id) {
                        reordered.push(config.routes.remove(index));
                    }
                }
                reordered.append(&mut config.routes);
                config.routes = reordered;
                Ok(())
            },
        )
    }

    fn replace_rules(&mut self, params: ReplaceRulesParams) -> Result<RoutingMutation, ApiError> {
        let incoming = params.rules;
        let overwrite_user = params.overwrite_user_rules;
        let details = json!({ "count": incoming.len(), "overwrite_user_rules": overwrite_user });
        self.mutate(
            params.expected_revision,
            HistoryAction::RulesReordered,
            "rules replaced",
            details,
            move |config| {
                let mut preserved: Vec<Route> = if overwrite_user {
                    config
                        .routes
                        .iter()
                        .filter(|route| route.pinned)
                        .cloned()
                        .collect()
                } else {
                    config
                        .routes
                        .iter()
                        .filter(|route| route.source != RouteSource::Smart)
                        .cloned()
                        .collect()
                };
                let manual_domains: HashSet<String> = preserved
                    .iter()
                    .flat_map(|route| match &route.target {
                        RouteTarget::Domains { hostlist } => hostlist.clone(),
                        RouteTarget::ServiceWithExtra { extra_hosts, .. } => extra_hosts.clone(),
                        _ => Vec::new(),
                    })
                    .collect();
                for view in incoming {
                    let mut route = view_to_route(&view, 1);
                    if route.source == RouteSource::Smart && !overwrite_user {
                        if let RouteTarget::Domains { hostlist } = &mut route.target {
                            hostlist.retain(|domain| !manual_domains.contains(domain));
                            if hostlist.is_empty() {
                                continue;
                            }
                        }
                    }
                    preserved.push(route);
                }
                config.routes = preserved;
                Ok(())
            },
        )
    }

    fn set_settings(&mut self, params: SetSettingsParams) -> Result<RoutingSettings, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let config = sync_config(&mut supervisor)?;
        if let Some(expected) = params.expected_revision {
            if expected != config.revision {
                return Err(ApiError::new(
                    ApiErrorCode::RevisionConflict,
                    "routing configuration revision changed",
                )
                .with_details(json!({ "current_revision": config.revision })));
            }
        }
        supervisor
            .settings
            .update(|settings| {
                if let Some(auto_apply) = params.auto_apply {
                    settings.routing_settings.auto_apply = auto_apply;
                }
                if let Some(periodic_optimization) = params.periodic_optimization_enabled {
                    settings.routing_settings.periodic_optimization_enabled = periodic_optimization;
                }
                if let Some(schedule) = &params.schedule {
                    settings.routing_settings.schedule = schedule.clone();
                }
                if let Some(policy) = &params.policy {
                    settings.routing_settings.policy = policy.clone();
                }
                if let Some(history) = &params.history {
                    settings.routing_settings.history = history.clone();
                }
            })
            .map_err(map_error)?;
        Ok(supervisor.settings.get().routing_settings.clone())
    }

    fn set_service_mode(
        &mut self,
        params: SetServiceModeParams,
    ) -> Result<RoutingMutation, ApiError> {
        let service_id = params.service_id.trim().to_string();
        if service_id.is_empty() {
            return Err(ApiError::invalid_params("service_id is required"));
        }
        let mode = params.mode;
        let strategy_id = params.strategy_id.trim().to_string();
        let sections = params.sections.clone();
        if mode == ServiceRoutingMode::Own {
            let catalog = load_catalog(&self.paths);
            if !catalog
                .services
                .iter()
                .any(|service| service.id == service_id)
            {
                return Err(ApiError::new(
                    ApiErrorCode::NotFound,
                    format!("service {service_id:?} was not found"),
                ));
            }
            if strategy_id.is_empty() {
                return Err(ApiError::invalid_params(
                    "strategy_id is required when mode is own",
                ));
            }
        }
        let route_id = format!("service:{service_id}");
        let sid = service_id.clone();
        let summary = format!("service {service_id:?} mode {}", mode.as_str());
        let details = json!({
            "service_id": service_id,
            "mode": mode.as_str(),
            "strategy_id": strategy_id,
            "sections": sections,
        });
        self.mutate(
            params.expected_revision,
            HistoryAction::RuleUpdated,
            summary,
            details,
            move |config| {
                match mode {
                    ServiceRoutingMode::Own => {
                        config.service_modes.insert(
                            sid.clone(),
                            ServiceModeEntry {
                                mode,
                                strategy_id: strategy_id.clone(),
                                sections: sections.clone(),
                            },
                        );
                        let route = Route {
                            id: route_id.clone(),
                            enabled: true,
                            target: RouteTarget::Service {
                                service_id: sid.clone(),
                            },
                            strategy: RouteStrategy::zapret(strategy_id, sections),
                            priority: 10,
                            pinned: true,
                            source: RouteSource::User,
                            revision: 1,
                        };
                        if let Some(existing) =
                            config.routes.iter_mut().find(|item| item.id == route_id)
                        {
                            let revision = existing.revision.saturating_add(1);
                            *existing = Route { revision, ..route };
                        } else {
                            config.routes.push(route);
                        }
                    }
                    ServiceRoutingMode::General => {
                        config.service_modes.insert(
                            sid.clone(),
                            ServiceModeEntry {
                                mode,
                                strategy_id: String::new(),
                                sections: Vec::new(),
                            },
                        );
                        config.routes.retain(|item| item.id != route_id);
                    }
                    ServiceRoutingMode::Auto => {
                        config.service_modes.remove(&sid);
                        config.routes.retain(|item| item.id != route_id);
                    }
                }
                Ok(())
            },
        )
    }

    fn rollback_last_stable(
        &mut self,
        params: RollbackLastStableParams,
    ) -> Result<RoutingMutation, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let before = sync_config(&mut supervisor)?;
        if let Some(expected) = params.expected_revision {
            if expected != before.revision {
                return Err(ApiError::new(
                    ApiErrorCode::RevisionConflict,
                    "routing configuration revision changed",
                )
                .with_details(json!({ "current_revision": before.revision })));
            }
        }
        let history_path = HistoryStore::path_in(&self.paths.data_dir);
        let store = HistoryStore::open(&history_path).map_err(map_error)?;
        let snapshot = store
            .history()
            .previous_stable
            .clone()
            .or_else(|| store.history().last_stable.clone())
            .ok_or_else(|| {
                ApiError::new(
                    ApiErrorCode::NotFound,
                    "no stable routing configuration has been saved yet",
                )
            })?;
        let mut next = snapshot.config;
        next.revision = before.revision.saturating_add(1);
        next.schema_version = ROUTING_SCHEMA_VERSION;
        self.commit_config_locked(
            &mut supervisor,
            &before,
            &next,
            None,
            "user",
            HistoryAction::Rollback,
            "routing rolled back to last stable configuration",
            json!({
                "from_revision": before.revision,
                "last_stable_revision": next.revision.saturating_sub(1),
            }),
        )
    }

    fn check_start(&mut self, params: CheckParams) -> Result<OperationHandle, ApiError> {
        self.pending_recheck.store(false, Ordering::Relaxed);
        self.save_scheduler_state();
        let strategy_id = match params
            .strategy_id
            .as_deref()
            .map(str::trim)
            .filter(|value| !value.is_empty())
        {
            Some(value) => Some(value.to_string()),
            None => {
                let supervisor_arc = Arc::clone(&self.supervisor);
                let supervisor = api_lock(&supervisor_arc)?;
                let selected = supervisor.settings.get().selected_zapret_general.clone();
                (!selected.trim().is_empty()).then_some(selected)
            }
        };
        let (snapshot, cancel) = self
            .operations
            .create_with_origin(OperationKind::ConnectivityCheck, self.background_operation);
        let id = snapshot.operation_id.clone();
        let kind_value =
            serde_json::to_value(OperationKind::ConnectivityCheck).unwrap_or(Value::Null);
        self.emit(
            ApiEvent::operation("operation.started", &id).with_data(json!({ "kind": kind_value })),
        );
        let handle = OperationHandle {
            operation_id: id.clone(),
            kind: OperationKind::ConnectivityCheck,
            state: OperationState::Running,
        };
        let supervisor_arc = Arc::clone(&self.supervisor);
        let operations = Arc::clone(&self.operations);
        let sink = self.event_sink.clone();
        let stability = Arc::clone(&self.stability);
        let stability_path = self.stability_path.clone();
        let targets_values = targets_from_params(params.targets.as_ref());
        let ipset_mode = params.ipset_mode;
        let game_mode = params.game_filter_mode;
        let strategy_for_progress = strategy_id.clone();
        thread::spawn(move || {
            let mut events = |event: DiagnosticEvent| {
                if let DiagnosticEvent::Progress {
                    current,
                    total,
                    name,
                } = event
                {
                    publish_progress(
                        &operations,
                        &sink,
                        &id,
                        OperationProgress::Check(CheckProgress {
                            current: current as u32,
                            total: total as u32,
                            target: name,
                            strategy_id: strategy_for_progress.clone(),
                            status: None,
                        }),
                    );
                }
            };
            let cancel_for_stop = Arc::clone(&cancel);
            let stop = || cancel_for_stop.load(Ordering::Relaxed);
            let outcome = match supervisor_arc.lock() {
                Ok(mut guard) => guard.run_routing_check(
                    strategy_id.as_deref(),
                    targets_values.as_deref(),
                    ipset_mode.as_deref(),
                    game_mode.as_deref(),
                    Some(&stop),
                    Some(&mut events),
                ),
                Err(_) => Err(ActionError::new("supervisor lock is poisoned")),
            };
            let cancelled_flag = cancel.load(Ordering::Relaxed);
            let fallback = strategy_id.unwrap_or_default();
            match outcome {
                Ok(value) => {
                    let (mut result, cancelled_json) =
                        Self::check_result_from_json(value, &fallback);
                    result.checked_at_unix_ms = Some(now_ms());
                    let cancelled = cancelled_flag || cancelled_json;
                    if cancelled {
                        publish_finish(
                            &operations,
                            &sink,
                            &id,
                            OperationState::Cancelled,
                            Some(OperationResult::Check(result)),
                            None,
                        );
                    } else {
                        let check_ok = result.status == "ok"
                            && result.failed_targets.is_empty()
                            && result.blocked_targets.is_empty();
                        let policy = match supervisor_arc.lock() {
                            Ok(guard) => guard.settings.get().routing_settings.policy.clone(),
                            Err(_) => AntiFlapPolicy::default(),
                        };
                        let newly_degraded = {
                            let mut state =
                                stability.lock().unwrap_or_else(|error| error.into_inner());
                            let newly = state.record_check(&policy, check_ok, now_ms());
                            if newly {
                                result.issues.push(RoutingIssue {
                                    rule_id: String::new(),
                                    code: "routing-degraded".into(),
                                    message: format!(
                                        "connectivity check failed {} consecutive time(s); a switch proposal will be prepared",
                                        state.consecutive_failures
                                    ),
                                    level: "warning".into(),
                                    index: -1,
                                });
                            }
                            let _ = state.save(&stability_path);
                            newly
                        };
                        if !result.failed_targets.is_empty() || newly_degraded {
                            let issues = if !result.failed_targets.is_empty() {
                                json!(result.failed_targets)
                            } else {
                                json!(
                                    result
                                        .issues
                                        .iter()
                                        .map(|issue| issue.message.clone())
                                        .collect::<Vec<_>>()
                                )
                            };
                            let event = ApiEvent::new(
                                "routing.problems_detected",
                                json!({
                                    "severity": if newly_degraded { "error" } else { "warning" },
                                    "issues": issues,
                                    "degraded": newly_degraded,
                                    "checked_at": now_ms(),
                                }),
                            );
                            if let Some(sink) = &sink {
                                sink(event);
                            }
                        }
                        if result.status == "error" {
                            let message = result.status.clone();
                            publish_finish(
                                &operations,
                                &sink,
                                &id,
                                OperationState::Failed,
                                None,
                                Some(ApiError::new(ApiErrorCode::EngineError, message)),
                            );
                        } else {
                            publish_finish(
                                &operations,
                                &sink,
                                &id,
                                OperationState::Succeeded,
                                Some(OperationResult::Check(result)),
                                None,
                            );
                        }
                    }
                }
                Err(error) => publish_finish(
                    &operations,
                    &sink,
                    &id,
                    OperationState::Failed,
                    None,
                    Some(ApiError::new(ApiErrorCode::EngineError, error.to_string())),
                ),
            }
        });
        Ok(handle)
    }

    fn autoselect_start(&mut self, params: AutoselectParams) -> Result<OperationHandle, ApiError> {
        self.autoselect_start_with_params(params)
    }

    fn autoselect_apply(
        &mut self,
        params: AutoselectApplyParams,
    ) -> Result<RoutingMutation, ApiError> {
        let snapshot = self.operations.get(&params.operation_id).ok_or_else(|| {
            ApiError::new(
                ApiErrorCode::OperationNotFound,
                format!("operation {:?} was not found", params.operation_id),
            )
        })?;
        if snapshot.kind != OperationKind::Autoselect {
            return Err(ApiError::invalid_params(
                "operation is not an auto-select operation",
            ));
        }
        if snapshot.state != OperationState::Succeeded {
            return Err(ApiError::new(
                ApiErrorCode::InvalidParams,
                "auto-select operation has not succeeded",
            ));
        }
        let OperationResult::Autoselect(result) = snapshot.result.ok_or_else(|| {
            ApiError::new(
                ApiErrorCode::OperationNotFound,
                "auto-select result is unavailable",
            )
        })?
        else {
            return Err(ApiError::invalid_params(
                "operation is not an auto-select operation",
            ));
        };
        if result.status != "ok" {
            return Err(ApiError::invalid_params(
                "auto-select did not produce a usable proposal",
            ));
        }
        let apply_base = params.apply_base_strategy;
        let overwrite_user = params.overwrite_user_rules;
        let new_rules = result.rules;
        let base = result.base_strategy_id;
        self.mutate(
            params.expected_revision,
            HistoryAction::AutoselectApplied,
            "auto-selected routing applied",
            json!({
                "operation_id": params.operation_id,
                "overwrite_user_rules": overwrite_user,
                "rules": new_rules.len(),
            }),
            move |config| {
                apply_autoselect_to_config(config, new_rules, base, apply_base, overwrite_user);
                Ok(())
            },
        )
    }

    fn operation_get(&self, params: OperationRef) -> Result<OperationSnapshot, ApiError> {
        self.operations.get(&params.operation_id).ok_or_else(|| {
            ApiError::new(
                ApiErrorCode::OperationNotFound,
                format!("operation {:?} was not found", params.operation_id),
            )
        })
    }

    fn operation_cancel(&self, params: OperationRef) -> Result<OperationHandle, ApiError> {
        self.operations.cancel(&params.operation_id)
    }

    fn history(&self, query: HistoryQuery) -> Result<HistoryPage, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let supervisor = api_lock(&supervisor_arc)?;
        let retention = supervisor.settings.get().routing_settings.history.clone();
        drop(supervisor);
        let path = HistoryStore::path_in(&self.paths.data_dir);
        let store = HistoryStore::open(&path).map_err(map_error)?;
        let mut entries: Vec<RoutingHistoryEntry> = store
            .history()
            .entries
            .iter()
            .filter(|entry| query.before_id.is_none_or(|before| entry.id < before))
            .cloned()
            .collect();
        entries.sort_by_key(|entry| (entry.at_unix_ms, entry.id));
        let limit = if query.limit == 0 {
            50
        } else {
            query.limit as usize
        };
        let mut next_before_id = None;
        if entries.len() > limit {
            next_before_id = entries.get(entries.len() - limit).map(|entry| entry.id);
            entries = entries.split_off(entries.len() - limit);
        }
        Ok(HistoryPage {
            entries,
            next_before_id,
            retention,
        })
    }

    fn export_config(&self) -> Result<RoutingExportDocument, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let config = sync_config(&mut supervisor)?;
        let settings = supervisor.settings.get().routing_settings.clone();
        Ok(RoutingExportDocument {
            schema_version: ROUTING_SCHEMA_VERSION,
            exported_at: zen_core::time::utc_now().isoformat(),
            config,
            settings,
        })
    }

    fn import_preview(&self, params: ImportPreviewParams) -> Result<ImportPreview, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let current = sync_config(&mut supervisor)?;
        let (_, strategies) = strategy_views(&supervisor);
        let catalog = load_catalog(&self.paths);
        let resolved = resolve(&params.document.config, Some(&strategies), Some(&catalog));
        let mut diff = diff_configs(&current, &params.document.config);
        diff.warnings = resolved.report.warnings.clone();
        Ok(ImportPreview {
            valid: resolved.report.errors.is_empty(),
            errors: resolved.report.errors,
            warnings: resolved.report.warnings,
            diff,
            base_revision: current.revision,
        })
    }

    fn import_apply(&mut self, params: ImportApplyParams) -> Result<RoutingMutation, ApiError> {
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let before = sync_config(&mut supervisor)?;
        if params.expected_revision != before.revision {
            return Err(ApiError::new(
                ApiErrorCode::RevisionConflict,
                "routing configuration revision changed",
            )
            .with_details(json!({ "current_revision": before.revision })));
        }
        if !params.overwrite_user_rules {
            let current_user: Vec<RouteRuleView> = before
                .routes
                .iter()
                .filter(|route| route.source == RouteSource::User && !route.pinned)
                .map(route_to_view)
                .collect();
            let imported: HashMap<String, RouteRuleView> = params
                .document
                .config
                .routes
                .iter()
                .map(route_to_view)
                .map(|view| (view.id.clone(), view))
                .collect();
            let overwrites = current_user.iter().any(|rule| {
                imported
                    .get(&rule.id)
                    .is_none_or(|replacement| replacement != rule)
            });
            if overwrites {
                return Err(ApiError::new(
                    ApiErrorCode::ConfirmationRequired,
                    "import replaces user routes; set overwrite_user_rules to confirm",
                )
                .with_details(json!({ "current_revision": before.revision })));
            }
        }
        let mut next = params.document.config.clone();
        next.schema_version = ROUTING_SCHEMA_VERSION;
        next.revision = before.revision.saturating_add(1);
        let settings_override = params.document.settings.clone();
        self.commit_config_locked(
            &mut supervisor,
            &before,
            &next,
            Some(&settings_override),
            "user",
            HistoryAction::SettingsImported,
            "configuration imported",
            json!({ "source_revision": params.document.config.revision }),
        )
    }

    fn catalog_import_preview(
        &self,
        params: CatalogImportParams,
    ) -> Result<CatalogImportPreview, ApiError> {
        let errors: Vec<RoutingIssue> = params
            .document
            .validate()
            .into_iter()
            .map(issue_error)
            .collect();
        let current = load_catalog(&self.paths);
        let proposed = proposed_catalog_merge(&params.document);
        Ok(CatalogImportPreview {
            valid: errors.is_empty(),
            errors,
            warnings: Vec::new(),
            diff: catalog_diff(&current, &proposed),
            checksum_sha256: catalog_checksum(&params.document),
        })
    }

    fn catalog_import_apply(
        &mut self,
        params: CatalogImportApplyParams,
    ) -> Result<CatalogImportResult, ApiError> {
        let errors: Vec<String> = params.document.validate();
        if !errors.is_empty() {
            return Err(ApiError::validation_failed(
                errors.into_iter().map(issue_error).collect(),
            ));
        }
        let current = load_catalog(&self.paths);
        let merged = proposed_catalog_merge(&params.document);
        let diff = catalog_diff(&current, &merged);
        let path = ServiceCatalog::user_layer_path(&self.paths.data_dir);
        ServiceCatalog::save_user_layer(&path, &params.document).map_err(map_error)?;
        let supervisor_arc = Arc::clone(&self.supervisor);
        let mut supervisor = api_lock(&supervisor_arc)?;
        let revision = sync_config(&mut supervisor)
            .map(|config| config.revision)
            .unwrap_or(0);
        let history_entry_id = self.append_history(
            &supervisor,
            "user",
            HistoryAction::CatalogImported,
            "service catalog imported".into(),
            revision,
            revision,
            json!({
                "added": diff.added.len(),
                "changed": diff.changed.len(),
                "removed": diff.removed.len(),
            }),
        )?;
        self.emit(ApiEvent::new(
            "catalog.changed",
            json!({
                "revision": revision,
                "summary": {
                    "added": diff.added.len(),
                    "updated": diff.changed.len(),
                    "removed": diff.removed.len(),
                    "checksum_sha256": catalog_checksum(&params.document),
                },
            }),
        ));
        Ok(CatalogImportResult {
            catalog: merged,
            added: diff.added.len(),
            updated: diff.changed.len(),
            removed: diff.removed.len(),
            history_entry_id,
        })
    }

    fn catalog_export(&self) -> Result<ServiceCatalog, ApiError> {
        Ok(load_catalog(&self.paths))
    }
}

impl RoutingService {
    /// Dispatch a v1 request to the typed API. Legacy callers keep using the
    /// sidecar `Registry` directly.
    pub fn handle_request(&mut self, request: ApiRequest) -> ApiResponse {
        let id = request.id.clone();
        let method = request.method.clone();
        if request.api_version != API_VERSION {
            return ApiResponse::failed(
                id,
                method,
                ApiError::new(
                    ApiErrorCode::UnsupportedVersion,
                    format!(
                        "unsupported api_version {}; supported: [{}]",
                        request.api_version, API_VERSION
                    ),
                )
                .with_details(json!({ "supported_versions": [API_VERSION] })),
            );
        }
        let params = if request.params.is_null() {
            Value::Object(Default::default())
        } else {
            request.params
        };
        if !matches!(
            method.as_str(),
            "api.info" | "operation.get" | "operation.cancel"
        ) {
            self.cancel_background_operations();
        }
        let dispatch = (|| -> Result<Value, ApiError> {
            match method.as_str() {
                "api.info" => to_value(self.api_info()?),
                "routing.get_config" => to_value(self.get_config()?),
                "routing.get_state" => to_value(self.get_state()?),
                "services.list" => to_value(self.list_services()?),
                "strategies.list" => to_value(self.list_strategies()?),
                "routes.list" => to_value(self.list_routes()?),
                "routing.set_global" => to_value(self.set_global(parse_params(&params)?)?),
                "routing.upsert_rule" => to_value(self.upsert_rule(parse_params(&params)?)?),
                "routing.remove_rule" => to_value(self.remove_rule(parse_params(&params)?)?),
                "routing.set_rule_enabled" => {
                    to_value(self.set_rule_enabled(parse_params(&params)?)?)
                }
                "routing.reorder_rules" => to_value(self.reorder_rules(parse_params(&params)?)?),
                "routing.replace_rules" => to_value(self.replace_rules(parse_params(&params)?)?),
                "routing.set_settings" => to_value(self.set_settings(parse_params(&params)?)?),
                "routing.set_service_mode" => {
                    to_value(self.set_service_mode(parse_params(&params)?)?)
                }
                "routing.rollback_last_stable" => {
                    to_value(self.rollback_last_stable(parse_params(&params)?)?)
                }
                "check.start" => to_value(self.check_start(parse_params(&params)?)?),
                "autoselect.start" => to_value(self.autoselect_start(parse_params(&params)?)?),
                "autoselect.apply" => to_value(self.autoselect_apply(parse_params(&params)?)?),
                "operation.get" => to_value(self.operation_get(parse_params(&params)?)?),
                "operation.cancel" => to_value(self.operation_cancel(parse_params(&params)?)?),
                "routing.history" => to_value(self.history(parse_params(&params)?)?),
                "routing.export_config" => to_value(self.export_config()?),
                "routing.import_preview" => to_value(self.import_preview(parse_params(&params)?)?),
                "routing.import_apply" => to_value(self.import_apply(parse_params(&params)?)?),
                "catalog.import_preview" => {
                    to_value(self.catalog_import_preview(parse_params(&params)?)?)
                }
                "catalog.import_apply" => {
                    to_value(self.catalog_import_apply(parse_params(&params)?)?)
                }
                "catalog.export" => to_value(self.catalog_export()?),
                other => Err(ApiError::new(
                    ApiErrorCode::UnknownMethod,
                    format!("unknown API method {other:?}"),
                )),
            }
        })();
        match dispatch {
            Ok(value) => ApiResponse::ok(id, method, value),
            Err(error) => ApiResponse::failed(id, method, error),
        }
    }
}

fn parse_params<T: DeserializeOwned>(params: &Value) -> Result<T, ApiError> {
    serde_json::from_value(params.clone())
        .map_err(|error| ApiError::invalid_params(error.to_string()))
}

fn to_value<T: Serialize>(value: T) -> Result<Value, ApiError> {
    serde_json::to_value(value).map_err(map_error)
}

fn apply_autoselect_to_config(
    config: &mut RoutingConfig,
    new_rules: Vec<RouteRuleView>,
    base: Option<String>,
    apply_base: bool,
    overwrite_user: bool,
) {
    if apply_base && !config.global.manual {
        if let Some(base) = base {
            config.global.strategy = RouteStrategy::zapret(base, Vec::new());
        }
    }
    let incoming: Vec<Route> = new_rules
        .into_iter()
        .map(|view| Route {
            id: view.id,
            enabled: view.enabled,
            target: RouteTarget::Domains {
                hostlist: view.hostlist,
            },
            strategy: view.strategy,
            priority: view.priority,
            pinned: false,
            source: RouteSource::Smart,
            revision: 1,
        })
        .collect();
    let merged = merge_smart_routes(&config.routes, &incoming, overwrite_user);
    config.routes = merged.into_routes();
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    use crate::supervisor::ProbeTools;
    use crate::testing::{FakePlatform, FakeProbeRunner};
    use crate::{ActionRequest, Registry};
    use zen_api::{
        CheckParams, CheckTarget, RollbackLastStableParams, ServiceRoutingMode,
        SetServiceModeParams, SetSettingsParams, UpsertRuleParams,
    };
    use zen_core::paths::AppPaths;
    use zen_core::routing::catalog::{PartKind, Service, ServicePart};

    const WINWS2_IMAGE: &str = "winws2.exe";

    fn paths(tag: &str) -> AppPaths {
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let root = std::env::temp_dir().join(format!("zen-api-{tag}-{}-{id}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let paths = AppPaths::portable(root);
        write_components(&paths);
        write_runtime(&paths);
        paths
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

    fn ensure_valid_general_strategy(h: &Harness) {
        let base = h.service.paths.base_zapret_runtime();
        std::fs::write(
            base.join("general.bat"),
            "\"%BIN%winws2.exe\" --wf-tcp-out=80 --filter-tcp=443 --name=general\n",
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

    struct Harness {
        service: RoutingService,
        supervisor: Arc<Mutex<Supervisor>>,
        fake: FakePlatform,
        events: Arc<Mutex<Vec<ApiEvent>>>,
    }

    fn harness(tag: &str) -> Harness {
        let paths = paths(tag);
        let fake = FakePlatform::new();
        let supervisor =
            Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
        let supervisor = Arc::new(Mutex::new(supervisor));
        let events: Arc<Mutex<Vec<ApiEvent>>> = Arc::new(Mutex::new(Vec::new()));
        let sink_events = Arc::clone(&events);
        let sink: EventSink = Arc::new(move |event| {
            sink_events.lock().unwrap().push(event);
        });
        let service = RoutingService::new(Arc::clone(&supervisor), Some(sink));
        Harness {
            service,
            supervisor,
            fake,
            events,
        }
    }

    fn configure_routing(h: &mut Harness) {
        h.service
            .upsert_rule(UpsertRuleParams {
                expected_revision: None,
                rule: direct_rule("scheduler-configured", "example.com"),
            })
            .expect("configure routing");
    }

    fn direct_rule(id: &str, host: &str) -> RouteRuleView {
        RouteRuleView {
            id: id.into(),
            enabled: true,
            hostlist: vec![host.into()],
            service_id: String::new(),
            strategy: RouteStrategy::Direct,
            priority: 100,
            pinned: false,
            source: RouteSource::User,
        }
    }

    fn set_direct_global(service: &mut RoutingService) -> RoutingMutation {
        service
            .set_global(SetGlobalParams {
                expected_revision: None,
                strategy: RouteStrategy::Direct,
                manual: true,
            })
            .expect("set global")
    }

    #[test]
    fn api_info_reports_version_and_capabilities() {
        let h = harness("info");
        let info = h.service.api_info().expect("api info");
        assert_eq!(info.api_version, API_VERSION);
        assert_eq!(info.protocol_version, crate::PROTOCOL_VERSION);
        assert!(!info.capabilities.vpn);
        assert!(!info.catalog_version.is_empty());
    }

    #[test]
    fn mutations_bump_revision_and_detect_conflicts() {
        let mut h = harness("mutations");
        let initial = h.service.get_config().expect("config");
        assert_eq!(initial.revision, 0);

        let mutation = set_direct_global(&mut h.service);
        assert_eq!(mutation.state.revision, 1);
        assert!(mutation.runtime_rebuilt);
        assert!(mutation.history_entry_id > 0);

        let created = h
            .service
            .upsert_rule(UpsertRuleParams {
                expected_revision: Some(1),
                rule: direct_rule("r1", "example.com"),
            })
            .expect("upsert");
        assert_eq!(created.state.revision, 2);
        assert_eq!(created.state.config.rules.len(), 1);
        assert_eq!(created.state.config.rules[0].id, "r1");

        let conflict = h
            .service
            .upsert_rule(UpsertRuleParams {
                expected_revision: Some(1),
                rule: direct_rule("r2", "example.org"),
            })
            .expect_err("conflict");
        assert_eq!(conflict.code, ApiErrorCode::RevisionConflict);
        assert_eq!(
            conflict.details.expect("details")["current_revision"],
            json!(2)
        );

        let disabled = h
            .service
            .set_rule_enabled(zen_api::SetRuleEnabledParams {
                expected_revision: None,
                rule_id: "r1".into(),
                enabled: false,
            })
            .expect("disable");
        assert_eq!(disabled.state.revision, 3);
        assert!(!disabled.state.config.rules[0].enabled);

        let removed = h
            .service
            .remove_rule(zen_api::RuleRef {
                expected_revision: Some(3),
                rule_id: "r1".into(),
            })
            .expect("remove");
        assert_eq!(removed.state.revision, 4);
        assert!(removed.state.config.rules.is_empty());
    }

    #[test]
    fn mutations_emit_routing_changed_and_history_appended_events() {
        let mut h = harness("events");
        set_direct_global(&mut h.service);
        let events = h.events.lock().unwrap();
        let names: Vec<&str> = events.iter().map(|event| event.event.as_str()).collect();
        assert!(names.contains(&"history.appended"), "{names:?}");
        assert!(names.contains(&"routing.changed"), "{names:?}");
        let changed = events
            .iter()
            .find(|event| event.event == "routing.changed")
            .expect("changed event");
        assert_eq!(changed.data["revision"], json!(1));
    }

    #[test]
    fn history_pagination_returns_latest_entries_first_page() {
        let mut h = harness("history");
        set_direct_global(&mut h.service);
        h.service
            .upsert_rule(UpsertRuleParams {
                expected_revision: None,
                rule: direct_rule("r1", "example.com"),
            })
            .expect("upsert");
        h.service
            .upsert_rule(UpsertRuleParams {
                expected_revision: None,
                rule: direct_rule("r2", "example.org"),
            })
            .expect("upsert");

        let page = h
            .service
            .history(HistoryQuery {
                limit: 2,
                before_id: None,
            })
            .expect("history");
        assert_eq!(page.entries.len(), 2);
        assert!(page.next_before_id.is_some());
        let older = h
            .service
            .history(HistoryQuery {
                limit: 50,
                before_id: page.next_before_id,
            })
            .expect("older");
        assert!(!older.entries.is_empty());
        assert!(
            older
                .entries
                .iter()
                .all(|entry| entry.id < page.entries[0].id)
        );
    }

    #[test]
    fn settings_roundtrip_and_defaults_enable_auto_apply() {
        let mut h = harness("settings");
        let config = h.service.get_config().expect("config");
        assert!(config.settings.auto_apply);
        assert_eq!(config.settings.schedule.interval_minutes, 60);
        assert_eq!(config.settings.history.max_entries, 1000);
        assert_eq!(config.settings.policy.failure_threshold, 3);

        let updated = h
            .service
            .set_settings(SetSettingsParams {
                expected_revision: None,
                auto_apply: Some(true),
                schedule: Some(zen_core::routing::model::CheckSchedule {
                    run_on_startup: false,
                    periodic_enabled: false,
                    interval_minutes: 15,
                }),
                ..SetSettingsParams::default()
            })
            .expect("settings");
        assert!(updated.auto_apply);
        assert!(updated.periodic_optimization_enabled);
        assert!(!updated.schedule.run_on_startup);
        assert_eq!(updated.schedule.interval_minutes, 15);
    }

    #[test]
    fn export_import_preview_and_apply_roundtrip() {
        let mut h = harness("import");
        set_direct_global(&mut h.service);
        let before = h
            .service
            .upsert_rule(UpsertRuleParams {
                expected_revision: None,
                rule: direct_rule("r1", "example.com"),
            })
            .expect("upsert");

        let document = h.service.export_config().expect("export");
        assert_eq!(document.config.revision, before.state.revision);
        assert_eq!(document.config.routes.len(), 1);

        let mut imported = document.clone();
        imported
            .config
            .routes
            .push(view_to_route(&direct_rule("r2", "example.org"), 1));
        let preview = h
            .service
            .import_preview(ImportPreviewParams {
                document: imported.clone(),
            })
            .expect("preview");
        assert!(preview.valid);
        assert_eq!(preview.diff.added.len(), 1);
        assert_eq!(preview.base_revision, before.state.revision);

        let applied = h
            .service
            .import_apply(ImportApplyParams {
                expected_revision: before.state.revision,
                document: imported,
                overwrite_user_rules: true,
            })
            .expect("apply");
        assert_eq!(applied.state.revision, before.state.revision + 1);
        assert_eq!(applied.state.config.rules.len(), 2);
    }

    #[test]
    fn import_requires_confirmation_before_overwriting_user_rules() {
        let mut h = harness("import-confirm");
        set_direct_global(&mut h.service);
        h.service
            .upsert_rule(UpsertRuleParams {
                expected_revision: None,
                rule: direct_rule("r1", "example.com"),
            })
            .expect("upsert");
        let document = h.service.export_config().expect("export");
        let revision = document.config.revision;
        let mut changed = document;
        changed.config.routes.clear();
        let error = h
            .service
            .import_apply(ImportApplyParams {
                expected_revision: revision,
                document: changed,
                overwrite_user_rules: false,
            })
            .expect_err("confirmation required");
        assert_eq!(error.code, ApiErrorCode::ConfirmationRequired);
    }

    #[test]
    fn catalog_import_is_separate_from_routing_rules() {
        let mut h = harness("catalog");
        set_direct_global(&mut h.service);
        h.service
            .upsert_rule(UpsertRuleParams {
                expected_revision: None,
                rule: direct_rule("r1", "example.com"),
            })
            .expect("upsert");
        let rules_before = h.service.list_routes().expect("routes");

        let mut document = ServiceCatalog::default();
        document.services.push(Service {
            id: "custom".into(),
            name: "Custom".into(),
            group: "general".into(),
            parts: vec![ServicePart {
                id: "main".into(),
                name: "Main".into(),
                kind: PartKind::Domain,
                domains: vec!["custom.example".into()],
                ..ServicePart::default()
            }],
            ..Service::default()
        });
        let preview = h
            .service
            .catalog_import_preview(CatalogImportParams {
                document: document.clone(),
            })
            .expect("preview");
        assert!(preview.valid);
        assert_eq!(preview.diff.added, vec!["custom".to_string()]);
        assert!(preview.diff.removed.is_empty());

        let applied = h
            .service
            .catalog_import_apply(CatalogImportApplyParams { document })
            .expect("apply");
        assert_eq!(applied.added, 1);
        let exported = h.service.catalog_export().expect("export");
        assert!(exported.find_service("custom").is_some());
        assert!(exported.find_service("russia-blacklist").is_none());
        assert!(
            exported
                .separate_lists
                .iter()
                .any(|item| item.id == "russia-blacklist" && !item.enabled)
        );

        let rules_after = h.service.list_routes().expect("routes");
        assert_eq!(rules_before, rules_after);
    }

    #[test]
    fn check_start_completes_asynchronously_and_emits_events() {
        let mut h = harness("check");
        h.fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        let handle = h
            .service
            .check_start(CheckParams {
                strategy_id: Some("base|general.bat".into()),
                targets: Some(Vec::<CheckTarget>::new()),
                ..CheckParams::default()
            })
            .expect("start check");
        assert_eq!(handle.kind, OperationKind::ConnectivityCheck);
        assert_eq!(handle.state, OperationState::Running);

        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        let snapshot = loop {
            let snapshot = h
                .service
                .operation_get(zen_api::OperationRef {
                    operation_id: handle.operation_id.clone(),
                })
                .expect("operation");
            if snapshot.state != OperationState::Running {
                break snapshot;
            }
            assert!(std::time::Instant::now() < deadline, "check timed out");
            thread::sleep(Duration::from_millis(20));
        };
        assert_eq!(
            snapshot.state,
            OperationState::Succeeded,
            "{:?}",
            snapshot.error
        );
        let names: Vec<String> = h
            .events
            .lock()
            .unwrap()
            .iter()
            .map(|event| event.event.clone())
            .collect();
        assert!(
            names.iter().any(|name| name == "operation.started"),
            "{names:?}"
        );
        assert!(
            names.iter().any(|name| name == "operation.completed"),
            "{names:?}"
        );
    }

    #[test]
    fn operation_cancel_marks_running_check_cancelled() {
        let mut h = harness("cancel");
        h.fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        h.supervisor
            .lock()
            .unwrap()
            .set_probe_runner(Arc::new(FakeProbeRunner::new(|_, _| {
                thread::sleep(Duration::from_millis(800));
                Some(zen_platform::probe::CommandOutput {
                    success: true,
                    stdout: "200 0.1".into(),
                })
            })));
        let handle = h
            .service
            .check_start(CheckParams {
                strategy_id: Some("base|general.bat".into()),
                targets: Some(vec![
                    CheckTarget {
                        name: "target-1".into(),
                        url: "https://example.com/".into(),
                    },
                    CheckTarget {
                        name: "target-2".into(),
                        url: "https://example.org/".into(),
                    },
                ]),
                ..CheckParams::default()
            })
            .expect("start check");
        let cancelled = h
            .service
            .operation_cancel(OperationRef {
                operation_id: handle.operation_id.clone(),
            })
            .expect("cancel");
        assert!(
            cancelled.state == OperationState::Running
                || cancelled.state == OperationState::Cancelled
        );

        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        let snapshot = loop {
            let snapshot = h
                .service
                .operation_get(zen_api::OperationRef {
                    operation_id: handle.operation_id.clone(),
                })
                .expect("operation");
            if snapshot.state != OperationState::Running {
                break snapshot;
            }
            assert!(std::time::Instant::now() < deadline, "cancel timed out");
            thread::sleep(Duration::from_millis(20));
        };
        assert_eq!(snapshot.state, OperationState::Cancelled);
    }

    #[test]
    fn operation_cancel_errors_for_finished_or_missing_operations() {
        let h = harness("cancel-errors");
        let manager = OperationManager::new();
        let (snapshot, _cancel) = manager.create(OperationKind::ConnectivityCheck);
        assert_eq!(snapshot.state, OperationState::Running);
        let handle = manager.cancel(&snapshot.operation_id).expect("cancel");
        assert_eq!(handle.operation_id, snapshot.operation_id);
        manager.finish(
            &snapshot.operation_id,
            OperationState::Succeeded,
            None,
            None,
        );
        let error = manager
            .cancel(&snapshot.operation_id)
            .expect_err("already finished");
        assert_eq!(error.code, ApiErrorCode::OperationAlreadyFinished);
        let missing = manager.cancel("op-missing").expect_err("not found");
        assert_eq!(missing.code, ApiErrorCode::OperationNotFound);
        let _ = h;
    }

    #[test]
    fn late_result_does_not_overwrite_finished_operation() {
        let manager = OperationManager::new();
        let (snapshot, _cancel) = manager.create(OperationKind::ConnectivityCheck);
        assert!(
            manager
                .finish(
                    &snapshot.operation_id,
                    OperationState::Cancelled,
                    None,
                    None
                )
                .is_some()
        );
        assert!(
            manager
                .finish(
                    &snapshot.operation_id,
                    OperationState::Succeeded,
                    None,
                    None
                )
                .is_none()
        );
        let after = manager.get(&snapshot.operation_id).expect("operation");
        assert_eq!(after.state, OperationState::Cancelled);
    }

    #[test]
    fn scheduler_skips_when_routing_is_not_configured() {
        let mut h = harness("scheduler-unconfigured");
        assert!(
            h.service
                .run_scheduled_checks(1_000)
                .expect("startup tick")
                .is_none()
        );
        assert!(h.service.operations().active().is_none());
    }

    #[test]
    fn background_cancellation_ignores_manual_operations() {
        let manager = OperationManager::new();
        let (_background, background_cancel) =
            manager.create_with_origin(OperationKind::ConnectivityCheck, true);
        let (_manual, manual_cancel) =
            manager.create_with_origin(OperationKind::ConnectivityCheck, false);
        assert_eq!(manager.cancel_background(), 1);
        assert!(background_cancel.load(Ordering::Relaxed));
        assert!(!manual_cancel.load(Ordering::Relaxed));
    }

    #[test]
    fn scheduler_skips_automatic_checks_while_engine_runs() {
        let mut h = harness("scheduler-running");
        configure_routing(&mut h);
        h.fake
            .state
            .ready_after_spawn
            .store(true, std::sync::atomic::Ordering::SeqCst);
        {
            let mut supervisor = h.supervisor.lock().unwrap();
            let state = supervisor.start(ZAPRET).expect("start zapret");
            assert!(state.is_running());
        }
        assert!(
            h.service
                .run_scheduled_checks(1_000)
                .expect("startup tick")
                .is_none()
        );
        assert!(h.service.operations().active().is_none());
        assert!(
            h.service
                .run_scheduled_checks(1_001)
                .expect("next tick")
                .is_none()
        );
    }

    #[test]
    fn scheduler_retries_startup_check_after_engine_stops() {
        let mut h = harness("scheduler-startup-retry");
        configure_routing(&mut h);
        h.service.pending_recheck.store(false, Ordering::Relaxed);
        h.fake
            .state
            .ready_after_spawn
            .store(true, std::sync::atomic::Ordering::SeqCst);
        {
            let mut supervisor = h.supervisor.lock().unwrap();
            let state = supervisor.start(ZAPRET).expect("start zapret");
            assert!(state.is_running());
        }
        assert!(
            h.service
                .run_scheduled_checks(1_000)
                .expect("startup tick while running")
                .is_none()
        );
        assert!(!h.service.startup_checked);
        assert!(h.service.last_check_ms.is_none());
        {
            let mut supervisor = h.supervisor.lock().unwrap();
            let _ = supervisor.stop(ZAPRET);
        }
        let handle = h
            .service
            .run_scheduled_checks(1_001)
            .expect("startup tick after stop")
            .expect("startup check retried");
        assert_eq!(handle.kind, OperationKind::ConnectivityCheck);
        assert!(h.service.startup_checked);
    }

    #[test]
    fn scheduler_state_persists_across_service_restart() {
        let mut h = harness("scheduler-persist");
        configure_routing(&mut h);
        h.service.pending_recheck.store(false, Ordering::Relaxed);
        let handle = h
            .service
            .run_scheduled_checks(1_000)
            .expect("startup tick")
            .expect("startup check");
        assert_eq!(handle.kind, OperationKind::ConnectivityCheck);
        assert!(h.service.startup_checked);
        let restored = RoutingService::new(Arc::clone(&h.supervisor), None);
        assert!(restored.startup_checked);
        assert_eq!(restored.last_check_ms, Some(1_000));
    }

    #[test]
    fn scheduler_retains_pending_recheck_while_engine_runs() {
        let mut h = harness("scheduler-recheck-retry");
        configure_routing(&mut h);
        h.service.pending_recheck.store(true, Ordering::Relaxed);
        h.fake
            .state
            .ready_after_spawn
            .store(true, std::sync::atomic::Ordering::SeqCst);
        {
            let mut supervisor = h.supervisor.lock().unwrap();
            let state = supervisor.start(ZAPRET).expect("start zapret");
            assert!(state.is_running());
        }
        assert!(
            h.service
                .run_scheduled_checks(2_000)
                .expect("tick while running")
                .is_none()
        );
        assert!(h.service.pending_recheck.load(Ordering::Relaxed));
        {
            let mut supervisor = h.supervisor.lock().unwrap();
            let _ = supervisor.stop(ZAPRET);
        }
        let handle = h
            .service
            .run_scheduled_checks(2_001)
            .expect("tick after stop")
            .expect("pending recheck started");
        assert_eq!(handle.kind, OperationKind::ConnectivityCheck);
    }

    #[test]
    fn scheduler_runs_startup_and_periodic_checks() {
        let mut h = harness("scheduler");
        configure_routing(&mut h);
        let first = h
            .service
            .run_scheduled_checks(1_000)
            .expect("startup tick")
            .expect("startup check");
        assert_eq!(first.kind, OperationKind::ConnectivityCheck);
        assert!(
            h.service
                .run_scheduled_checks(1_001)
                .expect("second tick")
                .is_none()
        );

        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        loop {
            assert!(
                h.service.operations().active().is_none() || std::time::Instant::now() < deadline
            );
            if h.service.operations().active().is_none() {
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        let later = h
            .service
            .run_scheduled_checks(1_000 + 60 * 60 * 1000)
            .expect("periodic tick")
            .expect("periodic check");
        assert_eq!(later.kind, OperationKind::ConnectivityCheck);

        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        loop {
            assert!(
                h.service.operations().active().is_none() || std::time::Instant::now() < deadline
            );
            if h.service.operations().active().is_none() {
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        h.service
            .set_settings(SetSettingsParams {
                expected_revision: None,
                schedule: Some(zen_core::routing::model::CheckSchedule {
                    run_on_startup: false,
                    periodic_enabled: false,
                    interval_minutes: 15,
                }),
                ..SetSettingsParams::default()
            })
            .expect("disable periodic checks");
        assert!(
            h.service
                .run_scheduled_checks(1_000 + 2 * 60 * 60 * 1000)
                .expect("disabled tick")
                .is_none()
        );
    }

    #[test]
    fn handle_request_envelope_validates_version_and_method() {
        let mut h = harness("envelope");
        let bad_version = h.service.handle_request(ApiRequest {
            api_version: 2,
            id: "req-1".into(),
            method: "api.info".into(),
            params: json!({}),
        });
        assert!(!bad_version.ok);
        assert_eq!(
            bad_version.error.as_ref().unwrap().code,
            ApiErrorCode::UnsupportedVersion
        );

        let unknown = h.service.handle_request(ApiRequest {
            api_version: API_VERSION,
            id: "req-2".into(),
            method: "routing.nope".into(),
            params: json!({}),
        });
        assert!(!unknown.ok);
        assert_eq!(
            unknown.error.as_ref().unwrap().code,
            ApiErrorCode::UnknownMethod
        );

        let ok = h.service.handle_request(ApiRequest {
            api_version: API_VERSION,
            id: "req-3".into(),
            method: "routing.get_state".into(),
            params: json!({}),
        });
        assert!(ok.ok, "{:?}", ok.error);
        assert_eq!(ok.result.unwrap()["revision"], json!(0));
    }

    #[test]
    fn autoselect_apply_preserves_user_and_pinned_rules_by_default() {
        let mut config = RoutingConfig::default();
        config.global.manual = false;
        config.global.strategy = RouteStrategy::Direct;
        config.routes = vec![
            view_to_route(&direct_rule("user-1", "user.example"), 1),
            Route {
                id: "pin-1".into(),
                enabled: true,
                target: RouteTarget::Domains {
                    hostlist: vec!["pinned.example".into()],
                },
                strategy: RouteStrategy::Direct,
                priority: 100,
                pinned: true,
                source: RouteSource::User,
                revision: 1,
            },
            view_to_route(
                &RouteRuleView {
                    id: "smart-old".into(),
                    enabled: true,
                    hostlist: vec!["old.example".into()],
                    service_id: String::new(),
                    strategy: RouteStrategy::Direct,
                    priority: 100,
                    pinned: false,
                    source: RouteSource::Smart,
                },
                1,
            ),
        ];
        let new_rules = vec![RouteRuleView {
            id: String::new(),
            enabled: true,
            hostlist: vec!["user.example".into(), "fresh.example".into()],
            service_id: String::new(),
            strategy: RouteStrategy::Direct,
            priority: 100,
            pinned: false,
            source: RouteSource::Smart,
        }];
        apply_autoselect_to_config(
            &mut config,
            new_rules.clone(),
            Some("base|general.bat".into()),
            true,
            false,
        );
        let ids: Vec<&str> = config
            .routes
            .iter()
            .map(|route| route.id.as_str())
            .collect();
        assert!(ids.contains(&"user-1"), "{ids:?}");
        assert!(ids.contains(&"pin-1"), "{ids:?}");
        assert!(ids.contains(&"smart-old"), "{ids:?}");
        assert_eq!(ids.len(), 3);
        assert_eq!(
            config.global.strategy,
            RouteStrategy::zapret("base|general.bat", Vec::new())
        );
        let smart = config
            .routes
            .iter()
            .find(|route| route.source == RouteSource::Smart)
            .expect("smart rule");
        match &smart.target {
            RouteTarget::Domains { hostlist } => {
                assert_eq!(hostlist, &vec!["fresh.example".to_string()]);
            }
            other => panic!("unexpected target: {other:?}"),
        }

        apply_autoselect_to_config(
            &mut config,
            new_rules,
            Some("base|general.bat".into()),
            true,
            true,
        );
        let ids: Vec<&str> = config
            .routes
            .iter()
            .map(|route| route.id.as_str())
            .collect();
        assert!(!ids.contains(&"user-1"), "{ids:?}");
        assert!(ids.contains(&"pin-1"), "{ids:?}");
        assert_eq!(ids.len(), 2);
    }

    #[test]
    fn autoselect_apply_keeps_manual_global_route() {
        let mut config = RoutingConfig::default();
        config.global.manual = true;
        config.global.strategy = RouteStrategy::Direct;
        apply_autoselect_to_config(
            &mut config,
            Vec::new(),
            Some("base|general.bat".into()),
            true,
            false,
        );
        assert_eq!(config.global.strategy, RouteStrategy::Direct);
    }

    #[test]
    fn legacy_list_actions_reports_api_versions_and_methods() {
        let registry = Registry::new();
        let request = ActionRequest::new("list_actions");
        let (supervisor, _fake) = {
            let paths = paths("list-actions");
            let fake = FakePlatform::new();
            let supervisor =
                Supervisor::with_platform(paths, Box::new(fake.clone())).expect("supervisor");
            (supervisor, fake)
        };
        let mut supervisor = supervisor;
        let mut sink = |_value: Value| {};
        let reply = registry.dispatch(&mut supervisor, &request, &mut sink);
        assert!(reply.ok);
        let payload = reply.payload.expect("payload");
        assert_eq!(payload["api_versions"], json!([API_VERSION]));
        let methods: Vec<String> =
            serde_json::from_value(payload["methods"].clone()).expect("methods");
        assert!(methods.iter().any(|method| method == "routing.get_state"));
        assert!(methods.iter().any(|method| method == "check.start"));
    }

    fn wait_operation(service: &mut RoutingService, operation_id: &str) -> OperationSnapshot {
        let deadline = std::time::Instant::now() + Duration::from_secs(10);
        loop {
            let snapshot = service
                .operation_get(zen_api::OperationRef {
                    operation_id: operation_id.to_string(),
                })
                .expect("operation");
            if snapshot.state != OperationState::Running {
                return snapshot;
            }
            assert!(std::time::Instant::now() < deadline, "operation timed out");
            thread::sleep(Duration::from_millis(20));
        }
    }

    fn configure_probe(h: &mut Harness) {
        h.fake.state.ready_after_spawn.store(true, Ordering::SeqCst);
        h.supervisor
            .lock()
            .unwrap()
            .set_probe_runner(Arc::new(FakeProbeRunner::new(|_, args| {
                let joined = args.join(" ");
                let stdout = if joined.contains("b.example") {
                    "000 0".to_string()
                } else if args.iter().any(|arg| arg == "-c") {
                    "Reply from 127.0.0.1: bytes=32 time=12ms TTL=64".to_string()
                } else {
                    "200 0.05".to_string()
                };
                Some(zen_platform::probe::CommandOutput {
                    success: true,
                    stdout,
                })
            })));
        h.supervisor
            .lock()
            .unwrap()
            .set_probe_tools(Some(ProbeTools {
                curl: Some("curl".into()),
                ping: Some("ping".into()),
            }));
    }

    fn autoselect_targets() -> Vec<CheckTarget> {
        vec![
            CheckTarget {
                name: "A".into(),
                url: "https://a.example/".into(),
            },
            CheckTarget {
                name: "B".into(),
                url: "https://b.example/".into(),
            },
        ]
    }

    #[test]
    fn autoselect_start_returns_a_proposal_without_changing_configuration() {
        let mut h = harness("autoselect-proposal");
        configure_probe(&mut h);
        let before = h.service.get_config().expect("config");

        let first_handle = h
            .service
            .autoselect_start(AutoselectParams {
                targets: Some(autoselect_targets()),
                ..AutoselectParams::default()
            })
            .expect("autoselect start");
        let first = wait_operation(&mut h.service, &first_handle.operation_id);
        assert_eq!(first.state, OperationState::Succeeded, "{:?}", first.error);
        let OperationResult::Autoselect(first_result) = first.result.expect("result") else {
            panic!("expected autoselect result");
        };
        assert_eq!(first_result.status, "ok");
        let proposal = first_result.proposal.expect("proposal");
        assert_eq!(
            proposal.base_strategy_id.as_deref(),
            Some("base|general.bat")
        );
        assert!(proposal.base_strategy_changed);
        assert!(proposal.diff.global_changed);
        assert!(!proposal.ready);
        assert_eq!(proposal.candidate_observations, 1);
        assert_eq!(proposal.required_stable_observations, 2);
        assert!(
            proposal
                .reasons
                .iter()
                .any(|reason| reason.contains("awaiting_stable_observations"))
        );
        assert_eq!(proposal.uncovered.len(), 1);
        assert_eq!(proposal.uncovered[0].domains, vec!["b.example"]);
        assert_eq!(proposal.uncovered[0].suggestion, "retry_check");
        assert!(
            proposal
                .reasons
                .iter()
                .any(|reason| reason.contains("uncovered domain"))
        );

        // The scan populated the proposal but left the configuration alone.
        let after = h.service.get_config().expect("config after");
        assert_eq!(after.revision, before.revision);
        assert_eq!(after.rules, before.rules);
        assert_eq!(after.global.strategy, before.global.strategy);
        let history_path =
            zen_core::routing::history::HistoryStore::path_in(&h.service.paths.data_dir);
        let history = zen_core::routing::history::HistoryStore::open(&history_path).unwrap();
        assert!(history.history().last_stable.is_none());

        let second_handle = h
            .service
            .autoselect_start(AutoselectParams {
                targets: Some(autoselect_targets()),
                ..AutoselectParams::default()
            })
            .expect("second autoselect");
        let second = wait_operation(&mut h.service, &second_handle.operation_id);
        let OperationResult::Autoselect(second_result) = second.result.expect("result") else {
            panic!("expected autoselect result");
        };
        let second_proposal = second_result.proposal.expect("proposal");
        assert!(second_proposal.ready);
        assert_eq!(second_proposal.candidate_observations, 2);
        assert_eq!(second_proposal.signature, proposal.signature);

        let ready_events = h
            .events
            .lock()
            .unwrap()
            .iter()
            .filter(|event| event.event == "routing.proposal_ready")
            .count();
        assert_eq!(ready_events, 2);
    }

    #[test]
    fn autoselect_without_strategies_warns_and_keeps_last_stable() {
        let mut h = harness("autoselect-empty");
        let paths = {
            let guard = h.supervisor.lock().unwrap();
            guard.paths.clone()
        };
        std::fs::remove_file(paths.base_zapret_runtime().join("general.bat")).unwrap();
        let handle = h
            .service
            .autoselect_start(AutoselectParams {
                targets: Some(autoselect_targets()),
                ..AutoselectParams::default()
            })
            .expect("autoselect start");
        let snapshot = wait_operation(&mut h.service, &handle.operation_id);
        assert_eq!(
            snapshot.state,
            OperationState::Succeeded,
            "{:?}",
            snapshot.error
        );
        let OperationResult::Autoselect(result) = snapshot.result.expect("result") else {
            panic!("expected autoselect result");
        };
        assert_eq!(result.status, "no_working_strategy");
        let proposal = result.proposal.expect("proposal");
        assert!(!proposal.ready);
        assert!(proposal.proposed_rules.is_empty());
        assert!(
            proposal
                .reasons
                .iter()
                .any(|reason| reason.contains("no_working_strategy"))
        );
        let history_path = zen_core::routing::history::HistoryStore::path_in(&paths.data_dir);
        let history = zen_core::routing::history::HistoryStore::open(&history_path).unwrap();
        assert!(history.history().last_stable.is_none());
        let apply = h
            .service
            .autoselect_apply(AutoselectApplyParams {
                operation_id: handle.operation_id,
                expected_revision: None,
                apply_base_strategy: true,
                restart_engine: true,
                overwrite_user_rules: false,
            })
            .expect_err("no usable proposal");
        assert_eq!(apply.code, ApiErrorCode::InvalidParams);
        let events = h.events.lock().unwrap();
        assert!(
            events
                .iter()
                .any(|event| event.event == "routing.problems_detected"
                    && event.data["severity"] == "warning")
        );
    }

    #[test]
    fn repeated_failed_checks_degrade_and_scheduler_prepares_a_proposal() {
        let mut h = harness("degraded");
        configure_routing(&mut h);
        let before = h.service.get_config().expect("config");
        for _ in 0..3 {
            let handle = h
                .service
                .check_start(CheckParams {
                    strategy_id: Some("base|general.bat".into()),
                    targets: Some(autoselect_targets()),
                    ..CheckParams::default()
                })
                .expect("check start");
            let snapshot = wait_operation(&mut h.service, &handle.operation_id);
            assert_eq!(snapshot.state, OperationState::Failed);
        }
        let stability = StabilityState::load(StabilityState::path_in(&h.service.paths.data_dir))
            .expect("stability");
        assert!(stability.degraded);
        assert_eq!(stability.consecutive_failures, 3);
        assert!(stability.pending_degraded_proposal);
        let events = h.events.lock().unwrap();
        assert!(events.iter().any(|event| {
            event.event == "routing.problems_detected"
                && event.data["degraded"] == json!(true)
                && event.data["severity"] == json!("error")
        }));
        drop(events);

        let tick = h
            .service
            .run_scheduled_checks(10_000)
            .expect("scheduler tick")
            .expect("degraded proposal start");
        assert_eq!(tick.kind, OperationKind::Autoselect);
        let snapshot = wait_operation(&mut h.service, &tick.operation_id);
        assert_eq!(
            snapshot.state,
            OperationState::Succeeded,
            "{:?}",
            snapshot.error
        );
        let after = h.service.get_config().expect("config after");
        assert_eq!(after.revision, before.revision);
        assert_eq!(after.rules, before.rules);
        let events = h.events.lock().unwrap();
        assert!(
            events
                .iter()
                .any(|event| event.event == "routing.proposal_ready")
        );
    }

    #[test]
    fn startup_check_reports_problems_but_does_not_change_configuration() {
        let mut h = harness("startup-check");
        configure_routing(&mut h);
        let before = h.service.get_config().expect("config");
        let handle = h
            .service
            .run_scheduled_checks(1_000)
            .expect("startup tick")
            .expect("startup check");
        assert_eq!(handle.kind, OperationKind::ConnectivityCheck);
        let snapshot = wait_operation(&mut h.service, &handle.operation_id);
        assert_ne!(snapshot.state, OperationState::Running);
        let after = h.service.get_config().expect("config after");
        assert_eq!(before, after);
    }
    #[test]
    fn service_modes_create_and_remove_individual_routes() {
        let mut h = harness("service-modes");
        ensure_valid_general_strategy(&h);
        let own = h
            .service
            .set_service_mode(SetServiceModeParams {
                expected_revision: None,
                service_id: "discord".into(),
                mode: ServiceRoutingMode::Own,
                strategy_id: "base|general.bat".into(),
                sections: Vec::new(),
            })
            .expect("own mode");
        let rule = own
            .state
            .config
            .rules
            .iter()
            .find(|rule| rule.id == "service:discord")
            .expect("service route");
        assert_eq!(rule.service_id, "discord");
        assert_eq!(
            rule.strategy,
            RouteStrategy::zapret("base|general.bat", Vec::new())
        );
        assert!(rule.pinned);
        assert_eq!(
            own.state
                .config
                .service_modes
                .get("discord")
                .map(|mode| mode.mode),
            Some(ServiceRoutingMode::Own)
        );

        let general = h
            .service
            .set_service_mode(SetServiceModeParams {
                expected_revision: None,
                service_id: "discord".into(),
                mode: ServiceRoutingMode::General,
                strategy_id: String::new(),
                sections: Vec::new(),
            })
            .expect("general mode");
        assert!(
            !general
                .state
                .config
                .rules
                .iter()
                .any(|rule| rule.id == "service:discord")
        );
        assert_eq!(
            general
                .state
                .config
                .service_modes
                .get("discord")
                .map(|mode| mode.mode),
            Some(ServiceRoutingMode::General)
        );

        let auto = h
            .service
            .set_service_mode(SetServiceModeParams {
                expected_revision: None,
                service_id: "discord".into(),
                mode: ServiceRoutingMode::Auto,
                strategy_id: String::new(),
                sections: Vec::new(),
            })
            .expect("auto mode");
        assert!(!auto.state.config.service_modes.contains_key("discord"));
    }

    #[test]
    fn service_route_reaches_engine_routing_rules() {
        let mut h = harness("service-route-engine");
        ensure_valid_general_strategy(&h);
        h.service
            .set_service_mode(SetServiceModeParams {
                expected_revision: None,
                service_id: "discord".into(),
                mode: ServiceRoutingMode::Own,
                strategy_id: "base|general.bat".into(),
                sections: Vec::new(),
            })
            .expect("own mode");
        let settings_rules = h
            .supervisor
            .lock()
            .unwrap()
            .settings
            .get()
            .routing_rules
            .clone();
        let engine_rule = settings_rules
            .iter()
            .find(|rule| rule.get("id").and_then(Value::as_str) == Some("service:discord"))
            .expect("service route projected to engine rules");
        assert!(
            engine_rule
                .get("hostlist")
                .and_then(Value::as_array)
                .is_some_and(|items| !items.is_empty())
        );
        assert_eq!(
            engine_rule.get("strategy_id").and_then(Value::as_str),
            Some("base|general.bat")
        );
        h.service
            .set_service_mode(SetServiceModeParams {
                expected_revision: None,
                service_id: "discord".into(),
                mode: ServiceRoutingMode::General,
                strategy_id: String::new(),
                sections: Vec::new(),
            })
            .expect("general mode");
        let settings_rules = h
            .supervisor
            .lock()
            .unwrap()
            .settings
            .get()
            .routing_rules
            .clone();
        assert!(
            !settings_rules
                .iter()
                .any(|rule| rule.get("id").and_then(Value::as_str) == Some("service:discord"))
        );
    }

    #[test]
    fn rollback_restores_previous_stable_configuration() {
        let mut h = harness("rollback");
        ensure_valid_general_strategy(&h);
        h.service
            .set_global(SetGlobalParams {
                expected_revision: None,
                strategy: RouteStrategy::zapret("base|general.bat", Vec::new()),
                manual: true,
            })
            .expect("first global");
        h.service
            .set_global(SetGlobalParams {
                expected_revision: None,
                strategy: RouteStrategy::Direct,
                manual: true,
            })
            .expect("second global");
        assert_eq!(
            h.service.get_config().expect("config").global.strategy,
            RouteStrategy::Direct
        );
        let rolled = h
            .service
            .rollback_last_stable(RollbackLastStableParams::default())
            .expect("rollback");
        assert_eq!(
            rolled.state.config.global.strategy,
            RouteStrategy::zapret("base|general.bat", Vec::new())
        );
    }
}
