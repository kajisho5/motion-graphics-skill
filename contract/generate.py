#!/usr/bin/env python3
"""Write or check contract/contract.json, this Skill's machine-readable contract as a committed file.

The file holds `motion-graphics contract --json` output encoded as UTF-8, with CRLF normalized to LF.
For a commit or release tag containing the file, read it with `git show <tag>:contract/contract.json`
without installing or running that revision. For an older tag without the file, run
`motion-graphics contract --json` from that release instead.

    python contract/generate.py           # regenerate the file after changing the contract
    python contract/generate.py --check   # exit 1 when the committed file is out of date (CI)

The release workflow regenerates it after the version bump and commits it with the release.
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "contract" / "contract.json"
COMMAND = [sys.executable, "-c", "import sys; from motion_graphics.cli import main; sys.argv = ['motion-graphics', 'contract', '--json']; sys.exit(main())"]


def render() -> bytes:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(ROOT / "src"), env.get("PYTHONPATH")) if p)
    out = subprocess.run(COMMAND, cwd=str(ROOT), env=env, check=True, stdout=subprocess.PIPE).stdout
    out = out.replace(b"\r\n", b"\n")  # print() on Windows writes CRLF; the file is LF everywhere
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the committed file differs")
    args = parser.parse_args(argv)
    want = render()
    if args.check:
        have = TARGET.read_bytes() if TARGET.exists() else b""
        if have != want:
            print(f"{TARGET.relative_to(ROOT).as_posix()} is out of date; run: python contract/generate.py",
                  file=sys.stderr)
            return 1
        print(f"{TARGET.relative_to(ROOT).as_posix()}: up to date")
        return 0
    TARGET.write_bytes(want)
    print(f"wrote {TARGET.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
