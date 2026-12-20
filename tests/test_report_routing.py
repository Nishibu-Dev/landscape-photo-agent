# tests/test_report_routing.py
# 撮影結果の報告が、直前の会話に関係なく RecordAgent に渡ること

import asyncio

import pytest
from google.adk.models import BaseLlm, LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from agents.coordinator import root_agent
from agents.report_routing import is_result_report


@pytest.mark.parametrize("text", [
    "今日の美ヶ原は霧氷ありでした。", "田ノ原 霧氷あり 霧なし 光あり", "昨日の上高地、霧氷少しあり、霧あり",
    "一昨日の戦場ヶ原、霧氷バッチリ", "5/10の田ノ原、放射霧あり、雲海なし", "踊場、霧が出ました",
    "先週金曜日の大阿原湿原は晴れていて霧が出ていたので光芒になった", "乗鞍 霧氷は付かなかった",
    "予測どおり田ノ原は霧氷ありでした", "予報は外れて踊場は霧なし",
])
def test_reports(text):
    assert is_result_report(text)


@pytest.mark.parametrize("text", [
    "美ヶ原の明日の天気を教えて", "田ノ原", "おすすめ", "予測して。霧氷ありなら行く", "田ノ原、霧氷出そう？", "上高地の霧氷ありそう", "霧氷ありますか",
    "田ノ原はどういう条件で霧氷ありになる?", "霧が出た夜と出なかった夜を比較して", "踊場の霧氷を分析して",
    "霧氷が付いた日と付かなかった日を比較して", "霧が出た日は風が弱い、と覚えておいて", "はい", "霧氷", "両方", "草",
    "今日の美ヶ原は霧氷ありでした。明日はどう？",
])
def test_not_reports(text):
    assert not is_result_report(text)


class _FakeLlm(BaseLlm):
    reply: str
    calls: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.calls.append(self.reply)
        if self.reply == "戻す":
            part = types.Part(function_call=types.FunctionCall(
                name="transfer_to_agent", args={"agent_name": "PhotoConcierge"}))
        else:
            part = types.Part(text=self.reply)
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


def _talk(monkeypatch, *messages, record_reply="記録"):
    """LLM を差し替えて会話し、各発話の最後に返答した担当と、呼ばれた LLM を返す。"""
    calls, authors = [], []
    agents = {"PhotoConcierge": root_agent, **{a.name: a for a in root_agent.sub_agents}}
    for name, agent in agents.items():
        reply = record_reply if name == "RecordAgent" else name
        llm = _FakeLlm(model="fake", reply=reply)
        llm.calls = calls
        monkeypatch.setattr(agent, "model", llm)

    async def run():
        sessions = InMemorySessionService()
        runner = Runner(agent=root_agent, app_name="t", session_service=sessions)
        session = await sessions.create_session(app_name="t", user_id="u")
        for before, text in messages:
            if before:  # 直前にこの担当が返答した状態にする
                from google.adk.events import Event
                await sessions.append_event(session, Event(author=before, content=types.Content(
                    role="model", parts=[types.Part(text="直前の返答")])))
            author = None
            async for event in runner.run_async(user_id="u", session_id=session.id, new_message=types.Content(
                    role="user", parts=[types.Part(text=text)])):
                if event.is_final_response():
                    author = event.author
            authors.append(author)

    asyncio.run(run())
    return authors, calls


REPORT = "今日の美ヶ原は霧氷ありでした。"


@pytest.mark.parametrize("before", [None, "PhotoConcierge", "ForecastAgent"])
def test_report_goes_to_record_agent(monkeypatch, before):
    authors, calls = _talk(monkeypatch, (before, REPORT))
    assert authors == ["RecordAgent"]
    assert calls == ["記録"]  # 振り分けに LLM を使わない


def test_other_messages_are_unchanged(monkeypatch):
    assert _talk(monkeypatch, ("ForecastAgent", "明日は？"))[0] == ["ForecastAgent"]


def test_second_report_is_routed_again(monkeypatch):
    authors, _ = _talk(monkeypatch, (None, REPORT), ("ForecastAgent", "田ノ原 霧氷なし"))
    assert authors == ["RecordAgent", "RecordAgent"]


def test_no_endless_handover(monkeypatch):
    """RecordAgent が振り分け役に戻しても、渡し合いを繰り返さない"""
    authors, calls = _talk(monkeypatch, ("ForecastAgent", REPORT), record_reply="戻す")
    assert authors == ["PhotoConcierge"] and calls == ["戻す", "PhotoConcierge"]
