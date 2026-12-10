//! Whether a job fires: the one place every fire is decided (handoff 0.11.0, 2.3 and 7.6),
//! a pure function of the job and the moment, so each rule is a unit test.
//!
//! The app-absent rule is [`app_policy`] alone. A job with no app gate client connected
//! is skipped `app_absent` (2.3), unless its `run_when` is `always` (#26): then it fires,
//! and rlxd decides its run's gated calls under the job's `allowed_tools` (the gate's
//! app-absent branch, `runner::gate`).

use jiff::Timestamp;
use rlxd_proto::{CatchUp, FireCause, RunWhen, SkipReason};

/// What [`decide`] reads of a job.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Job {
    /// `enabled: false` (the app's): it never fires, nor owes a fire.
    pub enabled: bool,
    pub paused: bool,
    pub catch_up: CatchUp,
    /// `app_present`, or `always`: it fires with no app too (#26).
    pub run_when: RunWhen,
}

/// Whether an app gate client is connected.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Presence {
    App,
    Absent,
}

/// Why a fire is being decided.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Cause {
    /// It came due, on time.
    Due,
    /// It came due while rlxd was down or the clock jumped past it: one or more scheduled
    /// times, decided once.
    Missed,
    /// An app gate client connected, and the job owes a fire it skipped `app_absent`.
    Owed,
}

/// The moment a fire is decided at.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Moment {
    pub now: Timestamp,
    pub cause: Cause,
    pub presence: Presence,
    /// Whether the job's last run is still queued or running.
    pub last_run_live: bool,
    /// Until when a run of the job was rate-limited.
    pub held_until: Option<Timestamp>,
}

/// What to do.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decision {
    /// Fire, for this cause.
    Fire(FireCause),
    /// Record `job.skipped` for this reason.
    Skip(SkipReason),
    /// Nothing: an owed fire whose `catch_up` is `skip`, or that can't be made now, waits
    /// for the next scheduled time.
    Nothing,
}

/// What the app's presence allows: the app-absent rule, in one place.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AppPolicy {
    /// Fire as usual: the app is there to decide the run's gated calls.
    Fire,
    /// Don't fire: `app_absent`.
    Skip,
}

/// Whether `job` may fire with the app's `presence`: while an app gate client is
/// connected (2.3), and with none only for `run_when: always` (#26).
pub fn app_policy(job: &Job, presence: Presence) -> AppPolicy {
    match (presence, job.run_when) {
        (Presence::App, _) | (Presence::Absent, RunWhen::Always) => AppPolicy::Fire,
        (Presence::Absent, RunWhen::AppPresent) => AppPolicy::Skip,
    }
}

/// Whether `job` fires at `moment`. In order: paused, the app's presence (so a missed fire
/// with no app is `app_absent`, as 7.6 has it), overlap, the rate limit, then `catch_up`
/// for a fire it couldn't make on time.
pub fn decide(job: &Job, moment: &Moment) -> Decision {
    // A disabled job fires nothing, skips nothing and owes nothing.
    if !job.enabled {
        return Decision::Nothing;
    }
    if moment.cause == Cause::Owed {
        // An owed fire is made once, when it can be, and only for `once`; else it is let
        // go, and the next scheduled time comes as usual.
        if job.catch_up == CatchUp::Skip
            || job.paused
            || app_policy(job, moment.presence) == AppPolicy::Skip
        {
            return Decision::Nothing;
        }
    }
    if job.paused {
        return Decision::Skip(SkipReason::Paused);
    }
    if app_policy(job, moment.presence) == AppPolicy::Skip {
        return Decision::Skip(SkipReason::AppAbsent);
    }
    if moment.last_run_live {
        return Decision::Skip(SkipReason::Overlap);
    }
    if moment.held_until.is_some_and(|until| until > moment.now) {
        return Decision::Skip(SkipReason::RateLimited);
    }
    match (moment.cause, job.catch_up) {
        (Cause::Due, _) => Decision::Fire(FireCause::Due),
        (Cause::Missed | Cause::Owed, CatchUp::Once) => Decision::Fire(FireCause::CatchUp),
        (Cause::Missed, CatchUp::Skip) => Decision::Skip(SkipReason::Missed),
        (Cause::Owed, CatchUp::Skip) => Decision::Nothing,
    }
}

/// Why `job.run_now` is refused.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RunNowRefused {
    /// The job is disabled: `job_disabled`.
    Disabled,
    /// No app gate client: `app_absent`.
    AppAbsent,
    /// The job's last run is live: `job_running`.
    Running,
    /// A run of the job was rate-limited until then: `rate_limited`.
    RateLimited(Timestamp),
}

/// Whether `job.run_now` fires `job` now. It is an explicit act, so `paused` doesn't stop
/// it; a disabled job, the app's absence, overlap and the rate limit do. With no app gate
/// client it is refused for every job, a `run_when: always` one too: only a scheduled
/// fire runs with no app watching (#26, #4766).
pub fn run_now(job: &Job, moment: &Moment) -> Result<(), RunNowRefused> {
    if !job.enabled {
        return Err(RunNowRefused::Disabled);
    }
    if moment.presence == Presence::Absent {
        return Err(RunNowRefused::AppAbsent);
    }
    if moment.last_run_live {
        return Err(RunNowRefused::Running);
    }
    match moment.held_until {
        Some(until) if until > moment.now => Err(RunNowRefused::RateLimited(until)),
        _ => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn job(paused: bool, catch_up: CatchUp) -> Job {
        Job {
            enabled: true,
            paused,
            catch_up,
            run_when: RunWhen::AppPresent,
        }
    }

    #[test]
    fn a_disabled_job_never_fires_nor_owes() {
        let off = Job {
            enabled: false,
            paused: false,
            catch_up: CatchUp::Once,
            run_when: RunWhen::Always,
        };
        for cause in [Cause::Due, Cause::Missed, Cause::Owed] {
            for presence in [Presence::App, Presence::Absent] {
                assert_eq!(
                    decide(&off, &moment(cause, presence)),
                    Decision::Nothing,
                    "{cause:?} {presence:?}"
                );
            }
        }
        assert_eq!(
            run_now(&off, &moment(Cause::Due, Presence::App)),
            Err(RunNowRefused::Disabled)
        );
    }

    fn moment(cause: Cause, presence: Presence) -> Moment {
        Moment {
            now: "2027-01-01T00:00:00Z".parse().unwrap(),
            cause,
            presence,
            last_run_live: false,
            held_until: None,
        }
    }

    #[test]
    fn a_due_fire_fires_with_the_app_and_is_skipped_without_it() {
        let quiet = job(false, CatchUp::Skip);
        assert_eq!(
            decide(&quiet, &moment(Cause::Due, Presence::App)),
            Decision::Fire(FireCause::Due)
        );
        assert_eq!(
            decide(&quiet, &moment(Cause::Due, Presence::Absent)),
            Decision::Skip(SkipReason::AppAbsent)
        );
    }

    #[test]
    fn the_rules_come_in_order_paused_app_overlap_rate_limit() {
        let mut all = moment(Cause::Due, Presence::Absent);
        all.last_run_live = true;
        all.held_until = Some("2027-01-01T00:05:00Z".parse().unwrap());
        let paused = job(true, CatchUp::Once);
        assert_eq!(decide(&paused, &all), Decision::Skip(SkipReason::Paused));
        let running = job(false, CatchUp::Once);
        assert_eq!(
            decide(&running, &all),
            Decision::Skip(SkipReason::AppAbsent)
        );
        all.presence = Presence::App;
        assert_eq!(decide(&running, &all), Decision::Skip(SkipReason::Overlap));
        all.last_run_live = false;
        assert_eq!(
            decide(&running, &all),
            Decision::Skip(SkipReason::RateLimited)
        );
        all.held_until = Some("2026-12-31T23:59:00Z".parse().unwrap());
        assert_eq!(
            decide(&running, &all),
            Decision::Fire(FireCause::Due),
            "reset"
        );
    }

    #[test]
    fn a_missed_fire_follows_catch_up_and_with_no_app_is_app_absent() {
        let missed = moment(Cause::Missed, Presence::App);
        assert_eq!(
            decide(&job(false, CatchUp::Once), &missed),
            Decision::Fire(FireCause::CatchUp)
        );
        assert_eq!(
            decide(&job(false, CatchUp::Skip), &missed),
            Decision::Skip(SkipReason::Missed)
        );
        let alone = moment(Cause::Missed, Presence::Absent);
        assert_eq!(
            decide(&job(false, CatchUp::Once), &alone),
            Decision::Skip(SkipReason::AppAbsent)
        );
    }

    #[test]
    fn an_owed_fire_is_made_once_for_once_and_let_go_for_skip() {
        let back = moment(Cause::Owed, Presence::App);
        assert_eq!(
            decide(&job(false, CatchUp::Once), &back),
            Decision::Fire(FireCause::CatchUp)
        );
        assert_eq!(decide(&job(false, CatchUp::Skip), &back), Decision::Nothing);
        assert_eq!(decide(&job(true, CatchUp::Once), &back), Decision::Nothing);
        let mut busy = back;
        busy.last_run_live = true;
        assert_eq!(
            decide(&job(false, CatchUp::Once), &busy),
            Decision::Skip(SkipReason::Overlap)
        );
    }

    #[test]
    fn run_now_ignores_paused_and_refuses_no_app_overlap_and_the_rate_limit() {
        let paused = job(true, CatchUp::Skip);
        let mut now = moment(Cause::Due, Presence::App);
        assert_eq!(run_now(&paused, &now), Ok(()));
        now.presence = Presence::Absent;
        assert_eq!(run_now(&paused, &now), Err(RunNowRefused::AppAbsent));
        now.presence = Presence::App;
        now.last_run_live = true;
        assert_eq!(run_now(&paused, &now), Err(RunNowRefused::Running));
        now.last_run_live = false;
        let until: Timestamp = "2027-01-01T00:05:00Z".parse().unwrap();
        now.held_until = Some(until);
        assert_eq!(
            run_now(&paused, &now),
            Err(RunNowRefused::RateLimited(until))
        );
    }

    #[test]
    fn a_job_that_runs_always_fires_with_no_app_and_never_owes() {
        let always = Job {
            run_when: RunWhen::Always,
            ..job(false, CatchUp::Once)
        };
        assert_eq!(app_policy(&always, Presence::Absent), AppPolicy::Fire);
        assert_eq!(app_policy(&always, Presence::App), AppPolicy::Fire);
        assert_eq!(
            app_policy(&job(false, CatchUp::Once), Presence::Absent),
            AppPolicy::Skip
        );
        let absent = moment(Cause::Due, Presence::Absent);
        assert_eq!(decide(&always, &absent), Decision::Fire(FireCause::Due));
        assert_eq!(
            decide(&job(false, CatchUp::Once), &absent),
            Decision::Skip(SkipReason::AppAbsent)
        );
        let missed = moment(Cause::Missed, Presence::Absent);
        assert_eq!(decide(&always, &missed), Decision::Fire(FireCause::CatchUp));
        // Not by run_now: only a scheduled fire runs with no app watching.
        assert_eq!(run_now(&always, &absent), Err(RunNowRefused::AppAbsent));
        assert_eq!(run_now(&always, &moment(Cause::Due, Presence::App)), Ok(()));
        // Paused still skips it, as any job.
        let paused = Job {
            paused: true,
            ..always
        };
        assert_eq!(decide(&paused, &absent), Decision::Skip(SkipReason::Paused));
    }
}
