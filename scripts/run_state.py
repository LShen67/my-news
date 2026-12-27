"""Which once-a-day / few-times-a-day jobs are still due, so a skipped GitHub run only delays them.

GitHub can delay or drop scheduled runs when it is busy, so instead of tying a job to one exact
schedule, each run asks "has this job been done in its time window today (UK time)?".

  python scripts/run_state.py due <job>    -> prints true/false (and writes it to $GITHUB_OUTPUT as <job>=...)
  python scripts/run_state.py done <job>   -> records that the job ran in the current window
  python scripts/run_state.py fail <job>   -> records a failed try (the job stays due until MAX_TRIES)

Jobs and their windows (UK hours):
  morning  06-23  once a day: phone notification
  watch    06-11 / 12-17 / 18-23  price watch, three times a day
  appliances 06-23  once a day: the washing machine prices
  prices   05-16 / 17-23  portfolio prices, 5am and 5pm
  failnote all day  the phone note that an update failed, once a day
"""
import json
import os
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

MAX_TRIES = 4
STATE = "run_state_%s.json"  # one file per job, so the news and price workflows never edit the same file
WINDOWS = {
    "morning": [(6, 24)],
    "watch": [(6, 12), (12, 18), (18, 24)],
    "appliances": [(6, 24)],
    "prices": [(5, 17), (17, 24)],
    "failnote": [(0, 24)],
}


def now_uk():
    return datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/London"))


def current_slot(job, t):
    for start, end in WINDOWS[job]:
        if start <= t.hour < end:
            return "%s@%02d" % (t.date().isoformat(), start)
    return None  # outside every window (e.g. the night)


def load(job):
    try:
        return json.load(open(STATE % job, encoding="utf-8"))
    except Exception:
        return {}


def main():
    action, job = sys.argv[1], sys.argv[2]
    t = now_uk()
    slot = current_slot(job, t)
    state = load(job)
    if action == "due":
        tries = state.get("tries", {})
        due = bool(slot) and state.get(job) != slot and (tries.get("slot") != slot or tries.get("n", 0) < MAX_TRIES)
        print("true" if due else "false")
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a") as f:
                f.write("%s=%s\n" % (job, "true" if due else "false"))
    elif action == "done":
        if slot:
            state[job] = slot
            with open(STATE % job, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=1, sort_keys=True)
        print(job, "done for", slot)
    elif action == "fail":
        if slot:
            tries = state.get("tries", {})
            n = tries.get("n", 0) + 1 if tries.get("slot") == slot else 1
            state["tries"] = {"slot": slot, "n": n}
            with open(STATE % job, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=1, sort_keys=True)
            print(job, "failed try", n, "of", MAX_TRIES, "for", slot)


if __name__ == "__main__":
    main()
