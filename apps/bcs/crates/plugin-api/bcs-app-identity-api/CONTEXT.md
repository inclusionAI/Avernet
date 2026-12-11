# Outbound application identity

The host assembling the chat A2A SDK adapter can select a linked
`OutboundAppIdentityFactory` by name under `[a2a_http_identity]` in server
configuration. The factory receives its own options. An invalid, missing or
ambiguous factory fails initialization.

For each outbound request the adapter supplies the Provider ID and the canonical
origin of the selected HTTP interface to `OutboundAppIdentity`. The plugin can
omit an optional credential, supply one sensitive header, or reject the request.
The adapter validates the header before sending it and asks the plugin for a
fresh credential on recovery requests. Credentials remain request-local.

The [plugin contract](src/lib.rs) defines the target and credential types. The
[Connector HTTP bindings](../../external-clients/bcs-a2a-http/CONTEXT.md) handle
transport and tracing for the distributed Connector.
