"""Resolve an explicit QuantNest deployment-mode Compose stack."""
import json
import os
import shutil
import subprocess
from pathlib import Path

DEPLOYMENT_MODES = ("development", "public", "private")
DEVELOPMENT_PROFILES = ("market-data", "research", "live")
DATA_SERVICES = ("postgres", "pgbouncer", "redis", "redis-runtime", "redis-cache")


def run_tool(command, **options):
    """Resolve the operator-installed CLI before changing the working directory."""
    name, *args = command
    if name not in ("docker", "age"):
        raise ValueError(f"Unsupported deployment tool: {name}")
    executable = shutil.which(name)
    if not executable:
        raise RuntimeError(f"Install {name} before running this command.")
    return subprocess.run([executable, *args], shell=False, **options)  # noqa: S603 - allowlisted CLI, separate arguments


def compose_command(root, mode, *arguments, profiles=()):
    if mode not in DEPLOYMENT_MODES:
        raise ValueError(f"mode must be one of: {', '.join(DEPLOYMENT_MODES)}")
    project = os.environ.get("COMPOSE_PROJECT_NAME", "")
    if project and project != f"quantnest-{mode}":
        raise ValueError(f"Unset COMPOSE_PROJECT_NAME or use quantnest-{mode}; never reuse another mode's volumes")
    if os.environ.get("COMPOSE_PROFILES"):
        raise ValueError("Unset COMPOSE_PROFILES; select development services explicitly with --profile")
    if profiles and (mode != "development" or not set(profiles) <= set(DEVELOPMENT_PROFILES)):
        raise ValueError("Only development supports the market-data, research and live profiles")
    directory = Path(root).resolve() / "infra" / mode
    compose_file = directory / "compose.yaml"
    environment_file = directory / "backend.env"
    if not compose_file.is_file():
        raise FileNotFoundError(f"Missing {mode} Compose file: {compose_file}")
    if not environment_file.is_file():
        raise FileNotFoundError(f"Copy {mode}/backend.env.example to {environment_file} and configure it")
    command = ["docker", "compose", "--project-name", f"quantnest-{mode}", "--env-file", str(environment_file), "-f", str(compose_file)]
    for profile in profiles:
        command += ["--profile", profile]
    return [*command, *arguments]


def compose_configuration(root, mode, *, profiles=()):
    """Read effective configuration privately; never print its resolved secrets."""
    result = run_tool(
        compose_command(root, mode, "config", "--format", "json", profiles=profiles),
        cwd=root, capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(result.stdout)


def running_application_services(root, mode):
    """Backups require a quiet database/media boundary, including worker processes."""
    result = run_tool(
        compose_command(root, mode, "--profile", "*", "ps", "--status", "running", "--services"),
        cwd=root, capture_output=True, text=True, timeout=30, check=True,
    )
    return sorted(set(result.stdout.split()) - set(DATA_SERVICES))
