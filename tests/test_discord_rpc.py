"""Discord Rich Presence: WATCHING activity type, state updates, conflict fallback."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.services.discord_rpc import (
    APP_ID,
    RPC_DETAIL,
    RPC_NAME,
    RPC_STATE,
    DiscordRPCService,
)


class _FakeRPC:
    def __init__(self, *, reject_activity_type: bool = False, fail: bool = False) -> None:
        self.calls: list[dict] = []
        self.reject_activity_type = reject_activity_type
        self.fail = fail
        self.closed = False

    def update(self, **kwargs):
        if self.fail:
            raise RuntimeError("presence conflict")
        if self.reject_activity_type and "activity_type" in kwargs:
            raise TypeError("unexpected keyword activity_type")
        self.calls.append(kwargs)

    def close(self) -> None:
        self.closed = True


class DiscordRPCTests(unittest.TestCase):
    def test_activity_uses_watching_type_and_keeps_detail(self) -> None:
        from pypresence.types import ActivityType

        service = DiscordRPCService()
        rpc = _FakeRPC()
        self.assertTrue(service._set_activity(rpc))
        self.assertEqual(len(rpc.calls), 1)
        call = rpc.calls[0]
        self.assertEqual(call["activity_type"], ActivityType.WATCHING)
        self.assertEqual(RPC_NAME, "Zapret Zen")
        self.assertEqual(RPC_STATE, "Использует для обхода блокировок")
        self.assertEqual(RPC_DETAIL, RPC_NAME)
        self.assertEqual(call["details"], RPC_NAME)
        self.assertEqual(call["state"], RPC_STATE)
        self.assertEqual(call["large_text"], RPC_NAME)

    def test_state_change_is_published_on_next_update(self) -> None:
        service = DiscordRPCService()
        rpc = _FakeRPC()
        service.set_state("Active")
        self.assertEqual(service.state, "Active")
        self.assertTrue(service._set_activity(rpc))
        self.assertEqual(rpc.calls[-1]["state"], "Active")
        self.assertEqual(service.last_presence, (RPC_NAME, "Active"))

    def test_older_pypresence_without_activity_type_still_updates(self) -> None:
        service = DiscordRPCService()
        rpc = _FakeRPC(reject_activity_type=True)
        self.assertTrue(service._set_activity(rpc))
        self.assertEqual(len(rpc.calls), 1)
        self.assertNotIn("activity_type", rpc.calls[0])
        self.assertEqual(rpc.calls[0]["details"], RPC_DETAIL)

    def test_conflict_is_recoverable_and_backoff_is_capped(self) -> None:
        service = DiscordRPCService()
        rpc = _FakeRPC(fail=True)
        self.assertFalse(service._set_activity(rpc))
        for _ in range(10):
            service._consecutive_failures += 1
        self.assertLessEqual(service._backoff_seconds(), 30.0)
        self.assertGreaterEqual(service._backoff_seconds(), 3.0)

    def test_configure_toggles_lifecycle(self) -> None:
        service = DiscordRPCService()
        # Mock the network thread so the lifecycle state itself is tested.
        service._run = lambda stop: None  # type: ignore[method-assign]
        service.configure(enabled=True)
        self.assertTrue(service.is_running)
        service.configure(enabled=False)
        self.assertFalse(service.is_running)
        self.assertEqual(APP_ID, "1539264958054006825")


if __name__ == "__main__":
    unittest.main()
