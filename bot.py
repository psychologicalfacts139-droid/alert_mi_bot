import logging
import json
import os
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

# ── CONFIG ──────────────────────────────────────────────────────────────────
TOKEN = "8579230102:AAGaWn-7oWj2eKC3brs-fCTg93lmXXz4xpc"
TZ = ZoneInfo("Asia/Colombo")

CANDLE_TIMES = ["10:30", "14:30", "18:30"]   # HH:MM Sri Lanka time
DATA_FILE = "bot_data.json"

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger(__name__)


# ── STATE ────────────────────────────────────────────────────────────────────
# Persisted to bot_data.json so restarts don't lose stats
def load_data() -> dict:
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE) as f:
            return json.load(f)
    return {
        "state": "IDLE",
        "chat_id": None,
        "stats": {
            "total_4H_alerts": 0,
            "something_clicks": 0,
            "nothing_clicks": 0,
            "active_30min_cycles": 0,
        },
        "report_start": str(date.today()),
    }


def save_data(data: dict):
    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=2)


DATA = load_data()


# ── HELPERS ──────────────────────────────────────────────────────────────────
def now_sl() -> datetime:
    return datetime.now(TZ)


def hhmm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def candle_times_today() -> list[datetime]:
    today = now_sl().date()
    times = []
    for t in CANDLE_TIMES:
        h, m = map(int, t.split(":"))
        times.append(datetime(today.year, today.month, today.day, h, m, tzinfo=TZ))
    return times


def next_candle_after(dt: datetime):
    """Return the next candle datetime strictly after dt, or None."""
    for ct in candle_times_today():
        if ct > dt:
            return ct
    # Check tomorrow's first candle
    tomorrow = dt.date() + timedelta(days=1)
    h, m = map(int, CANDLE_TIMES[0].split(":"))
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, h, m, tzinfo=TZ)


def something_nothing_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("📈 Something", callback_data="SOMETHING"),
        InlineKeyboardButton("😶 Nothing",   callback_data="NOTHING"),
    ]])


def engagement_level(something: int, total: int) -> str:
    if total == 0:
        return "LOW"
    ratio = something / total
    if ratio >= 0.6:
        return "HIGH"
    if ratio >= 0.3:
        return "MEDIUM"
    return "LOW"


def behavior_pattern(something: int, nothing: int) -> str:
    if something == 0 and nothing == 0:
        return "MIXED"
    if something > nothing * 1.5:
        return "ACTIVE"
    if nothing > something * 1.5:
        return "PASSIVE"
    return "MIXED"


# ── CANDLE ALERT JOB ─────────────────────────────────────────────────────────
async def candle_alert_job(context: ContextTypes.DEFAULT_TYPE):
    chat_id = DATA.get("chat_id")
    if not chat_id:
        return

    # Cancel any running 30-min loop first (hard stop handled by scheduler)
    _cancel_loop_jobs(context)

    DATA["state"] = "AWAIT_DECISION"
    DATA["stats"]["total_4H_alerts"] += 1
    save_data(DATA)

    now = now_sl()
    await context.bot.send_message(
        chat_id=chat_id,
        text=f"🕯 *4H Candle Alert* — {hhmm(now)} LK\nNew candle opened. Anything on the chart?",
        parse_mode="Markdown",
        reply_markup=something_nothing_kb(),
    )
    log.info("Candle alert sent at %s", hhmm(now))


# ── 30-MIN LOOP JOB ──────────────────────────────────────────────────────────
async def loop_alert_job(context: ContextTypes.DEFAULT_TYPE):
    chat_id = DATA.get("chat_id")
    if not chat_id:
        return

    if DATA["state"] != "ACTIVE_30MIN_LOOP":
        return

    # Hard stop: if next candle has passed, kill loop
    now = now_sl()
    nc = next_candle_after(context.job.data["loop_start"])
    if nc and now >= nc:
        DATA["state"] = "IDLE"
        save_data(DATA)
        _cancel_loop_jobs(context)
        await context.bot.send_message(chat_id=chat_id, text="⏹ Loop stopped — next candle reached.")
        return

    DATA["stats"]["active_30min_cycles"] += 1
    save_data(DATA)

    await context.bot.send_message(
        chat_id=chat_id,
        text=f"⏱ *30-min Check* — {hhmm(now)} LK\nStill watching? Anything happening?",
        parse_mode="Markdown",
        reply_markup=something_nothing_kb(),
    )
    log.info("30-min loop alert sent at %s", hhmm(now))


def _cancel_loop_jobs(context: ContextTypes.DEFAULT_TYPE):
    current = context.job_queue.jobs()
    for job in current:
        if job.name == "loop_alert":
            job.schedule_removal()


# ── CALLBACK HANDLER ─────────────────────────────────────────────────────────
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    choice = query.data  # "SOMETHING" or "NOTHING"

    if DATA["state"] not in ("AWAIT_DECISION", "ACTIVE_30MIN_LOOP"):
        await query.edit_message_reply_markup(reply_markup=None)
        return

    if choice == "NOTHING":
        DATA["stats"]["nothing_clicks"] += 1
        DATA["state"] = "IDLE"
        save_data(DATA)
        _cancel_loop_jobs(context)
        await query.edit_message_text("😶 Nothing — got it. Watching next candle.")

    elif choice == "SOMETHING":
        DATA["stats"]["something_clicks"] += 1
        DATA["state"] = "ACTIVE_30MIN_LOOP"
        save_data(DATA)

        loop_start = now_sl()
        next_run = loop_start + timedelta(minutes=30)

        # Remove old loop jobs and schedule fresh one
        _cancel_loop_jobs(context)
        context.job_queue.run_once(
            loop_alert_job,
            when=next_run,
            name="loop_alert",
            data={"loop_start": loop_start},
            chat_id=DATA["chat_id"],
        )

        await query.edit_message_text(
            f"📈 Something noted! Next check at *{hhmm(next_run)}* LK.",
            parse_mode="Markdown",
        )
        log.info("30-min loop started, next at %s", hhmm(next_run))


# ── WEEKLY REPORT JOB ────────────────────────────────────────────────────────
async def weekly_report_job(context: ContextTypes.DEFAULT_TYPE):
    chat_id = DATA.get("chat_id")
    if not chat_id:
        return

    s = DATA["stats"]
    total = s["something_clicks"] + s["nothing_clicks"]
    eng   = engagement_level(s["something_clicks"], total)
    pat   = behavior_pattern(s["something_clicks"], s["nothing_clicks"])

    report = (
        "📊 *Weekly Report*\n"
        "```\n"
        f"WEEKLY_REPORT {{\n"
        f"  alerts:            {s['total_4H_alerts']},\n"
        f"  something:         {s['something_clicks']},\n"
        f"  nothing:           {s['nothing_clicks']},\n"
        f"  cycles:            {s['active_30min_cycles']},\n"
        f"  engagement_level:  {eng},\n"
        f"  behavior_pattern:  {pat}\n"
        f"}}\n"
        "```"
    )

    await context.bot.send_message(chat_id=chat_id, text=report, parse_mode="Markdown")

    # Reset stats for next cycle
    DATA["stats"] = {
        "total_4H_alerts": 0,
        "something_clicks": 0,
        "nothing_clicks": 0,
        "active_30min_cycles": 0,
    }
    DATA["report_start"] = str(date.today())
    save_data(DATA)
    log.info("Weekly report sent and stats reset.")


# ── COMMANDS ─────────────────────────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    DATA["chat_id"] = update.effective_chat.id
    save_data(DATA)
    await update.message.reply_text(
        "✅ *4H Candle Alert Bot active!*\n\n"
        "I'll ping you at 10:30, 14:30, 18:30 LK time.\n"
        "Commands:\n"
        "/status — current state\n"
        "/stats  — this week's stats\n"
        "/report — send weekly report now\n"
        "/reset  — reset stats",
        parse_mode="Markdown",
    )
    log.info("Bot registered for chat_id %s", DATA["chat_id"])


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"🔹 State: `{DATA['state']}`\n"
        f"🕐 Time: `{hhmm(now_sl())}` LK",
        parse_mode="Markdown",
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = DATA["stats"]
    total = s["something_clicks"] + s["nothing_clicks"]
    eng = engagement_level(s["something_clicks"], total)
    pat = behavior_pattern(s["something_clicks"], s["nothing_clicks"])
    await update.message.reply_text(
        f"📈 *This week's stats*\n"
        f"4H Alerts:    `{s['total_4H_alerts']}`\n"
        f"Something:    `{s['something_clicks']}`\n"
        f"Nothing:      `{s['nothing_clicks']}`\n"
        f"30m Cycles:   `{s['active_30min_cycles']}`\n"
        f"Engagement:   `{eng}`\n"
        f"Pattern:      `{pat}`",
        parse_mode="Markdown",
    )


async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await weekly_report_job(context)


async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    DATA["stats"] = {
        "total_4H_alerts": 0,
        "something_clicks": 0,
        "nothing_clicks": 0,
        "active_30min_cycles": 0,
    }
    DATA["report_start"] = str(date.today())
    save_data(DATA)
    await update.message.reply_text("✅ Stats reset.")


# ── SCHEDULE CANDLE JOBS ─────────────────────────────────────────────────────
def schedule_candle_jobs(app: Application):
    jq = app.job_queue
    for t in CANDLE_TIMES:
        h, m = map(int, t.split(":"))
        jq.run_daily(
            candle_alert_job,
            time=datetime.now(TZ).replace(hour=h, minute=m, second=0, microsecond=0).timetz(),
            name=f"candle_{t}",
        )
        log.info("Scheduled candle job at %s LK", t)

    # Weekly report — every 7 days at 20:00 LK
    jq.run_repeating(
        weekly_report_job,
        interval=timedelta(days=7),
        first=datetime.now(TZ).replace(hour=20, minute=0, second=0, microsecond=0).timetz(),
        name="weekly_report",
    )
    log.info("Weekly report job scheduled.")


# ── MAIN ─────────────────────────────────────────────────────────────────────
def main():
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start",  start))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("stats",  stats_cmd))
    app.add_handler(CommandHandler("report", report_cmd))
    app.add_handler(CommandHandler("reset",  reset_cmd))
    app.add_handler(CallbackQueryHandler(button_handler))

    schedule_candle_jobs(app)

    log.info("Bot starting...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
