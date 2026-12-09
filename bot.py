"""
TFx Telegram bot — brokerage intake flow for Tempted Fantasy.

Mirrors the TFx plan: /start -> role (client / angel) -> intake ->
ID step -> privacy clause + NDA gate -> submission stored and the
agent (admin) is notified. The agent verifies, then matches a client
to an angel; both re-confirm the NDA before either is cleared.

Personal details never cross between parties automatically — the
agent brokers every reveal. That is the privacy clause in software.

Requires: python-telegram-bot==21.6  (see requirements.txt)
Run:      BOT_TOKEN=... ADMIN_CHAT_ID=... python bot.py
"""

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_CHAT_ID = int(os.environ.get("ADMIN_CHAT_ID", "0"))
DB_PATH = os.environ.get("TFX_DB", "tfx.db")
BRAND = os.environ.get("TFX_BRAND", "Tempted Fantasy")

if not BOT_TOKEN:
    raise SystemExit("Set BOT_TOKEN (talk to @BotFather to create a bot).")
if not ADMIN_CHAT_ID:
    raise SystemExit("Set ADMIN_CHAT_ID (your own Telegram numeric id; /whoami prints it).")

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
log = logging.getLogger("tfx")

# --------------------------------------------------------------------------- #
# Privacy clause + NDA text (edit freely)
# --------------------------------------------------------------------------- #

NDA_TEXT = (
    f"*{BRAND} — privacy clause & NDA*\n\n"
    "Before your details go any further, read and accept the following:\n\n"
    "1. Everything you share here is held by the agent only. It is never shown "
    "to the other party until *both* sides have accepted this NDA.\n"
    "2. You will not share, screenshot, record or forward any detail, identity, "
    "stage name, location or arrangement disclosed to you through this service.\n"
    "3. Breaching confidentiality ends your access and may carry further "
    "consequences under the agreement you sign at booking.\n"
    "4. You confirm you are 18+ and that every detail you have given is truthful.\n\n"
    "Tap *I agree* to submit, or *Cancel* to discard."
)

# --------------------------------------------------------------------------- #
# Conversation states
# --------------------------------------------------------------------------- #

(
    C_TYPE,
    C_DESC,
    C_BUDGET,
    C_CITY,
    C_LIMITS,
    C_ID,
    C_NDA,
) = range(7)

(
    A_SKILL,
    A_COST,
    A_STAGE,
    A_CITY,
    A_ID,
    A_NDA,
) = range(100, 106)

# --------------------------------------------------------------------------- #
# Storage (sqlite, tiny + portable)
# --------------------------------------------------------------------------- #

_lock = threading.Lock()


def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _lock, db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS submissions (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                role       TEXT NOT NULL,
                chat_id    INTEGER NOT NULL,
                username   TEXT,
                data       TEXT NOT NULL,
                id_file    TEXT,
                verified   INTEGER NOT NULL DEFAULT 0,
                nda_ts     TEXT,
                created    TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS matches (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id   INTEGER NOT NULL,
                angel_id    INTEGER NOT NULL,
                client_ok   INTEGER NOT NULL DEFAULT 0,
                angel_ok    INTEGER NOT NULL DEFAULT 0,
                created     TEXT NOT NULL
            )
            """
        )


def save_submission(role, chat_id, username, data, id_file, nda_ts):
    with _lock, db() as conn:
        cur = conn.execute(
            "INSERT INTO submissions (role, chat_id, username, data, id_file, nda_ts, created) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                role,
                chat_id,
                username,
                json.dumps(data),
                id_file,
                nda_ts,
                now(),
            ),
        )
        return cur.lastrowid


def get_submission(sub_id):
    with _lock, db() as conn:
        row = conn.execute("SELECT * FROM submissions WHERE id=?", (sub_id,)).fetchone()
        return dict(row) if row else None


def set_verified(sub_id, value=1):
    with _lock, db() as conn:
        conn.execute("UPDATE submissions SET verified=? WHERE id=?", (value, sub_id))


def list_submissions(role=None, verified=None):
    q = "SELECT * FROM submissions WHERE 1=1"
    args = []
    if role:
        q += " AND role=?"
        args.append(role)
    if verified is not None:
        q += " AND verified=?"
        args.append(verified)
    q += " ORDER BY id DESC"
    with _lock, db() as conn:
        return [dict(r) for r in conn.execute(q, args).fetchall()]


def create_match(client_id, angel_id):
    with _lock, db() as conn:
        cur = conn.execute(
            "INSERT INTO matches (client_id, angel_id, created) VALUES (?,?,?)",
            (client_id, angel_id, now()),
        )
        return cur.lastrowid


def get_match(match_id):
    with _lock, db() as conn:
        row = conn.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
        return dict(row) if row else None


def set_match_ok(match_id, side):
    col = "client_ok" if side == "client" else "angel_ok"
    with _lock, db() as conn:
        conn.execute(f"UPDATE matches SET {col}=1 WHERE id=?", (match_id,))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def is_admin(update: Update) -> bool:
    return update.effective_chat and update.effective_chat.id == ADMIN_CHAT_ID


def nda_keyboard():
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✅ I agree", callback_data="nda:agree")],
            [InlineKeyboardButton("✖ Cancel", callback_data="nda:cancel")],
        ]
    )


async def send_admin(context: ContextTypes.DEFAULT_TYPE, text, **kw):
    await context.bot.send_message(ADMIN_CHAT_ID, text, parse_mode="Markdown", **kw)


def fmt_submission(sub) -> str:
    data = json.loads(sub["data"])
    lines = [f"*{sub['role'].upper()} #{sub['id']}*"]
    uname = f"@{sub['username']}" if sub["username"] else f"id {sub['chat_id']}"
    lines.append(f"from: {uname}")
    for k, v in data.items():
        lines.append(f"• {k}: {v}")
    lines.append(f"ID doc: {'yes' if sub['id_file'] else 'not provided'}")
    lines.append(f"NDA accepted: {sub['nda_ts'] or 'no'}")
    lines.append(f"verified: {'yes' if sub['verified'] else 'NO — /verify ' + str(sub['id'])}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# /start and role selection
# --------------------------------------------------------------------------- #

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔎 I'm a client — I want an experience", callback_data="role:client")],
            [InlineKeyboardButton("✨ I'm an angel — I provide experiences", callback_data="role:angel")],
        ]
    )
    await update.message.reply_text(
        f"Welcome to *{BRAND}*.\n\n"
        "I'm the intake agent. I match clients with angels, and I hold both "
        "sides' details privately until the NDA is signed.\n\n"
        "Which are you?",
        parse_mode="Markdown",
        reply_markup=kb,
    )


async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"This chat id is: {update.effective_chat.id}")


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    msg = update.message or (update.callback_query and update.callback_query.message)
    if msg:
        await msg.reply_text("Cancelled. Nothing was saved. Send /start to begin again.",
                             reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


# --------------------------------------------------------------------------- #
# Client intake
# --------------------------------------------------------------------------- #

async def client_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data.clear()
    context.user_data["role"] = "client"
    context.user_data["data"] = {}
    kb = ReplyKeyboardMarkup(
        [["Custom experience", "Pre-made experience"]],
        one_time_keyboard=True, resize_keyboard=True,
    )
    await q.message.reply_text(
        "Great. First — do you want a *custom* experience built for you, or a "
        "*pre-made* one from our list?",
        parse_mode="Markdown", reply_markup=kb,
    )
    return C_TYPE


async def client_type(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["experience"] = update.message.text.strip()
    await update.message.reply_text(
        "Describe what you're after in a sentence or two — vibe, occasion, what "
        "a good night looks like.",
        reply_markup=ReplyKeyboardRemove(),
    )
    return C_DESC


async def client_desc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["brief"] = update.message.text.strip()
    await update.message.reply_text("What's your budget? (a number or a range, e.g. £300–500)")
    return C_BUDGET


async def client_budget(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["budget"] = update.message.text.strip()
    await update.message.reply_text("Which city / location?")
    return C_CITY


async def client_city(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["city"] = update.message.text.strip()
    await update.message.reply_text(
        "Any hard limits or things that are off the table? (type *none* if not)",
        parse_mode="Markdown",
    )
    return C_LIMITS


async def client_limits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["limits"] = update.message.text.strip()
    await update.message.reply_text(
        "ID check. Send a photo of your ID now, or type /skip to have the agent "
        "verify you another way. Your ID goes to the agent only — never the other party."
    )
    return C_ID


async def client_id_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    photo = update.message.photo[-1]
    context.user_data["id_file"] = photo.file_id
    await update.message.reply_text("Got it, thanks.")
    return await show_nda(update, context)


async def client_id_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["id_file"] = None
    return await show_nda(update, context)


# --------------------------------------------------------------------------- #
# Angel intake
# --------------------------------------------------------------------------- #

async def angel_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.user_data.clear()
    context.user_data["role"] = "angel"
    context.user_data["data"] = {}
    await q.message.reply_text(
        "Welcome. What do you offer — your skillset and the kind of experiences "
        "you're willing to deliver?"
    )
    return A_SKILL


async def angel_skill(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["skillset"] = update.message.text.strip()
    await update.message.reply_text("What's the cost of your time? (your rate / how you price)")
    return A_COST


async def angel_cost(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["cost"] = update.message.text.strip()
    await update.message.reply_text(
        "What stage name should clients see? (your real details stay with the agent)"
    )
    return A_STAGE


async def angel_stage(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["stage_name"] = update.message.text.strip()
    await update.message.reply_text("Which city / area do you cover?")
    return A_CITY


async def angel_city(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["data"]["city"] = update.message.text.strip()
    await update.message.reply_text(
        "ID verify. Send a photo of your ID now, or type /skip to verify another "
        "way. It goes to the agent only."
    )
    return A_ID


async def angel_id_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    photo = update.message.photo[-1]
    context.user_data["id_file"] = photo.file_id
    await update.message.reply_text("Got it, thanks.")
    return await show_nda(update, context)


async def angel_id_skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["id_file"] = None
    return await show_nda(update, context)


# --------------------------------------------------------------------------- #
# Shared NDA gate + finalize
# --------------------------------------------------------------------------- #

async def show_nda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(NDA_TEXT, parse_mode="Markdown", reply_markup=nda_keyboard())
    return C_NDA if context.user_data["role"] == "client" else A_NDA


async def nda_decision(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "nda:cancel":
        context.user_data.clear()
        await q.edit_message_text("No problem — discarded. Send /start if you change your mind.")
        return ConversationHandler.END

    role = context.user_data["role"]
    data = context.user_data["data"]
    id_file = context.user_data.get("id_file")
    sub_id = save_submission(
        role=role,
        chat_id=q.message.chat.id,
        username=q.from_user.username,
        data=data,
        id_file=id_file,
        nda_ts=now(),
    )

    await q.edit_message_text(
        "✅ Submitted. The agent will verify your details and be in touch here "
        "if there's a match. Nothing is shared with anyone else until then."
    )

    # Notify the agent.
    sub = get_submission(sub_id)
    await send_admin(context, "🆕 New submission\n\n" + fmt_submission(sub))
    if id_file:
        try:
            await context.bot.send_photo(
                ADMIN_CHAT_ID, id_file, caption=f"ID for {role} #{sub_id}"
            )
        except Exception as e:  # noqa: BLE001
            log.warning("could not forward ID photo: %s", e)

    context.user_data.clear()
    return ConversationHandler.END


# --------------------------------------------------------------------------- #
# Agent (admin) commands
# --------------------------------------------------------------------------- #

async def admin_only(update: Update) -> bool:
    if not is_admin(update):
        await update.message.reply_text("That command is for the agent only.")
        return False
    return True


async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update):
        return
    subs = list_submissions(verified=0)
    if not subs:
        await update.message.reply_text("Nothing pending verification.")
        return
    for sub in subs:
        await update.message.reply_text(fmt_submission(sub), parse_mode="Markdown")


async def verify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await admin_only(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /verify <submission_id>")
        return
    sub_id = int(context.args[0])
    sub = get_submission(sub_id)
    if not sub:
        await update.message.reply_text("No submission with that id.")
        return
    set_verified(sub_id, 1)
    await update.message.reply_text(f"Verified {sub['role']} #{sub_id}.")
    try:
        await context.bot.send_message(
            sub["chat_id"], "You're verified. We'll message you here when there's a match."
        )
    except Exception:  # noqa: BLE001
        pass


async def list_role(update: Update, context: ContextTypes.DEFAULT_TYPE, role):
    if not await admin_only(update):
        return
    subs = list_submissions(role=role, verified=1)
    if not subs:
        await update.message.reply_text(f"No verified {role}s yet.")
        return
    for sub in subs:
        await update.message.reply_text(fmt_submission(sub), parse_mode="Markdown")


async def clients(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await list_role(update, context, "client")


async def angels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await list_role(update, context, "angel")


async def match(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/match <client_id> <angel_id> — opens an NDA confirm with both sides."""
    if not await admin_only(update):
        return
    if len(context.args) != 2:
        await update.message.reply_text("Usage: /match <client_id> <angel_id>")
        return
    client_id, angel_id = int(context.args[0]), int(context.args[1])
    c, a = get_submission(client_id), get_submission(angel_id)
    if not c or c["role"] != "client":
        await update.message.reply_text(f"#{client_id} is not a client.")
        return
    if not a or a["role"] != "angel":
        await update.message.reply_text(f"#{angel_id} is not an angel.")
        return
    if not (c["verified"] and a["verified"]):
        await update.message.reply_text("Both sides must be verified first (/verify).")
        return

    match_id = create_match(client_id, angel_id)
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("✅ Confirm & accept NDA", callback_data=f"m:{match_id}:client")]]
    )
    kb_a = InlineKeyboardMarkup(
        [[InlineKeyboardButton("✅ Confirm & accept NDA", callback_data=f"m:{match_id}:angel")]]
    )
    a_data = json.loads(a["data"])
    c_data = json.loads(c["data"])
    await context.bot.send_message(
        c["chat_id"],
        "We think we've found a match for you. Here's the outline — no identities "
        f"yet:\n\n• {a_data.get('skillset','')}\n• Area: {a_data.get('city','')}\n"
        f"• Rate: {a_data.get('cost','')}\n\nConfirm to accept the NDA and proceed.",
        reply_markup=kb,
    )
    await context.bot.send_message(
        a["chat_id"],
        "A client is interested. Outline:\n\n"
        f"• {c_data.get('experience','')}: {c_data.get('brief','')}\n"
        f"• Area: {c_data.get('city','')}\n• Budget: {c_data.get('budget','')}\n"
        f"• Limits: {c_data.get('limits','')}\n\nConfirm to accept the NDA and proceed.",
        reply_markup=kb_a,
    )
    await update.message.reply_text(
        f"Match #{match_id} sent to client #{client_id} and angel #{angel_id}. "
        "You'll be told when both confirm."
    )


async def match_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    _, match_id, side = q.data.split(":")
    match_id = int(match_id)
    set_match_ok(match_id, side)
    await q.edit_message_text("✅ Confirmed. Waiting on the other side; the agent will take it from here.")

    m = get_match(match_id)
    if m and m["client_ok"] and m["angel_ok"]:
        c = get_submission(m["client_id"])
        a = get_submission(m["angel_id"])
        c_u = f"@{c['username']}" if c["username"] else f"id {c['chat_id']}"
        a_u = f"@{a['username']}" if a["username"] else f"id {a['chat_id']}"
        await send_admin(
            context,
            f"🎉 Match #{match_id} — both sides accepted the NDA.\n\n"
            f"Client #{c['id']} ({c_u})\nAngel #{a['id']} ({a_u})\n\n"
            "You're cleared to broker the reveal and booking.",
        )


# --------------------------------------------------------------------------- #
# Wiring
# --------------------------------------------------------------------------- #

def build_app() -> Application:
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    client_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(client_entry, pattern="^role:client$")],
        states={
            C_TYPE: [MessageHandler(filters.TEXT & ~filters.COMMAND, client_type)],
            C_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, client_desc)],
            C_BUDGET: [MessageHandler(filters.TEXT & ~filters.COMMAND, client_budget)],
            C_CITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, client_city)],
            C_LIMITS: [MessageHandler(filters.TEXT & ~filters.COMMAND, client_limits)],
            C_ID: [
                MessageHandler(filters.PHOTO, client_id_photo),
                CommandHandler("skip", client_id_skip),
            ],
            C_NDA: [CallbackQueryHandler(nda_decision, pattern="^nda:")],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

    angel_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(angel_entry, pattern="^role:angel$")],
        states={
            A_SKILL: [MessageHandler(filters.TEXT & ~filters.COMMAND, angel_skill)],
            A_COST: [MessageHandler(filters.TEXT & ~filters.COMMAND, angel_cost)],
            A_STAGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, angel_stage)],
            A_CITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, angel_city)],
            A_ID: [
                MessageHandler(filters.PHOTO, angel_id_photo),
                CommandHandler("skip", angel_id_skip),
            ],
            A_NDA: [CallbackQueryHandler(nda_decision, pattern="^nda:")],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("whoami", whoami))
    app.add_handler(client_conv)
    app.add_handler(angel_conv)

    # Agent commands
    app.add_handler(CommandHandler("pending", pending))
    app.add_handler(CommandHandler("verify", verify))
    app.add_handler(CommandHandler("clients", clients))
    app.add_handler(CommandHandler("angels", angels))
    app.add_handler(CommandHandler("match", match))
    app.add_handler(CallbackQueryHandler(match_confirm, pattern="^m:"))

    return app


def main():
    app = build_app()
    log.info("TFx bot starting…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
