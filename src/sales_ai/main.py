"""FastAPI app: webhooks, Slack events, approval REST mirror, MCP over Streamable HTTP."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from sales_ai.admin import build_admin_router, check_admin_auth
from sales_ai.approvals import queue
from sales_ai.config import Settings, Workspace
from sales_ai.db.models import ApprovalItem, WebhookEvent
from sales_ai.db.session import init_db, make_engine, make_sessionmaker
from sales_ai.deps import Deps
from sales_ai.integrations.close_client import HttpCloseClient, verify_close_webhook
from sales_ai.integrations.fathom_client import HttpFathomClient, verify_fathom_webhook
from sales_ai.integrations.llm_client import make_llm_client
from sales_ai.schemas.approvals import ApprovalOut, DecideRequest
from sales_ai.schemas.webhooks import CloseWebhook, FathomMeeting

log = logging.getLogger(__name__)


async def build_deps(settings: Settings | None = None) -> Deps:
    from slack_sdk.web.async_client import AsyncWebClient

    settings = settings or Settings()
    ws = Workspace(settings.workspace_dir)
    ws.validate()
    engine = make_engine(settings.database_url)
    await init_db(engine)
    return Deps(settings=settings, ws=ws, sessions=make_sessionmaker(engine),
                close=HttpCloseClient(settings.close_api_key),
                fathom=HttpFathomClient(settings.fathom_api_key), llm=make_llm_client(settings),
                slack=AsyncWebClient(token=settings.slack_bot_token))


async def _first_delivery(deps: Deps, provider: str, event_id: str) -> bool:
    async with deps.sessions() as s:
        s.add(WebhookEvent(provider=provider, event_id=event_id))
        try:
            await s.commit()
            return True
        except IntegrityError:
            return False


def create_app(deps: Deps | None = None, run_scheduler: bool = True) -> FastAPI:
    from slack_bolt.adapter.fastapi.async_handler import AsyncSlackRequestHandler

    from sales_ai import scheduler
    from sales_ai.integrations.slack_app import build_slack_app
    from sales_ai.mcp_server.server import build_mcp
    from sales_ai.workflows.no_show import handle_close_event
    from sales_ai.workflows.post_call import handle_fathom_recording

    state: dict = {}

    def _refresh_slack(d: Deps) -> None:
        if d.settings.slack_bot_token.removeprefix("xoxb-") and d.settings.slack_signing_secret:
            bolt = build_slack_app(d)
            state["bolt"] = bolt
            state["slack"] = AsyncSlackRequestHandler(bolt)
        else:
            state["bolt"] = None
            state["slack"] = None

    def reload_runtime() -> None:
        """Hot-reload Settings and HTTP/Slack clients after `.env` changes in `/admin`."""
        if deps is not None:
            return  # test-injected fakes stay intact
        from slack_sdk.web.async_client import AsyncWebClient

        d: Deps = state["deps"]
        s = Settings()
        d.settings = s
        d.close = HttpCloseClient(s.close_api_key)
        d.fathom = HttpFathomClient(s.fathom_api_key)
        d.llm = make_llm_client(s)
        d.slack = AsyncWebClient(token=s.slack_bot_token)
        d.ws.reload()
        _refresh_slack(d)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        d = deps or await build_deps()
        state["deps"] = d
        _refresh_slack(d)
        mcp = build_mcp(d)
        app.mount("/mcp", mcp.streamable_http_app(streamable_http_path="/"))
        tasks = []
        if run_scheduler:
            tasks.append(asyncio.create_task(scheduler.run_forever(d)))
        if state.get("bolt") and d.settings.slack_app_token.removeprefix("xapp-"):
            from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

            socket = AsyncSocketModeHandler(state["bolt"], d.settings.slack_app_token)
            tasks.append(asyncio.create_task(socket.start_async()))
        async with mcp.session_manager.run():
            yield
        for t in tasks:
            t.cancel()

    app = FastAPI(title="Sales AI", lifespan=lifespan)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
        )
        return resp

    app.include_router(build_admin_router(lambda: state["deps"], reload_runtime))

    @app.get("/")
    async def root() -> RedirectResponse:
        return RedirectResponse("/admin", status_code=302)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post("/webhooks/close")
    async def close_webhook(request: Request) -> dict:
        d: Deps = state["deps"]
        raw = await request.body()
        if not verify_close_webhook(d.settings.close_webhook_secret,
                                    request.headers.get("close-sig-timestamp", ""), raw,
                                    request.headers.get("close-sig-hash", "")):
            raise HTTPException(401, "bad signature")
        hook = CloseWebhook.model_validate_json(raw)
        if not await _first_delivery(d, "close", hook.event.id):
            return {"status": "duplicate"}
        await handle_close_event(d, hook.event)
        return {"status": "ok"}

    @app.post("/webhooks/fathom")
    async def fathom_webhook(request: Request) -> dict:
        d: Deps = state["deps"]
        raw = await request.body()
        h = request.headers
        if not verify_fathom_webhook(d.settings.fathom_webhook_secret, h.get("webhook-id", ""),
                                     h.get("webhook-timestamp", ""), raw,
                                     h.get("webhook-signature", "")):
            raise HTTPException(401, "bad signature")
        if not await _first_delivery(d, "fathom", h["webhook-id"]):
            return {"status": "duplicate"}
        card = await handle_fathom_recording(d, FathomMeeting.model_validate_json(raw))
        return {"status": "ok", "call_card_id": card.id if card else None}

    @app.post("/slack/events")
    async def slack_events(request: Request):
        if state.get("slack") is None:
            raise HTTPException(503, "Slack not configured")
        return await state["slack"].handle(request)

    @app.get("/approvals")
    async def list_approvals(request: Request, status: str = "pending") -> list[ApprovalOut]:
        check_admin_auth(request, state["deps"].settings.admin_password, allow_empty=True)
        async with state["deps"].sessions() as s:
            items = (await s.scalars(select(ApprovalItem).where(ApprovalItem.status == status)
                                     .order_by(ApprovalItem.created_at))).all()
        return [ApprovalOut.model_validate(i) for i in items]

    @app.post("/approvals/{item_id}/decide")
    async def decide(item_id: str, req: DecideRequest, request: Request) -> ApprovalOut:
        check_admin_auth(request, state["deps"].settings.admin_password, allow_empty=True)
        try:
            item = await queue.decide(state["deps"], item_id, req.decision, req.actor,
                                      req.edited_subject, req.edited_body)
        except queue.NotFoundError:
            raise HTTPException(404, "not found") from None
        except queue.ForbiddenApproverError:
            raise HTTPException(403, "actor may not approve this item") from None
        except queue.AlreadyDecidedError:
            raise HTTPException(409, "already decided") from None
        return ApprovalOut.model_validate(item)

    return app
