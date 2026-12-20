# tests/test_storage.py
# Drive 上の記録を失わないためのテスト

import asyncio
import copy

import pytest

import tools.storage as storage


@pytest.fixture
def drive(monkeypatch):
    """Drive の代わり。読み書きに少し時間がかかる。"""
    state = {"data": {"predictions": [{"id": 1}]}, "fail": False}

    async def read(_):
        await asyncio.sleep(0.001)
        if state["fail"]:
            raise TimeoutError
        return copy.deepcopy(state["data"])

    async def write(_, data):
        await asyncio.sleep(0.001)
        state["data"] = data

    monkeypatch.setattr(storage, "read_json", read)
    monkeypatch.setattr(storage, "write_json", write)
    monkeypatch.setattr(storage, "_LOCKS", {})
    return state


def test_read_failure_never_overwrites(drive):
    drive["fail"] = True
    with pytest.raises(TimeoutError):
        asyncio.run(storage.append_to_json_list("f", {"id": 2}))
    assert drive["data"] == {"predictions": [{"id": 1}]}


def test_concurrent_appends_are_all_kept(drive):
    async def run():
        await asyncio.gather(*[storage.append_to_json_list("f", {"id": i}) for i in range(2, 6)])

    asyncio.run(run())
    assert [r["id"] for r in drive["data"]["predictions"]] == [1, 2, 3, 4, 5]


def test_supported_formats(drive):
    for before, after in (
        ([], [{"id": 2}]),
        ({}, [{"id": 2}]),
        ([{"id": 1}], [{"id": 1}, {"id": 2}]),
        ({"actuals": []}, {"actuals": [{"id": 2}]}),
    ):
        drive["data"] = before
        asyncio.run(storage.append_to_json_list("f", {"id": 2}))
        assert drive["data"] == after


def test_unknown_format_is_not_overwritten(drive):
    drive["data"] = {"other": 1}
    with pytest.raises(ValueError):
        asyncio.run(storage.append_to_json_list("f", {"id": 2}))
    assert drive["data"] == {"other": 1}


def test_classification_keeps_existing_entries(drive, monkeypatch):
    import tools.location as location

    drive["data"] = {"spot_attributes": {"a": 1}, "auto_classified": [{"name": "白駒池"}]}
    monkeypatch.setattr(location, "SPOT_GROUPS_FILE_ID", "f")
    save = location.save_auto_classification
    assert asyncio.run(save("新地点", "湿原系", [], "", {}))["status"] == "ok"
    assert set(drive["data"]["auto_classified"]) == {"白駒池", "新地点"}
    assert drive["data"]["spot_attributes"] == {"a": 1}

    drive["fail"] = True
    assert asyncio.run(save("別の地点", "湿原系", [], "", {}))["status"] == "error"
    assert set(drive["data"]["auto_classified"]) == {"白駒池", "新地点"}
