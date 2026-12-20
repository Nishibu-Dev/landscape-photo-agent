# 実績分析で「今の予測ルール」として検証する条件
#
# 霧: agents/forecast.py の instruction にある判定条件を、プログラムで計算できる形にしたもの。
#     予測そのものは instruction の文章で行われるため、ルールを変えるときは両方を揃えること。
# 霧氷: 予測で実際に使う判定(tools/weather.py の judge_rime)の閾値をそのまま読む。ここには書かない。

from config.spots import RIME_TYPE_DEFAULT, get_rime_type, get_spot_attributes
from tools.weather import rime_limits

# 霧の条件が何時間続けば「出る」と判定するか。instruction に継続時間の決まりは無く、検証用の仮の値。
MIN_RUN_HOURS = 3

# あり・なしのそれぞれでこの件数を下回ると、サンプル不足の注意書きを付ける。
MIN_SAMPLES = 5

FOG_COMMON = {"t_td": 1.5, "humidity": 90, "wind": 1.5}
FOG_BY_PATTERN = {
    "A": {"t_td": 2, "humidity": 90, "wind": 1.5},
    "B": {"t_td": 2, "humidity": 90, "wind": 1.5},
    "C": {"t_td": 1, "humidity": 95, "wind": 1.5},
}
# 尾根沿い(稜線上・峠)の「霧」は、予測ではガス(雲中)にあたる。instruction の目安「下層雲90%以上」を使う。
FOG_RIDGE = {"cloud_low_min": 90}
RIDGE_TAGS = {"稜線上", "峠"}


def get_rule(
    spot_name: str,
    phenomenon: str,
    pattern: str | None = None,
    tags: list[str] | None = None,
    rime_type: str | None = None,
) -> dict:
    """
    地点・現象の判定ルールを返す。pattern / tags / rime_type は未登録地点の場合だけ使う。

    conditions: 同じ時刻にすべて満たすべき条件
    min_hours: 続いてほしい時間。霧はこの時間以上続けば「出る」、霧氷は判定Aの条件になる
    rime_type: 霧氷タイプ。霧では None
    """
    attributes = get_spot_attributes(spot_name)
    if phenomenon == "霧氷":
        resolved = get_rime_type(spot_name) if attributes else (rime_type or RIME_TYPE_DEFAULT)
        conditions = rime_limits(resolved)
        return {"conditions": conditions, "min_hours": conditions.pop("long_run"), "rime_type": resolved}

    attributes = attributes or {"pattern": pattern, "tags": tags}
    if RIDGE_TAGS & set(attributes["tags"] or []):
        conditions = dict(FOG_RIDGE)
    else:
        conditions = dict(FOG_BY_PATTERN.get(attributes["pattern"], FOG_COMMON))
    return {"conditions": conditions, "min_hours": MIN_RUN_HOURS, "rime_type": None}
