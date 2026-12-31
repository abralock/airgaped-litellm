import yaml

from conftest import ROOT, containers, find


def env_of(container):
    return {e["name"]: e for e in container.get("env", [])}


def test_litellm_deployment(base):
    dep = find(base, "Deployment", "litellm")
    assert dep["spec"]["replicas"] == 2
    pod = dep["spec"]["template"]["spec"]
    (c,) = pod["containers"]
    assert env_of(c)["DISABLE_SCHEMA_UPDATE"]["value"] == "true"
    assert {"secretRef": {"name": "litellm-secrets"}} in c["envFrom"]
    assert c["livenessProbe"]["httpGet"] == {"path": "/health/liveliness", "port": 4000}
    assert c["readinessProbe"]["httpGet"] == {"path": "/health/readiness", "port": 4000}
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    assert c["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert c["resources"]["requests"] and c["resources"]["limits"]
    assert c["args"][:2] == ["--config", "/app/config.yaml"]
    mount = next(m for m in c["volumeMounts"] if m["mountPath"] == "/app/config.yaml")
    vol = next(v for v in pod["volumes"] if v["name"] == mount["name"])
    assert vol["configMap"]["name"].startswith("litellm-config")
    assert pod["serviceAccountName"] == "litellm"


def test_config_map_holds_gateway_config(base):
    cm = next(o for o in base if o["kind"] == "ConfigMap" and o["metadata"]["name"].startswith("litellm-config"))
    assert "bedrock/claude-sonnet" in cm["data"]["config.yaml"]


def test_migrate_job(base_migrate):
    # The database step also creates Postgres, so a first install needs no special order.
    kinds = sorted(o["kind"] for o in base_migrate)
    assert kinds == ["Job", "NetworkPolicy", "Service", "StatefulSet"]
    job = find(base_migrate, "Job", "litellm-migrate")
    pod = job["spec"]["template"]["spec"]
    (wait,) = pod["initContainers"]
    assert wait["image"].startswith("ghcr.io/abralock/airgaped-litellm:")
    assert "litellm-postgres" in " ".join(wait["command"] + wait.get("args", []))
    (c,) = pod["containers"]
    assert c["args"] == ["--skip_server_startup"]
    assert "DISABLE_SCHEMA_UPDATE" not in env_of(c)
    assert {"secretRef": {"name": "litellm-secrets"}} in c["envFrom"]
    assert job["spec"]["backoffLimit"] == 2
    assert job["spec"]["ttlSecondsAfterFinished"] == 86400
    assert job["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/name"] == "litellm-migrate"


def test_postgres(base):
    sts = find(base, "StatefulSet", "litellm-postgres")
    assert sts["spec"]["replicas"] == 1
    (c,) = containers(sts)
    env = env_of(c)
    assert env["POSTGRES_PASSWORD"]["valueFrom"]["secretKeyRef"] == {"name": "litellm-postgres", "key": "POSTGRES_PASSWORD"}
    assert env["POSTGRES_USER"]["value"] == "litellm"
    assert env["POSTGRES_DB"]["value"] == "litellm"
    assert sts["spec"]["volumeClaimTemplates"]
    find(base, "Service", "litellm-postgres")


def test_backup_cronjob(base):
    cj = find(base, "CronJob", "litellm-backup")
    assert cj["spec"]["schedule"] == "0 2 * * *"
    assert cj["spec"]["concurrencyPolicy"] == "Forbid"
    (c,) = containers(cj)
    script = " ".join(c["command"] + c.get("args", []))
    assert "pg_dump -Fc" in script
    assert "-mtime +6 -delete" in script
    pod = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert any(v.get("persistentVolumeClaim", {}).get("claimName") == "litellm-backups" for v in pod["volumes"])
    find(base, "PersistentVolumeClaim", "litellm-backups")


def test_no_secrets_committed(base, base_migrate):
    assert not [o for o in base + base_migrate if o["kind"] == "Secret"]


def test_images(base, base_migrate):
    workloads = [o for o in base + base_migrate if o["kind"] in ("Deployment", "StatefulSet", "CronJob", "Job")]
    images = [c["image"] for o in workloads for c in containers(o)]
    assert images
    for image in images:
        assert image.startswith("ghcr.io/abralock/airgaped-litellm"), image
        assert image.endswith(":unreleased"), image


def test_netpols(base):
    pg = find(base, "NetworkPolicy", "litellm-postgres-ingress")
    assert pg["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "litellm-postgres"
    allowed = {f["podSelector"]["matchLabels"]["app.kubernetes.io/name"] for f in pg["spec"]["ingress"][0]["from"]}
    assert allowed == {
        "litellm", "litellm-backup", "litellm-migrate", "litellm-key-expiry", "litellm-key-sharing", "litellm-weekly-limits",
    }
    assert pg["spec"]["ingress"][0]["ports"] == [{"port": 5432, "protocol": "TCP"}]

    eg = find(base, "NetworkPolicy", "litellm-egress-internal")
    assert eg["spec"]["policyTypes"] == ["Egress"]
    assert eg["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "litellm"
    ports = sorted((p["protocol"], p["port"]) for rule in eg["spec"]["egress"] for p in rule["ports"])
    assert ports == [("TCP", 53), ("TCP", 5432), ("UDP", 53)]


def test_service_and_ingress(base):
    svc = find(base, "Service", "litellm")
    assert svc["spec"]["ports"][0]["port"] == 4000
    ing = find(base, "Ingress", "litellm")
    assert ing["spec"]["rules"][0]["host"] == "REPLACE_ME_HOSTNAME"
    backend = ing["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]
    assert backend == {"name": "litellm", "port": {"number": 4000}}


def test_key_expiry_cronjob(base):
    """LiteLLM leaves some keys without expiry (/user/new keys, /key/update duration=null),
    and keys from before the 30-day limit keep 90 days. A job caps every key at 30 days."""
    cj = find(base, "CronJob", "litellm-key-expiry")
    assert cj["spec"]["schedule"] == "*/10 * * * *"
    assert cj["spec"]["concurrencyPolicy"] == "Forbid"
    (c,) = containers(cj)
    script = " ".join(c["command"] + c.get("args", []))
    assert 'UPDATE "LiteLLM_VerificationToken"' in script
    assert "SET expires = now() + interval '30 days'" in script
    assert "WHERE expires IS NULL OR expires > now() + interval '30 days'" in script
    assert "90 days" not in script
    labels = cj["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/name"] == "litellm-key-expiry"
    pg = find(base, "NetworkPolicy", "litellm-postgres-ingress")
    allowed = {f["podSelector"]["matchLabels"]["app.kubernetes.io/name"] for f in pg["spec"]["ingress"][0]["from"]}
    assert "litellm-key-expiry" in allowed


def test_key_sharing_report_cronjob(base):
    """A nightly report lists keys used from several client addresses: a sign they are shared."""
    cj = find(base, "CronJob", "litellm-key-sharing")
    assert cj["spec"]["schedule"] == "0 3 * * *"
    assert cj["spec"]["concurrencyPolicy"] == "Forbid"
    (c,) = containers(cj)
    assert c["image"].startswith("ghcr.io/abralock/airgaped-litellm-postgres")
    env = env_of(c)
    assert env["DAYS"]["value"] == "7"
    assert env["MIN_ADDRESSES"]["value"] == "3"
    assert env["MAX_KEYS"]["value"] == "5"
    assert env["PGPASSWORD"]["valueFrom"]["secretKeyRef"] == {"name": "litellm-postgres", "key": "POSTGRES_PASSWORD"}
    script = " ".join(c["command"] + c.get("args", []))
    assert '"LiteLLM_SpendLogs"' in script and "requester_ip_address" in script
    # The ingress appends the address it saw; earlier entries are whatever the client sent.
    assert "split_part(requester_ip_address, ',', -1)" in script
    assert "possible shared key:" in script
    # Calls with a key that isn't in the database (master, deleted or never valid) are labelled as such.
    assert "'(unknown key: master, deleted or invalid)'" in script
    # v1.110.3-r7: one user's keys together used from several addresses (sharing spread
    # over many keys hides from the per-key line), and users holding more than MAX_KEYS keys.
    assert "possible shared user:" in script and "too many keys:" in script
    # Each UI login is a key in team litellm-dashboard: logging in often isn't holding keys.
    assert "team_id, '') <> 'litellm-dashboard'" in script
    # Owners come from the spend log itself, so deleting keys before the 03:00 run hides nothing.
    assert "metadata->>'user_api_key_user_id'" in script
    assert "metadata->>'user_api_key_alias'" in script
    pod = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    labels = cj["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/name"] == "litellm-key-sharing"


def test_weekly_limits_cronjob(base):
    """v1.110.3-r8: everyone has one weekly limit across all their keys: DEFAULT_LIMIT_USD,
    raised by a team's weekly_limit_usd, or a person's own weekly_limit_usd."""
    cj = find(base, "CronJob", "litellm-weekly-limits")
    assert cj["spec"]["schedule"] == "*/10 * * * *"
    assert cj["spec"]["concurrencyPolicy"] == "Forbid"
    (c,) = containers(cj)
    assert c["image"].startswith("ghcr.io/abralock/airgaped-litellm-postgres")
    env = env_of(c)
    assert env["DEFAULT_LIMIT_USD"]["value"] == "500"
    assert env["TIMEZONE"]["value"] == "Asia/Taipei"
    assert env["PGPASSWORD"]["valueFrom"]["secretKeyRef"] == {"name": "litellm-postgres", "key": "POSTGRES_PASSWORD"}
    script = " ".join(c["command"] + c.get("args", []))
    assert 'UPDATE "LiteLLM_UserTable"' in script
    assert "u.metadata->>'weekly_limit_usd'" in script and "t.metadata->>'weekly_limit_usd'" in script
    assert "greatest(:default_limit::float8" in script  # a team can raise the default, not lower it
    assert "u.user_id <> 'default_user_id'" in script  # the master key is never limited
    assert "budget_duration = '7d'" in script
    # A new weekly period counts only what the person spent since Monday 00:00 in TIMEZONE.
    assert "date_trunc('week', now() AT TIME ZONE :'tz')" in script
    assert "metadata->>'user_api_key_user_id'" in script
    assert "weekly limit: " in script
    pod = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert c["securityContext"]["allowPrivilegeEscalation"] is False
    assert c["resources"]["requests"] and c["resources"]["limits"]
    labels = cj["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    assert labels["app.kubernetes.io/name"] == "litellm-weekly-limits"


def test_weekly_limits_job_matches_the_gateway_config(base):
    """New users get their limit from the config straight away; the job must agree with it,
    and with the timezone LiteLLM resets spend in."""
    config = yaml.safe_load((ROOT / "deploy/base/config.yaml").read_text())
    (c,) = containers(find(base, "CronJob", "litellm-weekly-limits"))
    env = env_of(c)
    params = config["litellm_settings"]["default_internal_user_params"]
    assert float(env["DEFAULT_LIMIT_USD"]["value"]) == params["max_budget"]
    assert params["budget_duration"] == "7d"
    assert env["TIMEZONE"]["value"] == config["litellm_settings"]["timezone"]


def test_job_scripts_have_no_kubernetes_dollar_escapes(base):
    """Kubernetes turns $$ in a container's command and args into $, and $(NAME) into the
    value of the container's env var NAME, so such a script runs differently from what the
    manifest shows. ($(command) is left alone.)"""
    for cj in (o for o in base if o["kind"] == "CronJob"):
        (c,) = containers(cj)
        script = " ".join(c["command"] + c.get("args", []))
        assert "$$" not in script, cj["metadata"]["name"]
        for name in env_of(c):
            assert f"$({name})" not in script, (cj["metadata"]["name"], name)
