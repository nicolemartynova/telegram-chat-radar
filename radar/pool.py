import logging
from pathlib import Path

from pyrogram import Client, raw
from pyrogram.errors import AuthKeyUnregistered, SessionRevoked, UserDeactivated, UserDeactivatedBan

from .config import API_HASH, API_ID, SESSIONS_DIR

log = logging.getLogger(__name__)
DEAD_ERRORS = (AuthKeyUnregistered, SessionRevoked, UserDeactivated, UserDeactivatedBan)


class AccountPool:
    def __init__(self, db):
        self.db = db
        self.clients = {}

    async def start_all(self):
        SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        for account in self.db.accounts():
            if account["status"] != "dead":
                await self.start_account(account)

    async def start_account(self, account):
        aid = account["id"]
        client = Client(account["session"], api_id=API_ID, api_hash=API_HASH,
                        workdir=str(SESSIONS_DIR), device_model="Telegram Chat Radar", lang_code="en")
        try:
            if not (SESSIONS_DIR / f"{account['session']}.session").is_file():
                raise AuthKeyUnregistered()
            if not await client.connect():
                raise AuthKeyUnregistered()
            await client.invoke(raw.functions.updates.GetState())
            me = await client.get_me()
            if account["tg_id"] and me.id != account["tg_id"]:
                raise AuthKeyUnregistered()
            await client.initialize()
            self.clients[aid] = client
            return True
        except DEAD_ERRORS:
            if client.is_connected:
                await client.disconnect()
            self.db.conn.execute("UPDATE accounts SET status='dead' WHERE id=?", (aid,))
            self.db.conn.commit()
            return False
        except Exception:
            if client.is_connected:
                await client.disconnect()
            log.exception("Could not start Telegram account %s", aid)
            return False

    async def stop_all(self):
        for client in list(self.clients.values()):
            try:
                await client.stop()
            except Exception:
                pass
        self.clients.clear()
