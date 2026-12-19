"""kind e2e: the litellm-key-sharing report flags a key used from several addresses (stdlib only).

  python3 ci/key_sharing_check.py --base-url URL
Creates two keys and calls a model with each, sending X-Forwarded-For as an ingress would:
  e2e-shared  three different client addresses              -> must be reported
  e2e-single  one client address, behind faked earlier hops  -> must not be reported
And calls with a key that was never issued, from three addresses (refused, but logged)
                                                            -> reported as an unknown key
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
