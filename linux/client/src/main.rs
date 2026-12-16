//! Fast front end for the brightness keys and `dp-send`.
//!
//! Installed next to the Python tools under two names:
//! * `dp-send 1..100|off|on` sends one absolute command to dp-carrier;
//! * `imac-display [--notify] --queue up|down` sends one relative key step.
//! Every other `imac-display` command is passed on to `imac-display.py`.

use std::env;
use std::ffi::OsString;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::fd::OwnedFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{exit, Command, Stdio};

mod seqpacket;

const SUPERSEDED: i32 = 75;

fn state_dir() -> PathBuf {
    env::var_os("XDG_STATE_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home().join(".local/state"))
        .join("imac27-control")
}

fn home() -> PathBuf {
    PathBuf::from(env::var_os("HOME").unwrap_or_default())
}

fn request(message: &str) -> io::Result<String> {
    let runtime = match env::var_os("IMAC27_RUNTIME") {
        Some(path) => PathBuf::from(path),
        // /proc/self belongs to the calling user, so no getuid() binding is needed.
        None => format!("/run/user/{}/imac27-fast", fs::metadata("/proc/self")?.uid()).into(),
    };
    seqpacket::exchange(&runtime.join("control.sock"), message.as_bytes())
}

fn notify(text: &str) {
    let _ = Command::new("notify-send")
        .args(["-a", "iMac", "-t", "3500", "iMac", text])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
}

fn lock_file(path: &Path) -> io::Result<File> {
    OpenOptions::new().append(true).create(true).mode(0o600).open(path)
}

/// Hand the level to the side-monitor worker of imac-display.py. The lock and
/// state files are the same ones the Python code uses.
fn queue_side(state: &Path, here: &Path, level: u32, show: bool) -> io::Result<()> {
    if !home().join(".config/imac27/side-monitors.json").is_file() {
        return Ok(());
    }
    let request = lock_file(&state.join("side-request.lock"))?;
    request.lock()?;
    let temporary = state.join(format!("side-target.{}.tmp", std::process::id()));
    let mut file = OpenOptions::new()
        .write(true).create(true).truncate(true).mode(0o600).open(&temporary)?;
    writeln!(file, "{{\"desired\": {level}, \"notify\": {show}, \"pending\": true}}")?;
    drop(file);
    fs::rename(&temporary, state.join("side-target.json"))?;

    let worker = lock_file(&state.join("side-worker.lock"))?;
    if worker.try_lock().is_err() {
        return Ok(()); // the running worker picks the new target up
    }
    let log = lock_file(&state.join("side-worker.log"))?;
    // The worker inherits the held lock as its standard input.
    Command::new("python3")
        .arg(here.join("imac-display.py"))
        .args(["--side-worker", "0"])
        .stdin(Stdio::from(OwnedFd::from(worker)))
        .stdout(log.try_clone()?)
        .stderr(log)
        .process_group(0)
        .spawn()?;
    Ok(())
}

fn key(here: &Path, up: bool, show: bool) -> i32 {
    let reply = match request(if up { "key:up" } else { "key:down" }) {
        Ok(reply) => reply,
        Err(error) => format!("error {error}"),
    };
    // "sent PERCENT LEVEL", with " more" when another key step already follows.
    let mut words = reply.split(' ');
    if words.next() == Some("sent") {
        let percent: Option<u32> = words.next().and_then(|v| v.parse().ok());
        let level: Option<u32> = words.next().and_then(|v| v.parse().ok());
        if let (Some(percent), Some(level)) = (percent, level) {
            let last = words.next().is_none();
            println!("{{\"desired_level\": {level}, \"queued\": true}}");
            if show && last {
                notify(&format!("{percent} %"));
            }
            if let Err(error) = queue_side(&state_dir(), here, level, show) {
                eprintln!("imac-display: side monitors: {error}");
            }
            return 0;
        }
    }
    if reply == "superseded" {
        return 0; // a newer key step carries the accumulated level
    }
    let text = reply.strip_prefix("error ").unwrap_or(&reply);
    eprintln!("imac-display: {text}");
    if show {
        notify(text);
    }
    1
}

fn send(args: &[OsString]) -> i32 {
    let code = match args {
        [value] => match value.to_str() {
            Some("off") => Some(101),
            Some("on") => Some(102),
            Some(text) if text.bytes().all(|b| b.is_ascii_digit()) => {
                text.parse().ok().filter(|v| (1..=100).contains(v))
            }
            _ => None,
        },
        _ => None,
    };
    let Some(code) = code else {
        eprintln!("Usage: dp-send 1..100 | off | on");
        return 1;
    };
    match request(&code.to_string()) {
        Ok(reply) if reply.starts_with("sent ") => {
            println!("{reply}");
            0
        }
        Ok(reply) if reply == "superseded" => {
            eprintln!("{reply}");
            SUPERSEDED
        }
        Ok(reply) if reply.is_empty() => {
            eprintln!("dp-send: sender closed the connection");
            1
        }
        Ok(reply) => {
            eprintln!("dp-send: {reply}");
            1
        }
        Err(error) => {
            eprintln!("dp-send: {error}");
            1
        }
    }
}

fn main() {
    let mut args = env::args_os();
    let name = args.next().map(PathBuf::from).unwrap_or_default();
    let args: Vec<OsString> = args.collect();
    // /proc/self/exe is the real file, also when started through a symlink.
    let here = env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_default();
    if name.file_name().is_some_and(|n| n == "dp-send") {
        exit(send(&args));
    }
    let count = |text: &str| args.iter().filter(|a| *a == text).count();
    let (queue, show, up, down) = (count("--queue"), count("--notify"), count("up"), count("down"));
    if queue == 1 && show <= 1 && up + down == 1 && args.len() == queue + show + 1 {
        exit(key(&here, up == 1, show == 1));
    }
    let error = Command::new("python3").arg(here.join("imac-display.py")).args(&args).exec();
    eprintln!("imac-display: {error}");
    exit(1);
}

/// Read a reply of at most one packet.
fn read_packet(socket: &mut File) -> io::Result<String> {
    let mut buffer = [0u8; 2048];
    let n = socket.read(&mut buffer)?;
    Ok(String::from_utf8_lossy(&buffer[..n]).into_owned())
}
