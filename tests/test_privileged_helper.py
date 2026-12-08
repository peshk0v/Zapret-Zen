from __future__ import annotations

import importlib.util
import sys
import tempfile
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


@LINUX_ONLY
class ConfigFileTests(unittest.TestCase):
    def _runtime(self, root: Path) -> Path:
        executable = root / "bin" / "nfqws2"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        return executable

    def test_expand_reads_ports_and_qnum_from_the_file(self) -> None:
        helper = load_helper()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            executable = self._runtime(root)
            args = root / "command.args"
            args.write_text(
                "--qnum=231\n--filter-tcp=443,8443\n--filter-udp=443\n"
                "--lua-desync=nz_first2:reset:far=35\n",
                encoding="utf-8",
            )
            expanded = helper._expand_config([str(executable), "@" + str(args)])
            self.assertEqual(expanded[0], str(executable))
            self.assertIn("--qnum=231", expanded)
            self.assertTrue(helper._wants_full_flow(expanded))
            tcp, udp, qnum, bin_dir = helper._parse_engine_args(expanded)
            self.assertEqual(tcp, ["443", "8443"])
            self.assertEqual(udp, ["443"])
            self.assertEqual(qnum, "231")
            self.assertEqual(bin_dir, executable.parent)

    def test_staged_copy_points_at_the_staged_runtime(self) -> None:
        helper = load_helper()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            active = root / "active"
            staged = root / "staged"
            executable = self._runtime(staged)
            args = staged / "command.args"
            args.write_text(
                f"--hostlist={active}/lists/list-general.txt\n"
                f"--lua-init=@{active}/lua/zapret-lib.lua\n",
                encoding="utf-8",
            )
            helper._rewrite_staged_config(
                [str(executable), "@" + str(args)], active, staged
            )
            text = args.read_text(encoding="utf-8")
            self.assertNotIn(str(active), text)
            self.assertIn(f"{staged}/lists/list-general.txt", text)
            self.assertIn(f"{staged}/lua/zapret-lib.lua", text)


if __name__ == "__main__":
    unittest.main()
