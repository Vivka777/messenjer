import os
import io
import json
import uuid
import hmac
import hashlib
import sqlite3
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
BRIDGE_CHANNEL_ID = int(os.getenv("BRIDGE_CHANNEL_ID", "0"))
DB_STORAGE_CHANNEL_ID = int(os.getenv("DB_STORAGE_CHANNEL_ID", "0"))
OWNER_IDS = [int(x.strip()) for x in os.getenv("OWNER_IDS", "").split(",") if x.strip().isdigit()]

DB_FILE = "han_messenger.db"

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return salt.hex() + ":" + dk.hex()

def check_password(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, dk_hex = stored_hash.split(":")
        salt = bytes.fromhex(salt_hex)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False

def get_db():
    return sqlite3.connect(DB_FILE)

def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute('''
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        session_token TEXT DEFAULT '',
        hwid TEXT DEFAULT '',
        is_active INTEGER DEFAULT 1
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_key TEXT NOT NULL,
        sender TEXT NOT NULL,
        content TEXT NOT NULL,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    conn.commit()
    conn.close()

async def restore_db_from_discord(bot_instance: commands.Bot):
    if not DB_STORAGE_CHANNEL_ID:
        return
    ch = bot_instance.get_channel(DB_STORAGE_CHANNEL_ID)
    if ch is None:
        try:
            ch = await bot_instance.fetch_channel(DB_STORAGE_CHANNEL_ID)
        except Exception:
            return
    if isinstance(ch, discord.TextChannel):
        async for msg in ch.history(limit=20):
            for att in msg.attachments:
                if att.filename == DB_FILE:
                    await att.save(DB_FILE)
                    return

async def sync_db_to_discord(bot_instance: commands.Bot):
    if not DB_STORAGE_CHANNEL_ID or not os.path.exists(DB_FILE):
        return
    ch = bot_instance.get_channel(DB_STORAGE_CHANNEL_ID)
    if ch is None:
        try:
            ch = await bot_instance.fetch_channel(DB_STORAGE_CHANNEL_ID)
        except Exception:
            return
    if isinstance(ch, discord.TextChannel):
        try:
            async for old_msg in ch.history(limit=10):
                if old_msg.author == bot_instance.user:
                    await old_msg.delete()
        except Exception:
            pass
        try:
            with open(DB_FILE, "rb") as f:
                await ch.send(file=discord.File(io.BytesIO(f.read()), filename=DB_FILE))
        except Exception:
            pass

def make_dm_key(user_a: str, user_b: str) -> str:
    pair = sorted([user_a.lower().strip(), user_b.lower().strip()])
    return f"dm:{pair[0]}:{pair[1]}"

def process_rpc_request(payload: dict) -> tuple[dict, bool]:
    action = payload.get("action")
    conn = get_db()
    cur = conn.cursor()
    db_changed = False

    try:
        if action == "register":
            u = payload.get("username", "").lower().strip().lstrip("@")
            dname = payload.get("display_name", "").strip()
            pw = payload.get("password", "")
            hwid = payload.get("hwid", "unknown_dev")

            if not u or len(u) < 3:
                return {"status": "error", "detail": "Логин должен быть не короче 3 символов"}, False
            if not dname:
                dname = u
            if not pw or len(pw) < 4:
                return {"status": "error", "detail": "Пароль должен быть не короче 4 символов"}, False

            cur.execute("SELECT id FROM users WHERE LOWER(username) = ?", (u,))
            if cur.fetchone():
                return {"status": "error", "detail": "Этот логин уже занят другим пользователем"}, False

            pw_hash = hash_password(pw)
            token = str(uuid.uuid4())
            try:
                cur.execute(
                    "INSERT INTO users (username, display_name, password_hash, session_token, hwid, is_active) VALUES (?, ?, ?, ?, ?, 1)",
                    (u, dname, pw_hash, token, hwid)
                )
                conn.commit()
                db_changed = True
                return {"status": "ok", "token": token, "username": u, "display_name": dname}, db_changed
            except sqlite3.IntegrityError:
                return {"status": "error", "detail": "Этот логин уже занят другим пользователем"}, False

        elif action == "login":
            u = payload.get("username", "").lower().strip().lstrip("@")
            pw = payload.get("password", "")
            hwid = payload.get("hwid", "unknown_dev")

            cur.execute("SELECT password_hash, display_name, is_active, hwid FROM users WHERE LOWER(username) = ?", (u,))
            row = cur.fetchone()

            if not row or row[2] != 1 or not check_password(pw, row[0]):
                return {"status": "error", "detail": "Неверный логин или пароль"}, False

            db_hwid = row[3]
            if not db_hwid:
                cur.execute("UPDATE users SET hwid = ? WHERE LOWER(username) = ?", (hwid, u))
                conn.commit()
                db_changed = True
            elif db_hwid != hwid:
                return {"status": "error", "detail": "Аккаунт привязан к другому устройству"}, False

            token = str(uuid.uuid4())
            cur.execute("UPDATE users SET session_token = ? WHERE LOWER(username) = ?", (token, u))
            conn.commit()
            db_changed = True
            return {"status": "ok", "token": token, "username": u, "display_name": row[1]}, db_changed

        elif action == "verify_session":
            u = payload.get("username", "").lower().strip()
            token = payload.get("token", "")
            cur.execute("SELECT is_active FROM users WHERE LOWER(username) = ? AND session_token = ?", (u, token))
            row = cur.fetchone()
            if not row or row[0] != 1:
                return {"status": "error", "detail": "Сессия недействительна"}, False
            return {"status": "ok"}, False

        elif action == "search_users":
            u = payload.get("username", "").lower().strip()
            token = payload.get("token", "")
            q = payload.get("q", "").lower().strip().lstrip("@")

            cur.execute("SELECT is_active FROM users WHERE LOWER(username) = ? AND session_token = ?", (u, token))
            row = cur.fetchone()
            if not row or row[0] != 1:
                return {"status": "error", "detail": "Нет доступа"}, False

            if not q:
                cur.execute("SELECT username, display_name FROM users WHERE is_active = 1 LIMIT 30")
            else:
                cur.execute(
                    "SELECT username, display_name FROM users WHERE is_active = 1 AND (LOWER(username) LIKE ? OR LOWER(display_name) LIKE ?) LIMIT 30",
                    (f"%{q}%", f"%{q}%")
                )
            rows = cur.fetchall()
            users = [{"username": r[0], "display_name": r[1]} for r in rows]
            return {"status": "ok", "users": users}, False

        elif action == "send_message":
            u = payload.get("username", "").lower().strip()
            token = payload.get("token", "")
            target = payload.get("target", "").lower().strip()
            text = payload.get("text", "").strip()

            cur.execute("SELECT display_name, is_active FROM users WHERE LOWER(username) = ? AND session_token = ?", (u, token))
            row = cur.fetchone()
            if not row or row[1] != 1:
                return {"status": "error", "detail": "Нет доступа"}, False
            if not text:
                return {"status": "error", "detail": "Пустое сообщение"}, False

            chat_key = "fav:" + u if target == "saved" else make_dm_key(u, target)
            cur.execute("INSERT INTO messages (chat_key, sender, content) VALUES (?, ?, ?)", (chat_key, u, text))
            conn.commit()
            db_changed = True
            return {"status": "ok"}, db_changed

        elif action == "get_chat":
            u = payload.get("username", "").lower().strip()
            token = payload.get("token", "")
            target = payload.get("target", "").lower().strip()

            cur.execute("SELECT is_active FROM users WHERE LOWER(username) = ? AND session_token = ?", (u, token))
            row = cur.fetchone()
            if not row or row[0] != 1:
                return {"status": "error", "detail": "Нет доступа"}, False

            chat_key = "fav:" + u if target == "saved" else make_dm_key(u, target)
            cur.execute(
                "SELECT id, sender, content, timestamp FROM messages WHERE chat_key = ? ORDER BY id DESC LIMIT 150",
                (chat_key,)
            )
            rows = cur.fetchall()
            msgs = [{"id": r[0], "sender": r[1], "content": r[2], "timestamp": r[3]} for r in reversed(rows)]
            return {"status": "ok", "messages": msgs}, False

        elif action == "get_dialogs":
            u = payload.get("username", "").lower().strip()
            token = payload.get("token", "")

            cur.execute("SELECT is_active FROM users WHERE LOWER(username) = ? AND session_token = ?", (u, token))
            row = cur.fetchone()
            if not row or row[0] != 1:
                return {"status": "error", "detail": "Нет доступа"}, False

            cur.execute("SELECT DISTINCT chat_key FROM messages WHERE chat_key LIKE ?", (f"dm:%{u}%",))
            keys = [r[0] for r in cur.fetchall()]
            peers = set()
            for k in keys:
                parts = k.split(":")
                if len(parts) == 3:
                    _, a, b = parts
                    if a == u:
                        peers.add(b)
                    elif b == u:
                        peers.add(a)

            dialogs = []
            for p in sorted(peers):
                cur.execute("SELECT display_name FROM users WHERE LOWER(username) = ?", (p,))
                urow = cur.fetchone()
                dialogs.append({"username": p, "display_name": urow[0] if urow else p})
            return {"status": "ok", "dialogs": dialogs}, False

        return {"status": "error", "detail": "Неизвестная команда"}, False
    finally:
        conn.close()

class HanMessengerBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await restore_db_from_discord(self)
        init_db()
        await self.tree.sync()

bot = HanMessengerBot()

def is_owner():
    async def predicate(interaction: discord.Interaction) -> bool:
        if interaction.user.id in OWNER_IDS:
            return True
        await interaction.response.send_message("⛔ Доступ запрещён.", ephemeral=True)
        return False
    return app_commands.check(predicate)

@bot.event
async def on_message(message: discord.Message):
    if message.channel.id != BRIDGE_CHANNEL_ID:
        return

    content = message.content.strip()
    if not content.startswith("REQ:"):
        return

    try:
        payload = json.loads(content[4:].strip())
        req_id = payload.get("req_id")
        if not req_id:
            return

        try:
            await message.delete()
        except Exception:
            pass

        result, db_changed = process_rpc_request(payload)
        result["req_id"] = req_id

        resp_str = json.dumps(result, ensure_ascii=False)
        await message.channel.send(f"RESP:{resp_str}", delete_after=20)

        if db_changed:
            await sync_db_to_discord(bot)
    except Exception:
        pass

@bot.tree.command(name="user_add", description="Создать аккаунт в HAN Messenger")
@is_owner()
@app_commands.describe(username="Логин", display_name="Имя в мессенджере", password="Пароль")
async def user_add(interaction: discord.Interaction, username: str, display_name: str, password: str):
    u = username.lower().strip().lstrip("@")
    pw_hash = hash_password(password)
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO users (username, display_name, password_hash) VALUES (?, ?, ?)", (u, display_name, pw_hash))
        conn.commit()
        await sync_db_to_discord(bot)
        await interaction.response.send_message(f"✅ Пользователь **{display_name}** (`{u}`) создан.", ephemeral=True)
    except sqlite3.IntegrityError:
        await interaction.response.send_message(f"⚠️ Логин `{u}` уже занят.", ephemeral=True)
    finally:
        conn.close()

@bot.tree.command(name="user_del", description="Удалить пользователя из HAN Messenger")
@is_owner()
@app_commands.describe(username="Логин")
async def user_del(interaction: discord.Interaction, username: str):
    u = username.lower().strip().lstrip("@")
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM users WHERE LOWER(username) = ?", (u,))
    conn.commit()
    deleted = cur.rowcount
    conn.close()
    if deleted:
        await sync_db_to_discord(bot)
        await interaction.response.send_message(f"🗑️ Пользователь `{u}` удалён.", ephemeral=True)
    else:
        await interaction.response.send_message(f"❌ Пользователь `{u}` не найден.", ephemeral=True)

@bot.tree.command(name="user_reset_hwid", description="Сбросить привязку устройства пользователя")
@is_owner()
@app_commands.describe(username="Логин")
async def user_reset_hwid(interaction: discord.Interaction, username: str):
    u = username.lower().strip().lstrip("@")
    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE users SET hwid = '', session_token = '' WHERE LOWER(username) = ?", (u,))
    conn.commit()
    updated = cur.rowcount
    conn.close()
    if updated:
        await sync_db_to_discord(bot)
        await interaction.response.send_message(f"🔄 Устройство и сессия для `{u}` сброшены.", ephemeral=True)
    else:
        await interaction.response.send_message(f"❌ Пользователь `{u}` не найден.", ephemeral=True)

@bot.tree.command(name="user_list", description="Список пользователей HAN Messenger")
@is_owner()
async def user_list(interaction: discord.Interaction):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT username, display_name, hwid FROM users")
    rows = cur.fetchall()
    conn.close()
    if not rows:
        await interaction.response.send_message("Список пуст.", ephemeral=True)
        return
    lines = [f"• **`{u}`** ({d}) — {'🔒' if h else '🔓'}" for u, d, h in rows]
    await interaction.response.send_message("\n".join(lines), ephemeral=True)

@bot.event
async def on_ready():
    print(f"HAN Messenger Server online: {bot.user}")

if __name__ == "__main__":
    if not TOKEN or not BRIDGE_CHANNEL_ID or not DB_STORAGE_CHANNEL_ID:
        raise RuntimeError("Missing required environment variables")
    bot.run(TOKEN)