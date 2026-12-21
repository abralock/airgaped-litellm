"""kind e2e: the litellm-key-sharing report flags shared and hoarded keys (stdlib only).

  python3 ci/key_sharing_check.py --base-url URL
Calls a model with each key, sending X-Forwarded-For as an ingress would:
  shared-key-owner   e2e-shared  three different client addresses              -> shared key
                     e2e-single  one client address, behind faked earlier hops  -> not a shared key
                     (both keys together: four addresses)                      -> shared user
  spread-keys-owner  three keys, one address each                              -> shared user only
And calls with a key that was never issued, from three addresses (refused, but logged)
                                                                               -> unknown key
  deleted-keys-owner e2e-deleted-shared three addresses, e2e-deleted-other one more,
                     both deleted before the report runs                       -> still a shared key
                                                                                  and a shared user
Key counts (no calls):
  many-keys-owner    six keys                                                  -> too many keys
  five-keys-owner    five keys, plus one that has already expired              -> not reported
Master key from LITELLM_MASTER_KEY.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

OWNER = "shared-key-owner@example.com"
CALLS = {
    "e2e-shared": ["198.51.100.1", "198.51.100.2", "203.0.113.50, 198.51.100.3"],
    "e2e-single": ["192.0.2.1, 198.51.100.9", "192.0.2.2, 198.51.100.9", "192.0.2.3, 198.51.100.9"],
}

SPREAD_OWNER = "spread-keys-owner@example.com"
SPREAD_CALLS = {"e2e-spread-1": "198.51.100.31", "e2e-spread-2": "198.51.100.32", "e2e-spread-3": "198.51.100.33"}

DELETED_OWNER = "deleted-keys-owner@example.com"
DELETED_CALLS = {"e2e-deleted-shared": ["198.51.100.41", "198.51.100.42", "198.51.100.43"],
                 "e2e-deleted-other": ["198.51.100.44"]}

MANY_OWNER = "many-keys-owner@example.com"   # 6 keys: more than MAX_KEYS (5)
FIVE_OWNER = "five-keys-owner@example.com"   # 5 usable keys + 1 expired: not more than 5

UNKNOWN_KEY = "sk-e2e-never-issued"
UNKNOWN_KEY_ADDRESSES = ["198.51.100.21", "198.51.100.22", "198.51.100.23"]


def call(base, path, key, body, forwarded_for=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST")
    req.add_header("Authorization", f"Bearer {key}")
    req.add_header("Content-Type", "application/json")
    if forwarded_for:
        req.add_header("X-Forwarded-For", forwarded_for)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace")


def new_user(base, master, email):
    status, user = call(base, "/user/new", master,
                        {"user_email": email, "user_role": "internal_user", "auto_create_key": False})
    assert status == 200, (status, user)
    return user["user_id"]


def new_key(base, master, user_id, alias, duration="1h"):
    status, gen = call(base, "/key/generate", master, {"key_alias": alias, "duration": duration, "user_id": user_id})
    assert status == 200, (status, gen)
    return gen["key"]


def chat(base, key, forwarded_for):
    status, out = call(base, "/v1/chat/completions", key,
                       {"model": "bedrock/claude-haiku", "max_tokens": 8, "disable_fallbacks": True,
                        "messages": [{"role": "user", "content": "ping"}]},
                       forwarded_for)
    assert status == 200, (forwarded_for, status, out)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    master = os.environ["LITELLM_MASTER_KEY"]
    status, user = call(args.base_url, "/user/new", master,
                        {"user_email": OWNER, "user_role": "internal_user", "auto_create_key": False})
    assert status == 200, (status, user)
    for alias, addresses in CALLS.items():
        status, gen = call(args.base_url, "/key/generate", master,
                           {"key_alias": alias, "duration": "1h", "user_id": user["user_id"]})
        assert status == 200, (status, gen)
        for forwarded_for in addresses:
            status, out = call(args.base_url, "/v1/chat/completions", gen["key"],
                               {"model": "bedrock/claude-haiku", "max_tokens": 8, "disable_fallbacks": True,
                                "messages": [{"role": "user", "content": "ping"}]},
                               forwarded_for)
            assert status == 200, (alias, forwarded_for, status, out)
        print(f"{alias}: {len(addresses)} calls")
    for forwarded_for in UNKNOWN_KEY_ADDRESSES:
        status, out = call(args.base_url, "/v1/chat/completions", UNKNOWN_KEY,
                           {"model": "bedrock/claude-haiku", "max_tokens": 8,
                            "messages": [{"role": "user", "content": "ping"}]},
                           forwarded_for)
        assert status in (400, 401, 403), (forwarded_for, status, out)
    print(f"unknown key: {len(UNKNOWN_KEY_ADDRESSES)} refused calls")
    spread = new_user(args.base_url, master, SPREAD_OWNER)
    for alias, forwarded_for in SPREAD_CALLS.items():
        chat(args.base_url, new_key(args.base_url, master, spread, alias), forwarded_for)
    print(f"{SPREAD_OWNER}: {len(SPREAD_CALLS)} keys, one call each")
    deleted = new_user(args.base_url, master, DELETED_OWNER)
    keys = []
    for alias, addresses in DELETED_CALLS.items():
        keys.append(new_key(args.base_url, master, deleted, alias))
        for forwarded_for in addresses:
            chat(args.base_url, keys[-1], forwarded_for)
    status, out = call(args.base_url, "/key/delete", master, {"keys": keys})
    assert status == 200, (status, out)
    print(f"{DELETED_OWNER}: {len(keys)} keys used, then deleted")
    many = new_user(args.base_url, master, MANY_OWNER)
    for n in range(6):
        new_key(args.base_url, master, many, f"e2e-many-{n}")
    five = new_user(args.base_url, master, FIVE_OWNER)
    for n in range(5):
        new_key(args.base_url, master, five, f"e2e-five-{n}")
    new_key(args.base_url, master, five, "e2e-five-expired", duration="1s")
    print(f"{MANY_OWNER}: 6 keys; {FIVE_OWNER}: 5 keys + 1 expired")
    return 0


if __name__ == "__main__":
    sys.exit(main())
