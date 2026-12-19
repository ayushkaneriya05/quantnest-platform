"""Report deployment health without printing environment values or credentials."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

from compose_config import DEPLOYMENT_MODES, DEVELOPMENT_PROFILES, compose_command, compose_configuration

READINESS_CHECKS = ("compose_valid", "services_ready", "application_checks", "runtime_writable", "worker_checks", "task_workers")


def service_status(root, mode, profiles=(), *, required=None):
    command = compose_command(root, mode, profiles=profiles)
    if required is None:
        required = set(compose_configuration(root, mode, profiles=profiles)["services"])
    result = subprocess.run(
        [*command, "ps", "--all", "--format", "json"],
        cwd=root, capture_output=True, text=True, timeout=20, check=True,
    )
    rows = json.loads(result.stdout) if result.stdout.strip().startswith("[") else [
        json.loads(line) for line in result.stdout.splitlines() if line
    ]
    services = [{key: row.get(key) for key in ("Service", "State", "Health")} for row in rows]
    missing = sorted(required - {row["Service"] for row in services})
    ready = not missing and all(
        row["State"] == "running" and row["Health"] not in {"unhealthy", "starting"}
        for row in services if row["Service"] in required
    )
    return {"services": services, "missing_services": missing, "services_ready": ready}


def diagnose(root, mode, *, profiles=()):
    """Share the same read-only checks with the one-command Development launcher."""
    root = Path(root).resolve()
    command = compose_command(root, mode, profiles=profiles)
    services = compose_configuration(root, mode, profiles=profiles)["services"]
    worker_services = [name for name in ("background", "compute", "research-worker", "live-worker") if name in services]
    expected_queues = {}
    for name in worker_services:
        cmd = services[name]["command"]
        queues = next(value.removeprefix("--queues=") for value in cmd if value.startswith("--queues=")).split(",")
        host_prefix = next(
            (value.removeprefix("--hostname=").split("@", 1)[0] for value in cmd if value.startswith("--hostname=")),
            name,
        )
        expected_queues[host_prefix] = queues
    # A running container can still contain a Celery process that is failing to
    # initialize. This is an operator check, not a periodic hot-path probe.
    task_probe = f"""
from backend.celery import app
workers = app.control.inspect(timeout=5).active_queues() or {{}}
expected = {expected_queues!r}
for prefix, required in expected.items():
    observed = [{{queue['name'] for queue in queues}}
                for name, queues in workers.items() if name.startswith(prefix + '@')]
    assert any(set(required) <= queues for queues in observed), prefix + ' is not consuming its configured queues'
"""

    timed_out = []
    django_probe_timeout = 90 if mode == "development" else 45

    def probe(name, *arguments, capture_output=False, timeout=45):
        try:
            return subprocess.run(
                [*command, *arguments], cwd=root,
                stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            timed_out.append(name)
            return None

    def check(name, *arguments, timeout=45):
        result = probe(name, *arguments, timeout=timeout)
        return result is not None and result.returncode == 0

    health_args = ["exec", "-T", "api", "python", "manage.py", "deployment_health", "--require-mode", mode, "--metrics"]
    if "feed" not in services:
        health_args.append("--skip-feed")

    # Check the mounted volume as the service user without touching the active lock.
    runtime_probe = """
import os
from pathlib import Path
directory = Path(os.environ['QUANTNEST_RUNTIME_DIR'])
lock = directory / 'execution.lock'
if not (os.access(directory, os.W_OK | os.X_OK) and lock.is_file() and os.access(lock, os.R_OK | os.W_OK)):
    raise SystemExit(1)
"""
    report = {
        "disk_free_bytes": shutil.disk_usage(root).free,
        "compose_valid": True,
        "application_checks": check(
            "application_checks", "exec", "-T", "api", "python", "manage.py", "check",
            *(["--deploy", "--fail-level", "WARNING"] if mode != "development" else []),
            timeout=django_probe_timeout,
        ),
        "runtime_writable": check("runtime_writable", "exec", "-T", "execution", "python", "-c", runtime_probe),
        "task_workers": check("task_workers", "exec", "-T", "api", "python", "-c", task_probe),
    }
    result = probe("worker_checks", *health_args, capture_output=True, timeout=django_probe_timeout)
    metrics = {}
    if result is not None and result.returncode == 0:
        try:
            payload = json.loads(result.stdout.strip().splitlines()[-1])
            if isinstance(payload, dict):
                metrics = payload
        except (IndexError, json.JSONDecodeError):
            pass
    report["worker_checks"] = metrics.get("readiness_ok") == 1
    # Provider login is interactive and can happen after a successful first boot.
    if "feed" in services:
        for key in ("market_data_connected", "market_data_subscribed_symbols",
                    "market_data_rejected_symbols", "market_data_history_pending_symbols"):
            report[key] = metrics.get(key)
    # Sample container health last so the report reflects startup progress during probes.
    try:
        report.update(service_status(root, mode, profiles, required=set(services)))
    except subprocess.TimeoutExpired:
        timed_out.append("services_ready")
        report.update(services=[], missing_services=[], services_ready=False)
    if timed_out:
        report["timed_out_checks"] = timed_out
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--mode", choices=DEPLOYMENT_MODES, required=True)
    parser.add_argument("--profile", choices=DEVELOPMENT_PROFILES, action="append", default=[])
    args = parser.parse_args()
    if args.profile and args.mode != "development":
        parser.error("--profile belongs only to development")
    report = diagnose(args.root, args.mode, profiles=args.profile)
    print(json.dumps(report, indent=2))
    if not all(report[key] for key in READINESS_CHECKS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
