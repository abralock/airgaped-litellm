"""The Bedrock model list lives in deploy/base/config.yaml; everything else must follow it."""
import re

import yaml

from conftest import ROOT

BASE = yaml.safe_load((ROOT / "deploy/base/config.yaml").read_text())


def bedrock_models(config):
    return {m["model_name"]: m["litellm_params"]["model"].removeprefix("bedrock/")
            for m in config["model_list"] if m["model_name"].startswith("bedrock/")}


def test_sonnet_is_sonnet_5():
    assert bedrock_models(BASE)["bedrock/claude-sonnet"] == "us.anthropic.claude-sonnet-5"


def test_deepseek_is_v3_2_on_demand():
    """DeepSeek V3.2 has no us. profile in us-east-1: it's called directly."""
    assert bedrock_models(BASE)["bedrock/deepseek"] == "deepseek.v3.2"


def test_deepseek_has_no_fallback():
    fallbacks = {k for f in BASE["router_settings"]["fallbacks"] for k in f}
    assert "bedrock/deepseek" not in fallbacks


def test_iam_policy_covers_every_bedrock_model():
    rollout = (ROOT / "docs/rollout.md").read_text()
    for model_id in bedrock_models(BASE).values():
        if model_id.startswith("us."):  # cross-region profile: the profile plus the model in any region
            base_model = model_id.split(".", 1)[1]  # us.anthropic.x -> anthropic.x
            assert f"inference-profile/{model_id}\"" in rollout, model_id
            assert f"arn:aws:bedrock:*::foundation-model/{base_model}\"" in rollout, base_model
        else:  # on-demand in us-east-1
            assert f"arn:aws:bedrock:us-east-1::foundation-model/{model_id}\"" in rollout, model_id


def test_user_docs_list_every_model():
    users = (ROOT / "docs/users.md").read_text()
    for name in (m["model_name"] for m in BASE["model_list"]):
        assert f"| `{name}` |" in users, name


def test_local_test_uses_the_same_bedrock_models():
    local = yaml.safe_load((ROOT / "local-test/config.yaml").read_text())
    assert bedrock_models(local) == bedrock_models(BASE)
    assert local["litellm_settings"] == BASE["litellm_settings"]


def test_local_test_uses_the_same_general_settings():
    # Includes use_x_forwarded_for: without it the local copy can't simulate different callers.
    local = yaml.safe_load((ROOT / "local-test/config.yaml").read_text())
    assert local["general_settings"] == BASE["general_settings"]


def test_local_test_image_matches_the_dockerfile():
    version = re.search(r"^ARG LITELLM_VERSION=(\S+)", (ROOT / "Dockerfile").read_text(), re.M).group(1)
    compose = yaml.safe_load((ROOT / "local-test/compose.yaml").read_text())
    images = {svc["image"] for name, svc in compose["services"].items() if name != "postgres"}
    assert len(images) == 1
    (image,) = images
    assert re.fullmatch(rf"ghcr\.io/abralock/airgaped-litellm:{re.escape(version)}-r\d+", image), image


def test_local_env_is_not_committed():
    assert "local-test/.env" in (ROOT / ".gitignore").read_text().splitlines()


def test_keys_last_30_days_and_people_have_a_weekly_limit():
    """v1.110.3-r8: each person has one weekly limit ($500 unless their team allows more),
    reset every Monday 00:00 Taiwan time, covering team keys too. Keys have no limit of
    their own; their lifetime is still capped."""
    settings = BASE["litellm_settings"]
    for params in ("default_key_generate_params", "upperbound_key_generate_params"):
        assert settings[params] == {"duration": "30d"}, params
    assert settings["default_internal_user_params"] == {
        "user_role": "internal_user", "max_budget": 500, "budget_duration": "7d",
    }
    assert settings["timezone"] == "Asia/Taipei"
    assert settings["budget_reset_time"] == "00:00"
    assert BASE["general_settings"]["apply_user_budget_to_team_keys"] is True


def test_client_address_comes_from_the_ingress():
    """Behind an ingress the TCP peer is the ingress pod; X-Forwarded-For has the client."""
    assert BASE["general_settings"]["use_x_forwarded_for"] is True


def test_user_docs_state_the_key_limits():
    users = (ROOT / "docs/users.md").read_text()
    assert "at most **30 days**" in users
    assert "**$500 a week**" in users
    assert "Monday 00:00 Taiwan time" in users
    assert "no spending limit" not in users
    assert not re.search(r"\$(20|50)\b", users)  # the r3 key and user budgets


def test_readme_kubernetes_tryout_uses_the_local_test_release():
    """The README's kind walkthrough and local-test/ must try the same release."""
    readme = (ROOT / "README.md").read_text()
    assert "## Try it on Kubernetes on your PC" in readme
    compose = yaml.safe_load((ROOT / "local-test/compose.yaml").read_text())
    tag = compose["services"]["litellm"]["image"].rsplit(":", 1)[1]
    assert f"TAG={tag};" in readme, tag


def test_readme_report_command_passes_every_variable_the_sql_uses():
    """The local report command feeds the CronJob's SQL to psql; a missing -v breaks it."""
    sql = (ROOT / "deploy/base/key-sharing.yaml").read_text().split("<<'SQL'", 1)[1].split("SQL\n", 1)[0]
    used = set(re.findall(r"(?<!:):([a-z_]+)", sql))
    assert used, "no psql variables found"
    readme = (ROOT / "README.md").read_text()
    command = readme.split("docker compose exec -T postgres psql", 1)[1].split("\n", 1)[0]
    for name in used:
        assert f"-v {name}=" in command, name
