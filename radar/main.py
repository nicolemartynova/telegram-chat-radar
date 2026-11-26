import asyncio
import base64
import hmac
import logging
import os
import secrets
import sys
import uuid
from pathlib import Path

from aiohttp import web
from pyrogram import Client

from . import config
from .db import DB
from .pool import AccountPool


@web.middleware
async def auth_middleware(request, handler):
    expected = "Basic " + base64.b64encode(
        f"{config.WEB_USER}:{config.WEB_PASSWORD}".encode()
    ).decode()
    if not hmac.compare_digest(request.headers.get("Authorization", ""), expected):
        raise web.HTTPUnauthorized(headers={"WWW-Authenticate": 'Basic realm="Chat Radar"'})
    response = await handler(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    return response


async def start_server():
    if not config.API_ID or not config.API_HASH:
        raise SystemExit("Set API_ID and API_HASH in .env (from my.telegram.org).")
    if len(config.WEB_PASSWORD) < 16:
        raise SystemExit("Set a WEB_PASSWORD of at least 16 characters in .env.")
    if config.HOST not in ("127.0.0.1", "::1", "localhost"):
        raise SystemExit("The server only binds to localhost. Use an authenticated HTTPS reverse proxy for remote access.")

    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(config.DATA_DIR, 0o700)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("pyrogram").setLevel(logging.WARNING)
    db = DB()
    pool = AccountPool(db)
    await pool.start_all()

    app = web.Application(middlewares=[auth_middleware], client_max_size=1024 * 1024)
    from .chat_monitor import install
    install(app, db, pool)

    async def accounts(_request):
        return web.json_response({"accounts": [
            {"id": row["id"], "name": row["name"], "username": row["username"],
             "connected": row["id"] in pool.clients, "status": row["status"]}
            for row in db.accounts()
        ]})

    async def index(_request):
        return web.FileResponse(Path(__file__).parent / "static" / "index.html")

    app.router.add_get("/", index)
    app.router.add_get("/api/accounts", accounts)
    app.router.add_static("/static/", Path(__file__).parent / "static", show_index=False)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, config.HOST, config.PORT)
    await site.start()
    print(f"Chat Radar is available at http://{config.HOST}:{config.PORT}")
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        await pool.stop_all()
        db.conn.close()


def login_account():
    os.umask(0o077)
    if not config.API_ID or not config.API_HASH:
        raise SystemExit("Set API_ID and API_HASH in .env first.")
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(config.DATA_DIR, 0o700)
    config.SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(config.SESSIONS_DIR, 0o700)
    name = "account-" + uuid.uuid4().hex[:10]
    with Client(name, api_id=config.API_ID, api_hash=config.API_HASH,
                workdir=str(config.SESSIONS_DIR), device_model="Telegram Chat Radar", lang_code="en") as client:
        me = client.get_me()
        db = DB()
        db.add_account(name, None, " ".join(filter(None, (me.first_name, me.last_name))) or str(me.id), me.username, me.id)
        db.conn.close()
    print("Telegram account connected. The session stays on this device.")


def main():
    os.umask(0o077)
    if len(sys.argv) == 2 and sys.argv[1] == "account-login":
        login_account()
        return
    if len(sys.argv) != 1:
        raise SystemExit("Usage: python -m radar.main [account-login]")
    asyncio.run(start_server())


if __name__ == "__main__":
    main()
