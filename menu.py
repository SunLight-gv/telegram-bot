# menu.py
from typing import Optional, Dict, List, Any, Union
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    CallbackQuery,
    Message,
)
from aiogram import Bot
from datetime import datetime, timezone, timedelta
import html
import sqlite3
import json
import config
from .database import db_get_order_by_id, load_masters, db_get_unassigned_orders

def _escape(s: Optional[str]) -> str:
    return "—" if s is None else html.escape(str(s))

def _fmt_money(value: Optional[float]) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):,.2f} ₽"
    except (ValueError, TypeError):
        return "0.00 ₽"

def _human_date(d: Optional[str]) -> str:
    if not d:
        return "—"
    for fmt in ("%d.%m.%Y, %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(d, fmt)
            return dt.strftime("%d.%m.%Y %H:%M") if "%H" in fmt else dt.strftime("%d.%m.%Y")
        except Exception:
            continue
    return _escape(d)

STATUS_BADGES: Dict[str, str] = {
    "assigned": "🟦 Назначен",
    "accepted": "🟩 Принят",
    "enroute": "🚗 В пути",
    "in_work": "🔧 В работе",
    "closed_success": "✅ Закрыт — оплачен",
    "closed_partial": "⚠️ Закрыт частично",
    "refused": "❌ Отказ",
    "modern": "🛠 Модернизация",
    "unassigned": "📦 Не назначен",
}

EDITABLE_FIELDS_MAP = {
    "number": "Номер заказа",
    "city": "Город",
    "datetime": "Дата и время",
    "address": "Адрес",
    "apartment": "Квартира/Офис",
    "client": "Клиент",
    "phone": "Телефон",
    "master_id": "ID Мастера",
    "master_name": "Имя Мастера",
    "tech": "Техника",
    "type": "Тип заявки",
    "description": "Описание",
    "status": "Статус",
    "total": "Общая сумма",
    "paid": "Оплачено",
    "expense": "Расходы",
    "prepayment": "Предоплата",
    "expected_sum": "Ожидаемая сумма",
    "expected_close_date": "Дата закрытия (план)",
    "comment": "Комментарий",
    "warranty": "Гарантия"
}

def _inline_button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)

def inline_markup_from_rows(rows: List[List[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)

def one_button(text: str, callback_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=callback_data)]])

def kb_back(dest: str = "main") -> InlineKeyboardMarkup:
    return one_button("↩️ Назад", f"back:{dest}")

def kb_master_menu(is_dispatcher: bool) -> InlineKeyboardMarkup:
    kb = [
        [
            InlineKeyboardButton(text="📋 Мои активные заказы", callback_data="menu:active"),
            InlineKeyboardButton(text="🔁 Мои модернизации", callback_data="menu:mods")
        ],
        [
            InlineKeyboardButton(text="💸 Мои долги", callback_data="menu:debts"),
            InlineKeyboardButton(text="📊 Моя статистика", callback_data="menu:stats")
        ]
    ]
    if is_dispatcher:
        kb.append([
             InlineKeyboardButton(text="🆕 Создать новый заказ", callback_data="admin:create_order"),
             InlineKeyboardButton(text="✏️ Редактировать заказ", callback_data="admin:edit_order")
        ])
        kb.append([
            InlineKeyboardButton(text="⚙️ Управление мастерами", callback_data="menu:masters"),
            InlineKeyboardButton(text="📦 Нераспределенные", callback_data="menu:unassigned")
        ])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def kb_master_management() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Список мастеров", callback_data="mgr:list")],
        [InlineKeyboardButton(text="➕ Добавить мастера", callback_data="mgr:add_master")],
        [InlineKeyboardButton(text="↩️ Назад в админ-панель", callback_data="back:admin")]
    ])

def kb_unassigned() -> InlineKeyboardMarkup:
    return one_button("📦 Показать нераспределенные заказы", "menu:unassigned")

def kb_assign_order(order_id: int) -> InlineKeyboardMarkup:
    return one_button("🔎 Назначить мастера на этот заказ", f"assign:{order_id}")

def compact_order_kb(order_id: int) -> InlineKeyboardMarkup:
    return one_button("✅ Принять этот заказ", f"order:accept:{order_id}")

def kb_order_actions(order_id: int, status: Optional[str] = None, is_admin: bool = False) -> InlineKeyboardMarkup:
    s = (status or "").lower()
    rows: List[List[InlineKeyboardButton]] = []
    if s in ("", "unassigned", "assigned"):
        rows.append([InlineKeyboardButton(text="✅ Принять заказ", callback_data=f"order:accept:{order_id}")])
    elif s == "accepted":
        rows.append([InlineKeyboardButton(text="🚗 В пути к клиенту", callback_data=f"order:enroute:{order_id}")])
    elif s == "enroute":
        rows.append([InlineKeyboardButton(text="🔧 Начать работу", callback_data=f"order:inwork:{order_id}")])
    elif s == "in_work":
        rows.append([
            InlineKeyboardButton(text="✅ Готово", callback_data=f"order:done:{order_id}"),
            InlineKeyboardButton(text="❌ Отказ", callback_data=f"order:refuse:{order_id}")
        ])
        rows.append([InlineKeyboardButton(text="🛠 Перевести в модернизацию", callback_data=f"order:modern:{order_id}")])
    elif s == "modern":
        rows.append([InlineKeyboardButton(text="✅ Завершить (закрыть заказ)", callback_data=f"order:done:{order_id}")])

    # Новая кнопка для переназначения заказа, доступная только админу
    if is_admin:
        rows.append([InlineKeyboardButton(text="🔄 Переназначить заказ", callback_data=f"admin:reassign:{order_id}")])

    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="back:active")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

# Новое меню для выбора опций переназначения
def kb_reassign_options(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👨‍🔧 Назначить другому мастеру", callback_data=f"reassign:select_master:{order_id}")],
        [InlineKeyboardButton(text="📦 Вернуть в нераспределенные", callback_data=f"reassign:to_unassigned:{order_id}")],
        [InlineKeyboardButton(text="↩️ Отмена", callback_data=f"view:{order_id}")]
    ])

def kb_enroute(order_id: int) -> InlineKeyboardMarkup:
    return one_button("🚗 Пометить как в пути", f"order:enroute:{order_id}")

def kb_inwork(order_id: int) -> InlineKeyboardMarkup:
    return one_button("🔧 Начать работу", f"order:inwork:{order_id}")

def kb_work_actions(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Завершить и ввести финансы", callback_data=f"order:done:{order_id}"),
            InlineKeyboardButton(text="❌ Отказ", callback_data=f"order:refuse:{order_id}")
        ],
        [InlineKeyboardButton(text="🛠 Отправить в модернизацию", callback_data=f"order:modern:{order_id}")]
    ])

def kb_paid_choices(order_id: int, total: float) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="💵 Оплачено полностью", callback_data=f"order:paid_full:{order_id}"),
            InlineKeyboardButton(text="✍️ Ввести сумму вручную", callback_data=f"order:paid_manual:{order_id}")
        ],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="back:active")]
    ])

def kb_receipt_prompt() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭️ Пропустить", callback_data="skip:receipt")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="back:active")]
    ])

def kb_bso_prompt() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭️ Пропустить", callback_data="skip:bso")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="back:active")]
    ])

def kb_photo_tech_prompt() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭️ Пропустить", callback_data="skip:photo_tech")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="back:active")]
    ])

def kb_comment_prompt() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭️ Пропустить", callback_data="skip:comment")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="back:active")]
    ])

def reply_kb_main(is_dispatcher: bool) -> ReplyKeyboardMarkup:
    keyboard = [
        [KeyboardButton(text="📋 Активные"), KeyboardButton(text="🔁 Модернизации")],
        [KeyboardButton(text="💸 Долги"), KeyboardButton(text="📊 Статистика")],
        [KeyboardButton(text="Меню")]
    ]
    if is_dispatcher:
        keyboard.insert(0, [KeyboardButton(text="🆕 Создать заказ")])
        keyboard.insert(1, [KeyboardButton(text="Нераспределенные заказы")])
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)

def reply_kb_skip() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Пропустить")]], resize_keyboard=True, one_time_keyboard=True)

def kb_order_types() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="Впервые"), KeyboardButton(text="Повтор")],
        [KeyboardButton(text="Гарантия")]
    ], resize_keyboard=True, one_time_keyboard=True)

async def kb_select_masters(selected: List[int], bot: Bot) -> InlineKeyboardMarkup:
    masters = load_masters()
    kb: List[List[InlineKeyboardButton]] = []
    for i in range(0, len(masters), 2):
        row: List[InlineKeyboardButton] = []
        for j in range(2):
            if i + j < len(masters):
                mid = masters[i + j]
                mark = "✅ " if mid in selected else ""
                mname = await get_master_name(mid, bot)
                row.append(InlineKeyboardButton(text=f"{mark}{mname}", callback_data=f"toggle_master:{mid}"))
        kb.append(row)
    kb.append([InlineKeyboardButton(text="Готово — назначить", callback_data="done_select_masters")])
    kb.append([InlineKeyboardButton(text="↩️ Отмена", callback_data="back:create")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def kb_edit_order(order_id: int) -> InlineKeyboardMarkup:
    buttons = []
    fields_to_edit = [
        "city", "datetime", "address", "apartment", "client", "phone",
        "tech", "type", "description", "status", "total", "paid", "expense"
    ]
    for field in fields_to_edit:
        label = EDITABLE_FIELDS_MAP.get(field, field.capitalize())
        buttons.append([InlineKeyboardButton(text=f"✏️ Изменить: {label}", callback_data=f"edit_field:{order_id}:{field}")])
    
    buttons.append([InlineKeyboardButton(text="✅ Завершить", callback_data=f"edit_done:{order_id}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def kb_edit_cancel(order_id: int) -> InlineKeyboardMarkup:
    return one_button("↩️ Назад к выбору поля", f"edit_cancel:{order_id}")

def compact_order(order: Dict) -> str:
    number = _escape(order.get("number") or "—")
    when = _human_date(order.get("datetime"))
    tech = _escape(order.get("tech") or "—")
    return f"📌 Номер заказа: <b>{number}</b>\n📅 Дата/время: <b>{when}</b>\n🧰 Техника: <b>{tech}</b>"

def format_order(order: Dict, show_apartment: bool = False, mask_apartment: bool = True, is_admin: bool = False) -> str:
    number = _escape(order.get("number") or "—")
    city = _escape(order.get("city") or "—")
    when = _human_date(order.get("datetime"))
    status = STATUS_BADGES.get((order.get("status") or "").lower(), _escape(order.get("status") or "—"))
    addr = _escape(order.get("address") or "—")
    apt = _escape((order.get("apartment") or "").strip())
    apt_text = f"кв. {apt}" if apt and apt != "—" and show_apartment else ("кв. ***" if apt and apt != "—" and mask_apartment else "—")
    
    tech = _escape(order.get("tech") or "—")
    client = _escape(order.get("client") or "—")
    master = _escape(order.get("master_name") or "—")
    otype = _escape(order.get("type") or "—")
    desc = _escape(order.get("description") or "—")
    total = order.get("total")
    paid = order.get("paid")
    expense = order.get("expense")
    
    lines: List[str] = [
        f"<b>🔖 Заказ #{number}</b> | <i>{status}</i>",
        f"🏙 <b>Город:</b> {city}",
        f"📅 <b>Дата/время:</b> {when}",
        f"📍 <b>Адрес:</b> {addr} | {apt_text}",
        f"🛠 <b>Техника:</b> {tech}",
        f"👤 <b>Клиент:</b> {client}",
    ]
    
    # Администраторам и в группе показываем телефон
    if is_admin:
        lines.append(f"📞 <b>Телефон:</b> {_escape(order.get('phone') or '—')}")
    
    lines.extend([
        f"👷 <b>Мастер:</b> {master}",
        f"🏷 <b>Тип заявки:</b> {otype}",
        f"\n<b>📝 Описание:</b>\n<code>{desc}</code>"
    ])
    
    if any(x is not None for x in (total, paid, expense)):
        lines.append(f"\n<b>💰 Финансы:</b>")
        lines.append(f" • Общая сумма: {_fmt_money(total)}")
        lines.append(f" • Оплачено: {_fmt_money(paid)}")
        lines.append(f" • Расходы: {_fmt_money(expense)}")
        if isinstance(total, (int, float)) and isinstance(paid, (int, float)):
            lines.append(f" • Долг: {_fmt_money(total - paid)}")

    comment = order.get('comment')
    if comment:
        lines.append(f"\n💬 <b>Комментарий мастера:</b> <i>{_escape(comment)}</i>")
    
    closed_at = order.get("closed_at")
    if closed_at:
        lines.append(f"\n📌 <b>Дата закрытия:</b> {_escape(closed_at)}")

    warranty = order.get('warranty')
    if warranty:
        lines.append(f"\n🛡️ <b>Гарантия:</b> {_escape(warranty)}")

    return "\n".join(lines)


def format_new_order(order: Dict) -> str:
    number = _escape(order.get("number") or "—")
    city = _escape(order.get("city") or "—")
    dt_parts = order.get("datetime", "").split(", ")
    date = dt_parts[0] if dt_parts else "—"
    time = dt_parts[1] if len(dt_parts) > 1 else "—"
    addr = _escape(order.get("address") or "—")
    client = _escape(order.get("client") or "—")
    phone = _escape(order.get("phone") or "—")
    master = _escape(order.get("master_name") or "не назначен")
    tech = _escape(order.get("tech") or "—")
    otype = _escape(order.get("type") or "—")
    desc = _escape(order.get("description") or "—")
    return "\n".join([
        f"📬 НОВАЯ ЗАЯВКА #{number}",
        f"🏙 Город: {city}",
        f"📍 Адрес: {addr}",
        f"📅 Дата: {date}",
        f"⏰ Время: {time}",
        f"👤 Клиент: {client}",
        f"📞 Телефон: {phone}",
        f"🔧 Мастер: {master}",
        f"🧰 Техника: {tech}",
        f"📌 Тип: {otype}",
        f"📝 Описание: {desc}"
    ])

def get_welcome_text() -> str:
    masters_count = len(load_masters())
    admins_count = len(getattr(config, "ADMIN_IDS", []))
    return "\n".join([
        "<b>Добро пожаловать в систему управления заказами</b>",
        "<i>Этот бот помогает назначать и закрывать заказы, фиксировать оплаты и файлы.</i>\n",
        "<blockquote>",
        "• Просматривайте и принимайте назначенные заказы.",
        "• Меняйте статус: в пути, в работе, готово, отказ.",
        "• Администраторам доступно создание и распределение заказов.",
        "</blockquote>",
        f"Админов: <b>{admins_count}</b>, Мастеров: <b>{masters_count}</b>"
    ])
    
def text_created_orders(created: List[tuple]) -> str:
    return "<b>Созданы и отправлены заказы:</b>\n" + "\n".join(
        f"• Заказ <code>{_escape(str(oid))}</code> → <b>{_escape(mname)}</b>" for oid, mid, mname in created
    )

def text_no_created_orders() -> str:
    return "Не удалось создать заказы. Проверьте ID мастеров."

def text_unassigned_created(oid: int, number: str) -> str:
    return f"Неназначенный заказ создан: <b>#{_escape(number)}</b> (ID: <code>{oid}</code>)"

def text_usage_add_master() -> str:
    return 'Использование: /add_master <telegram_id>'

def text_invalid_id() -> str:
    return 'Неверный ID (ожидается число).'

def text_master_already_exists() -> str:
    return 'Мастер с таким ID уже в списке.'

def text_master_added(mid: int) -> str:
    return f'Мастер <b>{mid}</b> успешно добавлен.'

def text_usage_remove_master() -> str:
    return 'Использование: /remove_master <telegram_id>'

def text_master_not_found() -> str:
    return 'Мастер с таким ID не найден.'

def text_master_removed(mid: int) -> str:
    return f'Мастер <b>{mid}</b> удалён.'

def text_edit_header(order: dict) -> str:
    return f"⚙️ <b>Редактирование заказа #{_escape(order.get('number'))}</b>\n\nВыберите поле для изменения:"

def text_prompt_edit_field(field_key: str) -> str:
    field_name = EDITABLE_FIELDS_MAP.get(field_key, field_key)
    return f"Введите новое значение для поля '<b>{_escape(field_name)}</b>':"

def text_no_active_orders() -> str:
    return "У вас нет активных заказов."

def text_active_orders(list_lines: List[str]) -> str:
    return "<b>Активные заказы</b>\n\n" + ("\n".join(list_lines) if list_lines else "Пусто")

def text_no_mods() -> str:
    return "У вас нет текущих модернизаций."

def text_mods(list_lines: List[str]) -> str:
    return "<b>Модернизации</b>\n\n" + "\n".join(list_lines)

def text_no_debts() -> str:
    return "У вас нет заказов с долгом."

def text_debts(list_lines: List[str]) -> str:
    return "<b>Долги по заказам</b>\n\n" + "\n".join(list_lines)

def format_stats(row, success, partial, refused, modern, month, avg_success) -> str:
    lines = [
        "<b>📊 Ваша статистика</b>\n",
        "<pre>",
        f"Всего заявок:        {int((row or {}).get('cnt', 0))}",
        f"  Успешно (оплачено): {int((success or {}).get('cnt_success', 0))}",
        f"  Частично:            {int((partial or {}).get('cnt_partial', 0))}",
        f"  Отказы:              {int((refused or {}).get('cnt_refused', 0))}",
        f"  Модернизации:        {int((modern or {}).get('cnt_modern', 0))}",
        "",
        f"Оборот (прибыль):   {_fmt_money((row or {}).get('turnover'))}",
        f"Оборот за 30 дн:    {_fmt_money((month or {}).get('month_turnover'))}",
        f"Средний чек (все):     {_fmt_money((row or {}).get('avg_total'))}",
        f"Средний чек (успеш.): {_fmt_money((avg_success or {}).get('avg_success'))}",
        "</pre>",
    ]
    return "\n".join(lines)

def text_master_management() -> str:
    return "<b>Управление мастерами</b>\nЗдесь вы можете добавлять и просматривать список мастеров."

def text_add_master_prompt() -> str:
    return "Чтобы добавить мастера, отправьте: <code>/add_master &lt;telegram_id&gt;</code>"

def text_no_orders() -> str:
    return "Заказов пока нет."

def text_last_orders(lines: List[str]) -> str:
    return "<b>Последние заказы</b>\n\n" + "\n".join(lines)

def format_order_line(r) -> str:
    order = dict(r)
    num = _escape(order.get('number',''))
    mname = _escape(order.get('master_name') or str(order.get('master_id') or ''))
    status = STATUS_BADGES.get((order.get('status') or '').lower(), '—')
    dt = _escape(order.get('datetime') or '')
    return f"#{num} — {status} — {mname} — {dt}"

def text_select_masters(selected: List[int]) -> str:
    if not selected:
        return "Выберите одного или нескольких мастеров из списка."
    return "Выбранные мастера:\n" + "\n".join(f"• {s}" for s in selected)

def text_order_not_found_or_assigned() -> str:
    return "Заказ не найден или уже назначен."

def text_order_assigned(number: str, mname: str) -> str:
    return f"✅ Заказ <b>#{_escape(number)}</b> назначен мастеру <b>{_escape(mname)}</b>."

def text_skipped_receipt() -> str:
    return "Чек пропущен. Теперь пришлите фото БСО или пропустите."

def text_skipped_bso() -> str:
    return "БСО пропущен. Можете оставить комментарий к заказу."

def text_skipped_photo_tech() -> str:
    return "Фото техники пропущено. Можете оставить комментарий."

def text_comment_skipped_closed(oid: int, status: str) -> str:
    order = db_get_order_by_id(oid) or {}
    return f"Комментарий пропущен. Заказ <b>{_escape(order.get('number','?'))}</b> закрыт: <b>{_escape(status)}</b>."

def text_comment_skipped_modern(oid: int) -> str:
    order = db_get_order_by_id(oid) or {}
    return f"Комментарий пропущен. Заказ <b>{_escape(order.get('number','?'))}</b> в модернизации."

def text_ask_total() -> str:
    return "Введите общую сумму заказа (например, 1500)."

def text_ask_refuse_reason() -> str:
    return "Укажите причину отказа."

def text_ask_prepay() -> str:
    return "Введите сумму предоплаты (например, 500)."

def text_ask_paid_actual() -> str:
    return "Укажите фактически уплаченную сумму."

def text_ask_expense() -> str:
    return "Укажите расходы. Введите 0, если их нет."

def text_ask_receipt() -> str:
    return "Прикрепите фото чеков (до 5 в сообщении)."

def text_receipt_accepted() -> str:
    return "Фото чеков принято. Теперь прикрепите фото БСО."

def text_save_photo_failed() -> str:
    return "Не удалось сохранить фото. Попробуйте снова."

def text_need_receipt_photo() -> str:
    return "Прикрепите фото чека или пропустите."

def text_ask_bso() -> str:
    return "Прикрепите фото БСО (до 5)."

def text_bso_accepted() -> str:
    return "Фото БСО принято. Можете добавить комментарий."

def text_need_bso_photo() -> str:
    return "Прикрепите фото БСО или пропустите."

def text_comment_accepted_closed(oid: int, status: str) -> str:
    order = db_get_order_by_id(oid) or {}
    return f"Комментарий принят. Заказ <b>{_escape(order.get('number','?'))}</b> закрыт: <b>{_escape(status)}</b>."

def text_order_refused(oid: int, reason: str) -> str:
    order = db_get_order_by_id(oid) or {}
    return f"Заказ <b>{_escape(order.get('number','?'))}</b> закрыт как отказ. Причина: {_escape(reason)}"

def text_invalid_number() -> str:
    return "Неверный формат. Введите число, например 1500."

def text_ask_expected_sum() -> str:
    return "Укажите ожидаемую сумму по модернизации."

def text_ask_expected_date() -> str:
    return "Укажите дату закрытия модернизации в формате ДД.ММ.ГГГГ."

def text_invalid_date() -> str:
    return "Неверный формат даты. Используйте ДД.ММ.ГГГГ."

def text_ask_photo_tech() -> str:
    return "Прикрепите фото техники (до 5)."

def text_photo_tech_accepted() -> str:
    return "Фото техники принято. Можете оставить комментарий."

def text_need_photo_tech() -> str:
    return "Требуется фото техники. Прикрепите или пропустите."

def text_comment_accepted_modern(oid: int) -> str:
    order = db_get_order_by_id(oid) or {}
    return f"Комментарий принят. Заказ <b>{_escape(order.get('number','?'))}</b> переведен в модернизацию."

# Улучшенные тексты для создания заказа
def text_ask_city() -> str:
    return "Начинаем создание нового заказа. <b>Введите город:</b>"

def text_ask_datetime() -> str:
    return "Отлично. Теперь <b>укажите дату и время</b> визита (например, 19.08.2025, 14:30)."

def text_invalid_datetime() -> str:
    return "Неверный формат. Используйте ДД.ММ.ГГГГ, ЧЧ:ММ."

def text_ask_address() -> str:
    return "Принято. <b>Введите адрес клиента</b> (улица и номер дома)."

def text_ask_apartment() -> str:
    return "<b>Укажите номер квартиры или офиса.</b> Если его нет, пропустите."

def text_ask_client() -> str:
    return "<b>Введите имя клиента.</b>"

def text_ask_phone() -> str:
    return "<b>Введите контактный телефон клиента.</b>"

def text_ask_tech() -> str:
    return "Почти готово. <b>Укажите тип техники</b> (например, Стиральная машина, Холодильник)."

def text_ask_type() -> str:
    return "<b>Выберите тип заявки</b> с помощью кнопок ниже."

def text_invalid_type() -> str:
    return "Неверный тип. Выберите одну из кнопок."

def text_ask_description() -> str:
    return "И последнее: <b>кратко опишите проблему</b> со слов клиента."


async def get_master_name(mid: int, bot: Bot) -> str:
    try:
        chat = await bot.get_chat(mid)
        full = getattr(chat, "full_name", "") or f"{getattr(chat, 'first_name', '')} {getattr(chat, 'last_name', '')}".strip()
        return full or str(mid)
    except Exception:
        return str(mid)

def text_admin_panel() -> str:
    return "<b>Админ-панель</b>\nВыберите действие:"

# Новое, структурированное меню админ-панели
def kb_admin_panel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗂️ Все активные заказы", callback_data="admin:all_active")],
        [InlineKeyboardButton(text="📦 Нераспределенные заказы", callback_data="admin:unassigned")],
        [InlineKeyboardButton(text="👨‍🔧 Управление мастерами", callback_data="admin:masters")],
        [InlineKeyboardButton(text="📊 Статистика мастеров", callback_data="admin:stats")],
        [
            InlineKeyboardButton(text="🆕 Создать", callback_data="admin:create_order"),
            InlineKeyboardButton(text="✏️ Редактировать", callback_data="admin:edit_order")
        ],
        [InlineKeyboardButton(text="↩️ Назад в меню", callback_data="back:main")]
    ])


def text_no_unassigned() -> str:
    return "Нет нераспределенных заказов."

def text_unassigned_orders(lines: List[str]) -> str:
    return "<b>Нераспределенные заказы</b>\n\n" + "\n".join(lines)

def format_masters_stats(stats: List[dict]) -> str:
    if not stats:
        return "<b>Статистика мастеров</b>\nНет данных."
    
    lines = ["<b>📊 Статистика по мастерам</b>"]
    
    for s in stats:
        mname = _escape(s.get('master_name', str(s.get('master_id'))))
        lines.append(f"\n👨‍🔧 <b>Мастер: {mname}</b>")
        lines.append("<pre>")
        lines.append(f"Всего заявок:        {s.get('total_orders', 0)}")
        lines.append(f"  Успешно (оплачено): {s.get('closed_success', 0)}")
        lines.append(f"  Частично:            {s.get('closed_partial', 0)}")
        lines.append(f"  Отказы:              {s.get('refused', 0)}")
        lines.append(f"  Модернизации:        {s.get('modern', 0)}")
        lines.append("")
        lines.append(f"Оборот (прибыль):   {_fmt_money(s.get('turnover'))}")
        lines.append(f"Оборот за 30 дн:    {_fmt_money(s.get('month_turnover'))}")
        lines.append(f"Средний чек (все):     {_fmt_money(s.get('avg_total'))}")
        lines.append(f"Средний чек (успеш.): {_fmt_money(s.get('avg_success'))}")
        lines.append("</pre>")

    return "\n".join(lines)

async def safe_edit_message(callback: CallbackQuery, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None):
    try:
        if callback.message:
            await callback.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)
    except Exception:
        try:
            chat_id = callback.message.chat.id if callback.message else callback.from_user.id
            await callback.bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)
        except Exception as e:
            pass

async def show_active(callback: CallbackQuery, user_id: int, is_admin: bool):
    from .database import db_get_active_orders_for_user
    rows = db_get_active_orders_for_user(user_id)
    if not rows:
        await safe_edit_message(callback, text_no_active_orders(), kb_back("main"))
        return
    kb_rows = []
    for r in rows:
        order = dict(r)
        num = _escape(order.get("number") or str(order.get("id")))
        badge = STATUS_BADGES.get((order.get("status") or "").lower(), "—")
        kb_rows.append([_inline_button(f"#{num} — {badge}", f"view:{order['id']}")])
    kb_rows.append([_inline_button("↩️ Назад", "back:main")])
    await safe_edit_message(callback, "<b>Активные заказы:</b>", inline_markup_from_rows(kb_rows))

# Новая функция для отображения всех активных заказов для админа
async def show_all_active_orders(callback: CallbackQuery):
    # Эта функция импортируется из main.py, где она временно определена
    from main import db_get_all_active_orders
    rows = db_get_all_active_orders()
    if not rows:
        await safe_edit_message(callback, "В данный момент нет активных заказов.", kb_back("admin"))
        return
    kb_rows = []
    for r in rows:
        order = dict(r)
        num = _escape(order.get("number") or str(order.get("id")))
        badge = STATUS_BADGES.get((order.get("status") or "").lower(), "—")
        mname = _escape(order.get("master_name", "Не назначен"))
        kb_rows.append([_inline_button(f"#{num} ({mname}) — {badge}", f"view:{order['id']}")])
    kb_rows.append([_inline_button("↩️ Назад в админ-панель", "back:admin")])
    await safe_edit_message(callback, "<b>Все активные заказы:</b>", inline_markup_from_rows(kb_rows))


async def show_mods(callback: CallbackQuery, user_id: int, is_admin: bool):
    from .database import db_get_mods_for_user
    rows = db_get_mods_for_user(user_id)
    if not rows:
        await safe_edit_message(callback, text_no_mods(), kb_back("main"))
        return
    kb_rows = []
    for r in rows:
        order = dict(r)
        num = _escape(order.get("number") or str(order.get("id")))
        kb_rows.append([_inline_button(f"#{num}", f"view:{order['id']}")])
    kb_rows.append([_inline_button("↩️ Назад", "back:main")])
    await safe_edit_message(callback, "<b>Модернизации:</b>", inline_markup_from_rows(kb_rows))

async def show_debts(callback: CallbackQuery, user_id: int, is_admin: bool):
    from .database import db_get_debts_for_user
    rows = db_get_debts_for_user(user_id)
    if not rows:
        await safe_edit_message(callback, text_no_debts(), kb_back("main"))
        return
    kb_rows = []
    for r in rows:
        order = dict(r)
        debt = (order.get("total") or 0) - (order.get("paid") or 0)
        num = _escape(order.get("number") or str(order.get("id")))
        kb_rows.append([_inline_button(f"#{num} (долг: {_fmt_money(debt)})", f"view:{order['id']}")])
    kb_rows.append([_inline_button("↩️ Назад", "back:main")])
    await safe_edit_message(callback, "<b>Долги по заказам:</b>", inline_markup_from_rows(kb_rows))

async def show_stats(callback: CallbackQuery, user_id: int, is_admin: bool):
    from .database import db_get_stats_for_user
    row, success, partial, refused, modern, month, avg_success = db_get_stats_for_user(user_id)
    stats_text = format_stats(row, success, partial, refused, modern, month, avg_success)
    await safe_edit_message(callback, stats_text, kb_back("main"))

async def show_masters(callback: CallbackQuery):
    masters = load_masters()
    lines = []
    for mid in masters:
        mname = await get_master_name(mid, callback.bot)
        lines.append(f"• {mname} — <code>{mid}</code>")
    text = "<b>Список мастеров</b>\n\n" + ("\n".join(lines) if lines else "Список пуст.")
    await safe_edit_message(callback, text, kb_back("admin")) # Возврат в админ-панель

# Функция доработана: теперь она принимает префикс для callback и корректно формирует кнопку "Назад"
async def show_masters_assign(callback: CallbackQuery, oid: int, user_id: int, callback_prefix: str = "select_master"):
    masters = load_masters()
    kb_rows = []
    for i in range(0, len(masters), 2):
        row = []
        for j in range(2):
            if i + j < len(masters):
                mid = masters[i + j]
                mname = await get_master_name(mid, callback.bot)
                row.append(InlineKeyboardButton(text=mname, callback_data=f"{callback_prefix}:{mid}:{oid}"))
        kb_rows.append(row)
    
    # Логика кнопки "Назад": при переназначении возвращаемся к просмотру заказа, иначе - к списку нераспределенных
    back_callback = f"view:{oid}" if callback_prefix.startswith("reassign") else "back:unassigned"
    kb_rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=back_callback)])
    await safe_edit_message(callback, "Выберите мастера для назначения:", InlineKeyboardMarkup(inline_keyboard=kb_rows))

async def show_unassigned(callback: CallbackQuery, user_id: int, is_admin: bool):
    if not is_admin:
        return
    rows = db_get_unassigned_orders()
    if not rows:
        await safe_edit_message(callback, "Нет нераспределенных заказов.", kb_back("admin"))
        return
    kb_rows = []
    for r in rows:
        order = dict(r)
        num = _escape(order.get("number") or str(order.get("id")))
        tech = _escape(order.get('tech', '—'))
        kb_rows.append([InlineKeyboardButton(text=f"Распределить #{num} ({tech})", callback_data=f"assign:{order['id']}")])
    # Убедимся, что возврат идет в админ-панель
    kb_rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="back:admin")])
    await safe_edit_message(callback, "<b>Нераспределенные заказы:</b>", InlineKeyboardMarkup(inline_keyboard=kb_rows))

async def show_unassigned_from_reply(message: Message):
    user_id = message.from_user.id
    is_dispatcher = user_id == config.DISPATCHER_ID
    if not is_dispatcher:
        return
    rows = db_get_unassigned_orders()
    if not rows:
        await message.reply("Нет нераспределенных заказов.", reply_markup=reply_kb_main(is_dispatcher))
        return
    
    kb_rows = []
    for r in rows:
        order = dict(r)
        num = _escape(order.get("number") or str(order.get("id")))
        tech = _escape(order.get('tech', '—'))
        kb_rows.append([InlineKeyboardButton(text=f"Распределить #{num} ({tech})", callback_data=f"assign:{order['id']}")])
    
    text = "<b>Нераспределенные заказы:</b>"
    await message.reply(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))