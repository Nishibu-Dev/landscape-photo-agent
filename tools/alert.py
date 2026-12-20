# エラーを管理者の LINE に知らせる
#
# logger.error / logger.exception で記録されたエラーを1回の発話ごとに集め、最後に1通で送る。
# 新しい処理を足したときも、ERROR でログを出せば自動で通知の対象になる。
#   - 管理者へ別の形で伝えるエラーは extra={"notify": False} を付けると対象外になる
#   - extra={"attachment": 文章} を付けると、その文章も通知に載せる
# 通知には、利用者の発話・LINE ユーザーID・例外の本文(URL や鍵を含みうる)を載せない。

import os
import re
import time

from tools.line_client import push_message
from tools.logger import error_records_var, get_logger, trace_id_var

logger = get_logger(__name__)

ADMIN_LINE_USER_ID = os.environ.get("ADMIN_LINE_USER_ID", "")

# 障害が続く間に通知があふれないよう、同じ種類のエラーはこの間隔で1回だけ知らせる
SAME_ERROR_INTERVAL_SECONDS = 60 * 60
MAX_UNSENT = 20

# ログの書き出し → 管理者に見せる名前。上から順に調べ、最初に一致したものを使う。
_LABELS = (
    ("process_message failed", "利用者への返答"),
    ("reply_text is empty", "利用者への返答（AIの応答が空）"),
    ("push_message", "LINEの送信"),
    ("fetch_forecast failed", "予報の取得"),
    ("Open-Meteo batch fetch failed", "予報の取得（おすすめ）"),
    ("save_prediction_snapshot", "予測ログの保存"),
    ("save_actual: 保存失敗", "実績の保存"),
    ("save_actual: fetch_historical_weather", "実況気象の取得"),
    ("fetch_historical_weather", "実況気象の取得"),
    ("save_actual: find_latest", "予測ログの読み込み"),
    ("find_latest_prediction_id", "予測ログの読み込み"),
    ("analyze_prediction_accuracy: actuals", "実績の読み込み"),
    ("analyze_prediction_accuracy: predictions", "予測ログの読み込み"),
    ("propose_rule_change_to_admin", "ルール変更の提案の連絡"),
    ("load_fog_knowledge", "霧のノウハウの読み込み"),
    ("save_fog_knowledge", "霧のノウハウの保存"),
    ("write_commentary", "考察の文章作成（定型文で代用）"),
    ("Places API", "未登録地点の検索"),
    ("spot_groups.json", "地点の分類データの読み込み"),
    ("save_auto_classification", "地点の分類データの保存"),
)

_last_notified: dict[str, float] = {}  # 種類 -> 最後に知らせた時刻
_unsent: dict[str, dict] = {}          # LINE に送れなかった分。次の機会に送る


def start_collecting() -> None:
    """この発話の処理中に起きるエラーを集め始める。"""
    error_records_var.set([])


def _describe(record) -> dict:
    message = record.getMessage()
    label = next((name for prefix, name in _LABELS if prefix in message), f"その他（{record.name}）")
    spot = re.search(r"spot=(\S+)", message)
    exc = record.exc_info[1] if record.exc_info else None
    reason = type(exc).__name__ if exc else ""
    status = getattr(getattr(exc, "response", None), "status_code", None) or getattr(exc, "code", None)
    if reason and isinstance(status, int):
        reason += f" {status}"
    return {
        "label": label,
        "spots": [spot.group(1)] if spot else [],
        "reason": reason,
        "attachment": getattr(record, "attachment", ""),
        "trace_id": trace_id_var.get(),
    }


def _merge(records: list) -> dict[str, dict]:
    """同じ種類のエラーを1つにまとめる。"""
    merged: dict[str, dict] = {}
    for item in map(_describe, records):
        known = merged.setdefault(item["label"], item)
        known["spots"] += [s for s in item["spots"] if s not in known["spots"]]
        known["reason"] = known["reason"] or item["reason"]
        known["attachment"] = known["attachment"] or item["attachment"]
    return merged


def _format(errors: dict[str, dict]) -> str:
    lines = ["🚨 エラーのお知らせ", "", "次の処理に失敗しました。"]
    for e in errors.values():
        line = f"・{e['label']}"
        if e["spots"]:
            line += f"（{'、'.join(e['spots'])}）"
        if e["reason"]:
            line += f": {e['reason']}"
        lines.append(line)
    trace_ids = dict.fromkeys(e["trace_id"] for e in errors.values())
    lines += ["", f"ログの検索番号: {'、'.join(trace_ids)}"]
    for e in errors.values():
        if e["attachment"]:
            lines += ["", "――――――", e["attachment"]]
    return "\n".join(lines)


async def notify_collected_errors() -> None:
    """集めたエラーを管理者に送る。通知の失敗で本来の処理を止めないよう、例外は出さない。"""
    records = error_records_var.get()
    error_records_var.set(None)  # 通知そのものの失敗は集めない
    try:
        now = time.monotonic()
        errors = {
            label: e for label, e in _merge(records or []).items()
            # 添付(保存できなかった提案など)は失われると困るため、間隔に関係なく送る
            if e["attachment"] or label not in _last_notified
            or now - _last_notified[label] >= SAME_ERROR_INTERVAL_SECONDS
        }
        errors = {**_unsent, **errors}
        if not errors:
            return
        if not ADMIN_LINE_USER_ID:
            logger.warning("notify_collected_errors: ADMIN_LINE_USER_ID が未設定のため通知できません")
            return
        if await push_message(ADMIN_LINE_USER_ID, _format(errors)):
            _unsent.clear()
            _last_notified.update(dict.fromkeys(errors, now))
        else:
            _unsent.update(list(errors.items())[:MAX_UNSENT])
    except Exception:
        logger.exception("notify_collected_errors failed")
