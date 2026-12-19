"""HTTP entry points for model clients and profile management."""

import asyncio
from contextlib import asynccontextmanager, ExitStack, suppress
from functools import partial
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse
import httpx
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from .accounts import Accounts, forbidden
from .config import Settings, available_detectors
from .demo_models import selected_gateway
from .detectors import DetectorRuntime
from .errors import invalid
from .http_json import install_errors, read_json
from .managed_routes import ManagedRoutes
from .privacy import PrivacyEngine
from .preview import PrivacyPreview
from .profiles import ProfileStore
from .semantic import update_library
from .providers import ChatUpstream
from .runtime import MAXIMUM
from .service import GatewayService
from .storage.history import History
from .streaming import stream_response
from .storage.mappings import SessionMappings
from .storage.persistence import LIMIT, Persistence

Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=2**31 - 1)]
Timestamp = Annotated[int | None, Query(ge=0, le=2**63 - 1)]


def create_app(settings: Settings | None = None, *, data_dir: Path | None = None,
               transport: httpx.BaseTransport | None = None, authenticated: bool = True,
               auto_detectors: bool = False) -> FastAPI:
    store = ProfileStore(Path(data_dir), settings) if data_dir is not None else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with ExitStack() as stack:
            profiles = store
            if profiles is None:
                temp = stack.enter_context(TemporaryDirectory(prefix="privacygate-"))
                profiles = ProfileStore(Path(temp), settings)
            client = stack.enter_context(httpx.Client(transport=transport, trust_env=False, follow_redirects=False))
            privacy = PrivacyEngine.configured(client, profiles.gate2, profiles.gate3)
            accounts = Accounts(profiles) if authenticated else None
            runtime = DetectorRuntime(profiles, client) if auto_detectors else None
            if runtime:
                stack.callback(runtime.close)
            app.state.gateway = GatewayService(profiles, privacy, ChatUpstream(client), accounts, runtime)
            stack.callback(app.state.gateway.runtime.file.close)
            stack.callback(app.state.gateway.runtime.log, None, "gateway", "stopped")
            # Waiting completions must not exhaust the framework pool used by
            # management, authentication and human review.
            capacity = MAXIMUM["detect"] + MAXIMUM["upstream"] + MAXIMUM["queue"] + 16
            app.state.workers = stack.enter_context(ThreadPoolExecutor(max_workers=capacity))
            app.state.routes = ManagedRoutes(accounts) if accounts else None
            app.state.preview = PrivacyPreview()
            app.state.persistence = Persistence(accounts) if accounts else None

            def expire_history():
                if accounts:
                    for profile in profiles.list():
                        History(accounts, profile.id).prune()

            async def expire_debug_data():
                ticks = 0
                while True:
                    await asyncio.sleep(15)
                    app.state.gateway.debug.prune()
                    app.state.preview.prune()
                    if ticks % 240 == 0:
                        with suppress(sqlite3.Error, OSError):
                            await run_in_threadpool(expire_history)
                    ticks += 1

            cleaner = asyncio.create_task(expire_debug_data())
            try:
                yield
            finally:
                cleaner.cancel()
                with suppress(asyncio.CancelledError):
                    await cleaner

    async def authorize(request: Request):
        route = request.scope["route"].path
        if not authenticated or route in {"/health", "/auth/login", "/auth/register"}:
            return
        scope = "harness" if route.startswith(("/v1/", "/profiles/{profile_id}/v1/")) else "management"
        accounts = request.app.state.gateway.accounts
        identity = await run_in_threadpool(accounts.check, request.headers.get("authorization", ""), scope)
        requested = request.path_params.get("profile_id")
        if requested is not None and requested != identity["profile_id"]:
            raise forbidden()
        request.state.identity = identity

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(authorize)])
    install_errors(app)
    created = int(datetime.now(timezone.utc).timestamp())

    @app.exception_handler(OSError)
    @app.exception_handler(sqlite3.Error)
    async def storage_error(request: Request, error: Exception):
        key = getattr(request.state, "request_id", None)
        return JSONResponse(status_code=503, headers={"X-Request-ID": key} if key else {}, content={
            "error": {"message": "Local profile storage is unavailable.",
                      "type": "storage_error", "code": "storage_error"},
        })

    def profile_info(profile, *, details=False):
        info = {**profile.info(details=details), "effective_mapping_mode": SessionMappings.mode(profile)}
        if details:
            info["available_detectors"] = list(available_detectors(profile.routes))
        return info

    def owner(request: Request, selected=None):
        return request.state.identity["profile_id"] if authenticated else selected

    @app.get("/health")
    async def health():
        return JSONResponse({"status": "ok"}, headers={"X-PrivacyGate-Service": "1"})

    def model_list(gateway, profile_id=None):
        profile = gateway.profiles.get(profile_id, active=True)
        aliases = list(profile.routes)
        if authenticated and aliases and "default" not in aliases:
            aliases.insert(0, "default")
        return {"object": "list", "data": [
            {"id": alias, "object": "model", "created": created, "owned_by": "privacygate"}
            for alias in aliases
        ]}

    @app.get("/v1/models")
    def models(request: Request):
        return model_list(request.app.state.gateway, owner(request))

    @app.get("/profiles/{profile_id}/v1/models")
    def profile_models(profile_id: str, request: Request):
        return model_list(request.app.state.gateway, profile_id)

    async def process(request, profile_id=None):
        request.state.request_id = uuid4().hex
        body = await read_json(request)
        disconnected = Event()
        notices = []

        source = "Harness " + request.state.identity["id"][:8] if authenticated else "Harness"
        options = dict(profile_id=owner(request, profile_id), session_id=request.headers.get("x-privacygate-session"),
                       disconnected=disconnected, notices=notices, client=source,
                       file_edits=request.headers.get("x-privacygate-file-edits") == "1")
        gateway = request.app.state.gateway
        if isinstance(body, dict) and body.get("stream") is True:
            return await stream_response(request, lambda emit: gateway.complete(
                body, request.state.request_id, emit=emit, **options), disconnected, notices)

        async def watch_connection():
            while (await request.receive())["type"] != "http.disconnect":
                pass
            disconnected.set()

        watcher = asyncio.create_task(watch_connection())
        try:
            result, mapping_mode = await asyncio.get_running_loop().run_in_executor(
                request.app.state.workers, partial(gateway.complete, body, request.state.request_id, **options))
        finally:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
        return JSONResponse(result, headers={
            "X-Request-ID": request.state.request_id,
            "X-PrivacyGate-Mapping": mapping_mode,
            **({"X-PrivacyGate-Fallback": ",".join(notices)} if notices else {}),
        })

    @app.post("/v1/chat/completions")
    async def completions(request: Request):
        return await process(request)

    @app.post("/profiles/{profile_id}/v1/chat/completions")
    async def profile_completions(profile_id: str, request: Request):
        return await process(request, profile_id)

    @app.get("/admin/profiles")
    def profiles(request: Request):
        store = request.app.state.gateway.profiles
        if authenticated:
            profile = store.get(owner(request))
            return {"default_profile_id": profile.id, "profiles": [profile_info(profile)]}
        return {"default_profile_id": store.default_id, "profiles": [profile_info(profile) for profile in store.list()]}

    @app.post("/admin/profiles", status_code=201)
    async def create_profile(request: Request):
        if authenticated:
            raise forbidden()
        body = await read_json(request)
        profile = await run_in_threadpool(request.app.state.gateway.profiles.create, body)
        return profile_info(profile, details=True)

    @app.get("/admin/profiles/{profile_id}")
    def get_profile(profile_id: str, request: Request):
        return profile_info(request.app.state.gateway.profiles.get(profile_id), details=True)

    @app.patch("/admin/profiles/{profile_id}")
    async def update_profile(profile_id: str, request: Request):
        body = await read_json(request)
        if authenticated and (not isinstance(body, dict) or {"routes", "active_route", "semantic_library"} & body.keys()):
            raise invalid("Manage model routes through the authenticated account API.")
        profile = await run_in_threadpool(request.app.state.gateway.profiles.update, profile_id, body)
        return profile_info(profile, details=True)

    @app.get("/admin/audit")
    def audit(request: Request, limit: Limit = 200, offset: Offset = 0):
        store = request.app.state.gateway.profiles
        return {"events": store.db(owner(request, store.default_id)).events(limit=limit, offset=offset)}

    @app.get("/admin/profiles/{profile_id}/audit")
    def profile_audit(profile_id: str, request: Request, limit: Limit = 50, offset: Offset = 0,
                      model: str | None = None, action: str | None = None, since: Timestamp = None):
        db = request.app.state.gateway.profiles.db(profile_id)
        return {"events": db.events(limit=limit, offset=offset, model=model, action=action, since=since)}

    @app.get("/admin/profiles/{profile_id}/audit/{request_id}")
    def audit_event(profile_id: str, request_id: str, request: Request):
        return request.app.state.gateway.profiles.db(profile_id).event(request_id)

    @app.get("/admin/profiles/{profile_id}/sessions")
    def sessions(profile_id: str, request: Request, limit: Limit = 50, offset: Offset = 0):
        db = request.app.state.gateway.profiles.db(profile_id)
        return {"sessions": db.sessions(limit, offset)}

    @app.post("/admin/profiles/{profile_id}/sessions", status_code=201)
    async def create_session(profile_id: str, request: Request):
        body = await read_json(request)
        return await run_in_threadpool(request.app.state.gateway.create_session, profile_id, body)

    @app.get("/admin/profiles/{profile_id}/sessions/{session_id}/mappings")
    def mappings(profile_id: str, session_id: str, request: Request, limit: Limit = 50, offset: Offset = 0):
        return {"mappings": request.app.state.gateway.session_mappings(profile_id, session_id, limit, offset)}

    @app.get("/admin/profiles/{profile_id}/backup")
    def backup(profile_id: str, request: Request):
        temp = TemporaryDirectory(prefix="privacygate-backup-")
        try:
            path = request.app.state.gateway.profiles.backup(profile_id, Path(temp.name))
        except Exception:
            temp.cleanup()
            raise
        return FileResponse(path, filename=path.name, media_type="application/zip",
                            background=BackgroundTask(temp.cleanup))

    if authenticated:
        def history(request):
            return History(request.app.state.gateway.accounts, owner(request))

        @app.get("/account/runtime")
        def monitor(request: Request):
            return request.app.state.gateway.runtime.snapshot(owner(request))

        @app.put("/account/runtime")
        async def configure(request: Request):
            if not request.state.identity["is_admin"]:
                raise forbidden()
            await run_in_threadpool(request.app.state.gateway.runtime.configure, await read_json(request))
            return {"ok": True}

        @app.delete("/account/runtime/{key}")
        def cancel(key: str, request: Request):
            request.app.state.gateway.runtime.cancel(owner(request), key)
            return {"ok": True}

        @app.get("/account/history")
        def preferences(request: Request):
            return history(request).options()

        @app.put("/account/history")
        async def set_preferences(request: Request):
            store = history(request)
            data = await run_in_threadpool(store.options, await read_json(request))
            await run_in_threadpool(store.prune)
            return data

        @app.post("/account/history/remove")
        async def delete_selected(request: Request):
            keys = await read_json(request, 16384)
            if not isinstance(keys, list) or not 1 <= len(keys) <= 200 or not all(isinstance(k, str) for k in keys):
                raise invalid("Select up to 200 tasks.")
            await run_in_threadpool(history(request).delete_tasks, keys)
            return {"ok": True}

        @app.get("/account/history/{kind}")
        def recent(kind: str, request: Request, offset: Offset = 0):
            return {"items": history(request).rows(kind, offset)}

        @app.get("/account/history/{kind}/{key}")
        def item(kind: str, key: str, request: Request):
            return JSONResponse(history(request).read(kind, key), headers={"Cache-Control": "no-store"})

        @app.delete("/account/history/{kind}/{key}")
        def forget(kind: str, key: str, request: Request):
            history(request).delete(kind, key)
            return {"ok": True}

        @app.post("/auth/register", status_code=201)
        async def register(request: Request):
            body = await read_json(request, 4096)
            return await run_in_threadpool(request.app.state.gateway.accounts.register, body)

        @app.post("/auth/login")
        async def login(request: Request):
            body = await read_json(request, 4096)
            result = await run_in_threadpool(request.app.state.gateway.accounts.login, body)
            request.app.state.gateway.runtime.log(result["profile_id"], "account", "login")
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

        @app.post("/auth/logout")
        def logout(request: Request):
            identity = request.state.identity
            request.app.state.gateway.accounts.revoke(identity["username"], identity["id"], "management")
            request.app.state.gateway.runtime.log(owner(request), "account", "logout")
            request.app.state.preview.clear(identity["id"])
            return {"ok": True}

        @app.put("/account/password")
        async def change_password(request: Request):
            body = await read_json(request, 4096)
            return await run_in_threadpool(request.app.state.gateway.accounts.change_password,
                                           request.state.identity, body)

        @app.get("/account/export")
        @app.get("/account/backup")
        def export_account(request: Request):
            result = request.app.state.persistence.export(owner(request), backup=request.url.path.endswith("/backup"))
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

        @app.post("/account/import")
        async def import_account(request: Request):
            body = await read_json(request, LIMIT)
            result = await run_in_threadpool(request.app.state.persistence.restore, owner(request), body)
            request.app.state.preview.clear(request.state.identity["id"])
            return result

        @app.get("/admin/accounts")
        def members(request: Request):
            return {"accounts": request.app.state.gateway.accounts.members(request.state.identity)}

        @app.post("/admin/accounts")
        async def manage_member(request: Request):
            body = await read_json(request, 4096)
            return await run_in_threadpool(request.app.state.gateway.accounts.manage, request.state.identity, body)

        @app.get("/account/avatar")
        def get_avatar(request: Request):
            result = request.app.state.gateway.profiles.avatar(owner(request))
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

        @app.put("/account/avatar")
        async def put_avatar(request: Request):
            body = await read_json(request, 360000)
            result = await run_in_threadpool(request.app.state.gateway.profiles.save_avatar, owner(request), body)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

        @app.get("/account/debug")
        def debug_status(request: Request):
            return request.app.state.gateway.debug.settings(owner(request))

        @app.put("/account/debug")
        async def set_debug(request: Request):
            body = await read_json(request, 4096)
            if not isinstance(body, dict) or body.keys() != {"enabled"} or type(body["enabled"]) is not bool:
                raise invalid("Supply a boolean debug capture setting.")
            return request.app.state.gateway.debug.settings(owner(request), body["enabled"])

        @app.get("/account/debug/{request_id}")
        def debug_trace(request_id: str, request: Request):
            record = request.app.state.gateway.debug.get(owner(request), request_id)
            return JSONResponse(record, headers={"Cache-Control": "no-store"})

        @app.get("/account/debug/{request_id}/result")
        def export_result(request_id: str, request: Request):
            record = request.app.state.gateway.debug.get(owner(request), request_id, export=True)
            return JSONResponse(record, headers={"Cache-Control": "no-store"})

        @app.get("/account/reviews")
        async def pending_reviews(request: Request):
            reviews = request.app.state.gateway.reviews.pending(owner(request))
            return JSONResponse({"reviews": reviews}, headers={"Cache-Control": "no-store"})

        @app.post("/account/reviews/{request_id}")
        async def resolve_review(request_id: str, request: Request):
            body = await read_json(request, 4096)
            return request.app.state.gateway.reviews.resolve(owner(request), request_id, body)

        @app.post("/account/preview/{direction}")
        async def preview(direction: str, request: Request):
            preview_service = request.app.state.preview
            operation = {"send": preview_service.send, "receive": preview_service.receive}.get(direction)
            if operation is None:
                raise invalid("Unknown preview direction.")
            body = await read_json(request, 65536)

            def run_preview():
                gateway = request.app.state.gateway
                with gateway.runtime.job(owner(request), uuid4().hex, "Preview") as job:
                    data = operation(gateway, request.state.identity, body)
                    job.meta["hits"] = data.get("hits", {})
                    job.action = data.get("action", "completed")
                    return data

            result = await asyncio.get_running_loop().run_in_executor(request.app.state.workers, run_preview)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

        @app.get("/account/routes")
        def routes(request: Request):
            profile = request.app.state.gateway.profiles.get(owner(request))
            return {"active_route": profile.active_route, "routes": [
                ManagedRoutes.summary(alias, profile.route(alias)) for alias in profile.routes
            ]}

        @app.get("/account/semantic")
        def semantic_library(request: Request):
            store = request.app.state.gateway.profiles
            return store.get(owner(request)).semantic_library.items()

        @app.post("/account/semantic/{kind}", status_code=201)
        async def add_semantic_entry(kind: str, request: Request):
            body = await read_json(request)
            return await run_in_threadpool(update_library, request.app.state.gateway.profiles,
                                           owner(request), kind, "POST", body=body)

        @app.put("/account/semantic/{kind}/{key}")
        @app.delete("/account/semantic/{kind}/{key}")
        async def change_semantic_entry(kind: str, key: str, request: Request):
            body = await read_json(request) if request.method == "PUT" else None
            return await run_in_threadpool(update_library, request.app.state.gateway.profiles,
                                           owner(request), kind, request.method, key, body)

        @app.put("/account/routes/{alias:path}")
        async def save_route(alias: str, request: Request):
            body = await read_json(request)
            result = await run_in_threadpool(request.app.state.routes.update, owner(request), alias, body)
            request.app.state.gateway.runtime.log(owner(request), "routes", "route_updated")
            return result

        @app.delete("/account/routes/{alias:path}")
        def remove_route(alias: str, request: Request):
            return request.app.state.routes.remove(owner(request), alias)

        @app.post("/account/active-route")
        async def activate_route(request: Request):
            body = await read_json(request)
            return await run_in_threadpool(request.app.state.routes.activate, owner(request), body)

        @app.post("/account/warmup")
        async def warmup(request: Request):
            gateway = request.app.state.gateway
            profile = gateway.profiles.get(owner(request), active=True)
            alias = profile.resolve_alias("default")
            route = profile.route(alias)
            gateway = selected_gateway(gateway, profile)
            if gateway.detectors is not None:
                def ensure():
                    with gateway.runtime.job(owner(request), uuid4().hex, "Warmup"):
                        gateway.detectors.ensure(route)
                await asyncio.get_running_loop().run_in_executor(request.app.state.workers, ensure)
            return {"alias": alias, "auto_detectors": gateway.detectors is not None,
                    "detector_models": profile.detector_models}

        @app.get("/account/tokens")
        def tokens(request: Request):
            return {"tokens": request.app.state.gateway.accounts.list_tokens(request.state.identity["username"])}

        @app.post("/account/tokens", status_code=201)
        async def create_token(request: Request):
            body = await read_json(request, 4096)
            if (not isinstance(body, dict) or body.keys() != {"label"} or not isinstance(body["label"], str)
                    or not 1 <= len(body["label"].strip()) <= 80):
                raise invalid("Supply a token label of 1–80 characters.")
            result = await run_in_threadpool(request.app.state.gateway.accounts.issue,
                                             request.state.identity["username"], "harness", body["label"].strip())
            return JSONResponse(result, status_code=201, headers={"Cache-Control": "no-store"})

        @app.delete("/account/tokens/{token_id}")
        def revoke_token(token_id: str, request: Request):
            request.app.state.gateway.accounts.revoke(request.state.identity["username"], token_id, "harness")
            return {"ok": True}

    return app
