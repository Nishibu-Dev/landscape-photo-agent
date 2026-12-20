# Google Drive 上の JSON ファイルを読み書きする
#
# 【認証の仕組み】
# このアプリは Cloud Run 上で動いており、デプロイ時に
# サービスアカウント（93996837741-compute@developer.gserviceaccount.com）
# が紐づいている。
#
# サービスアカウント = GCPにおけるサービスプリンシパル
#   → 人間ではなくアプリケーション自身の「身元証明」
#
# 認証フロー:
#   Cloud Run コンテナ
#     ↓ メタデータサーバーにトークンをリクエスト
#   http://metadata.google.internal（GCP内部専用・外部からアクセス不可）
#     ↓ サービスアカウントの権限を確認し、アクセストークンを発行
#   アクセストークン（1時間有効）
#     ↓ Authorization ヘッダーに付けて Drive API を呼び出す
#   Google Drive API → JSONファイルの読み書き成功
#
# このトークンは Drive 専用ではなく、サービスアカウントに付与された
# 権限すべてに使える汎用トークン（Secret Manager 等も同じトークンで使える）
#
# コードに鍵やパスワードを書かなくても、インフラの仕組みで
# 自動的に本人確認が完結するのがこの設計の強み

import asyncio
import json
import httpx

from tools.logger import get_logger

logger = get_logger(__name__)

DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_BASE = "https://www.googleapis.com/upload/drive/v3"
TIMEOUT_SECONDS = 30  # 記録が増えてファイルが大きくなっても読み書きできるよう、既定の5秒より長くする


async def _get_access_token() -> str:
    url = (
        "http://metadata.google.internal/computeMetadata/v1/"
        "instance/service-accounts/default/token"
    )
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
        resp = await client.get(url, headers={"Metadata-Flavor": "Google"})
        resp.raise_for_status()
        return resp.json()["access_token"]


async def read_json(file_id: str) -> dict | list:
    token = await _get_access_token()
    url = f"{DRIVE_API_BASE}/files/{file_id}?alt=media"
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
        if not resp.content.strip():
            return []  # 作成直後の空ファイル
        return resp.json()


async def write_json(file_id: str, data: dict | list) -> None:
    token = await _get_access_token()
    url = f"{DRIVE_UPLOAD_BASE}/files/{file_id}?uploadType=media"
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
        resp = await client.patch(
            url,
            content=json.dumps(data, ensure_ascii=False, indent=2).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        resp.raise_for_status()


# 同じファイルへの「読む→変更→書く」が重なると、後の書き込みが先の追記を消してしまう。
# ファイルごとのロックで順番に処理する（同じインスタンス内でのみ有効）。
_LOCKS: dict[str, asyncio.Lock] = {}


async def update_json(file_id: str, mutate) -> None:
    """
    ファイルを読み、mutate(data) が返した値で書き戻す。

    読み込みに失敗したときは例外を送出し、書き込まない。
    空のデータとして続行すると、保存済みの記録をすべて上書きしてしまうため。
    """
    async with _LOCKS.setdefault(file_id, asyncio.Lock()):
        data = await read_json(file_id)
        await write_json(file_id, mutate(data))


def _extend(data: dict | list, new_items: list[dict]) -> dict | list:
    """list 形式（[...]）と {"predictions":[...]} のようなラッパー形式の両方に追記する。"""
    if isinstance(data, list):
        return data + new_items
    if not data:
        return new_items
    for key in ("predictions", "actuals", "fog_knowledge", "knowledge"):
        if isinstance(data.get(key), list):
            return {**data, key: data[key] + new_items}
    raise ValueError(f"想定外の形式のため追記を中止しました keys={list(data)}")


async def append_many_to_json_list(file_id: str, new_items: list[dict]) -> None:
    """複数件を1回の書き込みで末尾に追記する。失敗時は例外を送出する。"""
    await update_json(file_id, lambda data: _extend(data, new_items))


async def append_to_json_list(file_id: str, new_item: dict) -> None:
    """1件を末尾に追記する。失敗時は例外を送出する。"""
    await append_many_to_json_list(file_id, [new_item])


async def find_latest_prediction_id(
    file_id: str,
    spot_name: str,
    target_date: str | None = None,
) -> str | None:
    """
    predictions.json から、指定地点（target_date 指定時は対象日も一致）の
    最も新しい予測の id を返す。見つからなければ None。

    Args:
        file_id: predictions.json の Drive ファイルID
        spot_name: 地点名
        target_date: 撮影対象日 YYYY-MM-DD。指定時はこの日に一致するものだけを対象とし、
            別の日の予測では代用しない。
    """
    try:
        data = await read_json(file_id)
    except Exception:
        logger.exception(f"find_latest_prediction_id: read_json failed file_id={file_id} spot={spot_name}")
        return None

    if isinstance(data, dict):
        records = data.get("predictions", [])
    elif isinstance(data, list):
        records = data
    else:
        return None

    candidates = [
        r for r in records
        if isinstance(r, dict) and r.get("spot_name") == spot_name
    ]
    if target_date:
        candidates = [r for r in candidates if r.get("target_date") == target_date]

    if not candidates:
        return None

    def _sort_key(r: dict):
        return r.get("predicted_at") or r.get("target_date") or ""

    candidates.sort(key=_sort_key)
    return candidates[-1].get("id")