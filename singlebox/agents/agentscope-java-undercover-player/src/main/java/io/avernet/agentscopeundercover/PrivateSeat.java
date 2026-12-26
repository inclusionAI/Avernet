package io.avernet.agentscopeundercover;

/** In-memory private player identity retained across WebSocket reconnects. */
record PrivateSeat(int seat, String word) {}
