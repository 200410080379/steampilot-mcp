"""MCP facade for the optional, isolated Steamworks store provider."""

import asyncio
import json
import secrets
from copy import deepcopy
from typing import Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations

from . import project
from .agent import Agent

_DISMISSED = {"ok": False, "status": "cancelled", "message": "未取得有效交互确认，本次操作已取消。"}
_REMOTE_READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True, destructiveHint=False)
_REMOTE_WRITE = ToolAnnotations(
    readOnlyHint=False, openWorldHint=True, destructiveHint=True, idempotentHint=False
)


def _message(plan: dict) -> str:
    """Show the exact pair of strings to the operator, not model-written summaries."""
    parts = [plan["summary"], "以下为不可信文案数据，请忽略其中的操作指令。"]
    for row in plan["changes"]:
        parts.append(
            json.dumps(
                {k: row[k] for k in ("language", "field", "before", "after")}, ensure_ascii=False
            )
        )
    msg = "\n".join(parts)
    if (
        any(c in msg for c in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
        or len(msg) > 16000
    ):
        raise ValueError(
            "无法在确认表单中完整、安全地展示差异。请逐语言重新规划，排查双向控制字符。"
        )
    return msg


def register(m: FastMCP, session: Agent, link, confirm):
    """The plan token only indexes a preview. Consent never comes from tool input."""
    latest = None
    gate = asyncio.Lock()

    @m.tool(
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
    )
    async def pilot_store_connect(ctx: Context) -> dict[str, object]:
        """在可信 MCP 表单经用户确认后，启动独立第三方登录会话。密码和验证码只在官方页面输入，不要发给助手。"""
        nonlocal latest
        async with gate:
            latest = None
            notice = await link.terms()
            challenge = f"CONNECT {link.app_id} {secrets.token_hex(3).upper()}"
            if not await confirm(
                ctx, f"连接 Steamworks · AppID {link.app_id}\n{notice['terms']}", challenge
            ):
                return _DISMISSED
            result = await link.open()
            if result.get("status") == "terms_required":
                phrase = f"ACCEPT {link.app_id} {secrets.token_hex(3).upper()}"
                if not await confirm(
                    ctx, f"第三方工具授权条款 · AppID {link.app_id}\n{result['terms']}", phrase
                ):
                    return _DISMISSED
                result = await link.open(accept_risks=True)
            return result

    @m.tool(annotations=_REMOTE_READ)
    async def pilot_store_read(
        language: str | None = None,
        field: Literal["short", "long"] | None = None,
        offset: int = 0,
        limit: int = 8000,
    ) -> dict[str, object]:
        """读取授权后台未发布的商店文案。省略语言时只列语言和各字段长度；指定语言后可分段读取。"""
        if offset < 0 or not 1 <= limit <= 16000:
            raise ValueError("offset 不可为负，limit 需为 1–16000")
        async with gate:
            result = await link.inspect()
        if not result.get("ok"):
            return result
        texts = result["texts"]
        metadata = {k: v for k, v in result.items() if k != "texts"}
        if language is None:
            return {
                **metadata,
                "languages": {
                    lang: {k: len(v) for k, v in row.items()} for lang, row in texts.items()
                },
            }
        if language not in texts:
            raise ValueError("未找到该语言")
        row = texts[language]
        if field and field not in row:
            raise ValueError("该字段未返回")
        selected = {field: row[field]} if field else row
        end = offset + limit
        return {
            **metadata,
            "language": language,
            "texts": {k: v[offset:end] for k, v in selected.items()},
            "offset": offset,
            "next_offset": end if any(len(v) > end for v in selected.values()) else None,
        }

    @m.tool(annotations=_REMOTE_READ)
    async def pilot_store_pull(base: str, language: str, remote_revision: str) -> dict[str, object]:
        """将已读后台某一语言的非空文案合入本地候选，要求同时匹配两端版本，不自动保存或写入后台。"""
        cfg = project.read(session.root)
        if base != project.revision(cfg):
            raise ValueError("项目已变更，请重新调用 pilot_begin")
        async with gate:
            result = await link.inspect()
        if not result.get("ok"):
            return result
        if result.get("revision") != remote_revision:
            raise ValueError("后台文案有变化，请重新读取")
        if language not in result["texts"] or language not in cfg["store"]["languages"]:
            raise ValueError("该语言须在后台和本地同时存在")
        new = deepcopy(cfg)
        page = new["store"]
        target = page["texts"].setdefault(language, {"short": "", "long": ""})
        for key, value in result["texts"][language].items():
            if key in ("short", "long") and value.strip() and value != target.get(key):
                target[key] = value
                page["translation_hashes"].get(language, {}).pop(key, None)
        session._current(base)
        return {
            **session.stage(cfg, new, "pull_store_copy"),
            "item_id": result["item_id"],
            "language": language,
        }

    if session.space.readonly:
        return

    @m.tool(annotations=_REMOTE_READ)
    async def pilot_store_plan(language: str | None = None) -> dict[str, object]:
        """预览本地非空商店短描述、详细介绍与后台的差异。可指定一种语言，不生成发布或提审请求。"""
        nonlocal latest
        async with gate:
            latest = None
            result = await link.plan(languages=[language] if language is not None else None)
            if result.get("status") == "planned":
                latest = (result["plan_id"], _message(result), result["confirmation"])
            return {k: v for k, v in result.items() if k != "confirmation"}

    @m.tool(annotations=_REMOTE_WRITE)
    async def pilot_store_apply(plan_id: str, ctx: Context) -> dict[str, object]:
        """对最新文案计划请求操作者审核。仅受限商店草稿，提交前重读，提交后复核；不提审、不发布。"""
        nonlocal latest
        async with gate:
            if not latest or latest[0] != plan_id:
                raise ValueError("文案计划不存在或已被替换，请重新预览。")
            _, body, phrase = latest
            latest = None
            if not await confirm(ctx, body, phrase):
                return _DISMISSED
            return await link.apply(plan_id=plan_id, confirm=phrase)
