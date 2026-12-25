//! Migration between the legacy `routing_rules` settings array and the typed
//! [`RoutingConfig`].
//!
//! The Python UI keeps writing `routing_rules` until it moves to the API; the
//! conversion is lossless for every field the legacy format can represent
//! (id, enabled, hostlist, strategy_id, sections).

use serde_json::{Map, Value};

use crate::routing::model::{
    GlobalRoute, ROUTING_SCHEMA_VERSION, Route, RouteStrategy, RoutingConfig,
};
use crate::routing::normalize_rules;

/// Build a typed configuration from the flat settings map.
pub fn config_from_settings_values(values: &Map<String, Value>) -> RoutingConfig {
    let raw_rules = values
        .get("routing_rules")
        .cloned()
        .unwrap_or_else(|| Value::Array(Vec::new()));
    let rules = normalize_rules(&raw_rules);
    let routes: Vec<Route> = rules.iter().map(RoutingConfig::route_from_legacy).collect();
    let selected_general = values
        .get("selected_zapret_general")
        .and_then(Value::as_str)
        .unwrap_or_default()
        .trim()
        .to_string();
    let global = GlobalRoute {
        strategy: if selected_general.is_empty() {
            RouteStrategy::default()
        } else {
            RouteStrategy::zapret(selected_general, Vec::new())
        },
        ..GlobalRoute::default()
    };
    let selected_service_ids: Vec<String> = values
        .get("selected_service_ids")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(|item| item.as_str().map(str::to_string))
                .collect()
        })
        .unwrap_or_default();
    let revision = values
        .get("routing_revision")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    RoutingConfig {
        schema_version: ROUTING_SCHEMA_VERSION,
        revision,
        global,
        routes,
        overrides: Vec::new(),
        selected_service_ids,
        service_modes: Default::default(),
    }
}

/// Convert the typed configuration back into the flat settings fields.
///
/// Returns the legacy `routing_rules` array and writes it (together with the
/// global selection, service ids and revision) into `values` when provided.
pub fn apply_config_to_settings_values(config: &RoutingConfig, values: &mut Map<String, Value>) {
    let rules = legacy_rules_value(config);
    values.insert("routing_rules".into(), rules);
    values.insert("routing_revision".into(), Value::from(config.revision));
    values.insert(
        "selected_service_ids".into(),
        Value::Array(
            config
                .selected_service_ids
                .iter()
                .cloned()
                .map(Value::String)
                .collect(),
        ),
    );
    if let RouteStrategy::Zapret { strategy_id, .. } = &config.global.strategy {
        if !strategy_id.is_empty() {
            values.insert(
                "selected_zapret_general".into(),
                Value::String(strategy_id.clone()),
            );
        }
    }
}

/// Legacy `routing_rules` array for the current UI.
pub fn legacy_rules_value(config: &RoutingConfig) -> Value {
    Value::Array(
        config
            .routes
            .iter()
            .filter_map(RoutingConfig::route_to_legacy)
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::routing::{RouteSource, RouteTarget};
    use serde_json::json;

    fn settings() -> Map<String, Value> {
        let value = json!({
            "selected_zapret_general": "base|general.bat",
            "selected_service_ids": ["discord", "youtube"],
            "routing_revision": 7,
            "routing_rules": [
                {
                    "id": "yt",
                    "enabled": true,
                    "hostlist": ["Googlevideo.com", ".googlevideo.com"],
                    "strategy_id": "base|general.bat",
                    "sections": ["tcp:443"]
                },
                {
                    "id": "smart-1",
                    "enabled": false,
                    "hostlist": ["a.example"],
                    "strategy_id": "netzapret|Universal V14.bat",
                    "sections": []
                }
            ]
        });
        value.as_object().unwrap().clone()
    }

    #[test]
    fn legacy_rules_migrate_to_typed_config() {
        let values = settings();
        let config = config_from_settings_values(&values);
        assert_eq!(config.schema_version, ROUTING_SCHEMA_VERSION);
        assert_eq!(config.revision, 7);
        assert_eq!(config.selected_service_ids, vec!["discord", "youtube"]);
        assert_eq!(
            config.global.strategy,
            RouteStrategy::zapret("base|general.bat", Vec::new())
        );
        assert_eq!(config.routes.len(), 2);
        assert_eq!(config.routes[0].id, "yt");
        assert_eq!(config.routes[0].source, RouteSource::User);
        assert_eq!(
            config.routes[0].strategy,
            RouteStrategy::zapret("base|general.bat", vec!["tcp:443".into()])
        );
        assert_eq!(
            config.routes[0].target,
            RouteTarget::Domains {
                hostlist: vec!["googlevideo.com".into()]
            }
        );
        assert_eq!(config.routes[1].id, "smart-1");
        assert_eq!(config.routes[1].source, RouteSource::Smart);
        assert!(!config.routes[1].enabled);
    }

    #[test]
    fn typed_config_round_trips_to_legacy_settings() {
        let values = settings();
        let config = config_from_settings_values(&values);
        let mut output = Map::new();
        apply_config_to_settings_values(&config, &mut output);
        assert_eq!(output["selected_zapret_general"], "base|general.bat");
        assert_eq!(
            output["selected_service_ids"],
            json!(["discord", "youtube"])
        );
        assert_eq!(output["routing_revision"], 7);
        let rules = output["routing_rules"].as_array().unwrap();
        assert_eq!(rules.len(), 2);
        assert_eq!(rules[0]["id"], "yt");
        assert_eq!(rules[0]["hostlist"], json!(["googlevideo.com"]));
        assert_eq!(rules[0]["sections"], json!(["tcp:443"]));
        assert_eq!(rules[1]["id"], "smart-1");
        assert_eq!(rules[1]["enabled"], false);
        // Re-parsing the legacy view yields the same typed config.
        let again = config_from_settings_values(&output);
        assert_eq!(again.routes, config.routes);
        assert_eq!(again.global.strategy, config.global.strategy);
        assert_eq!(again.selected_service_ids, config.selected_service_ids);
        assert_eq!(again.revision, config.revision);
    }

    #[test]
    fn empty_settings_migrate_to_empty_config() {
        let config = config_from_settings_values(&Map::new());
        assert_eq!(config.schema_version, ROUTING_SCHEMA_VERSION);
        assert_eq!(config.revision, 0);
        assert!(config.routes.is_empty());
        assert_eq!(config.global.strategy, RouteStrategy::default());
    }
}
