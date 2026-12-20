import os
import httpx

from tools.logger import get_logger

logger = get_logger(__name__)

LINE_API_URL = "https://api.line.me/v2/bot/message/push"


# LINE の上限は1通5000文字(UTF-16換算)・1リクエスト5通。絵文字の分の余裕をみて短めに切る。
MAX_TEXT_LENGTH = 4500
MAX_MESSAGES_PER_PUSH = 5


def _split_text(text: str, limit: int = MAX_TEXT_LENGTH) -> list[str]:
    """長文を limit 文字以内に分ける。できるだけ空行、無ければ改行の位置で切る。"""
    chunks = []
    while len(text) > limit:
        for separator in ("\n\n", "\n"):
            pos = text.rfind(separator, 1, limit)
            if pos > 0:
                break
        else:
            pos = limit
        chunks.append(text[:pos])
        text = text[pos:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks


async def push_message(user_id: str, text: str) -> bool:
    """LINE に送信する。すべて送れたら True、1通でも失敗したら False。"""
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")

    if not token:
        logger.error("push_message: LINE_CHANNEL_ACCESS_TOKEN が未設定です")
        return False

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    messages = [{"type": "text", "text": chunk} for chunk in _split_text(text)]
    for i in range(0, len(messages), MAX_MESSAGES_PER_PUSH):
        payload = {"to": user_id, "messages": messages[i:i + MAX_MESSAGES_PER_PUSH]}
        if not await _post(payload, headers, user_id, len(text)):
            return False
    return True


async def _post(payload: dict, headers: dict, user_id: str, text_length: int) -> bool:
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(LINE_API_URL, json=payload, headers=headers)

        # 成功/失敗をログに出す。LINE Push API は成功時 200 を返す。
        if response.status_code == 200:
            logger.info(f"push_message OK: to={user_id[:8]}... len={text_length} messages={len(payload['messages'])}")
            return True
        else:
            # 失敗時はステータスと本文を出す（トークン不正・ID不正などが分かる）
            logger.error(
                f"push_message failed: status={response.status_code} "
                f"body={response.text}"
            )
    except Exception:
        logger.exception("push_message exception")
    return False
