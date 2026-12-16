//! Lightweight, authoritative facts shared by public HTTP and catalog sync.
use super::*;
use bcs_service_api::types::GroupPublicationSnapshot;

impl MySqlGroupStore {
    pub(crate) async fn read_publication_snapshot_sql(
        &self,
        id: &str,
    ) -> ServiceResult<Option<GroupPublicationSnapshot>> {
        let rows = self
            .db
            .query_with(
                &self.logical_db,
                "SELECT g.env, g.group_id, g.group_kind, g.group_strategy, g.status, \
                 g.record_status, g.visibility, g.label, g.support_a2a, \
                 c.catalog_labels FROM bcs_groups AS g \
                 LEFT JOIN bcs_group_agent_cards AS c ON c.env = g.env AND c.group_id = g.group_id \
                 WHERE g.env = ? AND g.group_id = ? LIMIT 1",
                vec![Value::from(self.env.as_str()), Value::from(id)],
            )
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("read Group '{id}' publication snapshot: {error}"))
            })?;
        let Some(row) = rows.first() else { return Ok(None); };
        let required = |column: &str| {
            db_get_column::<String>(row, column).map_err(|error| {
                ServiceError::InternalError(format!(
                    "decode Group '{id}' publication {column}: {error}"
                ))
            })
        };
        let group_kind: bcs_service_api::GroupKind =
            serde_json::from_value(serde_json::Value::String(required("group_kind")?))
                .map_err(|error| {
                    ServiceError::InternalError(format!(
                        "decode Group '{id}' publication group_kind: {error}"
                    ))
                })?;
        let group_strategy =
            serde_json::from_value(serde_json::Value::String(required("group_strategy")?))
                .map_err(|error| {
                    ServiceError::InternalError(format!(
                        "decode Group '{id}' publication group_strategy: {error}"
                    ))
                })?;
        let status: GroupStatus =
            serde_json::from_value(serde_json::Value::String(required("status")?)).map_err(
                |error| {
                    ServiceError::InternalError(format!(
                        "decode Group '{id}' publication status: {error}"
                    ))
                },
            )?;
        let label = db_get_column_opt(row, "label").map_err(|error| {
            ServiceError::InternalError(format!("decode Group '{id}' publication label: {error}"))
        })?;
        let support_a2a = db_get_column::<bool>(row, "support_a2a")
            .map_err(|error| {
                ServiceError::InternalError(format!(
                    "decode Group '{id}' publication support_a2a: {error}"
                ))
            })?;
        let labels_raw = db_get_column_opt::<String>(row, "catalog_labels").map_err(|error| {
            ServiceError::InternalError(format!(
                "decode Group '{id}' publication labels: {error}"
            ))
        })?;
        let catalog_labels =
            bcs_service_api::types::catalog_labels::CatalogLabels::from_storage(labels_raw.as_deref())?;
        Ok(Some(GroupPublicationSnapshot {
            env: required("env")?,
            group_id: required("group_id")?,
            group_kind,
            group_strategy,
            status,
            record_status: required("record_status")?,
            visibility: required("visibility")?,
            support_a2a,
            label,
            catalog_labels,
        }))
    }
}
