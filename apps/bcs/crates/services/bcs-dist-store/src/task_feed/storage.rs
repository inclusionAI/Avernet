use super::*;
use std::{future::Future, io::Write};

pub(super) const MAX_EVENT_BYTES: usize = 128 * 1024;
pub(super) const MAX_ENTRY_BYTES: usize = MAX_EVENT_BYTES + 1024;
pub(super) struct StoredOutput {
    pub event: OutputEvent,
    pub effect: EffectId,
    pub final_body: Option<FinalBodyReceipt>,
}
impl StoredOutput {
    pub(super) fn decode(entry: &StreamEntry) -> Result<(Self, usize), StoreError> {
        let encoded = entry.fields.get("event").ok_or_else(|| invalid("output_entry"))?;
        let source = entry.fields.get("effect").ok_or_else(|| invalid("output_entry_source"))?;
        if source.len() > 1024 { return Err(invalid("output_entry_source")) }
        if entry.fields.len() != 2 || encoded.len() > MAX_EVENT_BYTES {
            return Err(invalid("output_page_bytes"));
        }
        let size = encoded.len() + source.len();
        let event: OutputEvent = serde_json::from_slice(encoded).map_err(|_| invalid("output_entry"))?;
        let source: StreamSource = serde_json::from_slice(source).map_err(|_| invalid("output_entry_source"))?;
        if event.id != event_id(entry.id)? { return Err(invalid("output_page_order")); }
        if source.effect.commit != event.id.commit || !event.tid.0.starts_with(&format!("{}.", source.effect.sid.0)) {
            return Err(invalid("output_entry_source"));
        }
        let final_body = FinalBodyReceipt::from_row(&source, &event)?;
        Ok((Self { event, effect: source.effect, final_body }, size))
    }
}

impl StoreTaskFeed {
    pub(super) async fn ensure_output_expiry(&self, sid: &Sid, key: &str) -> Result<(), StoreError> {
        let deadline = self.deadlines.get(sid, &self.layout, self.stores.documents.as_ref()).await?;
        crate::expiry::stream(self.stores.streams.as_ref(), key, deadline, bcs_store_api::StreamAccess::Read).await
    }
    pub(super) async fn io<T>(
        &self,
        future: impl Future<Output = Result<T, StoreError>>,
    ) -> Result<T, StoreError> {
        tokio::time::timeout(self.config.io_timeout, future)
            .await
            .map_err(|_| unavailable("task_feed_read_timeout"))?
    }
    pub(super) async fn read<T: DeserializeOwned>(
        &self,
        key: &str,
    ) -> Result<Option<Versioned<T>>, StoreError> {
        self.io(async {
            self.stores
                .documents
                .read_document(key)
                .await
                .map_err(|e| crate::error::from_read(&e))?
                .map(|stored| {
                    Ok(Versioned {
                        version: stored.version,
                        value: decode_json(stored.value)?,
                    })
                })
                .transpose()
        })
        .await
    }
    pub(super) async fn write<T: Serialize>(
        &self,
        sid: &Sid,
        key: &str,
        expected: Option<Version>,
        value: &T,
        operation: &str,
    ) -> Result<bool, StoreError> {
        Ok(self.write_version(sid, key, expected, value, operation).await?.is_some())
    }
    pub(super) async fn write_version<T: Serialize>(
        &self,
        sid: &Sid,
        key: &str,
        expected: Option<Version>,
        value: &T,
        operation: &str,
    ) -> Result<Option<Version>, StoreError> {
        bounded_bytes(value, 1024 * 1024)?;
        let value = encode_json(value)?;
        let deadline = self.deadlines.get(sid, &self.layout, self.stores.documents.as_ref()).await?;
        let outcome = tokio::time::timeout(self.config.io_timeout, async {
            match expected {
                Some(version) => {
                    self.stores
                        .documents
                        .replace_document(key, version, &value)
                        .await
                }
                None => crate::expiry::create(self.stores.documents.as_ref(), key, &value, deadline).await,
            }
        })
        .await
        .map_err(|_| unknown(operation))?
        .map_err(|e| crate::error::from_write(&e, operation))?;
        Ok(match outcome {
            WriteOutcome::Applied { version } => Some(version),
            WriteOutcome::ConditionNotMet => None,
        })
    }
    pub(super) async fn task(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<Versioned<TaskSnapshot>>, StoreError> {
        let task = self.read::<TaskSnapshot>(&self.layout.task(tid)?).await?;
        match task {
            Some(task) if task.value.scope == *scope && task.value.tid == *tid => Ok(Some(task)),
            Some(_) => Err(invalid("task_scope")),
            None => Ok(None),
        }
    }
    /// The task with its admission-time `ev(sid)` baseline; see [`AdmittedTask`].
    pub(super) async fn task_with_baseline(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<(Versioned<TaskSnapshot>, Option<EventId>)>, StoreError> {
        #[derive(Deserialize)]
        struct Baselined {
            #[serde(flatten)]
            snapshot: TaskSnapshot,
            #[serde(default)]
            output_baseline: Option<EventId>,
        }
        let row = self.read::<Baselined>(&self.layout.task(tid)?).await?;
        match row {
            Some(row) if row.value.snapshot.scope == *scope && row.value.snapshot.tid == *tid => Ok(Some((
                Versioned { version: row.version, value: row.value.snapshot },
                row.value.output_baseline,
            ))),
            Some(_) => Err(invalid("task_scope")),
            None => Ok(None),
        }
    }
    pub(super) async fn completion(
        &self,
        effect: &EffectId,
    ) -> Result<Option<Completion>, StoreError> {
        Ok(self
            .read::<Completion>(&self.layout.effect_completion(effect)?)
            .await?
            .map(|stored| stored.value))
    }
    pub(super) async fn complete(
        &self,
        effect: &EffectId,
        completion: &Completion,
    ) -> Result<(), StoreError> {
        self.store_completion(effect, completion, Vec::new()).await
    }
    pub(super) async fn store_completion(
        &self,
        effect: &EffectId,
        completion: &Completion,
        terminal_batch_hops: Vec<HopMetadata>,
    ) -> Result<(), StoreError> {
        let key = self.layout.effect_completion(effect)?;
        let receipt = StoredCompletion { proof: completion.clone(), terminal_batch_hops };
        match self.write(&effect.sid, &key, None, &receipt, &key).await {
            Ok(true) => Ok(()),
            outcome => match self.completion(effect).await {
                Ok(Some(stored)) if stored == *completion => Ok(()),
                Ok(Some(_)) => Err(invalid("effect_completion_conflict")),
                _ => match outcome {
                    Err(error) => Err(after_write(error, &key)),
                    Ok(_) => Err(unknown(&key)),
                },
            },
        }
    }
    pub(super) async fn payload(
        &self,
        payload: &Payload,
    ) -> Result<serde_json::Value, StoreError> {
        match payload {
            Payload::Inline(value) => Ok(value.clone()),
            Payload::Ref(reference) => {
                if reference.key.len() > 1024 || reference.digest.0.len() > 256 {
                    return Err(invalid("output_reference"));
                }
                let bytes = self
                    .io(self.stores.blobs.get(reference))
                    .await?
                    .ok_or_else(|| unavailable("output_blob_missing"))?;
                if crate::archive::blob_reference(&reference.key, &bytes).digest != reference.digest {
                    return Err(invalid("output_blob_digest"));
                }
                let value: serde_json::Value =
                    serde_json::from_slice(&bytes).map_err(|_| invalid("output_blob_json"))?;
                Ok(value)
            }
        }
    }
    pub(super) async fn display(
        &self,
        content: &Payload,
        limits: &OutputLimits,
    ) -> Result<DisplaySnapshot, StoreError> {
        self.projection
            .validate_limits(limits)
            .map_err(|_| invalid("output_limits"))?;
        let snapshot = serde_json::from_value(
            self.payload(content).await?,
        )
        .map_err(|_| invalid("display_decode"))?;
        self.projection
            .fold_committed(&snapshot, &[], limits)
            .map_err(|_| invalid("display_validation"))
    }
    pub(super) async fn page(
        &self,
        key: &str,
        after: Option<EventId>,
        through: impl Into<Option<EventId>>,
    ) -> Result<Vec<OutputEvent>, StoreError> {
        Ok(self
            .stored_page(key, after, through)
            .await?
            .into_iter()
            .map(|stored| stored.event)
            .collect())
    }
    fn page_count(&self) -> Result<NonZeroU32, StoreError> {
        // The plugin takes a count, not a byte limit. Use the maximum admitted
        // wire event size to bound even its returned page before deserialization.
        let count = self
            .config
            .page_entries
            .min((self.config.page_bytes / MAX_ENTRY_BYTES).max(1) as u32);
        NonZeroU32::new(count).ok_or_else(|| invalid("output_page_count"))
    }
    pub(super) async fn follow_page(
        &self,
        key: &str,
        after: Option<EventId>,
    ) -> Result<Vec<OutputEvent>, StoreError> {
        let count = self.page_count()?;
        let streams = [StreamRead { key: key.to_owned(), after: after.map(stream_id) }];
        let options = ReadOptions { max_entries: count, block: Some(self.config.follow_block) };
        let batches = self.io(async {
            self.stores.streams.read(&streams, options).await
                .map_err(|error| crate::error::from_read(&error))
        }).await?;
        let [batch]: [StreamBatch; 1] = batches.try_into().map_err(|_| invalid("output_stream_batch"))?;
        if batch.key != key {
            return Err(invalid("output_stream_key"));
        }
        Ok(self.decode_page(key, batch.page, count, after, None).await?
            .into_iter().map(|stored| stored.event).collect())
    }
    pub(super) async fn stored_page(
        &self,
        key: &str,
        after: Option<EventId>,
        through: impl Into<Option<EventId>>,
    ) -> Result<Vec<StoredOutput>, StoreError> {
        let through = through.into();
        let count = self.page_count()?;
        let page = self
            .io(async {
                self.stores
                    .streams
                    .range(
                        key,
                        after
                            .map(|id| Bound::Excluded(stream_id(id)))
                            .unwrap_or(Bound::Unbounded),
                        through.map(|id| Bound::Included(stream_id(id))).unwrap_or(Bound::Unbounded),
                        count,
                        false,
                    )
                    .await
                    .map_err(|e| crate::error::from_read(&e))
            })
            .await?;
        self.decode_page(key, page, count, after, through).await
    }
    async fn decode_page(
        &self,
        key: &str,
        page: StreamPage,
        count: NonZeroU32,
        after: Option<EventId>,
        through: Option<EventId>,
    ) -> Result<Vec<StoredOutput>, StoreError> {
        if page.entries.len() > count.get() as usize {
            return Err(invalid("output_page_count"));
        }
        let mut bytes = 0usize;
        let mut previous = after;
        let rows = page.entries
            .into_iter()
            .map(|entry| {
                let (stored, size) = StoredOutput::decode(&entry)?;
                bytes = bytes.checked_add(size).ok_or_else(|| invalid("output_page_bytes"))?;
                if bytes > self.config.page_bytes { return Err(invalid("output_page_bytes")) }
                let id = stored.event.id;
                if through.is_some_and(|limit| id > limit) || previous.is_some_and(|last| id <= last) {
                    return Err(invalid("output_page_order"));
                }
                previous = Some(id);
                Ok(stored)
            })
            .collect::<Result<Vec<_>, StoreError>>()?;
        if let Some(row) = rows.first() {
            let sid = &row.effect.sid;
            if self.layout.ev(sid)? != key { return Err(invalid("output_stream_scope")); }
            self.ensure_output_expiry(sid, key).await?;
        }
        Ok(rows)
    }
}

pub(super) fn bounded_bytes(value: &impl Serialize, maximum: usize) -> Result<Vec<u8>, StoreError> {
    struct Writer {
        bytes: Vec<u8>,
        maximum: usize,
    }
    impl Write for Writer {
        fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
            if bytes.len() > self.maximum.saturating_sub(self.bytes.len()) {
                return Err(std::io::Error::other("output encoding bound"));
            }
            self.bytes.extend_from_slice(bytes);
            Ok(bytes.len())
        }
        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }
    let mut writer = Writer {
        bytes: Vec::new(),
        maximum,
    };
    serde_json::to_writer(&mut writer, value).map_err(|_| invalid("output_encoded_size"))?;
    Ok(writer.bytes)
}
pub(super) fn display_event(event: &OutputEvent) -> bool {
    !matches!(
        event.body,
        OutputBody::Artifact {
            class: OutputClass::Thinking,
            ..
        }
    )
}
