//! Per-reader retry pacing for providers that return empty before BLOCK.
use std::time::Duration;

#[derive(Clone, Default)]
pub struct EmptyReadBackoff(Duration);

impl EmptyReadBackoff {
    pub fn observe(&mut self, empty: bool, elapsed: Duration, block: Duration) -> Option<Duration> {
        if !empty || elapsed >= block {
            self.0 = Duration::ZERO;
            return None;
        }
        self.0 = (self.0 * 2).clamp(Duration::from_millis(100), Duration::from_secs(1));
        Some(self.0)
    }
}

#[test]
fn only_consecutive_early_empty_pages_back_off() {
    let mut reader = EmptyReadBackoff::default();
    let block = Duration::from_secs(120);
    for (empty, elapsed) in [(true, block), (false, Duration::ZERO)] {
        for ms in [100, 200, 400, 800, 1000, 1000] {
            assert_eq!(reader.observe(true, Duration::ZERO, block), Some(Duration::from_millis(ms)));
        }
        assert_eq!(reader.observe(empty, elapsed, block), None);
    }
}
