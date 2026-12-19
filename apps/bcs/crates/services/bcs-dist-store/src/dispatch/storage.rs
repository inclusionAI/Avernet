use super::*;
impl StoreDispatch {
    pub(super) async fn io<T>(
        &self,
        f: impl Future<Output = Result<T, StoreError>>,
        write: bool,
        id: &str,
    ) -> Result<T, StoreError> {
        tokio::time::timeout(self.config.io_timeout, async {
            let _slot = self
                .io_slots
                .acquire()
                .await
                .map_err(|_| unavailable("dispatch_shutdown"))?;
            f.await
        })
        .await
        .map_err(|_| {
            if write {
                unknown(id)
            } else {
                unavailable("dispatch_read_timeout")
            }
        })?
    }
    pub(super) async fn read<T: DeserializeOwned>(
        &self,
        key: &str,
    ) -> Result<Option<Versioned<T>>, StoreError> {
        self.io(
            async {
                self.stores
                    .documents
                    .read_document(key)
                    .await
                    .map_err(|e| crate::error::from_read(&e))?
                    .map(|d| {
                        Ok(Versioned {
                            version: d.version,
                            value: decode_json(d.value)?,
                        })
                    })
                    .transpose()
            },
            false,
            key,
        )
        .await
    }
    pub(super) async fn write_version<T: Serialize>(
        &self,
        key: &str,
        expected: Option<Version>,
        value: &T,
    ) -> Result<Option<Version>, StoreError> {
        if bytes(value)? > 960 * 1024 {
            return Err(invalid("dispatch_document_capacity"));
        }
        let value = encode_json(value)?;
        self.io(
            async {
                let result = match expected {
                    Some(v) => self.stores.documents.replace_document(key, v, &value).await,
                    None => self.stores.documents.create_document(key, &value).await,
                }
                .map_err(|e| crate::error::from_write(&e, key))?;
                Ok(match result {
                    WriteOutcome::Applied { version } => Some(version),
                    WriteOutcome::ConditionNotMet => None,
                })
            },
            true,
            key,
        )
        .await
    }
    pub(super) async fn document(
        &self,
        did: &Did,
    ) -> Result<Option<Versioned<Document>>, StoreError> {
        let key = self.layout.disp(did)?;
        let doc = self
            .io(
                async {
                    self.stores
                        .documents
                        .get_json(&key)
                        .await
                        .map_err(|e| crate::error::from_read(&e))?
                        .map(|d| {
                            Ok(Versioned {
                                version: d.version,
                                value: decode_json::<Document>(d.value)?,
                            })
                        })
                        .transpose()
                },
                false,
                &key,
            )
            .await?;
        if let Some(d) = &doc {
            if d.value.view.spec.schema_version != DISPATCH_SCHEMA_VERSION {
                return Err(StoreError::UnsupportedFormat { format: d.value.view.spec.schema_version });
            }
            if d.value.view.spec.did != *did {
                return Err(invalid("dispatch_identity"));
            }
        }
        Ok(doc)
    }
    /// Worker-only fields are patched under the exact version observed. Never
    /// copy execution or Connector state back over an intervening takeover.
    pub(super) async fn mutate_disp(
        &self,
        key: &str,
        version: Option<Version>,
        doc: &Document,
        patch: serde_json::Map<String, serde_json::Value>,
    ) -> Result<bool, StoreError> {
        use bcs_store_api::{Expiry, WriteCondition, json::JsonMutation};
        if bytes(doc)? > 960 * 1024 {
            return Err(invalid("dispatch_document_capacity"));
        }
        if version.is_none() && doc.expires_at_ms.0 != 0 {
            let provider = self.stores.documents.fixed_expiry().ok_or_else(|| invalid("fixed_expiry_required"))?;
            let value = encode_json(doc)?;
            return self.io(async {
                provider.create_until(key, &value, bcs_store_api::JsonStorage::Object, doc.expires_at_ms.0).await
                    .map(|outcome| matches!(outcome, WriteOutcome::Applied { .. }))
                    .map_err(|err| crate::error::from_write(&err, key))
            }, true, key).await;
        }
        let (condition, mutation) = match version {
            Some(v) => {
                crate::version::next(v)?;
                (WriteCondition::Version(v), JsonMutation::Merge(patch))
            }
            None => (
                WriteCondition::Absent,
                JsonMutation::Replace(encode_json(doc)?),
            ),
        };
        self.io(
            async {
                self.stores
                    .documents
                    .mutate_json(key, condition, mutation, Expiry::Preserve)
                    .await
                    .map(|r| matches!(r, WriteOutcome::Applied { .. }))
                    .map_err(|e| crate::error::from_write(&e, key))
            },
            true,
            key,
        )
        .await
    }
}
