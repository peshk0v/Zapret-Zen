"""``@command.args`` file: quoting, round-trip and launch shape."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.services.engine_args import (  # noqa: E402
    ENGINE_CONFIG_MAX_BYTES,
    WINDOWS_COMMAND_LINE_LIMIT,
    build_launch_command,
    command_line_length,
    compact_runtime_paths,
    config_path,
    expand_config_command,
    format_args_file,
    launch_via_file,
    parse_args_file,
    prepare_engine_launch,
    quote_arg,
    strip_verbatim_prefix,
    validate_args_file,
    write_args_file,
)

ARGS = [
    "--qnum=200",
    "--wf-tcp-out=80,443,2053",
    "--wf-udp-out=443,50000-50100",
    "--hostlist=lists/list-general.txt",
    "--hostlist-domains=a.example,b.example",
    "--lua-init=@C:\\Users\\John Doe\\AppData\\Local\\Zapret Zen\\lua\\blobs.lua",
    "--lua-init=@/home/user/Zapret Zen/lua/zapret-lib.lua",
    "--lua-desync=fake:blob=quic_google:repeats=6",
    "--name=routing:my route",
    "--blob=gz:0x00000000",
    "--percent=%GameFilterTCP%",
    "-weird'quote",
    'double"quote',
    "",
]


class QuotingTests(unittest.TestCase):
    def test_file_round_trips_every_argument(self) -> None:
        text = format_args_file(ARGS)
        self.assertEqual(parse_args_file(text), ARGS)

    def test_one_argument_per_line(self) -> None:
        text = format_args_file(["--a=1", "--b=2"])
        self.assertEqual(text.splitlines(), ["--a=1", "--b=2"])
        self.assertTrue(text.endswith("\n"))

    def test_plain_values_are_not_quoted(self) -> None:
        self.assertEqual(quote_arg("--filter-tcp=443"), "--filter-tcp=443")
        self.assertEqual(quote_arg("a.example,b.example"), "a.example,b.example")

    def test_windows_path_is_quoted_so_backslashes_survive(self) -> None:
        quoted = quote_arg(r"--lua-init=@C:\bin\blobs.lua")
        self.assertTrue(quoted.startswith("'") or quoted.startswith('"'))
        self.assertEqual(parse_args_file(quoted), [r"--lua-init=@C:\bin\blobs.lua"])

    def test_empty_argument_survives(self) -> None:
        self.assertEqual(parse_args_file(format_args_file([""])), [""])


class LaunchShapeTests(unittest.TestCase):
    def test_launch_writes_the_file_and_returns_one_argument(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            argv, args_path = launch_via_file(["/tmp/bin/nfqws2", *ARGS], root)
            self.assertEqual(args_path, root / "command.args")
            self.assertEqual(argv[0], "/tmp/bin/nfqws2")
            self.assertEqual(len(argv), 2)
            self.assertTrue(argv[1].startswith("@"))
            self.assertEqual(Path(argv[1][1:]), args_path.resolve())
            self.assertEqual(parse_args_file(args_path.read_text("utf-8")), ARGS)

    def test_executable_is_not_written_into_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _argv, args_path = launch_via_file(["C:\\bin\\winws2.exe", "--qnum=200"], Path(tmp))
            self.assertEqual(
                parse_args_file(args_path.read_text("utf-8")), ["--qnum=200"]
            )

    def test_build_launch_command_uses_absolute_path(self) -> None:
        command = build_launch_command("nfqws2", Path("relative/command.args"))
        self.assertEqual(command[0], "nfqws2")
        self.assertTrue(Path(command[1][1:]).is_absolute())

    def test_long_command_stays_short_on_the_process_side(self) -> None:
        long_args = [f"--hostlist-domains=host-{index}.example" for index in range(300)]
        with tempfile.TemporaryDirectory() as tmp:
            launch, args_path = launch_via_file(["/tmp/bin/nfqws2", *long_args], Path(tmp))
            self.assertEqual(len(launch), 2)
            self.assertLess(len(" ".join(launch)), 500)
            self.assertGreater(len(" ".join(long_args)), 8000)
            self.assertLessEqual(args_path.stat().st_size, ENGINE_CONFIG_MAX_BYTES)
            self.assertEqual(parse_args_file(args_path.read_text("utf-8")), long_args)

    def test_args_file_over_engine_limit_is_rejected(self) -> None:
        args = [f"--hostlist-domains=host-{index}.example" for index in range(600)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                write_args_file(root / "command.args", args)
            self.assertFalse((root / "command.args").exists())
            self.assertFalse(list(root.glob("*.tmp")))

    def test_validate_args_file_rejects_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                validate_args_file(Path(tmp) / "missing.args")


class LaunchPreparationTests(unittest.TestCase):
    def test_direct_argv_is_used_when_command_fits_windows_limit(self) -> None:
        args = [f"--hostlist-domains=host-{index}.example" for index in range(300)]
        command = ["C:\\bin\\winws2.exe", *args]
        self.assertLessEqual(command_line_length(command[0], args), WINDOWS_COMMAND_LINE_LIMIT)
        with tempfile.TemporaryDirectory() as tmp:
            launch, args_path = prepare_engine_launch(command, Path(tmp))
            self.assertIsNone(args_path)
            self.assertEqual(launch, command)
            self.assertFalse((Path(tmp) / "command.args").exists())

    def test_unlaunchable_command_is_rejected_before_launch(self) -> None:
        args = [f"--hostlist-domains=host-{index}.example" for index in range(3000)]
        command = ["C:\\bin\\winws2.exe", *args]
        self.assertGreater(command_line_length(command[0], args), WINDOWS_COMMAND_LINE_LIMIT)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as context:
                prepare_engine_launch(command, Path(tmp))
            self.assertIn("too long", str(context.exception))
            self.assertFalse((Path(tmp) / "command.args").exists())

    def test_compact_runtime_paths_uses_bin_working_directory(self) -> None:
        root = r"C:\Program Files\Zapret-Zen\merged_runtime\_active_0"
        cwd = root + r"\bin"
        argv = [
            r'--lua-init=@"C:\Program Files\Zapret-Zen\merged_runtime\_active_0\lua\zapret-lib.lua"',
            r'--blob=tls:@"c:\program files\zapret-zen\merged_runtime\_active_0\bin\tls.bin"',
            "--hostlist=C:/Program Files/Zapret-Zen/merged_runtime/_active_0/lists/list.txt",
            "--wf-raw-filter=(ifIdx != 3)",
        ]
        compacted = compact_runtime_paths(argv, Path(root), Path(cwd))
        self.assertEqual(compacted[0], r'--lua-init=@"..\lua\zapret-lib.lua"')
        self.assertEqual(compacted[1], '--blob=tls:@"tls.bin"')
        self.assertEqual(compacted[2], "--hostlist=../lists/list.txt")
        self.assertEqual(compacted[3], "--wf-raw-filter=(ifIdx != 3)")

    def test_verbatim_prefix_is_removed_from_config_paths(self) -> None:
        self.assertEqual(
            strip_verbatim_prefix(r"\\?\C:\Program Files\Zapret-Zen\command.args"),
            r"C:\Program Files\Zapret-Zen\command.args",
        )
        self.assertEqual(
            strip_verbatim_prefix(r"\\?\UNC\server\share\command.args"),
            r"\\server\share\command.args",
        )
        self.assertEqual(
            strip_verbatim_prefix(r"C:\normal\command.args"),
            r"C:\normal\command.args",
        )


class ConfigPathTests(unittest.TestCase):
    def test_config_path_detects_the_at_form(self) -> None:
        self.assertEqual(config_path(["nfqws2", "@a/command.args"]), Path("a/command.args"))
        self.assertIsNone(config_path(["nfqws2", "--qnum=200"]))

    def test_expand_config_command_returns_the_full_argv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args_path = Path(tmp) / "command.args"
            args_path.write_text(format_args_file(["--qnum=231", "--filter-tcp=443"]), "utf-8")
            expanded = expand_config_command(["/tmp/bin/nfqws2", "@" + str(args_path)])
            self.assertEqual(
                expanded, ["/tmp/bin/nfqws2", "--qnum=231", "--filter-tcp=443"]
            )

    def test_expand_falls_back_to_the_short_argv_when_the_file_is_gone(self) -> None:
        command = ["/tmp/bin/nfqws2", "@/nonexistent/command.args"]
        self.assertEqual(expand_config_command(command), command)


if __name__ == "__main__":
    unittest.main()
