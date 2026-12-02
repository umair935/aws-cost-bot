"""Run the report locally with your AWS credentials: python -m cost_bot [--send]."""
import json
import sys

from .app import handler


def main() -> None:
    send = "--send" in sys.argv
    result = handler({"dry_run": not send}, None)
    if send:
        print(json.dumps(result, indent=2))
    else:
        print(result["text"])
        print("\n(dry run: nothing was sent; pass --send to deliver it)")


if __name__ == "__main__":
    main()
