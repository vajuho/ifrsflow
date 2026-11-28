from __future__ import annotations

import argparse


def main() -> None:
    parser = argparse.ArgumentParser(prog="ifrsflow")
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch", help="fetch and store a company's financials")
    fetch.add_argument("query", help="ticker, name or ISIN")
    args = parser.parse_args()

    if args.command == "fetch":
        # TODO (you): resolve -> pick source -> fetch -> normalize -> upsert -> validate
        raise NotImplementedError(f"fetch not implemented yet: {args.query}")


if __name__ == "__main__":
    main()
