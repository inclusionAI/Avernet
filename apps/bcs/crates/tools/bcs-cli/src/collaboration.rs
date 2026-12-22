use super::*;

#[derive(Subcommand)]
pub(super) enum CollaborationCommands {
    /// Store and share immutable collaboration-definition revisions
    Draft {
        #[command(subcommand)]
        command: bcs_cli::collaboration_draft::DraftCommands,
    },
    /// Build a read-only collaboration-definition preview message without network access
    Preview {
        /// UTF-8 YAML file to include verbatim in the snapshot
        file: PathBuf,

        /// Optional display title (1..=120 Unicode code points)
        #[arg(long)]
        title: Option<String>,

        /// Existing document UUID for a later snapshot, or an explicit first-version UUID
        #[arg(long)]
        document_id: Option<String>,

        /// Direct parent snapshot UUID; requires --document-id
        #[arg(long)]
        parent_snapshot_id: Option<String>,

        /// Explicit snapshot UUID for replaying the same constructed snapshot
        #[arg(long)]
        snapshot_id: Option<String>,
    },

    /// Query whether the authenticated Bot may run a state machine in a session
    Permission {
        /// Current BCS session ID
        #[arg(long)]
        session: String,
    },

    /// Submit YAML and role bindings once, then run it in the current session
    Run {
        /// YAML file containing the one-shot state-machine definition
        file: PathBuf,

        /// Current BCS session ID
        #[arg(long)]
        session: String,

        /// Logical participant binding in ROLE=BOT_UUID form; repeat for each role
        #[arg(long = "binding", value_name = "ROLE=BOT_UUID", required = true)]
        bindings: Vec<String>,

        /// Runtime input JSON, or @path/to/input.json
        #[arg(long, default_value = "{}")]
        input: String,

        /// AixUI panel component to show when this Run starts
        #[arg(long)]
        panel_component: Option<String>,

        /// Panel params JSON object, or @path/to/params.json
        #[arg(long, requires = "panel_component")]
        panel_params: Option<String>,

        /// Optional panel tab ID template
        #[arg(long, requires = "panel_component")]
        panel_tab_id: Option<String>,

        /// Optional panel tab title template
        #[arg(long, requires = "panel_component")]
        panel_tab_title: Option<String>,

        /// Whether the optional panel tab is closable
        #[arg(long, requires = "panel_component")]
        panel_tab_closable: Option<bool>,
    },

    /// Inspect a Run, graph, node, pending Human inputs, or private creator receipt
    Query {
        #[arg(long)]
        run: String,
        /// Execution node ID copied from a Run or graph response
        #[arg(long, conflicts_with_all = ["graph", "pending"])]
        node: Option<String>,
        #[arg(long, conflicts_with = "pending")]
        graph: bool,
        #[arg(long)]
        pending: bool,
        /// Verify the private failure or cancellation summary as the original Bot
        #[arg(long, conflicts_with_all = ["graph", "node", "pending", "submission_id"])]
        result: bool,
        /// Confirm a lost launch response using the original input.submission_id UUIDv4
        #[arg(long, conflicts_with_all = ["graph", "node", "pending"])]
        submission_id: Option<String>,
    },

    /// Reply to an exact pending Human execution node using natural language
    Respond {
        #[arg(long)]
        run: String,
        /// Copy the execution ID from `collaborate query --pending`
        #[arg(long)]
        node: String,
        #[arg(long)]
        content: String,
    },

    /// Validate a custom collaboration definition against the current BCS server
    Validate {
        /// YAML file to validate
        file: PathBuf,
    },

    /// Create a custom collaboration group from a validated definition
    Create {
        /// YAML file containing the custom collaboration definition
        file: PathBuf,

        /// Group ID (optional, auto-generated if not provided)
        #[arg(short, long)]
        id: Option<String>,

        /// Driver bot UUID; it must appear in at least one participant binding
        #[arg(long)]
        driver: String,

        /// Logical participant binding in ROLE=BOT_UUID form; repeat for each role
        #[arg(long = "binding", value_name = "ROLE=BOT_UUID", required = true)]
        bindings: Vec<String>,

        /// Group context describing the collaboration goal
        #[arg(long)]
        context: Option<String>,

        /// Group topic
        #[arg(long)]
        topic: Option<String>,

        /// Auto-start the workflow for later service invocations
        #[arg(long, default_value_t = false)]
        auto_start_on_service_invocation: bool,

        /// Save the group and workflow configuration without an initial session or run.
        /// Requires a server that supports create_initial_session=false.
        #[arg(long)]
        no_session: bool,
    },
}

pub(super) fn build_panel_opening_message(
    component: Option<String>,
    params: Option<String>,
    tab_id: Option<String>,
    tab_title: Option<String>,
    tab_closable: Option<bool>,
) -> Result<Option<serde_json::Value>> {
    let Some(component) = component else {
        if params.is_some() || tab_id.is_some() || tab_title.is_some() || tab_closable.is_some() {
            return Err(anyhow!(
                "--panel-params and --panel-tab-* require --panel-component"
            ));
        }
        return Ok(None);
    };

    let mut opening_message = serde_json::Map::from_iter([
        ("type".to_string(), json!("panel")),
        ("component".to_string(), json!(component)),
    ]);
    if let Some(params) = params {
        let params = parse_json_arg(&params)?;
        if !params.is_object() {
            return Err(anyhow!("--panel-params must be a JSON object"));
        }
        opening_message.insert("params".to_string(), params);
    }

    let mut tab = serde_json::Map::new();
    if let Some(id) = tab_id {
        tab.insert("id".to_string(), json!(id));
    }
    if let Some(title) = tab_title {
        tab.insert("title".to_string(), json!(title));
    }
    if let Some(closable) = tab_closable {
        tab.insert("closable".to_string(), json!(closable));
    }
    if !tab.is_empty() {
        opening_message.insert("tab".to_string(), serde_json::Value::Object(tab));
    }

    Ok(Some(serde_json::Value::Object(opening_message)))
}

pub(super) fn parse_custom_group_bindings(
    values: &[String],
) -> Result<BTreeMap<String, bcs_protocol::ParticipantBindingInfo>> {
    let mut bindings = BTreeMap::new();
    for value in values {
        let (raw_binding, raw_bot_id) = value
            .split_once('=')
            .ok_or_else(|| anyhow!("Invalid --binding '{}'; expected ROLE=BOT_UUID", value))?;
        let binding = raw_binding.trim();
        let bot_id = raw_bot_id.trim();
        if binding.is_empty() || bot_id.is_empty() {
            return Err(anyhow!(
                "Invalid --binding '{}'; role and bot UUID must not be empty",
                value
            ));
        }
        if bindings.contains_key(binding) {
            return Err(anyhow!("Duplicate --binding role: {binding}"));
        }
        bindings.insert(
            binding.to_string(),
            bcs_protocol::ParticipantBindingInfo {
                source: "manual".to_string(),
                bot_ids: vec![bot_id.to_string()],
            },
        );
    }
    Ok(bindings)
}

pub(super) fn validate_custom_group_bindings(
    bindings: &BTreeMap<String, bcs_protocol::ParticipantBindingInfo>,
    validation: &serde_json::Value,
    driver: &str,
) -> Result<()> {
    let slots = validation
        .get("participants")
        .and_then(serde_json::Value::as_array)
        .ok_or_else(|| anyhow!("Validation response is missing participants"))?;
    let declared = slots
        .iter()
        .filter_map(|slot| slot.get("binding").and_then(serde_json::Value::as_str))
        .collect::<BTreeSet<_>>();
    for binding in bindings.keys() {
        if !declared.contains(binding.as_str()) {
            return Err(anyhow!(
                "--binding references undeclared participant role: {binding}"
            ));
        }
    }
    for slot in slots {
        let Some(binding) = slot.get("binding").and_then(serde_json::Value::as_str) else {
            continue;
        };
        let needs_binding = slot
            .get("required")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(false)
            || slot
                .get("assigned")
                .and_then(serde_json::Value::as_bool)
                .unwrap_or(false);
        if needs_binding && !bindings.contains_key(binding) {
            return Err(anyhow!("Missing --binding for participant role: {binding}"));
        }
    }
    if !bindings
        .values()
        .flat_map(|binding| &binding.bot_ids)
        .any(|bot_id| bot_id == driver)
    {
        return Err(anyhow!(
            "Driver bot must appear in at least one --binding: {driver}"
        ));
    }
    Ok(())
}

pub(super) fn emit_collaboration_validation(validation: &serde_json::Value, structured_mode: bool) {
    if structured_mode {
        println!(
            "{}",
            serde_json::to_string(validation).unwrap_or_else(|_| "{}".to_string())
        );
        return;
    }
    if validation.get("valid").and_then(serde_json::Value::as_bool) == Some(true) {
        let summary = validation.get("summary").cloned().unwrap_or_default();
        println!("VALID");
        println!(
            "  Participants: {}",
            summary
                .get("participants")
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(0)
        );
        println!(
            "  Nodes: {}",
            summary
                .get("nodes")
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(0)
        );
        if let Some(graph) = validation.get("graph") {
            if graph.get("execution_graph_mode").is_some() {
                print!("{}", collaboration_output::render(graph));
            }
        }
    } else if let Some(errors) = validation
        .get("errors")
        .and_then(serde_json::Value::as_array)
    {
        for error in errors {
            println!(
                "{} {}: {}",
                error
                    .get("code")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("INVALID"),
                error
                    .get("path")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("$"),
                error
                    .get("message")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("validation failed")
            );
        }
    }
    if let Some(warnings) = validation
        .get("warnings")
        .and_then(serde_json::Value::as_array)
    {
        for warning in warnings {
            println!(
                "WARNING {} {}: {}",
                warning
                    .get("code")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("WARNING"),
                warning
                    .get("path")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("$"),
                warning
                    .get("message")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or("")
            );
        }
    }
}

impl CliContext {
    pub(super) async fn collaboration(&self, token_arg: Option<String>, command: CollaborationCommands) -> Result<()> {
        let debug = self.debug;
        let structured_mode = self.structured_mode;
        match command {
            CollaborationCommands::Draft { command } => {
                let client = self.client(token_arg.as_deref())?;
                let (output, success) = bcs_cli::collaboration_draft::execute(&client, command).await;
                println!("{}", serde_json::to_string(&output)?);
                if !success { anyhow::bail!("draft workflow did not produce a successful result"); }
            }
            CollaborationCommands::Preview { .. } => {
                unreachable!("preview is dispatched before network setup")
            }
            CollaborationCommands::Permission { session } => {
                let client = self.client(token_arg.as_deref())?;
                debug_request!(
                    debug,
                    "GET",
                    &format!("/sessions/{session}/state-machine-permission"),
                    json!({})
                );
                let permission = client
                    .get_session_state_machine_permission(&session)
                    .await?;
                debug_response!(debug, "200", &permission);
                if structured_mode {
                    println!("{}", serde_json::to_string(&permission)?);
                } else {
                    println!(
                        "State-machine permission: {}",
                        if permission
                            .get("allowed")
                            .and_then(serde_json::Value::as_bool)
                            .unwrap_or(false)
                        {
                            "ALLOWED"
                        } else {
                            "DENIED"
                        }
                    );
                    println!(
                        "  Session: {}",
                        permission
                            .get("session_id")
                            .and_then(serde_json::Value::as_str)
                            .unwrap_or(&session)
                    );
                    println!(
                        "  Reason: {}",
                        permission
                            .get("reason_code")
                            .and_then(serde_json::Value::as_str)
                            .unwrap_or("unknown")
                    );
                    if let Some(message) = permission
                        .get("message")
                        .and_then(serde_json::Value::as_str)
                    {
                        println!("  Message: {message}");
                    }
                }
            }

            CollaborationCommands::Run {
                file,
                session,
                bindings,
                input,
                panel_component,
                panel_params,
                panel_tab_id,
                panel_tab_title,
                panel_tab_closable,
            } => {
                let definition_yaml = std::fs::read_to_string(&file).map_err(|error| {
                    anyhow!("Failed to read YAML file {}: {error}", file.display())
                })?;
                let participant_bindings = parse_custom_group_bindings(&bindings)?;
                let input = parse_json_arg(&input)?;
                let opening_message = build_panel_opening_message(
                    panel_component,
                    panel_params,
                    panel_tab_id,
                    panel_tab_title,
                    panel_tab_closable,
                )?;
                let client = self.client(token_arg.as_deref())?;
                let mut debug_payload = json!({
                    "definition_yaml": &definition_yaml,
                    "participant_bindings": &participant_bindings,
                    "input": &input,
                });
                if let Some(opening_message) = opening_message.as_ref() {
                    debug_payload["opening_message"] = opening_message.clone();
                }
                debug_request!(
                    debug,
                    "POST",
                    &format!("/sessions/{session}/state-machine-runs"),
                    debug_payload
                );
                let result = client
                    .run_session_collaboration(RunSessionCollaborationOptions {
                        session_id: session,
                        participant_bindings,
                        definition_yaml,
                        input,
                        opening_message,
                    })
                    .await?;
                debug_response!(debug, "202", &result);
                if structured_mode {
                    println!("{}", serde_json::to_string(&result)?);
                } else {
                    println!("State-machine run started:");
                    println!(
                        "  Run: {}",
                        result
                            .get("run")
                            .and_then(|run| run.get("run_id"))
                            .and_then(serde_json::Value::as_str)
                            .unwrap_or("?")
                    );
                    println!(
                        "  Session: {}",
                        result
                            .get("run")
                            .and_then(|run| run.get("session_id"))
                            .and_then(serde_json::Value::as_str)
                            .unwrap_or("?")
                    );
                    println!(
                        "  Status: {}",
                        result
                            .get("run")
                            .and_then(|run| run.get("status"))
                            .and_then(serde_json::Value::as_str)
                            .unwrap_or("?")
                    );
                    if result.get("node_execution_metadata").is_some() {
                        print!("{}", collaboration_output::render(&result));
                    }
                }
            }

            CollaborationCommands::Query {
                run,
                node,
                graph,
                pending,
                result: creator_result,
                submission_id,
            } => {
                let client = self.client(token_arg.as_deref())?;
                let suffix = if let Some(node) = node.as_deref() {
                    vec!["nodes", node]
                } else if graph {
                    vec!["graph"]
                } else if pending {
                    vec!["pending-human-nodes"]
                } else if creator_result {
                    vec!["result"]
                } else if let Some(id) = submission_id.as_deref() {
                    vec!["submissions", id]
                } else {
                    vec![]
                };
                let result = client.query_collaboration_run(&run, &suffix).await?;
                if structured_mode {
                    println!("{}", serde_json::to_string(&result)?);
                } else if creator_result || submission_id.is_some() {
                    println!("{}", serde_json::to_string_pretty(&result)?);
                } else {
                    print!("{}", collaboration_output::render(&result));
                }
            }

            CollaborationCommands::Respond { run, node, content } => {
                let client = self.client(token_arg.as_deref())?;
                let result = client
                    .respond_collaboration_node(&run, &node, &content)
                    .await?;
                if structured_mode {
                    println!("{}", serde_json::to_string(&result)?);
                } else {
                    print!("{}", collaboration_output::render(&result));
                }
            }

            CollaborationCommands::Validate { file } => {
                let definition_yaml = std::fs::read_to_string(&file).map_err(|error| {
                    anyhow!("Failed to read YAML file {}: {error}", file.display())
                })?;
                let client = self.client(token_arg.as_deref())?;

                debug_request!(
                    debug,
                    "POST",
                    "/collaboration/definitions/validate",
                    json!({ "definition_yaml": &definition_yaml })
                );
                let validation = client
                    .validate_collaboration_definition(&definition_yaml)
                    .await?;
                debug_response!(debug, "200", &validation);
                let valid = validation
                    .get("valid")
                    .and_then(serde_json::Value::as_bool)
                    .unwrap_or(false);
                emit_collaboration_validation(&validation, structured_mode);
                if !valid {
                    std::process::exit(1);
                }
            }

            CollaborationCommands::Create {
                file,
                id,
                driver,
                bindings,
                context,
                topic,
                auto_start_on_service_invocation,
                no_session,
            } => {
                let definition_yaml = std::fs::read_to_string(&file).map_err(|error| {
                    anyhow!("Failed to read YAML file {}: {error}", file.display())
                })?;
                let participant_bindings = parse_custom_group_bindings(&bindings)?;
                let client = self.client(token_arg.as_deref())?;

                debug_request!(
                    debug,
                    "POST",
                    "/collaboration/definitions/validate",
                    json!({ "definition_yaml": &definition_yaml })
                );
                let validation = client
                    .validate_collaboration_definition(&definition_yaml)
                    .await?;
                debug_response!(debug, "200", &validation);
                if validation.get("valid").and_then(serde_json::Value::as_bool) != Some(true) {
                    emit_collaboration_validation(&validation, structured_mode);
                    std::process::exit(1);
                }
                validate_custom_group_bindings(&participant_bindings, &validation, &driver)?;

                debug_request!(
                    debug,
                    "POST",
                    "/groups",
                    json!({
                        "id": &id,
                        "driver_bot": &driver,
                        "participant_bindings": &participant_bindings,
                        "context": &context,
                        "topic": &topic,
                        "group_strategy": "state_machine",
                        "create_initial_session": !no_session,
                        "auto_start_on_service_invocation": auto_start_on_service_invocation,
                        "collaboration_definition_yaml": &definition_yaml
                    })
                );
                let result = client
                    .create_custom_group_with_initial_session(
                        CreateCustomGroupOptions {
                            id,
                            driver_bot: driver,
                            participant_bindings,
                            definition_yaml,
                            context,
                            topic,
                            auto_start_on_service_invocation,
                        },
                        !no_session,
                    )
                    .await?;
                debug_response!(
                    debug,
                    "200",
                    json!({
                        "id": &result.id,
                        "driver_bot": &result.driver_bot,
                        "participants": &result.participants,
                        "chat_url": &result.chat_url,
                        "session_id": &result.session_id
                    })
                );

                if no_session && let Some(session_id) = &result.session_id {
                    return Err(anyhow!(
                        "Group {} was created, but the server did not honor --no-session \
                         (created Session {}). Upgrade the server before using this option; \
                         the group and session have not been deleted.",
                        result.id,
                        session_id
                    ));
                }
                if structured_mode {
                    println!(
                        "{}",
                        serde_json::to_string(&json!({
                            "id": result.id,
                            "driver_bot": result.driver_bot,
                            "participants": result.participants,
                            "chat_url": result.chat_url,
                            "session_id": result.session_id,
                            "group_kind": result.group_kind,
                            "created": result.created
                        }))?
                    );
                } else {
                    println!("Custom collaboration group created:");
                    println!("  ID: {}", result.id);
                    println!("  Driver: {}", result.driver_bot);
                    println!("  Participants: {}", result.participants.join(", "));
                    if let Some(chat_url) = result.chat_url {
                        println!("  Chat URL: {chat_url}");
                    }
                    if let Some(session_id) = result.session_id {
                        println!("  Session: {session_id}");
                    }
                }
            }
        }
        Ok(())
    }
}
