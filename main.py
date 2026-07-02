import os
import re
import random
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telegram import (
    Update,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
CHANNEL_ID = os.getenv("CHANNEL_ID", "")
TZ = ZoneInfo("Europe/Madrid")

URL_RE = re.compile(r"https?://[^\s<>\"]+", re.IGNORECASE)

sessions = {}
scheduled = []


def session(user_id: int) -> dict:
    if user_id not in sessions:
        sessions[user_id] = {
            "step": "idle",
            "messages": [],
            "new_link": "",
            "start": "",
            "end": "",
        }
    return sessions[user_id]


def reset_session(user_id: int):
    sessions[user_id] = {
        "step": "idle",
        "messages": [],
        "new_link": "",
        "start": "",
        "end": "",
    }


def allowed(update: Update) -> bool:
    if OWNER_ID == 0:
        return True
    return bool(update.effective_user and update.effective_user.id == OWNER_ID)


async def deny_if_needed(update: Update) -> bool:
    if not allowed(update):
        if update.effective_message:
            await update.effective_message.reply_text("⛔ No tienes permiso para usar este bot.")
        return True
    return False


def main_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🟢 Nueva promoción", callback_data="new")],
        [
            InlineKeyboardButton("👀 Vista previa", callback_data="preview"),
            InlineKeyboardButton("🚀 Programar", callback_data="schedule"),
        ],
        [
            InlineKeyboardButton("📅 Ver programadas", callback_data="list"),
            InlineKeyboardButton("🗑 Borrar", callback_data="clear"),
        ],
    ])


def collecting_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ He terminado", callback_data="finish")],
        [InlineKeyboardButton("🗑 Borrar", callback_data="clear")],
    ])


def ready_menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👀 Vista previa", callback_data="preview")],
        [InlineKeyboardButton("🚀 Programar", callback_data="schedule")],
        [InlineKeyboardButton("🗑 Borrar", callback_data="clear")],
    ])


def get_html_text(msg):
    return getattr(msg, "html_text", None) or msg.text or ""


def get_html_caption(msg):
    return getattr(msg, "caption_html", None) or msg.caption or ""


def replace_links(text: str, new_link: str):
    if not text:
        return "", 0
    return URL_RE.subn(new_link, text)


def count_links(text: str):
    return len(URL_RE.findall(text or ""))


def extract_url_buttons(msg):
    """
    Telegram no siempre entrega botones al reenviar mensajes.
    Si los entrega y son botones URL, los guardamos.
    """
    markup = getattr(msg, "reply_markup", None)
    if not markup or not getattr(markup, "inline_keyboard", None):
        return []

    rows = []
    for row in markup.inline_keyboard:
        new_row = []
        for b in row:
            if getattr(b, "url", None):
                new_row.append({"text": b.text, "url": b.url})
        if new_row:
            rows.append(new_row)
    return rows


def build_buttons(buttons, new_link):
    if not buttons:
        return None
    rows = []
    for row in buttons:
        rows.append([InlineKeyboardButton(b["text"], url=new_link) for b in row])
    return InlineKeyboardMarkup(rows)


def save_message(msg):
    buttons = extract_url_buttons(msg)

    if msg.text:
        return {
            "type": "text",
            "html": get_html_text(msg),
            "file_id": "",
            "buttons": buttons,
        }

    if msg.photo:
        return {
            "type": "photo",
            "html": get_html_caption(msg),
            "file_id": msg.photo[-1].file_id,
            "buttons": buttons,
        }

    if msg.video:
        return {
            "type": "video",
            "html": get_html_caption(msg),
            "file_id": msg.video.file_id,
            "buttons": buttons,
        }

    if msg.animation:
        return {
            "type": "animation",
            "html": get_html_caption(msg),
            "file_id": msg.animation.file_id,
            "buttons": buttons,
        }

    if msg.document:
        return {
            "type": "document",
            "html": get_html_caption(msg),
            "file_id": msg.document.file_id,
            "buttons": buttons,
        }

    return None


async def send_item(bot, chat_id, item, new_link):
    html, _ = replace_links(item.get("html", ""), new_link)
    markup = build_buttons(item.get("buttons", []), new_link)

    if item["type"] == "text":
        await bot.send_message(
            chat_id=chat_id,
            text=html,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
            disable_web_page_preview=False,
        )

    elif item["type"] == "photo":
        await bot.send_photo(
            chat_id=chat_id,
            photo=item["file_id"],
            caption=html or None,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )

    elif item["type"] == "video":
        await bot.send_video(
            chat_id=chat_id,
            video=item["file_id"],
            caption=html or None,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )

    elif item["type"] == "animation":
        await bot.send_animation(
            chat_id=chat_id,
            animation=item["file_id"],
            caption=html or None,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )

    elif item["type"] == "document":
        await bot.send_document(
            chat_id=chat_id,
            document=item["file_id"],
            caption=html or None,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )


def parse_hour(value: str):
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError("Formato incorrecto")
    h = int(parts[0])
    m = int(parts[1])
    if h < 0 or h > 23 or m < 0 or m > 59:
        raise ValueError("Hora incorrecta")
    return h, m


def build_times(start_txt, end_txt, total):
    now = datetime.now(TZ)
    sh, sm = parse_hour(start_txt)
    eh, em = parse_hour(end_txt)

    start = now.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end = now.replace(hour=eh, minute=em, second=0, microsecond=0)

    if start <= now:
        start += timedelta(days=1)
        end += timedelta(days=1)

    if end <= start:
        end += timedelta(days=1)

    if total <= 1:
        return [start]

    duration = (end - start).total_seconds()
    interval = duration / (total - 1)
    times = []

    for i in range(total):
        seconds = interval * i
        if i not in (0, total - 1):
            variation = min(interval * 0.25, 180)
            seconds += random.uniform(-variation, variation)
        times.append(start + timedelta(seconds=seconds))

    times = sorted(times)
    times[0] = start
    times[-1] = end
    return times


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_needed(update):
        return

    user_id = update.effective_user.id
    await update.effective_message.reply_text(
        "👑 <b>Bot Imperio Tipster</b>\n\n"
        f"Tu ID de Telegram es:\n<code>{user_id}</code>\n\n"
        "Pulsa <b>🟢 Nueva promoción</b> para empezar.",
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu(),
    )


async def button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if await deny_if_needed(update):
        return

    user_id = query.from_user.id
    s = session(user_id)
    action = query.data

    if action == "new":
        reset_session(user_id)
        s = session(user_id)
        s["step"] = "collecting"
        await query.edit_message_text(
            "🟢 <b>Nueva promoción empezada</b>\n\n"
            "Ahora reenvíame todos los mensajes desde <b>Mensajes guardados</b>, en orden.\n\n"
            "Cuando termines pulsa <b>✅ He terminado</b>.",
            parse_mode=ParseMode.HTML,
            reply_markup=collecting_menu(),
        )
        return

    if action == "finish":
        if not s["messages"]:
            await query.edit_message_text(
                "Todavía no has enviado ningún mensaje.",
                reply_markup=collecting_menu(),
            )
            return

        s["step"] = "waiting_link"
        await query.edit_message_text(
            f"✅ He guardado <b>{len(s['messages'])}</b> mensajes.\n\n"
            "Ahora pégame el enlace nuevo.",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "preview":
        if not s["messages"]:
            await query.edit_message_text("Todavía no hay mensajes guardados.", reply_markup=main_menu())
            return

        text_links = sum(count_links(i.get("html", "")) for i in s["messages"])
        button_msgs = sum(1 for i in s["messages"] if i.get("buttons"))

        await query.edit_message_text(
            "👀 <b>Vista previa</b>\n\n"
            f"Mensajes guardados: <b>{len(s['messages'])}</b>\n"
            f"Enlaces en texto detectados: <b>{text_links}</b>\n"
            f"Mensajes con botón URL detectado: <b>{button_msgs}</b>\n"
            f"Enlace nuevo: <code>{s['new_link'] or 'No puesto'}</code>\n"
            f"Horario: <b>{s['start'] or '-'} a {s['end'] or '-'}</b>\n\n"
            "Nota: si Telegram no entrega un botón al reenviar, el bot no puede leer ese botón.",
            parse_mode=ParseMode.HTML,
            reply_markup=ready_menu(),
        )

        first = s["messages"][0]
        html, _ = replace_links(first.get("html", ""), s["new_link"] or "ENLACE_NUEVO")
        if html:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text="Primer mensaje quedaría así:\n\n" + html[:3500],
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        return

    if action == "schedule":
        if not CHANNEL_ID:
            await query.edit_message_text(
                "Falta configurar el canal en Render.\n\n"
                "Cuando lleguemos a Render pondremos CHANNEL_ID.",
                reply_markup=main_menu(),
            )
            return

        if not s["messages"]:
            await query.edit_message_text("No hay mensajes guardados.", reply_markup=main_menu())
            return

        if not s["new_link"]:
            s["step"] = "waiting_link"
            await query.edit_message_text("Falta el enlace nuevo. Pégamelo ahora.")
            return

        if not s["start"] or not s["end"]:
            s["step"] = "waiting_times"
            await query.edit_message_text(
                "Falta el horario. Escríbelo así:\n\n<code>15:00 17:00</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        try:
            times = build_times(s["start"], s["end"], len(s["messages"]))
        except Exception:
            s["step"] = "waiting_times"
            await query.edit_message_text(
                "La hora está mal. Escríbela así:\n\n<code>15:00 17:00</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        for idx, (item, send_time) in enumerate(zip(s["messages"], times), start=1):
            job = context.job_queue.run_once(
                send_job,
                when=send_time,
                data={
                    "chat_id": CHANNEL_ID,
                    "item": item,
                    "new_link": s["new_link"],
                    "index": idx,
                },
                name=f"promo_{user_id}_{idx}_{int(send_time.timestamp())}",
            )
            scheduled.append({
                "index": idx,
                "time": send_time.strftime("%d/%m/%Y %H:%M:%S"),
                "job": job.name,
            })

        await query.edit_message_text(
            "✅ <b>Promoción programada</b>\n\n"
            f"Mensajes: <b>{len(s['messages'])}</b>\n"
            f"Primero: <b>{times[0].strftime('%d/%m/%Y %H:%M')}</b>\n"
            f"Último: <b>{times[-1].strftime('%d/%m/%Y %H:%M')}</b>\n"
            "Intervalos: <b>naturales</b>\n\n"
            "Ya puedes cerrar Telegram.",
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu(),
        )
        reset_session(user_id)
        return

    if action == "list":
        if not scheduled:
            await query.edit_message_text("No hay mensajes programados todavía.", reply_markup=main_menu())
            return

        txt = "📅 <b>Programadas</b>\n\n"
        for p in scheduled[-30:]:
            txt += f"{p['index']}. {p['time']}\n"

        await query.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=main_menu())
        return

    if action == "clear":
        reset_session(user_id)
        await query.edit_message_text("🗑 Promoción borrada.", reply_markup=main_menu())
        return


async def send_job(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    await send_item(
        context.bot,
        data["chat_id"],
        data["item"],
        data["new_link"],
    )


async def receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await deny_if_needed(update):
        return

    if not update.effective_message or update.effective_chat.type != "private":
        return

    user_id = update.effective_user.id
    s = session(user_id)
    msg = update.effective_message

    if s["step"] == "collecting":
        item = save_message(msg)
        if not item:
            await msg.reply_text("Este tipo de mensaje todavía no puedo guardarlo. Usa texto, foto, vídeo o GIF.")
            return

        s["messages"].append(item)
        await msg.reply_text(
            f"✅ Guardado. Total: {len(s['messages'])}",
            reply_markup=collecting_menu(),
        )
        return

    if s["step"] == "waiting_link" and msg.text:
        link = msg.text.strip()

        if not link.startswith(("http://", "https://")):
            await msg.reply_text("Pégame un enlace que empiece por https://")
            return

        s["new_link"] = link
        s["step"] = "waiting_times"

        text_links = sum(count_links(i.get("html", "")) for i in s["messages"])
        button_msgs = sum(1 for i in s["messages"] if i.get("buttons"))

        await msg.reply_text(
            "✅ Enlace guardado.\n\n"
            f"Enlaces en texto detectados: <b>{text_links}</b>\n"
            f"Mensajes con botón URL detectado: <b>{button_msgs}</b>\n\n"
            "Ahora dime el horario así:\n\n"
            "<code>15:00 17:00</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    if s["step"] == "waiting_times" and msg.text:
        parts = msg.text.strip().split()
        if len(parts) != 2:
            await msg.reply_text("Escríbelo así:\n\n<code>15:00 17:00</code>", parse_mode=ParseMode.HTML)
            return

        try:
            parse_hour(parts[0])
            parse_hour(parts[1])
        except Exception:
            await msg.reply_text("La hora está mal. Ejemplo:\n\n<code>15:00 17:00</code>", parse_mode=ParseMode.HTML)
            return

        s["start"] = parts[0]
        s["end"] = parts[1]
        s["step"] = "ready"

        await msg.reply_text(
            "✅ Horario guardado.\n\n"
            "Pulsa <b>👀 Vista previa</b> o <b>🚀 Programar</b>.",
            parse_mode=ParseMode.HTML,
            reply_markup=ready_menu(),
        )
        return

    await msg.reply_text(
        "Pulsa <b>🟢 Nueva promoción</b> para empezar.",
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu(),
    )


def main():
    if not BOT_TOKEN:
        raise RuntimeError("Falta BOT_TOKEN")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(button))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, receive))

    print("Bot encendido.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()