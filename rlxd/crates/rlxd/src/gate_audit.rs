//! The gate's audit (5.1, the hub's ruling of 2026-11-29): `<home>/rlxd/gate-audit.jsonl`,
//! beside `gate.json`, one [`GateAuditRecord`] a line, oldest first.
//!
//! - **What it keeps.** Every pairing, answer and unpairing (`gate_types::AUDITED`), each
//!   with who approved it. Never a credential, a credential's hash or the token: the
//!   records are the `gate` topic's events, which carry none.
//! - **Durably, before the reply.** A record is appended and flushed to disk (`fsync`)
//!   before rlxd answers the call that made it, so no credential is ever handed out that
//!   the audit doesn't hold. The file is 0600, opened without following a link.
//! - **It outlives the devices.** Unpairing every device removes `gate.json`, never the
//!   audit; that it has records is what tells a pairing after a reset (`cli-reset`) from
//!   the very first (`cli-tofu`).
//! - **A torn line**, which a crash mid-append can leave, is read past and counted: the
//!   next append starts on a line of its own.

use std::fs;
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use rlxd_proto::{Data, GateAuditRecord};

use crate::{clock, files};

/// The audit's file name, beside `gate.json`.
pub const FILE: &str = "gate-audit.jsonl";

/// The gate's audit file.
pub struct Audit {
    path: PathBuf,
}

impl Audit {
    /// The audit beside `gate_json`.
    pub fn beside(gate_json: &Path) -> Self {
        Self {
            path: gate_json.with_file_name(FILE),
        }
    }

    /// Whether the audit holds anything: whether this home ever paired a device, since
    /// the first pairing is the first record.
    pub fn has_records(&self) -> bool {
        fs::metadata(&self.path).is_ok_and(|meta| meta.len() > 0)
    }

    /// The audit's path, for tests.
    #[cfg(test)]
    pub fn path_for_tests(&self) -> &Path {
        &self.path
    }

    /// Appends a record of `type` with `data`, now, and flushes it to disk.
    pub fn append(&self, r#type: &str, data: Data) -> io::Result<()> {
        let record = GateAuditRecord::new(clock::now(), r#type, data)
            .map_err(|e| io::Error::other(format!("not an audit record: {e}")))?;
        let mut line = serde_json::to_vec(&record).map_err(io::Error::other)?;
        line.push(b'\n');
        let mut file = open(&self.path)?;
        files::restrict(&self.path)?;
        if !ends_a_line(&mut file)? {
            line.insert(0, b'\n');
        }
        file.write_all(&line)?;
        file.sync_data()
    }

    /// The latest `limit` records, oldest first, and how many lines could not be read as
    /// records: none when there is no audit yet.
    pub fn latest(&self, limit: usize) -> io::Result<(Vec<GateAuditRecord>, u64)> {
        let text = match fs::read_to_string(&self.path) {
            Ok(text) => text,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok((Vec::new(), 0)),
            Err(e) => return Err(e),
        };
        let mut unreadable = 0;
        let mut records: Vec<GateAuditRecord> = text
            .lines()
            .filter(|line| !line.trim().is_empty())
            .filter_map(|line| match serde_json::from_str(line) {
                Ok(record) => Some(record),
                Err(_) => {
                    unreadable += 1;
                    None
                }
            })
            .collect();
        let skip = records.len().saturating_sub(limit);
        records.drain(..skip);
        Ok((records, unreadable))
    }
}

/// The audit at `path`, opened to append: created 0600, never through a link.
fn open(path: &Path) -> io::Result<fs::File> {
    let mut options = fs::OpenOptions::new();
    options.create(true).append(true).read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    }
    options.open(path)
}

/// Whether `file` is empty or ends with a newline: else a crash cut its last line.
fn ends_a_line(file: &mut fs::File) -> io::Result<bool> {
    let length = file.seek(SeekFrom::End(0))?;
    if length == 0 {
        return Ok(true);
    }
    file.seek(SeekFrom::End(-1))?;
    let mut last = [0u8; 1];
    file.read_exact(&mut last)?;
    Ok(last[0] == b'\n')
}

#[cfg(test)]
mod tests {
    use rlxd_proto::{GatePaired, gate_approvers, gate_types};
    use serde_json::Value;

    use super::*;

    fn paired(device: &str) -> Data {
        let paired = GatePaired::new(
            device,
            "local",
            gate_approvers::CLI_TOFU,
            false,
            rlxd_proto::GateTrust::UnsignedUser,
        )
        .unwrap();
        match serde_json::to_value(paired).unwrap() {
            Value::Object(data) => data,
            _ => unreachable!(),
        }
    }

    #[test]
    fn records_are_appended_whole_and_a_torn_line_is_read_past() {
        let dir = std::env::temp_dir().join(format!("rlxd-audit-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let audit = Audit::beside(&dir.join("gate.json"));
        assert!(!audit.has_records());
        assert_eq!(audit.latest(10).unwrap().0.len(), 0);
        audit.append(gate_types::PAIRED, paired("a")).unwrap();
        assert!(audit.has_records());
        // A crash mid-append leaves a line without its newline.
        fs::OpenOptions::new()
            .append(true)
            .open(&audit.path)
            .unwrap()
            .write_all(b"{\"time\":\"2026")
            .unwrap();
        audit.append(gate_types::PAIRED, paired("b")).unwrap();
        let (records, unreadable) = audit.latest(10).unwrap();
        let devices: Vec<&Value> = records.iter().map(|r| &r.data["device"]).collect();
        assert_eq!(devices, ["a", "b"]);
        assert_eq!(unreadable, 1);
        let (records, _) = audit.latest(1).unwrap();
        assert_eq!(records[0].data["device"], "b", "the latest");
        assert!(
            audit.append("gate.pair_requested", Data::new()).is_err(),
            "only the audited types"
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&audit.path).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }
        let _ = fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn the_audit_is_never_written_through_a_link() {
        let dir = std::env::temp_dir().join(format!("rlxd-audit-link-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let elsewhere = dir.join("elsewhere");
        fs::write(&elsewhere, "").unwrap();
        std::os::unix::fs::symlink(&elsewhere, dir.join(FILE)).unwrap();
        let audit = Audit::beside(&dir.join("gate.json"));
        assert!(audit.append(gate_types::PAIRED, paired("a")).is_err());
        assert_eq!(fs::read_to_string(&elsewhere).unwrap(), "");
        let _ = fs::remove_dir_all(&dir);
    }
}
