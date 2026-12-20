# tests/test_insight.py
# 考察・ルール変更の効果・管理者への提案のテスト

import asyncio
import json
from types import SimpleNamespace

import tools.analysis as analysis
from config.rules import get_rule
from tools import insight, weather
from tools.weather import judge_rime

SPOT = "乗鞍高原"        # 雲中型（気温とT-Td）
WETLAND = "踊場湿原"     # 湿原・盆地型
SPRING = "田代湿原(上高地)"  # 湧水型
RIME_RULE = get_rule(SPOT, "霧氷")


def _day(occurred, date="01-18", memo="", **values):
    """values は全時刻共通の値、または0〜6時の7個のリスト。"""
    base = {"temp": -5, "t_td": 1.0, "humidity": 92, "wind": 1.0, "cloud_low": 5}
    base.update(values)
    hourly = []
    for h in range(7):
        v = {k: x[h] if isinstance(x, list) else x for k, x in base.items()}
        known = v["temp"] is not None
        hourly.append({
            "time": f"2026-01-18T{h:02d}:00", "temp": v["temp"],
            "dew_point": v["temp"] - v["t_td"] if known else None,
            "humidity": v["humidity"], "wind_adjusted": v["wind"], "cloud_low": v["cloud_low"],
        })
    return {"date": date, "occurred": occurred, "memo": memo, "hourly": hourly,
            "points": [insight.to_point(h) for h in hourly]}


def _eleven_days():
    """今のルールで 8/11、T-Td を 2.0℃ にゆるめると 10/11 になる11日。"""
    return (
        [_day(True, t_td=1.0) for _ in range(4)]
        + [_day(True, t_td=1.9) for _ in range(2)]
        + [_day(False, t_td=4.0) for _ in range(4)]
        + [_day(False, t_td=1.0)]
    )


class TestPredicts:
    FOG = get_rule(SPOT, "霧")

    def test_fog_run_must_be_continuous(self):
        """合計4時間でも、途切れていれば連続は最長の2時間"""
        d = _day(True, t_td=[1, 1, 3, 1, 1, 3, 3])
        assert insight._length(insight._fog_run(d, self.FOG)) == 2
        assert insight._predicts(d, self.FOG) is False

    def test_missing_hour_breaks_run(self):
        d = _day(True)
        d["points"] = [p for p in d["points"] if p["hour"] != 3]
        assert insight._length(insight._fog_run(d, self.FOG)) == 3

    def test_missing_value_is_not_met(self):
        assert insight._predicts(_day(True, temp=None), RIME_RULE) is False
        assert insight._run_text(_day(True, temp=None), RIME_RULE) == "判定できず"

    def test_rime_matches_forecast_judgement(self):
        """分析の判定が、予測で使う判定と同じ結果になる"""
        days = [_day(True, temp=t, t_td=d, cloud_low=c, wind=w)
                for t in (1, -1, -5, -16) for d in (0.5, 1.9, 5) for c in (0, 15, 60) for w in (1, 3)]
        for spot in (SPOT, WETLAND, SPRING):
            rule = get_rule(spot, "霧氷")
            for d in days:
                assert insight._judge(d, rule) == judge_rime(rule["rime_type"], d["hourly"])

    def test_established_grades_match_labels(self):
        for grades, rime_type in (
            (weather.KAMIKOCHI_RIME_GRADES, weather.RIME_TYPE_SPRING),
            (weather.WETLAND_RIME_GRADES, weather.RIME_TYPE_WETLAND),
            (weather.CLOUD_RIME_GRADES, weather.RIME_TYPE_DEFAULT),
        ):
            labels = {g for g, (label, _) in grades.items() if "不成立" not in label or label.startswith("成立")}
            assert labels == set(weather.RIME_ESTABLISHED_GRADES[rime_type])

    def test_threshold_change_is_reflected(self, monkeypatch):
        monkeypatch.setattr(weather, "WETLAND_RIME_TEMP_MAX", -4.0)
        assert get_rule(WETLAND, "霧氷")["conditions"]["temp"] == -4.0

    def test_evening_hours_are_used_for_rime(self):
        """湧水型は前夜21〜23時の成立も数える（予測と同じ）"""
        d = _day(True, temp=-10, t_td=1, cloud_low=90)
        for h in range(21, 24):
            d["hourly"].insert(h - 21, {"time": f"2026-01-17T{h}:00", "temp": -10, "dew_point": -18,
                                        "humidity": 50, "wind_adjusted": 0.5, "cloud_low": 0})
        rule = get_rule(SPRING, "霧氷")
        assert insight._run_text(d, rule) == "判定B 連続3h（21時〜23時）"
        assert insight._predicts(d, rule)


class TestCause:
    def _cause(self, day, spot=SPOT, phenomenon="霧氷"):
        return insight._cause(day, get_rule(spot, phenomenon))

    def test_cloud_type(self):
        assert self._cause(_day(True, cloud_low=90)) == "雲の中タイプ"
        assert self._cause(_day(True, cloud_low=5)) == "放射冷却タイプ"
        assert self._cause(_day(True, cloud_low=50)) == "湿った空気タイプ"
        assert self._cause(_day(True, cloud_low=50, t_td=4)) == "要因ははっきりせず"
        assert self._cause(_day(False, temp=1, cloud_low=90)) == "雲で冷え込み不足"
        assert self._cause(_day(False, temp=1, cloud_low=5)) == "冷え込み不足"
        assert self._cause(_day(False, t_td=4)) == "乾燥"
        assert self._cause(_day(False)) == "条件はそろったが出ず"

    def test_spring_type(self):
        cold = dict(temp=-12, t_td=5, humidity=65, cloud_low=0)
        assert self._cause(_day(True, **cold), SPRING) == "川の蒸気タイプ"
        # T-Td が大きいことを「乾燥」の理由にしない
        assert self._cause(_day(False, temp=-9, t_td=3, cloud_low=0), SPRING) == "露点が高め"
        assert self._cause(_day(False, temp=-12, t_td=5, cloud_low=70), SPRING) == "下層雲が多い"
        assert self._cause(_day(False, **{**cold, "wind": 3}), SPRING) == "風が強い"

    def test_wetland_type(self):
        assert self._cause(_day(True, cloud_low=95, t_td=0.5), WETLAND) == "雲の中タイプ"
        assert self._cause(_day(True, cloud_low=40), WETLAND) == "湿った空気タイプ"
        assert self._cause(_day(False, cloud_low=0), WETLAND) == "下層雲が少ない"
        assert self._cause(_day(False, cloud_low=40, t_td=5), WETLAND) == "乾燥"
        assert self._cause(_day(False, cloud_low=40, wind=4), WETLAND) == "風が強い"

    def test_wetland_drying_night(self):
        d = _day(False, cloud_low=40, t_td=[1, 4, 4, 1, 1, 4, 4])
        assert insight._run_text(d, get_rule(WETLAND, "霧氷")) == "判定C 連続2h（3時〜4時）・乾いていくため格下げ"
        assert self._cause(d, WETLAND) == "乾燥"

    def test_deposition_weather_is_not_used(self):
        """凝華の条件(-10℃以下・弱風・快晴)だけでは「出る」と判定しない"""
        for spot in (SPOT, "田ノ原湿原"):
            assert not insight._predicts(_day(True, temp=-12, t_td=5, cloud_low=0), get_rule(spot, "霧氷"))

    def test_cloud_is_not_blamed_where_rime_needs_cloud(self):
        assert self._cause(_day(False, temp=-1, cloud_low=90), WETLAND) == "冷え込み不足"

    def test_commentary_cloud_note_follows_type(self, monkeypatch):
        prompts = []

        async def generate(prompt):
            prompts.append(prompt)
            return ""

        monkeypatch.setattr(insight, "_generate", generate)
        for spot, phenomenon in ((SPRING, "霧氷"), (WETLAND, "霧氷"), (SPOT, "霧氷"), (SPOT, "霧")):
            rule = get_rule(spot, phenomenon)
            asyncio.run(insight.write_commentary([_day(True)], rule, phenomenon, spot))
            assert insight.CLOUD_NOTES[rule["rime_type"]] in prompts[-1]
            assert "{cloud_note}" not in prompts[-1]
        assert len(set(prompts)) == 4

    def test_ridge_fog_is_same_as_other_spots(self):
        assert get_rule("美ヶ原高原", "霧") == get_rule("乗鞍高原", "霧")
        assert self._cause(_day(True, cloud_low=95), "美ヶ原高原", "霧") == "雲の中タイプ"

    def test_unregistered_spot(self):
        assert get_rule("未登録の山", "霧", None) == get_rule("美ヶ原高原", "霧")
        assert get_rule("未登録の湿原", "霧氷", rime_type="湿原・盆地型") == get_rule(WETLAND, "霧氷")

    def test_fog(self):
        assert self._cause(_day(True, temp=10), phenomenon="霧") == "放射冷却タイプ"
        assert self._cause(_day(False, temp=10, t_td=4, cloud_low=90), phenomenon="霧") == "雲で冷え込み不足"
        assert self._cause(_day(False, temp=10, t_td=4), phenomenon="霧") == "乾燥"
        assert self._cause(_day(False, temp=10, wind=3), phenomenon="霧") == "風が強い"


class TestRuleChange:
    def test_suggests_smallest_improving_change(self):
        change = insight.suggest_change(_eleven_days(), RIME_RULE)
        assert insight.describe_change(RIME_RULE, change) == "T-Td 1.5℃以下 → 2℃以下"

    def test_change_report(self):
        days = _eleven_days()
        change = insight.suggest_change(days, RIME_RULE)
        report = insight.build_change_report(days, RIME_RULE, change, "霧氷", SPOT)
        assert "全体の的中率\n 変更前 73%（11日中8日）\n 変更後 91%（11日中10日）" in report
        assert "本当に出た割合\n 変更前 80%（5日中4日）\n 変更後 86%（7日中6日）" in report
        assert "見逃さなかった割合\n 変更前 67%（6日中4日）\n 変更後 100%（6日中6日）" in report
        assert "次の撮影日での的中率の目安" in report
        assert "サンプル数" not in report

    def test_user_value_has_no_future_estimate(self):
        change = insight.parse_change(RIME_RULE, "T-Td", "0.5")
        report = insight.build_change_report(_eleven_days(), RIME_RULE, change, "霧氷", SPOT)
        assert "次の撮影日" not in report
        assert "的中率が下がります" in report
        assert "「出る」と判定した日なし" in report

    def test_no_suggestion_with_one_side_only(self):
        assert insight.suggest_change([_day(True, t_td=1.9)] * 5, RIME_RULE) is None

    def test_original_rule_is_not_modified(self):
        insight.suggest_change(_eleven_days(), RIME_RULE)
        assert RIME_RULE == get_rule(SPOT, "霧氷")

    def test_cross_validation_detects_lucky_fit(self):
        """1日だけに合わせた変更は、その日を除くと選ばれないため当たらない"""
        days = [_day(True)] * 5 + [_day(True, t_td=1.9)] + [_day(False, t_td=4)] * 5
        assert insight._correct(insight.evaluate(days, RIME_RULE)) == 10
        assert insight.cross_validate(days, RIME_RULE) == 10
        assert "たまたま" in insight.build_hint(days, RIME_RULE)[0]


class TestParseChange:
    def _parse(self, condition, value, spot=SPOT):
        return insight.parse_change(get_rule(spot, "霧氷"), condition, value)

    def test_names(self):
        assert self._parse("T-Td", "1.8℃")["key"] == "t_td"
        assert self._parse("Ｔ－Ｔｄ", "１．８")["value"] == 1.8
        assert self._parse("気温", "−2")["value"] == -2
        assert self._parse("継続時間", "4")["key"] == "duration"

    def test_condition_not_in_rule_can_be_added(self):
        change = self._parse("湿度", "85%")
        assert insight.describe_change(RIME_RULE, change) == "湿度 条件なし → 85%以上"

    def test_names_follow_spot_rule(self):
        """同じ「下層雲」「湿度」でも、その地点の条件の向きと種類で読み取る"""
        for spot, condition, value, text in (
            (WETLAND, "下層雲", "30", "下層雲 20%以上 → 30%以上"),
            (WETLAND, "湿度", "80", "氷に対する湿度 85%以上 → 80%以上"),
            (WETLAND, "下層雲", "0", "下層雲 20%以上 → 条件なし"),
            (SPRING, "下層雲", "20", "下層雲 10%未満 → 20%未満"),
            (SPRING, "露点", "-13", "露点 -15℃以下 → -13℃以下"),
        ):
            rule = get_rule(spot, "霧氷")
            assert insight.describe_change(rule, self._parse(condition, value, spot)) == text

    def test_added_condition_is_applied(self):
        d = _day(True, humidity=80)
        assert insight._predicts(d, RIME_RULE)
        assert not insight._predicts(d, insight._apply(RIME_RULE, self._parse("湿度", "85%")))

    def test_invalid(self):
        assert self._parse("気圧", "1000") is None
        assert self._parse("湿度", "120") is None
        assert self._parse("気温", "") is None
        assert self._parse("気温", "2") is None   # 霧氷は氷点下が前提


class TestSampleNote:
    def test_below_five_on_either_side(self):
        assert "霧氷あり5件・霧氷なし4件" in insight.sample_note(
            [_day(True)] * 5 + [_day(False)] * 4, "霧氷")

    def test_five_each_has_no_note(self):
        assert insight.sample_note([_day(True)] * 5 + [_day(False)] * 5, "霧氷") == ""


class TestCommentary:
    def _write(self, monkeypatch, generated):
        async def fake(_):
            if isinstance(generated, Exception):
                raise generated
            return generated

        monkeypatch.setattr(insight, "_generate", fake)
        return asyncio.run(insight.write_commentary([_day(True)], RIME_RULE, "霧氷", SPOT))

    def test_uses_generated_text(self, monkeypatch):
        text = "01-18は0時から6時まで条件が続きました。"
        assert self._write(monkeypatch, text) == text

    def test_unknown_number_falls_back(self, monkeypatch):
        assert "37" not in self._write(monkeypatch, "最低気温は-37℃でした。")

    def test_failure_falls_back(self, monkeypatch):
        assert "放射冷却タイプ" in self._write(monkeypatch, RuntimeError("x"))


class TestTools:
    def _setup(self, monkeypatch, admin="Uadmin", push_ok=True, save_ok=True, knowledge="kid"):
        actuals, predictions = [], {}
        for i, d in enumerate(_eleven_days()):
            date = f"2026-01-{i + 1:02d}"
            actuals.append({
                "spot_name": SPOT, "observation_date": date, "linked_prediction_id": date,
                "observations": {"rime": "あり" if d["occurred"] else "なし"},
            })
            predictions[date] = {"target_date": date, "weather_data": {"hourly": [
                {"time": f"{date}T{p['hour']:02d}:00", "temp": p["temp"], "dew_point": p["temp"] - p["t_td"],
                 "humidity": 92, "wind_raw": 3, "cloud_low": 5, "cloud_mid": 0, "cloud_high": 0}
                for p in d["points"]]}}
        # 同じ日の記録し直し。件数に二重に数えないこと
        actuals.append({**actuals[0], "recorded_at": "2026-01-02T00:00"})
        sent = []
        self.saved = []

        async def append(file_id, record):
            if not save_ok:
                raise RuntimeError("x")
            self.saved.append((file_id, record))

        monkeypatch.setattr(analysis, "append_to_json_list", append)
        monkeypatch.setattr(analysis, "KNOWLEDGE_FILE_ID", knowledge)

        async def spots(_):
            return [{"name": SPOT}]

        async def load_actuals(_):
            return actuals

        async def load_predictions(_):
            return predictions

        async def push(user_id, text):
            sent.append((user_id, text))
            return push_ok

        monkeypatch.setattr(analysis, "resolve_location", spots)
        monkeypatch.setattr(analysis, "_load_actuals", load_actuals)
        monkeypatch.setattr(analysis, "_load_predictions_by_id", load_predictions)
        monkeypatch.setattr(analysis, "push_message", push)
        monkeypatch.setattr(analysis, "ADMIN_LINE_USER_ID", admin)
        return sent

    def _simulate(self, context, condition="", value="", phenomenon="霧氷"):
        return asyncio.run(analysis.simulate_rule_change(SPOT, phenomenon, condition, value, context))

    def _propose(self, context, comment=""):
        return asyncio.run(analysis.propose_rule_change_to_admin(comment, context))

    def test_report_ends_with_question(self, monkeypatch):
        self._setup(monkeypatch)
        text = asyncio.run(analysis.analyze_prediction_accuracy(SPOT, "霧氷"))["report_text"]
        assert "【考察】" in text
        assert "T-Td（今は1.5℃以下）は、2℃以下にゆるめても良いかもしれません" in text
        assert text.endswith("条件を変更して再度分析しますか？\n（例:「はい」「T-Tdを1.8℃にして」）")
        assert "補正" not in text

    def test_simulate_then_propose(self, monkeypatch):
        sent = self._setup(monkeypatch)
        context = SimpleNamespace(state={}, invocation_id="turn1")
        result = self._simulate(context)
        assert "（11日で検証）" in result["report_text"]
        assert result["report_text"].endswith("ルール変更を管理者に提案しますか？")

        # 結果を見せたのと同じ発話の中では送らない
        assert self._propose(context)["status"] == "need_confirmation"
        assert sent == []

        context.invocation_id = "turn2"
        assert self._propose(context, "曇りでも付いた")["status"] == "ok"
        assert sent[0][0] == "Uadmin"
        assert "T-Td 1.5℃以下 → 2℃以下" in sent[0][1]
        assert "コメント: 曇りでも付いた" in sent[0][1]
        assert "保存できませんでした" not in sent[0][1]

        # knowledge.json にも保存する
        (file_id, record), = self.saved
        assert file_id == "kid"
        assert record["spot_name"] == SPOT and record["phenomenon"] == "霧氷"
        assert record["change"] == {"condition": "t_td", "before": 1.5, "after": 2.0,
                                    "text": "T-Td 1.5℃以下 → 2℃以下"}
        assert record["result_before"] == {"tp": 4, "fp": 1, "fn": 2, "tn": 4}
        assert record["result_after"] == {"tp": 6, "fp": 1, "fn": 0, "tn": 4}
        assert record["comment"] == "曇りでも付いた" and record["status"] == "未確認"
        assert "Uadmin" not in json.dumps(record, ensure_ascii=False)

        # 二重に送信・保存しない
        assert self._propose(context)["status"] == "no_proposal"
        assert len(sent) == 1 and len(self.saved) == 1

    def test_save_failure_does_not_stop_notification(self, monkeypatch):
        for options in ({"save_ok": False}, {"knowledge": ""}):
            sent = self._setup(monkeypatch, **options)
            context = SimpleNamespace(state={}, invocation_id="turn1")
            self._simulate(context)
            context.invocation_id = "turn2"
            result = self._propose(context)
            assert result["status"] == "ok" and "保存" not in result["message"]
            assert len(sent) == 1 and "knowledge.json に保存できませんでした" in sent[0][1]

    def test_rime_duration_is_declined_with_reason(self, monkeypatch):
        self._setup(monkeypatch)
        context = SimpleNamespace(state={}, invocation_id="turn1")
        for value in ("2", "9", ""):
            result = asyncio.run(analysis.simulate_rule_change(SPOT, "霧氷", "継続時間", value, context))
            assert result["status"] == "need_condition"
            assert "確率の高さを決める条件" in result["message"] and "T-Td" in result["message"]
        assert self._propose(context)["status"] == "no_proposal"

    def test_retry_after_push_failure_saves_once(self, monkeypatch):
        sent = self._setup(monkeypatch, push_ok=False)
        context = SimpleNamespace(state={}, invocation_id="turn1")
        self._simulate(context)
        context.invocation_id = "turn2"
        message = self._propose(context)["message"]
        assert "管理者に連絡できませんでした" in message and "保存" not in message
        assert self._propose(context)["status"] == "error"
        assert len(sent) == 2 and len(self.saved) == 1

    def test_failed_simulation_discards_old_proposal(self, monkeypatch):
        self._setup(monkeypatch)
        context = SimpleNamespace(state={}, invocation_id="turn1")
        self._simulate(context)
        assert self._simulate(context, "気圧", "1000")["status"] == "need_condition"
        context.invocation_id = "turn2"
        assert self._propose(context)["status"] == "no_proposal"

    def test_ambiguous_phenomenon(self, monkeypatch):
        self._setup(monkeypatch)
        context = SimpleNamespace(state={}, invocation_id="turn1")
        assert self._simulate(context, phenomenon="両方")["status"] == "need_phenomenon"

    def test_push_failure_and_missing_admin_are_reported(self, monkeypatch):
        for options in ({"push_ok": False}, {"admin": ""}):
            self._setup(monkeypatch, **options)
            context = SimpleNamespace(state={}, invocation_id="turn1")
            self._simulate(context)
            context.invocation_id = "turn2"
            assert self._propose(context)["status"] == "error"

    def test_spot_must_be_single(self, monkeypatch):
        self._setup(monkeypatch)
        assert asyncio.run(analysis.analyze_prediction_accuracy("", "霧氷"))["status"] == "need_spot"

        async def many(_):
            return [{"name": "a"}, {"name": "b"}]

        monkeypatch.setattr(analysis, "resolve_location", many)
        assert asyncio.run(analysis.analyze_prediction_accuracy("おすすめ", "霧氷"))["status"] == "need_spot"
