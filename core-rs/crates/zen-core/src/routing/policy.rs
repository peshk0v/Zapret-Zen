//! Anti-flap policy state for routing checks and auto-select proposals.
//!
//! The tracker is deterministic and time-injectable so tests can exercise the
//! stability window, cooldown and settle timer without sleeping. It is stored
//! separately from history in `data/routing_stability.json`; a missing file
//! yields a clean default state.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::error::{CoreError, Result};
use crate::routing::model::AntiFlapPolicy;
use crate::settings::write_atomic;

pub const ROUTING_STABILITY_SCHEMA_VERSION: u32 = 1;
pub const ROUTING_STABILITY_FILENAME: &str = "routing_stability.json";

/// Metrics used to compare a proposal with the currently effective routes.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ProposalMetrics {
    pub covered_count: usize,
    pub total_count: usize,
    pub average_latency_ms: Option<f64>,
}

impl ProposalMetrics {
    pub fn coverage_fraction(&self) -> f64 {
        if self.total_count == 0 {
            0.0
        } else {
            self.covered_count as f64 / self.total_count as f64
        }
    }
}

/// Outcome of evaluating a candidate proposal against the anti-flap policy.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct StabilityDecision {
    pub ready: bool,
    pub degraded: bool,
    pub significant: bool,
    pub observations: u32,
    pub required_observations: u32,
    pub coverage_improvement: f64,
    pub latency_improvement_ms: Option<f64>,
    pub reasons: Vec<String>,
}

impl Default for StabilityDecision {
    fn default() -> Self {
        Self {
            ready: false,
            degraded: false,
            significant: false,
            observations: 0,
            required_observations: 0,
            coverage_improvement: 0.0,
            latency_improvement_ms: None,
            reasons: Vec::new(),
        }
    }
}

/// Persistent anti-flap observations, degrade state and timers.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct StabilityState {
    pub schema_version: u32,
    pub consecutive_failures: u32,
    pub consecutive_successes: u32,
    pub degraded: bool,
    /// Set when degradation is first detected; the scheduler consumes it to
    /// start a single proposal without changing configuration.
    pub pending_degraded_proposal: bool,
    /// Post-apply verification lifecycle: every applied configuration is
    /// checked functionally; repeated failures request automatic rollback.
    #[serde(default)]
    pub post_apply_verification: bool,
    #[serde(default)]
    pub post_apply_failures: u32,
    #[serde(default)]
    pub pending_rollback: bool,
    pub candidate_signature: Option<String>,
    pub candidate_observations: u32,
    pub last_ready_proposal_at_unix_ms: Option<u64>,
    pub last_applied_at_unix_ms: Option<u64>,
    pub last_check_at_unix_ms: Option<u64>,
}

impl Default for StabilityState {
    fn default() -> Self {
        Self {
            schema_version: ROUTING_STABILITY_SCHEMA_VERSION,
            consecutive_failures: 0,
            consecutive_successes: 0,
            degraded: false,
            pending_degraded_proposal: false,
            post_apply_verification: false,
            post_apply_failures: 0,
            pending_rollback: false,
            candidate_signature: None,
            candidate_observations: 0,
            last_ready_proposal_at_unix_ms: None,
            last_applied_at_unix_ms: None,
            last_check_at_unix_ms: None,
        }
    }
}

impl StabilityState {
    pub fn path_in(data_dir: &Path) -> PathBuf {
        data_dir.join(ROUTING_STABILITY_FILENAME)
    }

    /// Load state; a missing file yields a default state.
    pub fn load(path: impl AsRef<Path>) -> Result<Self> {
        let path = path.as_ref();
        if !path.exists() {
            return Ok(Self::default());
        }
        let text = std::fs::read_to_string(path).map_err(|error| CoreError::io(path, error))?;
        let mut state: Self = serde_json::from_str(text.trim_start_matches('\u{feff}'))
            .map_err(|error| CoreError::json(path, error))?;
        if state.schema_version == 0 {
            state.schema_version = ROUTING_STABILITY_SCHEMA_VERSION;
        }
        Ok(state)
    }

    /// Atomically persist the state.
    pub fn save(&self, path: impl AsRef<Path>) -> Result<()> {
        let text = serde_json::to_string_pretty(self)
            .map_err(|error| CoreError::Other(error.to_string()))?;
        let mut bytes = text.into_bytes();
        bytes.push(b'\n');
        write_atomic(path.as_ref(), &bytes)
    }

    /// Record a connectivity check verdict. Returns `true` when this check
    /// transitioned the state into degradation.
    pub fn record_check(&mut self, policy: &AntiFlapPolicy, ok: bool, now_unix_ms: u64) -> bool {
        self.last_check_at_unix_ms = Some(now_unix_ms);
        if ok {
            self.consecutive_failures = 0;
            self.consecutive_successes = self.consecutive_successes.saturating_add(1);
            self.degraded = false;
            self.pending_degraded_proposal = false;
            if self.post_apply_verification {
                self.post_apply_verification = false;
                self.post_apply_failures = 0;
            }
            return false;
        }
        self.consecutive_successes = 0;
        self.consecutive_failures = self.consecutive_failures.saturating_add(1);
        let threshold = policy.failure_threshold.max(1);
        if self.post_apply_verification {
            self.post_apply_failures = self.post_apply_failures.saturating_add(1);
            if self.post_apply_failures >= threshold {
                self.post_apply_verification = false;
                self.pending_rollback = true;
            }
        }
        let newly_degraded = !self.degraded && self.consecutive_failures >= threshold;
        if newly_degraded {
            self.degraded = true;
            self.pending_degraded_proposal = true;
        }
        newly_degraded
    }

    pub fn take_pending_rollback(&mut self) -> bool {
        let pending = self.pending_rollback;
        self.pending_rollback = false;
        pending
    }

    /// Compare a candidate configuration with the currently effective one.
    ///
    /// A switch is only marked `ready` when it is materially better (coverage
    /// or latency margin), outside the cooldown/settle windows, and either has
    /// been observed for `required_stable_observations` runs or the current
    /// configuration is degraded. Degradation speeds up the proposal but never
    /// applies it: the caller still needs an explicit confirmation.
    pub fn evaluate(
        &mut self,
        policy: &AntiFlapPolicy,
        signature: &str,
        proposed: &ProposalMetrics,
        current: &ProposalMetrics,
        now_unix_ms: u64,
    ) -> StabilityDecision {
        let required_observations = policy.required_stable_observations.max(1);
        if self.candidate_signature.as_deref() != Some(signature) {
            self.candidate_signature = Some(signature.to_string());
            self.candidate_observations = 0;
        }

        let coverage_improvement = proposed.coverage_fraction() - current.coverage_fraction();
        let latency_improvement_ms = match (current.average_latency_ms, proposed.average_latency_ms)
        {
            (Some(current_latency), Some(proposed_latency)) => {
                Some(current_latency - proposed_latency)
            }
            _ => None,
        };
        let coverage_significant =
            coverage_improvement > 0.0 && coverage_improvement >= policy.coverage_margin;
        let latency_significant = latency_improvement_ms
            .is_some_and(|delta| delta > 0.0 && delta >= policy.latency_margin_ms);
        let significant = coverage_significant || latency_significant;

        let mut decision = StabilityDecision {
            degraded: self.degraded,
            significant,
            required_observations,
            coverage_improvement,
            latency_improvement_ms,
            ..StabilityDecision::default()
        };
        if !significant {
            self.candidate_observations = 0;
            decision.observations = 0;
            decision.reasons.push("no_significant_improvement".into());
            return decision;
        }

        self.candidate_observations = self.candidate_observations.saturating_add(1);
        decision.observations = self.candidate_observations;

        let cooldown_ms = policy.min_switch_interval_secs.saturating_mul(1000);
        if cooldown_ms > 0
            && self
                .last_ready_proposal_at_unix_ms
                .is_some_and(|last| now_unix_ms.saturating_sub(last) < cooldown_ms)
        {
            decision.reasons.push("cooldown".into());
            return decision;
        }
        let settle_ms = policy.settle_window_secs.saturating_mul(1000);
        if settle_ms > 0
            && self
                .last_applied_at_unix_ms
                .is_some_and(|last| now_unix_ms.saturating_sub(last) < settle_ms)
        {
            decision.reasons.push("settle_window".into());
            return decision;
        }

        if self.degraded {
            decision.ready = true;
            decision
                .reasons
                .push("degradation_accelerated_proposal".into());
        } else if self.candidate_observations >= required_observations {
            decision.ready = true;
            decision.reasons.push("stable_observations_met".into());
        } else {
            decision.reasons.push(format!(
                "awaiting_stable_observations ({}/{})",
                self.candidate_observations, required_observations
            ));
            return decision;
        }
        if decision.ready {
            self.last_ready_proposal_at_unix_ms = Some(now_unix_ms);
        }
        decision
    }

    /// Mark a configuration as applied: reset candidate observations and the
    /// settle window starts now.
    pub fn record_applied(&mut self, now_unix_ms: u64) {
        self.last_applied_at_unix_ms = Some(now_unix_ms);
        self.candidate_signature = None;
        self.candidate_observations = 0;
        self.consecutive_failures = 0;
        self.degraded = false;
        self.pending_degraded_proposal = false;
        self.post_apply_verification = true;
        self.post_apply_failures = 0;
        self.pending_rollback = false;
    }

    /// Consume the pending degraded flag; returns `true` when a proposal was
    /// requested.
    pub fn take_pending_degraded_proposal(&mut self) -> bool {
        let pending = self.pending_degraded_proposal;
        self.pending_degraded_proposal = false;
        pending
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy() -> AntiFlapPolicy {
        AntiFlapPolicy::default()
    }

    fn metrics(covered: usize, total: usize, latency: Option<f64>) -> ProposalMetrics {
        ProposalMetrics {
            covered_count: covered,
            total_count: total,
            average_latency_ms: latency,
        }
    }

    #[test]
    fn failed_post_apply_verification_requests_rollback() {
        let mut state = StabilityState::default();
        let policy = policy();
        state.record_applied(1);
        assert!(state.post_apply_verification);
        assert!(!state.record_check(&policy, false, 2));
        assert!(!state.record_check(&policy, false, 3));
        assert!(state.record_check(&policy, false, 4));
        assert!(state.pending_rollback);
        assert!(state.take_pending_rollback());
        assert!(!state.take_pending_rollback());

        let mut ok_state = StabilityState::default();
        ok_state.record_applied(1);
        assert!(!ok_state.record_check(&policy, true, 2));
        assert!(!ok_state.post_apply_verification);
        assert!(!ok_state.pending_rollback);
    }

    #[test]
    fn failures_mark_degraded_after_threshold_and_success_clears_it() {
        let mut state = StabilityState::default();
        let policy = policy();
        assert!(!state.record_check(&policy, false, 1));
        assert!(!state.record_check(&policy, false, 2));
        assert!(state.record_check(&policy, false, 3));
        assert!(state.degraded);
        assert!(state.pending_degraded_proposal);
        assert_eq!(state.consecutive_failures, 3);
        assert!(!state.record_check(&policy, true, 4));
        assert!(!state.degraded);
        assert!(!state.pending_degraded_proposal);
        assert_eq!(state.consecutive_failures, 0);
        assert_eq!(state.consecutive_successes, 1);
    }

    #[test]
    fn proposal_requires_stable_observations_and_rejects_noise() {
        let mut state = StabilityState::default();
        let policy = policy();
        let better = metrics(10, 10, Some(100.0));
        let current = metrics(8, 10, Some(100.0));
        let first = state.evaluate(&policy, "sig", &better, &current, 10_000);
        assert!(!first.ready);
        assert_eq!(first.observations, 1);
        assert!(first.reasons[0].starts_with("awaiting_stable_observations"));
        let second = state.evaluate(&policy, "sig", &better, &current, 20_000);
        assert!(second.ready);
        assert_eq!(second.observations, 2);

        // A tiny improvement below the 5% coverage margin is ignored.
        let mut fresh = StabilityState::default();
        let noise = fresh.evaluate(
            &policy,
            "noise",
            &metrics(801, 1000, Some(100.0)),
            &metrics(800, 1000, Some(100.0)),
            10_000,
        );
        assert!(!noise.significant);
        assert!(!noise.ready);
        assert_eq!(noise.reasons, vec!["no_significant_improvement"]);
    }

    #[test]
    fn latency_margin_can_trigger_a_proposal() {
        let mut state = StabilityState::default();
        let decision = state.evaluate(
            &policy(),
            "latency",
            &metrics(10, 10, Some(40.0)),
            &metrics(10, 10, Some(100.0)),
            10_000,
        );
        assert!(decision.significant);
        assert_eq!(decision.latency_improvement_ms, Some(60.0));
        assert!(!decision.ready);
    }

    #[test]
    fn degradation_accelerates_a_proposal_but_keeps_confirmation() {
        let mut state = StabilityState::default();
        let policy = policy();
        state.record_check(&policy, false, 1);
        state.record_check(&policy, false, 2);
        state.record_check(&policy, false, 3);
        let decision = state.evaluate(
            &policy,
            "degraded",
            &metrics(10, 10, Some(100.0)),
            &metrics(7, 10, Some(100.0)),
            10_000,
        );
        assert!(decision.degraded);
        assert!(decision.ready);
        assert!(
            decision
                .reasons
                .iter()
                .any(|reason| reason == "degradation_accelerated_proposal")
        );
        assert_eq!(decision.observations, 1);
    }

    #[test]
    fn cooldown_and_settle_window_block_new_ready_proposals() {
        let mut state = StabilityState::default();
        let policy = policy();
        let better = metrics(10, 10, Some(100.0));
        let current = metrics(8, 10, Some(100.0));
        state.evaluate(&policy, "sig", &better, &current, 1_000);
        assert!(
            state
                .evaluate(&policy, "sig", &better, &current, 2_000)
                .ready
        );
        let blocked = state.evaluate(&policy, "sig", &better, &current, 3_000);
        assert!(!blocked.ready);
        assert!(blocked.reasons.iter().any(|reason| reason == "cooldown"));

        let mut applied = StabilityState::default();
        applied.record_applied(100_000);
        applied.evaluate(&policy, "sig", &better, &current, 101_000);
        let settling = applied.evaluate(&policy, "sig", &better, &current, 102_000);
        assert!(!settling.ready);
        assert!(
            settling
                .reasons
                .iter()
                .any(|reason| reason == "settle_window")
        );
        let after = applied.evaluate(&policy, "sig", &better, &current, 100_000 + 300_000);
        assert!(after.ready);
    }

    #[test]
    fn state_round_trips_atomically() {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let root = std::env::temp_dir().join(format!(
            "zen-routing-stability-{}-{stamp}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let path = StabilityState::path_in(&root);
        let mut state = StabilityState::default();
        state.record_check(&policy(), false, 10);
        state.save(&path).unwrap();
        let loaded = StabilityState::load(&path).unwrap();
        assert_eq!(loaded.consecutive_failures, 1);
        assert!(
            StabilityState::load(root.join("missing.json"))
                .unwrap()
                .last_check_at_unix_ms
                .is_none()
        );
    }
}
