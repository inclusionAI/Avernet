//! Optional local activity signals. A request id only identifies an in-process guard.
use std::{sync::{Arc, atomic::{AtomicU64, Ordering}}, panic::AssertUnwindSafe};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CellActivity {
    Waiting(u64),
    WaitEnded { id: u64, timeout: bool },
    Writing(u64),
    Released(u64),
    Draining { revision: Option<u64> },
    Stopped { revision: Option<u64> },
    Revoked { revision: Option<u64> },
}

type Listener = dyn Fn(&str, CellActivity) + Send + Sync;

#[derive(Clone)]
pub struct CellObserver(Arc<Listener>);

impl CellObserver {
    pub fn new(callback: impl Fn(&str, CellActivity) + Send + Sync + 'static) -> Self {
        Self(Arc::new(callback))
    }

    pub(crate) fn emit(&self, cell: &str, event: CellActivity) {
        let _ = std::panic::catch_unwind(AssertUnwindSafe(|| (self.0)(cell, event)));
    }

    pub(crate) fn waiting(&self, cell: &str) -> Guard {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let id = NEXT.fetch_add(1, Ordering::Relaxed);
        self.emit(cell, CellActivity::Waiting(id));
        Guard { id, observer: self.clone(), cell: cell.into(), writing: false, timeout: false }
    }
}

pub(crate) struct Guard {
    id: u64,
    observer: CellObserver,
    cell: String,
    writing: bool,
    pub timeout: bool,
}

impl Guard {
    pub fn acquired(&mut self) {
        self.writing = true;
        self.observer.emit(&self.cell, CellActivity::WaitEnded { id: self.id, timeout: false });
        self.observer.emit(&self.cell, CellActivity::Writing(self.id));
    }
}

impl Drop for Guard {
    fn drop(&mut self) {
        self.observer.emit(&self.cell, if self.writing {
            CellActivity::Released(self.id)
        } else {
            CellActivity::WaitEnded { id: self.id, timeout: self.timeout }
        });
    }
}
