"""The off-platform backup's Droplet setup and its image (#67, ADR 0089).

`backup/droplet/` sets up the smallest Droplet in the backup
team: a systemd timer runs a wrapper daily, and the wrapper runs the
image `backup/Dockerfile` builds. The settings live only on the Droplet,
in root-only files the wrapper reads. Production holds no bucket
credential and no backup setting.
"""

import configparser
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
BACKUP_DIR = BASE_DIR / "backup"
DROPLET_DIR = BACKUP_DIR / "droplet"
TIMER = DROPLET_DIR / "open-backup.timer"
SERVICE = DROPLET_DIR / "open-backup.service"
WRAPPER = DROPLET_DIR / "run-backup.sh"
SETUP = DROPLET_DIR / "setup.sh"
ENV_EXAMPLE = DROPLET_DIR / "backup.env.example"
DOCKERFILE = BACKUP_DIR / "Dockerfile"
CHECK_IMAGE = BACKUP_DIR / "check-image.sh"
CI = BASE_DIR / ".github" / "workflows" / "ci.yml"
PRODUCTION_SPEC = BASE_DIR / ".do" / "production.yaml"
DOCKERIGNORE = BASE_DIR / ".dockerignore"
DEPENDABOT = BASE_DIR / ".github" / "dependabot.yml"

BASE_IMAGE = (
    "postgres:18-trixie@sha256:"
    "5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579"
)
SETTINGS = {
    "BACKUP_DATABASE_URL",
    "BACKUP_DATABASE_CA_CERT",
    "BACKUP_AGE_RECIPIENT",
    "BACKUP_S3_ENDPOINT",
    "BACKUP_S3_REGION",
    "BACKUP_S3_BUCKET",
    "BACKUP_S3_ACCESS_KEY_ID",
    "BACKUP_S3_SECRET_ACCESS_KEY",
    "BACKUP_HEARTBEAT_URL",
    "BACKUP_HEARTBEAT_FAIL_URL",
}

# Made-up values for the wrapper's tests. None is a real secret.
FAKE_PASSWORD = "made-up-password-7f3a"
FAKE_SECRET_KEY = "made-up-secret-key-91bc"
FAKE_RECIPIENT = "age1pq1" + "q" * 1952
FAKE_CA = (
    "-----BEGIN CERTIFICATE-----\n"
    "TUFERS1VUC1DQS1GT1ItVEVTVFMtT05MWQ==\n"
    "bWFkZS11cCBzZWNvbmQgbGluZQ==\n"
    "-----END CERTIFICATE-----"
)

# A fake docker: it writes its arguments, one per line, and the CA
# certificate it was given in its environment, then exits 0.
FAKE_DOCKER = """#!/bin/sh
for arg in "$@"; do printf '%s\\n' "$arg"; done > "$CAPTURE_DIR/argv"
printf '%s' "${BACKUP_DATABASE_CA_CERT-UNSET}" > "$CAPTURE_DIR/ca"
"""


def _unit(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read_string(path.read_text(encoding="utf-8"))
    return parser


def _instructions() -> list[str]:
    """The Dockerfile's instructions, comments dropped, continuations joined."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return [
        " ".join(part.split())
        for part in "\n".join(lines).replace("\\\n", " ").splitlines()
        if part.strip()
    ]


def _code_lines(path: Path) -> list[str]:
    """A shell script's lines, comments and blank lines dropped."""
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


# The schedule ----------------------------------------------------------


def test_the_timer_runs_the_service_daily_at_0317_utc() -> None:
    unit = _unit(TIMER)

    assert unit["Timer"]["OnCalendar"] == "*-*-* 03:17:00 UTC"
    # A missed run is not made up later, when it could meet a deploy: the
    # cron monitor's missed check-in alerts instead.
    assert unit["Timer"]["Persistent"] == "false"
    assert unit["Timer"]["Unit"] == "open-backup.service"
    assert unit["Install"]["WantedBy"] == "timers.target"


def test_the_service_runs_the_wrapper_once_with_no_values() -> None:
    unit = _unit(SERVICE)
    service = unit["Service"]

    assert service["Type"] == "oneshot"
    assert service["ExecStart"] == "/usr/local/sbin/open-backup-run"
    for key in ("Environment", "EnvironmentFile", "PassEnvironment"):
        assert key not in service, key
    assert "docker.service" in unit["Unit"]["Requires"].split()
    assert "docker.service" in unit["Unit"]["After"].split()
    assert "network-online.target" in unit["Unit"]["Wants"].split()
    assert "network-online.target" in unit["Unit"]["After"].split()
    assert service["TimeoutStartSec"] == "2h"
    assert "Install" not in unit


# The wrapper -----------------------------------------------------------


@pytest.fixture
def droplet(tmp_path: Path) -> dict[str, Path]:
    """A config directory with 600 files, and a fake docker on PATH."""
    config = tmp_path / "config"
    config.mkdir(mode=0o700)
    env_file = config / "backup.env"
    env_file.write_text(
        f"BACKUP_DATABASE_URL=postgresql://open_backup:{FAKE_PASSWORD}"
        "@db.example.test:25060/open?sslmode=require\n"
        f"BACKUP_S3_SECRET_ACCESS_KEY={FAKE_SECRET_KEY}\n"
        f"BACKUP_AGE_RECIPIENT={FAKE_RECIPIENT}\n",
        encoding="utf-8",
    )
    ca_file = config / "ca.pem"
    ca_file.write_text(FAKE_CA + "\n", encoding="utf-8")
    env_file.chmod(0o600)
    ca_file.chmod(0o600)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    capture = tmp_path / "capture"
    capture.mkdir()
    return {
        "config": config,
        "env": env_file,
        "ca": ca_file,
        "bin": bin_dir,
        "capture": capture,
    }


def _run_wrapper(
    droplet: dict[str, Path], *args: str
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": f"{droplet['bin']}:/usr/bin:/bin",
        "OPEN_BACKUP_CONFIG_DIR": str(droplet["config"]),
        "CAPTURE_DIR": str(droplet["capture"]),
    }
    return subprocess.run(
        ["/bin/sh", str(WRAPPER), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_the_wrapper_is_posix_sh_and_stops_on_errors() -> None:
    lines = WRAPPER.read_text(encoding="utf-8").splitlines()

    assert lines[0] == "#!/bin/sh"
    assert "set -eu" in _code_lines(WRAPPER)


def test_the_wrapper_runs_the_local_image_with_no_secret_on_the_command_line(
    droplet: dict[str, Path],
) -> None:
    result = _run_wrapper(droplet)

    assert result.returncode == 0, result.stderr
    argv = (droplet["capture"] / "argv").read_text(encoding="utf-8").splitlines()
    assert argv == [
        "run",
        "--rm",
        "--pull",
        "never",
        "--init",
        "--name",
        "open-backup",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--env-file",
        str(droplet["env"]),
        "-e",
        "BACKUP_DATABASE_CA_CERT",
        "open-backup:current",
    ]
    joined = "\n".join(argv)
    for secret in (FAKE_PASSWORD, FAKE_SECRET_KEY, FAKE_RECIPIENT, "BEGIN CERTIFICATE"):
        assert secret not in joined, secret


def test_the_wrapper_passes_check_to_the_image(droplet: dict[str, Path]) -> None:
    result = _run_wrapper(droplet, "--check")

    assert result.returncode == 0, result.stderr
    argv = (droplet["capture"] / "argv").read_text(encoding="utf-8").splitlines()
    # After the image name, so the job gets it, not docker.
    assert argv[-2:] == ["open-backup:current", "--check"]
    assert argv.count("--check") == 1


def test_the_wrapper_gives_the_whole_ca_certificate_to_docker_by_name(
    droplet: dict[str, Path],
) -> None:
    result = _run_wrapper(droplet)

    assert result.returncode == 0, result.stderr
    assert (droplet["capture"] / "ca").read_text(encoding="utf-8") == FAKE_CA


@pytest.mark.parametrize("name", ["env", "ca"])
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660])
def test_the_wrapper_refuses_a_file_others_can_read(
    droplet: dict[str, Path], name: str, mode: int
) -> None:
    droplet[name].chmod(mode)

    result = _run_wrapper(droplet)

    assert result.returncode != 0
    assert droplet[name].name in result.stderr
    assert not (droplet["capture"] / "argv").exists()


@pytest.mark.parametrize("name", ["env", "ca"])
def test_the_wrapper_refuses_a_missing_file(
    droplet: dict[str, Path], name: str
) -> None:
    droplet[name].unlink()

    result = _run_wrapper(droplet)

    assert result.returncode != 0
    assert droplet[name].name in result.stderr
    assert not (droplet["capture"] / "argv").exists()


def test_the_wrapper_never_prints_a_setting_value(droplet: dict[str, Path]) -> None:
    droplet["env"].chmod(0o644)

    result = _run_wrapper(droplet)

    for secret in (FAKE_PASSWORD, FAKE_SECRET_KEY, "BEGIN CERTIFICATE"):
        assert secret not in result.stdout + result.stderr


def test_the_wrapper_reads_the_root_only_directory_by_default() -> None:
    text = WRAPPER.read_text(encoding="utf-8")

    assert "${OPEN_BACKUP_CONFIG_DIR:-/etc/open-backup}" in text


# The settings example --------------------------------------------------


def test_the_env_example_names_every_setting_but_the_ca_without_values() -> None:
    lines = [
        line.strip()
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    names = [line.removesuffix("=") for line in lines]

    assert all(line.endswith("=") for line in lines), lines
    assert sorted(names) == sorted(SETTINGS - {"BACKUP_DATABASE_CA_CERT"})


# The setup script ------------------------------------------------------


def test_setup_is_posix_sh_and_runs_only_as_root() -> None:
    code = _code_lines(SETUP)

    assert SETUP.read_text(encoding="utf-8").splitlines()[0] == "#!/bin/sh"
    assert "set -eu" in code
    assert any("id -u" in line for line in code)


def test_setup_closes_incoming_traffic_but_ssh() -> None:
    code = _code_lines(SETUP)

    assert "ufw default deny incoming" in code
    assert "ufw default allow outgoing" in code
    assert "ufw allow 22/tcp" in code
    assert "ufw --force enable" in code
    assert not [line for line in code if re.match(r"ufw allow (?!22/tcp$)", line)]


def test_setup_allows_ssh_by_key_only() -> None:
    text = SETUP.read_text(encoding="utf-8")

    # A low number, so it is read before cloud-init's drop-in: sshd keeps
    # the first value it reads.
    assert "/etc/ssh/sshd_config.d/10-open-backup.conf" in text
    for line in (
        "PasswordAuthentication no",
        "KbdInteractiveAuthentication no",
        "PermitRootLogin prohibit-password",
        "PubkeyAuthentication yes",
    ):
        assert re.search(rf"^{line}$", text, re.MULTILINE), line
    assert "sshd -t" in text


def test_setup_installs_security_updates_with_a_reboot_away_from_the_backup() -> None:
    text = SETUP.read_text(encoding="utf-8")

    assert "unattended-upgrades" in text
    assert 'APT::Periodic::Unattended-Upgrade "1";' in text
    assert 'Unattended-Upgrade::Automatic-Reboot "true";' in text
    # The reboot time is in the system's time zone, so it means UTC only
    # while setup.sh sets that.
    assert "timedatectl set-timezone UTC" in _code_lines(SETUP)
    (time,) = re.findall(r'Automatic-Reboot-Time "(\d\d):(\d\d)";', text)
    assert int(time[0]) not in (2, 3, 4)


def test_setup_installs_the_wrapper_units_and_image_and_writes_no_secret() -> None:
    code = _code_lines(SETUP)
    text = "\n".join(code)

    assert "install -d -m 700 -o root -g root /etc/open-backup" in code
    assert re.search(
        r'install -m 700 -o root -g root "?\S*run-backup\.sh"? '
        r"/usr/local/sbin/open-backup-run",
        text,
    )
    for unit in ("service", "timer"):
        assert re.search(rf'open-backup\.{unit}"? /etc/systemd/system/', text), unit
    assert re.search(
        r'docker build (?:--\S+ )*-f "?\S*backup/Dockerfile"? -t open-backup:current',
        text,
    )
    assert "systemctl enable --now open-backup.timer" in code
    assert "BACKUP_" not in text


def test_the_scripts_are_executable_in_git() -> None:
    for path in (WRAPPER, SETUP, CHECK_IMAGE):
        assert path.stat().st_mode & stat.S_IXUSR, path


# No values anywhere ----------------------------------------------------


def test_the_backup_directory_holds_no_address_or_value() -> None:
    ipv4 = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
    email = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
    for path in sorted(p for p in BACKUP_DIR.rglob("*") if p.is_file()):
        text = path.read_text(encoding="utf-8")
        assert not ipv4.findall(text), path
        assert not email.findall(text), path
        assert "-----BEGIN" not in text, path
        # An age key of either kind (X25519 or post-quantum), public or
        # private. Keys for a check are made when it runs.
        assert not re.search(r"age1(?:[a-z]+1)?[02-9ac-hj-np-z]{20}", text), path
        assert not re.search(r"AGE-SECRET-KEY-(?:PQ-)?1[02-9AC-HJ-NP-Z]{20}", text), (
            path
        )


def test_no_app_platform_spec_for_the_backup_remains() -> None:
    old_spec = "backup/" + "app.yaml"
    assert not (BASE_DIR / old_spec).exists()
    files = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=BASE_DIR,
        capture_output=True,
        check=True,
        text=True,
    ).stdout.split("\0")
    for name in files:
        path = BASE_DIR / name
        if not name or not path.is_file() or name == "uv.lock":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        assert old_spec not in text, name


# Production holds no backup setting ------------------------------------


def test_production_holds_no_backup_setting_or_bucket_credential() -> None:
    text = PRODUCTION_SPEC.read_text(encoding="utf-8")
    spec = yaml.safe_load(text)
    keys = {
        env["key"]
        for envs in [
            spec.get("envs", []),
            *(
                component.get("envs", [])
                for kind in ("services", "workers", "jobs", "static_sites")
                for component in spec.get(kind, [])
            ),
        ]
        for env in envs
    }

    assert not {key for key in keys if key.startswith("BACKUP_")}
    for word in ("AWS_", "SPACES_", "S3_", "AGE_"):
        assert not {key for key in keys if word in key}, word
    assert "open_backup" not in text


# The image -------------------------------------------------------------


def test_the_image_is_pinned_and_holds_only_the_script() -> None:
    instructions = _instructions()

    froms = [line for line in instructions if line.startswith("FROM ")]
    assert froms == [f"FROM {BASE_IMAGE}"]
    copies = [line for line in instructions if line.startswith(("COPY ", "ADD "))]
    assert copies == ["COPY scripts/offsite_backup.py /opt/offsite-backup/"]


def test_the_image_installs_python_without_recommends() -> None:
    (install,) = [line for line in _instructions() if "apt-get install" in line]

    assert "--no-install-recommends" in install
    for package in ("python3", "ca-certificates"):
        assert re.search(rf"\s{re.escape(package)}(\s|$)", install), package
    # Debian's age is too old to know post-quantum keys.
    assert not re.search(r"\sage(\s|$)", install)
    assert "rm -rf /var/lib/apt/lists/*" in install


def test_the_image_installs_a_pinned_age_that_knows_post_quantum_keys() -> None:
    instructions = _instructions()

    (version,) = [
        line.removeprefix("ARG AGE_VERSION=")
        for line in instructions
        if line.startswith("ARG ")
    ]
    assert tuple(int(part) for part in version.split(".")) >= (1, 3, 0)
    (install,) = [line for line in instructions if "FiloSottile/age" in line]
    assert install.startswith("RUN ")
    assert (
        "https://github.com/FiloSottile/age/releases/download/v${AGE_VERSION}/"
        in install
    )
    # One checksum for each architecture, and any other one stops the build.
    checksums = dict(re.findall(r"\b(amd64|arm64)\) sha256=([0-9a-f]{64}) ", install))
    assert set(checksums) == {"amd64", "arm64"}
    assert len(set(checksums.values())) == 2
    assert re.search(r"\*\) echo [^;]+; exit 1 ;;", install)
    assert "sha256sum -c" in install
    assert install.index("sha256sum -c") < install.index("tar ")


def test_the_image_builds_with_dockers_legacy_builder() -> None:
    # The Droplet has docker.io without buildx, so `docker build` there is
    # the legacy builder, which knows none of these.
    instructions = _instructions()

    for line in instructions:
        assert "--checksum" not in line
        assert "--mount" not in line
        assert "<<" not in line
        assert not re.match(r"(COPY|ADD) .*--(link|chmod|parents|exclude)", line)


def test_the_image_runs_the_script_as_postgres() -> None:
    instructions = _instructions()

    assert instructions[-2:] == [
        "USER postgres",
        'ENTRYPOINT ["python3", "/opt/offsite-backup/offsite_backup.py"]',
    ]
    assert not [line for line in instructions if line.startswith(("CMD ", "ENV "))]


def test_the_image_check_is_posix_sh_and_ci_runs_it() -> None:
    assert CHECK_IMAGE.read_text(encoding="utf-8").splitlines()[0] == "#!/bin/sh"
    assert "set -eu" in _code_lines(CHECK_IMAGE)
    subprocess.run(["/bin/sh", "-n", str(CHECK_IMAGE)], check=True, timeout=30)

    steps = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["image"]["steps"]
    commands = [step.get("run", "") for step in steps]
    (build,) = [
        index for index, run in enumerate(commands) if "-f backup/Dockerfile" in run
    ]
    check = commands.index("sh backup/check-image.sh")
    # The check, like the wrapper it runs, names the Droplet's own tag.
    assert "-t open-backup:current" in commands[build]
    assert build < check


def test_the_build_context_allows_only_the_backup_script_from_scripts() -> None:
    lines = [
        line.strip()
        for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    assert lines[0] == "*"
    allowed = [line for line in lines if line.startswith("!scripts")]
    assert allowed == ["!scripts/offsite_backup.py"]
    assert "!backup" not in lines


def test_dependabot_watches_the_backup_image() -> None:
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    (docker,) = [
        update
        for update in config["updates"]
        if update["package-ecosystem"] == "docker"
    ]

    assert docker["directories"] == ["/", "/backup"]
    assert "directory" not in docker
