import telebot
import requests
import json
import os
import time
import re
from bs4 import BeautifulSoup
from datetime import datetime, timedelta, date
from telebot import types
from dotenv import load_dotenv

load_dotenv()

# ============================================
# НАСТРОЙКИ
# ============================================
TOKEN = os.getenv('BOT_TOKEN')
ADMIN_ID = 517741490           # ID Баймурата
CHANNEL_ID =-1003408743081   # Канал для заявок

ORDERS_FILE = 'data/orders.json'
SETTINGS_FILE = 'data/settings.json'
CLIENTS_FILE = 'data/clients.json'

bot = telebot.TeleBot(TOKEN)
user_data = {}

# ============================================
# ТИПЫ ЗАЯВОК И ВАЛЮТЫ
# ============================================
ORDER_TYPES = [
    'SWIFT', 'Link', 'Выдача $',
    'Аренда карт', 'Пополнение карты',
    'Переводы', 'Списание с карты'
]
CURRENCIES = ['EUR', 'USD', 'RUB', 'KZT']
CONV_DIRECTIONS = ['EUR → USD', 'USD → EUR']

# ============================================
# УТИЛИТА: ПАРСИНГ ЧИСЛА
# Правильно обрабатывает:
#   "9,033"   → 9033   (запятая как разделитель тысяч)
#   "9.033"   → 9.033  (точка как десятичный разделитель)
#   "9 033"   → 9033   (пробел как разделитель тысяч)
#   "543,50"  → 543.5  (запятая как десятичный — 2 знака после)
#   "0,15"    → 0.15
# ============================================

def parse_number(text: str) -> float:
    """
    Универсальный парсер чисел для пользовательского ввода.
    Логика:
    - Убираем пробелы как разделители тысяч
    - Если есть и точка и запятая — определяем, что из них десятичный
    - Если только запятая: если после неё <= 2 цифр → десятичный разделитель,
      иначе → разделитель тысяч (убираем)
    - Если только точка — стандартный float
    """
    s = str(text).strip()
    # Убираем проценты и пробельные символы, включая NBSP и другие разделители
    s = s.replace('%', '')
    s = re.sub(r'[\s\u00A0\u202F\u2009]+', '', s)
    s = s.replace("'", '')

    if s == '':
        raise ValueError('Пустое значение')

    has_comma = ',' in s
    has_dot = '.' in s

    if has_comma and has_dot:
        last_comma = s.rfind(',')
        last_dot = s.rfind('.')
        if last_dot > last_comma:
            s = s.replace(',', '')
        else:
            s = s.replace('.', '').replace(',', '.')
    elif has_comma:
        parts = s.split(',')
        if len(parts) == 2:
            integer, fraction = parts
            if fraction.isdigit() and len(fraction) <= 2:
                s = integer + '.' + fraction
            else:
                s = integer + fraction
        else:
            s = ''.join(parts)
    elif has_dot:
        parts = s.split('.')
        if len(parts) > 2:
            s = ''.join(parts)

    if not re.match(r'^-?\d+(?:[\.]\d+)?$', s):
        raise ValueError(f'Невалидное число: {text}')

    return float(s)


# ============================================
# РАБОТА С ФАЙЛАМИ
# ============================================

def init_data():
    os.makedirs('data', exist_ok=True)
    for f, d in [(ORDERS_FILE, []), (CLIENTS_FILE, {}), (SETTINGS_FILE, {'markup': 0.5})]:
        if not os.path.exists(f):
            save_json(f, d)

def load_json(filename, default=None):
    try:
        with open(filename, 'r', encoding='utf-8') as f:
            return json.load(f)
    except:
        return default if default is not None else {}

def save_json(filename, data):
    os.makedirs(os.path.dirname(filename), exist_ok=True)
    with open(filename, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def get_next_order_id():
    return len(load_json(ORDERS_FILE, [])) + 1

def save_order(order):
    orders = load_json(ORDERS_FILE, [])
    orders.append(order)
    save_json(ORDERS_FILE, orders)

def get_markup():
    return load_json(SETTINGS_FILE, {'markup': 0.5}).get('markup', 0.5)

def set_markup(value):
    s = load_json(SETTINGS_FILE, {'markup': 0.5})
    s['markup'] = value
    save_json(SETTINGS_FILE, s)

def save_client(user_id, name, phone):
    clients = load_json(CLIENTS_FILE, {})
    clients[str(user_id)] = {'name': name, 'phone': phone}
    save_json(CLIENTS_FILE, clients)

def get_client(user_id):
    return load_json(CLIENTS_FILE, {}).get(str(user_id))

# ============================================
# ПАРСИНГ MIG.KZ
# ============================================

mig_cache = {'rates': None, 'timestamp': None}

def parse_mig_kz():
    global mig_cache
    now = datetime.now()

    # Кеш 5 минут
    if mig_cache['timestamp'] and (now - mig_cache['timestamp']).seconds < 300:
        return mig_cache['rates']

    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                      'AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36',
        'Accept-Language': 'ru-RU,ru;q=0.9',
    }

    try:
        r = requests.get('https://mig.kz/ru', headers=headers, timeout=15)
        r.encoding = 'utf-8'
        soup = BeautifulSoup(r.text, 'html.parser')
        rates = {}

        for row in soup.find_all('tr'):
            cells = row.find_all('td')
            if len(cells) >= 3:
                try:
                    buy = float(cells[0].get_text(strip=True).replace(',', '.'))
                    curr = cells[1].get_text(strip=True).upper().strip()
                    sell = float(cells[2].get_text(strip=True).replace(',', '.'))
                    if curr in ['USD', 'EUR', 'RUB', 'GBP', 'CNY', 'KGS'] and buy > 0:
                        rates[curr] = {'buy': buy, 'sell': sell}
                except:
                    continue

        if not rates:
            text = soup.get_text()
            for curr in ['USD', 'EUR', 'RUB']:
                pattern = rf'(\d+[\.,]\d+)\s*{curr}\s*(\d+[\.,]\d+)'
                match = re.search(pattern, text)
                if match:
                    buy = float(match.group(1).replace(',', '.'))
                    sell = float(match.group(2).replace(',', '.'))
                    if buy > 100:
                        rates[curr] = {'buy': buy, 'sell': sell}

        if rates:
            mig_cache['rates'] = rates
            mig_cache['timestamp'] = now
            print(f"✅ Mig.kz: {rates}")
            return rates

    except Exception as e:
        print(f"❌ Ошибка Mig.kz: {e}")

    return _nbrk_fallback()


def _nbrk_fallback():
    if mig_cache['rates']:
        return mig_cache['rates']
    try:
        import xml.etree.ElementTree as ET
        r = requests.get('https://nationalbank.kz/rss/get_rates.cfm?ftype=0', timeout=10)
        r.encoding = 'utf-8'
        root = ET.fromstring(r.content)
        rates = {}
        for item in root.findall('.//item'):
            try:
                title = item.find('title').text.strip()
                quant = float(item.find('quant').text)
                desc = float(item.find('description').text)
                rate = round(desc / quant, 2)
                if title in ['USD', 'EUR', 'RUB', 'GBP']:
                    rates[title] = {'buy': rate, 'sell': rate}
            except:
                continue
        return rates
    except:
        try:
            data = requests.get('https://api.exchangerate-api.com/v4/latest/KZT', timeout=10).json()
            return {c: {'buy': round(1/data['rates'][c], 2), 'sell': round(1/data['rates'][c], 2)}
                    for c in ['USD', 'EUR', 'RUB'] if c in data['rates']}
        except:
            return {}

# ============================================
# РАСЧЁТ
# ============================================

def calculate_commission(order_type, amount_usd):
    markup = get_markup()
    if order_type == 'Link':
        return amount_usd * (markup / 100), f"Наценка {markup}%"
    elif order_type == 'SWIFT':
        if amount_usd <= 3000:
            return (100, "Фиксированная комиссия 100$")
        elif amount_usd <= 15000:
            return (amount_usd * 0.03, "Комиссия 3%")
        elif amount_usd <= 30000:
            return (amount_usd * 0.02, "Комиссия 2%")
        else:
            return (amount_usd * 0.015, "Комиссия 1.5%")
    elif order_type == 'Списание с карты':
        return (amount_usd * 0.01, "Комиссия 1% от суммы")
    elif order_type in ['Пополнение карты', 'Переводы']:
        return (30, "Фиксированная 30$") if amount_usd <= 2000 else (amount_usd * 0.02, "Комиссия 2%")
    return 0, "Без комиссии"


def calculate_result(order_type, currency, amount):
    rates = parse_mig_kz()
    if not rates or 'USD' not in rates:
        return None

    usd_buy = rates['USD']['buy']

    if currency == 'KZT':
        kzt = amount
        sell_rate = 1.0
        amount_usd = amount / usd_buy
    elif currency == 'USD':
        curr_data = rates.get(currency)
        if not curr_data:
            return None
        sell_rate = curr_data['sell']
        kzt = amount * sell_rate
        amount_usd = amount
    else:
        curr_data = rates.get(currency)
        if not curr_data:
            return None
        sell_rate = curr_data['sell']
        kzt = amount * sell_rate
        amount_usd = kzt / usd_buy

    commission, commission_text = calculate_commission(order_type, amount_usd)
    total_usd = amount_usd + commission

    return {
        'amount': amount,
        'currency': currency,
        'kzt': round(kzt, 2),
        'amount_usd': round(amount_usd, 3),
        'commission': round(commission, 3),
        'commission_text': commission_text,
        'total_usd': round(total_usd, 3),
        'sell_rate': sell_rate,
        'usd_buy': usd_buy,
    }

# ============================================
# КЛАВИАТУРЫ
# ============================================

def main_menu(user_id=None):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    btns = ["✅ Оформить заявку", "🔄 Конвертер", "📊 Курсы", "📋 Мои заявки", "💰 Рассчитать себес"]
    if user_id == ADMIN_ID:
        btns += ["⚙️ Настроить %", "📁 Все заявки"]
    markup.add(*[types.KeyboardButton(b) for b in btns])
    return markup

def order_types_kb():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    for t in ORDER_TYPES:
        m.add(types.KeyboardButton(t))
    m.add(types.KeyboardButton("◀️ Назад"))
    return m

def currencies_kb():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    for c in CURRENCIES:
        m.add(types.KeyboardButton(c))
    m.add(types.KeyboardButton("◀️ Назад"))
    return m

def confirm_kb():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(types.KeyboardButton("✅ Подтвердить заявку"), types.KeyboardButton("❌ Отменить"))
    return m

def back_kb():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True)
    m.add(types.KeyboardButton("◀️ Назад"))
    return m

def directions_kb():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    for d in CONV_DIRECTIONS:
        m.add(types.KeyboardButton(d))
    m.add(types.KeyboardButton("◀️ Назад"))
    return m

def manual_confirm_kb():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    m.add(types.KeyboardButton("📝 Сформировать заявку"), types.KeyboardButton("❌ Отменить"))
    return m

# ============================================
# HANDLERS
# ============================================

@bot.message_handler(commands=['start'])
def start(message):
    uid = message.chat.id
    client = get_client(uid)
    if client:
        bot.send_message(uid, f"👋 С возвращением, *{client['name']}*!\n\nВыберите действие:",
                         parse_mode="Markdown", reply_markup=main_menu(uid))
    else:
        user_data[uid] = {'step': 'get_name'}
        bot.send_message(uid, "👋 Добро пожаловать в *AB Finance*!\n\n✍️ Укажи своё имя:",
                         parse_mode="Markdown")

@bot.message_handler(func=lambda m: True)
def handle(message):
    uid = message.chat.id
    text = message.text

    # Кнопки меню, которые всегда перехватываются первыми
    MENU_BUTTONS = [
        "◀️ Назад", "📊 Курсы", "🔄 Конвертер", "✅ Оформить заявку",
        "📋 Мои заявки", "💰 Рассчитать себес", "⚙️ Настроить %", "📁 Все заявки"
    ]

    step = user_data.get(uid, {}).get('step')

    # Если пользователь в процессе регистрации и нажал кнопку меню — прерываем регистрацию
    if step in ('get_name', 'get_phone') and text in MENU_BUTTONS and text != "◀️ Назад":
        user_data.pop(uid, None)
        # Дальше падаем в обычную обработку кнопок меню ниже

    elif step == 'get_name':
        user_data[uid]['name'] = text
        user_data[uid]['step'] = 'get_phone'
        bot.send_message(uid, "✍️ Укажите номер телефона:")
        return

    elif step == 'get_phone':
        name = user_data[uid]['name']
        save_client(uid, name, text)
        user_data[uid]['step'] = 'order_type'
        bot.send_message(uid, f"✅ Данные сохранены!\n👤 *{name}* | 📞 *{text}*\n\n📌 Выберите тип заявки:",
                         parse_mode="Markdown", reply_markup=order_types_kb())
        return

    # Обновляем step после возможного сброса выше
    step = user_data.get(uid, {}).get('step')

    if text == "◀️ Назад":
        user_data.pop(uid, None)
        bot.send_message(uid, "🏠 Главное меню:", reply_markup=main_menu(uid))
    elif text == "📊 Курсы":
        show_rates(message)
    elif text == "🔄 Конвертер":
        start_converter(message)
    elif text == "✅ Оформить заявку":
        start_order(message)
    elif text == "📋 Мои заявки":
        show_my_orders(message)
    elif text == "💰 Рассчитать себес":
        start_cost_calc(message)
    elif text == "⚙️ Настроить %" and uid == ADMIN_ID:
        start_settings(message)
    elif text == "📁 Все заявки" and uid == ADMIN_ID:
        show_all_orders(message)
    elif step:
        process_steps(message)
    else:
        bot.send_message(uid, "ℹ️ Используйте кнопки меню", reply_markup=main_menu(uid))

# ============================================
# ПОКАЗАТЬ КУРСЫ
# ============================================

def show_rates(message):
    rates = parse_mig_kz()
    markup = get_markup()
    now = datetime.now().strftime('%d.%m.%Y %H:%M')
    text = f"📊 *Курсы Mig.kz* на {now}\n\n"
    text += "```\nВалюта  Покупка  Продажа\n─────────────────────\n"
    for curr in ['USD', 'EUR', 'RUB', 'GBP']:
        r = rates.get(curr)
        if r:
            text += f"{curr:<7} {r['buy']:>7.2f}  {r['sell']:>7.2f}\n"
    text += f"```\n📈 Наценка USDT: *{markup}%*"
    bot.send_message(message.chat.id, text, parse_mode="Markdown", reply_markup=main_menu(message.chat.id))

# ============================================
# КОНВЕРТЕР
# ============================================

def start_converter(message):
    uid = message.chat.id
    markup = get_markup()
    user_data[uid] = {'step': 'conv_currency'}
    bot.send_message(uid, f"💱 Выберите валюту оплаты:\n_(Текущая наценка: {markup}%)_",
                     parse_mode="Markdown", reply_markup=currencies_kb())

# ============================================
# НОВАЯ ЗАЯВКА
# ============================================

def start_order(message):
    uid = message.chat.id
    user_data[uid] = {'step': 'get_name'}
    bot.send_message(uid, "👤 Для оформления заявки укажите данные.\n\n✍️ Укажи своё имя:")

# ============================================
# РУЧНОЙ ВВОД КУРСОВ
# ============================================

def start_manual_rates(message):
    uid = message.chat.id
    user_data[uid] = {'step': 'manual_eur_buy'}
    bot.send_message(uid, "💶 Введите курс EUR (покупка):\n\nПример: `520.50`",
                     parse_mode="Markdown", reply_markup=back_kb())

def start_cost_calc(message):
    uid = message.chat.id
    user_data[uid] = {'step': 'cost_currency'}
    bot.send_message(uid, "💱 Укажите валюту оплаты:", reply_markup=currencies_kb())

def calculate_cost_result(message):
    """
    Расчёт себестоимости и прибыли.

    Формула:
        eur_to_kzt   = amount × eur_rate
        kzt_to_usd   = eur_to_kzt ÷ usd_rate
        sebestoimost = kzt_to_usd × (1 + usdt_percent / 100)   ← правильное умножение на коэффициент
        ostatok      = usdt_received - sebestoimost
        cashback_eur = amount × 0.01                            ← 1% кешбек в EUR
        cashback_usd = cashback_eur × eur_rate ÷ usd_rate      ← переводим кешбек в USD
        pribyl       = ostatok + cashback_usd
    """
    uid = message.chat.id
    data = user_data.get(uid, {})

    amount        = data.get('amount', 0)
    currency      = data.get('currency', 'EUR')
    usdt_received = data.get('usdt_received', 0)
    eur_rate      = data.get('eur_rate', 0)
    usd_rate      = data.get('usd_rate', 0)
    usdt_percent  = data.get('usdt_percent', 0)

    print(f"DEBUG cost calc: amount={amount}, currency={currency}, usdt_received={usdt_received}, "
          f"eur_rate={eur_rate}, usd_rate={usd_rate}, usdt_percent={usdt_percent}")

    try:
        if currency == 'USD':
            if usdt_received <= 0:
                raise ValueError("Укажите количество полученных USDT")
            # Для USD: себестоимость = сумма USD * (1 + % USDT / 100)
            sebestoimost_raw = amount * (1 + usdt_percent / 100)
            sebestoimost = round(sebestoimost_raw, 2)
            ostatok = round(usdt_received - sebestoimost, 2)
            # Кешбек = 1% от суммы в USD
            cashback_usd = round(amount * 0.01, 3)
            pribyl = ostatok
        else:
            if usd_rate == 0 or eur_rate == 0:
                raise ValueError("Курсы не могут быть нулевыми")
            if usdt_received <= 0:
                raise ValueError("Укажите количество полученных USDT")

            # Промежуточные расчёты
            eur_to_kzt        = amount * eur_rate
            kzt_to_usd        = eur_to_kzt / usd_rate
            # ✅ ИСПРАВЛЕНО: правильный коэффициент (1 + %) вместо магической строки
            sebestoimost_raw  = kzt_to_usd * (1 + usdt_percent / 100)
            sebestoimost      = round(sebestoimost_raw, 2)

            ostatok           = round(usdt_received - sebestoimost, 2)

            # ✅ Кешбек = 1% от суммы в EUR, переведённый в USD по формуле EUR→USD
            cashback_eur      = amount * 0.01
            cashback_usd      = round(cashback_eur * eur_rate / usd_rate, 3)

            pribyl            = round(ostatok + cashback_usd, 2)

        if currency == 'USD':
            resp = (
                f"✅ *Расчёт себестоимости*\n"
                f"───────────────────\n"
                f"💳 Оплата: `{amount:,.0f} {currency}`\n"
                f"💰 Получили USDT: `{usdt_received:,.0f}`\n"
                f"📊 Комиссия USDT: `{usdt_percent:.4f}%`\n"
                f"───────────────────\n"
                f"Себестоимость: `{amount:,.0f}` × `{1 + usdt_percent/100:.6f}` = `{sebestoimost_raw:,.4f}`\n"
                f"───────────────────\n"
                f"💵 Себес: `{sebestoimost:,.2f}`\n"
                f"📊 Остаток USD: `{ostatok:,.2f}`\n"
                f"💸 Кешбек: `{amount:,.0f}` × `0.01` = `{cashback_usd:.3f} USD`\n"
                f"───────────────────\n"
                f"🚀 Прибыль: `{pribyl:,.2f} USD`"
            )
        else:
            resp = (
                f"✅ *Расчёт себестоимости*\n"
                f"───────────────────\n"
                f"💳 Оплата: `{amount:,.0f} {currency}`\n"
                f"💰 Получили USDT: `{usdt_received:,.0f}`\n"
                f"📊 Комиссия USDT: `{usdt_percent:.4f}%`\n"
                f"───────────────────\n"
                f"{currency}→KZT: `{amount:,.0f}` × `{eur_rate:.2f}` = `{eur_to_kzt:,.2f} ₸`\n"
                f"KZT→USD: `{eur_to_kzt:,.2f}` ÷ `{usd_rate:.2f}` = `{kzt_to_usd:,.4f}`\n"
                f"+ комиссия {usdt_percent:.4f}%: `{kzt_to_usd:,.4f}` × `{1 + usdt_percent/100:.6f}` = `{sebestoimost_raw:,.4f}`\n"
                f"───────────────────\n"
                f"💵 Себес: `{sebestoimost:,.2f}`\n"
                f"📊 Остаток USD: `{ostatok:,.2f}`\n"
                f"💸 Кешбек: `{cashback_eur:.2f} EUR` × `{eur_rate:.2f}` ÷ `{usd_rate:.2f}` = `{cashback_usd:.3f} USD`\n"
                f"───────────────────\n"
                f"🚀 Прибыль: `{pribyl:,.2f} USD`"
            )
        user_data.pop(uid, None)
        bot.send_message(uid, resp, parse_mode="Markdown", reply_markup=main_menu(uid))

    except Exception as e:
        print(f"DEBUG calculate_cost_result error: {e}")
        bot.send_message(uid, f"❌ Ошибка расчёта: {str(e)}", reply_markup=main_menu(uid))
        user_data.pop(uid, None)

def manual_rates_steps(message):
    uid = message.chat.id
    text = message.text
    step = user_data[uid]['step']

    if step == 'manual_eur_buy':
        try:
            val = parse_number(text)
            user_data[uid]['eur_buy'] = val
            user_data[uid]['step'] = 'manual_eur_sell'
            bot.send_message(uid, "💶 Введите курс EUR (продажа):\n\nПример: `525.00`",
                             parse_mode="Markdown", reply_markup=back_kb())
        except:
            bot.send_message(uid, "⚠️ Введите число, например: `520.50`", parse_mode="Markdown")

    elif step == 'manual_eur_sell':
        try:
            val = parse_number(text)
            user_data[uid]['eur_sell'] = val
            user_data[uid]['step'] = 'manual_usd_buy'
            bot.send_message(uid, "💵 Введите курс USD (покупка):\n\nПример: `490.00`",
                             parse_mode="Markdown", reply_markup=back_kb())
        except:
            bot.send_message(uid, "⚠️ Введите число, например: `490.00`", parse_mode="Markdown")

    elif step == 'manual_usd_buy':
        try:
            val = parse_number(text)
            user_data[uid]['usd_buy'] = val
            user_data[uid]['step'] = 'manual_usd_sell'
            bot.send_message(uid, "💵 Введите курс USD (продажа):\n\nПример: `495.00`",
                             parse_mode="Markdown", reply_markup=back_kb())
        except:
            bot.send_message(uid, "⚠️ Введите число, например: `495.00`", parse_mode="Markdown")

    elif step == 'manual_usd_sell':
        try:
            val = parse_number(text)
            user_data[uid]['usd_sell'] = val
            eur_b = user_data[uid]['eur_buy']
            eur_s = user_data[uid]['eur_sell']
            usd_b = user_data[uid]['usd_buy']
            usd_s = val
            user_data[uid]['step'] = 'manual_direction'
            bot.send_message(uid,
                f"✅ Курсы сохранены:\n"
                f"💶 EUR: покупка `{eur_b}` / продажа `{eur_s}`\n"
                f"💵 USD: покупка `{usd_b}` / продажа `{usd_s}`\n\n"
                f"🔁 Выберите направление конвертации:",
                parse_mode="Markdown", reply_markup=directions_kb())
        except:
            bot.send_message(uid, "⚠️ Введите число, например: `495.00`", parse_mode="Markdown")

    elif step == 'manual_direction':
        if text not in CONV_DIRECTIONS:
            bot.send_message(uid, "⚠️ Выберите направление из списка", reply_markup=directions_kb())
            return
        user_data[uid]['direction'] = text
        from_curr = text.split(' → ')[0]
        user_data[uid]['step'] = 'manual_amount'
        bot.send_message(uid, f"✍️ Введите сумму в {from_curr}:\n\nПример: `5000`",
                         parse_mode="Markdown", reply_markup=back_kb())

    elif step == 'manual_amount':
        try:
            amount = parse_number(text)
            direction = user_data[uid]['direction']
            eur_buy  = user_data[uid]['eur_buy']
            eur_sell = user_data[uid]['eur_sell']
            usd_buy  = user_data[uid]['usd_buy']
            usd_sell = user_data[uid]['usd_sell']

            if direction == 'EUR → USD':
                kzt = amount * eur_sell
                result_amount = round(kzt / usd_buy, 2)
                result_text = (
                    f"✅ *Расчёт EUR → USD*\n"
                    f"───────────────────\n"
                    f"📥 Сумма: `{amount:,.2f} EUR`\n"
                    f"📈 Курс EUR (продажа): `{eur_sell}`\n"
                    f"💰 В тенге: `{kzt:,.2f} ₸`\n"
                    f"───────────────────\n"
                    f"📉 Курс USD (покупка): `{usd_buy}`\n"
                    f"🚀 *ИТОГО: {result_amount:,.2f} USD*"
                )
            else:  # USD → EUR
                kzt = amount * usd_sell
                result_amount = round(kzt / eur_buy, 2)
                result_text = (
                    f"✅ *Расчёт USD → EUR*\n"
                    f"───────────────────\n"
                    f"📥 Сумма: `{amount:,.2f} USD`\n"
                    f"📈 Курс USD (продажа): `{usd_sell}`\n"
                    f"💰 В тенге: `{kzt:,.2f} ₸`\n"
                    f"───────────────────\n"
                    f"📉 Курс EUR (покупка): `{eur_buy}`\n"
                    f"🚀 *ИТОГО: {result_amount:,.2f} EUR*"
                )

            user_data[uid]['manual_result'] = {
                'direction': direction,
                'amount': amount,
                'result_amount': result_amount,
                'eur_buy': eur_buy, 'eur_sell': eur_sell,
                'usd_buy': usd_buy, 'usd_sell': usd_sell,
                'kzt': kzt
            }
            user_data[uid]['step'] = 'manual_confirm'
            bot.send_message(uid, result_text, parse_mode="Markdown", reply_markup=manual_confirm_kb())

        except:
            bot.send_message(uid, "⚠️ Введите корректную сумму\n\nПример: `5000`", parse_mode="Markdown")

    elif step == 'manual_confirm':
        if text == "📝 Сформировать заявку":
            finalize_manual_order(message)
        elif text == "❌ Отменить":
            user_data.pop(uid, None)
            bot.send_message(uid, "❌ Отменено", reply_markup=main_menu(uid))
        else:
            bot.send_message(uid, "Нажмите кнопку ниже", reply_markup=manual_confirm_kb())


def finalize_manual_order(message):
    uid = message.chat.id
    data = user_data.get(uid, {})
    client = get_client(uid)
    r = data.get('manual_result', {})
    order_id = get_next_order_id()
    now = datetime.now().strftime('%d.%m.%Y %H:%M')

    from_curr, to_curr = r['direction'].split(' → ')

    order_text = (
        f"📄 *Заявка номер: {order_id}*\n"
        f"📅 Дата: {now}\n"
        f"📌 Тип: Конвертация {r['direction']}\n"
        f"👤 Клиент: {client['name'] if client else '—'}\n"
        f"📞 Телефон: {client['phone'] if client else '—'}\n"
        f"💳 Сумма: `{r['amount']:,.2f} {from_curr}`\n"
        f"💰 В тенге: `{r['kzt']:,.2f} ₸`\n"
        f"✅ *Итого: {r['result_amount']:,.2f} {to_curr}*"
    )

    save_order({
        'id': order_id, 'date': now, 'user_id': uid,
        'type': f"Конвертация {r['direction']}",
        'client': client,
        'result': None,
        'amount': r['amount'],
        'currency': from_curr,
        'manual_result': r
    })

    bot.send_message(uid, order_text, parse_mode="Markdown", reply_markup=main_menu(uid))
    bot.send_message(uid, "✅ Заявка успешно отправлена!")

    try:
        bot.send_message(CHANNEL_ID, f"🔔 *Новая заявка!*\n\n{order_text}", parse_mode="Markdown")
        print(f"✅ Заявка #{order_id} отправлена в {CHANNEL_ID}")
    except Exception as e:
        print(f"❌ Ошибка отправки в канал: {e}")
        try:
            bot.send_message(ADMIN_ID, f"🔔 *Новая заявка!*\n\n{order_text}", parse_mode="Markdown")
        except:
            pass

    user_data.pop(uid, None)

# ============================================
# ШАГИ
# ============================================

def process_steps(message):
    uid = message.chat.id
    text = message.text
    step = user_data[uid]['step']

    # --- Ручной ввод курсов ---
    if step.startswith('manual_'):
        manual_rates_steps(message)
        return

    # --- Себестоимость: выбор валюты ---
    if step == 'cost_currency':
        if text not in CURRENCIES:
            bot.send_message(uid, "⚠️ Выберите валюту из списка", reply_markup=currencies_kb())
            return
        user_data[uid]['currency'] = text
        user_data[uid]['step'] = 'cost_amount'
        bot.send_message(uid, f"✍️ Укажите сумму в {text}:\n\nПример: `5000`",
                         parse_mode="Markdown", reply_markup=back_kb())
        return

    # --- Конвертер: выбор валюты ---
    if step == 'conv_currency':
        if text not in CURRENCIES:
            bot.send_message(uid, "⚠️ Выберите валюту из списка", reply_markup=currencies_kb())
            return
        user_data[uid]['currency'] = text
        user_data[uid]['step'] = 'conv_amount'
        bot.send_message(uid, f"✍️ Введите сумму в {text}:\n\nПример: `5000`",
                         parse_mode="Markdown", reply_markup=back_kb())

    # --- Себестоимость: сумма ---
    elif step == 'cost_amount':
        try:
            amount = parse_number(text)  # ✅ используем parse_number
            user_data[uid]['amount'] = amount
            user_data[uid]['step'] = 'cost_usdt'
            bot.send_message(uid, "💰 Укажите количество полученных USDT:\n\nПример: `9033` или `9,033`",
                             parse_mode="Markdown", reply_markup=back_kb())
        except:
            bot.send_message(uid, "⚠️ Введите корректную сумму\n\nПример: `5000`", parse_mode="Markdown")
        return

    # --- Себестоимость: USDT ---
    elif step == 'cost_usdt':
        try:
            raw_text = text
            usdt_received = parse_number(text)
            if usdt_received <= 0:
                raise ValueError('USDT должно быть больше 0')
            print(f"DEBUG cost_usdt raw={repr(raw_text)} parsed={usdt_received}")
            user_data[uid]['usdt_received'] = usdt_received
            currency = user_data[uid].get('currency', 'EUR')
            if currency == 'USD':
                user_data[uid]['step'] = 'cost_usdt_percent'
                bot.send_message(uid, f"✅ Принято: `{usdt_received:,.0f} USDT`\n\n"
                                      f"📊 Укажите курс USDT:\n\nПример: `0.15` или `0.15%`\nЕсли не знаете, используйте `0.5`.",
                                 parse_mode="Markdown", reply_markup=back_kb())
            else:
                user_data[uid]['step'] = 'cost_eur_rate'
                if currency == 'EUR':
                    rate_label = '€ (EUR)'
                else:
                    rate_label = f'{currency} → ₸'
                bot.send_message(uid, f"✅ Принято: `{usdt_received:,.0f} USDT`\n\n"
                                      f"💶 Укажите курс {rate_label}:\n\nПример: `543`",
                                 parse_mode="Markdown", reply_markup=back_kb())
        except Exception as e:
            print(f"DEBUG cost_usdt parse error: {e} raw={repr(text)}")
            bot.send_message(uid, "⚠️ Введите корректное число\n\nПример: `9033` или `9,033`", parse_mode="Markdown")
        return

    # --- Себестоимость: курс EUR ---
    elif step == 'cost_eur_rate':
        try:
            eur_rate = parse_number(text)
            user_data[uid]['eur_rate'] = eur_rate
            user_data[uid]['step'] = 'cost_usd_rate'
            bot.send_message(uid, "💵 Укажите курс $ (USD) для обратного пересчёта: \n\nПример: `462.3`",
                             parse_mode="Markdown", reply_markup=back_kb())
        except:
            bot.send_message(uid, "⚠️ Введите корректное число\n\nПример: `543`", parse_mode="Markdown")
        return

    # --- Себестоимость: курс USD ---
    elif step == 'cost_usd_rate':
        try:
            usd_rate = parse_number(text)
            user_data[uid]['usd_rate'] = usd_rate
            user_data[uid]['step'] = 'cost_usdt_percent'
            bot.send_message(uid, "📊 Укажите курс USDT:\n\nПример: `0.15` или `0.15%`\nЕсли не знаете, используйте `0.5`.",
                             parse_mode="Markdown", reply_markup=back_kb())
        except:
            bot.send_message(uid, "⚠️ Введите корректное число\n\nПример: `462.3`", parse_mode="Markdown")
        return

    # --- Себестоимость: % USDT ---
    elif step == 'cost_usdt_percent':
        print(f"DEBUG: Processing cost_usdt_percent, text={text}")
        try:
            usdt_percent = parse_number(text)
            user_data[uid]['usdt_percent'] = usdt_percent
            user_data[uid]['step'] = 'cost_calc'
            print(f"DEBUG: usdt_percent={usdt_percent}, calling calculate_cost_result")
            calculate_cost_result(message)
        except Exception as ex:
            print(f"DEBUG: Exception in cost_usdt_percent: {ex}")
            bot.send_message(uid, "⚠️ Введите корректное число\n\nПример: `0.15`", parse_mode="Markdown")
        return

    # --- Конвертер: сумма ---
    elif step == 'conv_amount':
        try:
            amount = parse_number(text)
            currency = user_data[uid]['currency']
            result = calculate_result('Link', currency, amount)
            if not result:
                bot.send_message(uid, "❌ Не удалось получить курс. Попробуйте позже.")
                return
            markup_pct = get_markup()
            resp = (
                f"✅ *Расчёт с наценкой {markup_pct}%*\n"
                f"───────────────────\n"
                f"📥 Сумма: `{result['amount']:,.2f} {result['currency']}`\n"
                f"📈 Курс {result['currency']}: `{result['sell_rate']}`\n"
                f"💰 В тенге: `{result['kzt']:,.2f} ₸`\n"
                f"───────────────────\n"
                f"📉 Курс USD: `{result['usd_buy']}`\n"
                f"💵 Чистый итог: `{result['amount_usd']:,.3f} USD`\n"
                f"➕ {result['commission_text']}: `{result['commission']:,.3f} USD`\n"
                f"───────────────────\n"
                f"🚀 *ИТОГО К ОПЛАТЕ: {result['total_usd']:,.3f} USD*"
            )
            user_data.pop(uid, None)
            bot.send_message(uid, resp, parse_mode="Markdown", reply_markup=main_menu(uid))
        except:
            bot.send_message(uid, "⚠️ Введите корректную сумму\n\nПример: `5000`", parse_mode="Markdown")

    # --- Заявка: тип ---
    elif step == 'order_type':
        if text not in ORDER_TYPES:
            bot.send_message(uid, "⚠️ Выберите тип из списка", reply_markup=order_types_kb())
            return
        user_data[uid]['order_type'] = text
        user_data[uid]['step'] = 'order_currency'
        bot.send_message(uid, "💱 Выберите валюту оплаты:", reply_markup=currencies_kb())

    # --- Заявка: валюта ---
    elif step == 'order_currency':
        if text not in CURRENCIES:
            bot.send_message(uid, "⚠️ Выберите валюту из списка", reply_markup=currencies_kb())
            return
        user_data[uid]['currency'] = text
        user_data[uid]['step'] = 'order_amount'
        ot = user_data[uid]['order_type']
        hint = ("✍️ Укажите количество дней аренды:\n\n_Первые 3 дня бесплатно, затем 10$/день_"
                if ot == 'Аренда карт' else f"✍️ Напишите сумму в {text}:\n\nПример: `5000`")
        bot.send_message(uid, hint, parse_mode="Markdown", reply_markup=back_kb())

    # --- Заявка: сумма ---
    elif step == 'order_amount':
        try:
            amount = parse_number(text)
            ot = user_data[uid]['order_type']
            currency = user_data[uid]['currency']
            user_data[uid]['amount'] = amount

            if ot == 'Аренда карт':
                days = int(amount)
                cost = max(0, days - 3) * 10
                preview = (f"📋 *Расчёт аренды карты:*\n\n"
                           f"📅 Дней: `{days}`\n"
                           f"💵 Стоимость: `{'Бесплатно' if cost == 0 else str(cost)+'$'}`\n\n"
                           f"Подтвердить заявку?")
                user_data[uid]['cost_usd'] = cost
                user_data[uid]['step'] = 'order_confirm'
                bot.send_message(uid, preview, parse_mode="Markdown", reply_markup=confirm_kb())
                return

            result = calculate_result(ot, currency, amount)
            if not result:
                bot.send_message(uid, "❌ Не удалось получить курс. Попробуйте позже.")
                return

            user_data[uid]['result'] = result
            user_data[uid]['step'] = 'order_confirm'
            markup_pct = get_markup()

            preview = (
                f"✅ *Расчёт ({ot})*\n"
                f"───────────────────\n"
                f"📥 Сумма: `{result['amount']:,.2f} {result['currency']}`\n"
                f"📈 Курс {result['currency']}: `{result['sell_rate']}`\n"
                f"💰 В тенге: `{result['kzt']:,.2f} ₸`\n"
                f"───────────────────\n"
                f"📉 Курс USD: `{result['usd_buy']}`\n"
                f"💵 Чистый итог: `{result['amount_usd']:,.3f} USD`\n"
                f"➕ {result['commission_text']}: `{result['commission']:,.3f} USD`\n"
                f"───────────────────\n"
                f"🚀 *ИТОГО: {result['total_usd']:,.3f} USD*\n\n"
                f"Подтвердить заявку?"
            )
            bot.send_message(uid, preview, parse_mode="Markdown", reply_markup=confirm_kb())
        except:
            bot.send_message(uid, "⚠️ Введите корректную сумму\n\nПример: `5000`", parse_mode="Markdown")

    # --- Заявка: подтверждение ---
    elif step == 'order_confirm':
        if text == "✅ Подтвердить заявку":
            finalize_order(message)
        elif text == "❌ Отменить":
            user_data.pop(uid, None)
            bot.send_message(uid, "❌ Заявка отменена", reply_markup=main_menu(uid))
        else:
            bot.send_message(uid, "Нажмите кнопку ниже", reply_markup=confirm_kb())

    # --- Настройки ---
    elif step == 'set_markup':
        try:
            value = parse_number(text)
            if 0 <= value <= 10:
                set_markup(value)
                user_data.pop(uid, None)
                bot.send_message(uid, f"✅ Наценка установлена: *{value}%*",
                                 parse_mode="Markdown", reply_markup=main_menu(uid))
            else:
                bot.send_message(uid, "⚠️ Введите значение от 0 до 10")
        except:
            bot.send_message(uid, "⚠️ Введите число, например: `0.5`", parse_mode="Markdown")

# ============================================
# ФИНАЛИЗАЦИЯ ЗАЯВКИ
# ============================================

def finalize_order(message):
    uid = message.chat.id
    data = user_data.get(uid, {})
    name = data.get('name')
    phone = data.get('phone')
    if name and phone:
        client = {'name': name, 'phone': phone}
        save_client(uid, name, phone)
    else:
        client = get_client(uid) or {'name': 'Неизвестно', 'phone': 'Неизвестен'}
    ot = data.get('order_type')
    result = data.get('result')
    order_id = get_next_order_id()
    now = datetime.now().strftime('%d.%m.%Y %H:%M')

    if result:
        order_text = (
            f"📄 *Заявка номер: {order_id}*\n"
            f"📅 Дата: {now}\n"
            f"📌 Тип: {ot}\n"
            f"👤 Клиент: {client['name']}\n"
            f"📞 Телефон: {client['phone']}\n"
            f"💳 Оплата: `{result['amount']:,.2f} {result['currency']}`\n"
            f"💰 В тенге: `{result['kzt']:,.2f} ₸`\n"
            f"➕ {result['commission_text']}: `{result['commission']:,.3f} USD`\n"
            f"✅ *Получили USDT: {result['total_usd']:,.3f}*"
        )
    else:
        days = int(data.get('amount', 0))
        cost = data.get('cost_usd', 0)
        order_text = (
            f"📄 *Заявка номер: {order_id}*\n"
            f"📅 Дата: {now}\n"
            f"📌 Тип: {ot}\n"
            f"👤 Клиент: {client['name']}\n"
            f"📞 Телефон: {client['phone']}\n"
            f"📅 Дней аренды: {days}\n"
            f"💵 Стоимость: {'Бесплатно' if cost == 0 else str(cost)+'$'}"
        )

    save_order({'id': order_id, 'date': now, 'user_id': uid, 'type': ot,
                'client': client, 'result': result,
                'amount': data.get('amount'), 'currency': data.get('currency')})

    bot.send_message(uid, order_text, parse_mode="Markdown", reply_markup=main_menu(uid))
    bot.send_message(uid, "✅ Заявка успешно отправлена!")

    try:
        bot.send_message(CHANNEL_ID, f"🔔 *Новая заявка!*\n\n{order_text}", parse_mode="Markdown")
        print(f"✅ Заявка #{order_id} отправлена в {CHANNEL_ID}")
    except Exception as e:
        print(f"❌ Ошибка отправки в канал: {e}")
        try:
            bot.send_message(ADMIN_ID, f"🔔 *Новая заявка!*\n\n{order_text}", parse_mode="Markdown")
        except:
            pass

    user_data.pop(uid, None)

# ============================================
# МОИ ЗАЯВКИ
# ============================================

def show_my_orders(message):
    uid = message.chat.id
    my = [o for o in load_json(ORDERS_FILE, []) if o.get('user_id') == uid]
    if not my:
        bot.send_message(uid, "📋 У вас пока нет заявок", reply_markup=main_menu(uid))
        return
    text = "📋 *Ваши последние заявки:*\n\n"
    for o in my[-5:]:
        r = o.get('result')
        text += (f"*#{o['id']}* | {o['date']}\n📌 {o['type']} | {o['amount']} {o['currency']}\n"
                 f"✅ USDT: {r['total_usd']:,.3f}\n\n" if r else
                 f"*#{o['id']}* | {o['date']} | {o['type']}\n\n")
    bot.send_message(uid, text, parse_mode="Markdown", reply_markup=main_menu(uid))

# ============================================
# НАСТРОЙКИ АДМИНА
# ============================================

def start_settings(message):
    uid = message.chat.id
    if uid != ADMIN_ID:
        bot.send_message(uid, "❌ Нет доступа.")
        return
    markup = get_markup()
    user_data[uid] = {'step': 'set_markup'}
    bot.send_message(uid, f"⚙️ *Настройки*\n\nТекущая наценка: *{markup}%*\n\n"
                         f"✍️ Введите новый процент (например: `0.5`):",
                     parse_mode="Markdown", reply_markup=back_kb())

def show_all_orders(message):
    uid = message.chat.id
    if uid != ADMIN_ID:
        bot.send_message(uid, "❌ Нет доступа")
        return
    orders = load_json(ORDERS_FILE, [])
    if not orders:
        bot.send_message(uid, "📁 Заявок пока нет", reply_markup=main_menu(uid))
        return

    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow_start = today_start + timedelta(days=1)
    recent = []
    for o in orders:
        try:
            order_date = datetime.strptime(o.get('date', ''), '%d.%m.%Y %H:%M')
            if today_start <= order_date < tomorrow_start:
                recent.append((order_date, o))
        except:
            continue

    if not recent:
        bot.send_message(uid, "📁 За сегодня заявок нет", reply_markup=main_menu(uid))
        return

    recent.sort(key=lambda x: x[0], reverse=True)
    recent_orders = [o for _, o in recent[:20]]
    text = f"📁 *Заявки за сегодня ({len(recent)} шт):*\n\n"
    for o in recent_orders:
        r = o.get('result')
        c = o.get('client', {})
        if r:
            text += (f"*#{o['id']}* | {o['date']}\n"
                     f"👤 {c.get('name','?')} | 📞 {c.get('phone','?')}\n"
                     f"📌 {o['type']} | {o['amount']} {o['currency']}\n"
                     f"✅ USDT: {r['total_usd']:,.3f}\n\n")
        else:
            text += f"*#{o['id']}* | {o['date']} | {o['type']}\n\n"

    if len(recent) > len(recent_orders):
        text += f"_Показаны последние {len(recent_orders)} из {len(recent)} заявок._"

    bot.send_message(uid, text, parse_mode="Markdown", reply_markup=main_menu(uid))

# ============================================
# ЗАПУСК
# ============================================

if __name__ == '__main__':
    init_data()
    print("=" * 50)
    print("🚀 AB Finance Bot запущен!")
    print(f"📊 Курсы: Mig.kz")
    print(f"📢 Канал: {CHANNEL_ID}")
    print(f"👤 Админ ID: {ADMIN_ID}")
    print("=" * 50)

    while True:
        try:
            bot.polling(none_stop=True, interval=0, timeout=30)
        except Exception as e:
            print(f"❌ Ошибка: {e}")
            time.sleep(5)
