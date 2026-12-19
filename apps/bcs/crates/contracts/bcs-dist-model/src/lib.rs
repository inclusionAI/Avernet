//! Distributed coordination data contracts.
//!
//! Declarations only: no storage, transport, identity generation or runtime policy.
//! Backend cursor encoding is opaque; stable business identities survive backend
//! replacement. Validation belongs to the admitting service and repository port;
//! the exceptions are the shared `s<digits>.` prefix read (`shard_of`/
//! `Sid::shard`/`Sid::parts`) and its text form `ShardId::prefix`; the u32
//! range they read and render is inherent in `ShardId`. The opaque context
//! bound is shared by admission and the serialized dispatch identity slot.

pub mod dispatch;
pub mod hop;
pub mod ids;
pub mod input;
pub mod output;
pub mod runner;
pub mod session;
pub mod task;

pub use dispatch::*;
pub use hop::*;
pub use ids::*;
pub use input::*;
pub use output::*;
pub use runner::*;
pub use session::*;
pub use task::*;
