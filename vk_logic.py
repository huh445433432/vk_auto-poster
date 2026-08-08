import os
import hashlib
import re
from datetime import datetime
from typing import List, Tuple

import vk_api
from vk_api.exceptions import ApiError

# --- Переменные окружения ---
VK_GROUP_TOKEN = os.getenv("VK_GROUP_TOKEN")
MY_ADMIN_TOKEN = os.getenv("MY_ADMIN_TOKEN")

# Важно: ID группы должен быть числом (например, -123456789)
MY_GROUP_ID = int(os.getenv("MY_GROUP_ID"))
GROUP_ID_LIST_RAW = os.getenv("GROUP_ID_LIST", "123456789")
GROUP_ID_LIST = [int(x.strip()) for x in GROUP_ID_LIST_RAW.split(",")]

FILTER_SPAM = True
FILTER_NO_TEXT = True
REMOVE_EMOJI = True
REMOVE_CAPS = False
FIX_PUNCTUATION = False


# Хранилище дублей удалено. Скрипт будет обрабатывать все посты,
# прошедшие фильтры, независимо от того, публиковались ли они раньше.

def get_text_hash(text: str) -> str:
    if text is None:
        text = ""
    return hashlib.md5(text.strip().lower().encode('utf-8')).hexdigest()


# --- Фильтры ---
def remove_emoji(text: str) -> str:
    emoji_pattern = re.compile(
        "["
        "\U0001F600-\U0001F64F"
        "\U0001F300-\U0001F5FF"
        "\U0001F680-\U0001F6FF"
        "\U0001F1E0-\U0001F1FF"
        "\U00002702-\U000027B0"
        "\U000024C2-\U0001F251"
        "\U0001F900-\U0001F9FF"
        "\U0001FA00-\U0001FA6F"
        "\U0001FA70-\U0001FA9F"
        "\U0001FAC0-\U0001FAFF"
        "]+",
        flags=re.UNICODE,
    )
    return emoji_pattern.sub('', text)


def is_gibberish(text: str) -> bool:
    text = text.strip()
    if len(text) < 5:
        return False
    space_ratio = text.count(" ") / max(len(text), 1)
    if space_ratio < 0.05:
        repeats = any(ch * 4 in text for ch in set(text))
        if repeats:
            return True
    return False


def process_text(post: dict) -> str:
    text = post.get('text') or ""
    if REMOVE_EMOJI:
        text = remove_emoji(text)
    if REMOVE_CAPS and text.isupper():
        text = text.capitalize()
    if FIX_PUNCTUATION:
        text = " ".join(text.split())
    return text.strip()


def is_spam(text: str) -> bool:
    stop_words = [
        "бесплатно", "выигрыш", "кликни", "гарантированный доход",
        "зарабатывай дома", "без вложений", "мгновенный заработок",
        "победитель", "вам одобрено", "срочный доход", "быстрые деньги",
        "дополнительный доход", "игровые автоматы", "ставки"
    ]
    return any(word in text.lower() for word in stop_words)


def has_meaningful_text(post: dict) -> bool:
    text = (post.get('text') or "").strip()
    return len(text) > 20


def get_author_name(vk, user_id: int) -> str:
    try:
        user = vk.users.get(user_ids=user_id)[0]
        return f"{user['first_name']} {user['last_name']}"
    except Exception:
        return str(user_id)


# --- Получение предложенных постов ---
def get_suggested_posts(vk, group_id: int, count: int = 100) -> List[dict]:
    posts = []
    offset = 0
    owner_id = -group_id if group_id > 0 else group_id

    while True:
        try:
            batch = vk.wall.get(
                owner_id=owner_id,
                filter='suggests',
                count=min(count - offset, 100),
                offset=offset,
            )
            items = batch.get('items', [])
            if not items:
                break
            posts.extend(items)
            offset += len(items)
            if offset >= batch['count'] or offset >= count:
                break
        except ApiError as e:
            if e.code == 6:
                print("⚠️ Лимит запросов VK API, прекращаем получение списка.")
                break
            else:
                print(f"❌ Ошибка получения постов: {e}")
                break
    return posts


def publish_post(vk, group_id: int, post: dict, new_text: str) -> bool:
    try:
        owner_id = -group_id if group_id > 0 else group_id
        vk.wall.post(
            owner_id=owner_id,
            message=new_text,
            attachments=post.get('attachments', []),
        )
        return True
    except ApiError as e:
        print(f"  ❌ Ошибка публикации: {e}")
        return False

def delete_suggested_post(vk, group_id: int, post_id: int) -> bool:
    try:
        owner_id = -group_id if group_id > 0 else group_id
        vk.wall.delete(owner_id=owner_id, post_id=post_id)
        return True
    except ApiError as e:
        if e.code == 15:
            return True
        print(f"  ⚠️ Не удалось удалить пост {post_id}: {e}")
        return False
def run_check_and_post():
    """
    Основная логика. Работает синхронно.
    Дубли НЕ проверяются, чтобы скрипт работал без внешней базы данных.
    """
    token = VK_GROUP_TOKEN
    if not token:
        raise ValueError("VK_GROUP_TOKEN не задан в переменных окружения!")
    vk_session = vk_api.VkApi(token=token)
    vk = vk_session.get_api()
    # Токен админа для публикации отчёта
    vk_me_session = vk_api.VkApi(token=MY_ADMIN_TOKEN)
    vk_me = vk_me_session.get_api()
    published_report = []
    rejected_report = []
    print(f"🚀 Запуск проверки... Обрабатываем группы: {GROUP_ID_LIST}")
    for group_id in GROUP_ID_LIST:
        suggested = get_suggested_posts(vk, group_id)
        approved = []
        rejected = []
        for post in suggested:
            text = post.get('text', '')
            from_id = post.get('from_id')
            author_name = get_author_name(vk, from_id) if from_id else "Неизвестно"
            # Фильтры
            if FILTER_SPAM and is_spam(text):
                rejected.append((post, 'спам', author_name))
                continue
            if FILTER_NO_TEXT and not has_meaningful_text(post):
                reason = 'нет текста' if not text.strip() else 'текст слишком короткий'
                rejected.append((post, reason, author_name))
                continue
            if is_gibberish(text):
                rejected.append((post, 'бессмысленный текст', author_name))
                continue
            new_text = process_text(post)
            approved.append((post, new_text, author_name))
        published_count = 0
        failed_count = 0
        # Публикация
        for i, (post, new_text, author_name) in enumerate(approved, 1):
            post_id = post['id']
            # ПРОВЕРКА НА ДУБЛИ УБРАНА. Пост публикуется сразу, если прошёл фильтры.
            success = publish_post(vk, group_id, post, new_text)
            if success:
                # Пытаемся удалить из предложенных
                delete_suggested_post(vk, group_id, post_id)
                published_report.append({
                    "post_id": post_id,
                    "text_fragment": new_text[:50],
                    "group_name": str(group_id),
                    "author": author_name
                })
                published_count += 1
                print(f"✅ Опубликовано в группе {group_id}: {post_id}")
            else:
                failed_count += 1
                rejected_report.append({
                    "author": author_name,
                    "text_fragment": new_text[:50],
                    "group_name": str(group_id),
                    "reason": "Ошибка публикации"
                })
        print(f"\n📊 Группа {group_id}: опубликовано {published_count}, ошибок {failed_count}")
    # Формирование текстового отчёта
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_text = (
        f"📊 Отчёт по автопостингу ({now})\n\n"
        f"✅ Успешно опубликовано: {len(published_report)}\n"
        f"❌ Отклонено/ошибки: {len(rejected_report)}\n\n"
    )
    for p in published_report:
        report_text += f"✅ {p['group_name']}: {p['text_fragment'][:60]}...\n"
    if rejected_report:
        report_text += "\n--- Отклонено ---\n"
        for r in rejected_report:
            report_text += f"❌ {r['group_name']}: [{r.get('reason')}] — {r.get('text_fragment', '')[:60]}\n"
    print("\n" + report_text)
    # Публикация отчёта на стену твоей группы
    try:
        vk_me.wall.post(owner_id=MY_GROUP_ID, message=report_text)
        print("✅ Отчёт опубликован на стене группы")
    except Exception as e:
        print(f"⚠️ Не удалось опубликовать отчёт: {e}")
    return {
        "published": len(published_report),
        "rejected": len(rejected_report),
    }