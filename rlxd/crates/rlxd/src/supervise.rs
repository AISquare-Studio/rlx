//! What rlxd's supervisors share (#19, SP1): the brain's (`crate::brain`) and the rlx
//! service's (`crate::service`).
//!
//! - **The backoff.** A child that ends is started again after a wait that doubles from
//!   [`BACKOFF_FIRST`] to [`BACKOFF_CAP`] with each start that fails, and starts over once
//!   a child has run [`HEALTHY`] from when it was ready (the brain's hello, the service's).
//! - **The record.** While a child runs, rlxd registers it in `<home>/daemons/` (4.1),
//!   with the child's pid and `argv`, not restartable (rlxd restarts it, not an upgrade).
//!   rlxd holds the record's lock itself, rather than the child: it is the child's parent
//!   and the record's one writer, so it takes the lock before the record exists (no reader
//!   can see a fresh record with a free lock and prune it), keeps it on a heartbeat of its
//!   own (every 5 s, registering again at a beat if it could not at first), and removes it
//!   the moment it sees the child end. If rlxd dies, the OS frees the lock.

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use rlxd_client::Home;
use tokio::task::JoinHandle;
use tokio::time::Instant;

use crate::log::{info, warning};
use crate::registry::{self, Registration};

/// The first wait before a child is started again.
pub const BACKOFF_FIRST: Duration = Duration::from_millis(250);

/// The longest wait before a child is started again.
pub const BACKOFF_CAP: Duration = Duration::from_secs(30);

/// How long a child must run for the next start to wait [`BACKOFF_FIRST`] again.
pub const HEALTHY: Duration = Duration::from_secs(30);

/// The wait before start number `failures` + 1: 250 ms, doubling, at most [`BACKOFF_CAP`].
pub fn backoff(failures: u32) -> Duration {
    let doublings = failures.saturating_sub(1).min(16);
    (BACKOFF_FIRST * 2u32.pow(doublings)).min(BACKOFF_CAP)
}

/// The starts that failed in a row, which the next wait doubles with.
#[derive(Debug, Default)]
pub struct Failures(u32);

impl Failures {
    /// One more end, of a child that was ready at `ready` (`None`: never): the wait before
    /// the next start. A child that ran [`HEALTHY`] from when it was ready starts the count
    /// over; one that never got ready, such as one that hangs before its hello, is never
    /// healthy, and its backoff grows.
    pub fn ended(&mut self, ready: Option<Instant>) -> Duration {
        self.0 = if ready.is_some_and(|at| at.elapsed() >= HEALTHY) {
            1
        } else {
            self.0.saturating_add(1)
        };
        backoff(self.0)
    }

    /// An end that was no failure, such as a restart rlxd asked for: the next start waits
    /// nothing, and the one after that the first wait.
    pub fn clear(&mut self) {
        self.0 = 0;
    }
}

/// A child's record in the registry (4.1), kept by a task of its own: written once the
/// child is ready, beaten every [`registry::HEARTBEAT`] whatever the child is doing, written
/// again at a beat when it could not be, and left as the child ends.
pub struct Record {
    held: Arc<Mutex<Option<Registration>>>,
    task: JoinHandle<()>,
}

impl Record {
    /// Registers child `pid`, run as `argv`, as `kind`; `name` is how the log says it.
    pub fn keep(
        home: Home,
        name: &'static str,
        kind: &'static str,
        pid: u32,
        argv: Vec<String>,
    ) -> Self {
        let first = tokio::task::block_in_place(|| register(&home, name, kind, pid, &argv));
        let held = Arc::new(Mutex::new(first));
        let beating = Arc::clone(&held);
        let task = tokio::spawn(async move {
            let mut beat = tokio::time::interval(registry::HEARTBEAT);
            beat.reset();
            loop {
                beat.tick().await;
                tokio::task::block_in_place(|| {
                    let mut held = beating.lock().unwrap_or_else(PoisonError::into_inner);
                    match held.as_mut() {
                        Some(registration) => {
                            if let Err(e) = registration.beat() {
                                warning!("{name}: its heartbeat could not be written: {e}");
                            }
                        }
                        None => *held = register(&home, name, kind, pid, &argv),
                    }
                });
            }
        });
        Self { held, task }
    }

    /// Stops the beat and leaves the registry.
    pub fn leave(self) {
        self.task.abort();
        let registration = self
            .held
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .take();
        if let Some(registration) = registration {
            tokio::task::block_in_place(|| registration.leave());
        }
    }
}

/// The child's record in the registry, or `None`: it runs unregistered until a beat
/// registers it, as rlxd's own registration does.
fn register(
    home: &Home,
    name: &str,
    kind: &str,
    pid: u32,
    argv: &[String],
) -> Option<Registration> {
    let cwd = Some(home.root().display().to_string());
    match Registration::register_process(home, kind, pid, argv.to_vec(), false, cwd) {
        Ok(registration) => {
            info!("{name}: registered as {}", registration.id());
            Some(registration)
        }
        Err(e) => {
            warning!("{name}: unregistered, trying again at the next beat: {e}");
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failure_doubles_the_wait_and_a_healthy_run_starts_it_over() {
        let mut failures = Failures::default();
        let waits: Vec<u128> = (0..4).map(|_| failures.ended(None).as_millis()).collect();
        assert_eq!(waits, [250, 500, 1000, 2000]);
        let long_ago = Instant::now().checked_sub(HEALTHY + Duration::from_secs(1));
        assert_eq!(
            failures.ended(long_ago),
            BACKOFF_FIRST,
            "a healthy run starts over"
        );
        assert_eq!(failures.ended(Some(Instant::now())), BACKOFF_FIRST * 2);
        failures.clear();
        assert_eq!(failures.ended(None), BACKOFF_FIRST);
    }
}
