//! Windows-only integration test for the Job Object-backed process control.
//!
//! Starting a long-lived child and terminating it must leave no process behind.
//! The real `winws2` scenario needs administrator rights and is described in the
//! migration report; this test uses `ping` so it can run in any CI job.

#![cfg(windows)]

use std::path::PathBuf;
use std::process::Command;
use std::time::{Duration, Instant};

use zen_platform::windows::WindowsSystem;
use zen_platform::{ProcessControl, SpawnSpec};

fn pid_present(pid: u32) -> bool {
    let filter = format!("PID eq {pid}");
    let Ok(output) = Command::new("tasklist")
        .args(["/NH", "/FI", &filter])
        .output()
    else {
        return false;
    };
    String::from_utf8_lossy(&output.stdout).contains(&pid.to_string())
}

#[test]
fn job_object_keeps_and_kills_the_child_tree() {
    let system = WindowsSystem::new();
    let spec = SpawnSpec {
        program: PathBuf::from("cmd.exe"),
        args: vec![
            "/c".into(),
            "ping".into(),
            "-n".into(),
            "30".into(),
            "127.0.0.1".into(),
        ],
        cwd: None,
        env: Vec::new(),
        stdout_log: None,
        new_process_group: false,
    };

    let child = system.spawn(&spec).expect("spawn ping");
    assert!(system.is_alive(&child), "child should be running");
    assert!(pid_present(child.pid), "child pid should be visible");

    system
        .terminate(&child, Duration::from_secs(2))
        .expect("terminate");
    assert!(!system.is_alive(&child), "child should be gone");
    let deadline = Instant::now() + Duration::from_secs(3);
    while pid_present(child.pid) && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(100));
    }
    assert!(!pid_present(child.pid), "pid {} still present", child.pid);
}
