//! Whether rlxd takes new work (#88, review 1): what makes `stop_if_idle` one step.
//!
//! rlx stops an rlxd that holds nothing. Looking first and stopping after leaves a moment in
//! which an agent starts, and the stop then kills it. So every request that starts something
//! rlxd would end by stopping (a PTY, a run, a job, the service) goes in through this door,
//! and is inside until its reply is made, when what it started can be seen. `stop_if_idle`
//! shuts the door only while nobody is inside, then looks again: whatever it finds was let
//! in before the door shut, and nothing is let in after. If rlxd holds something after all,
//! the door opens again.
//!
//! A plain stop shuts it for good: nothing starts in an rlxd that is ending.

use std::sync::{Arc, Mutex, MutexGuard};

/// The door every request that starts work goes through.
#[derive(Debug, Default)]
pub struct Door {
    state: Mutex<State>,
}

#[derive(Debug, Default)]
struct State {
    /// The requests let in whose replies aren't made yet.
    inside: usize,
    shut: Shutting,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum Shutting {
    #[default]
    Open,
    /// Shut while `stop_if_idle` looks, and until rlxd stops: it may open again.
    ForNow,
    /// rlxd is stopping.
    ForGood,
}

/// A request that was let in: inside until dropped.
#[derive(Debug)]
pub struct Inside(Arc<Door>);

/// The door, shut by `stop_if_idle`: dropped, it opens again, unless rlxd is stopping by
/// then ([`Door::shut_for_good`]).
#[derive(Debug)]
pub struct Shut(Arc<Door>);

impl Door {
    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|p| p.into_inner())
    }

    /// Lets a request in, or `None` when the door is shut: nothing of it may start.
    pub fn enter(self: &Arc<Self>) -> Option<Inside> {
        let mut state = self.state();
        if state.shut != Shutting::Open {
            return None;
        }
        state.inside += 1;
        Some(Inside(Arc::clone(self)))
    }

    /// Shuts the door, or `None` while a request is inside or the door is shut already.
    pub fn shut_if_quiet(self: &Arc<Self>) -> Option<Shut> {
        let mut state = self.state();
        if state.inside > 0 || state.shut != Shutting::Open {
            return None;
        }
        state.shut = Shutting::ForNow;
        Some(Shut(Arc::clone(self)))
    }

    /// Shuts the door for good, as rlxd stops: whoever is inside finishes, nobody else comes.
    pub fn shut_for_good(&self) {
        self.state().shut = Shutting::ForGood;
    }
}

impl Drop for Inside {
    fn drop(&mut self) {
        self.0.state().inside -= 1;
    }
}

impl Drop for Shut {
    fn drop(&mut self) {
        let mut state = self.0.state();
        if state.shut == Shutting::ForNow {
            state.shut = Shutting::Open;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_door_does_not_shut_on_a_request_that_is_inside() {
        let door = Arc::new(Door::default());
        let inside = door.enter().unwrap();
        assert!(door.shut_if_quiet().is_none(), "a PTY may be starting");
        drop(inside);
        assert!(door.shut_if_quiet().is_some());
    }

    #[test]
    fn nothing_is_let_in_once_it_is_shut_until_it_opens_again() {
        let door = Arc::new(Door::default());
        let shut = door.shut_if_quiet().unwrap();
        assert!(door.enter().is_none());
        assert!(door.shut_if_quiet().is_none(), "one stop at a time");
        drop(shut); // rlxd held something after all, or the asker left
        assert!(door.enter().is_some());
    }

    #[test]
    fn shut_for_good_it_never_opens_again() {
        let door = Arc::new(Door::default());
        let shut = door.shut_if_quiet().unwrap();
        door.shut_for_good();
        drop(shut);
        assert!(door.enter().is_none());
    }
}
