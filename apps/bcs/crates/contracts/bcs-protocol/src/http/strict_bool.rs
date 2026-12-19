//! Presence-sensitive optional boolean: absence is false; explicit null is invalid.
use serde::{Deserialize, Deserializer};

pub fn deserialize_default_false<'de, D: Deserializer<'de>>(deserializer: D) -> Result<bool, D::Error> {
    bool::deserialize(deserializer)
}

#[cfg(test)]
mod tests {
    use serde::Deserialize;
    #[derive(Deserialize)]
    struct Flag { #[serde(default, deserialize_with="super::deserialize_default_false")] enabled: bool }
    #[test]
    fn only_missing_or_boolean_is_accepted() {
        assert!(!serde_json::from_str::<Flag>("{}").unwrap().enabled);
        assert!(!serde_json::from_str::<Flag>("{\"enabled\":false}").unwrap().enabled);
        assert!(serde_json::from_str::<Flag>("{\"enabled\":true}").unwrap().enabled);
        for invalid in ["null", "1", "\"true\"", "{}"] {
            assert!(serde_json::from_str::<Flag>(&format!("{{\"enabled\":{invalid}}}")).is_err());
        }
    }
}
