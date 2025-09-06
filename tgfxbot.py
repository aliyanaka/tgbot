#!/usr/bin/env python3
"""
Telegram Premium Content Bot with .env Support
- Manual Telebirr payment (100 birr default)
- Admin approval system
- User Q&A forwarding + admin reply
- Auto-expiry after subscription ends
- Daily signals (or premium content) at 8 AM & 2 PM Ethiopia time
- SQLite database
"""

from __future__ import annotations
import os
import sqlite3
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Optional
import pytz

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    ContextTypes, CallbackQueryHandler, filters,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# ---------------------- Load ENV ----------------------
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
TELEBIRR_NUMBER = os.getenv("TELEBIRR_NUMBER")
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()]
DEFAULT_ACCESS_DAYS = int(os.getenv("DEFAULT_ACCESS_DAYS", "30"))

ETHIOPIA_TZ = pytz.timezone("Africa/Addis_Ababa")

# ---------------------- Logging ----------------------
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger("premium_bot")

# ---------------------- Database ----------------------
DB_PATH = "premium_bot.db"

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    full_name TEXT,
    is_active INTEGER DEFAULT 0,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    file_id TEXT,
    file_type TEXT,
    caption TEXT,
    submitted_at TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    FOREIGN KEY(user_id) REFERENCES users(user_id)
);
"""

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_db() as conn:
        conn.executescript(SCHEMA)

# ---------------------- Helpers ----------------------
def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS

def utcnow() -> datetime:
    return datetime.now(timezone.utc)

def fmt_dt(dt: Optional[datetime]) -> str:
    if not dt:
        return "-"
    return dt.strftime("%Y-%m-%d %H:%M UTC")

async def ensure_user(update: Update) -> None:
    if not update.effective_user:
        return
    u = update.effective_user
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO users (user_id, username, full_name)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                full_name=excluded.full_name
            """,
            (u.id, u.username or "", f"{u.first_name or ''} {u.last_name or ''}".strip()),
        )

# ---------------------- User Commands ----------------------
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update)
    welcome = (
        "👋 Welcome!\n\n"
        "This bot delivers *premium content & signals* to approved users.\n"
        "Price: *100 birr only* via Telebirr.\n\n"
        "Steps:\n"
        "1. Use /buy for payment instructions.\n"
        "2. Upload a payment screenshot here.\n"
        "3. Wait for admin approval.\n\n"
        "Commands:\n"
        "• /buy — how to pay\n"
        "• /status — check your access\n"
        "• Send any question, we will forward to admin."
    )
    await update.message.reply_text(welcome, parse_mode="Markdown")

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "ℹ️ Use /buy for payment, then send a screenshot.\n"
        "Admin will approve and grant access.\n"
        "Use /status to check your subscription."
    )

async def buy_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "💳 *Payment Instructions*\n"
        f"Send *100 birr* via Telebirr to: `{TELEBIRR_NUMBER}`\n"
        "Then upload your payment screenshot here. Admin will approve and grant you access."
    )
    await update.message.reply_text(text, parse_mode="Markdown")

async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await ensure_user(update)
    user_id = update.effective_user.id
    with get_db() as conn:
        row = conn.execute(
            "SELECT is_active, expires_at FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
    if not row:
        await update.message.reply_text("❌ No record found. Use /buy and send payment screenshot.")
        return
    is_active = bool(row["is_active"])
    expires_at = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
    if is_active and expires_at and expires_at > utcnow():
        await update.message.reply_text(
            f"✅ You have access until *{fmt_dt(expires_at)}*.", parse_mode="Markdown"
        )
    else:
        await update.message.reply_text("⛔ Your package has expired. Please renew.")
# ---------------------- Payment Submission ----------------------
async def handle_payment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """User uploads screenshot -> forward to admin for approval"""
    await ensure_user(update)
    if not update.message:
        return

    user_id = update.effective_user.id
    caption = update.message.caption or ""
    file_id, file_type = None, None

    if update.message.photo:
        file_id = update.message.photo[-1].file_id
        file_type = "photo"
    elif update.message.document:
        file_id = update.message.document.file_id
        file_type = "document"

    if not file_id:
        return

    submitted_at = utcnow().isoformat()
    with get_db() as conn:
        conn.execute(
            "INSERT INTO payments (user_id, file_id, file_type, caption, submitted_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, file_id, file_type, caption, submitted_at),
        )

    # Forward to admins
    for admin in ADMIN_IDS:
        try:
            if file_type == "photo":
                await context.bot.send_photo(
                    chat_id=admin,
                    photo=file_id,
                    caption=f"📷 Payment proof from user {user_id}\n\nApprove?",
                    reply_markup=InlineKeyboardMarkup(
                        [[
                            InlineKeyboardButton("✅ Approve", callback_data=f"approve:{user_id}"),
                            InlineKeyboardButton("❌ Reject", callback_data=f"reject:{user_id}"),
                        ]]
                    ),
                )
            else:
                await context.bot.send_document(
                    chat_id=admin,
                    document=file_id,
                    caption=f"📄 Payment proof from user {user_id}\n\nApprove?",
                    reply_markup=InlineKeyboardMarkup(
                        [[
                            InlineKeyboardButton("✅ Approve", callback_data=f"approve:{user_id}"),
                            InlineKeyboardButton("❌ Reject", callback_data=f"reject:{user_id}"),
                        ]]
                    ),
                )
        except Exception as e:
            logger.error(f"Error forwarding to admin {admin}: {e}")

    await update.message.reply_text("📤 Payment submitted. Please wait for admin approval.")


# ---------------------- Admin Approval ----------------------
async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()

    if not is_admin(query.from_user.id):
        await query.edit_message_text("⛔ Not authorized.")
        return

    data = query.data
    if data.startswith("approve:"):
        user_id = int(data.split(":")[1])
        expires = utcnow() + timedelta(days=DEFAULT_ACCESS_DAYS)
        with get_db() as conn:
            conn.execute(
                "UPDATE users SET is_active=1, expires_at=? WHERE user_id=?",
                (expires.isoformat(), user_id),
            )
        await context.bot.send_message(
            chat_id=user_id,
            text=f"✅ Your payment has been approved!\nYou now have access until *{fmt_dt(expires)}*.",
            parse_mode="Markdown",
        )
        await query.edit_message_caption(caption=f"✅ Approved user {user_id}")

    elif data.startswith("reject:"):
        user_id = int(data.split(":")[1])
        await context.bot.send_message(chat_id=user_id, text="❌ Your payment was rejected.")
        await query.edit_message_caption(caption=f"❌ Rejected user {user_id}")


# ---------------------- Forward Q&A ----------------------
async def handle_question(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Forward user messages to admin, allow reply back"""
    await ensure_user(update)
    if not update.message or update.message.photo or update.message.document:
        return  # ignore payments here

    user_id = update.effective_user.id
    msg = update.message

    for admin in ADMIN_IDS:
        fwd = await msg.forward(admin)
        context.chat_data[f"link_{fwd.message_id}"] = user_id


async def relay_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """If admin replies to a forwarded question, send back to user"""
    if not update.message or not update.message.reply_to_message:
        return
    if not is_admin(update.effective_user.id):
        return

    admin_msg = update.message
    fwd_msg = admin_msg.reply_to_message
    key = f"link_{fwd_msg.message_id}"
    user_id = context.chat_data.get(key)

    if user_id:
        await context.bot.send_message(chat_id=user_id, text=f"💬 Admin: {admin_msg.text}")


# ---------------------- Daily Scheduler ----------------------
async def send_daily_signals(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send fake signals (placeholder for premium content)"""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT user_id, expires_at FROM users WHERE is_active=1"
        ).fetchall()

    for row in rows:
        expires_at = datetime.fromisoformat(row["expires_at"])
        if expires_at > utcnow():
            signal = f"📈 Trading Signal:\nBUY EUR/USD at {round(random.uniform(1.05,1.15),5)}"
            try:
                await context.bot.send_message(chat_id=row["user_id"], text=signal)
            except Exception as e:
                logger.error(f"Send failed to {row['user_id']}: {e}")


# ---------------------- Main ----------------------
def main() -> None:
    init_db()
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    # Commands
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("buy", buy_cmd))
    app.add_handler(CommandHandler("status", status_cmd))

    # Messages
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, handle_payment))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_question))
    app.add_handler(MessageHandler(filters.REPLY & filters.TEXT, relay_reply))

    # Admin actions
    app.add_handler(CallbackQueryHandler(admin_callback))

    # Scheduler
    scheduler = AsyncIOScheduler(timezone=ETHIOPIA_TZ)
    scheduler.add_job(send_daily_signals, "cron", hour=8, minute=0, args=[app.bot])
    scheduler.add_job(send_daily_signals, "cron", hour=14, minute=0, args=[app.bot])
    scheduler.start()

    logger.info("🤖 Bot running...")
    app.run_polling()


if __name__ == "__main__":
    main()
