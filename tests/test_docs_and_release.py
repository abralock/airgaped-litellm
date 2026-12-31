"""Checks on operator-facing instructions that would otherwise only fail during a real rollout."""
import yaml

from conftest import ROOT

ROLLOUT = (ROOT / "docs/rollout.md").read_text()
RELEASE = (ROOT / ".github/workflows/release.yml").read_text()
RELEASE_STEPS = {s.get("name"): s for s in yaml.safe_load(RELEASE)["jobs"]["publish"]["steps"]}


def test_bedrock_cidr_is_the_destination():
    """NetworkPolicy matches the destination before NAT, so a NAT/source range would block Bedrock."""
    for env in ("test", "prod"):
        text = (ROOT / f"deploy/overlays/{env}/networkpolicies.yaml").read_text()
        assert "leaves through" not in text
        assert "destination" in text and "before any NAT" in text
    assert "leaves through" not in ROLLOUT
    assert "proxy's address" in ROLLOUT and "NO_PROXY" in ROLLOUT


def test_company_ca_keeps_public_roots():
    """SSL_CERT_FILE replaces the bundle; a company-CA-only file breaks Bedrock's public TLS."""
    text = (ROOT / "deploy/overlays/prod/proxy-ca-patch.yaml").read_text()
    assert "/etc/ssl/certs/ca-certificates.crt" in text
    assert "cat " in text


def test_harbor_import_keeps_the_release_digest():
    assert "skopeo copy --all" in ROLLOUT
    assert "RepoDigests" not in ROLLOUT
    notes = RELEASE_STEPS["Deploy bundle"]["run"]
    assert "skopeo copy --all" in notes


def test_postgres_copy_is_linked_to_the_repo():
    run = RELEASE_STEPS["Copy pinned Postgres image"]["run"]
    assert "--annotation" in run and "org.opencontainers.image.source=https://github.com/" in run


def test_release_checks_images_are_public():
    step = RELEASE_STEPS["Check images can be pulled without logging in"]
    assert "docker logout ghcr.io" in step["run"]
    assert "Change visibility" in ROLLOUT or "Change visibility" in (ROOT / "README.md").read_text()


def test_aws_setup_matches_current_bedrock():
    """AWS retired the Model access page; older Anthropic models (Haiku 4.5) need the
    one-time First Time Use form, and the IAM user can be created from the CLI."""
    step1 = ROLLOUT.split("## 1. AWS prerequisites", 1)[1].split("## 2.", 1)[0]
    assert "Model access" not in step1
    assert "First Time Use" in step1 and "Model catalog" in step1
    assert "aws iam create-user --user-name litellm-gateway" in step1
    assert "aws iam create-access-key" in step1
    assert "AmazonBedrockLimitedAccess" in step1
    assert "bedrock-runtime.us-east-1.amazonaws.com/model/us.anthropic.claude-sonnet-5/converse" in step1


def test_operations_explains_the_key_sharing_report():
    ops = (ROOT / "docs/operations.md").read_text()
    section = ops.split("## Shared keys", 1)[1].split("\n## ", 1)[0]
    assert "cronjob/litellm-key-sharing" in section
    assert "possible shared key:" in section
    assert "MIN_ADDRESSES" in section and "DAYS" in section
    assert "(unknown key: master, deleted or invalid)" in section
    assert 'FROM \\"LiteLLM_SpendLogs\\"' in section  # the address check an operator runs once
    assert "possible shared user:" in section and "too many keys:" in section
    assert "MAX_KEYS" in section
    # What to do about a user who creates many keys: stop them creating more, then delete.
    assert '"user_role":"internal_user_viewer"' in section
    assert "/key/delete" in section


def test_operations_has_the_r7_upgrade_note():
    ops = (ROOT / "docs/operations.md").read_text()
    note = ops.split("**Upgrading to `v1.110.3-r7`:**", 1)[1].split("\n\n**", 1)[0]
    assert "possible shared user:" in note and "too many keys:" in note


def test_user_docs_mention_the_key_count_report():
    users = (ROOT / "docs/users.md").read_text()
    assert "more than 5" in users


def test_operations_explains_removing_existing_budgets():
    """r5 drops budgets from the config; users and keys created earlier keep theirs until cleared."""
    ops = (ROOT / "docs/operations.md").read_text()
    note = ops.split("**Upgrading to `v1.110.3-r5`:**", 1)[1].split("\n\n**", 1)[0]
    assert 'UPDATE \\"LiteLLM_UserTable\\" SET max_budget = NULL' in note
    assert 'UPDATE \\"LiteLLM_VerificationToken\\" SET max_budget = NULL' in note


def test_operations_explains_weekly_limits():
    ops = (ROOT / "docs/operations.md").read_text()
    section = ops.split("## Weekly limits", 1)[1].split("\n## ", 1)[0]
    assert "cronjob/litellm-weekly-limits" in section
    assert '"weekly_limit_usd"' in section
    assert "Monday 00:00 Taiwan time" in section
    assert "proxy_admin_viewer" in section  # how a project manager sees everyone's limits
    assert 'FROM \\"LiteLLM_UserTable\\"' in section  # the weekly table
    assert "replaces" in section  # /team/update and /user/update overwrite metadata
    assert "weekly limit: " in section


def test_operations_has_the_r8_upgrade_note():
    ops = (ROOT / "docs/operations.md").read_text()
    note = ops.split("**Upgrading to `v1.110.3-r8`:**", 1)[1].split("\n\n**", 1)[0]
    assert "$500" in note and "since Monday" in note
