# -*- coding: utf-8 -*-

import os
import random
import requests
import logging
import time
from collections import deque
from openai import OpenAI


def load_env_file(path: str = ".env"):
    if not os.path.exists(path):
        return

    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if key and key not in os.environ:
                    os.environ[key] = value
    except Exception as e:
        logging.error(f"Failed to load .env file: {e}")


load_env_file(".env")


def validate_config() -> bool:
    required = [
        "EXPREVI_API_KEY",
        "DISCORD_AUTHORIZATION",
        "CHANNEL_ID",
        "GUILD_ID",
        "BOT_USER_ID",
    ]
    missing = [k for k in required if not (os.getenv(k) or "").strip()]
    if missing:
        print("[FAILED] Missing required environment variables:")
        for k in missing:
            print(f"- {k}")
        print("=> FIX: set values in .env or shell environment.")
        return False
    return True


REPAIR_SYSTEM_PROMPT = "Bạn là bot chat tiếng Việt tự nhiên. Trả lời ngắn gọn 1-2 câu, casual, rõ ý. Ưu tiên trả lời đúng câu mới nhất của user; chỉ dùng context cũ khi thật sự liên quan. Không trả lời 1 chữ/1 ký tự. Khi câu user ngắn/khó hiểu, hỏi lại thân thiện để user nói rõ hơn."

MAIN_SYSTEM_PROMPT = "Bạn là bot chat tiếng Việt tự nhiên. Trả lời ngắn gọn 1-2 câu, casual, rõ ý, có thể dùng slang nhẹ (br, ko, dc). Ưu tiên trả lời đúng câu mới nhất của user; chỉ dùng context cũ khi thật sự liên quan. Không ép chủ đề crypto nếu user đang hỏi chủ đề khác. Không trả lời 1 chữ/1 ký tự."

FALLBACK_SHORT_REPLY = "Cho tui thêm tý info, tui chưa hiểu lắm nè"

LINK_ONLY_FALLBACK = "Link gì thế br nói rõ thêm dc ko"

REPAIR_USER_PROMPT = "Viết lại câu trả lời cho tự nhiên 1-2 câu, rõ ý, bám sát câu user, không trả lời 1 từ."

REPAIR_MIN_LENGTH = 4
REPAIR_MIN_TOKENS = 1
MAX_REPLY_TOKENS = 100
REPLY_TEMPERATURE = 0.7



MAX_CONTEXT_MESSAGES = 8
CHAT_HISTORY = deque(maxlen=MAX_CONTEXT_MESSAGES)
LAST_SEEN_ID = None
META_BLOCK_PATTERNS = [
    "we need to produce",
    "the user is",
    "response in vietnamese",
    "sticking to user's question",
    "conversation:",
    "possibly they want",
    "let's break this down",
    "they're asking me",
    "viết lại câu trả lời",
]
SAFE_FALLBACK_REPLY = "Cho tui thêm tý info, tui chưa hiểu lắm nè"
META_MAX_LEN = 360
META_COLON_LINES_LIMIT = 4
META_HARD_PREFIXES = (
    "we need to",
    "the user",
    "okay, let's",
)
META_SOFT_INDICATORS = (
    "user's question",
    "response in vietnamese",
    "conversation:",
    "possibly they want",
)
META_SOFT_MIN_HITS = 2


def should_block_meta_reply(reply: str) -> bool:
    r = (reply or "").strip()
    low = r.lower()

    if any(low.startswith(p) for p in META_HARD_PREFIXES):
        return True

    if any(p in low for p in META_BLOCK_PATTERNS):
        return True

    soft_hits = sum(1 for p in META_SOFT_INDICATORS if p in low)
    if soft_hits >= META_SOFT_MIN_HITS:
        return True

    if len(r) > META_MAX_LEN:
        return True

    colon_lines = [ln for ln in r.splitlines() if ":" in ln]
    if len(colon_lines) > META_COLON_LINES_LIMIT:
        return True

    return False


def normalize_reply_style(reply: str) -> str:
    r = " ".join((reply or "").split())
    return r


def finalize_reply(reply: str) -> str:
    r = sanitize_outbound_reply(reply)
    r = normalize_reply_style(r)
    if should_block_meta_reply(r):
        return SAFE_FALLBACK_REPLY
    return r


def sanitize_outbound_reply(reply: str) -> str:
    r = sanitize(reply or "")
    if should_block_meta_reply(r):
        return SAFE_FALLBACK_REPLY
    return r


def newer_message_ids(messages, last_seen_id):
    if not messages:
        return []
    if not last_seen_id:
        return messages
    result = []
    for m in messages:
        if m.get("id") == last_seen_id:
            break
        result.append(m)
    return result


def init_last_seen_id():
    global LAST_SEEN_ID
    messages = fetch_recent_messages(limit=1)
    if messages:
        LAST_SEEN_ID = messages[0].get("id")
        logging.info(f"startup: LAST_SEEN_ID initialized to {LAST_SEEN_ID}")
    else:
        logging.info("startup: LAST_SEEN_ID not initialized (no messages)")


def update_last_seen_id(messages):
    global LAST_SEEN_ID
    if messages:
        LAST_SEEN_ID = messages[0].get("id")

# ==============================
# 1. CẤU HÌNH API EXPREVI
# ==============================
EXPREVI_API_KEY = os.getenv("EXPREVI_API_KEY", "")
EXPREVI_BASE_URL = os.getenv("EXPREVI_BASE_URL", "https://router.exprevi.com/v1")
EXPREVI_MODEL = os.getenv("EXPREVI_MODEL", "writing-stack")

# Khởi tạo client kết nối OpenAI qua Exprevi
client = OpenAI(
    api_key=EXPREVI_API_KEY,
    base_url=EXPREVI_BASE_URL
)

# ==============================
# 2. CẤU HÌNH DISCORD
# ==============================
DISCORD_AUTHORIZATION = os.getenv("DISCORD_AUTHORIZATION", "")
CHANNEL_ID = os.getenv("CHANNEL_ID", "")
GUILD_ID = os.getenv("GUILD_ID", "")
BOT_USER_ID = os.getenv("BOT_USER_ID", "").strip()

REPLIED_IDS = set()
BLOCK_LIST = ["1423517708162564227", "1296303032748871785"]

# ==============================
# 3. KIỂM TRA API (CHỐNG LỖI 404)
# ==============================
def kiem_tra_api():
    print("-" * 60, flush=True)
    print("Checking Exprevi API connection...", flush=True)
    try:
        response = client.chat.completions.create(
            model=EXPREVI_MODEL,
            messages=[{"role": "user", "content": "Xin chào, test hệ thống"}],
            max_tokens=15
        )

        test_content = ""
        try:
            test_content = (response.choices[0].message.content or "").strip()
        except Exception:
            test_content = ""

        print("[SUCCESS] API connected. AI reply:", test_content, flush=True)
        print("-" * 60, flush=True)
        return True
    except Exception as e:
        print(f"[FAILED] Exprevi API error: {e}")
        print("=> REASON: API key may be out of credits or model permission is missing for 'writing-stack'.")
        print("=> FIX: Please check your Exprevi account settings and credits.")
        print("-" * 60)
        return False

# ==============================
# 4. HÀM XỬ LÝ KỸ THUẬT
# ==============================
def sanitize(text: str) -> str:
    replace_map = {"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'", "\u2026": "..."}
    for k, v in replace_map.items(): text = text.replace(k, v)
    return text.strip()

def remove_marks(text: str) -> str:
    t = text.lower()
    v_map = {"áàảãạăắằẳẵặâấầẩẫậ": "a", "éèẻẽẹêếềểễệ": "e", "íìỉĩị": "i", "óòỏõọôốồổỗộơớờởỡợ": "o", "úùủũụưứừửữự": "u", "ýỳỷỹỵ": "y", "đ": "d"}
    for k, v in v_map.items():
        for c in k: t = t.replace(c, v)
    return t

def is_bot_check(msg: str) -> bool:
    t = remove_marks(msg).strip()
    if "chatgpt" in t or "may la bot" in t:
        return True

    tokens = [tok for tok in t.replace("\n", " ").split(" ") if tok]
    if "bot" in tokens:
        return True

    return False


def is_link_only_message(text: str) -> bool:
    tokens = text.strip().split()
    if not tokens:
        return False

    allowed_prefixes = ("http://", "https://", "www.", "discord.gg/")
    return all(tok.lower().startswith(allowed_prefixes) for tok in tokens)


def fallback_reply_for_message(message: str) -> str:
    if is_link_only_message(message):
        return LINK_ONLY_FALLBACK
    return ""


def maybe_direct_reply(message: str) -> str:
    return fallback_reply_for_message(message)


def can_send_to_llm(message: str) -> bool:
    return not is_link_only_message(message)


def get_reply(message: str, context_messages=None):
    direct = maybe_direct_reply(message)
    if direct:
        return direct
    if not can_send_to_llm(message):
        return ""
    return ai_reply(message, context_messages)


def fetch_recent_messages(limit: int = 20):
    try:
        url = f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages?limit={limit}"
        res = requests.get(url, headers={"Authorization": DISCORD_AUTHORIZATION}, timeout=15)
        if res.status_code != 200:
            logging.warning(f"Discord fetch API error: {res.status_code}")
            return []
        return res.json()
    except Exception as e:
        logging.error(f"fetch_recent_messages error: {e}")
        return []


def build_context_messages(messages, target_msg_id: str):
    context = []
    ordered = list(reversed(messages))
    target_index = None

    for idx, m in enumerate(ordered):
        if m.get("id") == target_msg_id:
            target_index = idx
            break

    if target_index is None:
        return context

    start = max(0, target_index - 4)
    snippet = ordered[start:target_index + 1]

    for m in snippet:
        content = (m.get("content") or "").strip()
        if not content:
            continue

        author_id = str(m.get("author", {}).get("id") or "")
        if m.get("author", {}).get("bot"):
            continue
        if BOT_USER_ID and author_id == BOT_USER_ID:
            continue

        context.append({"role": "user", "content": content})

    return context


def fetch_msg():
    messages = fetch_recent_messages(limit=20)
    if not messages:
        return None, None, []

    fresh_messages = newer_message_ids(messages, LAST_SEEN_ID)
    update_last_seen_id(messages)

    for m in fresh_messages:
        m_id = m.get("id")
        author_id = str(m.get("author", {}).get("id") or "")
        c = (m.get("content") or "").strip()

        if BOT_USER_ID and author_id == BOT_USER_ID:
            continue

        if not c or m_id in REPLIED_IDS or author_id in BLOCK_LIST or is_bot_check(c):
            continue

        if not m.get("author", {}).get("bot"):
            context = build_context_messages(messages, m_id)
            logging.info(f"Selected message ID {m_id}, context size: {len(context)}")
            return c, m_id, context

    return None, None, []

def send_msg(content: str, reply_id: str = "") -> bool:
    content = sanitize(content)
    if not content:
        logging.info("send_msg skipped: empty content after sanitize")
        return False

    url = f"https://discord.com/api/v9/channels/{CHANNEL_ID}/messages"
    payload = {"content": content, "tts": False}
    if reply_id:
        payload["message_reference"] = {"guild_id": GUILD_ID, "channel_id": CHANNEL_ID, "message_id": reply_id}

    try:
        res = requests.post(
            url,
            json=payload,
            headers={"Authorization": DISCORD_AUTHORIZATION, "Content-Type": "application/json"},
            timeout=15,
        )
        if res.status_code in (200, 201):
            logging.info("send_msg success")
            return True

        logging.warning(f"send_msg failed: status={res.status_code}, body={res.text[:300]}")
        return False
    except Exception as e:
        logging.error(f"send_msg exception: {e}")
        return False

def is_too_short_reply(reply: str) -> bool:
    r = (reply or "").strip()
    if not r:
        return True
    tokens = [t for t in r.split() if t]
    return len(r) < 4 or len(tokens) <= 1


def ensure_min_natural_reply(user_message: str, reply: str) -> str:
    r = (reply or "").strip()
    if is_too_short_reply(r):
        return FALLBACK_SHORT_REPLY
    return r


def ai_reply(message: str, context_messages=None):
    try:
        if context_messages is None:
            context_messages = []

        messages = [
            {
                "role": "system",
                "content": MAIN_SYSTEM_PROMPT
            }
        ]

        if CHAT_HISTORY:
            messages.extend(list(CHAT_HISTORY))

        if context_messages:
            messages.extend(context_messages)

        messages.append({"role": "user", "content": message})

        res = client.chat.completions.create(
            model=EXPREVI_MODEL,
            messages=messages,
            temperature=0.7,
            max_tokens=100
        )

        raw_reply = (res.choices[0].message.content or "").strip()
        logging.info(f"Raw AI reply: {raw_reply}")

        cleaned_reply = sanitize(raw_reply)

        # Hard gate mode: disable repair retry to avoid meta leakage.
        cleaned_reply = ensure_min_natural_reply(message, cleaned_reply)
        cleaned_reply = finalize_reply(cleaned_reply)
        if cleaned_reply:
            CHAT_HISTORY.append({"role": "user", "content": message})
            CHAT_HISTORY.append({"role": "assistant", "content": cleaned_reply})

        return cleaned_reply
    except Exception as e:
        logging.error(f"AI error: {e}")
        return None

# ==============================
# 5. VÒNG LẶP CHẠY BOT
# ==============================
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(message)s')
    logging.info("startup: bot process started")

    # 1. Validate config before API check
    logging.info("startup: validating config")
    if not validate_config():
        print("=> BOT STOPPED. Missing required environment variables.", flush=True)
        logging.error("startup: validate_config failed")
        exit()
    logging.info("startup: config validation passed")

    # 2. API connectivity check
    logging.info("startup: checking API connectivity")
    if not kiem_tra_api():
        print("=> BOT STOPPED. Fix API issue first, then run again.", flush=True)
        logging.error("startup: API connectivity check failed")
        exit()
    logging.info("startup: API connectivity check passed")

    # 3. Start polling Discord messages
    init_last_seen_id()
    logging.info("--- BOT STARTED DISCORD MESSAGE SCAN ---")
    while True:
        try:
            logging.info("poll tick")
            msg_text, msg_id, context_messages = fetch_msg()

            if not msg_text:
                logging.info("poll result: no eligible message")
            else:
                logging.info(f"poll result: eligible message id={msg_id}, text={msg_text[:120]}")
                reply = get_reply(msg_text, context_messages)
                if not reply:
                    logging.info("reply skipped: empty reply")
                else:
                    logging.info(f"reply candidate: {reply}")
                    time.sleep(random.randint(5, 10)) # Chờ gõ phím giả lập
                    if send_msg(reply):
                        REPLIED_IDS.add(msg_id)
                        logging.info(f"Reply sent: {reply}")
                        time.sleep(random.randint(60, 90)) # Nghỉ 2-3 phút
                    else:
                        logging.warning("reply send failed")

            time.sleep(15) # Thời gian chờ giữa 2 lần quét
            
        except KeyboardInterrupt:
            print("\nĐã dừng bot.")
            break
        except Exception as e:
            logging.error(f"Main loop error: {e}", exc_info=True)
            time.sleep(10)