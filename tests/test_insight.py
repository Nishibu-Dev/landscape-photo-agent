# tests/test_insight.py
# 考察・ルール変更の効果・管理者への提案のテスト

import asyncio
from types import SimpleNamespace

import tools.analysis as analysis
from config.rules import get_rule
from tools import insight

SPOT = "踊場湿原"
RIME_RULE = get_rule(SPOT, "霧氷")


def _day(occurred, date="01-18", memo="", **values):
    """values は全時刻共通の値、または0〜6時の7個のリスト。"""
    base = {"temp": -5, "t_td": 1.0, "humidity": 92, "wind": 1.0, "cloud_low": 5, "dew_point": -6}
    base.update(values)
    points = [
        {"hour": h, **{k: v[h] if isinstance(v, list) else v for k, v in base.items()}}
        for h in range(7)
    ]
    return {"date": date, "occurred": occurred, "memo": memo, "points": points}


def _eleven_days():
    """今のルールで 8/11、T-Td を 2.0℃ にゆるめると 10/11 になる11日。"""
    return (
        [_day(True, t_td=1.0) for _ in range(4)]
        + [_day(True, t_td=1.9) for _ in range(2)]
        + [_day(False, t_td=4.0) for _ in range(4)]
        + [_day(False, t_td=1.0)]
    )


class TestRuns:
    def test_run_must_be_continuous(self):
        """合計4時間でも、途切れていれば連続は最長の2時間"""
        d = _day(True, t_td=[1, 1, 3, 1, 1, 3, 3])
        assert insight._length(insight._rule_run(d["points"], RIME_RULE)) == 2
        assert insight._predicts(d["points"], RIME_RULE) is False

    def test_conditions_must_hold_at_same_hour(self):
        d = _day(True, temp=[-5, -5, -5, 1, 1, 1, 1], t_td=[3, 3, 3, 1, 1, 1, 1])
        assert insight._rule_run(d["points"], RIME_RULE) is None

    def test_missing_hour_breaks_run(self):
        d = _day(True)
        d["points"] = [p for p in d["points"] if p["hour"] != 3]
        assert insight._length(insight._rule_run(d["points"], RIME_RULE)) == 3

    def test_missing_value_is_not_met(self):
        assert insight._rule_run(_day(True, temp=None)["points"], RIME_RULE) is None


class TestCause:
    def _cause(self, day, spot=SPOT, phenomenon="霧氷"):
        return insight._cause(day, get_rule(spot, phenomenon), phenomenon, spot)

    def test_rime_occurred(self):
        assert self._cause(_day(True, cloud_low=90)) == "雲の中タイプ"
        assert self._cause(_day(True, cloud_low=5)) == "放射冷却タイプ"
        assert self._cause(_day(True, cloud_low=50)) == "要因ははっきりせず"

    def test_rime_not_occurred(self):
        assert self._cause(_day(False, temp=1, cloud_low=90)) == "雲で冷え込み不足"
        assert self._cause(_day(False, temp=1, cloud_low=5)) == "冷え込み不足"
        assert self._cause(_day(False, t_td=4)) == "乾燥"
        assert self._cause(_day(False)) == "条件はそろったが出ず"

    def test_kamikochi_ignores_humidity(self):
        spot = "田代湿原(上高地)"
        cold = dict(temp=-12, dew_point=-17, t_td=5, humidity=65)
        assert self._cause(_day(True, **cold), spot) == "川の蒸気タイプ"
        # 上高地では T-Td が大きいことを「乾燥」の理由にしない
        assert self._cause(_day(False, temp=-12, dew_point=-14, t_td=2), spot) == "露点が高め"
        # 一般ルールを満たしても、-10℃ に届かなければ条件を満たさない
        assert self._cause(_day(False, temp=-5, cloud_low=80), spot) == "雲で冷え込み不足"

    def test_tanohara_uses_both_rules(self):
        spot = "田ノ原湿原"
        rule = get_rule(spot, "霧氷")
        dry_cold = _day(True, temp=-12, t_td=5)
        assert self._cause(dry_cold, spot) == "冷気だまりタイプ"
        assert insight._predicts(dry_cold["points"], rule)
        assert insight._predicts(_day(True, temp=-3, t_td=1)["points"], rule)

    def test_deposition_counts_as_rime(self):
        dry_cold = _day(True, temp=-12, t_td=5)
        assert insight._predicts(dry_cold["points"], RIME_RULE)
        assert self._cause(dry_cold) == "凝華タイプ"

    def test_ridge_fog_is_gas(self):
        spot = "美ヶ原高原"
        assert self._cause(_day(True, cloud_low=95, t_td=3), spot, "霧") == "雲の中タイプ"
        assert self._cause(_day(False, cloud_low=40), spot, "霧") == "下層雲が少ない"
        change = insight.parse_change(get_rule(spot, "霧"), "下層雲", "80")
        assert insight.describe_change(get_rule(spot, "霧"), change) == "下層雲 90%以上 → 80%以上"

    def test_unregistered_ridge_uses_tags(self):
        assert get_rule("未登録の山", "霧", None, ["稜線上"]) == get_rule("美ヶ原高原", "霧")

    def test_fog(self):
        assert self._cause(_day(True, temp=10), phenomenon="霧") == "放射冷却タイプ"
        assert self._cause(_day(False, temp=10, t_td=4, cloud_low=90), phenomenon="霧") == "雲で冷え込み不足"
        assert self._cause(_day(False, temp=10, t_td=4), phenomenon="霧") == "乾燥"
        assert self._cause(_day(False, temp=10, wind=3), phenomenon="霧") == "風が強い"


class TestRuleChange:
    def test_suggests_smallest_improving_change(self):
        change = insight.suggest_change(_eleven_days(), RIME_RULE)
        assert insight.describe_change(RIME_RULE, change) == "T-Td（一般ルール） 1.5℃以下 → 2℃以下"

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
        assert insight.describe_change(RIME_RULE, change) == "湿度（一般ルール） 条件なし → 85%以上"

    def test_nearest_rule_is_chosen(self):
        rule = get_rule("田ノ原湿原", "霧氷")
        assert "田ノ原ルール" in insight.describe_change(rule, self._parse("気温", "-8", "田ノ原湿原"))
        assert "一般ルール" in insight.describe_change(rule, self._parse("気温", "-2", "田ノ原湿原"))

    def test_invalid(self):
        assert self._parse("気圧", "1000") is None
        assert self._parse("湿度", "120") is None
        assert self._parse("気温", "") is None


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
    def _setup(self, monkeypatch, admin="Uadmin", push_ok=True):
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
        assert "T-Td（一般ルール）（今は1.5℃以下）は、2℃以下にゆるめても良いかもしれません" in text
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
        assert "T-Td（一般ルール） 1.5℃以下 → 2℃以下" in sent[0][1]
        assert "コメント: 曇りでも付いた" in sent[0][1]

        # 二重送信しない
        assert self._propose(context)["status"] == "no_proposal"
        assert len(sent) == 1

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
