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

    /// The readiness helper the supervisor uses for `tg-ws-proxy-rs`: bind an
    /// ephemeral loopback port, accept in a background thread, and check that a
    /// connection is observed. Host-OS independent, no external network.
    #[test]
    fn loopback_listener_is_detected_by_the_readiness_helper() {
        use std::net::TcpListener;
        use std::sync::Arc;
        use std::sync::atomic::{AtomicBool, Ordering};

        let listener = TcpListener::bind("127.0.0.1:0").expect("bind loopback");
        listener.set_nonblocking(true).expect("nonblocking");
        let port = listener.local_addr().expect("local addr").port();
        let stop = Arc::new(AtomicBool::new(false));
        let thread_stop = stop.clone();
        let thread = std::thread::spawn(move || {
            while !thread_stop.load(Ordering::SeqCst) {
                match listener.accept() {
                    Ok(_) => {}
                    Err(_) => std::thread::sleep(Duration::from_millis(5)),
                }
            }
        });

        let ready = is_port_listening("127.0.0.1", port, Duration::from_millis(300));
        stop.store(true, Ordering::SeqCst);
        let _ = thread.join();

        assert!(ready, "readiness helper must see the listening port");
    }
}
