//! `MergeEngine._merge_dicts`: deep merge of mod `payload.json` layers.
//!
//! Objects merge recursively, lists are concatenated with duplicates removed
//! (first occurrence wins, like `dict.fromkeys`), everything else is replaced.

use serde_json::{Map, Value};

/// `_merge_dicts(base, override)`.
pub fn merge_dicts(base: &Value, overlay: &Value) -> Value {
    let mut result = base.clone();
    let Value::Object(overrides) = overlay else {
        return overlay.clone();
    };
    let Value::Object(result_object) = &mut result else {
        return overlay.clone();
    };
    for (key, value) in overrides {
        match (result_object.get(key), value) {
            (Some(Value::Object(_)), Value::Object(_)) => {
                let merged = merge_dicts(result_object.get(key).unwrap_or(&Value::Null), value);
                result_object.insert(key.clone(), merged);
            }
            (Some(Value::Array(current)), Value::Array(next)) => {
                let mut combined = current.clone();
                for item in next {
                    if !combined.contains(item) {
                        combined.push(item.clone());
                    }
                }
                result_object.insert(key.clone(), Value::Array(combined));
            }
            _ => {
                result_object.insert(key.clone(), value.clone());
            }
        }
    }
    result
}

/// Merge every layer onto `base`, in order.
pub fn merge_layers(base: &Value, layers: &[Value]) -> Value {
    layers
        .iter()
        .fold(base.clone(), |merged, layer| merge_dicts(&merged, layer))
}

/// `StorageManager.write_json` object order is preserved; an empty/missing base
/// behaves like `{}`.
pub fn merge_object(base: Option<&Value>, layers: &[Value]) -> Value {
    let base = match base {
        Some(Value::Object(object)) => Value::Object(object.clone()),
        _ => Value::Object(Map::new()),
    };
    merge_layers(&base, layers)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn objects_merge_recursively_and_lists_dedupe() {
        let base = json!({
            "a": {"x": 1, "list": ["one", "two"]},
            "b": [1, 2],
            "c": "base",
            "keep": true,
        });
        let overlay_value = json!({
            "a": {"y": 2, "list": ["two", "three"]},
            "b": [2, 3],
            "c": "override",
        });
        let merged = merge_dicts(&base, &overlay_value);
        assert_eq!(merged["a"]["x"], 1);
        assert_eq!(merged["a"]["y"], 2);
        assert_eq!(merged["a"]["list"], json!(["one", "two", "three"]));
        assert_eq!(merged["b"], json!([1, 2, 3]));
        assert_eq!(merged["c"], "override");
        assert_eq!(merged["keep"], true);
    }

    #[test]
    fn non_object_overlay_replaces_the_value() {
        assert_eq!(merge_dicts(&json!({"a": 1}), &json!([1])), json!([1]));
    }

    #[test]
    fn layers_apply_in_order() {
        let merged = merge_layers(
            &json!({"name": "base"}),
            &[json!({"name": "one"}), json!({"extra": true})],
        );
        assert_eq!(merged["name"], "one");
        assert_eq!(merged["extra"], true);
    }
}
