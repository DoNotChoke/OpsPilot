"""`python -m generator measure|run|check`: learn from the shop, make days, compare them."""

import argparse
import os
import sys
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta

from botocore.exceptions import BotoCoreError, ClientError

from generator.config import load_config
from generator.days import check, learn, run
from generator.storage import landing


def main() -> int:
    """Parse the command line."""
    config = load_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["measure", "run", "check"])
    parser.add_argument("--size", choices=sorted(config.sizes), default="small")
    parser.add_argument("--first", type=date.fromisoformat, default=config.first_day)
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--minutes", type=int, default=60, help="how long to measure")
    parser.add_argument("--until", type=datetime.fromisoformat, help="end of the measured time")
    parser.add_argument("--out", help="a folder instead of the bucket `landing`")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 3))
    args = parser.parse_args()
    if args.action == "measure":
        learn(args.minutes, args.until or datetime.now(UTC) - timedelta(minutes=1))
        return 0
    last = config.first_day + timedelta(days=config.days)
    days = [args.first + timedelta(days=n) for n in range(args.days)]
    if not days or days[0] < config.first_day or days[-1] >= last:
        print(f"days must lie between {config.first_day} and {last}", file=sys.stderr)
        return 2
    try:
        with nullcontext((args.out,)) if args.out else landing() as place:
            if args.action == "check":
                return check(place, args.size, days, args.workers)
            run(place, args.size, days, args.workers)
    except (OSError, ClientError, BotoCoreError) as err:
        print(f"generator: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
