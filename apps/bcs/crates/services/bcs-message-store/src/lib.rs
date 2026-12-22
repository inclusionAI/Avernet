pub mod memory;
pub mod mysql;
mod delivery;
mod memory_delivery_work;

pub use memory::MemoryMessageRepo;
pub use mysql::MySqlMessageStore;

/// A private result is only valid when the queue commits its Send atomically.
fn require_standalone_message(msg: &bcs_domain::NewMessage)
    -> Result<(), bcs_service_api::port::repo::MessageRepoError> {
    if msg.message_type == "run_result" {
        return Err(bcs_service_api::port::repo::MessageRepoError::StorageError(
            "private run result requires queue admission".into(),
        ));
    }
    Ok(())
}

/// Public history never exposes queue-retained capability URLs. Authorized
/// history services may mint fresh links through the existing file service.
fn history_projection(mut message: bcs_domain::PersistedMessage) -> bcs_domain::PersistedMessage {
    if let Some(content) = message.content.as_object_mut() {
        content.remove("channel_sender_identity");
        content.remove("source_im_message_id");
        if let Some(display) = content.remove("queue_display_text") { content.insert("text".into(), display); }
    }
    if let Some(attachments) = message.content.get_mut("attachments").and_then(serde_json::Value::as_array_mut) {
        for attachment in attachments {
            if let Some(object) = attachment.as_object_mut() {
                object.remove("url");
                object.remove("expires_at");
            }
        }
    }
    message
}
