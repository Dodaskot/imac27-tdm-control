//! Minimal AF_UNIX SOCK_SEQPACKET client; the standard library has only stream and datagram.
use std::ffi::{c_int, c_void};
use std::fs::File;
use std::io::{self, Write};
use std::os::fd::FromRawFd;
use std::os::unix::ffi::OsStrExt;
use std::path::Path;

const AF_UNIX: c_int = 1;
const SOCK_SEQPACKET: c_int = 5;
const SOCK_CLOEXEC: c_int = 0o2000000;
const SOL_SOCKET: c_int = 1;
const SO_RCVTIMEO: c_int = 20;
const SO_SNDTIMEO: c_int = 21;

#[repr(C)]
struct SockaddrUn {
    family: u16,
    path: [u8; 108],
}

#[repr(C)]
struct Timeval {
    seconds: std::ffi::c_long,
    microseconds: std::ffi::c_long,
}

extern "C" {
    fn socket(domain: c_int, kind: c_int, protocol: c_int) -> c_int;
    fn connect(fd: c_int, address: *const SockaddrUn, length: u32) -> c_int;
    fn setsockopt(fd: c_int, level: c_int, name: c_int, value: *const c_void, length: u32) -> c_int;
}

pub fn exchange(path: &Path, message: &[u8]) -> io::Result<String> {
    let bytes = path.as_os_str().as_bytes();
    let mut address = SockaddrUn { family: AF_UNIX as u16, path: [0; 108] };
    if bytes.len() >= address.path.len() {
        return Err(io::Error::from(io::ErrorKind::InvalidInput));
    }
    address.path[..bytes.len()].copy_from_slice(bytes);
    // SAFETY: plain libc calls; every pointer refers to a live, correctly sized value.
    let mut socket = unsafe {
        let fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        let file = File::from_raw_fd(fd);
        let limit = Timeval { seconds: 2, microseconds: 500_000 };
        for option in [SO_RCVTIMEO, SO_SNDTIMEO] {
            if setsockopt(fd, SOL_SOCKET, option, (&raw const limit).cast(), size_of::<Timeval>() as u32) < 0 {
                return Err(io::Error::last_os_error());
            }
        }
        if connect(fd, &address, size_of::<SockaddrUn>() as u32) < 0 {
            return Err(io::Error::last_os_error());
        }
        file
    };
    socket.write_all(message)?;
    super::read_packet(&mut socket)
}
