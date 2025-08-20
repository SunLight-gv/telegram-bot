# main.py
import asyncio
import logging
import html
import time
import requests
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, List, Union
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import Message, CallbackQuery
from aiogram.filters import Command
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
import sqlite3
import json
import config
from modules import menu
from modules.database import (
    init_db,
    db_insert_order,
    db_get_order_by_id,
    db_update_order,
    db_get_last_orders,
    db_get_active_orders_for_user,
    db_get_mods_for_user,
    db_get_debts_for_user,
    db_get_stats_for_user,
    load_masters,
    save_masters,
    db_get_unassigned_orders,
    db_get_masters_stats,
    DB_PATH
)
from aiogram import Router
# Import _escape for new function
from modules.menu import _escape

logger = logging.getLogger("bot")
handler = logging.StreamHandler()
fmt = "%(asctime)s │ %(levelname)s │ %(message)s"
handler.setFormatter(logging.Formatter(fmt, "%d.%m.%Y %H:%M:%S"))
logger.addHandler(handler)
logger.setLevel(logging.INFO)

FLOW_STATE_FILE = "flow_state.json"
FLOW_STATE: Dict[int, Dict[str, Any]] = {}
RESEND_TASKS: Dict[int, asyncio.Task] = {}

# Новая функция для получения всех активных заказов. В идеале должна быть в database.py
def db_get_all_active_orders() -> List[sqlite3.Row]:
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        active_statuses = ('assigned', 'accepted', 'enroute', 'in_work')
        query = f"SELECT * FROM orders WHERE status IN ({','.join(['?']*len(active_statuses))}) ORDER BY id DESC"
        cur.execute(query, active_statuses)
        return cur.fetchall()

def load_flow_state():
    global FLOW_STATE
    try:
        with open(FLOW_STATE_FILE, 'r') as f:
            data = json.load(f)
            FLOW_STATE = {int(k): v for k, v in data.items()}
        logger.info("Состояния загружены из файла")
    except FileNotFoundError:
        logger.info("Файл состояний не найден, старт с пустыми")
    except Exception as e:
        logger.error(f"Ошибка загрузки состояний: {e}")

def save_flow_state():
    try:
        with open(FLOW_STATE_FILE, 'w') as f:
            json.dump({str(k): v for k, v in FLOW_STATE.items()}, f, indent=4)
    except Exception as e:
        logger.error(f"Ошибка сохранения состояний: {e}")

bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())

def is_admin(user_id: int) -> bool:
    try:
        admin_ids = [int(i) for i in getattr(config, "ADMIN_IDS", [])]
        return user_id in admin_ids
    except (ValueError, TypeError):
        return False

@dp.message(Command('admin'))
async def cmd_admin(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.reply(menu.text_admin_panel(), reply_markup=menu.kb_admin_panel())

# Новая центральная функция для отправки и обновления информации о заказе в группе
async def post_or_update_order_in_group(bot: Bot, order_id: int):
    group_id = getattr(config, "ORDER_ACTIVITY_GROUP_ID", None)
    if not group_id:
        return

    order = db_get_order_by_id(order_id)
    if not order:
        return

    text = menu.format_order(order, show_apartment=True, mask_apartment=False, is_admin=True)
    group_message_id = order.get('group_message_id')

    try:
        if group_message_id:
            await bot.edit_message_text(chat_id=group_id, message_id=group_message_id, text=text, parse_mode=ParseMode.HTML)
        else:
            msg = await bot.send_message(chat_id=group_id, text=text, parse_mode=ParseMode.HTML)
            db_update_order(order_id, group_message_id=msg.message_id)
    except TelegramBadRequest as e:
        if "message is not modified" in e.message:
            pass  # Ничего страшного, сообщение не изменилось
        elif "message to edit not found" in e.message:
            # Сообщение было удалено из группы, отправляем новое
            try:
                msg = await bot.send_message(chat_id=group_id, text=text, parse_mode=ParseMode.HTML)
                db_update_order(order_id, group_message_id=msg.message_id)
            except Exception as post_e:
                logger.error(f"Не удалось повторно отправить сообщение о заказе #{order_id} в группу: {post_e}")
        else:
            logger.error(f"Ошибка API Telegram при обновлении заказа #{order_id} в группе: {e}")
    except Exception as e:
        logger.error(f"Не удалось отправить/обновить заказ #{order_id} в группе: {e}")

# Новая функция для деактивации сообщения у мастера
async def deactivate_master_order_message(bot: Bot, master_id: Optional[int], message_id: Optional[int], order_number: str):
    if not all([master_id, message_id, order_number]):
        return
    try:
        text = f"❌ Заказ <b>#{_escape(order_number)}</b> был снят с вас или переназначен. Он больше не активен."
        await bot.edit_message_text(
            chat_id=master_id,
            message_id=message_id,
            text=text,
            reply_markup=None  # Убираем клавиатуру
        )
    except Exception as e:
        logger.warning(f"Не удалось деактивировать сообщение о заказе #{order_number} для мастера {master_id}: {e}")

@dp.callback_query(lambda c: c.data == "admin:unassigned")
async def cb_admin_unassigned(callback: CallbackQuery):
    await callback.answer()
    if not is_admin(callback.from_user.id):
        return
    await menu.show_unassigned(callback, callback.from_user.id, True)

@dp.callback_query(lambda c: c.data == "admin:stats")
async def cb_admin_stats(callback: CallbackQuery):
    await callback.answer()
    if not is_admin(callback.from_user.id):
        return
    stats = db_get_masters_stats()
    text = menu.format_masters_stats(stats)
    await menu.safe_edit_message(callback, text, reply_markup=menu.kb_back("admin"))

@dp.callback_query(lambda c: c.data == "back:admin")
async def cb_back_admin(callback: CallbackQuery):
    await callback.answer()
    if not is_admin(callback.from_user.id):
        return
    await menu.safe_edit_message(callback, menu.text_admin_panel(), reply_markup=menu.kb_admin_panel())

def now_human() -> str:
    return datetime.now(timezone.utc).strftime("%d.%m.%Y, %H:%M")

async def safe_reply(obj: Union[Message, CallbackQuery], text: str, **kwargs):
    target_msg = obj.message if isinstance(obj, CallbackQuery) else obj
    if not target_msg:
        return None
    try:
        return await target_msg.reply(text, **kwargs)
    except Exception:
        logger.exception("Ошибка при ответе")
        return None

def _download_telegram_file(file_id: Optional[str]) -> Optional[bytes]:
    if not file_id:
        return None
    try:
        url_info = f"https://api.telegram.org/bot{config.BOT_TOKEN}/getFile?file_id={file_id}"
        rinfo = requests.get(url_info, timeout=20).json()
        path = rinfo.get("result",{}).get("file_path")
        if not path:
            return None
        file_url = f"https://api.telegram.org/file/bot{config.BOT_TOKEN}/{path}"
        rr = requests.get(file_url, timeout=30)
        return rr.content if rr.status_code == 200 else None
    except Exception:
        return None

def build_caption(order: dict, kind: str) -> str:
    number = menu._escape(order.get("number") or str(order.get('id')))
    master = menu._escape(order.get("master_name") or "—")
    comment = menu._escape(order.get("comment") or "")
    closed_at = order.get("closed_at")
    
    if kind == "photo_tech":
        prepayment = order.get("prepayment")
        expected_close = order.get("expected_close_date")
        expected_text = f"\n\n📅 План. дата закрытия: {menu._escape(expected_close)}" if expected_close else ""
        closed_text = f"\n\n📌 Дата закрытия: {menu._escape(closed_at)}" if closed_at else ""
        return (f"📝 Заказ: #{number}\n"
                f"👨‍💼 Мастер: {master}\n"
                f"💰 Предоплата: {menu._fmt_money(prepayment)}{expected_text}\n"
                f"💬 Комментарий: {comment}{closed_text}")
    else:
        total_val = order.get("total") or 0
        paid_val = order.get("paid") or 0
        expense = order.get("expense") or 0
        profit = total_val - expense
        debt = total_val - paid_val
        closed_text = f"\n\n📌 Дата закрытия: {menu._escape(closed_at)}" if closed_at else ""
        return (f"📝 Заказ: #{number}\n"
                f"👨‍💼 Мастер: {master}\n"
                f"💰 Общая сумма: {menu._fmt_money(total_val)}\n"
                f"💸 Расход: {menu._fmt_money(expense)}\n"
                f"✅ Прибыль: {menu._fmt_money(profit)}\n"
                f"⚠️ Долг: {menu._fmt_money(debt)}\n"
                f"💬 Комментарий: {comment}{closed_text}")

async def save_photos_to_group_and_db(bot: Bot, order_id: int, photo_file_ids: List[str], kind: str) -> bool:
    try:
        if kind == "photo_tech":
            group_id = config.PHOTOS_MODS_GROUP_ID
        else:
            group_id = config.PHOTOS_BSO_GROUP_ID
        
        if not group_id:
            logger.error("Группа для фото не настроена (kind=%s)", kind)
            return False

        order = db_get_order_by_id(order_id) or {}
        caption = build_caption(order, kind)
        msg_ids, file_uniques, file_sizes = [], [], []

        for photo_file_id in photo_file_ids:
            msg = await bot.send_photo(chat_id=group_id, photo=photo_file_id, caption=caption, parse_mode=None)
            file_unique, file_size = None, None
            if msg.photo:
                info = msg.photo[-1]
                file_unique = info.file_unique_id
                file_size = info.file_size
            msg_ids.append(msg.message_id)
            file_uniques.append(file_unique)
            file_sizes.append(file_size)

        update_data = {
            f"{kind}_file_ids": json.dumps(photo_file_ids),
            f"{kind}_chat_id": group_id,
            f"{kind}_msg_ids": json.dumps(msg_ids),
            f"{kind}_file_unique_ids": json.dumps(file_uniques),
            f"{kind}_file_sizes": json.dumps(file_sizes),
            f"{kind}_ts": int(time.time())
        }
        db_update_order(order_id, **update_data)
        return True
    except Exception:
        logger.exception("Ошибка при сохранении фото")
        return False

async def update_group_caption(bot: Bot, order_id: int, kind: str):
    order = db_get_order_by_id(order_id)
    if not order: return
    chat_id = order.get(f"{kind}_chat_id")
    msg_ids_str = order.get(f"{kind}_msg_ids")
    if chat_id and msg_ids_str:
        msg_ids = json.loads(msg_ids_str)
        caption = build_caption(order, kind)
        for msg_id in msg_ids:
            try:
                await bot.edit_message_caption(chat_id=chat_id, message_id=msg_id, caption=caption)
            except Exception:
                logger.exception("Не удалось обновить подпись для %s заказа %s", kind, order_id)

def upload_to_s3_stub(order_id: int, filename: str, data: bytes) -> Optional[str]:
    logger.info("S3 Stub: order=%s file=%s size=%d", order_id, filename, len(data))
    return None

async def _cleanup_loop(bot: Bot):
    while True:
        try:
            cutoff = int(time.time()) - config.PHOTO_RETENTION_DAYS * 24 * 3600
            with sqlite3.connect(DB_PATH) as conn:
                conn.row_factory = sqlite3.Row
                cur = conn.cursor()
                for kind in ["photo_tech", "bso", "receipt"]:
                    cur.execute(f"SELECT id, {kind}_chat_id, {kind}_msg_ids, {kind}_file_ids FROM orders WHERE {kind}_ts IS NOT NULL AND {kind}_ts<?", (cutoff,))
                    for r in cur.fetchall():
                        if not getattr(config, "DELETE_PHOTO_MESSAGES", True): continue
                        oid, chat, msg_ids_str, file_ids_str = r['id'], r[f'{kind}_chat_id'], r[f'{kind}_msg_ids'], r[f'{kind}_file_ids']
                        msg_ids = json.loads(msg_ids_str) if msg_ids_str else []
                        file_ids = json.loads(file_ids_str) if file_ids_str else []
                        try:
                            if config.ARCHIVE_BEFORE_DELETE:
                                for fid in file_ids:
                                    if b := _download_telegram_file(fid):
                                        upload_to_s3_stub(oid, f"{kind}_{oid}_{fid}.jpg", b)
                            for mid in msg_ids:
                                try:
                                    await bot.delete_message(chat_id=chat, message_id=mid)
                                except Exception:
                                    logger.warning("Не удалось удалить сообщение %s:%s", chat, mid)
                            db_update_order(oid, **{f"{kind}_file_ids": None, f"{kind}_chat_id": None, f"{kind}_msg_ids": None, f"{kind}_file_unique_ids": None, f"{kind}_file_sizes": None, f"{kind}_ts": None})
                        except Exception:
                            logger.exception("Ошибка при очистке фото для заказа %s", oid)
        except Exception:
            logger.exception("Ошибка в цикле очистки")
        await asyncio.sleep(config.CLEANUP_INTERVAL_SECONDS)

# Старые функции анонсов заменены на post_or_update_order_in_group
# async def _announce_closure_to_group(bot: Bot, order_id: int): ...
# async def _announce_modern_to_group(bot: Bot, order_id: int): ...

async def distribute_order(bot: Bot, master_chat_id: int, master_name: str, order_payload: dict) -> int:
    order_payload.pop('number', None)
    order = {k: order_payload.get(k, '') for k in ['city', 'datetime', 'address', 'apartment', 'client', 'phone', 'tech', 'type', 'description']}
    order.update({'master_id': master_chat_id, 'master_name': master_name, 'status': 'assigned'})
    
    oid = db_insert_order(order)
    order_number = f"З-{oid}"
    db_update_order(oid, number=order_number)
    order_db = db_get_order_by_id(oid)
    
    # Отправляем/обновляем пост в общую группу
    await post_or_update_order_in_group(bot, oid)
    
    try:
        msg = await bot.send_message(chat_id=master_chat_id, text=menu.compact_order(order_db), reply_markup=menu.compact_order_kb(oid))
        # Сохраняем ID сообщения для дальнейшей деактивации
        db_update_order(oid, master_message_id=msg.message_id)
    except Exception:
        logger.exception("Не удалось отправить заказ мастеру %s", master_chat_id)
    
    RESEND_TASKS[oid] = asyncio.create_task(schedule_resend_and_timeout(bot, oid, master_chat_id))
    
    # Старый анонс в группу заменен на post_or_update_order_in_group
    return oid

async def schedule_resend_and_timeout(bot: Bot, order_id: int, master_chat_id: int):
    start = datetime.now(timezone.utc)
    while True:
        await asyncio.sleep(config.RESEND_INTERVAL)
        order = db_get_order_by_id(order_id)
        if not order or (order.get('status') != 'assigned'):
            return

        if (datetime.now(timezone.utc) - start).total_seconds() > config.ORDER_TIMEOUT:
            logger.warning(f"Заказ #{order_id} не принят мастером {master_chat_id} (тайм-аут).")
            # Деактивируем сообщение у мастера перед снятием заказа
            await deactivate_master_order_message(bot, order.get('master_id'), order.get('master_message_id'), order.get('number'))
            db_update_order(order_id, status='unassigned', master_id=None, master_name='', master_message_id=None)
            
            # Обновляем пост в группе, чтобы показать, что заказ снова не назначен
            await post_or_update_order_in_group(bot, order_id)
            try:
                await bot.send_message(chat_id=master_chat_id, text=f"<i>Заказ</i> <b>#{menu._escape(order.get('number','—'))}</b> снят (не принят).")
            except Exception:
                pass
            return
        
        try:
            await bot.send_message(chat_id=master_chat_id, text=menu.compact_order(order), reply_markup=menu.compact_order_kb(order_id))
        except TelegramBadRequest as e:
            if "chat not found" in e.message.lower() or "bot was blocked by the user" in e.message.lower():
                logger.error(f"Чат с мастером {master_chat_id} не найден или бот заблокирован. Заказ #{order_id} возвращен в нераспределенные.")
                # Деактивировать сообщение не получится, так как чат недоступен, просто снимаем заказ
                db_update_order(order_id, status='unassigned', master_id=None, master_name='', master_message_id=None)
                # Обновляем пост в группе
                await post_or_update_order_in_group(bot, order_id)
                return
        except Exception:
            logger.exception("Ошибка при повторной отправке заказа.")

@dp.message(Command('start'))
async def cmd_start(message: Message):
    is_dispatcher = message.from_user.id == config.DISPATCHER_ID
    await message.answer(menu.get_welcome_text(), reply_markup=menu.reply_kb_main(is_dispatcher))

@dp.message(Command('list_orders'))
async def cmd_list_orders(message: Message):
    if not is_admin(message.from_user.id): return
    try: n = int(message.text.split()[1])
    except: n = 10
    rows = db_get_last_orders(n)
    if not rows:
        await message.reply(menu.text_no_orders())
        return
    lines = [menu.format_order_line(r) for r in rows]
    await message.reply(menu.text_last_orders(lines))

@dp.message(Command('add_master'))
async def cmd_add_master(message: Message):
    if not is_admin(message.from_user.id): return
    try: mid = int(message.text.split()[1])
    except: await safe_reply(message, menu.text_usage_add_master()); return
    masters = load_masters()
    if mid in masters: await message.reply(menu.text_master_already_exists()); return
    masters.append(mid)
    save_masters(masters)
    await message.reply(menu.text_master_added(mid))

@dp.message(Command('remove_master'))
async def cmd_remove_master(message: Message):
    if not is_admin(message.from_user.id): return
    try: mid = int(message.text.split()[1])
    except: await safe_reply(message, menu.text_usage_remove_master()); return
    masters = load_masters()
    if mid not in masters: await message.reply(menu.text_master_not_found()); return
    save_masters([m for m in masters if m != mid])
    await message.reply(menu.text_master_removed(mid))

async def show_active_for_user(message: Message):
    rows = db_get_active_orders_for_user(message.from_user.id)
    is_dispatcher = message.from_user.id == config.DISPATCHER_ID
    if not rows:
        await message.reply(menu.text_no_active_orders(), reply_markup=menu.reply_kb_main(is_dispatcher))
        return
    list_lines = [f"#{menu._escape(dict(r).get('number'))} — {menu.STATUS_BADGES.get(dict(r).get('status',''),'—')}" for r in rows]
    await message.reply(menu.text_active_orders(list_lines), reply_markup=menu.reply_kb_main(is_dispatcher))

async def show_mods_for_user(message: Message):
    rows = db_get_mods_for_user(message.from_user.id)
    is_dispatcher = message.from_user.id == config.DISPATCHER_ID
    if not rows:
        await message.reply(menu.text_no_mods(), reply_markup=menu.reply_kb_main(is_dispatcher))
        return
    list_lines = [f"#{menu._escape(dict(r).get('number'))} — {menu.STATUS_BADGES.get('modern')}" for r in rows]
    await message.reply(menu.text_mods(list_lines), reply_markup=menu.reply_kb_main(is_dispatcher))

async def show_debts_for_user(message: Message):
    rows = db_get_debts_for_user(message.from_user.id)
    is_dispatcher = message.from_user.id == config.DISPATCHER_ID
    if not rows:
        await message.reply(menu.text_no_debts(), reply_markup=menu.reply_kb_main(is_dispatcher))
        return
    lines = []
    for r in rows:
        order = dict(r)
        debt = (order.get("total") or 0) - (order.get("paid") or 0)
        lines.append(f"#{menu._escape(order.get('number'))} — долг: {menu._fmt_money(debt)}")
    await message.reply(menu.text_debts(lines), reply_markup=menu.reply_kb_main(is_dispatcher))

async def show_stats_for_user(message: Message):
    row, success, partial, refused, modern, month, avg_success = db_get_stats_for_user(message.from_user.id)
    stats_text = menu.format_stats(row, success, partial, refused, modern, month, avg_success)
    is_dispatcher = message.from_user.id == config.DISPATCHER_ID
    await message.reply(stats_text, reply_markup=menu.reply_kb_main(is_dispatcher))

@dp.callback_query()
async def cb_router(callback: CallbackQuery):
    await callback.answer()
    data = callback.data or ""
    user_id = callback.from_user.id
    parts = data.split(":")
    is_admin_user = is_admin(user_id)
    is_dispatcher = user_id == config.DISPATCHER_ID

    if data in ("menu:main", "back:main"):
        await menu.safe_edit_message(callback, menu.get_welcome_text(), reply_markup=menu.kb_master_menu(is_dispatcher))
    elif data in ("menu:active", "back:active"):
        await menu.show_active(callback, user_id, is_admin_user)
    elif data == "menu:mods":
        await menu.show_mods(callback, user_id, is_admin_user)
    elif data == "menu:debts":
        await menu.show_debts(callback, user_id, is_admin_user)
    elif data == "menu:stats":
        await menu.show_stats(callback, user_id, is_admin_user)
    elif data == "menu:masters" and (is_dispatcher or is_admin_user):
        await menu.safe_edit_message(callback, menu.text_master_management(), reply_markup=menu.kb_master_management())
    elif data == "admin:masters":
        await menu.safe_edit_message(callback, menu.text_master_management(), reply_markup=menu.kb_master_management())
    elif data in ("menu:unassigned", "back:unassigned"):
        await menu.show_unassigned(callback, user_id, is_admin_user)
    elif data == "admin:all_active" and is_admin_user:
        await menu.show_all_active_orders(callback)
    elif data.startswith("mgr:") and is_admin_user:
        cmd = parts[1] if len(parts) > 1 else ""
        if cmd == "list": await menu.show_masters(callback)
        elif cmd == "add_master": await menu.safe_edit_message(callback, menu.text_add_master_prompt(), reply_markup=menu.kb_back("admin"))
    elif data.startswith("assign:") and is_admin_user:
        try: oid = int(parts[1]); await menu.show_masters_assign(callback, oid, user_id)
        except: return
    # Новые обработчики для переназначения заказов
    elif data.startswith("admin:reassign:"):
        if not is_admin_user: return
        try: oid = int(parts[2]); await menu.safe_edit_message(callback, "Выберите действие для переназначения:", reply_markup=menu.kb_reassign_options(oid))
        except (ValueError, IndexError): return
    elif data.startswith("reassign:to_unassigned:"):
        if not is_admin_user: return
        try:
            oid = int(parts[2])
            order = db_get_order_by_id(oid)
            if not order: return
            old_master_id = order.get('master_id')
            old_master_name = menu._escape(order.get('master_name', 'Неизвестно'))
            
            # Сначала деактивируем сообщение у старого мастера
            await deactivate_master_order_message(bot, order.get('master_id'), order.get('master_message_id'), order.get('number'))
            
            # Затем обновляем БД
            db_update_order(oid, status='unassigned', master_id=None, master_name=None, group_message_id=None, master_message_id=None)
            await post_or_update_order_in_group(bot, oid)
            
            # Это уведомление можно оставить как дополнительное
            if old_master_id:
                try: await bot.send_message(old_master_id, f"Заказ #{menu._escape(order.get('number'))} был снят с вас администратором.")
                except Exception: pass
            await menu.safe_edit_message(callback, f"✅ Заказ #{menu._escape(order.get('number'))} снят с мастера {old_master_name} и перемещен в нераспределенные.", reply_markup=menu.kb_back("admin"))
        except (ValueError, IndexError): return
    elif data.startswith("reassign:select_master:"):
        if not is_admin_user: return
        try: oid = int(parts[2]); await menu.show_masters_assign(callback, oid, user_id, callback_prefix="reassign_do_select")
        except (ValueError, IndexError): return
    elif data.startswith("reassign_do_select:"):
        if not is_admin_user: return
        try:
            mid, oid = int(parts[1]), int(parts[2])
            order = db_get_order_by_id(oid)
            if not order: return await menu.safe_edit_message(callback, menu.text_order_not_found_or_assigned(), reply_markup=menu.kb_back("admin"))
            
            old_master_id = order.get('master_id')
            old_master_message_id = order.get('master_message_id')
            order_number = order.get('number', str(oid))
            old_master_name = menu._escape(order.get('master_name', 'Неизвестно'))
            new_master_name = await menu.get_master_name(mid, bot)

            # Отправляем заказ новому мастеру
            order_payload_for_new_master = {**order, 'master_id': mid, 'master_name': new_master_name, 'status': 'assigned'}
            new_master_message_id = None
            try:
                msg = await bot.send_message(chat_id=mid, text=menu.compact_order(order_payload_for_new_master), reply_markup=menu.compact_order_kb(oid))
                new_master_message_id = msg.message_id
                RESEND_TASKS[oid] = asyncio.create_task(schedule_resend_and_timeout(bot, oid, mid))
            except Exception as e: 
                logger.exception(f"Не удалось отправить переназначенный заказ мастеру {mid}")
                await menu.safe_edit_message(callback, f"❌ Ошибка отправки заказа мастеру {new_master_name}. Переназначение отменено.", reply_markup=menu.kb_back("admin"))
                return

            # Обновляем заказ в БД с ID нового мастера и ID нового сообщения
            db_update_order(oid, master_id=mid, master_name=new_master_name, status='assigned', master_message_id=new_master_message_id)
            
            # Деактивируем сообщение у старого мастера
            if old_master_id and old_master_id != mid:
                await deactivate_master_order_message(bot, old_master_id, old_master_message_id, order_number)
            
            await post_or_update_order_in_group(bot, oid)
            await menu.safe_edit_message(callback, f"✅ Заказ #{menu._escape(order_number)} переназначен с {old_master_name} на {new_master_name}.", reply_markup=menu.kb_back("admin"))
        except (ValueError, IndexError): return
    elif data.startswith("select_master:") and is_admin_user:
        try: mid, oid = int(parts[1]), int(parts[2])
        except: return
        order = db_get_order_by_id(oid)
        if not order or order['status'] != 'unassigned':
            await menu.safe_edit_message(callback, menu.text_order_not_found_or_assigned(), reply_markup=menu.kb_back("unassigned"))
            return
        mname = await menu.get_master_name(mid, bot)
        
        # Обновляем статус в БД, но пока без message_id
        db_update_order(oid, master_id=mid, master_name=mname, status='assigned')
        order_db = db_get_order_by_id(oid)
        await post_or_update_order_in_group(bot, oid)
        
        try: 
            msg = await bot.send_message(chat_id=mid, text=menu.compact_order(order_db), reply_markup=menu.compact_order_kb(oid))
            # Теперь обновляем с message_id
            db_update_order(oid, master_message_id=msg.message_id)
        except Exception: 
            logger.exception("Не удалось отправить заказ мастеру %s", mid)
            
        RESEND_TASKS[oid] = asyncio.create_task(schedule_resend_and_timeout(bot, oid, mid))
        
        confirmation_text = menu.text_order_assigned(order_db['number'], mname)
        full_order_text = menu.format_order(order_db, show_apartment=True, mask_apartment=False, is_admin=True)
        final_text = f"{confirmation_text}\n\n{full_order_text}"
        await menu.safe_edit_message(callback, final_text, reply_markup=menu.kb_back("unassigned"))
    elif data.startswith("view:"):
        try: oid = int(parts[1])
        except: return
        order = db_get_order_by_id(oid)
        if not order or (order.get('master_id') != user_id and not is_admin_user):
            await menu.safe_edit_message(callback, "Заказ не найден.", reply_markup=menu.kb_back("active"))
            return
        await menu.safe_edit_message(callback, menu.format_order(order, show_apartment=True, mask_apartment=False, is_admin=is_admin_user), reply_markup=menu.kb_order_actions(oid, order.get('status'), is_admin_user))
    elif data.startswith("order:"):
        action = parts[1]
        try: oid = int(parts[2])
        except: return
        
        if action == "accept":
            db_update_order(oid, status='accepted')
            task = RESEND_TASKS.pop(oid, None)
            if task: task.cancel()
            order_db = db_get_order_by_id(oid)
            # Отправка уведомления о принятии
            group_id = getattr(config, "ORDER_ACTIVITY_GROUP_ID", None)
            if group_id and order_db:
                mname = menu._escape(order_db.get('master_name', '?'))
                onum = menu._escape(order_db.get('number', '?'))
                try: await bot.send_message(group_id, f"✅ Заказ <b>#{onum}</b> принят мастером <b>{mname}</b>.")
                except Exception as e: logger.error(f"Ошибка отправки уведомления о принятии: {e}")
            await post_or_update_order_in_group(bot, oid)
            await menu.safe_edit_message(callback, menu.format_order(order_db, show_apartment=False, mask_apartment=True, is_admin=is_admin_user), reply_markup=menu.kb_enroute(oid))
        elif action == "enroute":
            db_update_order(oid, status='enroute')
            await post_or_update_order_in_group(bot, oid)
            await menu.safe_edit_message(callback, menu.format_order(db_get_order_by_id(oid), show_apartment=False, mask_apartment=True, is_admin=is_admin_user), reply_markup=menu.kb_inwork(oid))
        elif action == "inwork":
            db_update_order(oid, status='in_work')
            await post_or_update_order_in_group(bot, oid)
            await menu.safe_edit_message(callback, menu.format_order(db_get_order_by_id(oid), show_apartment=True, mask_apartment=False, is_admin=is_admin_user), reply_markup=menu.kb_work_actions(oid))
        elif action == "done":
            FLOW_STATE[user_id] = {'mode':'closing','order_id':oid,'step':'ask_total_manual','buffer':{}}; save_flow_state()
            await menu.safe_edit_message(callback, menu.text_ask_total())
        elif action == "refuse":
            FLOW_STATE[user_id] = {'mode':'refuse','order_id':oid,'step':'ask_reason','buffer':{}}; save_flow_state()
            await menu.safe_edit_message(callback, menu.text_ask_refuse_reason(), reply_markup=menu.kb_back("active"))
        elif action == "modern":
            FLOW_STATE[user_id] = {'mode':'modern','order_id':oid,'step':'ask_prepay_manual','buffer':{}}; save_flow_state()
            await menu.safe_edit_message(callback, menu.text_ask_prepay(), reply_markup=menu.kb_back("active"))
    elif data.startswith("skip:"):
        what = parts[1]
        st = FLOW_STATE.get(user_id)
        if not st: return

        if st.get('step') == 'ask_receipt' and what == 'receipt':
            st.setdefault('buffer', {})['receipt_file_ids'] = []
            st['step'] = 'ask_bso'; save_flow_state()
            await menu.safe_edit_message(callback, menu.text_skipped_receipt(), reply_markup=menu.kb_bso_prompt())
        elif st.get('step') == 'ask_bso' and what == 'bso':
            st.setdefault('buffer', {})['bso_file_ids'] = []
            st['step'] = 'ask_comment'; save_flow_state()
            await menu.safe_edit_message(callback, menu.text_skipped_bso(), reply_markup=menu.kb_comment_prompt())
        elif st.get('step') == 'ask_photo_tech' and what == 'photo_tech':
            st.setdefault('buffer', {})['photo_tech_file_ids'] = []
            st['step'] = 'ask_comment'; save_flow_state()
            await menu.safe_edit_message(callback, menu.text_skipped_photo_tech(), reply_markup=menu.kb_comment_prompt())
        elif st.get('step') == 'ask_comment' and what == 'comment':
            oid = st['order_id']
            if st['mode'] == 'closing':
                buffer = st['buffer']
                total, paid, expense = buffer.get('total', 0), buffer.get('paid', 0), buffer.get('expense', 0)
                status = 'closed_success' if total - paid <= 0 else 'closed_partial'
                db_update_order(oid, total=total, paid=paid, expense=expense, status=status, comment="", closed_at=now_human())
                if buffer.get('receipt_file_ids'): await update_group_caption(bot, oid, "receipt")
                if buffer.get('bso_file_ids'): await update_group_caption(bot, oid, "bso")
                await post_or_update_order_in_group(bot, oid)
                await menu.safe_edit_message(callback, menu.text_comment_skipped_closed(oid, status), reply_markup=menu.kb_back("active"))
            elif st['mode'] == 'modern':
                buffer = st['buffer']
                db_update_order(oid, prepayment=buffer.get('prepayment'), expected_sum=buffer.get('expected_sum'), expected_close_date=buffer.get('expected_close_date'), comment="", status='modern')
                if buffer.get('photo_tech_file_ids'): await update_group_caption(bot, oid, "photo_tech")
                await post_or_update_order_in_group(bot, oid)
                await menu.safe_edit_message(callback, menu.text_comment_skipped_modern(oid), reply_markup=menu.kb_back("active"))
            FLOW_STATE.pop(user_id, None); save_flow_state()
    elif data in ("back:create", "admin:create_order", "admin:edit_order"):
        FLOW_STATE.pop(user_id, None); save_flow_state()
        if data == "admin:create_order":
            FLOW_STATE[user_id] = {'mode':'create_interactive','step':'ask_city','buffer':{}}; save_flow_state()
            await callback.message.reply(menu.text_ask_city(), reply_markup=menu.reply_kb_skip())
        elif data == "admin:edit_order":
            FLOW_STATE[user_id] = {'mode':'edit_ask_id'}; save_flow_state()
            await callback.message.reply("Отправьте ID или номер заказа (#З-123) для редактирования.")
        else:
            await menu.safe_edit_message(callback, "Создание отменено.", reply_markup=menu.kb_back("main"))
    elif data.startswith("edit_field:") and is_admin_user:
        try: oid, field = int(parts[1]), parts[2]
        except: return
        FLOW_STATE[user_id] = {'mode': 'edit_prompt', 'order_id': oid, 'field': field}; save_flow_state()
        await menu.safe_edit_message(callback, menu.text_prompt_edit_field(field), reply_markup=menu.kb_edit_cancel(oid))
    elif data.startswith("edit_cancel:") and is_admin_user:
        try: oid = int(parts[1])
        except: FLOW_STATE.pop(user_id, None); save_flow_state(); await menu.safe_edit_message(callback, "Редактирование отменено.", reply_markup=menu.kb_back("admin")); return
        order = db_get_order_by_id(oid)
        if not order: FLOW_STATE.pop(user_id, None); save_flow_state(); await menu.safe_edit_message(callback, "Заказ не найден.", reply_markup=menu.kb_back("admin")); return
        FLOW_STATE[user_id] = {'mode': 'edit_menu', 'order_id': oid}; save_flow_state()
        await menu.safe_edit_message(callback, menu.text_edit_header(order), reply_markup=menu.kb_edit_order(oid))
    elif data.startswith("edit_done:") and is_admin_user:
        FLOW_STATE.pop(user_id, None); save_flow_state()
        await menu.safe_edit_message(callback, "Редактирование завершено.", reply_markup=menu.kb_back("admin"))

@dp.message()
async def messages_router(message: Message):
    user_id = message.from_user.id
    text = (message.text or "").strip()
    is_dispatcher = user_id == config.DISPATCHER_ID
    
    if text == "🆕 Создать заказ" and is_dispatcher:
        FLOW_STATE[user_id] = {'mode':'create_interactive','step':'ask_city','buffer':{}}; save_flow_state()
        await message.reply(menu.text_ask_city(), reply_markup=menu.reply_kb_skip())
        return
    elif text == "Меню":
        await message.answer(menu.get_welcome_text(), reply_markup=menu.kb_master_menu(is_dispatcher))
        return
    elif text in ("📋 Активные", "Мои активные заказы"):
        await show_active_for_user(message)
        return
    elif text in ("🔁 Модернизации", "Мои доработки"):
        await show_mods_for_user(message)
        return
    elif text in ("💸 Долги", "Мои долги"):
        await show_debts_for_user(message)
        return
    elif text in ("📊 Статистика", "Моя статистика"):
        await show_stats_for_user(message)
        return
    elif text == "Нераспределенные заказы" and is_dispatcher:
        await menu.show_unassigned_from_reply(message)
        return

    st = FLOW_STATE.get(user_id)
    if not st: return

    if st.get("mode") == "edit_ask_id":
        order_identifier = text.lower().replace('#', '').replace('з-', '')
        try: oid_num = int(order_identifier)
        except: await message.reply(menu.text_invalid_id()); return
        
        with sqlite3.connect(DB_PATH) as conn:
            cur = conn.cursor()
            cur.execute("SELECT id FROM orders WHERE id=? OR number=?", (oid_num, text))
            res = cur.fetchone()
        
        if not res: await message.reply("Заказ не найден."); return
        actual_oid = res[0]
        order = db_get_order_by_id(actual_oid)
        FLOW_STATE[user_id] = {"mode": "edit_menu", "order_id": actual_oid}; save_flow_state()
        await message.reply(menu.text_edit_header(order), reply_markup=menu.kb_edit_order(actual_oid))
    
    elif st.get("mode") == "edit_prompt":
        oid, field = st.get("order_id"), st.get("field")
        if not oid or not field:
            FLOW_STATE.pop(user_id, None); save_flow_state()
            await message.reply("Ошибка состояния. Редактирование прервано.", reply_markup=menu.reply_kb_main(is_dispatcher))
            return
        
        db_update_order(oid, **{field: text})
        await post_or_update_order_in_group(bot, oid) # Обновляем пост в группе после редактирования
        order = db_get_order_by_id(oid)
        FLOW_STATE[user_id] = {"mode": "edit_menu", "order_id": oid}; save_flow_state()
        edit_text = menu.text_edit_header(order)
        await message.reply(f"✅ Поле '{menu.EDITABLE_FIELDS_MAP.get(field, field)}' обновлено.\n\n{edit_text}", reply_markup=menu.kb_edit_order(oid))

    elif st['mode'] == 'create_interactive':
        steps = {
            'ask_city': ('city', 'ask_datetime', menu.text_ask_datetime, menu.reply_kb_skip),
            'ask_datetime': ('datetime', 'ask_address', menu.text_ask_address, menu.reply_kb_skip),
            'ask_address': ('address', 'ask_apartment', menu.text_ask_apartment, menu.reply_kb_skip),
            'ask_apartment': ('apartment', 'ask_client', menu.text_ask_client, menu.reply_kb_skip),
            'ask_client': ('client', 'ask_phone', menu.text_ask_phone, menu.reply_kb_skip),
            'ask_phone': ('phone', 'ask_tech', menu.text_ask_tech, menu.reply_kb_skip),
            'ask_tech': ('tech', 'ask_type', menu.text_ask_type, menu.kb_order_types),
            'ask_type': ('type', 'ask_description', menu.text_ask_description, menu.reply_kb_skip)
        }
        current_step = st.get('step')
        if current_step in steps:
            field, next_step, next_text_func, next_kb_func = steps[current_step]
            value = text if text.lower() != 'пропустить' else ""
            if field == 'datetime' and not value: value = now_human()
            st.setdefault('buffer', {})[field] = value
            st['step'] = next_step
            save_flow_state()
            await message.reply(next_text_func(), reply_markup=next_kb_func())
        elif current_step == 'ask_description':
            st.setdefault('buffer', {})['description'] = text if text.lower() != 'пропустить' else ""
            order_payload = st['buffer']
            order_payload['status'] = 'unassigned'
            oid = db_insert_order(order_payload)
            new_number = f"З-{oid}"
            db_update_order(oid, number=new_number)
            await post_or_update_order_in_group(bot, oid) # Отправляем пост в группу
            order_db = db_get_order_by_id(oid)
            await message.reply(menu.format_new_order(order_db), reply_markup=menu.kb_assign_order(oid))
            FLOW_STATE.pop(user_id, None); save_flow_state()

    elif st['mode'] in ('closing', 'modern'):
        photos = message.photo if message.photo else []
        photo_ids = [p.file_id for p in photos] if photos else []
        oid = st['order_id']
        buffer = st.setdefault('buffer', {})

        if st['step'] in ('ask_total_manual', 'ask_paid_manual', 'ask_expense_manual', 'ask_prepay_manual', 'ask_expected_manual'):
            try: value = float(text.replace(',', '.'))
            except: await message.reply(menu.text_invalid_number()); return
            
            step_map = {
                'ask_total_manual': ('total', 'ask_paid_manual', menu.text_ask_paid_actual),
                'ask_paid_manual': ('paid', 'ask_expense_manual', menu.text_ask_expense),
                'ask_prepay_manual': ('prepayment', 'ask_expected_manual', menu.text_ask_expected_sum),
                'ask_expected_manual': ('expected_sum', 'ask_date', menu.text_ask_expected_date)
            }
            if st['step'] == 'ask_expense_manual':
                buffer['expense'] = value
                st['step'] = 'ask_receipt' if value > 0 else 'ask_bso'
                kb = menu.kb_receipt_prompt() if value > 0 else menu.kb_bso_prompt()
                await message.reply(menu.text_ask_receipt() if value > 0 else menu.text_ask_bso(), reply_markup=kb)
            else:
                field, next_step, next_text_func = step_map[st['step']]
                buffer[field] = value
                st['step'] = next_step
                await message.reply(next_text_func())
            save_flow_state()

        elif st['step'] == 'ask_date' and st['mode'] == 'modern':
            try: datetime.strptime(text, "%d.%m.%Y")
            except: await message.reply(menu.text_invalid_date()); return
            buffer['expected_close_date'] = text
            st['step'] = 'ask_photo_tech'; save_flow_state()
            await message.reply(menu.text_ask_photo_tech(), reply_markup=menu.kb_photo_tech_prompt())

        elif st['step'] in ('ask_receipt', 'ask_bso', 'ask_photo_tech'):
            kind_map = {'ask_receipt': 'receipt', 'ask_bso': 'bso', 'ask_photo_tech': 'photo_tech'}
            kind = kind_map[st['step']]
            
            if not photo_ids: await message.reply(f"Прикрепите фото для {kind} или пропустите."); return
            
            ok = await save_photos_to_group_and_db(bot, oid, photo_ids, kind)
            if ok:
                next_step_map = {'receipt': 'ask_bso', 'bso': 'ask_comment', 'photo_tech': 'ask_comment'}
                next_kb_map = {'receipt': menu.kb_bso_prompt, 'bso': menu.kb_comment_prompt, 'photo_tech': menu.kb_comment_prompt}
                next_text_map = {'receipt': menu.text_receipt_accepted, 'bso': menu.text_bso_accepted, 'photo_tech': menu.text_photo_tech_accepted}
                
                st['step'] = next_step_map[kind]; save_flow_state()
                await message.reply(next_text_map[kind](), reply_markup=next_kb_map[kind]())
            else:
                await message.reply(menu.text_save_photo_failed())
        
        elif st['step'] == 'ask_comment':
            comment = text or ""
            if st['mode'] == 'closing':
                total, paid, expense = buffer.get('total', 0), buffer.get('paid', 0), buffer.get('expense', 0)
                status = 'closed_success' if total - paid <= 0 else 'closed_partial'
                db_update_order(oid, total=total, paid=paid, expense=expense, status=status, comment=comment, closed_at=now_human())
                if buffer.get('receipt_file_ids'): await update_group_caption(bot, oid, "receipt")
                if buffer.get('bso_file_ids'): await update_group_caption(bot, oid, "bso")
                await post_or_update_order_in_group(bot, oid)
                await message.reply(menu.text_comment_accepted_closed(oid, status), reply_markup=menu.reply_kb_main(is_dispatcher))
            elif st['mode'] == 'modern':
                db_update_order(oid, prepayment=buffer.get('prepayment'), expected_sum=buffer.get('expected_sum'), expected_close_date=buffer.get('expected_close_date'), comment=comment, status='modern')
                if buffer.get('photo_tech_file_ids'): await update_group_caption(bot, oid, "photo_tech")
                await post_or_update_order_in_group(bot, oid)
                await message.reply(menu.text_comment_accepted_modern(oid), reply_markup=menu.reply_kb_main(is_dispatcher))
            FLOW_STATE.pop(user_id, None); save_flow_state()

    elif st['mode'] == 'refuse' and st['step'] == 'ask_reason':
        reason = text or "-"
        db_update_order(st['order_id'], status='refused', comment=reason, closed_at=now_human())
        await post_or_update_order_in_group(bot, st['order_id'])
        await message.reply(menu.text_order_refused(st['order_id'], reason), reply_markup=menu.reply_kb_main(is_dispatcher))
        FLOW_STATE.pop(user_id, None); save_flow_state()

# Новая функция для добавления колонок в БД, если их нет
def _add_missing_columns():
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("PRAGMA table_info(orders)")
        columns = [info[1] for info in cur.fetchall()]
        
        if 'group_message_id' not in columns:
            cur.execute("ALTER TABLE orders ADD COLUMN group_message_id INTEGER")
            logger.info("Добавлена колонка 'group_message_id' в таблицу orders.")
        
        # Добавляем новую колонку для ID сообщения у мастера
        if 'master_message_id' not in columns:
            cur.execute("ALTER TABLE orders ADD COLUMN master_message_id INTEGER")
            logger.info("Добавлена колонка 'master_message_id' в таблицу orders.")

        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"Ошибка при проверке/добавлении колонок в БД: {e}")


async def main():
    _add_missing_columns() # Проверяем и добавляем колонки перед инициализацией
    init_db()
    load_flow_state()
    logger.info('Запуск бота')
    asyncio.create_task(_cleanup_loop(bot))
    await dp.start_polling(bot)

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info('Остановка')