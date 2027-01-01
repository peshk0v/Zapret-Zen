import sys


def main() -> int:
    if "--macos-privileged-action" in sys.argv[1:]:
        from zapret_zen.services.macos_privileged import cli_main

        return cli_main(sys.argv[1:])
    from zapret_zen.app import run

    return run()


if __name__ == "__main__":
    raise SystemExit(main())
