"""Tests for the App Platform app spec .do/production.yaml (issue #61).

There is no staging environment. The production spec has web, worker,
beat, a pre-deploy migrate job, the PWA's static site (#304), managed
Postgres, and managed Valkey. Settings must start from the values the
spec gives, including the connection strings DigitalOcean binds, shown
here with made-up hosts and passwords.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from django.urls import reverse

from config.settings import _ADMIN_URL_SHAPE, _RESERVED_ADMIN_SEGMENTS
from config.tests.test_celery import QUEUES
from config.tests.test_settings import PRODUCTION_LIKE, TEST_SECRET_KEY, _run

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# A made-up password that must never appear in any output.
DO_MARKER = "not-a-real-do-pw-MARKER"
PG_HOST = "open-production-pg-do-user-1-0.f.db.ondigitalocean.example.org"
VALKEY_HOST = "open-production-valkey-do-user-1-0.f.db.ondigitalocean.example.org"

# The shapes DigitalOcean binds: the cluster's own connection string, the
# pool's (the pool name in place of the database), and Valkey's (TLS).
DO_DIRECT_URL = f"postgresql://open:{DO_MARKER}@{PG_HOST}:25060/open?sslmode=require"
DO_POOL_URL = (
    f"postgresql://open_app:{DO_MARKER}@{PG_HOST}:25061/open-pool?sslmode=require"
)
DO_VALKEY_URL = f"rediss://default:{DO_MARKER}@{VALKEY_HOST}:25061"

PRINT_DEPLOYED = """
import json
import django
from django.conf import settings
django.setup()
out = {'REDIS_URL_OK': settings.REDIS_URL.startswith('rediss://')}
for alias, db in settings.DATABASES.items():
    out[alias] = {
        'NAME': db['NAME'],
        'PORT': str(db['PORT']),
        'SSLMODE': db.get('OPTIONS', {}).get('sslmode'),
        'CONN_MAX_AGE': db['CONN_MAX_AGE'],
    }
print(json.dumps(out))
"""


def _deployed(values: dict[str, str]) -> dict[str, Any]:
    result = _run(["-c", PRINT_DEPLOYED], values)
    assert DO_MARKER not in result.stdout + result.stderr
    if result.returncode != 0:
        raise AssertionError(f"settings failed to load:\n{result.stderr}")
    out: dict[str, Any] = json.loads(result.stdout)
    return out


# What web, worker, and beat get: the pool, pooled mode, and no direct
# URL, so they never hold the owner's credentials (#103, ADR 0087).
DO_RUNTIME_VALUES = {
    **PRODUCTION_LIKE,
    "DATABASE_URL": DO_POOL_URL,
    "DATABASE_POOLED": "true",
    "REDIS_URL": DO_VALKEY_URL,
}
# What the migrate job gets: the same, plus the database itself.
DO_VALUES = {
    **DO_RUNTIME_VALUES,
    "DIRECT_DATABASE_URL": DO_DIRECT_URL,
}

POOLED_DEFAULT = {
    "NAME": "open-pool",
    "PORT": "25061",
    "SSLMODE": "require",
    "CONN_MAX_AGE": 0,
}


def test_runtime_settings_are_pooled_without_the_direct_alias() -> None:
    out = _deployed(DO_RUNTIME_VALUES)

    assert out["REDIS_URL_OK"] is True
    assert out["default"] == POOLED_DEFAULT
    assert "direct" not in out


def test_runtime_settings_pass_the_deploy_check() -> None:
    result = _run(
        ["manage.py", "check", "--deploy", "--fail-level", "WARNING"],
        DO_RUNTIME_VALUES,
    )

    assert result.returncode == 0, result.stderr
    assert DO_MARKER not in result.stdout + result.stderr


def test_settings_accept_digitalocean_connection_strings() -> None:
    out = _deployed(DO_VALUES)

    assert out["REDIS_URL_OK"] is True
    assert out["default"] == POOLED_DEFAULT
    assert out["direct"] == {
        "NAME": "open",
        "PORT": "25060",
        "SSLMODE": "require",
        "CONN_MAX_AGE": 0,
    }


def test_settings_accept_the_cluster_default_database_name() -> None:
    direct = DO_DIRECT_URL.replace("/open?", "/defaultdb?")
    out = _deployed({**DO_VALUES, "DIRECT_DATABASE_URL": direct})

    assert out["direct"]["NAME"] == "defaultdb"


# The spec ---------------------------------------------------------------

SPEC_PATH = BASE_DIR / ".do" / "production.yaml"

SLUG = "apps-s-1vcpu-0.5gb"
IMAGE = {
    "registry_type": "GHCR",
    "registry": "openpickleball",
    "repository": "backend",
    "tag": "main",
}
WORKER_COMMAND = (
    "celery -A config worker -Q ratings,email,webhooks,default -l info "
    "--concurrency 1 --max-memory-per-child 150000"
)
BEAT_COMMAND = (
    "celery -A config beat -l info "
    "--scheduler django_celery_beat.schedulers:DatabaseScheduler"
)
MIGRATE_COMMAND = "python manage.py migrate"

SECRETS = {
    # The pool's own connection string: the pool binding did not resolve
    # on production (#62).
    "DATABASE_URL",
    "DJANGO_SECRET_KEY",
    "FIELD_ENCRYPTION_KEYS",
    "VAPID_PRIVATE_KEY",
    "VAPID_SUBJECT",
    "RESEND_API_KEY",
    "ADMIN_URL",
    "SENTRY_DSN",
    # A Spaces key limited to the pictures bucket (ADR 0107).
    "PROFILE_PICTURES_ACCESS_KEY_ID",
    "PROFILE_PICTURES_SECRET_ACCESS_KEY",
    # The Google OAuth client's secret (#177, ADR 0151).
    "GOOGLE_SECRET",
    # Links for staff that hold account ids (#806).
    "OPERATIONS_APP_PLATFORM_URL",
    "OPERATIONS_SENTRY_URL",
}
BINDINGS = {
    "REDIS_URL": "${valkey.DATABASE_URL}",
}
# Only the migrate job holds the owner's URL (#103, ADR 0087).
MIGRATE_ENVS = [
    {"key": "DIRECT_DATABASE_URL", "value": "${pg.DATABASE_URL}", "scope": "RUN_TIME"},
]
LITERALS = {
    "DJANGO_DEBUG": "false",
    # Pooled mode without the direct URL (#103, ADR 0038).
    "DATABASE_POOLED": "true",
    "EMAIL_BACKEND": "anymail.backends.resend.EmailBackend",
    "DEFAULT_FROM_EMAIL": "OPEN <noreply@mail.openpb.org>",
    # The two hosts (#183, ADR 0063), never ${APP_DOMAIN}.
    "DJANGO_ALLOWED_HOSTS": "api.openpb.org,app.openpb.org",
    # Pictures, in the private Space (ADR 0107).
    "PROFILE_PICTURES_BUCKET": "open-storage",
    "PROFILE_PICTURES_REGION": "sfo3",
    "PROFILE_PICTURES_ENDPOINT_URL": "https://sfo3.digitaloceanspaces.com",
    # The alert for a stopped status page check timer (#544, ADR 0112).
    "STATUS_CHECKS_ALERT_ENABLED": "true",
    # The two public links on the staff Operations pages (#806).
    "OPERATIONS_STATUS_URL": "https://status.openpb.org/",
    "OPERATIONS_RUNBOOK_URL": (
        "https://github.com/openpickleball/backend/blob/main/docs/runbook.md"
    ),
    # The sizes of the two clusters (#809).
    "OPERATIONS_POSTGRES_DISK_GIB": "10",
    "OPERATIONS_VALKEY_MEMORY_GIB": "1",
    # Passkeys for staff on the admin's own origin (#466, ADR 0158).
    "ADMIN_WEBAUTHN_ORIGIN": "https://api.openpb.org",
    # Sign in with Google (#177, ADR 0151). The client id is public.
    "GOOGLE_LOGIN_ENABLED": "true",
    "GOOGLE_CLIENT_ID": (
        "910879873028-tco204basfarsn8fhssc7csejuage3jk.apps.googleusercontent.com"
    ),
}
FRONTEND_URL = "https://app.openpb.org"
API_HOST = "api.openpb.org"
APP_HOST = "app.openpb.org"
# The paths Django answers on the PWA's host (ADR 0061).
APP_HOST_PREFIXES = ("/api/", "/_allauth/", "/oauth/")
# The one single path Django answers there (#947, ADR 0190).
SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"

# The PWA's static site (#304). A git source, not github: the repository
# is public, and a git source never deploys on a frontend push.
PWA_SITE = {
    "name": "app",
    "git": {
        "repo_clone_url": "https://github.com/openpickleball/frontend.git",
        "branch": "main",
    },
    "source_dir": "app",
    "environment_slug": "node-js",
    "build_command": "pnpm build && pnpm check:build",
    "output_dir": "build",
    "catchall_document": "index.html",
}
PWA_BUILD_ENVS = {
    "PUBLIC_API_MOCK": "off",
    # The commit the Profile page shows (#349).
    "APP_COMMIT": "${_self.COMMIT_HASH}",
}

# Made-up values for the bindable variables, as App Platform fills them.
BOUND = {
    "${pg.DATABASE_URL}": DO_DIRECT_URL,
    "${valkey.DATABASE_URL}": DO_VALKEY_URL,
}


def _spec() -> dict[str, Any]:
    spec: dict[str, Any] = yaml.safe_load(SPEC_PATH.read_text())
    return spec


def _components(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        *spec.get("services", []),
        *spec.get("workers", []),
        *spec.get("jobs", []),
    ]


def _envs(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {env["key"]: env for env in spec["envs"]}


def _one(items: list[dict[str, Any]], name: str) -> dict[str, Any]:
    matches = [item for item in items if item["name"] == name]
    assert len(matches) == 1, name
    return matches[0]


def test_spec_has_exactly_the_components() -> None:
    spec = _spec()

    assert spec["name"] == "open-backend-production"
    assert [c["name"] for c in spec["services"]] == ["web"]
    assert [c["name"] for c in spec["workers"]] == ["worker", "beat"]
    assert [c["name"] for c in spec["jobs"]] == ["migrate"]
    assert [c["name"] for c in spec["static_sites"]] == ["app"]
    assert [d["name"] for d in spec["databases"]] == ["pg", "valkey"]
    assert set(spec) <= {
        "name",
        "envs",
        "services",
        "workers",
        "jobs",
        "static_sites",
        "databases",
        "domains",
        "ingress",
        "alerts",
    }


def test_web_serves_the_image_command_with_both_health_checks() -> None:
    web = _one(_spec()["services"], "web")

    # The image's command is gunicorn; App Platform sets PORT.
    assert "run_command" not in web
    assert web["http_port"] == 8000
    assert web["health_check"]["http_path"] == "/api/v1/health/ready"
    assert web["liveness_health_check"]["http_path"] == "/api/v1/health/live"
    for check in ("health_check", "liveness_health_check"):
        assert "port" not in web[check]
        assert "tcp" not in str(web[check]).lower()


def test_worker_consumes_every_queue() -> None:
    worker = _one(_spec()["workers"], "worker")

    assert worker["run_command"] == WORKER_COMMAND
    options = re.findall(r"-Q\s+([\w,]+)", worker["run_command"])
    assert len(options) == 1
    assert set(options[0].split(",")) == QUEUES


def test_beat_runs_once_with_the_database_scheduler() -> None:
    beat = _one(_spec()["workers"], "beat")

    assert beat["run_command"] == BEAT_COMMAND
    assert beat["instance_count"] == 1
    assert "autoscaling" not in beat


def test_migrate_runs_before_each_deploy() -> None:
    migrate = _one(_spec()["jobs"], "migrate")

    assert migrate["kind"] == "PRE_DEPLOY"
    # No --database: OPEN's migrate uses the direct URL itself (ADR 0038).
    assert migrate["run_command"] == MIGRATE_COMMAND


def test_databases_are_managed_production_clusters() -> None:
    spec = _spec()
    pg = _one(spec["databases"], "pg")
    valkey = _one(spec["databases"], "valkey")

    assert pg == {
        "name": "pg",
        "engine": "PG",
        "production": True,
        "cluster_name": "open-production-pg",
        "db_name": "open",
        "db_user": "open",
    }
    assert valkey == {
        "name": "valkey",
        "engine": "VALKEY",
        "production": True,
        "cluster_name": "open-production-valkey",
    }


def test_every_component_uses_the_smallest_slug_and_one_image() -> None:
    for component in _components(_spec()):
        assert component["instance_size_slug"] == SLUG, component["name"]
        assert component["image"] == IMAGE, component["name"]
        # Shared values are set once, at app level. Only migrate has its
        # own, the owner's URL (#103, ADR 0087).
        if component["name"] != "migrate":
            assert "envs" not in component, component["name"]


def test_only_the_migrate_job_holds_the_direct_url() -> None:
    spec = _spec()
    migrate = _one(spec["jobs"], "migrate")

    assert migrate["envs"] == MIGRATE_ENVS
    assert "DIRECT_DATABASE_URL" not in _envs(spec)
    for component in _components(spec):
        if component["name"] != "migrate":
            assert "envs" not in component, component["name"]


def test_connection_strings_are_bound_at_app_level() -> None:
    envs = _envs(_spec())

    for key, binding in BINDINGS.items():
        assert envs[key]["value"] == binding, key
        assert envs[key]["scope"] == "RUN_TIME", key


def test_secrets_have_no_value() -> None:
    envs = _envs(_spec())

    for key in SECRETS:
        assert envs[key]["type"] == "SECRET", key
        assert "value" not in envs[key], key
    for key, env in envs.items():
        if key not in SECRETS:
            assert env.get("type", "GENERAL") == "GENERAL", key


def test_no_literal_holds_credentials_or_celery_urls() -> None:
    envs = _envs(_spec())

    for key, env in envs.items():
        value = str(env.get("value", ""))
        assert not re.search(r"://[^/\s]*@", value), key
        assert not key.startswith("CELERY_"), key
    # The client IP header stays at its default (ADR 0030).
    assert "CLIENT_IP_HEADER" not in envs


def test_env_values_are_exactly_the_planned_ones() -> None:
    envs = _envs(_spec())
    values = {key: env.get("value") for key, env in envs.items()}

    assert values == {
        **BINDINGS,
        **LITERALS,
        "FRONTEND_URL": FRONTEND_URL,
        "BACKEND_URL": f"https://{API_HOST}",
        **dict.fromkeys(SECRETS),
    }


def test_no_app_level_env_is_set_twice() -> None:
    keys = [env["key"] for env in _spec()["envs"]]

    assert len(keys) == len(set(keys)), keys


def test_every_app_level_env_is_run_time_only() -> None:
    # App-level envs reach every component, the static build included,
    # unless their scope keeps them out of builds.
    for key, env in _envs(_spec()).items():
        assert env["scope"] == "RUN_TIME", key


def _pwa_site() -> dict[str, Any]:
    return _one(_spec()["static_sites"], "app")


def test_the_pwa_is_a_static_build_of_the_public_frontend() -> None:
    site = _pwa_site()

    assert {k: v for k, v in site.items() if k != "envs"} == PWA_SITE
    # A git source has no deploy_on_push, so a frontend merge never
    # redeploys web, worker, and beat or runs migrate. The equality above
    # pins the git block, so it holds no deploy_on_push.
    assert "github" not in site
    # Every missing path gets the shell, for client-side routes.
    assert "error_document" not in site


def test_the_pwa_build_gets_only_its_build_time_values() -> None:
    envs = _pwa_site()["envs"]
    keys = [env["key"] for env in envs]

    assert len(keys) == len(set(keys)), keys
    assert {env["key"]: env["value"] for env in envs} == PWA_BUILD_ENVS
    for env in envs:
        assert env["scope"] == "BUILD_TIME", env["key"]
        assert env.get("type", "GENERAL") == "GENERAL", env["key"]


def _strings(node: object) -> list[str]:
    if isinstance(node, dict):
        return [s for value in node.values() for s in _strings(value)]
    if isinstance(node, list):
        return [s for item in node for s in _strings(item)]
    return [node] if isinstance(node, str) else []


def test_the_spec_binds_only_the_planned_variables() -> None:
    bound = {
        found
        for value in _strings(_spec())
        for found in re.findall(r"\$\{[^}]*\}", value)
    }

    assert bound == {
        *BINDINGS.values(),
        *(env["value"] for env in MIGRATE_ENVS),
        PWA_BUILD_ENVS["APP_COMMIT"],
    }


def test_no_region_is_set() -> None:
    assert "region" not in _spec()


def _bound_env(envs: dict[str, dict[str, Any]] | None = None) -> dict[str, str]:
    if envs is None:
        envs = _envs(_spec())
    values: dict[str, str] = {}
    for key, env in envs.items():
        value = env.get("value")
        if value is None:
            continue
        values[key] = BOUND.get(value, value)
    # Set in the console from doctl databases pool get (#62).
    values["DATABASE_URL"] = DO_POOL_URL
    values["DJANGO_SECRET_KEY"] = TEST_SECRET_KEY
    values["FIELD_ENCRYPTION_KEYS"] = PRODUCTION_LIKE["FIELD_ENCRYPTION_KEYS"]
    values["VAPID_PRIVATE_KEY"] = PRODUCTION_LIKE["VAPID_PRIVATE_KEY"]
    values["VAPID_SUBJECT"] = PRODUCTION_LIKE["VAPID_SUBJECT"]
    values["RESEND_API_KEY"] = PRODUCTION_LIKE["RESEND_API_KEY"]
    values["ADMIN_URL"] = PRODUCTION_LIKE["ADMIN_URL"]
    # Made up: the real Spaces key is set in the console (ADR 0107).
    values["PROFILE_PICTURES_ACCESS_KEY_ID"] = "made-up-spaces-key-id"
    values["PROFILE_PICTURES_SECRET_ACCESS_KEY"] = "made-up-spaces-secret"
    # Made up: the real secret is set in the console (#177).
    values["GOOGLE_SECRET"] = "made-up-google-secret"
    return values


def test_settings_start_from_the_spec_values() -> None:
    result = _run(["manage.py", "check", "--deploy"], _bound_env())

    output = result.stdout + result.stderr
    assert result.returncode == 0, result.stderr
    assert "System check identified no issues (0 silenced)." in output
    assert DO_MARKER not in output
    assert DO_POOL_URL not in output
    assert BOUND[BINDINGS["REDIS_URL"]] not in output


def test_runtime_components_start_pooled_without_the_direct_alias() -> None:
    out = _deployed(_bound_env())

    assert out["default"] == POOLED_DEFAULT
    assert "direct" not in out


def test_the_migrate_job_gets_the_direct_alias() -> None:
    spec = _spec()
    # Component variables are added to the app-level ones.
    envs = {**_envs(spec), **_envs(_one(spec["jobs"], "migrate"))}
    out = _deployed(_bound_env(envs))

    assert out["default"] == POOLED_DEFAULT
    assert out["direct"]["NAME"] == "open"
    assert out["direct"]["PORT"] == "25060"


# Hosts and routes (#183, ADR 0063) ---------------------------------------


def _rules() -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = _spec()["ingress"]["rules"]
    return rules


def test_the_app_answers_on_the_api_and_pwa_hosts() -> None:
    domains = _spec()["domains"]

    assert [(d["domain"], d["type"]) for d in domains] == [
        (API_HOST, "PRIMARY"),
        (APP_HOST, "ALIAS"),
    ]
    for domain in domains:
        assert domain["minimum_tls_version"] == "1.2", domain["domain"]
        # A wildcard would put every subdomain's traffic on Django.
        assert not domain.get("wildcard", False), domain["domain"]
        # DNS for openpb.org is not on DigitalOcean.
        assert "zone" not in domain, domain["domain"]


def _route(rule: dict[str, Any]) -> tuple[str, str, str]:
    """The rule's host, how it matches a path (``prefix`` or ``exact``),
    and the path."""
    ((kind, path),) = rule["match"]["path"].items()
    return (rule["match"]["authority"]["exact"], kind, path)


def _component(host: str, path: str) -> str:
    """The component that answers ``path`` on ``host``, the same whether
    App Platform takes the first rule that matches or the closest one."""
    matches = [
        (kind == "exact", len(routed), rule["component"]["name"])
        for rule in _rules()
        for routed_host, kind, routed in [_route(rule)]
        if routed_host == host
        and (path == routed if kind == "exact" else path.startswith(routed))
    ]
    first, closest = matches[0][2], max(matches)[2]
    assert first == closest, (host, path)
    return str(first)


def test_every_rule_names_its_host_and_keeps_the_path() -> None:
    # Each rule names its exact host. App Platform does not document the
    # order it tries rules in; test_no_rule_is_shadowed_by_an_earlier_one
    # guards the order on each host.
    for rule in _rules():
        assert set(rule["match"]) == {"authority", "path"}, rule
        assert set(rule["match"]["authority"]) == {"exact"}, rule
        assert set(rule["match"]["path"]) in ({"prefix"}, {"exact"}), rule
        assert rule["component"]["name"] in {"web", "app"}, rule
        assert rule["component"]["preserve_path_prefix"] is True, rule
        assert set(rule["component"]) == {"name", "preserve_path_prefix"}
        assert "redirect" not in rule
        assert "cors" not in rule


def test_the_pwa_answers_every_other_path_on_its_host() -> None:
    to_pwa = [_route(r) for r in _rules() if r["component"]["name"] == "app"]

    assert to_pwa == [(APP_HOST, "prefix", "/")]


def test_no_rule_is_shadowed_by_an_earlier_one() -> None:
    # A rule after a shorter prefix on the same host would be shadowed if
    # App Platform takes the first match, so first match and longest
    # prefix give the same result.
    routes = [_route(r) for r in _rules()]
    for i, (host, _, path) in enumerate(routes):
        for earlier_host, earlier_kind, earlier_path in routes[:i]:
            if earlier_host == host:
                assert path != earlier_path, (host, path)
                if earlier_kind == "prefix":
                    assert not path.startswith(earlier_path), (host, path)


def test_every_path_on_each_host_is_routed() -> None:
    hosts_with_root = {
        host
        for host, kind, path in map(_route, _rules())
        if (kind, path) == ("prefix", "/")
    }

    assert hosts_with_root == {API_HOST, APP_HOST}


def test_django_answers_only_the_api_paths_on_the_pwa_host() -> None:
    routed = {_route(r) for r in _rules() if r["component"]["name"] == "web"}

    assert routed == {
        *((APP_HOST, "prefix", prefix) for prefix in APP_HOST_PREFIXES),
        (APP_HOST, "exact", SERVER_METADATA_PATH),
        (API_HOST, "prefix", "/"),
    }


def test_the_server_metadata_path_goes_to_django_on_the_pwa_host() -> None:
    assert reverse("oauth_server_metadata") == SERVER_METADATA_PATH
    assert _component(APP_HOST, SERVER_METADATA_PATH) == "web"


@pytest.mark.parametrize(
    "path",
    [
        f"{SERVER_METADATA_PATH}/",
        f"{SERVER_METADATA_PATH}/x",
        f"{SERVER_METADATA_PATH}x",
        "/.well-known/security.txt",
        "/.well-known/openid-configuration",
        "/.well-known/assetlinks.json",
        "/.well-known",
        "/.well-known/",
        "/",
    ],
)
def test_no_path_beside_the_server_metadata_leaves_the_pwa(path: str) -> None:
    assert _component(APP_HOST, path) == "app"


def test_the_admin_path_is_never_routed_on_the_pwa_host() -> None:
    # Settings refuse an ADMIN_URL that starts with a path routed to
    # Django on the PWA's host, so the admin answers on api.openpb.org
    # only (ADR 0063).
    routes = [_route(r) for r in _rules() if r["component"]["name"] == "web"]
    on_pwa_host = [(kind, path) for host, kind, path in routes if host == APP_HOST]
    segments = {path.strip("/") for kind, path in on_pwa_host if kind == "prefix"}
    single_paths = [path for kind, path in on_pwa_host if kind == "exact"]

    assert segments <= _RESERVED_ADMIN_SEGMENTS
    # A single path is one that no ADMIN_URL can be or hold.
    for path in single_paths:
        assert not _ADMIN_URL_SHAPE.fullmatch(f"{path.strip('/')}/"), path


def test_allowed_hosts_are_the_two_hosts_and_no_origin_is_trusted() -> None:
    envs = _envs(_spec())
    hosts = envs["DJANGO_ALLOWED_HOSTS"]["value"].split(",")
    domains = [d["domain"] for d in _spec()["domains"]]

    assert hosts == domains
    assert envs["FRONTEND_URL"]["value"] == f"https://{APP_HOST}"
    # Emails load the logo from the API's host, where /static/ reaches
    # Django (ADR 0063, ADR 0104).
    assert envs["BACKEND_URL"]["value"] == f"https://{API_HOST}"
    # Same-origin requests need no trusted origin, and a listed host
    # would pass the origin check on the other host (ADR 0063).
    assert "CSRF_TRUSTED_ORIGINS" not in envs


# Alerts (issue #66, ADR 0088)

COMPONENT_ALERTS = [
    {
        "rule": "CPU_UTILIZATION",
        "operator": "GREATER_THAN",
        "value": 80,
        "window": "FIVE_MINUTES",
    },
    {
        "rule": "MEM_UTILIZATION",
        "operator": "GREATER_THAN",
        "value": 80,
        "window": "FIVE_MINUTES",
    },
    {
        "rule": "RESTART_COUNT",
        "operator": "GREATER_THAN",
        "value": 0.5,
        "window": "FIVE_MINUTES",
    },
]


def test_a_failed_deploy_or_domain_raises_an_app_alert() -> None:
    # DigitalOcean documents both as a new app's defaults. A list in the
    # spec is expected, unchecked, to replace them, so both are listed.
    assert _spec()["alerts"] == [
        {"rule": "DEPLOYMENT_FAILED"},
        {"rule": "DOMAIN_FAILED"},
    ]


def test_web_worker_and_beat_alert_on_cpu_memory_and_restarts() -> None:
    spec = _spec()

    for name in ("web", "worker", "beat"):
        component = _one(_components(spec), name)
        assert component["alerts"] == COMPONENT_ALERTS, name
    assert "alerts" not in _one(spec["jobs"], "migrate")


def _all_alerts(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        *spec.get("alerts", []),
        *(alert for c in _components(spec) for alert in c.get("alerts", [])),
    ]


def test_no_alert_names_a_destination() -> None:
    # Emails and webhook URLs never go in this public file. The owner
    # sets destinations with doctl (docs/deployment.md, "After the app exists").
    alerts = _all_alerts(_spec())

    assert alerts
    for alert in alerts:
        assert "destinations" not in alert, alert
    for value in _strings(alerts):
        assert "@" not in value, value
        assert "://" not in value, value


def test_no_alert_has_a_zero_value() -> None:
    # DigitalOcean treats a value of 0 as no value, so doctl apps spec
    # validate rejects a threshold alert with one (issue #66).
    alerts = _all_alerts(_spec())

    assert alerts
    for alert in alerts:
        if "value" in alert:
            assert alert["value"] != 0, (
                f"{alert}: DigitalOcean treats a value of 0 as missing"
            )


DESTINATION_KEYS = {"destinations", "emails", "slack_webhooks"}


def _keys(node: object) -> list[str]:
    if isinstance(node, dict):
        return [*node, *(k for value in node.values() for k in _keys(value))]
    if isinstance(node, list):
        return [k for item in node for k in _keys(item)]
    return []


def test_the_spec_names_no_alert_destination_at_any_depth() -> None:
    assert not DESTINATION_KEYS & set(_keys(_spec()))


def test_the_only_email_in_the_spec_is_the_sender() -> None:
    text = SPEC_PATH.read_text()

    emails = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text)
    assert emails == ["noreply@mail.openpb.org"]
