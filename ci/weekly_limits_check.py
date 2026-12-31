"""kind e2e: the litellm-weekly-limits job gives everyone one weekly limit (stdlib only).

  python3 ci/weekly_limits_check.py make   --base-url URL --state FILE
  (ci/kind-e2e.sh then clears limit-old's limit, as for a user created before r8, and runs the job)
  python3 ci/weekly_limits_check.py verify --base-url URL --state FILE

  limit-default  no team                                     -> $500 (the default)
  limit-team     in a team with weekly_limit_usd 1000        -> $1000
  limit-person   in that team, own weekly_limit_usd 0.00001  -> $0.00001: blocked after one
                 call, on their team key and their personal key alike
  limit-old      no limit at all (a user from before r8)     -> $500
Each limit resets next Monday 00:00 Taiwan time. Master key from LITELLM_MASTER_KEY.
"""
import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zoneinfo

TEAM = "e2e-big-team"
USERS = {  # user_id: (weekly limit the job must set, in teams)
    "limit-default": (500, False),
    "limit-team": (1000, True),
    "limit-person": (0.00001, True),
    "limit-old": (500, False),
}
MODEL = "bedrock/claude-haiku"


def request(base, path, key, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="GET" if body is None else "POST")
    req.add_header("Authorization", f"Bearer {key}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace")


def must(status, body, what):
    if status != 200:
        sys.exit(f"FAIL {what}: {status} {str(body)[:300]}")
    return body


def chat(base, key):
    return request(base, "/v1/chat/completions", key,
                   {"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5})


def make(base, master, state):
    must(*request(base, "/team/new", master,
                  {"team_id": TEAM, "team_alias": "E2E Big Team", "metadata": {"weekly_limit_usd": 1000}}),
         "create team")
    keys = {}
    for user_id, (_, in_team) in USERS.items():
        must(*request(base, "/user/new", master, {"user_id": user_id, "user_email": f"{user_id}@example.com"}),
             f"create {user_id}")
        if in_team:
            must(*request(base, "/team/member_add", master,
                          {"team_id": TEAM, "member": {"role": "user", "user_id": user_id}}),
                 f"add {user_id} to the team")
    must(*request(base, "/user/update", master, {"user_id": "limit-person", "metadata": {"weekly_limit_usd": 0.00001}}),
         "set limit-person's own limit")
    for alias, team in (("e2e-limit-team-key", TEAM), ("e2e-limit-personal-key", None)):
        body = {"user_id": "limit-person", "key_alias": alias, "duration": "1h"}
        if team:
            body["team_id"] = team
        keys[alias] = must(*request(base, "/key/generate", master, body), f"create {alias}")["key"]
    with open(state, "w") as f:
        json.dump(keys, f)
    print("made users, team and keys")


def next_monday_taipei_utc(now):
    tz = zoneinfo.ZoneInfo("Asia/Taipei")
    local = now.astimezone(tz)
    monday = (local - datetime.timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return (monday + datetime.timedelta(days=7)).astimezone(datetime.timezone.utc)


def verify(base, master, state):
    with open(state) as f:
        keys = json.load(f)
    want_reset = next_monday_taipei_utc(datetime.datetime.now(datetime.timezone.utc))
    for user_id, (limit, _) in USERS.items():
        info = must(*request(base, "/user/info?" + urllib.parse.urlencode({"user_id": user_id}), master),
                    f"read {user_id}")["user_info"]
        if info.get("max_budget") is None or abs(info["max_budget"] - limit) > 1e-9:
            sys.exit(f"FAIL {user_id}: weekly limit {info.get('max_budget')}, expected {limit}")
        if info.get("budget_duration") != "7d":
            sys.exit(f"FAIL {user_id}: budget_duration {info.get('budget_duration')}, expected 7d")
        reset = datetime.datetime.fromisoformat(str(info.get("budget_reset_at")).replace("Z", "+00:00"))
        if reset.tzinfo is None:
            reset = reset.replace(tzinfo=datetime.timezone.utc)
        if reset != want_reset:
            sys.exit(f"FAIL {user_id}: resets at {reset.isoformat()}, expected {want_reset.isoformat()} "
                     "(next Monday 00:00 Taiwan time)")
        print(f"PASS {user_id}: ${limit} a week, resets {want_reset.isoformat()}")

    # limit-person's $0.00001 is used up by one call. The gateway caches users for up to a
    # minute and two replicas count spend separately, so allow time for the block to show.
    status, body = chat(base, keys["e2e-limit-team-key"])
    if status != 200:
        sys.exit(f"FAIL first call on limit-person's team key: {status} {str(body)[:300]}")
    for name in ("e2e-limit-team-key", "e2e-limit-personal-key"):
        deadline = time.time() + 180
        while True:
            status, body = chat(base, keys[name])
            if status != 200 and "over budget" in str(body):
                print(f"PASS {name} refused once limit-person's weekly limit was used: {status}")
                break
            if time.time() > deadline:
                sys.exit(f"FAIL {name} still not refused after the weekly limit was used: {status} {str(body)[:300]}")
            time.sleep(5)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["make", "verify"])
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--state", required=True)
    args = parser.parse_args()
    master = os.environ["LITELLM_MASTER_KEY"]
    (make if args.mode == "make" else verify)(args.base_url.rstrip("/"), master, args.state)


if __name__ == "__main__":
    main()
