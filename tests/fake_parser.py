"""Tiny child process used to exercise the JSON subprocess adapter."""

import json
import sys
import time


def main() -> int:
    operation = sys.argv[1]
    if operation == "sleep":
        time.sleep(5)
        return 0
    if operation == "fail":
        print("intentional test failure", file=sys.stderr)
        return 9
    if operation == "invalid":
        print("this is not json")
        return 0
    payload = json.load(sys.stdin)
    print(json.dumps({"echo": payload}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
