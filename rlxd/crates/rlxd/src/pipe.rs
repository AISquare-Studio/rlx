//! `rlxd pipe` (#89, handoff 1.9): one connection to this home's rlxd, kept open for the
//! program that started it. rlx's TUI holds one, as it holds `tmux -C`: a request on it
//! costs no process, and what rlxd streams arrives as it happens.
//!
//! It connects, checks and authenticates as `rlxd call` does, says `hello`, and prints
//! `hello`'s reply, its id 0, as its first line. From then on stdin's bytes go to rlxd and
//! rlxd's to stdout, as they are, both ways at once. Every frame is the caller's to write
//! and to read; a request may be written before `hello`'s reply is read.
//!
//! It ends with whichever side ends first, and at once:
//! - stdin's end, so a caller that is killed leaves no client behind. A reply still on its
//!   way is dropped: keep stdin open until it has come.
//! - rlxd's, also while nothing is asked. On Windows a client that stayed connected to an
//!   rlxd that stopped would keep its pipe's name, and the next rlxd, which must be the
//!   first to make it, could not start.
//!
//! Exits 0 once stdin ended, 1 when `hello` was refused or rlxd ended the connection, and 3
//! when no rlxd runs.
//!
//! It carries both directions through tokio and not through [`rlxd_client::Connection`],
//! which does one thing at a time: on Windows that one's pipe is opened for synchronous use,
//! where a read that waits holds up every write.

use std::process::ExitCode;

use rlxd_client::Home;
use rlxd_proto::{Envelope, PROTOCOL_VERSION, Request, RequestId, methods};
use serde_json::json;
use tokio::io::{self, AsyncBufReadExt, AsyncRead, AsyncWrite, AsyncWriteExt, BufReader};

use crate::cli::{self, AskError};
use crate::out;

/// The `client` its `hello` names.
const CLIENT: &str = "rlxd-pipe";

/// `hello`'s id, which the caller's own requests leave alone.
const HELLO_ID: u32 = 0;

/// `rlxd pipe --role <role>`.
pub fn pipe(role: &str) -> ExitCode {
    let home = match Home::from_env() {
        Ok(home) => home,
        Err(e) => return cli::report(AskError::NotRunning(e.to_string())),
    };
    let hello = match hello(&home, role) {
        Ok(hello) => hello,
        Err(error) => return cli::report(error),
    };
    let runtime = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(e) => return cli::report(AskError::Failed(format!("cannot start: {e}"))),
    };
    let exit = runtime.block_on(async {
        match open(&home).await {
            Ok(stream) => carry(stream, &hello).await,
            Err(error) => cli::report(error),
        }
    });
    // A read of stdin waits on a thread of its own, which nothing can end: not waited for.
    runtime.shutdown_background();
    exit
}

/// `hello`'s frame, with its newline.
fn hello(home: &Home, role: &str) -> Result<String, AskError> {
    let token = cli::token_for(home, &cli::Target::default())?;
    let params = cli::hello_params(&token, &json!(PROTOCOL_VERSION), CLIENT, role);
    let failed = |e: &dyn std::fmt::Display| AskError::Failed(e.to_string());
    let request =
        Request::new(RequestId::from(HELLO_ID), methods::HELLO, params).map_err(|e| failed(&e))?;
    let mut frame = serde_json::to_string(&request).map_err(|e| failed(&e))?;
    frame.push('\n');
    Ok(frame)
}

/// A connection to `home`'s rlxd that reads and writes at once, checked as
/// [`rlxd_client::Connection::open`] checks it.
#[cfg(unix)]
async fn open(home: &Home) -> Result<tokio::net::UnixStream, AskError> {
    let stream = cli::connect(home, None)?.into_stream();
    stream
        .set_nonblocking(true)
        .and_then(|()| tokio::net::UnixStream::from_std(stream))
        .map_err(|e| AskError::Failed(e.to_string()))
}

#[cfg(windows)]
async fn open(home: &Home) -> Result<tokio::net::windows::named_pipe::NamedPipeClient, AskError> {
    use rlxd_client::ConnectError;
    use std::time::{Duration, Instant};
    use tokio::net::windows::named_pipe::ClientOptions;

    /// Every instance of the pipe is busy: wait for one to come free, as the client does.
    const ERROR_PIPE_BUSY: i32 = 231;
    let endpoint = home.pipe_name();
    let deadline = Instant::now() + Duration::from_secs(5);
    let stream = loop {
        let error = match ClientOptions::new().open(&endpoint) {
            Ok(stream) => break stream,
            Err(error) => error,
        };
        if error.kind() == io::ErrorKind::NotFound {
            let not_running = ConnectError::NotRunning {
                endpoint,
                source: error,
            };
            return Err(cli::connect_error(home, not_running));
        }
        if error.raw_os_error() != Some(ERROR_PIPE_BUSY) || Instant::now() >= deadline {
            return Err(AskError::Failed(format!("{endpoint}: {error}")));
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    };
    // Before the token goes over it: anyone can make a pipe of this name while no rlxd has it.
    match rlxd_client::windows::is_served_by_this_user(&stream) {
        Ok(true) => Ok(stream),
        Ok(false) => Err(cli::connect_error(home, ConnectError::NotOurs { endpoint })),
        Err(error) => Err(AskError::Failed(format!("{endpoint}: {error}"))),
    }
}

/// Says `hello`, then carries stdin to `stream` and `stream` to stdout until either ends.
async fn carry(stream: impl AsyncRead + AsyncWrite, hello: &str) -> ExitCode {
    let (from_rlxd, mut to_rlxd) = io::split(stream);
    let sending = async {
        to_rlxd.write_all(hello.as_bytes()).await?;
        io::copy(&mut io::stdin(), &mut to_rlxd).await
    };
    let hearing = async {
        let mut from_rlxd = BufReader::new(from_rlxd);
        let mut stdout = io::stdout();
        let mut first = Vec::new();
        from_rlxd.read_until(b'\n', &mut first).await?;
        stdout.write_all(&first).await?;
        stdout.flush().await?;
        let refused = serde_json::from_slice::<Envelope>(&first).is_ok_and(|reply| !reply.is_ok());
        if !refused {
            // Flushes whenever rlxd pauses, so a frame is never kept for the next one.
            io::copy(&mut from_rlxd, &mut stdout).await?;
        }
        Ok::<bool, io::Error>(refused)
    };
    tokio::select! {
        // rlxd first: when both have ended, why it ended is worth more than that we did.
        biased;
        heard = hearing => {
            match heard {
                Ok(true) => {}
                Ok(false) => eprintln!("rlxd pipe: rlxd closed the connection"),
                Err(e) => eprintln!("rlxd pipe: the connection to rlxd ended: {e}"),
            }
            ExitCode::from(out::FAILED)
        }
        sent = sending => match sent {
            Ok(_) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("rlxd pipe: the connection to rlxd ended: {e}");
                ExitCode::from(out::FAILED)
            }
        },
    }
}
