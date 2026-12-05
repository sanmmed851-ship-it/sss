import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import Forbidden
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, filters

BOT_TOKEN = os.environ["BOT_TOKEN"]
TZ = ZoneInfo(os.getenv("TIMEZONE", "Africa/Lagos"))
DB_PATH = os.getenv("DB_PATH", "assistant.db")
LIMIT = 30

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # keeps the token out of logs
log = logging.getLogger("assistant")

db = sqlite3.connect(DB_PATH)
db.executescript("""
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT, done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT, due REAL, daily INTEGER);
""")

HELP = (
    "📝 Tasks\n"
    "/add Buy bread\n"
    "/tasks - view, complete or delete\n\n"
    "⏰ Reminders\n"
    "/remind 30m Call John (m, h or d)\n"
    "/at 18:30 Study\n"
    "/daily 07:00 Exercise\n"
    "/reminders - view or cancel\n\n"
    "🔒 /privacy  /deletedata\n\n"
    f"Times use the {TZ.key} time zone."
)


def now():
    return datetime.now(TZ)


def next_time(value):
    """Turn HH:MM into the next matching date and time."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", value)
    if not match:
        return None
    hour, minute = int(match[1]), int(match[2])
    if hour > 23 or minute > 59:
        return None
    due = now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    return due if due > now() else due + timedelta(days=1)


def after(value):
    """Turn 30m, 2h or 1d into a future date and time."""
    match = re.fullmatch(r"([1-9]\d{0,3})([mhd])", value.lower())
    if not match:
        return None
    unit = {"m": "minutes", "h": "hours", "d": "days"}[match[2]]
    return now() + timedelta(**{unit: int(match[1])})


def full(table, user_id):
    extra = " AND done=0" if table == "tasks" else ""
    query = f"SELECT COUNT(*) FROM {table} WHERE user_id=?{extra}"
    return db.execute(query, (user_id,)).fetchone()[0] >= LIMIT


def task_view(user_id):
    rows = db.execute("SELECT id, text, done FROM tasks WHERE user_id=? ORDER BY done, id LIMIT 40",
                      (user_id,)).fetchall()
    if not rows:
        return "You have no tasks. Add one with /add Buy bread", None
    lines, buttons = ["📝 Your tasks", ""], []
    for number, (task_id, text, done) in enumerate(rows, 1):
        lines.append(f"{number}. {'✅' if done else '⬜'} {text[:80]}")
        row = [] if done else [InlineKeyboardButton(f"✅ Done {number}", callback_data=f"done:{task_id}")]
        row.append(InlineKeyboardButton(f"🗑 Delete {number}", callback_data=f"deltask:{task_id}"))
        buttons.append(row)
    return "\n".join(lines), InlineKeyboardMarkup(buttons)


def reminder_view(user_id):
    rows = db.execute("SELECT id, text, due, daily FROM reminders WHERE user_id=? ORDER BY due",
                      (user_id,)).fetchall()
    if not rows:
        return "You have no reminders. Try /remind 30m Call John", None
    lines, buttons = ["⏰ Your reminders", ""], []
    for number, (reminder_id, text, due, daily) in enumerate(rows, 1):
        when = datetime.fromtimestamp(due, TZ)
        label = f"Daily {when:%H:%M}" if daily else f"{when:%d %b %H:%M}"
        lines.append(f"{number}. {label} - {text[:80]}")
        buttons.append([InlineKeyboardButton(f"❌ Cancel {number}", callback_data=f"delrem:{reminder_id}")])
    return "\n".join(lines), InlineKeyboardMarkup(buttons)


async def reply(update, text, markup=None):
    await update.effective_message.reply_text(text, reply_markup=markup)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reply(update, "👋 Welcome to your Daily Assistant\n\n" + HELP)


async def add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args).strip()[:200]
    user_id = update.effective_user.id
    if not text:
        await reply(update, "Example: /add Buy bread")
    elif full("tasks", user_id):
        await reply(update, "Your task list is full. Complete or delete some first.")
    else:
        with db:
            db.execute("INSERT INTO tasks (user_id, text) VALUES (?, ?)", (user_id, text))
        await reply(update, f"Task added: {text}\nSee all with /tasks")


async def create_reminder(update, context, parse, daily, example):
    due = parse(context.args[0]) if context.args else None
    text = " ".join(context.args[1:]).strip()[:200]
    user_id = update.effective_user.id
    if not due or not text:
        await reply(update, f"Example: {example}")
    elif full("reminders", user_id):
        await reply(update, "You have too many reminders. Cancel some first.")
    else:
        with db:
            db.execute("INSERT INTO reminders (user_id, text, due, daily) VALUES (?, ?, ?, ?)",
                       (user_id, text, due.timestamp(), daily))
        repeat = " and every day after" if daily else ""
        await reply(update, f"⏰ I will remind you on {due:%d %b at %H:%M}{repeat}: {text}")


async def remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await create_reminder(update, context, after, 0, "/remind 30m Call John")


async def at(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await create_reminder(update, context, next_time, 0, "/at 18:30 Study")


async def daily(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await create_reminder(update, context, next_time, 1, "/daily 07:00 Exercise")


async def tasks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reply(update, *task_view(update.effective_user.id))


async def reminders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reply(update, *reminder_view(update.effective_user.id))


async def privacy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reply(update, "🔒 This bot stores your Telegram user ID, tasks and reminders so it can work. "
                        "Send /deletedata to erase them.")


async def delete_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    with db:
        db.execute("DELETE FROM tasks WHERE user_id=?", (user_id,))
        db.execute("DELETE FROM reminders WHERE user_id=?", (user_id,))
    await reply(update, "Your tasks and reminders have been deleted.")


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    action, item_id = query.data.split(":")
    user_id = query.from_user.id
    sql = {
        "done": "UPDATE tasks SET done=1 WHERE id=? AND user_id=?",
        "deltask": "DELETE FROM tasks WHERE id=? AND user_id=?",
        "delrem": "DELETE FROM reminders WHERE id=? AND user_id=?",
    }[action]
    with db:
        changed = db.execute(sql, (int(item_id), user_id)).rowcount
    if changed:
        view = reminder_view if action == "delrem" else task_view
        text, markup = view(user_id)
        await query.edit_message_text(text, reply_markup=markup)


async def send_due(context: ContextTypes.DEFAULT_TYPE):
    current = now().timestamp()
    rows = db.execute("SELECT id, user_id, text, due, daily FROM reminders WHERE due<=?",
                      (current,)).fetchall()
    for reminder_id, user_id, text, due, repeat in rows:
        try:
            await context.bot.send_message(user_id, f"⏰ Reminder: {text}")
        except Forbidden:
            repeat = 0  # the user blocked the bot
        except Exception as error:
            log.warning("Reminder not sent, will retry: %s", error)
            continue
        with db:
            if repeat:
                while due <= current:
                    due = (datetime.fromtimestamp(due, TZ) + timedelta(days=1)).timestamp()
                db.execute("UPDATE reminders SET due=? WHERE id=?", (due, reminder_id))
            else:
                db.execute("DELETE FROM reminders WHERE id=?", (reminder_id,))


async def set_commands(app):
    await app.bot.set_my_commands([BotCommand(c, d) for c, d in [
        ("start", "Open the assistant"), ("add", "Add a task"), ("tasks", "View my tasks"),
        ("remind", "Remind me after some time"), ("at", "Remind me at a time"),
        ("daily", "Set a daily reminder"), ("reminders", "View my reminders"),
        ("privacy", "Privacy information"), ("deletedata", "Delete my data"),
    ]])


def main():
    app = Application.builder().token(BOT_TOKEN).post_init(set_commands).build()
    for name, handler in [
        ("start", start), ("help", start), ("add", add), ("tasks", tasks), ("remind", remind),
        ("at", at), ("daily", daily), ("reminders", reminders), ("privacy", privacy),
        ("deletedata", delete_data),
    ]:
        app.add_handler(CommandHandler(name, handler, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_button))
    app.job_queue.run_repeating(send_due, interval=20, first=5)
    app.run_polling()


if __name__ == "__main__":
    main()
