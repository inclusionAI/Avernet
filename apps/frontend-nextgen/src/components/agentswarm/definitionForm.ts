/**
 * The state the definition editor edits.
 *
 * `manifestPristine` is what the YAML editor opened with: saving compares
 * against it to know whether the user wrote this document or is looking at the
 * one the library synthesized for them.
 */
export interface DefinitionForm {
  name: string;
  role: string;
  instructions: string;
  /** The agent's own model. Empty means inherit the Bot's — the same
   *  ``null`` the API reads as "no override", so a blank field and an
   *  unset model are one state rather than two. */
  model: string | null;
  /** Capability YAML. A first-class field, not a leftover: it decides the
   *  agent's persona and tools, and a definition without it loses them. */
  manifestDocument: string;
  /** The document the form opened with: the blank skeleton, not a saved one. */
  manifestPristine: string;
}