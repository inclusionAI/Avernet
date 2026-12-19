use serde::{Deserialize, Deserializer, Serialize, Serializer};

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct HopMetadata {
    pub enqueued_at_ms: i64,
    #[serde(default, deserialize_with = "read_trace_id", serialize_with = "write_trace_id")]
    pub trace_id: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct HopTiming {
    pub queue_ms: u64,
    pub clock_skew_neg_ms: u64,
}

impl HopMetadata {
    pub fn new(enqueued_at_ms: i64, trace_id: Option<String>) -> Self {
        Self { enqueued_at_ms, trace_id: trace_id.filter(|id| valid_trace_id(id)) }
    }

    pub fn timing_at(&self, read_at_ms: i64) -> HopTiming {
        let delta = read_at_ms.abs_diff(self.enqueued_at_ms);
        if read_at_ms < self.enqueued_at_ms {
            HopTiming { queue_ms: 0, clock_skew_neg_ms: delta }
        } else {
            HopTiming { queue_ms: delta, clock_skew_neg_ms: 0 }
        }
    }
}

fn valid_trace_id(id: &str) -> bool {
    (1..=128).contains(&id.len())
        && id.bytes().all(|byte| byte.is_ascii_alphanumeric() || b"._:-".contains(&byte))
}

fn read_trace_id<'de, D: Deserializer<'de>>(reader: D) -> Result<Option<String>, D::Error> {
    Ok(Option::<String>::deserialize(reader)?.filter(|id| valid_trace_id(id)))
}

fn write_trace_id<S: Serializer>(id: &Option<String>, writer: S) -> Result<S::Ok, S::Error> {
    id.as_deref().filter(|id| valid_trace_id(id)).serialize(writer)
}
