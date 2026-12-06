"""Temporary regional trial. The live application's lifespan and entrypoint are deliberately disabled."""
import os
import re
import secrets
from contextvars import ContextVar

from deploy.render_start import configure

# Unique session signer for this isolated host. Never copy the bot or vault keys.
os.environ["JWT_SECRET"] = secrets.token_urlsafe(48)
port = configure(os.environ)
from app.main import app
from app.db import engine
from sqlalchemy import event
from starlette.responses import JSONResponse

auth_request = ContextVar("regional_trial_login", default=False)
writes = re.compile(r'^\s*(?:insert\s+into|update|delete\s+from)\s+"?(\w+)', re.I)
from app.db import Audit, LoginSession, LoginAttempt
auth_tables = {Audit.__tablename__, LoginSession.__tablename__, LoginAttempt.__tablename__}

@event.listens_for(engine, "begin")
def read_only(conn):
    if not auth_request.get():
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")

@event.listens_for(engine, "before_cursor_execute")
def only_auth_writes(conn, cursor, statement, parameters, context, executemany):
    if not auth_request.get(): return
    if statement.lstrip().upper().startswith("SELECT "): return
    match = writes.match(statement)
    if not match or match.group(1).lower() not in auth_tables:
        raise RuntimeError("Trial disallows changes outside authentication")

@app.middleware("http")
async def restrict(request, call_next):
    path = request.url.path
    login = request.method == "POST" and path in ("/api/login", "/api/logout")
    preview = request.method == "POST" and re.fullmatch(r"/api/bank-statements/[0-9]+/reprocess/preview", path)
    if not login and not preview and request.method not in ("GET", "HEAD"):
        return JSONResponse({"detail": "Regional trial is read-only"}, 405)
    if path.startswith(("/api/bot", "/api/telegram", "/api/admin", "/api/backup", "/api/model", "/api/export")):
        return JSONResponse({"detail": "Unavailable in regional trial"}, 403)
    token = auth_request.set(login)
    try: return await call_next(request)
    finally: auth_request.reset(token)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=port, workers=1, lifespan="off", proxy_headers=False, access_log=False)
