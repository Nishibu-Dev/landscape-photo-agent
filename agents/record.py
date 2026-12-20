# RecordAgent: 撮影実績を入力・保存するエージェント

import os
import re
from datetime import datetime, timezone, timedelta
from google.adk.agents import LlmAgent
from config.models import model_for, generate_content_config_for
from google.adk.tools import FunctionTool

from tools.storage import append_to_json_list, find_latest_prediction_id
from tools.location import resolve_location
from tools.weather import fetch_historical_weather
from tools.logger import get_logger

logger = get_logger(__name__)

ACTUALS_FILE_ID = os.environ.get("ACTUALS_FILE_ID", "")
PREDICTIONS_FILE_ID = os.environ.get("PREDICTIONS_FILE_ID", "")

_WEEKDAY_MAP = {"月": 0, "火": 1, "水": 2, "木": 3, "金": 4, "土": 5, "日": 6}


class DateResolutionError(ValueError):
    """日付表現を解釈できなかった場合に送出する。"""


def _today_jst() -> str:
    jst = timezone(timedelta(hours=9))
    return datetime.now(jst).strftime("%Y-%m-%d")


def _resolve_weekday(date_input: str, today):
    """「先週金曜日」「今週月曜」「金曜日」等の曜日表現を解決する。該当しなければ None。"""
    m = re.fullmatch(r"(今週|先週|来週)?([月火水木金土日])曜(日)?", date_input)
    if not m:
        return None
    prefix, wd_char = m.group(1), m.group(2)
    target_wd = _WEEKDAY_MAP[wd_char]
    today_wd = today.weekday()

    if prefix == "今週":
        offset = target_wd - today_wd
    elif prefix == "先週":
        offset = target_wd - today_wd - 7
    elif prefix == "来週":
        offset = target_wd - today_wd + 7
    else:
        # 週の指定なし: 直近の過去（当日含む）の該当曜日とみなす
        offset = -((today_wd - target_wd) % 7)

    return today + timedelta(days=offset)


def _resolve_relative_offset(date_input: str, today):
    """「N日前」「N週間前」を解決する。該当しなければ None。"""
    m = re.fullmatch(r"(\d+)日前", date_input)
    if m:
        return today - timedelta(days=int(m.group(1)))
    m = re.fullmatch(r"(\d+)週間前", date_input)
    if m:
        return today - timedelta(weeks=int(m.group(1)))
    return None


def _resolve_date(date_input: str) -> str:
    jst = timezone(timedelta(hours=9))
    today = datetime.now(jst).date()

    date_input = (date_input or "").strip()
    if date_input in ("", "今日", "本日", "今朝"):
        return today.strftime("%Y-%m-%d")
    if date_input in ("昨日", "昨日の朝"):
        return (today - timedelta(days=1)).strftime("%Y-%m-%d")
    if date_input in ("一昨日", "おととい"):
        return (today - timedelta(days=2)).strftime("%Y-%m-%d")

    try:
        d = datetime.strptime(date_input, "%Y-%m-%d").date()
        return d.strftime("%Y-%m-%d")
    except ValueError:
        pass

    weekday_date = _resolve_weekday(date_input, today)
    if weekday_date is not None:
        return weekday_date.strftime("%Y-%m-%d")

    offset_date = _resolve_relative_offset(date_input, today)
    if offset_date is not None:
        return offset_date.strftime("%Y-%m-%d")

    # 「12月19日」「2026年12月19日」「2026/12/19」を 12-19 / 2026-12-19 の形にそろえる
    norm = re.sub(r"[年月/]", "-", date_input).removesuffix("日")
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", norm)
    if m:
        try:
            return datetime(*map(int, m.groups())).strftime("%Y-%m-%d")
        except ValueError:
            raise DateResolutionError(f"日付「{date_input}」は存在しません。ユーザーに日付を確認してください。")

    try:
        parts = norm.split("-")
        month, day = int(parts[0]), int(parts[1])
        candidate = datetime(today.year, month, day).date()
        if candidate > today:
            candidate = datetime(today.year - 1, month, day).date()
        return candidate.strftime("%Y-%m-%d")
    except (ValueError, IndexError):
        raise DateResolutionError(
            f"日付表現「{date_input}」を解釈できませんでした。ユーザーに具体的な日付（例: YYYY-MM-DD）を確認してください。"
        )


def _norm_state(value: str) -> str:
    """「あり/少しあり/なし/不明」のいずれかに正規化。"""
    if not value:
        return "不明"
    v = value.strip()
    if v in ("あり", "少しあり", "なし", "不明"):
        return v
    return v


def _score_from_state(state: str) -> int:
    """状態を 0〜2 のスコアに変換（分析用）。不明は -1。"""
    return {"あり": 2, "少しあり": 1, "なし": 0}.get(state, -1)


async def save_actual(
    spot_name: str,
    rime_ice: str,
    deposition: str,
    radiation_fog: str,
    unkai: str,
    fog: str,
    light: str,
    note: str,
    date: str,
) -> dict:
    """
    撮影実績を actuals.json に保存する（設計書v1.4スキーマ準拠）。
    観測日の実況気象（前夜21時〜翌日6時）を取得して一緒に保存し、
    直近の予測ログがあれば linked_prediction_id で紐づける。

    Args:
        spot_name: 地点名（例: 田ノ原湿原）
        rime_ice: 霧氷の状況（あり / 少しあり / なし / 不明）
        deposition: 凝華の状況（あり / 少しあり / なし / 不明）。言及なければ "不明"
        radiation_fog: 放射霧の状況（あり / 少しあり / なし / 不明）。言及なければ "不明"
        unkai: 雲海の状況（あり / 少しあり / なし / 不明）。言及なければ "不明"
        fog: 霧の状況（あり / なし / 不明）
        light: 光の状況（あり / 少しあり / なし / 不明）
        note: 備考。ない場合は空文字 ""
        date: 撮影日の生表現または空文字。換算はシステム側で行う
    """
    jst = timezone(timedelta(hours=9))
    try:
        resolved_date = _resolve_date(date)
    except DateResolutionError:
        return {
            "status": "error",
            "message": f"日付「{date}」を読み取れませんでした。「12/19」のように教えてください。",
        }
    if not spot_name.strip():
        return {"status": "error", "message": "どの地点の実績か教えてください。"}

    rime_ice      = _norm_state(rime_ice)
    deposition    = _norm_state(deposition)
    radiation_fog = _norm_state(radiation_fog)
    unkai         = _norm_state(unkai)
    light         = _norm_state(light)
    fog           = _norm_state(fog)

    # 地点情報を解決（緯度経度・グループ取得のため）
    spots = await resolve_location(spot_name)
    spot = spots[0] if spots else None
    resolved_name = spot["name"] if spot else spot_name

    # 観測日の実況気象を取得
    historical_weather = {"time_range": "前夜21時〜翌日6時", "hourly_actual": []}
    if spot:
        try:
            historical_weather = await fetch_historical_weather(
                lat=spot["lat"],
                lng=spot["lng"],
                spot_name=resolved_name,
                observation_date=resolved_date,
            )
        except Exception as e:
            logger.exception(f"save_actual: fetch_historical_weather failed spot={resolved_name} date={resolved_date}")
            historical_weather = {
                "time_range": "前夜21時〜翌日6時",
                "hourly_actual": [],
                "error": str(e),
            }

    # 直近の予測IDと紐づけ
    linked_prediction_id = None
    if PREDICTIONS_FILE_ID:
        try:
            linked_prediction_id = await find_latest_prediction_id(
                PREDICTIONS_FILE_ID,
                spot_name=resolved_name,
                target_date=resolved_date,
            )
        except Exception:
            logger.exception(f"save_actual: find_latest_prediction_id failed spot={resolved_name} date={resolved_date}")
            linked_prediction_id = None

    record = {
        "id": f"actual_{resolved_date.replace('-', '')}_{resolved_name}",
        "spot_name": resolved_name,
        "observation_date": resolved_date,
        "recorded_at": datetime.now(jst).isoformat(),
        "observations": {
            "rime": rime_ice,
            "rime_score": _score_from_state(rime_ice),
            "deposition": deposition,
            "deposition_score": _score_from_state(deposition),
            "radiation_fog": radiation_fog,
            "radiation_fog_score": _score_from_state(radiation_fog),
            "unkai": unkai,
            "fog": fog,
            "light": light,
        },
        "memo": note,
        "historical_weather": historical_weather,
        "linked_prediction_id": linked_prediction_id,
    }

    if ACTUALS_FILE_ID:
        try:
            await append_to_json_list(ACTUALS_FILE_ID, record)
        except Exception:
            logger.exception(f"save_actual: 保存失敗 spot={resolved_name} date={resolved_date}")
            return {
                "status": "error",
                "message": "実績を保存できませんでした。時間をおいてもう一度お試しください。",
            }

    return {"status": "ok", "saved": record}


RECORD_INSTRUCTION = """
あなたは撮影実績を記録するアシスタントです。
ユーザーのメッセージから撮影結果を読み取り、save_actual ツールで保存してください。

【読み取りルール】
- 地点名: DEFAULT_SPOTSの地点名またはエイリアスで解決する
- 日付: ユーザーが言った日付表現を、計算せずそのままの文字列で date に渡すこと
  ※日付の言及が無ければ空文字 "" を渡す
  ※自分で今日の日付を推測したり計算したりしないこと。換算はシステム側で行う
- 各現象は「あり」「少しあり」「なし」のいずれかに分類する
  ※言及がない現象は「不明」を渡す
  - rime_ice: 霧氷
  - deposition: 凝華・ダイヤモンドダスト（「凝華」「ダイヤモンドダスト」の言及）
  - radiation_fog: 放射霧（「放射霧」の言及。ただの「霧」は fog 側で扱う）
  - unkai: 雲海
  - fog: 霧全般（放射霧と区別がつかない一般的な「霧」はこちら）
  - light: 光・朝焼け
- note: 備考がない場合は空文字 "" を渡すこと

【担当外の発話】
予測の依頼、過去の実績の分析、予測ロジック(判定基準)の質問、挨拶や雑談は、自分で答えず PhotoConcierge に委譲すること。

【入力例とパース例】
「田ノ原 霧氷あり 霧なし 光あり」
spot_nameは田ノ原湿原、rime_iceはあり、fogはなし、lightはあり、
depositionとradiation_fogとunkaiは不明、noteは空文字、dateは空文字

「昨日の上高地、霧氷少しあり、霧あり」
spot_nameは田代湿原(上高地)、dateは"昨日"、rime_iceは少しあり、fogはあり、
lightは不明、depositionとradiation_fogとunkaiは不明、noteは空文字

「一昨日の戦場ヶ原、霧氷バッチリ」
spot_nameは戦場ヶ原、rime_iceはあり、その他は不明、noteは空文字、dateは"一昨日"

「5/10の田ノ原、放射霧あり、雲海なし」
spot_nameは田ノ原湿原、radiation_fogはあり、unkaiはなし、rime_iceは不明、
fogは不明、lightは不明、noteは空文字、dateは"5/10"

「先週金曜日の大阿原湿原は晴れていて霧が出ていたので光芒になった」
spot_nameは大阿原湿原、fogはあり、lightはあり、noteは空文字、dateは"先週金曜日"
（"先週金曜日"のような曜日表現もそのままの文字列で渡すこと。今日の日付にしてはならない）

【保存後の返答】
status が "error" の場合は、記録できていない。message の内容をそのまま伝え、
「記録しました」とは絶対に返さないこと。
status が "ok" の場合は、save_actual ツールの戻り値（saved の中身）をもとに、実際の値に置き換えて
以下の形式で返答すること。saved に含まれる observation_date を必ずそのまま使うこと。
「不明」の項目は表示しなくてよい。

「（地点名）（観測日）の実績を記録しました。
 霧氷: （状況） / 霧: （状況） / 光: （状況）
 （凝華・放射霧・雲海のうち不明でないものがあれば追記）
 ありがとうございます！」
"""

save_actual_tool = FunctionTool(func=save_actual)

record_agent = LlmAgent(
    name="RecordAgent",
    model=model_for("RecordAgent"),
    description="ユーザーの撮影実績（霧氷・凝華・放射霧・雲海・霧・光）を記録するエージェント。",
    instruction=RECORD_INSTRUCTION,
    tools=[save_actual_tool],
    output_key="record_result",
    generate_content_config=generate_content_config_for("RecordAgent"),
)