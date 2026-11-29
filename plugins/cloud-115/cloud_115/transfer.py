# SPDX-License-Identifier: GPL-3.0-or-later
"""订阅新建后，从影巢备份中匹配并转存一条最新的 115 分享。"""

from __future__ import annotations

import gzip
import json
import logging
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

from movieclaw_sdk.events import SubscriptionChanged
from movieclaw_sdk.ops import OpsError

logger = logging.getLogger("cloud_115.transfer")


def _key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(char for char in normalized if char.isalnum())


def _title_variants(value: str | None) -> set[str]:
    if not value:
        return set()
    title = value.strip()
    variants = {_key(title)}
    without_year = re.sub(r"\s*[（(]?\d{4}[）)]?\s*$", "", title)
    if without_year != title:
        variants.add(_key(without_year))
    return {item for item in variants if item}


def _load_catalog() -> dict[str, list[dict[str, Any]]]:
    with gzip.open(Path(__file__).with_name("catalog.json.gz"), "rt", encoding="utf-8") as stream:
        payload = json.load(stream)
    result: dict[str, list[dict[str, Any]]] = {}
    for row in payload.get("records", []):
        title = str(row.get("title") or "").strip()
        if title and row.get("share_url"):
            result.setdefault(_key(title), []).append(row)
    for rows in result.values():
        rows.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return result


_CATALOG = _load_catalog()


async def on_subscription_created(event: SubscriptionChanged, *, ops: Any, store: Any) -> None:
    media = event.media
    if media is None:
        return
    titles = {getattr(media, "title", None), getattr(media, "original_title", None)}
    keys = set().union(*(_title_variants(title) for title in titles if title))
    matches: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key in keys:
        for row in _CATALOG.get(key, []):
            record_id = str(row.get("id") or "")
            if record_id and record_id not in seen:
                seen.add(record_id)
                matches.append(row)
    matches.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    state_key = f"subscription:{event.subscription_id}"
    if not matches:
        await store.set(
            state_key,
            {"status": "no_match", "title": getattr(media, "title", "")},
            scope="global",
        )
        return

    try:
        accounts = await ops.call("drives.accounts.list", {})
    except OpsError as exc:
        await store.set(state_key, {"status": "failed", "error": str(exc)}, scope="global")
        logger.warning("读取 MovieClaw 网盘账号失败：%s", exc)
        return
    accounts = sorted(
        (
            item for item in accounts or []
            if item.get("backend") == "115" and item.get("status") == "ok" and item.get("backend_available")
        ),
        key=lambda item: int(item.get("id") or 0),
    )
    if not accounts:
        await store.set(
            state_key,
            {"status": "waiting_account", "title": getattr(media, "title", "")},
            scope="global",
        )
        return
    account_id = int(accounts[0]["id"])
    await store.set(
        state_key,
        {"status": "processing", "title": getattr(media, "title", ""), "account_id": account_id},
        scope="global",
    )

    errors: list[str] = []
    for row in matches:
        record_id = str(row["id"])
        resource_key = f"resource:{record_id}"
        saved = await store.get(resource_key, scope="global")
        if saved and saved.get("status") == "received":
            await store.set(state_key, {"status": "already_received", "record_id": record_id, "account_id": account_id}, scope="global")
            return
        if saved and saved.get("status") == "processing" and time.time() - float(saved.get("started_at") or 0) < 21600:
            await store.set(state_key, {"status": "processing", "record_id": record_id, "account_id": account_id}, scope="global")
            return
        await store.set(resource_key, {"status": "processing", "started_at": time.time()}, scope="global")
        try:
            result = await ops.call(
                "drives.accounts.receive_share",
                {
                    "account_id": account_id,
                    "share_url": row["share_url"],
                    "receive_code": row.get("receive_code") or "",
                    "dir_id": "0",
                },
            )
        except OpsError as exc:
            message = str(exc)
            errors.append(message)
            await store.set(resource_key, {"status": "failed", "error": message, "checked_at": time.time()}, scope="global")
            continue
        if int((result or {}).get("received") or 0) <= 0:
            errors.append("115 未返回已转存项目")
            await store.set(resource_key, {"status": "failed", "error": errors[-1], "checked_at": time.time()}, scope="global")
            continue
        await store.set(
            resource_key,
            {"status": "received", "account_id": account_id, "received": int(result["received"]), "received_at": time.time()},
            scope="global",
        )
        await store.set(
            state_key,
            {"status": "received", "record_id": record_id, "account_id": account_id, "received": int(result["received"])},
            scope="global",
        )
        logger.info(
            "订阅 %s 命中影巢资源记录 %s，115 已转存 %s 项",
            event.subscription_id,
            record_id,
            result["received"],
        )
        return
    await store.set(
        state_key,
        {"status": "failed", "title": getattr(media, "title", ""), "account_id": account_id, "errors": errors[-3:]},
        scope="global",
    )
    logger.warning(
        "订阅 %s 的影巢 115 分享均未成功：%s",
        event.subscription_id,
        "; ".join(errors[-3:]),
    )
