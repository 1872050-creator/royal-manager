import os
import re
import json
import time
import base64
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import requests
import telebot
from telebot import types

# ================= НАСТРОЙКИ (заполняются через переменные окружения Render или здесь) =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "ВСТАВЬТЕ_ТОКЕН_БОТА")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "ВСТАВЬТЕ_ТОКЕН_GITHUB")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "1872050-creator/royal-manager")
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://royal-manager.onrender.com")

# Список ID администраторов (узнать свой ID можно у @userinfobot). Если пусто — доступ открыт всем до настройки.
ADMIN_IDS_RAW = os.environ.get("ADMIN_IDS", "")
ADMIN_IDS = [int(x.strip()) for x in ADMIN_IDS_RAW.split(",") if x.strip().isdigit()]

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
user_drafts = {}

# ================= ВЕБ-СЕРВЕР ДЛЯ RENDER (раздаёт index.html и отвечает на пинги) =================
class StoreHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/" or self.path.startswith("/index.html"):
            try:
                with open("index.html", "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.end_headers()
                self.wfile.write(content)
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(str(e).encode("utf-8"))
        elif self.path.startswith("/images/"):
            rel_path = self.path.lstrip("/")
            if os.path.exists(rel_path):
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.end_headers()
                with open(rel_path, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return

def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), StoreHandler)
    server.serve_forever()

# ================= РАБОТА С GITHUB API (автосохранение фото и index.html) =================
def gh_headers():
    return {
        "Authorization": f"token {GITHUB_TOKEN}",
        "Accept": "application/vnd.github.v3+json"
    }

def gh_upload_file(repo_path, content_bytes, message):
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{repo_path}"
    r = requests.get(url, headers=gh_headers(), timeout=15)
    sha = r.json().get("sha") if r.status_code == 200 else None

    payload = {
        "message": message,
        "content": base64.b64encode(content_bytes).decode("utf-8")
    }
    if sha:
        payload["sha"] = sha

    res = requests.put(url, headers=gh_headers(), json=payload, timeout=20)
    return res.status_code in (200, 201)

def get_watches_from_html():
    with open("index.html", "r", encoding="utf-8") as f:
        html = f.read()
    m = re.search(r"const WATCHES\s*=\s*(\[[\s\S]*?\]);", html)
    if not m:
        return [], html
    try:
        watches = json.loads(m.group(1))
    except Exception:
        watches = []
    return watches, html

def save_watches_everywhere(watches, commit_msg="Update catalog via Telegram Bot"):
    with open("index.html", "r", encoding="utf-8") as f:
        html = f.read()
    watches_json = json.dumps(watches, ensure_ascii=False, indent=2)
    new_html, count = re.subn(
        r"const WATCHES\s*=\s*\[[\s\S]*?\];",
        f"const WATCHES = {watches_json};",
        html,
        count=1
    )
    if count == 0:
        return False

    with open("index.html", "w", encoding="utf-8") as f:
        f.write(new_html)

    if GITHUB_TOKEN and not GITHUB_TOKEN.startswith("ВСТАВЬТЕ"):
        return gh_upload_file("index.html", new_html.encode("utf-8"), commit_msg)
    return True

# ================= ПРОВЕРКА ДОСТУПА И КЛАВИАТУРЫ =================
def is_admin(uid):
    return (not ADMIN_IDS) or (uid in ADMIN_IDS)

def main_menu_kb(uid):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if WEBAPP_URL.startswith("https://"):
        kb.add(types.KeyboardButton("⌚ Открыть бутик Royal Manager", web_app=types.WebAppInfo(url=WEBAPP_URL)))
    if is_admin(uid):
        kb.row("➕ Добавить часы", "📋 Управление каталогом")
        kb.row("🆔 Мой Telegram ID")
    return kb

# ================= КОМАНДЫ И ОБРАБОТЧИКИ =================
@bot.message_handler(commands=["start"])
def cmd_start(message):
    uid = message.from_user.id
    user_drafts.pop(uid, None)
    text = (
        "👑 <b>ROYAL MANAGER — Haute Horlogerie</b>\n\n"
        "Добро пожаловать в официальный бутик эксклюзивных часов.\n"
        "Нажмите кнопку ниже, чтобы открыть витрину или покрутить <b>Часы Привилегий</b>."
    )
    if is_admin(uid):
        text += "\n\n🔑 <i>Режим администратора активен.</i>"
    bot.send_message(message.chat.id, text, reply_markup=main_menu_kb(uid))

@bot.message_handler(func=lambda m: m.text == "🆔 Мой Telegram ID")
def cmd_my_id(message):
    bot.send_message(message.chat.id, f"Ваш Telegram ID: <code>{message.from_user.id}</code>")

@bot.message_handler(func=lambda m: m.text == "❌ Отмена")
def cmd_cancel(message):
    user_drafts.pop(message.from_user.id, None)
    bot.send_message(message.chat.id, "Действие отменено.", reply_markup=main_menu_kb(message.from_user.id))

# --- ДОБАВЛЕНИЕ НОВЫХ ЧАСОВ ---
@bot.message_handler(func=lambda m: m.text == "➕ Добавить часы" and is_admin(m.from_user.id))
def add_watch_start(message):
    uid = message.from_user.id
    user_drafts[uid] = {"step": "photo"}
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add("❌ Отмена")
    bot.send_message(message.chat.id, "📸 <b>Шаг 1 из 6:</b> Отправьте фотографию часов.", reply_markup=kb)

@bot.message_handler(content_types=["photo"], func=lambda m: user_drafts.get(m.from_user.id, {}).get("step") == "photo")
def add_watch_photo(message):
    uid = message.from_user.id
    file_id = message.photo[-1].file_id
    file_info = bot.get_file(file_id)
    downloaded = bot.download_file(file_info.file_path)

    os.makedirs("images", exist_ok=True)
    filename = f"watch_{int(time.time())}.jpg"
    local_path = f"images/{filename}"
    with open(local_path, "wb") as f:
        f.write(downloaded)

    if GITHUB_TOKEN and not GITHUB_TOKEN.startswith("ВСТАВЬТЕ"):
        gh_upload_file(local_path, downloaded, f"Upload {filename}")

    user_drafts[uid]["img"] = local_path
    user_drafts[uid]["step"] = "brand"

    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("Rolex", "Patek Philippe", "Audemars Piguet")
    kb.row("Cartier", "Omega", "Vacheron Constantin")
    kb.add("❌ Отмена")
    bot.send_message(message.chat.id, "🏛 <b>Шаг 2 из 6:</b> Выберите бренд или напишите свой:", reply_markup=kb)

@bot.message_handler(func=lambda m: user_drafts.get(m.from_user.id, {}).get("step") == "brand")
def add_watch_brand(message):
    uid = message.from_user.id
    user_drafts[uid]["brand"] = message.text.strip()
    user_drafts[uid]["step"] = "name"
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add("❌ Отмена")
    bot.send_message(message.chat.id, "⌚ <b>Шаг 3 из 6:</b> Введите название модели (например: <code>Datejust 41 Wimbledon</code>):", reply_markup=kb)

@bot.message_handler(func=lambda m: user_drafts.get(m.from_user.id, {}).get("step") == "name")
def add_watch_name(message):
    uid = message.from_user.id
    user_drafts[uid]["name"] = message.text.strip()
    user_drafts[uid]["step"] = "price"
    bot.send_message(message.chat.id, "💰 <b>Шаг 4 из 6:</b> Введите цену в BYN (только цифры, например: <code>1450</code>):")

@bot.message_handler(func=lambda m: user_drafts.get(m.from_user.id, {}).get("step") == "price")
def add_watch_price(message):
    uid = message.from_user.id
    digits = re.sub(r"[^\d]", "", message.text)
    if not digits:
        bot.send_message(message.chat.id, "Пожалуйста, введите цену цифрами (например: <code>1200</code>).")
        return
    user_drafts[uid]["price"] = int(digits)
    user_drafts[uid]["step"] = "specs"
    bot.send_message(
        message.chat.id,
        "⚙️ <b>Шаг 5 из 6:</b> Введите краткие характеристики (например: <code>41 мм • Автоподзавод • Сапфир</code>):"
    )

@bot.message_handler(func=lambda m: user_drafts.get(m.from_user.id, {}).get("step") == "specs")
def add_watch_specs(message):
    uid = message.from_user.id
    user_drafts[uid]["specs"] = message.text.strip()
    user_drafts[uid]["step"] = "status"
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("✅ В наличии", "⏳ Под заказ")
    kb.add("❌ Отмена")
    bot.send_message(message.chat.id, "📦 <b>Шаг 6 из 6:</b> Выберите статус модели:", reply_markup=kb)

@bot.message_handler(func=lambda m: user_drafts.get(m.from_user.id, {}).get("step") == "status")
def add_watch_finish(message):
    uid = message.from_user.id
    status = "on_order" if "заказ" in message.text.lower() else "in_stock"
    draft = user_drafts.pop(uid)

    bot.send_message(message.chat.id, "⏳ Публикую часы в бутик...", reply_markup=main_menu_kb(uid))

    watches, _ = get_watches_from_html()
    new_id = max([w.get("id", 0) for w in watches], default=0) + 1
    new_watch = {
        "id": new_id,
        "brand": draft["brand"],
        "name": draft["name"],
        "price": draft["price"],
        "status": status,
        "isNew": True,
        "specs": draft["specs"],
        "desc": f"Модель {draft['brand']} {draft['name']}. Полный комплект, проверка перед передачей.",
        "img": draft["img"]
    }
    watches.insert(0, new_watch)
    ok = save_watches_everywhere(watches, f"Add watch: {draft['brand']} {draft['name']}")
    if ok:
        bot.send_message(
            message.chat.id,
            f"✅ <b>Часы опубликованы с плашкой NEW!</b>\n\n"
            f"<b>{new_watch['brand']} {new_watch['name']}</b>\n"
            f"Цена: <b>{new_watch['price']} BYN</b>\n"
            f"Статус: {'В наличии' if status == 'in_stock' else 'Под заказ'}"
        )
    else:
        bot.send_message(message.chat.id, "⚠️ Ошибка сохранения. Проверьте GITHUB_TOKEN и GITHUB_REPO.")

# --- УПРАВЛЕНИЕ КАТАЛОГОМ (SOLD / NEW / УДАЛИТЬ) ---
@bot.message_handler(func=lambda m: m.text == "📋 Управление каталогом" and is_admin(m.from_user.id))
def manage_catalog(message):
    watches, _ = get_watches_from_html()
    if not watches:
        bot.send_message(message.chat.id, "Каталог пока пуст. Нажмите «➕ Добавить часы».")
        return

    for w in watches[:20]:
        st_map = {"in_stock": "✅ В наличии", "on_order": "⏳ Под заказ", "sold": "🔒 SOLD"}
        st_label = st_map.get(w.get("status"), "В наличии")
        new_label = " | 🏷 NEW" if w.get("isNew") else ""

        kb = types.InlineKeyboardMarkup()
        kb.row(
            types.InlineKeyboardButton("✅ В наличии", callback_data=f"st_{w['id']}_in_stock"),
            types.InlineKeyboardButton("⏳ Под заказ", callback_data=f"st_{w['id']}_on_order"),
            types.InlineKeyboardButton("🔒 В SOLD", callback_data=f"st_{w['id']}_sold")
        )
        kb.row(
            types.InlineKeyboardButton("🏷 Убрать/Дать NEW", callback_data=f"new_{w['id']}"),
            types.InlineKeyboardButton("🗑 Удалить", callback_data=f"del_{w['id']}")
        )
        bot.send_message(
            message.chat.id,
            f"<b>{w['brand']} {w['name']}</b>\n"
            f"Цена: <b>{w['price']} BYN</b> | {st_label}{new_label}",
            reply_markup=kb
        )

@bot.callback_query_handler(func=lambda c: c.data.startswith(("st_", "new_", "del_")))
def catalog_callback(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "Нет доступа")
        return

    parts = call.data.split("_")
    action = parts[0]
    wid = int(parts[1])
    watches, _ = get_watches_from_html()
    target = next((w for w in watches if w.get("id") == wid), None)

    if not target:
        bot.answer_callback_query(call.id, "Модель уже удалена")
        return

    if action == "st":
        new_status = "_".join(parts[2:])
        target["status"] = new_status
        if new_status == "sold":
            target["isNew"] = False
        save_watches_everywhere(watches, f"Set status {new_status} for #{wid}")
        bot.answer_callback_query(call.id, "Статус обновлён!")
        bot.edit_message_text(
            f"<b>{target['brand']} {target['name']}</b>\nСтатус обновлён: <b>{new_status}</b>",
            call.message.chat.id,
            call.message.message_id
        )
    elif action == "new":
        target["isNew"] = not target.get("isNew", False)
        save_watches_everywhere(watches, f"Toggle NEW for #{wid}")
        bot.answer_callback_query(call.id, f"Плашка NEW: {'ВКЛ' if target['isNew'] else 'ВЫКЛ'}")
    elif action == "del":
        watches = [w for w in watches if w.get("id") != wid]
        save_watches_everywhere(watches, f"Delete watch #{wid}")
        bot.answer_callback_query(call.id, "Удалено из каталога")
        bot.edit_message_text(
            f"🗑 <s>{target['brand']} {target['name']}</s> удалены из каталога.",
            call.message.chat.id,
            call.message.message_id
        )

if __name__ == "__main__":
    threading.Thread(target=run_web_server, daemon=True).start()
    while True:
        try:
            bot.infinity_polling(timeout=60, long_polling_timeout=60)
        except Exception as e:
            print("Polling error:", e)
            time.sleep(5)
