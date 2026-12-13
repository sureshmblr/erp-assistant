"""FastAPI web app: login via the ERP, chat, fixed reports, saved questions, uploads."""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .adapters import ERPAdapter, ERPAuthError, ERPError, ERPPermissionError, create_adapter
from .agent import Assistant, ConversationTooLong
from .config import DATA_DIR, Settings, load_json_config
from .reports import REPORTS, ReportContext, available_reports
from .roles import profiles_for
from .sessions import AppSession, SessionStore
from .storage import MAX_UPLOAD_BYTES, REFDATA_KINDS, Storage

log = logging.getLogger("app")
STATIC_DIR = Path(__file__).parent / "static"
COOKIE = "ea_sid"
EXCEL_EXT = (".xlsx", ".xlsm")


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=500)


class ChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    conversation_id: str | None = None


class SavedBody(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=1, max_length=4000)


class RunReportBody(BaseModel):
    params: dict = {}


class LoginLimiter:
    """At most `limit` failed logins per username+IP in `window` seconds."""

    def __init__(self, limit: int = 5, window: int = 600):
        self.limit, self.window = limit, window
        self.failures: dict[str, deque] = defaultdict(deque)

    def blocked(self, key: str) -> bool:
        q = self.failures[key]
        while q and time.time() - q[0] > self.window:
            q.popleft()
        return len(q) >= self.limit

    def fail(self, key: str):
        self.failures[key].append(time.time())

    def reset(self, key: str):
        self.failures.pop(key, None)


def create_app(settings: Settings | None = None, adapter: ERPAdapter | None = None,
               storage: Storage | None = None, assistant: Assistant | None = None) -> FastAPI:
    settings = settings or Settings()
    adapter = adapter or create_adapter(settings)
    storage = storage or Storage(DATA_DIR)
    assistant = assistant or Assistant(settings, adapter, storage)
    sessions = SessionStore(settings.session_idle_minutes)
    limiter = LoginLimiter()

    app = FastAPI(title="ERP Assistant", docs_url=None, redoc_url=None)
    app.state.sessions = sessions

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                                "connect-src 'self'; frame-ancestors 'none'")
        return resp

    @app.exception_handler(ERPAuthError)
    async def _auth_err(request: Request, exc: ERPAuthError):
        sid = request.cookies.get(COOKIE)
        if sid:
            s = await sessions.remove(sid)
            if s:
                await adapter.logout(s.erp)
        resp = JSONResponse({"detail": str(exc)}, status_code=401)
        resp.delete_cookie(COOKIE)
        return resp

    @app.exception_handler(ERPPermissionError)
    async def _perm_err(request: Request, exc: ERPPermissionError):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(ERPError)
    async def _erp_err(request: Request, exc: ERPError):
        return JSONResponse({"detail": str(exc)}, status_code=502)

    # ------------------------------------------------------------ dependencies
    def current(request: Request) -> AppSession:
        s = sessions.get(request.cookies.get(COOKIE))
        if not s:
            raise HTTPException(401, "Please log in.")
        if request.method not in ("GET", "HEAD") and request.headers.get("X-CSRF-Token") != s.csrf_token:
            raise HTTPException(403, "Invalid request token. Reload the page.")
        return s

    def me_payload(s: AppSession) -> dict:
        p = s.erp.profile
        info = profiles_for(p.roles, s.is_admin)
        return {
            "user_id": p.user_id, "full_name": p.full_name, "roles": p.roles, "is_admin": s.is_admin,
            "profiles": info["labels"], "starters": info["starters"], "csrf_token": s.csrf_token,
            "erp": adapter.display_name,
            "reports": [r.as_dict() for r in available_reports(p.roles, s.is_admin, settings.erp_type)],
        }

    # ------------------------------------------------------------ auth
    @app.post("/api/login")
    async def login(body: LoginBody, request: Request, response: Response):
        key = f"{body.username.lower()}|{request.client.host if request.client else ''}"
        if limiter.blocked(key):
            raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")
        try:
            erp = await adapter.login(body.username.strip(), body.password)
        except ERPAuthError:
            limiter.fail(key)
            raise HTTPException(401, "Login failed. Check your ERPNext email and password.")
        limiter.reset(key)
        is_admin = bool(set(settings.admin_roles) & set(erp.profile.roles))
        s = await sessions.create(erp, is_admin)
        response.set_cookie(COOKIE, s.id, httponly=True, secure=settings.cookie_secure, samesite="strict",
                            max_age=settings.session_idle_minutes * 60, path="/")
        log.info("login user=%s roles=%s", erp.profile.user_id, erp.profile.roles)
        return me_payload(s)

    @app.post("/api/logout")
    async def logout(response: Response, s: AppSession = Depends(current)):
        await sessions.remove(s.id)
        await adapter.logout(s.erp)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    async def me(s: AppSession = Depends(current)):
        return me_payload(s)

    # ------------------------------------------------------------ chat
    @app.post("/api/chat")
    async def chat(body: ChatBody, s: AppSession = Depends(current)):
        if not assistant.configured:
            raise HTTPException(503, "AI is not configured on the server.")
        try:
            return await assistant.chat(s, body.conversation_id, body.message)
        except ConversationTooLong:
            raise HTTPException(409, "This chat is getting long. Start a new chat to continue.")
        except (ERPAuthError, ERPPermissionError, ERPError):
            raise
        except Exception as e:  # noqa: BLE001 - surface a friendly error, log details
            log.exception("chat failed: %s", e)
            raise HTTPException(502, "The AI service had a problem answering. Please try again.")

    # ------------------------------------------------------------ files
    @app.get("/api/files/{fid}")
    async def download(fid: str, s: AppSession = Depends(current)):
        f = s.files.get(fid)
        if not f:
            raise HTTPException(404, "File expired. Run the report again.")
        return Response(f.content, media_type=f.media_type, headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(f.filename)}"})

    # ------------------------------------------------------------ fixed reports
    @app.get("/api/reports")
    async def reports(s: AppSession = Depends(current)):
        p = s.erp.profile
        return [r.as_dict() for r in available_reports(p.roles, s.is_admin, settings.erp_type)]

    @app.post("/api/reports/{report_id}/run")
    async def run_report(report_id: str, body: RunReportBody, s: AppSession = Depends(current)):
        r = REPORTS.get(report_id)
        if not r or not r.allowed(s.erp.profile.roles, s.is_admin) or settings.erp_type not in r.erp_types:
            raise HTTPException(404, "Report not available.")
        ctx = ReportContext(adapter=adapter, erp=s.erp, storage=storage,
                            field_map=load_json_config("field_map.json"), org=load_json_config("org.json"),
                            params=r.resolve_params(body.params), is_admin=s.is_admin)
        out = await r.run(ctx)
        fid = s.add_file(out.filename, out.content, out.media_type)
        return {"summary": out.summary, "warnings": out.warnings,
                "file": {"id": fid, "filename": out.filename, "label": r.title}}

    # ------------------------------------------------------------ saved questions
    @app.get("/api/saved")
    async def saved(s: AppSession = Depends(current)):
        return storage.list_saved(s.erp.profile.user_id)

    @app.post("/api/saved")
    async def add_saved(body: SavedBody, s: AppSession = Depends(current)):
        return {"id": storage.add_saved(s.erp.profile.user_id, body.title, body.question)}

    @app.delete("/api/saved/{qid}")
    async def del_saved(qid: int, s: AppSession = Depends(current)):
        if not storage.delete_saved(s.erp.profile.user_id, qid):
            raise HTTPException(404, "Not found")
        return {"ok": True}

    # ------------------------------------------------------------ uploads
    async def _read_excel(file: UploadFile) -> bytes:
        if not (file.filename or "").lower().endswith(EXCEL_EXT):
            raise HTTPException(400, "Please upload an Excel file (.xlsx).")
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "File is larger than 15 MB.")
        if not content.startswith(b"PK"):
            raise HTTPException(400, "That file is not a valid .xlsx workbook.")
        return content

    @app.get("/api/uploads")
    async def uploads(s: AppSession = Depends(current)):
        return storage.list_uploads(s.erp.profile.user_id)

    @app.post("/api/uploads")
    async def upload(file: UploadFile = File(...), s: AppSession = Depends(current)):
        content = await _read_excel(file)
        return storage.save_upload(s.erp.profile.user_id, file.filename or "upload.xlsx", content)

    @app.delete("/api/uploads/{uid}")
    async def del_upload(uid: int, s: AppSession = Depends(current)):
        if not storage.delete_upload(s.erp.profile.user_id, uid):
            raise HTTPException(404, "Not found")
        return {"ok": True}

    # ------------------------------------------------------------ reference data (admins)
    @app.get("/api/refdata")
    async def refdata(s: AppSession = Depends(current)):
        return storage.list_refdata()

    @app.post("/api/refdata/{kind}")
    async def upload_refdata(kind: str, file: UploadFile = File(...), s: AppSession = Depends(current)):
        if not s.is_admin:
            raise HTTPException(403, "Only admins can update reference data.")
        if kind not in REFDATA_KINDS:
            raise HTTPException(404, "Unknown reference data type.")
        content = await _read_excel(file)
        storage.save_refdata(kind, file.filename or f"{kind}.xlsx", content, s.erp.profile.user_id)
        return {"ok": True}

    # ------------------------------------------------------------ misc
    @app.get("/healthz")
    async def health():
        return {"ok": True, "erp": settings.erp_type}

    @app.get("/favicon.ico")
    async def favicon():
        return Response(status_code=204)

    @app.get("/")
    async def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def build_app() -> FastAPI:
    """Entry point for uvicorn: `uvicorn --factory app.main:build_app`."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return create_app()
