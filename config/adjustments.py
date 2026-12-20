# 風速の単位換算と、地点別の風速補正係数
#
# 風速(m/s) = Open-Meteo の値(km/h) ÷ 3.6 × 地点の係数
#
# Open-Meteo の wind_speed_10m は単位を指定しないと km/h で返る。
# 気象モデルの格子(約5km)に表れない小さな窪地ほど、実際の風は予報より弱いため
# 係数で弱める。高原・尾根・未登録の地点は補正しない(1.0)。
# 田ノ原・上高地は運用実績、それ以外は地形からの推定による仮の値。

KMH_PER_MS = 3.6

WIND_ADJUSTMENTS = {
    # 強い窪地
    "田ノ原湿原":       0.4,
    # 窪地・谷底
    "田代湿原(上高地)": 0.7,
    "踊場湿原":         0.7,
    "大阿原湿原":       0.7,
    # 広い盆地(予報にもある程度反映される)
    "戦場ヶ原":         0.9,
    "尾瀬ヶ原":         0.9,
    # 補正なし
    "菅平(菅平牧場)":   1.0,
    "カヤの平":         1.0,
    "乗鞍高原":         1.0,
    "美ヶ原高原":       1.0,
    "千畳敷カール":     1.0,
    "default":          1.0,
}


def get_wind_factor(spot_name: str) -> float:
    return WIND_ADJUSTMENTS.get(spot_name, WIND_ADJUSTMENTS["default"])


def kmh_to_ms(wind_kmh: float) -> float:
    """風速を km/h から m/s に換算する（小数1桁）。"""
    return round(wind_kmh / KMH_PER_MS, 1)


def adjust_wind(wind_kmh: float, spot_name: str) -> float:
    """Open-Meteo の風速(km/h)を、地点の係数を掛けた m/s に換算する（小数1桁）。"""
    return round(wind_kmh / KMH_PER_MS * get_wind_factor(spot_name), 1)
