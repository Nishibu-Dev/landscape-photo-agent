# 実績分析で「今の予測ルール」として検証する条件
#
# agents/forecast.py の instruction にある判定条件を、プログラムで計算できる形にしたもの。
# 予測そのものは instruction の文章で行われるため、ルールを変えるときは両方を揃えること。

from config.spots import get_spot_attributes

# 条件が何時間続けば「出る」と判定するか。instruction に継続時間の決まりは無く、検証用の仮の値。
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

RIME_COMMON = {"temp": -1, "t_td": 1.5}
# 凝華は霧氷の一種として扱う。「快晴」は下層雲20%以下とみなす。
RIME_DEPOSITION = {"temp": -10, "wind": 2, "cloud_low": 20}
RIME_TANOHARA = {"temp": -10, "wind": 2, "cloud_low": 20}
RIME_KAMIKOCHI = {"temp": -10, "wind": 2, "dew_point": -15}


def get_rule(
    spot_name: str, phenomenon: str, pattern: str | None = None, tags: list[str] | None = None
) -> dict:
    """
    地点・現象の判定ルールを返す。pattern と tags は未登録地点の自動分類の結果を渡す。

    alternatives のいずれか1つの条件セットを、同じ時刻にすべて満たす状態が
    min_hours 時間以上続けば「出る」とみなす。
    """
    if phenomenon == "霧氷":
        if spot_name == "田代湿原(上高地)":
            alternatives = [("上高地ルール", RIME_KAMIKOCHI)]
        elif spot_name == "田ノ原湿原":
            alternatives = [("一般ルール", RIME_COMMON), ("田ノ原ルール", RIME_TANOHARA)]
        else:
            alternatives = [("一般ルール", RIME_COMMON), ("凝華ルール", RIME_DEPOSITION)]
    else:
        attributes = get_spot_attributes(spot_name) or {"pattern": pattern, "tags": tags}
        if RIDGE_TAGS & set(attributes["tags"] or []):
            alternatives = [("尾根ルール", FOG_RIDGE)]
        else:
            alternatives = [("一般ルール", FOG_BY_PATTERN.get(attributes["pattern"], FOG_COMMON))]
    return {
        "alternatives": [{"name": name, "conditions": dict(c)} for name, c in alternatives],
        "min_hours": MIN_RUN_HOURS,
    }
