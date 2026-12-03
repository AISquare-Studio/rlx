//! Where the home is (#74): rlxd follows rlx 0.10.2's rule, `aisquare.core.paths.home_of`,
//! on the one table of cases rlx's own test reads too (`rlxd/tests/fixtures/home-rule.json`,
//! `tests/test_home_rule.py`). Each case is resolved three ways that must all name the
//! table's home:
//!
//! - `rlxd_client::Home::from_values`, the rule rlxd, rlxd-hook and the app link;
//! - Windows' pipe name, `\\.\pipe\rlxd-<hash of home>`, which must be the expected home's,
//!   so rlx's rlxd and the app's meet on one pipe;
//! - the real `rlxd here --json`, with only the case's variables and user's home set.
//!
//! And each of the table's pipe rows is the name `Home::pipe_name` gives its home.

mod common;

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::Command;

use rlxd_client::Home;
use serde_json::Value;

/// The variable that names the user's home directory, as rlx and rlxd read it here.
const USER_HOME_ENV: &str = if cfg!(windows) { "USERPROFILE" } else { "HOME" };

/// The table.
fn table() -> Value {
    let path = common::workspace()
        .join("tests")
        .join("fixtures")
        .join("home-rule.json");
    let text = std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    serde_json::from_str(&text).unwrap()
}

/// One case's folder, holding `user` and `elsewhere`; removed when dropped.
struct Scratch(PathBuf);

impl Scratch {
    fn new(index: usize) -> Self {
        let root =
            std::env::temp_dir().join(format!("rlxd-home-rule-{}-{index}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        for folder in ["user", "elsewhere"] {
            std::fs::create_dir_all(root.join(folder)).unwrap();
        }
        Self(final_path(&root))
    }

    fn user(&self) -> PathBuf {
        self.0.join("user")
    }

    /// `text` with `{user}` and `{elsewhere}` spelled out.
    fn spelled(&self, text: &str) -> String {
        text.replace("{user}", &self.user().to_string_lossy())
            .replace("{elsewhere}", &self.0.join("elsewhere").to_string_lossy())
    }

    /// The table's `home`: a leading `~` is the user's home.
    fn expected(&self, home: &str) -> PathBuf {
        match home.strip_prefix("~/") {
            Some(rest) => self.user().join(rest),
            None => PathBuf::from(self.spelled(home)),
        }
    }

    /// `under`, a `/`-separated path in this folder.
    fn at(&self, under: &str) -> PathBuf {
        under
            .split('/')
            .fold(self.0.clone(), |path, part| path.join(part))
    }
}

/// `path`'s final path, as pytest's `tmp_path` is spelled (Windows' long names, without
/// `\\?\`), so a junction's target is spelled as `realpath` spells the folder it is in.
fn final_path(path: &Path) -> PathBuf {
    let resolved = std::fs::canonicalize(path).unwrap();
    let text = resolved.to_string_lossy();
    match text.strip_prefix(r"\\?\") {
        Some(plain) if !plain.starts_with("UNC") => PathBuf::from(plain),
        _ => resolved,
    }
}

/// A link at `at` to `target`: a symbolic link on macOS and Linux, a junction on Windows
/// (`mklink /J`, which needs no privilege). The target need not be there.
fn link(at: &Path, target: &Path) {
    #[cfg(unix)]
    std::os::unix::fs::symlink(target, at).unwrap();
    #[cfg(windows)]
    {
        let made = Command::new("cmd")
            .args(["/C", "mklink", "/J"])
            .arg(at)
            .arg(target)
            .output()
            .unwrap();
        assert!(made.status.success(), "mklink /J: {made:?}");
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// The case's variables, spelled out: `RLX_HOME` and `AISQUARE_HOME` when it names them.
fn variables(case: &Value, scratch: &Scratch) -> BTreeMap<String, String> {
    case["env"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(name, value)| (name.clone(), scratch.spelled(value.as_str().unwrap())))
        .collect()
}

/// `rlxd here --json` in `cwd`, with the case's variables and user's home and no other home
/// variable: its `home`.
fn rlxd_here(user: &Path, cwd: &Path, vars: &BTreeMap<String, String>) -> String {
    let mut command = Command::new(env!("CARGO_BIN_EXE_rlxd"));
    command
        .args(["here", "--json"])
        .current_dir(cwd)
        .env_remove("RLX_HOME")
        .env_remove("AISQUARE_HOME")
        .env(USER_HOME_ENV, user)
        .envs(vars);
    let run = common::run(command, None);
    assert_eq!(run.code(), Some(3), "nothing runs for this home: {run:?}");
    let envelope = run.json();
    assert_eq!(envelope["ok"], true, "{run:?}");
    envelope["data"]["home"].as_str().unwrap().to_owned()
}

#[test]
fn rlxd_resolves_every_case_to_the_tables_home() {
    let table = table();
    let cases = table["cases"].as_array().unwrap();
    assert!(cases.len() >= 20, "the table has its cases");
    let mut ran = 0;
    for (index, case) in cases.iter().enumerate() {
        let name = case["name"].as_str().unwrap();
        if case["unix_only"] == true && cfg!(windows) {
            continue;
        }
        let scratch = Scratch::new(index);
        for folder in case["made"].as_array().unwrap() {
            std::fs::create_dir_all(scratch.at(folder.as_str().unwrap())).unwrap();
        }
        for (at, target) in case["links"].as_object().into_iter().flatten() {
            link(&scratch.at(at), &scratch.at(target.as_str().unwrap()));
        }
        let vars = variables(case, &scratch);
        let var = |name: &str| vars.get(name).map(OsString::from);
        let expected = scratch.expected(case["home"].as_str().unwrap());
        // The folder the case is read from: a relative home is read from it.
        let cwd = scratch.at(case["cwd"].as_str().unwrap_or("user"));

        let user = Some(scratch.user());
        let home = Home::from_values(var("RLX_HOME"), var("AISQUARE_HOME"), user, Some(&cwd))
            .unwrap_or_else(|e| panic!("{name}: {e}"));
        assert_eq!(home.root(), expected, "{name}");
        assert_eq!(
            home.pipe_name(),
            Home::at(&expected).pipe_name(),
            "{name}: Windows' pipe is the expected home's"
        );
        // rlxd prints the home with this OS's separators, as Python's str(Path) does:
        // the table's `{elsewhere}/h` is `...\elsewhere\h` on Windows.
        let native: PathBuf = expected.components().collect();
        assert_eq!(
            rlxd_here(&scratch.user(), &cwd, &vars),
            native.display().to_string(),
            "{name}: rlxd here"
        );
        ran += 1;
    }
    assert!(ran >= 20, "{ran} cases ran");
}

#[test]
fn each_pipe_row_is_the_name_its_home_gives() {
    let table = table();
    let pipes = table["pipes"].as_array().unwrap();
    let mut checked = 0;
    for row in pipes {
        let home = row["home"].as_str().unwrap();
        assert!(!Path::new(home).exists(), "{home} is hashed as written");
        // A home is hashed as it resolves, which is as written only where it is a whole
        // path: `/...` on macOS and Linux, `C:\...` on Windows (where `/...` takes the
        // working directory's drive).
        if !Path::new(home).is_absolute() {
            continue;
        }
        assert_eq!(
            Home::at(home).pipe_name(),
            row["pipe"].as_str().unwrap(),
            "{home}"
        );
        checked += 1;
    }
    assert!(checked > 0, "a row is a whole path here");
}
