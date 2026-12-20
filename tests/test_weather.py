# tests/test_weather.py
# tools/weather.py の純粋関数テスト

import asyncio
from datetime import datetime

from tools.weather import (
    _normalize_offset,
    _REQUIRED_HOURLY_KEYS,
    _is_complete,
    _build_target_times,
    _sum_prev_day_precip,
    _get_elev_registered,
)


# =============================================
# _build_target_times
# =============================================

class TestBuildTargetTimes:
    def test_structure(self):
        times = _build_target_times("2026-01-15")
        # 前夜21,22,23時 + 翌日0,1,2,3,4,5,6時 = 10時間
        assert len(times) == 10

    def test_evening_hours(self):
        times = _build_target_times("2026-01-15")
        assert times[0] == "2026-01-15T21:00"
        assert times[1] == "2026-01-15T22:00"
        assert times[2] == "2026-01-15T23:00"

    def test_morning_hours(self):
        times = _build_target_times("2026-01-15")
        assert times[3] == "2026-01-16T00:00"
        assert times[9] == "2026-01-16T06:00"

    def test_date_boundary(self):
        """日付が正しく翌日に切り替わること"""
        times = _build_target_times("2026-12-31")
        assert times[3] == "2027-01-01T00:00"


# =============================================
# _sum_prev_day_precip
# =============================================

class TestSumPrevDayPrecip:
    def test_basic(self):
        hourly = {
            "time": [
                "2026-01-15T00:00", "2026-01-15T06:00",
                "2026-01-15T12:00", "2026-01-15T20:00",
                "2026-01-15T21:00",  # 21時は対象外
            ],
            "precipitation": [1.0, 2.0, 0.5, 0.0, 3.0],
        }
        result = _sum_prev_day_precip(hourly, "2026-01-15")
        assert result == 3.5  # 1.0 + 2.0 + 0.5 + 0.0（21時の 3.0 は含まない）

    def test_no_precipitation_key(self):
        hourly = {"time": ["2026-01-15T00:00"]}
        assert _sum_prev_day_precip(hourly, "2026-01-15") == 0.0

    def test_none_values(self):
        hourly = {
            "time": ["2026-01-15T06:00"],
            "precipitation": [None],
        }
        assert _sum_prev_day_precip(hourly, "2026-01-15") == 0.0


# =============================================
# _get_elev_registered
# =============================================

class TestGetElevRegistered:
    def test_known_spot(self):
        assert _get_elev_registered("田ノ原湿原") == 1605
        assert _get_elev_registered("千畳敷カール") == 2612

    def test_unknown_spot(self):
        assert _get_elev_registered("白駒池") is None


# =============================================
# 欠測の扱い
# =============================================

class TestIsComplete:
    def test_missing_value(self):
        hourly = {k: [1.0, 1.0] for k in _REQUIRED_HOURLY_KEYS}
        hourly["wind_speed_10m"] = [1.0, None]
        assert _is_complete(hourly, 0) is True
        assert _is_complete(hourly, 1) is False


# =============================================
# 対象の朝の決定
# =============================================

def _forecast_env(monkeypatch, now):
    import tools.weather as weather

    called = []

    async def fetch(**kwargs):
        called.append(kwargs)
        return {"spot_name": kwargs["spot_name"]}

    async def save(_):
        called.append("saved")

    monkeypatch.setattr(weather, "_jst_now", lambda: now)
    monkeypatch.setattr(weather, "fetch_forecast", fetch)
    monkeypatch.setattr(weather, "_save_prediction_snapshots_bulk", save)
    monkeypatch.setattr(weather.asyncio, "sleep", _no_sleep)
    return weather, called


async def _no_sleep(_):
    return None


class TestTargetMorning:
    def test_same_morning_only_before_seven(self):
        assert _normalize_offset(0, datetime(2026, 1, 15, 1)) == 0
        assert _normalize_offset(0, datetime(2026, 1, 15, 6, 59)) == 0
        assert _normalize_offset(0, datetime(2026, 1, 15, 7)) == 1
        assert _normalize_offset(1, datetime(2026, 1, 15, 1)) == 1
        assert _normalize_offset(2, datetime(2026, 1, 15, 1)) == 2

    def test_recommend_uses_month_of_target_morning(self, monkeypatch):
        for now, offset, count in (
            (datetime(2026, 3, 31, 20), 1, 9),    # 4/1 の朝 → 霧シーズン
            (datetime(2026, 10, 31, 20), 1, 10),  # 11/1 の朝 → 霧氷シーズン
            (datetime(2026, 10, 30, 20), 2, 10),
            (datetime(2026, 11, 1, 1), 0, 10),
        ):
            weather, _ = _forecast_env(monkeypatch, now)
            assert len(asyncio.run(weather.fetch_all_forecasts("おすすめ", offset))) == count

    def test_same_morning_is_saved_but_day_after_tomorrow_is_not(self, monkeypatch):
        for offset, saved in ((0, True), (1, True), (2, False)):
            weather, called = _forecast_env(monkeypatch, datetime(2026, 1, 15, 1))
            asyncio.run(weather.fetch_all_forecasts("おすすめ", offset))
            assert ("saved" in called) is saved
