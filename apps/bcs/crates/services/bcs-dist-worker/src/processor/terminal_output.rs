use super::decision::DecisionFailure;
use bcs_dist_model::*;

#[derive(Clone, Copy)]
pub(super) enum Confirmation {
    Forbidden,
    Committed,
    Final,
}

pub(super) fn record(
    display: &DisplaySnapshot,
    changes: &mut Vec<ArtifactChange>,
    events: &mut Vec<OutputBody>,
    mut change: ArtifactChange,
    confirmation: Confirmation,
) -> Result<(), DecisionFailure> {
    let pending = changes.iter().rev().find(|prior| {
        prior.source == change.source && prior.artifact_id == change.artifact_id && prior.class == change.class
    });
    let committed = display.units.iter().find(|unit| {
        unit.source == change.source && unit.artifact_id == change.artifact_id && unit.class == change.class
    });
    // Reattachment or a wait can repeat the full baseline of an open delta.
    // A matching snapshot neither reopens the stream nor closes that delta.
    if pending.is_none() && change.completion == ArtifactCompletion::InProgress
        && let Some(unit) = committed
        && unit.completion == ArtifactCompletion::InProgress
        && unit.content_format == DisplayContentFormat::Document
        && let ArtifactUpdate::Document { content: Payload::Inline(value), append: false } = &change.update
        && value["snapshot"] == true && unit.content["artifact"] == value["artifact"]
    {
        return Ok(());
    }
    let previous = pending.map(|prior| prior.completion).or_else(|| committed.map(|unit| unit.completion));
    match previous {
        Some(ArtifactCompletion::Completed) => {
            let allowed = match confirmation {
                Confirmation::Forbidden => false,
                Confirmation::Committed => pending.is_none(),
                Confirmation::Final => true,
            };
            if !allowed || change.class != OutputClass::Output
                || change.completion != ArtifactCompletion::Completed
                || !matches!(change.update, ArtifactUpdate::Upsert { .. } | ArtifactUpdate::UpsertParts { .. } | ArtifactUpdate::Document { append: false, .. })
            {
                return Err(DecisionFailure::Invalid("artifact_already_completed"));
            }
            changes.push(change);
            return Ok(());
        }
        None => {
            change.update = match change.update {
                ArtifactUpdate::Document { content, .. } => ArtifactUpdate::Document { content, append: false },
                ArtifactUpdate::AppendText { delta: Payload::Inline(value) } if !value.is_string() => {
                    return Err(DecisionFailure::Invalid("append_requires_text"));
                }
                ArtifactUpdate::AppendText { delta } => ArtifactUpdate::Upsert { content: delta },
                ArtifactUpdate::AppendParts { delta } => ArtifactUpdate::UpsertParts { content: delta },
                update => update,
            };
        }
        Some(ArtifactCompletion::InProgress) => {}
    }
    events.push(OutputBody::Artifact {
        source: change.source.clone(),
        artifact_id: change.artifact_id.clone(),
        class: change.class,
        completion: change.completion,
        update: change.update.clone(),
    });
    changes.push(change);
    Ok(())
}

pub(super) fn complete(
    display: &DisplaySnapshot,
    changes: &mut Vec<ArtifactChange>,
    events: &mut Vec<OutputBody>,
    source: CorrelationKey,
    artifact_id: ArtifactId,
    class: OutputClass,
) -> Result<(), DecisionFailure> {
    if let Some(change) = changes.iter_mut().rev().find(|change| {
        change.source == source && change.artifact_id == artifact_id && change.class == class
    }) {
        if change.completion == ArtifactCompletion::Completed {
            return Err(DecisionFailure::Invalid("artifact_already_completed"));
        }
        let completion = events.iter_mut().rev().find_map(|body| match body {
            OutputBody::Artifact { source: node, artifact_id: id, class: kind, completion, .. }
                if *node == source && *id == artifact_id && *kind == class => Some(completion),
            _ => None,
        }).ok_or(DecisionFailure::Invalid("artifact_event_missing"))?;
        change.completion = ArtifactCompletion::Completed;
        *completion = change.completion;
        return Ok(());
    }
    let unit = display.units.iter().find(|unit| {
        unit.source == source && unit.artifact_id == artifact_id && unit.class == class
    }).ok_or(DecisionFailure::Invalid("artifact_baseline_missing"))?;
    let content = Payload::Inline(unit.content.clone());
    let update = match unit.content_format {
        DisplayContentFormat::Document => ArtifactUpdate::Document { content, append: false },
        DisplayContentFormat::Json => ArtifactUpdate::Upsert { content },
        DisplayContentFormat::Parts => ArtifactUpdate::UpsertParts { content },
    };
    record(display, changes, events, ArtifactChange {
        source, artifact_id, class, update, completion: ArtifactCompletion::Completed,
    }, Confirmation::Forbidden)
}
