//! Friend-connection route tests.
//!
//! Split target (1_329-line baseline): fixtures in `fixtures`, read-side and
//! write-side behavior suites beside. The retired V1 friendship suites are
//! gone; `retired` pins their 404 unmounted boundary.

#[path = "friendship_routes/fixtures.rs"]
mod fixtures;
#[path = "friendship_routes/read.rs"]
mod read;
#[path = "friendship_routes/retired.rs"]
mod retired;
#[path = "friendship_routes/write.rs"]
mod write;

#[path = "friendship_routes/logging.rs"]
mod logging;
