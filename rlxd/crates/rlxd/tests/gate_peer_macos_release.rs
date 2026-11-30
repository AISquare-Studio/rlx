//! The macOS gate peer check of a release build (handoff 0.10.3 rev 6, 5.1 Accept, "macOS"
//! and "The shipped binary"; task acceptance 3 (iv) and (v); #57):
//!
//! ```text
//! cargo test --release -p rlxd --test gate_peer_macos_release
//! ```
//!
//! rlx's app ships unsigned, so a release build has no Apple Team ID: it takes rlx's app at
//! `/Applications/rlx.app` alone, unsigned (`tests/release_build.rs` pairs one there, in
//! CI). Built without the `gate-test-requirement` feature, so nothing can change what it
//! takes: not `RLXD_TEST_GATE_REQUIREMENT` or `RLXD_TEST_GATE_INSTALL`, and not
//! `gate.requirement` in rlxd's config. A build with the feature skips this file. The
//! requirement a signed build will compile pins Apple's anchor, which the self-signed test
//! shows.
//!
//! The rlxd under test is a release build ([`release_rlxd`]), which has no gate dev mode
//! (handoff rev 7): the test build every `cargo test` makes has it, through rlxd's
//! dev-dependency on itself. So no credential here is minted in dev mode; each is planted
//! in gate.json, as any process of the user's could.
#![cfg(all(target_os = "macos", not(feature = "gate-test-requirement")))]

mod common;
mod macos_signing;

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use common::{TestHome, release_rlxd};
use macos_signing::{SelfSigned, Signing, TEST_IDENTIFIER, helper, test_requirement, try_helper};
use rlxd::peer::{macos_requirement, static_code_satisfies};

/// A Team ID for the requirement a signed build would compile: a test value.
const TEST_TEAM: &str = "RLXDTEST01";

/// The release build, built once. Every test asks for it first: under `cargo test
/// --release` the build replaces `CARGO_BIN_EXE_rlxd`, which the helpers are copies of.
fn release() -> PathBuf {
    static RELEASE: OnceLock<PathBuf> = OnceLock::new();
    RELEASE.get_or_init(release_rlxd).clone()
}

/// A fresh home that the release build serves.
fn release_home() -> TestHome {
    TestHome::new().with_binary(release())
}

/// A credential paired in gate.json, so a hello carrying it is refused only by the peer
/// check.
fn planted_credential(home: &TestHome) -> String {
    let credential = "a".repeat(64);
    home.plant("local", &credential);
    credential
}

/// Asserts `helper` can neither say `hello {role: "app"}` with a valid credential, nor,
/// once the user unpaired it, make the gate's first pairing.
fn refused(home: &TestHome, helper: &Path, credential: &str, why: &str) {
    let run = home.run_of(
        helper,
        &[
            "call",
            "--role",
            "app",
            "--gate-credential",
            credential,
            "status",
        ],
    );
    assert_eq!(run.code(), Some(1), "{why}: {run:?}");
    assert_eq!(run.error_code(), "not_gate", "{why}");
    assert!(
        home.log()
            .contains("which is not rlx's app at /Applications/rlx.app/Contents/MacOS/rlxapp"),
        "{why}: the peer check refused it, not the credential:\n{}",
        home.log()
    );
    let run = home.rlxd(&["gate", "unpair"]);
    assert_eq!(run.code(), Some(0), "{run:?}");
    let run = home.run_of(helper, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(1), "{why}: {run:?}");
    assert_eq!(run.error_code(), "not_gate", "{why}");
    assert!(!home.gate_json().exists(), "{why}: nothing was paired");
}

#[test]
fn a_self_signed_helper_with_the_identifier_and_team_is_refused_for_want_of_apples_anchor() {
    let home = release_home();
    let dir = home.root().join("helpers");
    let list = macos_signing::search_list();
    let identity = match SelfSigned::new(&dir.join("keychain"), TEST_TEAM) {
        Ok(identity) => identity,
        Err(why) => return macos_signing::skip_or_fail(&why),
    };
    let signed = try_helper(
        &dir,
        "self-signed",
        &Signing {
            identifier: "studio.aisquare.rlx",
            runtime: true,
            entitlements: &[],
            identity: Some(&identity),
        },
    );
    let self_signed = match signed {
        Ok(path) => path,
        Err(why) => {
            return macos_signing::skip_or_fail(&format!(
                "codesign can't sign from a keychain off the search list here: {why}"
            ));
        }
    };
    // The requirement a build with that Team ID compiles: the control satisfies it
    // without the anchor, so the anchor alone refuses a self-signed copy.
    let requirement = macos_requirement(TEST_TEAM);
    let without_anchor = requirement
        .strip_prefix("anchor apple generic and ")
        .expect("the requirement starts with the anchor");
    static_code_satisfies(&self_signed, without_anchor)
        .unwrap_or_else(|e| panic!("the control failed: {e}"));
    assert!(static_code_satisfies(&self_signed, &requirement).is_err());

    // The release build, unsigned, refuses it too, on the gate's first pairing and on a
    // hello with a valid credential: it is not rlx's app at its install path.
    let credential = planted_credential(&home);
    home.start();
    refused(&home, &self_signed, &credential, "self-signed");

    // Rev 7: gate.dev_mode in the config changes nothing in a release build.
    home.stop();
    std::fs::write(
        home.root().join("rlxd").join("config.toml"),
        "[gate]\ndev_mode = true\n",
    )
    .unwrap();
    home.start();
    assert_eq!(home.rlxd(&["gate", "unpair"]).code(), Some(0));
    let run = home.run_of(&self_signed, &["call", "gate.pair"]);
    assert_eq!(run.code(), Some(1), "{run:?}");
    assert_eq!(run.error_code(), "not_gate");
    assert!(home.log().contains("ignoring gate.dev_mode"));
    drop(identity);
    assert_eq!(
        macos_signing::search_list(),
        list,
        "the keychain search list is never written"
    );
}

#[test]
fn neither_the_test_variables_nor_the_config_change_what_it_takes() {
    let home = release_home().with_env("RLXD_TEST_GATE_REQUIREMENT", &test_requirement());
    let test_identity = helper(
        &home.root().join("helpers"),
        "test-identity",
        &Signing {
            identifier: TEST_IDENTIFIER,
            runtime: true,
            entitlements: &[],
            identity: None,
        },
    );
    // RLXD_TEST_GATE_INSTALL names the helper's own path as the install: a release build
    // never reads it.
    let install = format!(
        "user|{}|{}",
        test_identity.display(),
        test_identity.parent().unwrap().display()
    );
    let home = home.with_env("RLXD_TEST_GATE_INSTALL", &install);
    let credential = planted_credential(&home);
    std::fs::write(
        home.root().join("rlxd").join("config.toml"),
        format!("[gate]\nrequirement = '{}'\n", test_requirement()),
    )
    .unwrap();
    home.start();
    let status = home.status();
    assert_eq!(status["gate_trust"], "unsigned", "{status}");
    refused(&home, &test_identity, &credential, "the test identity");
    assert!(home.log().contains("ignoring gate.requirement"));
}

#[test]
fn the_shipped_binary_holds_the_install_the_anchor_and_no_test_override() {
    let binary = std::fs::read(release()).unwrap();
    let holds = |needle: &[u8]| {
        binary
            .windows(needle.len())
            .filter(|w| *w == needle)
            .count()
    };
    // The table's install is in it. The requirement a signed build compiles isn't: with no
    // Team ID, nothing calls for it (`macos_requirement` is unit-tested).
    assert!(holds(b"/Applications/rlx.app/Contents/MacOS/rlxapp") >= 1);
    for test_only in [
        &b"RLXD_TEST_GATE_REQUIREMENT"[..],
        &b"RLXD_TEST_GATE_INSTALL"[..],
        &b"gate-dev-mode"[..],
    ] {
        assert_eq!(
            holds(test_only),
            0,
            "{}",
            String::from_utf8_lossy(test_only)
        );
    }
}
