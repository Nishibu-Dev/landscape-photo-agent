# 指示文の末尾に現在日時を付ける
#
# LLM は今日の日付や時刻を知らないため、時間帯に応じた挨拶や
# 「25日の予測」のような日付指定を正しく扱うには、発話のたびに渡す必要がある。

from datetime import datetime, timedelta, timezone

_WEEKDAYS = "月火水木金土日"


def with_current_time(instruction: str):
    """ADK の InstructionProvider を返す。呼び出しのたびに現在日時(日本時間)を付ける。"""
    def provider(_context) -> str:
        now = datetime.now(timezone(timedelta(hours=9)))
        return (
            f"{instruction}\n【現在日時（日本時間）】"
            f"{now:%Y-%m-%d}（{_WEEKDAYS[now.weekday()]}）{now:%H:%M}\n"
        )
    return provider
