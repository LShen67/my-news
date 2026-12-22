#!/usr/bin/env python3
"""Run a script so that, in private mode, nothing it prints reaches the public job log.

  python scripts/quiet.py scripts/price_watch.py [arguments]

Without the PRIVATE_PASSPHRASE secret it simply runs the script. With it, the output is held back: lines about
problems go to private_log.txt, or the file named in PRIVATE_LOG (private files, see vault.py), and the job log only says whether the script worked.
"""
import datetime
import os
import re
import subprocess
import sys

LOG = os.environ.get("PRIVATE_LOG", "private_log.txt")   # jobs that can run at the same time each need their own
PROBLEM = re.compile(r"fail|couldn't|could not|error|refused|denied|traceback|exception|skipping", re.I)


def keep(text, name):
    """Add the lines about problems to the private log (the last 150 are kept; nothing is written when there are none)."""
    lines = [l.rstrip()[:400] for l in text.splitlines() if PROBLEM.search(l)]
    if not lines:
        return
    try:
        old = open(LOG, encoding="utf-8").read().splitlines()
    except OSError:
        old = []
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M ")
    seen = set(l[17:] for l in old)   # the same problem every hour is written once
    old += [day + name + ": " + l for l in lines if name + ": " + l not in seen]
    with open(LOG, "w", encoding="utf-8") as f:
        f.write("\n".join(old[-150:]) + "\n")


def main():
    cmd = [sys.executable] + sys.argv[1:]
    if not os.environ.get("PRIVATE_PASSPHRASE", "").strip():
        sys.exit(subprocess.call(cmd))
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    name = os.path.basename(sys.argv[1])
    keep(r.stdout if r.returncode == 0 else "\n".join("error: " + l for l in r.stdout.splitlines()[-25:]), name)
    print("%s: %s" % (name, "ok" if r.returncode == 0 else "failed (exit %d); details are in the private log" % r.returncode))
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
