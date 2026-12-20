# 予測精度検証ツール群
#
# 役割:
#   - analyze_prediction_accuracy: actuals.json を「霧あり/霧なし」または
#     「霧氷あり/霧氷なし」で分け、
#     それぞれの夜に紐づく predictions.json の予測値(夜間0時〜6時の
#     湿度・T-Td・風速・下層/中層/上層雲・前日降水量)を比較できる
#     レポートテキストを組み立てる。実測値ではなく、あくまで「予測時点で
#     どんな値が出ていたか」を現象のあり/なしで比較するのが目的
#     （＝次回以降の予測ルール調整の材料にする）。
#     数値の丸め・集計はすべてここで決定的に行い、LLMには
#     「そのまま出力する」ことだけを任せる。
#     ※predictions.json の hourly 自体は前夜21時〜翌日6時の10時間分を
#       保持しているが、分析対象として集計するのは0時〜6時の7時点のみ。
#     レポート末尾の考察・ルールの見直し候補は tools/insight.py で作る。
#   - simulate_rule_change: 条件を1つ変えた場合の的中率の変化を計算する（実際のルールは変えない）。
#   - propose_rule_change_to_admin: 直前に計算した変更案を管理者の LINE に送り、
#     knowledge.json にも保存する。
#   - save_fog_knowledge / load_fog_knowledge: 利用者が見つけた霧のパターンを
#     地点別にノウハウとして fog_knowledge.json に蓄積・参照する。
#
# 設計方針:
#   分析対象は「地点名で絞り込み + 全期間」(絞り込みなしで蓄積された実績を全部見る)。
#   霧あり/霧なしの判定は observations.radiation_fog を基準にする
#   （あり・少しあり → 霧あり、なし → 霧なし、不明 → 分析から除外）。
#   霧氷あり/霧氷なしの判定は observations.rime を基準にする（凝華ありも霧氷ありとする）。
#   実績記録(save_actual)時に紐づけられた linked_prediction_id で
#   predictions.json の該当予測を引く。撮影日の予測ログが無い実績は
#   除外せず、レポートに「予測なし」と表示する（別の日の予測では代用しない）。

import asyncio
import os
from datetime import datetime, timezone, timedelta

from google.adk.tools.tool_context import ToolContext

from config.adjustments import adjust_wind
from config.rules import get_rule
from config.spots import estimate_rime_type
from tools import insight
from tools.line_client import push_message
from tools.storage import read_json, append_to_json_list
from tools.location import resolve_location
from tools.logger import get_logger

logger = get_logger(__name__)

ACTUALS_FILE_ID = os.environ.get("ACTUALS_FILE_ID", "")
PREDICTIONS_FILE_ID = os.environ.get("PREDICTIONS_FILE_ID", "")
FOG_KNOWLEDGE_FILE_ID = os.environ.get("FOG_KNOWLEDGE_FILE_ID", "")
KNOWLEDGE_FILE_ID = os.environ.get("KNOWLEDGE_FILE_ID", "")  # ルール変更の提案の保存先

# ルール変更の提案を受け取る管理者の LINE ユーザーID
ADMIN_LINE_USER_ID = os.environ.get("ADMIN_LINE_USER_ID", "")

# 管理者へ送る前の変更案を、会話のセッションに保持するためのキー
PENDING_PROPOSAL_KEY = "pending_rule_proposal"

# 分析対象の現象
FOG = "霧"
RIME = "霧氷"

# 撮影日の予測ログが無い実績に表示する文言
NO_PREDICTION = "予測なし"


def _jst_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=9)))


def _parse_phenomena(phenomenon: str | None) -> list[str]:
    """分析対象の現象を [霧, 霧氷] の順で返す。指定が読み取れなければ空リスト。"""
    text = phenomenon or ""
    if "両方" in text:
        return [FOG, RIME]
    found = []
    if FOG in text.replace(RIME, ""):  # 「霧氷」に含まれる「霧」を数えない
        found.append(FOG)
    if RIME in text:
        found.append(RIME)
    return found


def _classify_fog(observations: dict) -> str | None:
    """
    observations から 霧あり/霧なし/None(除外) を判定する。

    radiation_fog を優先し、それが「不明」の場合は fog フィールドにフォールバックする。
    RecordAgent の仕様上、ユーザーが「放射霧」と明示しない一般的な「霧」の報告は
    fog フィールドに入り radiation_fog は「不明」のまま残るため、
    radiation_fog だけを見ると実績のほとんどが分析対象から漏れてしまう。
    """
    radiation_fog_state = observations.get("radiation_fog", "不明")
    if radiation_fog_state in ("あり", "少しあり"):
        return "霧あり"
    if radiation_fog_state == "なし":
        return "霧なし"

    fog_state = observations.get("fog", "不明")
    if fog_state in ("あり", "少しあり"):
        return "霧あり"
    if fog_state == "なし":
        return "霧なし"

    return None  # 両方とも不明の場合のみ分析対象から除外


def _classify_rime(observations: dict) -> str | None:
    """
    observations から 霧氷あり/霧氷なし/None(除外) を判定する。

    凝華は霧氷の一種なので、凝華ありも「霧氷あり」とする。
    凝華なしだけでは他の霧氷の有無が分からないため「霧氷なし」とはしない。
    """
    rime_state = observations.get("rime", "不明")
    if rime_state in ("あり", "少しあり") or observations.get("deposition") in ("あり", "少しあり"):
        return "霧氷あり"
    if rime_state == "なし":
        return "霧氷なし"
    return None


def _mmdd(observation_date: str) -> str:
    try:
        d = datetime.strptime(observation_date, "%Y-%m-%d").date()
        return d.strftime("%m-%d")
    except ValueError:
        return observation_date


async def _load_actuals(spot_name: str) -> list[dict]:
    if not ACTUALS_FILE_ID:
        return []
    try:
        data = await read_json(ACTUALS_FILE_ID)
    except Exception:
        logger.exception(f"analyze_prediction_accuracy: actuals.json 読み込み失敗 spot={spot_name}")
        return []

    if isinstance(data, dict):
        records = data.get("actuals", [])
    elif isinstance(data, list):
        records = data
    else:
        records = []

    return [
        r for r in records
        if isinstance(r, dict) and r.get("spot_name") == spot_name
    ]


async def _load_predictions_by_id(spot_name: str) -> dict[str, dict] | None:
    """
    predictions.json から指定地点ぶんを id をキーにした dict で返す。
    読み込めなかった場合は、「予測なし」と区別できるよう None を返す。
    """
    if not PREDICTIONS_FILE_ID:
        return None
    try:
        data = await read_json(PREDICTIONS_FILE_ID)
    except Exception:
        logger.exception(f"analyze_prediction_accuracy: predictions.json 読み込み失敗 spot={spot_name}")
        return None

    if isinstance(data, dict):
        records = data.get("predictions", [])
    elif isinstance(data, list):
        records = data
    else:
        records = []

    return {
        r["id"]: r
        for r in records
        if isinstance(r, dict) and r.get("spot_name") == spot_name and r.get("id")
    }


def _find_prediction(actual_record: dict, predictions_by_id: dict[str, dict]) -> dict | None:
    """
    実績の撮影日と対象日が一致する予測を返す。無ければ None（別の日の予測では代用しない）。
    紐づけ済みの予測を優先し、紐づけが無い・別の日を指している場合は同じ日の最新を探す。
    """
    observation_date = actual_record.get("observation_date")
    linked = predictions_by_id.get(actual_record.get("linked_prediction_id"))
    if linked and linked.get("target_date") == observation_date:
        return linked
    same_day = [p for p in predictions_by_id.values() if p.get("target_date") == observation_date]
    return max(same_day, key=lambda p: p.get("predicted_at") or "", default=None)


NIGHT_ANALYSIS_HOURS = set(range(0, 7))  # 分析対象は0時〜6時の7時点


def _in_night_analysis_window(hour_entry: dict) -> bool:
    time_str = hour_entry.get("time", "")
    try:
        hour = int(time_str[11:13])
    except (ValueError, IndexError):
        return False
    return hour in NIGHT_ANALYSIS_HOURS


_REQUIRED_KEYS = ("temp", "dew_point", "humidity", "wind_raw", "cloud_low", "cloud_mid", "cloud_high")


class _NightRecord:
    """1回の実績記録につき、その夜に紐づく「予測値」を保持する。

    グループ分け(現象のあり/なし)は実績(observations)の判定で行うが、
    集計する数値そのものは実測値ではなく predictions.json の予測値を使う。
    """

    def __init__(self, actual_record: dict, prediction: dict | None, phenomenon: str = FOG):
        self.spot_name = actual_record.get("spot_name", "")
        self.observation_date = actual_record.get("observation_date", "")
        self.date_disp = _mmdd(self.observation_date)
        classify = _classify_rime if phenomenon == RIME else _classify_fog
        self.status = classify(actual_record.get("observations", {}) or {})
        self.memo = (actual_record.get("memo") or "").strip()

        weather_data = (prediction or {}).get("weather_data", {}) or {}
        all_hourly = weather_data.get("hourly", []) or []
        # 欠測(None)を含む時刻は集計できないため除く。
        # 保存済みの wind_adjusted は記録時期によって係数や単位換算が異なるため使わず、
        # 元の値(km/h)から現在の基準で計算し直す。
        self.full_hourly = [
            {**h, "wind_adjusted": adjust_wind(h["wind_raw"], self.spot_name)}
            for h in all_hourly if all(h.get(k) is not None for k in _REQUIRED_KEYS)
        ]
        self.hourly = [h for h in self.full_hourly if _in_night_analysis_window(h)]
        self.prev_day_precip = weather_data.get("prev_day_precip_mm", 0.0)
        # 未登録地点のルール選択に使う
        self.pattern = (prediction or {}).get("pattern") or None
        self.tags = (prediction or {}).get("tags") or []
        self.rime_type = (prediction or {}).get("rime_type") or estimate_rime_type(
            (prediction or {}).get("spot_group"), self.tags)

    @property
    def has_prediction(self) -> bool:
        return len(self.hourly) > 0

    @property
    def temp_list(self) -> list[float]:
        return [h["temp"] for h in self.hourly]

    @property
    def humidity_list(self) -> list[float]:
        return [h["humidity"] for h in self.hourly]

    @property
    def t_td_list(self) -> list[float]:
        return [round(h["temp"] - h["dew_point"], 1) for h in self.hourly]

    @property
    def wind_list(self) -> list[float]:
        return [h["wind_adjusted"] for h in self.hourly]

    @property
    def dew_point_list(self) -> list[float]:
        return [h["dew_point"] for h in self.hourly]

    @property
    def rh_ice_list(self) -> list[float]:
        return [insight.to_point(h)["rh_ice"] for h in self.hourly]

    @property
    def cloud_low_list(self) -> list[float]:
        return [h["cloud_low"] for h in self.hourly]

    @property
    def cloud_mid_list(self) -> list[float]:
        return [h["cloud_mid"] for h in self.hourly]

    @property
    def cloud_high_list(self) -> list[float]:
        return [h["cloud_high"] for h in self.hourly]

    def to_day(self) -> dict:
        """tools/insight.py で使う形にする。"""
        return {
            "date": self.date_disp,
            "occurred": self.status.endswith("あり"),
            "memo": self.memo,
            "hourly": self.full_hourly,
            "points": [insight.to_point(h) for h in self.hourly],
        }

    def summary_line(self, rule: dict, show_precip: bool) -> str:
        if not self.has_prediction:
            return f"{self.date_disp}  {NO_PREDICTION}"
        suffix = f" 前日雨：{round(self.prev_day_precip, 1)}mm" if show_precip else ""
        return insight.summary_line(self.date_disp, self.to_day()["points"], rule, suffix)


def _sort_desc(nights: list[_NightRecord]) -> list[_NightRecord]:
    # 年をまたいでも新しい順になるよう、月日ではなく年を含む日付で並べる
    return sorted(nights, key=lambda n: n.observation_date, reverse=True)


def _fmt_stat(values: list[float], ndigits: int = 0) -> str:
    avg = round(sum(values) / len(values), ndigits)
    mn = round(min(values), ndigits)
    mx = round(max(values), ndigits)
    if ndigits == 0:
        avg, mn, mx = int(avg), int(mn), int(mx)
    else:
        avg, mn, mx = avg + 0.0, mn + 0.0, mx + 0.0  # "-0.0" 表示を防ぐ
    return f"avg:{avg} min:{mn} max:{mx}"


def _build_report(
    spot_name: str,
    nights: list[_NightRecord],
    knowledge_lines: list[str],
    phenomenon: str = FOG,
    rule: dict | None = None,
) -> str:
    is_rime = phenomenon == RIME
    label_yes, label_no = f"{phenomenon}あり", f"{phenomenon}なし"
    yes_nights = _sort_desc([n for n in nights if n.status == label_yes])
    no_nights = _sort_desc([n for n in nights if n.status == label_no])

    rule = rule or get_rule(spot_name, phenomenon)
    lines = [
        f"■{spot_name} {phenomenon}の予報値との比較分析",
        "【サマリー：夜間(0-6時)の条件達成時間】",
        f"条件: {insight.describe_rule(rule)}",
        "※この地点の予測ルールで判定しています",
    ]

    for label, group in ((label_yes, yes_nights), (label_no, no_nights)):
        lines.append("")
        lines.append(label)
        if group:
            for n in group:
                lines.append(n.summary_line(rule, show_precip=not is_rime))
        else:
            lines.append("（該当なし）")

    def _section(title: str, ndigits: int, getter):
        lines.append("")
        lines.append(title)
        for label, group in ((label_yes, yes_nights), (label_no, no_nights)):
            lines.append(label)
            for n in group:
                stat = _fmt_stat(getter(n), ndigits) if n.has_prediction else NO_PREDICTION
                lines.append(f"{n.date_disp} {stat}")

    # 風速は補正後の値。利用者には補正の有無を見せない方針のため、見出しにも書かない。
    humidity = ("【湿度(%)】", 0, lambda n: n.humidity_list)
    t_td = ("【T-Td(℃)】", 1, lambda n: n.t_td_list)
    wind = ("【風速(m/s)】", 1, lambda n: n.wind_list)
    if is_rime:
        temp = ("【気温(℃)】", 1, lambda n: n.temp_list)
        sections = [temp, t_td, wind, humidity]
        # 判定に使う地点だけ、その値も載せる
        if "rh_ice" in rule["conditions"]:
            sections.append(("【氷に対する湿度(%)】", 0, lambda n: n.rh_ice_list))
        if "dew_point" in rule["conditions"]:
            sections.append(("【露点(℃)】", 1, lambda n: n.dew_point_list))
    else:
        sections = [humidity, t_td, wind]
    sections += [
        ("【下層雲(%)】", 0, lambda n: n.cloud_low_list),
        ("【中層雲(%)】", 0, lambda n: n.cloud_mid_list),
        ("【上層雲(%)】", 0, lambda n: n.cloud_high_list),
    ]
    for section in sections:
        _section(*section)

    lines.append("")
    lines.append("【メモ抜粋】")
    memo_found = False
    for n in yes_nights + no_nights:
        if n.memo:
            lines.append(f"・{n.date_disp}: {n.memo}")
            memo_found = True
    if not memo_found:
        lines.append("（メモの記載はありません）")

    # 蓄積ノウハウは霧のパターン用のメモなので、霧氷のレポートには載せない。
    if not is_rime:
        lines.append("")
        if knowledge_lines:
            lines.append("※蓄積ノウハウ:")
            for k in knowledge_lines:
                lines.append(f"・{k}")
        else:
            lines.append("※蓄積ノウハウ: まだ記録がありません")

    return "\n".join(lines)


NEED_SPOT_MESSAGE = "どの地点を分析しますか？地点名を1つ教えてください。"


async def _resolve_spot_name(spot_name: str) -> str | None:
    """正式な地点名を返す。空や「おすすめ」など、1地点に決まらない場合は None。"""
    if not (spot_name or "").strip():
        return None
    spots = await resolve_location(spot_name)
    if len(spots) > 1:
        return None
    return spots[0]["name"] if spots else spot_name


async def analyze_prediction_accuracy(spot_name: str, phenomenon: str = "") -> dict:
    """
    actuals.json をもとに、指定地点の「霧(または霧氷)が発生した夜」と「発生しなかった夜」を分け、
    それぞれの夜に紐づく predictions.json の予測値(夜間0時〜6時)を比較する
    レポートを作成する。実測値ではなく予測値どうしを現象のあり/なしで比較することで、
    次回以降の予測ルール調整の材料にする。

    霧あり/霧なしの判定は observations.radiation_fog を基準にする
    （あり・少しあり→霧あり、なし→霧なし、不明は分析から除外）。
    霧氷あり/霧氷なしの判定は observations.rime を基準にする（凝華ありも霧氷ありとする）。
    夜間(0時〜6時)の予測値の条件達成時間は、その地点の予測ルール(config/rules.py の get_rule)で集計する。
    撮影日の予測ログが無い実績は、除外せず「予測なし」と表示する。
    対象期間は絞り込まず、記録されている全期間の実績を使う。

    Args:
        spot_name: 地点名（例: 田ノ原湿原）。エイリアスや揺れも解決を試みる。
        phenomenon: 分析対象の現象。"霧" / "霧氷" / "両方"。
            ユーザーの指定が無ければ推測せず空文字 "" を渡す。

    Returns:
        status="ok" の場合 report_text にLINE送信用の完成テキストを含む。
        実績が無い場合は status="no_data"。
        現象の指定が無い場合は status="need_phenomenon" で、message に聞き返す文を含む。
    """
    phenomena = _parse_phenomena(phenomenon)

    resolved_name = await _resolve_spot_name(spot_name)
    if resolved_name is None:
        return {"status": "need_spot", "message": NEED_SPOT_MESSAGE}

    actual_records = await _load_actuals(resolved_name)
    if not actual_records:
        return {
            "status": "no_data",
            "spot_name": resolved_name,
            "message": f"{resolved_name}の実績記録がまだありません。",
        }

    if not phenomena:
        return {
            "status": "need_phenomenon",
            "spot_name": resolved_name,
            "message": f"{resolved_name}の分析ですね。霧ですか？霧氷ですか？それとも両方ですか？",
        }

    predictions_by_id = await _load_predictions_by_id(resolved_name)
    if predictions_by_id is None:
        return {
            "status": "no_data",
            "spot_name": resolved_name,
            "message": "予測ログを読み込めなかったため、分析できませんでした。時間をおいてもう一度お試しください。",
        }

    results = await asyncio.gather(*[
        _analyze_phenomenon(resolved_name, actual_records, predictions_by_id, target)
        for target in phenomena
    ])
    analyzed = [target for target, r in zip(phenomena, results) if r]
    text = "\n\n".join(
        r["text"] if r else _no_status_message(resolved_name, target)
        for target, r in zip(phenomena, results)
    )
    if not analyzed:
        return {"status": "no_data", "spot_name": resolved_name, "message": text}

    question = _follow_up_question([r for r in results if r])
    return {
        "status": "ok",
        "spot_name": resolved_name,
        "phenomena": analyzed,
        "report_text": f"{text}\n\n{question}" if question else text,
    }


def _no_status_message(spot_name: str, phenomenon: str) -> str:
    return (
        f"{spot_name}の実績記録はありますが、{phenomenon}のあり/なしが"
        "記録されたものがまだありません。"
    )


def _example_change(rule: dict) -> str:
    conditions = rule["conditions"]
    if "t_td" in conditions:
        return "T-Tdを1.8℃にして"
    if "dew_point" in conditions:
        return "露点を-13℃にして"
    return "下層雲を30%にして"


def _follow_up_question(results: list[dict]) -> str:
    """レポートの最後に付ける質問。検証できるデータが無ければ空文字。"""
    testable = [r for r in results if r["days"]]
    if not testable:
        return ""
    question = "条件を変更して再度分析しますか？\n"
    if len(testable) > 1:
        return question + "変える場合は、霧と霧氷のどちらの条件かも教えてください\n（例:「霧氷の気温を-2℃にして」）"
    example = _example_change(testable[0]["rule"])
    if testable[0]["change"]:
        return question + f"（例:「はい」「{example}」）"
    return question + f"変えてみたい条件を教えてください（例:「{example}」）"


def _collect_nights(
    actual_records: list[dict], predictions_by_id: dict[str, dict], phenomenon: str
) -> list[_NightRecord]:
    """
    その現象のあり/なしが記録された夜を返す。
    同じ日の記録が複数あれば最新だけを使う（件数や的中率に二重に数えないため）。
    """
    latest = {}
    for r in sorted(actual_records, key=lambda r: r.get("recorded_at") or ""):
        night = _NightRecord(r, _find_prediction(r, predictions_by_id), phenomenon)
        if night.status is not None:
            latest[night.observation_date] = night
    return _sort_desc(list(latest.values()))


def _days_and_rule(spot_name: str, nights: list[_NightRecord], phenomenon: str) -> tuple[list[dict], dict]:
    """予測と組み合わせられた日と、その地点の今のルールを返す。"""
    pattern = next((n.pattern for n in nights if n.pattern), None)
    rime_type = next((n.rime_type for n in nights if n.has_prediction), None)
    rule = get_rule(spot_name, phenomenon, pattern, rime_type)
    return [n.to_day() for n in nights if n.has_prediction], rule


async def _analyze_phenomenon(
    spot_name: str,
    actual_records: list[dict],
    predictions_by_id: dict[str, dict],
    phenomenon: str,
) -> dict | None:
    """1つの現象のレポートを作る。その現象のあり/なしが記録された実績が無ければ None。"""
    nights = _collect_nights(actual_records, predictions_by_id, phenomenon)
    if not nights:
        return None

    knowledge_lines = [] if phenomenon == RIME else await load_fog_knowledge(spot_name)
    days, rule = _days_and_rule(spot_name, nights, phenomenon)
    report = _build_report(spot_name, nights, knowledge_lines, phenomenon, rule)
    commentary, change = await insight.build_insight(days, rule, phenomenon, spot_name)
    return {"text": f"{report}\n\n{commentary}", "days": days, "rule": rule, "change": change}


async def simulate_rule_change(
    spot_name: str, phenomenon: str, condition: str, value: str, tool_context: ToolContext
) -> dict:
    """
    予測ルールの条件を1つ変えた場合に、過去の実績に対する的中率がどう変わるかを計算する。
    試しに計算するだけで、実際の予測ルールは変わらない。

    Args:
        spot_name: 地点名（例: 踊場湿原）
        phenomenon: "霧" または "霧氷"
        condition: 変える条件。"気温" / "T-Td" / "湿度" / "風速" / "下層雲" / "露点" / "継続時間"（霧のみ）。
            ユーザーが条件を指定せず「はい」とだけ答えた場合は空文字 ""（レポートの見直し候補を使う）
        value: 変更後の数値（例: "1.8"、"-8"）。指定が無ければ空文字 ""

    Returns:
        status="ok" の場合 report_text に返信用の完成テキストを含む。
        それ以外の場合は message に、ユーザーへ伝える文を含む。
    """
    tool_context.state[PENDING_PROPOSAL_KEY] = None  # 古い変更案が誤って送られるのを防ぐ

    phenomena = _parse_phenomena(phenomenon)
    if len(phenomena) != 1:
        return {"status": "need_phenomenon", "message": "霧と霧氷の、どちらの条件を変えますか？"}
    target = phenomena[0]

    resolved_name = await _resolve_spot_name(spot_name)
    if resolved_name is None:
        return {"status": "need_spot", "message": NEED_SPOT_MESSAGE}
    actual_records = await _load_actuals(resolved_name)
    predictions_by_id = await _load_predictions_by_id(resolved_name)
    if predictions_by_id is None:
        return {
            "status": "no_data",
            "message": "予測ログを読み込めなかったため、分析できませんでした。時間をおいてもう一度お試しください。",
        }
    nights = _collect_nights(actual_records, predictions_by_id, target)
    days, rule = _days_and_rule(resolved_name, nights, target)
    if not days:
        return {
            "status": "no_data",
            "message": f"{resolved_name}には、{target}の実績と予測がそろった日がまだありません。",
        }

    ask = f"変えてみたい条件と数値を教えてください（例:「{_example_change(rule)}」）。"
    if not condition and not value:
        change = insight.suggest_change(days, rule)
        if change is None:
            return {"status": "need_condition", "message": ask}
    elif target == RIME and insight.is_duration(condition):
        # 霧氷の継続時間は判定AとBなどの境目で、どちらも「出る」と数えるため、的中率に表れない
        return {
            "status": "need_condition",
            "message": f"霧氷の継続時間は、出るかどうかではなく確率の高さを決める条件のため、"
                       f"的中率では良し悪しを比べられません。ほかの条件でお試しください。\n{ask}",
        }
    else:
        change = insight.parse_change(rule, condition, value)
        if change is None:
            return {"status": "need_condition", "message": f"条件を読み取れませんでした。{ask}"}
    if insight.is_unchanged(rule, change):
        return {"status": "need_condition", "message": f"その条件は今のルールと同じです。{ask}"}

    report = insight.build_change_report(days, rule, change, target, resolved_name)
    tool_context.state[PENDING_PROPOSAL_KEY] = {
        "report": report,
        "record": {
            "spot_name": resolved_name,
            "phenomenon": target,
            **insight.proposal_data(days, rule, change),
        },
        "invocation_id": tool_context.invocation_id,
    }
    return {
        "status": "ok",
        "report_text": (
            f"{report}\n\n別の条件も試せます（例:「{_example_change(rule)}」）\n\n"
            "ルール変更を管理者に提案しますか？"
        ),
    }


async def propose_rule_change_to_admin(comment: str, tool_context: ToolContext) -> dict:
    """
    直前に simulate_rule_change で計算した変更案を、管理者の LINE に送り、Drive の knowledge.json にも保存する。
    「ルール変更を管理者に提案しますか？」に、ユーザーが同意した場合だけ呼び出すこと。
    ルールが自動で変わることはない。

    Args:
        comment: ユーザーが添えた理由や現地の様子。無ければ空文字 ""
    """
    pending = tool_context.state.get(PENDING_PROPOSAL_KEY)
    if not pending:
        return {
            "status": "no_proposal",
            "message": "提案できる変更案がありません。先に条件を変更して再度分析してください。",
        }
    # 計算結果をユーザーに見せる前に送らないよう、同じ発話の中での送信は受け付けない
    if pending["invocation_id"] == tool_context.invocation_id:
        return {
            "status": "need_confirmation",
            "message": f"{pending['report']}\n\nルール変更を管理者に提案しますか？",
        }
    # 保存の失敗は管理者だけに、連絡の失敗は利用者だけに伝える
    comment = comment.strip()
    saved = pending.get("saved") or await _save_proposal(pending["record"], comment)
    text = f"📩 予測ルールの変更提案\n\n{pending['report']}\n\nコメント: {comment or 'なし'}"
    if not saved:
        text += "\n\n⚠️ この提案は knowledge.json に保存できませんでした。必要であれば、この内容を控えておいてください。"
    sent = await _notify_admin(text)

    if not sent:
        # 保存もできなかった提案は、内容が失われないようエラーの通知に載せる
        logger.error(
            f"propose_rule_change_to_admin: 連絡失敗 spot={pending['record']['spot_name']}",
            extra={"attachment": "" if saved else text},
        )
        # やり直したときに二重に保存しないよう、保存できたかどうかを残しておく
        tool_context.state[PENDING_PROPOSAL_KEY] = {**pending, "saved": saved}
        return {
            "status": "error",
            "message": "管理者に連絡できませんでした。時間をおいてもう一度お試しください。",
        }

    tool_context.state[PENDING_PROPOSAL_KEY] = None
    return {
        "status": "ok",
        "message": "ルール変更を管理者に提案しました。管理者が確認するまで、今のルールのまま予測します。",
    }


async def _notify_admin(text: str) -> bool:
    if not ADMIN_LINE_USER_ID:
        logger.error("propose_rule_change_to_admin: ADMIN_LINE_USER_ID が未設定です")
        return False
    return await push_message(ADMIN_LINE_USER_ID, text)


# 保存の失敗は提案の連絡に書き添えるため、エラーの通知には重ねて載せない
PROPOSAL_LOG = {"notify": False}


async def _save_proposal(record: dict, comment: str) -> bool:
    """提案を knowledge.json に追記する。提案した利用者の LINE ユーザーIDは保存しない。"""
    if not KNOWLEDGE_FILE_ID:
        logger.error("propose_rule_change_to_admin: KNOWLEDGE_FILE_ID が未設定です", extra=PROPOSAL_LOG)
        return False
    now = _jst_now()
    record = {
        "id": f"proposal_{now.strftime('%Y%m%d%H%M%S%f')}_{record['spot_name']}",
        "type": "rule_proposal",
        **record,
        "comment": comment,
        "proposed_at": now.isoformat(),
        "status": "未確認",  # 管理者が採用・見送りを決めたら手で書き換える
    }
    try:
        await append_to_json_list(KNOWLEDGE_FILE_ID, record)
    except Exception:
        logger.exception(f"propose_rule_change_to_admin: 保存失敗 spot={record['spot_name']}", extra=PROPOSAL_LOG)
        return False
    return True


async def _load_fog_knowledge_raw() -> list[dict]:
    if not FOG_KNOWLEDGE_FILE_ID:
        return []
    try:
        data = await read_json(FOG_KNOWLEDGE_FILE_ID)
    except Exception:
        logger.exception("load_fog_knowledge: fog_knowledge.json 読み込み失敗")
        return []

    if isinstance(data, dict):
        return data.get("fog_knowledge", []) or []
    if isinstance(data, list):
        return data
    return []


async def load_fog_knowledge(spot_name: str) -> list[str]:
    """指定地点に紐づくノウハウのメモ文字列一覧を、記録順(古い順)で返す。"""
    records = await _load_fog_knowledge_raw()
    matched = [
        r for r in records
        if isinstance(r, dict) and r.get("spot_name") == spot_name
    ]
    matched.sort(key=lambda r: r.get("recorded_at") or "")
    return [r.get("note", "") for r in matched if r.get("note")]


async def save_fog_knowledge(spot_name: str, note: str) -> dict:
    """
    利用者が見つけた霧のパターンを、地点別のノウハウとして fog_knowledge.json に保存する。
    以後、その地点の予測精度検証(analyze_prediction_accuracy)のレポート末尾に蓄積ノウハウとして表示される。

    Args:
        spot_name: 地点名（例: 田ノ原湿原）
        note: ノウハウの内容（自由記述。例:「5時過ぎから雨→低層雲→霧が発生するパターンが多い」）
    """
    spots = await resolve_location(spot_name)
    resolved_name = spots[0]["name"] if spots else spot_name

    record = {
        "spot_name": resolved_name,
        "note": note,
        "recorded_at": _jst_now().isoformat(),
    }

    if FOG_KNOWLEDGE_FILE_ID:
        try:
            await append_to_json_list(FOG_KNOWLEDGE_FILE_ID, record)
        except Exception:
            logger.exception(f"save_fog_knowledge: 保存失敗 spot={resolved_name}")
            return {
                "status": "error",
                "message": "ノウハウを保存できませんでした。時間をおいてもう一度お試しください。",
            }

    return {"status": "ok", "saved": record}
