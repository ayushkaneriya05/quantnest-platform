import asyncio
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .providers import ResearchError, create_provider
from .schemas import ResearchRequest, WebResearchRequest
from .workflow import research_events

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 1_000_000


class MaxBodySizeMiddleware:
    """Reject oversized payloads before FastAPI/Pydantic buffers and parses JSON."""

    def __init__(self, app, max_bytes: int = MAX_BODY_BYTES):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        for key, value in scope.get("headers", []):
            if key.lower() == b"content-length":
                try:
                    if int(value) > self.max_bytes:
                        response = JSONResponse({"detail": "Request payload is too large."}, status_code=413)
                        await response(scope, receive, send)
                        return
                except ValueError:
                    pass
        received = 0
        exceeded = False

        async def guarded_receive():
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    exceeded = True
                    raise HTTPException(413, "Request payload is too large.")
            return message

        try:
            await self.app(scope, guarded_receive, send)
        except HTTPException as exc:
            if exceeded or exc.status_code == 413:
                response = JSONResponse({"detail": "Request payload is too large."}, status_code=413)
                await response(scope, receive, send)
                return
            raise


@asynccontextmanager
async def lifespan(app):
    if not os.environ.get("RESEARCH_SERVICE_TOKEN"):
        raise RuntimeError("RESEARCH_SERVICE_TOKEN is required.")
    max_concurrent = max(1, int(os.environ.get("RESEARCH_MAX_CONCURRENT", "8")))
    app.state.slots = asyncio.Semaphore(max_concurrent)
    # Separate slots avoid deadlock when active conversations request web evidence.
    app.state.web_slots = asyncio.Semaphore(max_concurrent)
    app.state.provider = create_provider()
    try:
        yield
    finally:
        await app.state.provider.close()


app = FastAPI(title="QuantNest Research Service", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(MaxBodySizeMiddleware, max_bytes=MAX_BODY_BYTES)


@app.get("/health")
async def health():
    return {"status": "healthy"}


@app.post("/research")
async def research(
    payload: ResearchRequest,
    request: Request,
    x_research_service_token: str = Header(default=""),
):
    secret = os.environ.get("RESEARCH_SERVICE_TOKEN", "")
    if not secret or not hmac.compare_digest(secret, x_research_service_token):
        raise HTTPException(403, "Invalid research service credentials.")
    if len(json.dumps(payload.model_dump()).encode()) > 1000000:
        raise HTTPException(413, "Research context is too large.")

    async def stream():
        queue = asyncio.Queue()

        async def produce():
            started = time.monotonic()
            try:
                remaining = payload.deadline - time.time()
                if remaining <= 0:
                    raise TimeoutError
                async with asyncio.timeout(remaining), request.app.state.slots:
                    logger.info(
                        "Research admitted model=%s wait_ms=%d tools=%d context_chars=%d",
                        request.app.state.provider.model,
                        (time.monotonic() - started) * 1000,
                        len(payload.tools),
                        len(json.dumps(payload.context)),
                    )
                    async for event in research_events(payload, request.app.state.provider):
                        await queue.put(event)
            except TimeoutError:
                await queue.put(
                    {
                        "type": "error",
                        "message": "Research exceeded its deadline. Narrow your request and retry.",
                    }
                )
            except ResearchError as exc:
                await queue.put({"type": "error", "message": str(exc)})
            except Exception as exc:
                logger.exception("Research service failed category=%s", type(exc).__name__)
                await queue.put(
                    {
                        "type": "error",
                        "message": "The research service could not finish. Check the provider credentials and service logs.",
                    }
                )
            finally:
                await queue.put(None)

        task = asyncio.create_task(produce())
        try:
            while not await request.is_disconnected():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    event = {"type": "heartbeat"}
                if event is None:
                    break
                yield json.dumps(event, allow_nan=False) + "\n"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )


@app.post('/web-research')
async def web_research(payload: WebResearchRequest, request: Request, x_research_service_token: str = Header(default='')):
    secret = os.environ.get('RESEARCH_SERVICE_TOKEN', '')
    if not secret or not hmac.compare_digest(secret, x_research_service_token):
        raise HTTPException(403, 'Invalid research service credentials.')
    if len(json.dumps(payload.model_dump()).encode()) > 1000000:
        raise HTTPException(413, 'Web research request is too large.')
    try:
        async with asyncio.timeout(120), request.app.state.web_slots:
            return await request.app.state.provider.web_research(payload.query, payload.urls)
    except Exception as exc:
        logger.exception('Web research failed category=%s', type(exc).__name__)
        detail = str(exc) if isinstance(exc, ResearchError) else 'The configured provider could not retrieve grounded web evidence.'
        raise HTTPException(502, detail) from exc
