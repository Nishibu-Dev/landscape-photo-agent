# tests/test_alert.py
# tools/alert.py: エラーの管理者への通知

import asyncio

import httpx
import pytest

import main
from tools import alert, weather
from tools.logger import get_logger

log = get_logger("tools.test_alert")
USER = "Uuser0000000000"


@pytest.fixture
def sent(monkeypatch):
    """送信内容の記録。sent.ok を変えると送信の成否が変わる。"""
    class Sent(list):
        ok = True

        @property
        def admin(self):
            return [t for to, t in self if to == "Uadmin"]

    box = Sent()

    async def push(user_id, text):
        box.append((user_id, text))
        return box.ok

    monkeypatch.setattr(alert, "push_message", push)
    monkeypatch.setattr(main, "push_message", push)
    monkeypatch.setattr(alert, "ADMIN_LINE_USER_ID", "Uadmin")
    alert._last_notified.clear()
    alert._unsent.clear()
    yield box
    alert._last_notified.clear()
    alert._unsent.clear()


def _handle(monkeypatch, work):
    """work を AI の処理の代わりに実行して、1回の発話を処理する。"""
    class Runner:
        async def run_async(self, **_):
            await asyncio.create_task(work())  # ADK がツールを別タスクで動かす場合と同じ
            return
            yield

    monkeypatch.setattr(main, "RUNNER", Runner())
    asyncio.run(main._handle_message(USER, "秘密の発話", "trace1"))


def _raise(error):
    raise error


async def _save_failure():
    try:
        _raise(httpx.ConnectTimeout("https://example.com/?key=SECRET"))
    except Exception:
        log.exception("save_actual: 保存失敗 spot=田ノ原湿原 date=2026-12-20")


def test_failure_in_tool_is_notified(monkeypatch, sent):
    _handle(monkeypatch, _save_failure)
    (text,) = sent.admin
    assert "・実績の保存（田ノ原湿原）: ConnectTimeout" in text and "trace1" in text
    for private in ("SECRET", "秘密の発話", USER[:8]):
        assert private not in text


def test_unexpected_error_is_notified_and_user_is_told(monkeypatch, sent):
    async def work():
        _raise(ValueError("x"))

    _handle(monkeypatch, work)
    assert "・利用者への返答: ValueError" in sent.admin[0]
    assert any(to == USER and "エラーが発生しました" in t for to, t in sent)


def test_forecast_failure(monkeypatch, sent):
    async def fail(*_, **__):
        request = httpx.Request("GET", "https://example.com")
        raise httpx.HTTPStatusError("x", request=request, response=httpx.Response(503, request=request))

    monkeypatch.setattr(weather, "_fetch_forecast_full", fail)
    _handle(monkeypatch, lambda: weather.fetch_forecast(36, 138, "踊場湿原"))
    assert "・予報の取得（踊場湿原）: HTTPStatusError 503" in sent.admin[0]


def test_no_error_no_notification(sent):
    alert.start_collecting()
    log.warning("軽い警告")
    asyncio.run(alert.notify_collected_errors())
    assert sent == []


def test_notify_false_is_skipped(sent):
    async def run():
        alert.start_collecting()
        log.error("propose_rule_change_to_admin: 保存失敗", extra={"notify": False})
        await alert.notify_collected_errors()

    asyncio.run(run())
    assert sent == []


def _run_errors(*messages, **extra):
    async def run():
        alert.start_collecting()
        for m in messages:
            log.error(m, extra=extra)
        await alert.notify_collected_errors()

    asyncio.run(run())


def test_same_errors_are_grouped_and_limited(monkeypatch, sent):
    _run_errors("fetch_forecast failed spot=a", "fetch_forecast failed spot=b")
    assert "・予報の取得（a、b）" in sent.admin[0]
    _run_errors("fetch_forecast failed spot=a")
    assert len(sent.admin) == 1
    _run_errors("save_actual: 保存失敗 spot=a")  # 別の種類は知らせる
    assert len(sent.admin) == 2
    monkeypatch.setattr(alert, "SAME_ERROR_INTERVAL_SECONDS", 0)
    _run_errors("fetch_forecast failed spot=a")
    assert len(sent.admin) == 3


def test_unsent_notification_is_sent_next_time(sent):
    sent.ok = False
    _run_errors("propose_rule_change_to_admin: 連絡失敗 spot=a", attachment="提案の内容")
    sent.ok = True
    _run_errors()
    assert "提案の内容" in sent.admin[-1]
    _run_errors()
    assert len(sent.admin) == 2  # 送れた後は繰り返さない


def test_missing_admin_does_not_raise(monkeypatch, sent):
    monkeypatch.setattr(alert, "ADMIN_LINE_USER_ID", "")
    _run_errors("fetch_forecast failed spot=a")
    assert sent == []
