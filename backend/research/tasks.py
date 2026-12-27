import json
import logging
import time

import httpx
from celery import shared_task
from common.enums import NotificationType
from django.conf import settings
from django.utils import timezone
from notifications.services import NotificationService

from .context import service_payload
from .models import ACTIVE_RUN_STATUSES, ResearchRun
from .services import complete_run, update_active_run
from .tool_registry import execute_tool

logger = logging.getLogger(__name__)


@shared_task(name="research.expire_runs")
def expire_runs():
    from datetime import timedelta

    from django.db.models import Q

    now = timezone.now()
    running_cutoff = now - timedelta(seconds=settings.RESEARCH_TIMEOUT_SECONDS + 60)
    queued_cutoff = now - timedelta(minutes=30)
    stale = ResearchRun.objects.filter(
        Q(status=ResearchRun.Status.RUNNING, started_at__lt=running_cutoff)
        | Q(status=ResearchRun.Status.PENDING, created_at__lt=queued_cutoff)
    ).values_list("pk", flat=True)
    for run_id in list(stale[:100]):
        failed = update_active_run(
            run_id,
            status=ResearchRun.Status.FAILED,
            progress_message="Research deadline exceeded",
            error_message="The research worker did not finish within its deadline. Retry the request.",
            completed_at=now,
        )
        if failed:
            NotificationService.notify(
                user_id=failed.user_id,
                title="Research interrupted",
                type=NotificationType.WARNING,
                message=failed.error_message,
                data={"module": "research", "research_session_id": failed.session_id},
                dedupe_key=f"research:{failed.pk}:failed",
            )


@shared_task(
    name="research.start_research",
    soft_time_limit=settings.RESEARCH_TIMEOUT_SECONDS + 10,
    time_limit=settings.RESEARCH_TIMEOUT_SECONDS + 30,
)
def start_research(run_id):
    # Duplicate delivery must not issue another paid request. Beat expires interrupted jobs.
    current = ResearchRun.objects.filter(pk=run_id).first()
    if not current or current.status != ResearchRun.Status.PENDING:
        return
    run = update_active_run(
        run_id,
        expected_status=ResearchRun.Status.PENDING,
        status=ResearchRun.Status.RUNNING,
        started_at=timezone.now(),
        progress_message="Preparing research context",
    )
    if not run:
        return
    try:
        if run.mode == "SCREEN":
            # Deterministic screener keeps its compact comparison editor, lowered
            # through the same compiler as AI's nested market conditions.
            from .evaluation import market_rows
            from .validation import screen_configuration
            config = screen_configuration(run.request['screen'])
            from .services import update_active_run as update
            data = market_rows(run, config, charts=not bool(run.request.get('stock_universe')), screen=True)
            from django.db import transaction

            from .evidence import store_evidence
            with transaction.atomic():
                locked = ResearchRun.objects.select_for_update().get(pk=run.pk)
                if locked.status != ResearchRun.Status.RUNNING:
                    return run_id
                evidence = store_evidence(locked, {'tool': 'analyze_market', 'data': data, 'evidence_id': 'E1',
                    'source_run_id': run.pk, 'source_as_of': run.as_of.isoformat()})
                update(run.pk, evidence=[evidence])
            result = {
                "answer": f"{evidence['data']['matched']} instruments matched. {evidence['data']['excluded_count']} were excluded.",
                "evidence_ids": [evidence["evidence_id"]],
                "next_steps": [],
                "limitations": [],
                "draft_evidence_id": None,
            }
            usage = {}
        else:
            if not settings.RESEARCH_SERVICE_TOKEN:
                raise ValueError("Configure the private research service before using the AI assistant.")
            previous_screen = ResearchRun.objects.filter(
                pk=run.request.get("source_run_id"), user_id=run.user_id, status="COMPLETED"
            ).first()
            previous_screen = (
                previous_screen
                or run.session.runs.filter(mode="SCREEN", status=ResearchRun.Status.COMPLETED).order_by("-id").first()
            )
            if run.request.get("refresh"):
                previous_screen = None
            selected = set(run.request["instrument_ids"])
            if previous_screen and selected and selected <= set(previous_screen.request["instrument_ids"]):
                source = next((item for item in previous_screen.evidence if item["tool"] == "analyze_market"), None)
                if source:
                    from django.db import transaction

                    from .evidence import hydrate_evidence, store_evidence
                    hydrated = hydrate_evidence(source, instrument_ids=selected)
                    data = hydrated['data']
                    selected_rows = [row for row in data.get('rows', []) if row['instrument_id'] in selected]
                    rows = [row for row in selected_rows if 'unavailable_reason' not in row]
                    excluded = [row for row in data.get('excluded', []) if row['instrument_id'] in selected]
                    excluded += [{'instrument_id': row['instrument_id'], 'symbol': row['symbol'],
                                  'reason': row['unavailable_reason']} for row in selected_rows if 'unavailable_reason' in row]
                    with transaction.atomic():
                        locked = ResearchRun.objects.select_for_update().get(pk=run_id)
                        if locked.status != ResearchRun.Status.RUNNING:
                            return run_id
                        evidence = store_evidence(locked, {
                            'tool': source['tool'], 'evidence_id': 'E1',
                            'source_run_id': previous_screen.pk,
                            'source_as_of': source.get('source_as_of', previous_screen.as_of.isoformat()),
                            'data': {**data, 'rows': rows, 'excluded': excluded, 'excluded_count': len(excluded),
                                     'screen_results': False, 'unavailable_rows': False,
                                     'total': len(selected), 'evaluated': len(rows),
                                     'matched': sum(bool(row['matched']) for row in rows)},
                        })
                        run = update_active_run(run_id, evidence=[evidence])
                    if not run:
                        return run_id
            if run.request.get("execution_evidence"):
                execute_tool(run, "get_execution_review", {})
                run.refresh_from_db()
            payload = service_payload(run)
            deadline = time.monotonic() + max(0, payload["deadline"] - time.time())
            result, usage, partial, last_partial_db, last_cancel_check = None, {}, '', 0.0, 0.0
            from .services import publish_run_delta
            with httpx.Client(timeout=httpx.Timeout(settings.RESEARCH_TIMEOUT_SECONDS, connect=10)) as client:
                with client.stream(
                    "POST",
                    f"{settings.RESEARCH_SERVICE_URL.rstrip('/')}/research",
                    json=payload,
                    headers={"X-Research-Service-Token": settings.RESEARCH_SERVICE_TOKEN},
                ) as response:
                    if response.status_code != 200:
                        response.read()
                        if response.status_code == 422:
                            # Report field errors without exposing the prompt or signed run token.
                            details = "; ".join(
                                f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
                                for error in response.json()["detail"]
                            )
                            raise ValueError(f"Research service rejected its request (HTTP 422): {details}")
                        raise ValueError(
                            f"Research service could not start (HTTP {response.status_code}). Check its configuration."
                        )
                    for line in response.iter_lines():
                        now_mono = time.monotonic()
                        if now_mono > deadline:
                            raise TimeoutError("Research exceeded its ten-minute deadline.")
                        if now_mono - last_cancel_check >= 1.0:
                            last_cancel_check = now_mono
                            if not ResearchRun.objects.filter(pk=run_id, status__in=ACTIVE_RUN_STATUSES).exists():
                                return run_id
                        if not line:
                            continue
                        event = json.loads(line)
                        if event["type"] == "progress":
                            update_active_run(run_id, progress_message=str(event["message"])[:255])
                        elif event["type"] == "usage":
                            usage = event.get("usage", {})
                            update_active_run(run_id, usage=usage)
                        elif event['type'] == 'answer':
                            new_text = str(event['text'])
                            delta = new_text[len(partial):] if new_text.startswith(partial) else new_text
                            partial = new_text
                            if delta:
                                publish_run_delta(run, delta)
                            if now_mono - last_partial_db >= 2.0:
                                update_active_run(run_id, partial_answer=partial)
                                last_partial_db = now_mono
                        elif event["type"] == "result":
                            result, usage = event["result"], event.get("usage", {})
                        elif event["type"] == "error":
                            raise ValueError(event["message"])
        completed = complete_run(run_id, result, usage)
        if completed:
            logger.info("Research completed run=%s tools=%s usage=%s", run.pk, completed.tool_attempts, usage)
            NotificationService.notify(
                user_id=run.user_id,
                title="Research complete",
                message=run.session.title,
                data={"module": "research", "research_session_id": run.session_id, "research_run_id": run.pk},
                dedupe_key=f"research:{run.pk}:completed",
            )
    except Exception as exc:
        logger.exception("Research run %s failed", run_id)
        failed = update_active_run(
            run_id,
            status=ResearchRun.Status.FAILED,
            progress_message="Research failed",
            error_message=str(exc)[:2000],
            completed_at=timezone.now(),
        )
        if failed:
            NotificationService.notify(
                user_id=failed.user_id,
                title="Research failed",
                message=failed.error_message,
                type=NotificationType.WARNING,
                data={"module": "research", "research_session_id": failed.session_id},
                dedupe_key=f"research:{failed.pk}:failed",
            )
    return run_id
