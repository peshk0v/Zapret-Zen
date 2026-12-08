from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

HELPER = Path(__file__).resolve().parents[1] / "packaging" / "linux" / "zapret-zen-privileged"

# The helper is a Linux program: it talks to nftables and imports `pwd`.
LINUX_ONLY = unittest.skipUnless(
    sys.platform.startswith("linux"), "packaging/linux/zapret-zen-privileged is Linux-only"
)


def load_helper():
    spec = importlib.util.spec_from_loader(
        "zapret_zen_privileged",
        importlib.machinery.SourceFileLoader("zapret_zen_privileged", str(HELPER)),
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@LINUX_ONLY
class FullFlowTests(unittest.TestCase):
    def test_detects_nz_first2_in_argv(self) -> None:
        helper = load_helper()
        self.assertTrue(
            helper._wants_full_flow(["--lua-desync=nz_first2:reset:far=35"])
        )
        self.assertFalse(
            helper._wants_full_flow(["--lua-desync=multisplit:pos=1:seqovl=681"])
        )

    def test_capped_rules_by_default(self) -> None:
        helper = load_helper()
        script = helper._nft_script(["443"], ["443"], "200")
        self.assertIn("ct original packets 1-12", script)
        self.assertIn("ct reply packets 1-12", script)
        self.assertIn("queue num 200 bypass", script)

    def test_full_flow_drops_the_packet_caps_and_keeps_the_queue(self) -> None:
        helper = load_helper()
        script = helper._nft_script(["443"], ["443"], "200", full_flow=True)
        self.assertNotIn("packets 1-12", script)
        self.assertIn("tcp dport {443}", script)
        self.assertIn("queue num 200 bypass", script)


if __name__ == "__main__":
    unittest.main()
