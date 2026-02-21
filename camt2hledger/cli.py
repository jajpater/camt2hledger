#!/usr/bin/env python3
"""
camt2hledger CLI — start de web interface voor CAMT.053 categorisatie.

Gebruik:
    camt2hledger /pad/naar/xml-bestanden/
    camt2hledger                          # gebruikt huidige directory
    camt2hledger --port 8080 --debug
"""

from __future__ import annotations

import argparse
import os
import sys


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="camt2hledger",
        description="CAMT.053 XML → hledger journal, met web UI voor categorisatie.",
    )
    parser.add_argument(
        "data_dir",
        nargs="?",
        default=".",
        help="Directory met CAMT XML-bestanden (default: huidige directory)",
    )
    parser.add_argument(
        "--port", type=int, default=5000,
        help="Poort voor de webserver (default: 5000)",
    )
    parser.add_argument(
        "--host", default="127.0.0.1",
        help="Host voor de webserver (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--debug", action="store_true",
        help="Flask debug mode",
    )

    args = parser.parse_args()

    # Config directory: ~/.config/camt2hledger/
    config_dir = os.path.join(
        os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
        "camt2hledger",
    )
    os.makedirs(config_dir, exist_ok=True)

    data_dir = os.path.abspath(args.data_dir)
    if not os.path.isdir(data_dir):
        print(f"Fout: '{data_dir}' is geen directory.", file=sys.stderr)
        sys.exit(1)

    from camt2hledger.app import create_app

    app = create_app(data_dir=data_dir, config_dir=config_dir)
    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
