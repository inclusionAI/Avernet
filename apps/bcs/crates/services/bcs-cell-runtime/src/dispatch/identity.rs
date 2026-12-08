//! The Cell named by an A2A identity.

use std::fmt;

/// An A2A identity that is present but does not name a Cell.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct InvalidIdentity;

impl fmt::Display for InvalidIdentity {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("A2A identity requires a Cell prefix")
    }
}

impl std::error::Error for InvalidIdentity {}

/// The Cell of a session id (`s0042.cell-a_7f3a9c1234567890`) or, with
/// `task`, of a task id (`<session id>.<nonce>`). `None` when it names none.
pub fn cell_of_identity(identity: &str, task: bool) -> Option<String> {
    const MAX_PINNED_ID_BYTES: usize = 200;
    if identity.len() > MAX_PINNED_ID_BYTES {
        return None;
    }
    let session = if task {
        let (session, nonce) = identity.rsplit_once('.')?;
        if !identity_part(nonce) {
            return None;
        }
        session
    } else {
        identity
    };
    let sid = bcs_dist_model::Sid(session.to_owned());
    let (_, digits, key) = sid.parts().ok()?;
    let (cell, nonce) = key.split_once('_')?;
    if digits.len() > 9 || !identity_part(nonce) || !crate::valid_name(cell) {
        return None;
    }
    Some(cell.to_owned())
}

fn identity_part(part: &str) -> bool {
    !part.is_empty()
        && part.bytes().all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
}
