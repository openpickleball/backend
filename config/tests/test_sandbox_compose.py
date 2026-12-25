"""sandbox/compose.yaml, the partner-facing local sandbox (#74, ADR 0114).

A partner runs it with Docker only: no clone and no uv. It pulls the
published image, publishes only loopback ports, runs every app service as
a sandbox with DEBUG on, builds nothing, mounts no host path, holds no
committed key, and passes the partner throttle and token settings through
with production's defaults.
"""

import re
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
COMPOSE = BASE_DIR / "sandbox" / "compose.yaml"
IMAGE_VARIABLE = re.compile(r"^\$\{OPEN_SANDBOX_IMAGE:\?(?P<message>[^}]+)\}$")
APP_SERVICES = {"setup", "web", "worker", "beat"}
PASSED_THROUGH = {
    "API_PARTNER_THROTTLE_PER_MINUTE": "120",
    "API_PARTNER_THROTTLE_PER_DAY": "10000",
    "OAUTH_TOKEN_THROTTLE_PER_MINUTE": "30",
    "OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS": "3600",
}


def _compose() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(COMPOSE.read_text())
    return loaded


def _services() -> dict[str, dict[str, Any]]:
    services: dict[str, dict[str, Any]] = _compose()["services"]
    return services


def _environment(service: dict[str, Any]) -> dict[str, str]:
    environment = service.get("environment", {})
    assert isinstance(environment, dict)
    return {str(key): str(value) for key, value in environment.items()}


def test_it_has_the_planned_services() -> None:
    assert set(_services()) == {
        "keys",
        "db",
        "cache",
        "setup",
        "web",
        "worker",
        "beat",
    }


def test_every_app_service_runs_the_published_image() -> None:
    for name in APP_SERVICES | {"keys"}:
        image = _services()[name]["image"]
        match = IMAGE_VARIABLE.match(image)
        assert match, (name, image)
        assert "ghcr.io/openpickleball/backend" in match["message"]


def test_nothing_is_built() -> None:
    for name, service in _services().items():
        assert "build" not in service, name


def test_only_loopback_ports_are_published() -> None:
    published = {
        name: service["ports"]
        for name, service in _services().items()
        if service.get("ports")
    }
    assert published == {"web": ["127.0.0.1:8000:8000"]}


def test_no_host_path_is_mounted() -> None:
    named = set(_compose().get("volumes", {}))
    for name, service in _services().items():
        for volume in service.get("volumes", []):
            source = str(volume).split(":", 1)[0]
            assert source in named, (name, volume)


def test_every_app_service_is_a_sandbox_with_debug_on() -> None:
    for name in APP_SERVICES:
        environment = _environment(_services()[name])
        assert environment["OPEN_SANDBOX"] == "true", name
        assert environment["DJANGO_DEBUG"] == "true", name
        assert environment["RATING_CARDS_ENABLED"] == "true", name
        assert environment["DJANGO_ALLOWED_HOSTS"] == "localhost,127.0.0.1", name


def test_profile_urls_open_the_local_open_app() -> None:
    """The OPEN app runs locally on FRONTEND_URL for Log in with OPEN
    (#597), so a profile URL opens it there, not on app.openpb.org."""
    for name in APP_SERVICES:
        environment = _environment(_services()[name])
        assert environment["FRONTEND_URL"] == "http://localhost:5173", name
        assert (
            environment["OPEN_PUBLIC_PROFILE_URL"] == "http://localhost:5173/players/"
        ), name


def test_no_encryption_key_is_committed() -> None:
    # The keys service generates one into a volume on first start.
    text = COMPOSE.read_text()
    assert not re.search(r"FIELD_ENCRYPTION_KEYS\s*:", text)
    for name in APP_SERVICES:
        assert "FIELD_ENCRYPTION_KEYS" not in _environment(_services()[name]), name


def test_the_limits_pass_through_with_production_defaults() -> None:
    for name in APP_SERVICES:
        environment = _environment(_services()[name])
        for variable, default in PASSED_THROUGH.items():
            assert environment[variable] == f"${{{variable}:-{default}}}", (
                name,
                variable,
            )


def test_setup_migrates_and_seeds_before_web_and_worker_start() -> None:
    services = _services()
    command = " ".join(services["setup"]["command"])
    assert "manage.py migrate" in command
    assert command.index("migrate") < command.index("sandbox_setup")
    for name in ("web", "worker", "beat"):
        depends = services[name]["depends_on"]
        assert depends["setup"] == {"condition": "service_completed_successfully"}


def test_the_worker_consumes_every_queue() -> None:
    command = " ".join(_services()["worker"]["command"])
    assert "-Q ratings,email,webhooks,default" in command


def test_one_beat_runs_the_periodic_tasks() -> None:
    """Without it no failed webhook event is sent again (#88, ADR 0138)."""
    beats = {
        name: " ".join(service["command"])
        for name, service in _services().items()
        if "celery" in " ".join(service.get("command", []))
        and " beat" in " ".join(service["command"])
    }

    assert set(beats) == {"beat"}
    assert "celery -A config beat" in beats["beat"]
    # The same key as the other app services.
    assert "FIELD_ENCRYPTION_KEYS" in beats["beat"]


def test_only_web_and_worker_know_the_partners_machine() -> None:
    """Web checks a webhook URL and the worker sends to it. Docker Engine
    does not give the name by itself."""
    hosts = {
        name: service["extra_hosts"]
        for name, service in _services().items()
        if "extra_hosts" in service
    }

    assert hosts == {
        "web": ["host.docker.internal:host-gateway"],
        "worker": ["host.docker.internal:host-gateway"],
    }


def test_the_data_stores_are_the_production_versions_and_unpublished() -> None:
    services = _services()
    assert services["db"]["image"] == "postgres:18"
    assert services["cache"]["image"] == "valkey/valkey:8"
    assert "ports" not in services["db"]
    assert "ports" not in services["cache"]
