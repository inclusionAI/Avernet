//! A completed Direct A2A result can confirm the output already streamed.
//! Keep the authoritative result and quota accounting; do not publish a
//! second whole-artifact event when it would make no change to the display.
use bcs_dist_model::*;
use bcs_service_api::core::dist_projection::{
    OutputProjection, OutputProjectionCoreService, ProjectionError,
};
use std::collections::BTreeMap;

fn replacement(update: &ArtifactUpdate) -> Option<(DisplayContentFormat, &serde_json::Value)> {
    match update {
        ArtifactUpdate::Upsert {
            content: Payload::Inline(value),
        } => Some((DisplayContentFormat::Json, value)),
        ArtifactUpdate::UpsertParts {
            content: Payload::Inline(value),
        } => Some((DisplayContentFormat::Parts, value)),
        _ => None,
    }
}

pub(super) fn project_terminal(
    events: &mut Vec<OutputBody>,
    changes: &[ArtifactChange],
    display: &DisplaySnapshot,
    usage: OutputUsage,
    limits: &OutputLimits,
    projection: &dyn OutputProjectionCoreService,
) -> Result<OutputProjection, ProjectionError> {
    // Only the trailing run of Output upserts is eligible. Never remove an
    // append, tool event, status transition or the first appearance of a unit.
    let count = events.iter().rev().take_while(|event| matches!(event,
        OutputBody::Artifact { class: OutputClass::Output, update, .. } if replacement(update).is_some()
    )).count();
    if count == 0 {
        return projection.project_candidate(display, usage, changes, limits);
    }
    let (prefix, finals) = changes.split_at(changes.len() - count);
    // Process each input exactly once, including a last delta in the same
    // decision. No intermediate projection escapes if validation fails.
    let prior = if prefix.is_empty() {
        None
    } else {
        Some(projection.project_candidate(display, usage, prefix, limits)?)
    };
    let before = prior.as_ref().map_or(display, |p| &p.snapshot);
    let mut output = projection.project_candidate(
        before,
        prior.as_ref().map_or(usage, |p| p.usage),
        finals,
        limits,
    )?;
    if let Some(p) = &prior {
        output.display_events = output.display_events.saturating_add(p.display_events);
        output.charged_bytes = output.charged_bytes.saturating_add(p.charged_bytes);
    }
    let mut known: BTreeMap<_, _> = before
        .units
        .iter()
        .filter(|u| u.class == OutputClass::Output)
        .map(|u| ((&u.source, &u.artifact_id), (u.content_format, &u.content)))
        .collect();
    let suffix = events.split_off(events.len() - count);
    events.extend(
        suffix
            .into_iter()
            .zip(finals)
            .filter_map(|(event, change)| {
                let Some(next) = replacement(&change.update) else {
                    return Some(event);
                };
                let previous = known.insert((&change.source, &change.artifact_id), next);
                (previous != Some(next)).then_some(event)
            }),
    );
    Ok(output)
}
