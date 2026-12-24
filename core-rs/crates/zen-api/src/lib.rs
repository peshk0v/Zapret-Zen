//! Transport-independent API contract for routing (v1).
//!
//! The same typed structures are used by the JSON sidecar dispatcher and by a
//! future Tauri host that calls `RoutingService` directly. No Qt/OS/UI types
//! live here.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub use zen_core::routing::RoutingIssue;
pub use zen_core::routing::catalog::{
    PartKind, Provenance, SeparateListArtifact, Service, ServiceCatalog, ServiceGroup, ServicePart,
    SourceInfo, TestTarget,
};
pub use zen_core::routing::history::{HistoryAction, RoutingHistoryEntry, StableSnapshot};
pub use zen_core::routing::model::{
    AntiFlapPolicy, CheckSchedule, GlobalRoute, HistoryRetention, Route, RouteSource,
    RouteStrategy, RouteTarget, RoutingConfig, RoutingSettings, ServiceModeEntry,
    ServiceRoutingMode,
};

pub const API_VERSION: u32 = 1;

fn empty_object() -> Value {
    Value::Object(Default::default())
}

fn default_true() -> bool {
    true
}

fn default_limit() -> u32 {
    50
}

#[derive(Debug, Clone, Deserialize)]
pub struct ApiRequest {
    pub api_version: u32,
    #[serde(default)]
    pub id: String,
    pub method: String,
    #[serde(default = "empty_object")]
    pub params: Value,
}

#[derive(Debug, Clone, Serialize)]
pub struct ApiResponse {
    pub api_version: u32,
    pub id: String,
    pub method: String,
    pub ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<ApiError>,
}

impl ApiResponse {
    pub fn ok(id: impl Into<String>, method: impl Into<String>, result: Value) -> Self {
        Self {
            api_version: API_VERSION,
            id: id.into(),
            method: method.into(),
            ok: true,
            result: Some(result),
            error: None,
        }
    }

    pub fn failed(id: impl Into<String>, method: impl Into<String>, error: ApiError) -> Self {
        Self {
            api_version: API_VERSION,
            id: id.into(),
            method: method.into(),
            ok: false,
            result: None,
            error: Some(error),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApiEvent {
    pub api_version: u32,
    pub event: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub operation_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub seq: Option<u64>,
    #[serde(default)]
    pub data: Value,
}

impl ApiEvent {
    pub fn new(event: impl Into<String>, data: Value) -> Self {
        Self {
            api_version: API_VERSION,
            event: event.into(),
            operation_id: None,
            seq: None,
            data,
        }
    }

    pub fn operation(event: impl Into<String>, operation_id: impl Into<String>) -> Self {
        Self {
            api_version: API_VERSION,
            event: event.into(),
            operation_id: Some(operation_id.into()),
            seq: None,
            data: Value::Null,
        }
    }

    pub fn with_data(mut self, data: Value) -> Self {
        self.data = data;
        self
    }

    pub fn with_seq(mut self, seq: u64) -> Self {
        self.seq = Some(seq);
        self
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApiError {
    pub code: ApiErrorCode,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub details: Option<Value>,
    pub retryable: bool,
}

impl ApiError {
    pub fn new(code: ApiErrorCode, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            details: None,
            retryable: false,
        }
    }

    pub fn with_details(mut self, details: Value) -> Self {
        self.details = Some(details);
        self
    }

    pub fn retryable(mut self, retryable: bool) -> Self {
        self.retryable = retryable;
        self
    }

    pub fn invalid_params(message: impl Into<String>) -> Self {
        Self::new(ApiErrorCode::InvalidParams, message)
    }

    pub fn validation_failed(issues: Vec<RoutingIssue>) -> Self {
        Self::new(ApiErrorCode::ValidationFailed, "validation failed")
            .with_details(serde_json::json!({ "issues": issues }))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApiErrorCode {
    UnsupportedVersion,
    UnknownMethod,
    InvalidParams,
    NotFound,
    RevisionConflict,
    ValidationFailed,
    ConfirmationRequired,
    OperationNotFound,
    OperationAlreadyFinished,
    OperationInProgress,
    Cancelled,
    Busy,
    PermissionDenied,
    PathNotAllowed,
    PlatformUnavailable,
    EngineUnavailable,
    EngineError,
    Io,
    Internal,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Capabilities {
    pub zapret: bool,
    pub direct: bool,
    pub vpn: bool,
    pub autoselect: bool,
    pub import_export: bool,
    pub schedule: bool,
}

impl Default for Capabilities {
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

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApiInfo {
    pub api_version: u32,
    pub core_version: String,
    pub protocol_version: u32,
    pub catalog_version: String,
    pub capabilities: Capabilities,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CheckTarget {
    pub name: String,
    pub url: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ServicePartView {
    pub id: String,
    pub name: String,
    pub kind: String,
    pub domains: Vec<String>,
    pub ips: Vec<String>,
    pub test_targets: Vec<CheckTarget>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ServiceView {
    pub id: String,
    pub name: String,
    pub group: String,
    pub icon: String,
    pub always_apply: bool,
    pub selected: bool,
    pub parts: Vec<ServicePartView>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StrategyView {
    pub id: String,
    pub name: String,
    pub bundle: String,
    pub sections: Vec<String>,
    pub available: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct RouteRuleView {
    pub id: String,
    pub enabled: bool,
    pub hostlist: Vec<String>,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub service_id: String,
    pub strategy: RouteStrategy,
    pub priority: i32,
    pub pinned: bool,
    pub source: RouteSource,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GlobalRouteView {
    pub strategy: RouteStrategy,
    pub manual: bool,
    pub exclude_hosts: Vec<String>,
    pub exclude_ips: Vec<String>,
}

impl From<&GlobalRoute> for GlobalRouteView {
    fn from(route: &GlobalRoute) -> Self {
        Self {
            strategy: route.strategy.clone(),
            manual: route.manual,
            exclude_hosts: route.exclude_hosts.clone(),
            exclude_ips: route.exclude_ips.clone(),
        }
    }
}

impl GlobalRouteView {
    pub fn to_global(&self, revision: u32) -> GlobalRoute {
        GlobalRoute {
            strategy: self.strategy.clone(),
            manual: self.manual,
            exclude_hosts: self.exclude_hosts.clone(),
            exclude_ips: self.exclude_ips.clone(),
            revision,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RoutingConfigView {
    pub schema_version: u32,
    pub revision: u64,
    pub global: GlobalRouteView,
    pub rules: Vec<RouteRuleView>,
    pub selected_service_ids: Vec<String>,
    #[serde(default)]
    pub service_modes: BTreeMap<String, ServiceModeEntry>,
    pub settings: RoutingSettings,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct UncoveredService {
    pub service_id: String,
    pub part_id: Option<String>,
    pub domains: Vec<String>,
    pub reason: String,
    pub suggestion: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RoutingState {
    pub revision: u64,
    pub config: RoutingConfigView,
    pub issues: Vec<RoutingIssue>,
    pub engine_running: bool,
    pub applied_revision: Option<u64>,
    pub last_applied_at_unix_ms: Option<u64>,
    pub last_stable_revision: Option<u64>,
    #[serde(default)]
    pub last_check_at_unix_ms: Option<u64>,
    #[serde(default)]
    pub degraded: bool,
    pub active_operation: Option<OperationHandle>,
    pub uncovered: Vec<UncoveredService>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RoutingMutation {
    pub state: RoutingState,
    pub runtime_rebuilt: bool,
    pub restart_required: bool,
    pub history_entry_id: u64,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct SetGlobalParams {
    pub expected_revision: Option<u64>,
    pub strategy: RouteStrategy,
    pub manual: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct UpsertRuleParams {
    #[serde(default)]
    pub expected_revision: Option<u64>,
    pub rule: RouteRuleView,
}

#[derive(Debug, Clone, Deserialize)]
pub struct SetServiceModeParams {
    #[serde(default)]
    pub expected_revision: Option<u64>,
    pub service_id: String,
    pub mode: ServiceRoutingMode,
    #[serde(default)]
    pub strategy_id: String,
    #[serde(default)]
    pub sections: Vec<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct RollbackLastStableParams {
    pub expected_revision: Option<u64>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct RuleRef {
    #[serde(default)]
    pub expected_revision: Option<u64>,
    pub rule_id: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct SetRuleEnabledParams {
    #[serde(default)]
    pub expected_revision: Option<u64>,
    pub rule_id: String,
    pub enabled: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ReorderRulesParams {
    #[serde(default)]
    pub expected_revision: Option<u64>,
    pub ordered_rule_ids: Vec<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ReplaceRulesParams {
    #[serde(default)]
    pub expected_revision: Option<u64>,
    pub rules: Vec<RouteRuleView>,
    #[serde(default)]
    pub overwrite_user_rules: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct SetSettingsParams {
    pub expected_revision: Option<u64>,
    pub auto_apply: Option<bool>,
    pub periodic_optimization_enabled: Option<bool>,
    pub schedule: Option<CheckSchedule>,
    pub policy: Option<AntiFlapPolicy>,
    pub history: Option<HistoryRetention>,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct CheckParams {
    pub strategy_id: Option<String>,
    pub targets: Option<Vec<CheckTarget>>,
    pub ipset_mode: Option<String>,
    pub game_filter_mode: Option<String>,
    pub restore_runtime: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct AutoselectParams {
    pub ipset_mode: Option<String>,
    pub game_filter_mode: Option<String>,
    pub targets: Option<Vec<CheckTarget>>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct AutoselectApplyParams {
    pub operation_id: String,
    #[serde(default)]
    pub expected_revision: Option<u64>,
    #[serde(default = "default_true")]
    pub apply_base_strategy: bool,
    #[serde(default = "default_true")]
    pub restart_engine: bool,
    #[serde(default)]
    pub overwrite_user_rules: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct OperationRef {
    pub operation_id: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OperationHandle {
    pub operation_id: String,
    pub kind: OperationKind,
    pub state: OperationState,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OperationKind {
    ConnectivityCheck,
    Autoselect,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum OperationState {
    Running,
    Succeeded,
    Failed,
    Cancelled,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CheckProgress {
    pub current: u32,
    pub total: u32,
    pub target: String,
    pub strategy_id: Option<String>,
    pub status: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StrategyScanView {
    pub strategy_id: String,
    pub status: String,
    pub error: String,
    pub covered: Vec<String>,
    pub covered_count: usize,
    pub average_latency_ms: Option<f64>,
    pub latencies: BTreeMap<String, f64>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AutoselectProgress {
    pub stage: String,
    pub strategy_index: u32,
    pub strategy_total: u32,
    pub strategy_id: String,
    pub strategy_name: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub scan: Option<StrategyScanView>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "op", content = "data", rename_all = "snake_case")]
pub enum OperationProgress {
    Check(CheckProgress),
    Autoselect(AutoselectProgress),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CheckResult {
    pub status: String,
    pub strategy_id: String,
    pub passed_targets: u32,
    pub total_targets: u32,
    pub failed_targets: Vec<String>,
    pub blocked_targets: Vec<String>,
    pub skipped_targets: Vec<String>,
    #[serde(default)]
    pub effective_route: bool,
    #[serde(default)]
    pub checked_at_unix_ms: Option<u64>,
    pub issues: Vec<RoutingIssue>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AutoselectProposal {
    pub base_strategy_id: Option<String>,
    pub base_strategy_changed: bool,
    pub proposed_rules: Vec<RouteRuleView>,
    pub preserved_rules: Vec<RouteRuleView>,
    pub diff: ProposalDiff,
    pub uncovered: Vec<UncoveredService>,
    pub reasons: Vec<String>,
    pub ready: bool,
    pub degraded: bool,
    pub candidate_observations: u32,
    pub required_stable_observations: u32,
    pub signature: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AutoselectResult {
    pub status: String,
    pub cancelled: bool,
    pub base_strategy_id: Option<String>,
    pub base_name: String,
    pub base_bundle: String,
    #[serde(default)]
    pub base_covered: Vec<String>,
    pub rules: Vec<RouteRuleView>,
    pub uncovered: Vec<String>,
    pub domains: Vec<String>,
    pub scanned: Vec<String>,
    pub strategies_total: u32,
    pub covered_count: u32,
    pub domains_count: u32,
    pub average_latency_ms: Option<f64>,
    pub ipset_mode: String,
    pub game_filter_mode: String,
    pub scans: Vec<StrategyScanView>,
    #[serde(default)]
    pub reasons: Vec<String>,
    #[serde(default)]
    pub proposal: Option<Box<AutoselectProposal>>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "op", content = "data", rename_all = "snake_case")]
pub enum OperationResult {
    Check(CheckResult),
    Autoselect(AutoselectResult),
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct OperationSnapshot {
    pub operation_id: String,
    pub kind: OperationKind,
    pub state: OperationState,
    pub progress: Option<OperationProgress>,
    pub result: Option<OperationResult>,
    pub error: Option<ApiError>,
    pub started_at_unix_ms: u64,
    pub finished_at_unix_ms: Option<u64>,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(default)]
pub struct HistoryQuery {
    #[serde(default = "default_limit")]
    pub limit: u32,
    pub before_id: Option<u64>,
}

impl Default for HistoryQuery {
    fn default() -> Self {
        Self {
            limit: default_limit(),
            before_id: None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HistoryPage {
    pub entries: Vec<RoutingHistoryEntry>,
    pub next_before_id: Option<u64>,
    pub retention: HistoryRetention,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RoutingExportDocument {
    pub schema_version: u32,
    pub exported_at: String,
    pub config: RoutingConfig,
    pub settings: RoutingSettings,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ImportPreviewParams {
    pub document: RoutingExportDocument,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RouteRuleDiff {
    pub before: RouteRuleView,
    pub after: RouteRuleView,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ProposalDiff {
    #[serde(default)]
    pub added: Vec<RouteRuleView>,
    #[serde(default)]
    pub changed: Vec<RouteRuleDiff>,
    #[serde(default)]
    pub removed: Vec<RouteRuleView>,
    pub global_changed: bool,
    #[serde(default)]
    pub warnings: Vec<RoutingIssue>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ImportPreview {
    pub valid: bool,
    pub errors: Vec<RoutingIssue>,
    pub warnings: Vec<RoutingIssue>,
    pub diff: ProposalDiff,
    pub base_revision: u64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ImportApplyParams {
    pub expected_revision: u64,
    pub document: RoutingExportDocument,
    #[serde(default)]
    pub overwrite_user_rules: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct CatalogDiff {
    #[serde(default)]
    pub added: Vec<String>,
    #[serde(default)]
    pub changed: Vec<String>,
    #[serde(default)]
    pub removed: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CatalogImportPreview {
    pub valid: bool,
    pub errors: Vec<RoutingIssue>,
    pub warnings: Vec<RoutingIssue>,
    pub diff: CatalogDiff,
    pub checksum_sha256: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct CatalogImportParams {
    pub document: ServiceCatalog,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub struct CatalogImportApplyParams {
    pub document: ServiceCatalog,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CatalogImportResult {
    pub catalog: ServiceCatalog,
    pub added: usize,
    pub updated: usize,
    pub removed: usize,
    pub history_entry_id: u64,
}

/// Typed routing API implemented by `RoutingService` in `zen-supervisor`.
pub trait RoutingApi {
    fn api_info(&self) -> Result<ApiInfo, ApiError>;

    fn get_config(&mut self) -> Result<RoutingConfigView, ApiError>;
    fn get_state(&mut self) -> Result<RoutingState, ApiError>;
    fn list_services(&mut self) -> Result<Vec<ServiceView>, ApiError>;
    fn list_strategies(&self) -> Result<Vec<StrategyView>, ApiError>;
    fn list_routes(&mut self) -> Result<Vec<RouteRuleView>, ApiError>;

    fn set_global(&mut self, params: SetGlobalParams) -> Result<RoutingMutation, ApiError>;
    fn upsert_rule(&mut self, params: UpsertRuleParams) -> Result<RoutingMutation, ApiError>;
    fn remove_rule(&mut self, params: RuleRef) -> Result<RoutingMutation, ApiError>;
    fn set_rule_enabled(
        &mut self,
        params: SetRuleEnabledParams,
    ) -> Result<RoutingMutation, ApiError>;
    fn reorder_rules(&mut self, params: ReorderRulesParams) -> Result<RoutingMutation, ApiError>;
    fn replace_rules(&mut self, params: ReplaceRulesParams) -> Result<RoutingMutation, ApiError>;
    fn set_settings(&mut self, params: SetSettingsParams) -> Result<RoutingSettings, ApiError>;
    fn set_service_mode(
        &mut self,
        params: SetServiceModeParams,
    ) -> Result<RoutingMutation, ApiError>;
    fn rollback_last_stable(
        &mut self,
        params: RollbackLastStableParams,
    ) -> Result<RoutingMutation, ApiError>;

    fn check_start(&mut self, params: CheckParams) -> Result<OperationHandle, ApiError>;
    fn autoselect_start(&mut self, params: AutoselectParams) -> Result<OperationHandle, ApiError>;
    fn autoselect_apply(
        &mut self,
        params: AutoselectApplyParams,
    ) -> Result<RoutingMutation, ApiError>;
    fn operation_get(&self, params: OperationRef) -> Result<OperationSnapshot, ApiError>;
    fn operation_cancel(&self, params: OperationRef) -> Result<OperationHandle, ApiError>;

    fn history(&self, query: HistoryQuery) -> Result<HistoryPage, ApiError>;

    fn export_config(&self) -> Result<RoutingExportDocument, ApiError>;
    fn import_preview(&self, params: ImportPreviewParams) -> Result<ImportPreview, ApiError>;
    fn import_apply(&mut self, params: ImportApplyParams) -> Result<RoutingMutation, ApiError>;

    fn catalog_import_preview(
        &self,
        params: CatalogImportParams,
    ) -> Result<CatalogImportPreview, ApiError>;
    fn catalog_import_apply(
        &mut self,
        params: CatalogImportApplyParams,
    ) -> Result<CatalogImportResult, ApiError>;
    fn catalog_export(&self) -> Result<ServiceCatalog, ApiError>;
}

/// Method name list advertised by `api.info`/sidecar handshake.
pub const METHODS: &[&str] = &[
    "api.info",
    "routing.get_config",
    "routing.get_state",
    "services.list",
    "strategies.list",
    "routes.list",
    "routing.set_global",
    "routing.upsert_rule",
    "routing.remove_rule",
    "routing.set_rule_enabled",
    "routing.reorder_rules",
    "routing.replace_rules",
    "routing.set_settings",
    "routing.set_service_mode",
    "routing.rollback_last_stable",
    "check.start",
    "autoselect.start",
    "autoselect.apply",
    "operation.get",
    "operation.cancel",
    "routing.history",
    "routing.export_config",
    "routing.import_preview",
    "routing.import_apply",
    "catalog.import_preview",
    "catalog.import_apply",
    "catalog.export",
];
