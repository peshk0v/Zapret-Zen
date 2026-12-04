//! TCP checks shared by supervisors and probes.

use std::net::{TcpStream, ToSocketAddrs};
use std::time::Duration;

/// True when something accepts a TCP connection on `host:port`.
pub fn is_port_listening(host: &str, port: u16, timeout: Duration) -> bool {
    let Ok(mut addrs) = (host, port).to_socket_addrs() else {
        return false;
    };
    addrs.any(|addr| TcpStream::connect_timeout(&addr, timeout).is_ok())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn closed_port_is_not_listening() {
        // Port 1 on loopback is never bound in practice.
        assert!(!is_port_listening(
            "127.0.0.1",
            1,
            Duration::from_millis(150)
        ));
    }
}
