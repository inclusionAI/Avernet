//! Selection only: catalog behavior and lifecycle remain owned by bcs-fusion.
use std::sync::Arc;
use bcs_fusion::CardChangeQueue;
use bcs_service_api::port::fuse_card_catalog_write::FuseCardCatalogWritePort;

fn enabled(config: &crate::BcsConfig) -> bool {
    config.bcsfuse.enabled && config.bcsfuse.api_version == bcs_fuse_client::BcsFuseApiVersion::V2
}

pub(super) fn new_card_changes(config: &crate::BcsConfig) -> Option<Arc<CardChangeQueue>> {
    enabled(config).then(|| Arc::new(CardChangeQueue::default()))
}

pub(super) fn select_fuse_card_catalog_writer(
    config: &crate::BcsConfig,
    supplied: Option<Arc<dyn FuseCardCatalogWritePort>>,
) -> crate::Result<Option<Arc<dyn FuseCardCatalogWritePort>>> {
    if !enabled(config) {
        if supplied.is_some() {
            return Err(crate::BcsError::InvalidConfig(
                "injected Fuse Card catalog writer requires enabled Fuse V2 integration".into(),
            ));
        }
        return Ok(None);
    }
    Ok(supplied)
}

pub(super) fn select_card_changes(
    config: &crate::BcsConfig, supplied: Option<Arc<CardChangeQueue>>,
) -> crate::Result<Option<Arc<CardChangeQueue>>> {
    config.bcsfuse.validate().map_err(crate::BcsError::InvalidConfig)?;
    if !enabled(config) {
        if supplied.is_some() {
            return Err(crate::BcsError::InvalidConfig(
                "shared Card change queue requires enabled Fuse V2 integration".into(),
            ));
        }
        return Ok(None);
    }
    Ok(Some(supplied.unwrap_or_else(|| Arc::new(CardChangeQueue::default()))))
}

#[cfg(test)]
mod tests {
    use super::*;
    use async_trait::async_trait;
    use bcs_service_api::port::fuse_card_catalog_write::{
        FuseCardCatalogWriteAck, FuseCardCatalogWriteError, FuseCardCatalogWriteRequest,
    };

    #[derive(Default)]
    struct NoopWriter;

    #[async_trait]
    impl FuseCardCatalogWritePort for NoopWriter {
        async fn upsert(
            &self,
            _card_id: &str,
            _request: FuseCardCatalogWriteRequest,
        ) -> Result<FuseCardCatalogWriteAck, FuseCardCatalogWriteError> {
            Ok(FuseCardCatalogWriteAck::saved(0, serde_json::Value::Null))
        }

        async fn delete(
            &self,
            _card_id: &str,
        ) -> Result<FuseCardCatalogWriteAck, FuseCardCatalogWriteError> {
            Ok(FuseCardCatalogWriteAck::deleted())
        }
    }

    #[test]
    fn fuse_card_writer_is_only_accepted_for_enabled_v2() {
        type Writer = Arc<dyn FuseCardCatalogWritePort>;
        let mut config = crate::BcsConfig::default();
        config.bcsfuse.enabled = false;
        config.bcsfuse.api_version = bcs_fuse_client::BcsFuseApiVersion::V2;
        let writer: Writer = Arc::new(NoopWriter);
        assert!(select_fuse_card_catalog_writer(&config, Some(writer.clone())).is_err());
        assert!(select_fuse_card_catalog_writer(&config, None).unwrap().is_none());
        config.bcsfuse.enabled = true;
        config.bcsfuse.api_version = bcs_fuse_client::BcsFuseApiVersion::V1;
        assert!(select_fuse_card_catalog_writer(&config, Some(writer.clone())).is_err());
        config.bcsfuse.api_version = bcs_fuse_client::BcsFuseApiVersion::V2;
        let supplied = select_fuse_card_catalog_writer(&config, Some(writer.clone())).unwrap();
        assert!(supplied.is_some_and(|selected| Arc::ptr_eq(&selected, &writer)));
        assert!(select_fuse_card_catalog_writer(&config, None).unwrap().is_none());
    }

    #[test]
    fn shared_queue_is_preserved_and_disabled_modes_cannot_orphan_it() {
        let queue = Arc::new(CardChangeQueue::default());
        let mut config = crate::BcsConfig::default();
        for enabled in [false, true] {
            for version in [bcs_fuse_client::BcsFuseApiVersion::V1, bcs_fuse_client::BcsFuseApiVersion::V2] {
                config.bcsfuse.enabled = enabled;
                config.bcsfuse.api_version = version;
                let supplied = select_card_changes(&config, Some(queue.clone()));
                let default = select_card_changes(&config, None);
                if enabled && version == bcs_fuse_client::BcsFuseApiVersion::V1 {
                    assert!(supplied.is_err());
                    assert!(default.is_err());
                    continue;
                }
                let default = default.unwrap();
                if enabled && version == bcs_fuse_client::BcsFuseApiVersion::V2 {
                    assert!(Arc::ptr_eq(&supplied.unwrap().unwrap(), &queue));
                    assert!(default.is_some());
                } else {
                    assert!(supplied.is_err());
                    assert!(default.is_none());
                }
            }
        }
    }

    #[test]
    fn new_card_changes_materializes_only_for_enabled_v2() {
        let mut config = crate::BcsConfig::default();
        config.bcsfuse.enabled = false;
        config.bcsfuse.api_version = bcs_fuse_client::BcsFuseApiVersion::V2;
        assert!(new_card_changes(&config).is_none());
        config.bcsfuse.enabled = true;
        config.bcsfuse.api_version = bcs_fuse_client::BcsFuseApiVersion::V1;
        assert!(new_card_changes(&config).is_none());
        config.bcsfuse.api_version = bcs_fuse_client::BcsFuseApiVersion::V2;
        assert!(new_card_changes(&config).is_some());
    }
}
