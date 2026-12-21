"""Q1SSL Project Tracker — FastAPI app: website, REST API, live stream and the Claude connector."""
import asyncio
import contextlib
import json
import secrets as _secrets

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from urllib.parse import quote
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from . import media, store, tasks
from .auth import (COOKIE, ROLES, current_user, hash_pw, make_token, note_fail, require_admin, require_write, set_cookie,
                   throttle, verify_pw)
from .config import ENV, FRONTEND_DIR, MCP_TOKEN, PUBLIC_URL
from .db import Attachment, SessionLocal, User, init_db
from .events import bus
from .mcp_server import mcp
from .schema import ValidationError

mcp_app = mcp.streamable_http_app() if MCP_TOKEN else None


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    bus.bind(asyncio.get_running_loop())
    media.start_worker()
    if mcp_app is not None:
        async with mcp.session_manager.run():
            yield
    else:
        yield


app = FastAPI(title="Q1SSL Project Tracker", lifespan=lifespan, docs_url=None if ENV == "production" else "/docs",
              redoc_url=None, openapi_url=None if ENV == "production" else "/openapi.json")
if mcp_app is not None:
    app.mount(f"/c/{MCP_TOKEN}", mcp_app)


@app.exception_handler(ValidationError)
async def _val(_, e: ValidationError):
    return JSONResponse({"detail": str(e)}, status_code=422)


@app.exception_handler(tasks.Forbidden)
async def _forb(_, e: tasks.Forbidden):
    return JSONResponse({"detail": str(e)}, status_code=403)


@app.exception_handler(media.UploadError)
async def _up(_, e: media.UploadError):
    return JSONResponse({"detail": str(e)}, status_code=e.code)


@app.middleware("http")
async def _headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    if not request.url.path.startswith("/c/"):
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
                                "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'")
    return resp


def who(u: User) -> str:
    return u.name or u.email


# ---------- auth ----------
class LoginIn(BaseModel):
    email: str
    password: str


@app.post("/api/login")
def login(body: LoginIn, request: Request, response: Response):
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "?")
    throttle(ip)
    with SessionLocal() as s:
        u = s.scalar(select(User).where(func.lower(User.email) == body.email.strip().lower()))
        if not u or not u.active or not verify_pw(u.password_hash, body.password):
            note_fail(ip)
            raise HTTPException(401, "Wrong email or password")
        set_cookie(response, make_token(u))
        return {"ok": True}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/me")
def me(u: User = Depends(current_user)):
    return {"id": u.id, "name": u.name, "email": u.email, "role": u.role,
            "connector": bool(MCP_TOKEN) and u.role == "admin", "maxUploadMb": media.MAX_UPLOAD_MB}


class PwIn(BaseModel):
    current: str
    new: str = Field(min_length=10, max_length=200)


@app.post("/api/password")
def change_password(body: PwIn, request: Request, response: Response, u: User = Depends(current_user)):
    if request.headers.get("x-requested-with") != "q1t":
        raise HTTPException(403, "Missing request header")
    with SessionLocal() as s:
        row = s.get(User, u.id)
        if not verify_pw(row.password_hash, body.current):
            raise HTTPException(400, "Current password is wrong")
        row.password_hash = hash_pw(body.new)
        row.session_version += 1
        s.commit()
        set_cookie(response, make_token(row))
    return {"ok": True}


# ---------- data ----------
@app.get("/api/state")
def get_state(u: User = Depends(current_user)):
    return store.state()


class ProjectIn(BaseModel):
    fields: dict


@app.post("/api/projects")
def create_project(body: ProjectIn, u: User = Depends(require_write)):
    return store.save_project(None, body.fields, who(u))


@app.put("/api/projects/{pid}")
def update_project(pid: str, body: ProjectIn, u: User = Depends(require_write)):
    if not any(p["id"] == pid for p in store.state()["projects"]):
        raise HTTPException(404, "No such project")
    return store.save_project(pid, body.fields, who(u))


class ItemIn(BaseModel):
    project: str
    section: str
    fields: dict


@app.post("/api/items")
def create_item(body: ItemIn, u: User = Depends(require_write)):
    return store.save_item(None, body.project, body.section, body.fields, who(u))


class ItemPatch(BaseModel):
    fields: dict


@app.put("/api/items/{iid}")
def update_item(iid: str, body: ItemPatch, u: User = Depends(require_write)):
    x = store.get_item(iid)
    if not x:
        raise HTTPException(404, "No such row")
    return store.save_item(iid, x["p"], x["s"], body.fields, who(u))


@app.delete("/api/items/{iid}")
def delete_item(iid: str, u: User = Depends(require_write)):
    store.delete_item(iid, who(u))
    return {"ok": True}


@app.get("/api/stream")
async def stream(request: Request, u: User = Depends(current_user)):
    q = bus.subscribe()

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            bus.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- admin ----------
@app.get("/api/users")
def list_users(u: User = Depends(current_user)):
    if u.role != "admin":
        raise HTTPException(403, "Admins only")
    with SessionLocal() as s:
        return [{"id": x.id, "name": x.name, "email": x.email, "role": x.role, "active": x.active}
                for x in s.scalars(select(User).order_by(User.id)).all()]


class UserIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=200)
    role: str
    password: str = Field(min_length=10, max_length=200)


@app.post("/api/users")
def add_user(body: UserIn, u: User = Depends(require_admin)):
    if body.role not in ROLES:
        raise HTTPException(422, "Role must be admin, manager, developer or viewer")
    with SessionLocal() as s:
        if s.scalar(select(User).where(func.lower(User.email) == body.email.strip().lower())):
            raise HTTPException(409, "A user with that email already exists")
        s.add(User(name=body.name.strip(), email=body.email.strip().lower(), role=body.role, password_hash=hash_pw(body.password)))
        s.commit()
    return {"ok": True}


class UserPatch(BaseModel):
    role: str | None = None
    active: bool | None = None


@app.patch("/api/users/{uid}")
def edit_user(uid: int, body: UserPatch, u: User = Depends(require_admin)):
    with SessionLocal() as s:
        x = s.get(User, uid)
        if not x:
            raise HTTPException(404, "No such user")
        if body.role is not None:
            if body.role not in ROLES:
                raise HTTPException(422, "Bad role")
            x.role = body.role
        if body.active is not None:
            x.active = body.active
            x.session_version += 1
        admins = s.scalar(select(func.count()).select_from(User).where(User.role == "admin", User.active.is_(True)))
        if admins == 0:
            raise HTTPException(400, "Keep at least one active admin")
        s.commit()
    return {"ok": True}


# ---------- tasks ----------
def _role(u: User) -> str:
    return u.role


class CheckIn(BaseModel):
    step: str
    value: bool | str | None = None
    text: str = Field(default="", max_length=5000)


@app.post("/api/tasks/{tid}/check")
def task_check(tid: str, body: CheckIn, u: User = Depends(require_write)):
    return tasks.check(tid, body.step, body.value, who(u), _role(u), u.id, text=body.text)


class IssueIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    priority: str = "Medium"


@app.post("/api/tasks/{tid}/issue")
def task_issue(tid: str, body: IssueIn, u: User = Depends(require_write)):
    return tasks.raise_issue(tid, body.text, body.priority, who(u), _role(u), u.id)


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)


@app.post("/api/tasks/{tid}/reply")
def task_reply(tid: str, body: ReplyIn, u: User = Depends(require_write)):
    return tasks.reply(tid, body.text, who(u), _role(u), u.id)


@app.get("/api/tasks/{tid}/notes")
def task_notes(tid: str, u: User = Depends(current_user)):
    return tasks.notes(tid)


@app.post("/api/notes/{nid}/files")
async def upload_file(nid: int, request: Request, name: str = "", u: User = Depends(require_write)):
    """Body is the raw file (not a form). Only the person who wrote the note, or an admin, can attach to it."""
    n, task = tasks.note_owner(nid)
    if not n or not task:
        raise HTTPException(404, "No such note")
    if n.kind == "check" or (n.who_id != u.id and u.role != "admin"):
        raise HTTPException(403, "You can attach files only to your own issue, reply or confirmation")
    cl = request.headers.get("content-length")
    declared = int(cl) if cl and cl.isdigit() else None
    return await media.save_stream(request.stream(), declared, name, nid, task.id, who(u), u.id)


@app.get("/api/files/{aid}")
def get_file(aid: str, download: int = 0, u: User = Depends(current_user)):
    with SessionLocal() as s:
        a = s.get(Attachment, aid)
    if not a:
        raise HTTPException(404, "No such file")
    path = media.file_path(a)
    if not path.exists():
        raise HTTPException(404, "File is missing on the server")
    ext = path.suffix
    nm = a.name if a.name.lower().endswith(ext) else (a.name.rsplit(".", 1)[0] + ext)
    disp = "attachment" if download else "inline"
    return FileResponse(path, media_type=a.mime, headers={
        "Content-Disposition": f"{disp}; filename*=UTF-8''{quote(nm)}", "Cache-Control": "private, max-age=86400",
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'"})


@app.delete("/api/files/{aid}")
def delete_file(aid: str, request: Request, u: User = Depends(require_write)):
    with SessionLocal() as s:
        a = s.get(Attachment, aid)
        if not a:
            raise HTTPException(404, "No such file")
        if a.who_id != u.id and u.role != "admin":
            raise HTTPException(403, "Only the person who attached it, or an admin, can remove it")
        path, tid = media.file_path(a), a.task_id
        s.delete(a)
        s.commit()
    path.unlink(missing_ok=True)
    bus.publish({"t": "notes", "task": tid})
    return {"ok": True}


@app.get("/api/connector")
def connector(u: User = Depends(current_user)):
    if u.role != "admin" or not MCP_TOKEN:
        raise HTTPException(403, "Admins only")
    base = PUBLIC_URL or "https://<your-domain>"
    return {"url": f"{base}/c/{MCP_TOKEN}/mcp"}


@app.get("/api/export")
def export(u: User = Depends(current_user)):
    if u.role != "admin":
        raise HTTPException(403, "Admins only")
    return store.state()


class ImportIn(BaseModel):
    data: str = Field(max_length=5_000_000)


@app.post("/api/import")
def do_import(body: ImportIn, u: User = Depends(require_admin)):
    try:
        payload = json.loads(body.data)
    except json.JSONDecodeError:
        raise HTTPException(422, "That is not valid JSON")
    return store.import_state(payload, who(u))


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(FRONTEND_DIR / "index.html", headers={"Cache-Control": "no-cache"})
