# tests/test_analysis.py
# tools/analysis.py の純粋関数テスト
#
# _classify_fog はユーザー入力の霧判定ロジックの根幹。
# ここがズレると分析レポート全体が狂うため、境界値を網羅する。

import asyncio

import tools.analysis as analysis
from config.rules import get_rule
from tools.analysis import (
    _NightRecord,
    _build_report,
    _classify_fog,
    _classify_rime,
    _find_prediction,
    _fmt_stat,
    _mmdd,
    _in_night_analysis_window,
    _parse_phenomena,
)


# =============================================
# _classify_fog
# =============================================

class TestClassifyFog:
    """霧あり/霧なし/除外(None) の分類ロジック"""

    def test_radiation_fog_ari(self):
        assert _classify_fog({"radiation_fog": "あり"}) == "霧あり"

    def test_radiation_fog_sukoshi(self):
        assert _classify_fog({"radiation_fog": "少しあり"}) == "霧あり"

    def test_radiation_fog_nashi(self):
        assert _classify_fog({"radiation_fog": "なし"}) == "霧なし"

    def test_radiation_fog_unknown_falls_through_to_fog(self):
        """radiation_fog=不明 → fog フィールドにフォールバック"""
        assert _classify_fog({"radiation_fog": "不明", "fog": "あり"}) == "霧あり"
        assert _classify_fog({"radiation_fog": "不明", "fog": "なし"}) == "霧なし"

    def test_both_unknown_returns_none(self):
        """両方「不明」→ 分析対象から除外 (None)"""
        assert _classify_fog({"radiation_fog": "不明", "fog": "不明"}) is None

    def test_radiation_fog_missing_falls_through(self):
        """radiation_fog キーが無い → fog にフォールバック"""
        assert _classify_fog({"fog": "あり"}) == "霧あり"
        assert _classify_fog({"fog": "なし"}) == "霧なし"

    def test_empty_observations(self):
        assert _classify_fog({}) is None

    def test_fog_sukoshi(self):
        assert _classify_fog({"fog": "少しあり"}) == "霧あり"

    def test_radiation_fog_takes_priority(self):
        """radiation_fog が確定値なら fog は見ない"""
        assert _classify_fog({"radiation_fog": "なし", "fog": "あり"}) == "霧なし"


# =============================================
# _mmdd
# =============================================

class TestMmdd:
    def test_normal(self):
        assert _mmdd("2026-01-15") == "01-15"

    def test_invalid(self):
        assert _mmdd("invalid") == "invalid"


# =============================================
# _in_night_analysis_window
# =============================================

class TestInNightAnalysisWindow:
    """分析対象は 0時〜6時 の7時点"""

    def test_midnight(self):
        assert _in_night_analysis_window({"time": "2026-01-16T00:00"}) is True

    def test_6am(self):
        assert _in_night_analysis_window({"time": "2026-01-16T06:00"}) is True

    def test_7am_excluded(self):
        assert _in_night_analysis_window({"time": "2026-01-16T07:00"}) is False

    def test_21pm_excluded(self):
        """前夜21時は hourly には含まれるが分析集計からは除外"""
        assert _in_night_analysis_window({"time": "2026-01-15T21:00"}) is False

    def test_invalid_time(self):
        assert _in_night_analysis_window({"time": ""}) is False
        assert _in_night_analysis_window({}) is False


# =============================================
# 霧氷の分析
# =============================================

def _night(date, observations, phenomenon="霧氷", temps=(-5.0,) * 7, t_tds=(1.0,) * 7, memo=""):
    hourly = [
        {
            "time": f"{date}T{h:02d}:00", "temp": t, "dew_point": t - d, "humidity": 92,
            "wind_raw": 10, "wind_adjusted": 9.9,  # 旧基準で保存された値
            "cloud_low": 5, "cloud_mid": 10, "cloud_high": 20,
        }
        for h, (t, d) in enumerate(zip(temps, t_tds))
    ]
    actual = {
        "spot_name": "踊場湿原", "observation_date": date,
        "observations": observations, "memo": memo,
    }
    return _NightRecord(actual, {"weather_data": {"hourly": hourly}}, phenomenon)


class TestClassifyRime:
    def test_states(self):
        assert _classify_rime({"rime": "あり"}) == "霧氷あり"
        assert _classify_rime({"rime": "少しあり"}) == "霧氷あり"
        assert _classify_rime({"rime": "なし"}) == "霧氷なし"
        assert _classify_rime({"rime": "不明"}) is None
        assert _classify_rime({}) is None

    def test_independent_of_fog(self):
        assert _classify_rime({"rime": "あり", "fog": "なし"}) == "霧氷あり"

    def test_deposition_is_a_kind_of_rime(self):
        assert _classify_rime({"rime": "不明", "deposition": "あり"}) == "霧氷あり"
        assert _classify_rime({"rime": "なし", "deposition": "少しあり"}) == "霧氷あり"
        assert _classify_rime({"rime": "不明", "deposition": "なし"}) is None

    def test_fog_is_not_used(self):
        assert _classify_rime({"fog": "あり"}) is None


class TestRimeReport:
    def test_both_counts_same_hour_only(self):
        """両方達成は、同じ時刻に気温とT-Tdを満たした時間だけ数える（境界値を含む）"""
        n = _night(
            "2026-01-18", {"rime": "あり"},
            temps=(-1.0, -1.0, -5.0, -5.0, 0.0, 0.0, 0.0),
            t_tds=(1.5, 1.6, 1.0, 3.0, 1.0, 1.0, 3.0),
        )
        lines = n.summary_lines(get_rule("踊場湿原", "霧氷"), show_precip=False)
        assert lines[0] == "01-18  一般ルール 気温：4h T-Td：4h 両方達成：2h"

    def test_report(self):
        report = _build_report("踊場湿原", [
            _night("2025-12-21", {"rime": "あり"}),
            _night("2026-01-18", {"rime": "少しあり"}, memo="着氷"),
            _night("2026-01-14", {"rime": "なし"}),
        ], [], "霧氷")
        assert "【気温(℃)】" in report
        assert "・01-18: 着氷" in report
        assert "蓄積ノウハウ" not in report
        # 年をまたいでも新しい順
        assert report.index("01-18") < report.index("12-21")

    def test_wind_is_recalculated_without_mention(self):
        """旧基準の保存値ではなく 10km/h ÷ 3.6 × 0.7 を表示し、補正には触れない"""
        for phenomenon, obs in (("霧", {"fog": "あり"}), ("霧氷", {"rime": "あり"})):
            report = _build_report("踊場湿原", [_night("2026-01-18", obs, phenomenon)], [], phenomenon)
            assert "【風速(m/s)】" in report
            assert "avg:1.9 min:1.9 max:1.9" in report
            assert "9.9" not in report
            assert "補正" not in report

    def test_no_negative_zero(self):
        assert _fmt_stat([-0.04], 1) == "avg:0.0 min:0.0 max:0.0"


class TestParsePhenomena:
    def test_specified(self):
        assert _parse_phenomena("霧") == ["霧"]
        assert _parse_phenomena("放射霧") == ["霧"]
        assert _parse_phenomena("霧氷") == ["霧氷"]
        assert _parse_phenomena("両方") == ["霧", "霧氷"]
        assert _parse_phenomena("霧氷と霧") == ["霧", "霧氷"]

    def test_unspecified(self):
        assert _parse_phenomena("") == []
        assert _parse_phenomena(None) == []


class TestAnalyzePhenomenon:
    def test_selects_phenomenon(self, monkeypatch):
        n = _night("2026-01-18", {"rime": "あり"})
        actual = {
            "observation_date": "2026-01-18", "linked_prediction_id": "p1",
            "observations": {"rime": "あり", "fog": "なし"},
        }

        async def spots(_):
            return [{"name": "踊場湿原"}]

        async def actuals(_):
            return [actual]

        async def predictions(_):
            return {"p1": {"target_date": "2026-01-18", "weather_data": {"hourly": n.hourly}}}

        async def knowledge(_):
            return ["霧のメモ"]

        monkeypatch.setattr(analysis, "resolve_location", spots)
        monkeypatch.setattr(analysis, "_load_actuals", actuals)
        monkeypatch.setattr(analysis, "_load_predictions_by_id", predictions)
        monkeypatch.setattr(analysis, "load_fog_knowledge", knowledge)

        rime = asyncio.run(analysis.analyze_prediction_accuracy("踊場", "霧氷"))
        assert rime["phenomena"] == ["霧氷"]
        assert "霧氷あり\n01-18" in rime["report_text"]

        unspecified = asyncio.run(analysis.analyze_prediction_accuracy("踊場"))
        assert unspecified["status"] == "need_phenomenon"
        assert "霧ですか？霧氷ですか？それとも両方ですか？" in unspecified["message"]
        assert "report_text" not in unspecified

        both = asyncio.run(analysis.analyze_prediction_accuracy("踊場", "両方"))["report_text"]
        assert both.index("霧の予報値との比較分析") < both.index("霧氷の予報値との比較分析")

        fog = asyncio.run(analysis.analyze_prediction_accuracy("踊場", "霧"))
        assert fog["phenomena"] == ["霧"]
        assert "霧なし\n01-18" in fog["report_text"]
        assert "・霧のメモ" in fog["report_text"]


# =============================================
# 撮影日の予測が無い実績
# =============================================

class TestNoPrediction:
    def test_other_day_is_not_used(self):
        preds = {"p1": {"id": "p1", "target_date": "2026-01-10"}}
        actual = {"observation_date": "2026-01-18", "linked_prediction_id": "p1"}
        assert _find_prediction(actual, preds) is None

    def test_finds_latest_same_day_when_link_is_missing_or_wrong(self):
        preds = {
            "p1": {"id": "p1", "target_date": "2026-01-10"},
            "p2": {"id": "p2", "target_date": "2026-01-18", "predicted_at": "2026-01-17T18:00"},
            "p3": {"id": "p3", "target_date": "2026-01-18", "predicted_at": "2026-01-17T21:00"},
        }
        for link in (None, "p1"):
            actual = {"observation_date": "2026-01-18", "linked_prediction_id": link}
            assert _find_prediction(actual, preds)["id"] == "p3"

    def test_shown_in_summary_and_every_section(self):
        for phenomenon, obs in (("霧", {"fog": "あり"}), ("霧氷", {"rime": "あり"})):
            missing = _NightRecord(
                {"observation_date": "2026-01-18", "observations": obs}, None, phenomenon)
            report = _build_report("踊場湿原", [missing], [], phenomenon)
            assert "01-18  予測なし" in report
            sections = report.count("(%)】") + report.count("(℃)】") + report.count("(m/s)】")
            assert report.count("01-18 予測なし") == sections

    def _analyze(self, monkeypatch, predictions):
        async def spots(_):
            return [{"name": "踊場湿原"}]

        async def actuals(_):
            return [{"observation_date": "2026-01-18", "observations": {"rime": "あり"}}]

        async def load(_):
            return predictions

        monkeypatch.setattr(analysis, "resolve_location", spots)
        monkeypatch.setattr(analysis, "_load_actuals", actuals)
        monkeypatch.setattr(analysis, "_load_predictions_by_id", load)
        return asyncio.run(analysis.analyze_prediction_accuracy("踊場", "霧氷"))

    def test_report_is_returned_without_any_prediction(self, monkeypatch):
        result = self._analyze(monkeypatch, {})
        assert result["status"] == "ok"
        assert "予測なし" in result["report_text"]

    def test_load_failure_is_not_reported_as_no_prediction(self, monkeypatch):
        result = self._analyze(monkeypatch, None)
        assert result["status"] == "no_data"
        assert "読み込めなかった" in result["message"]

    def test_record_does_not_link_other_day(self, monkeypatch):
        import tools.storage as storage

        async def read(_):
            return {"predictions": [{"id": "p1", "spot_name": "踊場湿原", "target_date": "2026-01-10"}]}

        monkeypatch.setattr(storage, "read_json", read)
        find = storage.find_latest_prediction_id
        assert asyncio.run(find("f", "踊場湿原", "2026-01-18")) is None
        assert asyncio.run(find("f", "踊場湿原", "2026-01-10")) == "p1"

    def test_both_reports_missing_side(self, monkeypatch):
        """両方の指定で片方の記録しか無い場合、ある方を出し、無い方は無いと伝える"""
        self._analyze(monkeypatch, {})
        result = asyncio.run(analysis.analyze_prediction_accuracy("踊場", "両方"))
        assert result["status"] == "ok"
        assert result["phenomena"] == ["霧氷"]
        assert "霧のあり/なしが記録されたものがまだありません" in result["report_text"]
        assert "霧氷の予報値との比較分析" in result["report_text"]

    def test_no_records_is_told_before_asking(self, monkeypatch):
        self._analyze(monkeypatch, {})

        async def empty(_):
            return []

        monkeypatch.setattr(analysis, "_load_actuals", empty)
        result = asyncio.run(analysis.analyze_prediction_accuracy("踊場"))
        assert result["status"] == "no_data"


class TestSummaryUsesSpotRule:
    def _report(self, spot, phenomenon):
        return _build_report(spot, [_night("2026-01-18", {"fog": "あり", "rime": "あり"}, phenomenon)], [], phenomenon)

    def test_fog_threshold_follows_pattern(self):
        assert "条件: T-Td2℃以下 / 湿度90%以上 / 風速1.5m/s以下" in self._report("踊場湿原", "霧")
        assert "条件: T-Td1℃以下 / 湿度95%以上 / 風速1.5m/s以下" in self._report("大阿原湿原", "霧")
        assert "条件: T-Td1.5℃以下 / 湿度90%以上 / 風速1.5m/s以下" in self._report("田代湿原(上高地)", "霧")

    def test_ridge_uses_gas_condition(self):
        report = self._report("美ヶ原高原", "霧")
        assert "条件: 下層雲90%以上" in report
        assert "01-18  下層雲：0h" in report

    def test_kamikochi_rime_ignores_humidity(self):
        assert "条件: 気温-10℃以下 / 風速2m/s以下 / 露点-15℃以下\n※" in self._report("田代湿原(上高地)", "霧氷")
