//! `rlxd serve --at-login --env NAME=VALUE` (#19, SP3): a Windows logon task gives its program
//! no environment, so a named home's task names the home on the command line.

mod common;

use std::process::Stdio;

use common::{TestHome, eventually};

#[test]
fn a_login_item_names_its_home_on_the_command_line() {
    let home = TestHome::new();
    let elsewhere = TestHome::new();
    let named = format!("RLX_HOME={}", home.root().display());
    let mut serving = elsewhere
        .command(&["serve", "--at-login", "--env", &named])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    eventually("it serves the home it was given", || {
        home.rlxd(&["status", "--json"]).code() == Some(0)
    });
    assert_eq!(home.status()["service"]["at_login"], true);
    assert_ne!(
        elsewhere.rlxd(&["status", "--json"]).code(),
        Some(0),
        "not the one its environment names"
    );
    home.stop();
    assert!(serving.wait().unwrap().success());
}

#[test]
fn it_is_a_login_items_alone_and_sets_nothing_but_a_homes_variables() {
    let home = TestHome::new();
    for refused in [
        &["serve", "--env", "RLX_HOME=/x"][..],
        &["serve", "--at-login", "--env", "PATH=/x"][..],
        &["serve", "--at-login", "--env", "RLX_HOME"][..],
    ] {
        let run = home.rlxd(refused);
        assert_eq!(run.code(), Some(2), "{refused:?}: {run:?}");
    }
    assert_ne!(
        home.rlxd(&["status", "--json"]).code(),
        Some(0),
        "none started"
    );
}
