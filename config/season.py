# 霧氷シーズンの区切り
#
# 霧氷を予測する時期。「おすすめ」の地点選択(tools/location.py)で使う。霧は通年で予測する。
# 変更するときは、agents/forecast.py の instruction にある季節の記述も揃えること。

RIME_SEASON_MONTHS = {11, 12, 1, 2, 3}


def is_rime_season(month: int) -> bool:
    """霧氷シーズン(11〜3月)なら True。"""
    return month in RIME_SEASON_MONTHS
