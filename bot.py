import os
import re
import json
import time
import base64
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests
import telebot
from telebot import types

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s')

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPO", "1872050-creator/royal-manager").strip()
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://royal-manager.onrender.com").strip()
ADMIN_IDS_RAW = os.environ.get("ADMIN_IDS", "").strip()

ADMIN_IDS = set()
for part in re.split(r'[,\s]+', ADMIN_IDS_RAW):
    if part.isdigit():
        ADMIN_IDS.add(int(part))

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML", threaded=True)

# Состояния пользователей
user_states = {}
state_lock = threading.Lock()

# Очередь задач на сохранение в GitHub, чтобы не блокировать ответы бота
gh_lock = threading.Lock()


class HealthHandler(BaseHTTPRequestHandler):
        def do_HEAD(self):
        self.send_response(200)
        self.end_headers()


    def do_GET(self):
        if self.path in ("/", "/index.html"):
            try:
                with open("index.html", "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                self.end_headers()
                self.wfile.write(content)
                return
            except Exception as e:
                logging.error(f"Error serving index.html: {e}")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    logging.info(f"HTTP server started on port {port}")
    server.serve_forever()


def is_admin(user_id: int) -> bool:
    if not ADMIN_IDS:
        return True
    return user_id in ADMIN_IDS


def main_keyboard(user_id: int):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if WEBAPP_URL:
        kb.add(types.KeyboardButton("⌚ Открыть бутик Royal Time", web_app=types.WebAppInfo(url=WEBAPP_URL)))
    if is_admin(user_id):
        kb.add(types.KeyboardButton("➕ Добавить часы"), types.KeyboardButton("📋 Управление каталогом"))
        kb.add(types.KeyboardButton("🆔 Мой Telegram ID"))
    return kb


def cancel_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add(types.KeyboardButton("❌ Отмена"))
    return kb


def gh_headers():
    return {
        "Authorization": f"token {GITHUB_TOKEN}",
        "Accept": "application/vnd.github.v3+json"
    }


def upload_photo_to_github(file_bytes: bytes, filename: str) -> str:
    path = f"images/{filename}"
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"
    b64_content = base64.b64encode(file_bytes).decode("utf-8")

    sha = None
    r_get = requests.get(url, headers=gh_headers(), timeout=15)
    if r_get.status_code == 200:
        sha = r_get.json().get("sha")

    payload = {
        "message": f"Add watch photo {filename}",
        "content": b64_content
    }
    if sha:
        payload["sha"] = sha

    r_put = requests.put(url, headers=gh_headers(), json=payload, timeout=25)
    if r_put.status_code not in (200, 201):
        raise RuntimeError(f"GitHub image upload failed ({r_put.status_code}): {r_put.text[:200]}")

    return f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/{path}"


def get_watches_from_github():
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/index.html"
    r = requests.get(url, headers=gh_headers(), timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f"GitHub get index.html failed ({r.status_code}): {r.text[:200]}")
    data = r.json()
    sha = data["sha"]
    html_text = base64.b64decode(data["content"]).decode("utf-8")

    m = re.search(r'(const\s+WATCHES\s*=\s*)(\[.*?\])(\s*;)', html_text, flags=re.DOTALL)
    if not m:
        raise RuntimeError("Не найден массив const WATCHES = [...] в index.html")

    watches_list = json.loads(m.group(2))
    return html_text, sha, watches_list, m


def save_watches_to_github(html_text: str, sha: str, watches_list: list, match_obj, commit_msg: str):
    new_json = json.dumps(watches_list, ensure_ascii=False, indent=2)
    updated_html = (
        html_text[:match_obj.start()]
        + match_obj.group(1)
        + new_json
        + match_obj.group(3)
        + html_text[match_obj.end():]
    )

    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/index.html"
    payload = {
        "message": commit_msg,
        "content": base64.b64encode(updated_html.encode("utf-8")).decode("utf-8"),
        "sha": sha
    }
    r_put = requests.put(url, headers=gh_headers(), json=payload, timeout=25)
    if r_put.status_code not in (200, 201):
        raise RuntimeError(f"GitHub update index.html failed ({r_put.status_code}): {r_put.text[:200]}")

    # Обновляем локальный index.html сразу, чтобы HTTP-сервер отдавал свежую версию без ожидания редеплоя
    try:
        with open("index.html", "w", encoding="utf-8") as f:
            f.write(updated_html)
    except Exception as e:
        logging.warning(f"Local index.html write warning: {e}")


@bot.message_handler(commands=["start", "help"])
def cmd_start(message):
    uid = message.from_user.id
    with state_lock:
        user_states.pop(uid, None)

    if is_admin(uid):
        text = (
            "⌚ <b>Royal Time — Панель управления</b>\n\n"
            "Добро пожаловать! Используйте меню ниже для добавления новых моделей с плашкой <b>NEW</b> "
            "или управления текущим каталогом."
        )
    else:
        text = (
            "⌚ <b>Добро пожаловать в бутик Royal Time</b>\n\n"
            "Нажмите кнопку ниже, чтобы открыть каталог эксклюзивных часов и испытать удачу в Часах Привилегий."
        )
    bot.send_message(message.chat.id, text, reply_markup=main_keyboard(uid))


@bot.message_handler(func=lambda m: m.text == "❌ Отмена")
def cmd_cancel(message):
    uid = message.from_user.id
    with state_lock:
        user_states.pop(uid, None)
    bot.send_message(message.chat.id, "Действие отменено.", reply_markup=main_keyboard(uid))


@bot.message_handler(func=lambda m: m.text == "🆔 Мой Telegram ID")
def cmd_my_id(message):
    bot.send_message(
        message.chat.id,
        f"Ваш Telegram ID: <code>{message.from_user.id}</code>",
        reply_markup=main_keyboard(message.from_user.id)
    )


@bot.message_handler(func=lambda m: m.text == "➕ Добавить часы")
def add_watch_start(message):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    with state_lock:
        user_states[uid] = {"step": "photo", "data": {}}
    bot.send_message(
        message.chat.id,
        "📸 <b>Шаг 1 из 6:</b> Отправьте <b>фотографию</b> часов (как фото, не файлом):",
        reply_markup=cancel_keyboard()
    )


@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    with state_lock:
        st = user_states.get(uid)
        if not st or st.get("step") != "photo":
            return
        file_id = message.photo[-1].file_id
        st["data"]["file_id"] = file_id
        st["step"] = "brand"

    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add(
        types.KeyboardButton("Rolex"),
        types.KeyboardButton("Patek Philippe"),
        types.KeyboardButton("Audemars Piguet"),
        types.KeyboardButton("Cartier"),
        types.KeyboardButton("Omega"),
        types.KeyboardButton("❌ Отмена")
    )
    bot.send_message(
        message.chat.id,
        "🏛 <b>Шаг 2 из 6:</b> Выберите бренд или напишите свой:",
        reply_markup=kb
    )


@bot.message_handler(func=lambda m: m.text == "📋 Управление каталогом")
def manage_catalog(message):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    wait_msg = bot.send_message(message.chat.id, "⏳ Загружаю каталог...")
    try:
        with gh_lock:
            _, _, watches, _ = get_watches_from_github()
        if not watches:
            bot.edit_message_text("Каталог пока пуст.", message.chat.id, wait_msg.message_id)
            return

        bot.delete_message(message.chat.id, wait_msg.message_id)
        for w in watches[-15:]:
            wid = w.get("id")
            title = f"{w.get('brand', '')} {w.get('model', w.get('name', ''))}".strip()
            price = w.get("price", "")
            status = w.get("status", "stock")
            is_new = w.get("isNew", False)
            st_label = "✅ В наличии" if status == "stock" else ("⏳ Под заказ" if status == "order" else "🔴 SOLD")
            new_label = " | 🆕 NEW" if is_new else ""

            ikb = types.InlineKeyboardMarkup(row_width=2)
            ikb.add(
                types.InlineKeyboardButton("✅ В наличии", callback_data=f"st_stock_{wid}"),
                types.InlineKeyboardButton("⏳ Под заказ", callback_data=f"st_order_{wid}"),
                types.InlineKeyboardButton("🔴 В SOLD", callback_data=f"st_sold_{wid}"),
                types.InlineKeyboardButton("🆕 Вкл/Выкл NEW", callback_data=f"tg_new_{wid}"),
                types.InlineKeyboardButton("🗑 Удалить", callback_data=f"del_{wid}")
            )
            bot.send_message(
                message.chat.id,
                f"⌚ <b>{title}</b>\n💰 {price} BYN\nСтатус: {st_label}{new_label}",
                reply_markup=ikb
            )
    except Exception as e:
        logging.error(f"Manage catalog error: {e}")
        bot.edit_message_text(f"⚠️ Ошибка загрузки каталога: {e}", message.chat.id, wait_msg.message_id)


@bot.callback_query_handler(func=lambda c: True)
def handle_callbacks(call):
    uid = call.from_user.id
    if not is_admin(uid):
        bot.answer_callback_query(call.id, "Нет доступа", show_alert=True)
        return

    data = call.data
    bot.answer_callback_query(call.id, "Обновляю...")

    def worker():
        try:
            with gh_lock:
                html_text, sha, watches, m = get_watches_from_github()
                target = None
                idx = -1
                for i, w in enumerate(watches):
                    if str(w.get("id")) == data.split("_")[-1]:
                        target = w
                        idx = i
                        break

                if target is None:
                    bot.send_message(call.message.chat.id, "⚠️ Модель не найдена (возможно, уже удалена).")
                    return

                title = f"{target.get('brand', '')} {target.get('model', target.get('name', ''))}".strip()

                if data.startswith("st_stock_"):
                    target["status"] = "stock"
                    msg = f"✅ <b>{title}</b> переведены в статус «В наличии»."
                elif data.startswith("st_order_"):
                    target["status"] = "order"
                    msg = f"⏳ <b>{title}</b> переведены в статус «Под заказ»."
                elif data.startswith("st_sold_"):
                    target["status"] = "sold"
                    target["isNew"] = False
                    msg = f"🔴 <b>{title}</b> переведены в архив <b>SOLD</b>."
                elif data.startswith("tg_new_"):
                    target["isNew"] = not bool(target.get("isNew", False))
                    msg = f"🆕 Плашка NEW для <b>{title}</b>: {'ВКЛ' if target['isNew'] else 'ВЫКЛ'}."
                elif data.startswith("del_"):
                    watches.pop(idx)
                    msg = f"🗑 Модель <b>{title}</b> удалена из каталога."
                else:
                    return

                save_watches_to_github(html_text, sha, watches, m, f"Update watch {title}")
                bot.send_message(call.message.chat.id, msg, reply_markup=main_keyboard(uid))
        except Exception as e:
            logging.error(f"Callback error: {e}")
            bot.send_message(call.message.chat.id, f"⚠️ Ошибка обновления: {e}", reply_markup=main_keyboard(uid))

    threading.Thread(target=worker, daemon=True).start()


def publish_watch_async(chat_id: int, uid: int, item_data: dict):
    try:
        file_info = bot.get_file(item_data["file_id"])
        file_bytes = bot.download_file(file_info.file_path)

        watch_id = int(time.time() * 1000)
        filename = f"watch_{watch_id}.jpg"

        with gh_lock:
            img_url = upload_photo_to_github(file_bytes, filename)
            html_text, sha, watches, m = get_watches_from_github()

            new_watch = {
                "id": watch_id,
                "brand": item_data["brand"],
                "model": item_data["model"],
                "name": f"{item_data['brand']} {item_data['model']}".strip(),
                "price": item_data["price"],
                "specs": item_data["specs"],
                "desc": item_data["specs"],
                "status": item_data["status"],
                "isNew": True,
                "img": img_url,
                "image": img_url
            }
            watches.insert(0, new_watch)
            save_watches_to_github(
                html_text,
                sha,
                watches,
                m,
                f"Add watch {new_watch['name']}"
            )

        status_ru = "В наличии" if item_data["status"] == "stock" else "Под заказ"
        bot.send_message(
            chat_id,
            f"✅ <b>Часы опубликованы с плашкой NEW!</b>\n\n"
            f"⌚ <b>{item_data['brand']} {item_data['model']}</b>\n"
            f"💰 Цена: <b>{item_data['price']} BYN</b>\n"
            f"📦 Статус: <b>{status_ru}</b>\n\n"
            f"<i>Карточка появится на витрине в течение 30–45 секунд.</i>",
            reply_markup=main_keyboard(uid)
        )
    except Exception as e:
        logging.exception("Publish watch failed")
        bot.send_message(
            chat_id,
            f"⚠️ <b>Не удалось сохранить часы на GitHub:</b>\n<code>{e}</code>\n\n"
            f"Проверьте переменные <code>GITHUB_TOKEN</code> и <code>GITHUB_REPO</code> на Render.",
            reply_markup=main_keyboard(uid)
        )


@bot.message_handler(content_types=["text"])
def handle_steps(message):
    uid = message.from_user.id
    if not is_admin(uid):
        return

    text = (message.text or "").strip()
    if not text:
        return

    with state_lock:
        st = user_states.get(uid)
        if not st:
            return
        step = st.get("step")

        if step == "photo":
            bot.send_message(message.chat.id, "📸 Пожалуйста, отправьте именно <b>фотографию</b> часов (не текст).")
            return

        if step == "brand":
            st["data"]["brand"] = text
            st["step"] = "model"
            bot.send_message(
                message.chat.id,
                "⌚ <b>Шаг 3 из 6:</b> Введите название модели (например: <code>Datejust 41 Wimbledon</code>):",
                reply_markup=cancel_keyboard()
            )
            return

        if step == "model":
            st["data"]["model"] = text
            st["step"] = "price"
            bot.send_message(
                message.chat.id,
                "💰 <b>Шаг 4 из 6:</b> Введите цену в BYN (только цифры, например: <code>1450</code>):",
                reply_markup=cancel_keyboard()
            )
            return

        if step == "price":
            digits = re.sub(r"[^\d]", "", text)
            if not digits:
                bot.send_message(
                    message.chat.id,
                    "⚠️ Введите цену цифрами (например: <code>45800</code>):",
                    reply_markup=cancel_keyboard()
                )
                return
            st["data"]["price"] = int(digits)
            st["step"] = "specs"
            kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=1)
            kb.add(
                types.KeyboardButton("Механика с автоподзаводом • Сапфировое стекло • Сталь 904L"),
                types.KeyboardButton("Кварцевый хронограф • Сапфировое стекло • Водозащита 100м"),
                types.KeyboardButton("❌ Отмена")
            )
            bot.send_message(
                message.chat.id,
                "⚙️ <b>Шаг 5 из 6:</b> Введите характеристики (механизм, диаметр, материал) или выберите шаблон:",
                reply_markup=kb
            )
            return

        if step == "specs":
            st["data"]["specs"] = text
            st["step"] = "status"
            kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
            kb.add(
                types.KeyboardButton("✅ В наличии"),
                types.KeyboardButton("⏳ Под заказ"),
                types.KeyboardButton("❌ Отмена")
            )
            bot.send_message(
                message.chat.id,
                "📦 <b>Шаг 6 из 6:</b> Выберите статус размещения:",
                reply_markup=kb
            )
            return

        if step == "status":
            if "наличии" in text.lower():
                status_val = "stock"
            elif "заказ" in text.lower():
                status_val = "order"
            else:
                bot.send_message(message.chat.id, "Выберите статус кнопкой: <b>✅ В наличии</b> или <b>⏳ Под заказ</b>.")
                return

            st["data"]["status"] = status_val
            item_copy = dict(st["data"])
            user_states.pop(uid, None)

            bot.send_message(
                message.chat.id,
                "⏳ <b>Сохраняю часы на витрину...</b> (займёт 3–5 секунд)",
                reply_markup=main_keyboard(uid)
            )
            threading.Thread(
                target=publish_watch_async,
                args=(message.chat.id, uid, item_copy),
                daemon=True
            ).start()
            return


if __name__ == "__main__":
    threading.Thread(target=run_web_server, daemon=True).start()
    while True:
        try:
            logging.info("Starting Royal Time polling...")
            bot.remove_webhook()
            time.sleep(1)
            bot.infinity_polling(timeout=30, long_polling_timeout=25, skip_pending=True)
        except Exception as e:
            logging.error(f"Polling error: {e}")
            time.sleep(3)
