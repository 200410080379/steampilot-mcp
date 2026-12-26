"""Transport-independent operation registry. Only the CLI can make remote changes."""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from . import __version__, partner, pipe, project, release, store
from .builder import Builder
from .common import safe


# Parameters are (name, type, required, help). Kept in one place for CLI and MCP schemas.
def arg(name, help_text="", typ=str, required=False):
    return (name, typ, required, help_text or name)


def req(name, help_text, typ=str):
    return arg(name, help_text, typ, True)


LANG = arg("language", "Steam 语言代码，如 schinese、english")
COUNT = arg("count", "样本数，最多 100 条", int)
FILE = arg("file", "项目相对路径；默认 reports/ 下对应 CSV")
CONFIRM = arg("confirm", "确认上一次预览的精确目标；省略时不执行写入")
COMMAND = (
    req("steamcmd", "受信任的 SteamCMD 绝对路径"),
    req("account", "已缓存登录的构建账号名"),
    req("confirm", "与清单和目标绑定的确认值"),
)
ACTIONS = {
    "scan": ("识别项目内 Unity、Godot、Unreal 工程及 AppID、启动文件线索。无需配置。", ()),
    "workspace": ("读取当前项目的本地发行草稿与版本号。不访问 Steam。", ()),
    "check": ("核对本地商店、版本、包、素材和 Demo，给出路径与修复步骤。", ()),
    "checklist": ("读取按阶段划分的人工确认项及官方文档。", ()),
    "review": (
        "分析用户粘贴的中英审核反馈，仅返回本地规则匹配和复核方法。",
        (req("text", "请先去除账号与未公开敏感资料"),),
    ),
    "report": ("写入本地 HTML 与 JSON 复核报告。", ()),
    "handoff": ("导出可人工填写的分语言文案、成就、素材路径和检查清单。", ()),
    "history": ("列出此前保存的本地配置快照。", ()),
    "restore_preview": (
        "预览旧版相对当前项目的修改差异，不覆盖。",
        (req("name", "history 返回的快照文件名"),),
    ),
    "preview_config": (
        "校验完整的项目配置并生成本地文本差异，不保存。",
        (req("config", "从 workspace 修改的完整 config 对象", dict),),
    ),
    "save": (
        "仅在获得项目所有者同意后，保存当前项目本地配置。自动备份旧版，绝不写入 Steam。",
        (req("config", "完整配置对象", dict), req("base", "workspace 返回的原始 revision")),
    ),
    "store.audit": ("检查文案、成就、语言、图片和预告片。", ()),
    "store.specs": ("列出支持的素材规格、语言代码和 Valve 文档。", ()),
    "store.draft": ("根据项目卖点创建本地文案初稿，不自动写入。", ()),
    "store.translations": (
        "取待翻译和原文已变更的任务，供宿主模型翻译并由作者确认。",
        (LANG, arg("limit", "1 至 500", int)),
    ),
    "store.export": ("导出 SteamPilot 翻译对照表，重复导出会替换同名 CSV。", ()),
    "store.import": (
        "校验翻译 CSV，返回建议的 store 对象和配置差异，需另行保存。",
        (req("path", "项目内已翻译 CSV 的相对路径"),),
    ),
    "store.resize": (
        "由本地主视觉生成各尺寸素材，覆盖生成区同名文件，不修改原图。",
        (
            req("source", "包含标题的主视觉图片"),
            arg("hero", "无字背景"),
            arg("logo", "透明 Logo"),
            arg("icon", "应用图标原图"),
            arg("upscale", "允许放大", bool),
        ),
    ),
    "pipe.manifest": ("生成本地内容清单与文件校验值，不连接 Steam。", ()),
    "pipe.compare": (
        "与之前的 SteamPilot JSON 清单对照，列出新增、删除与变更。",
        (req("previous", "上次清单的项目相对路径"),),
    ),
    "pipe.inspect": (
        "静态读取外部 VDF，核对应用编号和内容映射，不执行脚本。",
        (req("vdf", "项目内 app_build VDF 路径"),),
    ),
    "pipe.vdf": ("生成仅供审阅的本地 SteamPipe 预览脚本文本。", ()),
    "pipe.preview": ("调用真实 SteamCMD 做预览，需要缓存登录。", COMMAND),
    "pipe.upload": ("真实上传已审阅的文件快照，允许指定测试分支。", COMMAND),
    "partner.store": (
        "联网获取本 AppID 的公开商店资料，非后台草稿。",
        (LANG, arg("country", "两位地区代码")),
    ),
    "partner.reviews": ("联网统计最近一页公开评价及差评主题。", (LANG, COUNT)),
    "partner.sales": ("分析已导出的销售 CSV，按日期汇总。", (FILE,)),
    "partner.wishlists": ("分析已导出的愿望单 CSV 和周变化。", (FILE,)),
    "market.verify": (
        "核对本地配置和已公开商店页，不能读取草稿后台。",
        (LANG, arg("country", "两位地区代码")),
    ),
    "market.compare": (
        "对比一至五个公开游戏的商店和评价。",
        (req("apps", "Steam AppID 列表", list[str]), LANG, arg("country", "两位地区代码")),
    ),
    "partner.plan": (
        "按目标日倒排建议日程，不创建外部日历。",
        (arg("date", "YYYY-MM-DD，默认项目发行日"),),
    ),
    "partner.announcement": (
        "生成中英文更新公告草稿，不发布。",
        (arg("version", "版本名称"), arg("changes", "改动列表", list[str]), LANG),
    ),
    "partner.builds": ("从受信任的发行商服务端查询构建。", (COUNT,)),
    "partner.depots": ("从受信任的发行商服务端查询 Depot 版本。", ()),
    "partner.branches": ("从受信任的发行商服务端查询测试分支。", ()),
    "partner.promote": (
        "旧版离线预览，实际切换请用 branches plan 和 apply。",
        (req("build_id", "Steam BuildID", int), arg("branch", "命名测试分支"), CONFIRM),
    ),
}
LOCALE_ARGS = (
    req("file", "Steamworks 已导出的本地化 JSON 相对路径"),
    req("item_id", "商店条目 ItemID，不能用 AppID 推断"),
    LANG,
)
PLAN_ID = req("plan_id", "分支计划编号")
BOARD = (
    req("name", "排行榜 API 名称"),
    arg("sort", "Ascending 或 Descending"),
    arg("display", "Numeric / TimeSeconds / TimeMilliSeconds"),
    arg("trusted", "仅信任服务器写", bool),
    arg("friends", "仅限好友读取", bool),
)
ACTIONS.update(
    {
        "localization.diff": (
            "比对 Steamworks 导出模板和本地短长描述，获取本次摘要。",
            LOCALE_ARGS,
        ),
        "localization.pull": ("按导出模板生成本地草稿修改建议，须另行保存。", LOCALE_ARGS),
        "localization.patch": (
            "按核对过的摘要生成仅包含变更的商店文案 JSON，不联网。",
            (*LOCALE_ARGS, req("baseline", "diff 返回的摘要")),
        ),
        "studio.status": ("列出各语言表单核对回执、配置版本和 Steamworks 入口。", ()),
        "studio.export": ("生成商店文案扩展专用 JSON，只包含目标文案和标识。", (LANG,)),
        "studio.receipt": (
            "导入单个表单核对回执，不等同于 Steam 已保存或发布。",
            (req("receipt", "扩展导出的 JSON 对象", dict),),
        ),
        "branches.status": ("查看现有构建、分支、内容仓库和待核实项。示例全部离线。", ()),
        "branches.history": ("读取本地近 50 条分支计划与回执。", ()),
        "branches.detail": ("读取一份切换或回退的具体内容。", (PLAN_ID,)),
        "branches.plan": (
            "只制定测试分支切换计划，执行前须由操作者确认。",
            (req("branch", "已存在的测试分支"), req("build_id", "已上传的目标 BuildID", int)),
        ),
        "branches.apply": (
            "一次性执行审阅过的分支计划并回读状态。",
            (PLAN_ID, req("confirm", "本次计划确认短语")),
        ),
        "branches.verify": ("只回读分支当前版本，更新本地核验记录，不重发写请求。", (PLAN_ID,)),
        "branches.rollback": ("为已核验的计划另建回退计划，不执行。", (PLAN_ID,)),
        "publisher.schema": ("查看 Steam 成就和统计项定义。", (LANG,)),
        "publisher.achievements": ("对比 Steam 与本地项目的成就名称、说明和 ID。", (LANG,)),
        "publisher.boards": ("读取本游戏排行榜，可按 API 名称筛选。", (arg("name", "排行榜名称"),)),
        "publisher.entries": (
            "匿名读取排行榜名次和分数。",
            (req("board_id", "排行榜 ID", int), COUNT),
        ),
        "publisher.stats": (
            "读取全局统计项当前值。",
            (req("names", "一至二十个统计名称", list[str]),),
        ),
        "publisher.board_plan": ("离线预览排行榜创建参数。", BOARD),
        "publisher.create_board": (
            "查找或创建排行榜并尝试回读，不修改已存在的配置。",
            (*BOARD, CONFIRM),
        ),
        "publisher.players": ("查询 Steam 当前在线人数，无需发行商权限。", ()),
        "publisher.wishlist": (
            "按日期读取发行商愿望单统计，需要单独的财务权限。",
            (req("date", "YYYY-MM-DD"),),
        ),
    }
)
CLI_EXEC = {"pipe.upload", "pipe.preview", "partner.promote", "publisher.wishlist"}
APPROVAL = {"branches.apply", "publisher.create_board"}
BRANCHES = {k for k in ACTIONS if k.startswith("branches.")}
PARTNER_READ = {
    "partner.builds",
    "partner.branches",
    "partner.depots",
    "publisher.schema",
    "publisher.achievements",
    "publisher.boards",
    "publisher.entries",
    "publisher.stats",
}
PUBLIC = {
    "partner.store",
    "partner.reviews",
    "market.verify",
    "market.compare",
    "publisher.players",
}
WRITES = {
    "save",
    "report",
    "handoff",
    "store.export",
    "store.resize",
    "pipe.manifest",
    "studio.export",
    "localization.patch",
    "studio.receipt",
    "branches.plan",
    "branches.rollback",
    "branches.verify",
}
MUTATING = WRITES | CLI_EXEC | APPROVAL


def doctor(root: Path) -> dict:
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "project": safe(root, "steam-pilot.json").is_file(),
        "ffprobe": bool(shutil.which("ffprobe")),
        "steamcmd_on_path": bool(shutil.which("steamcmd")),
        "server_configured": os.getenv("STEAMPILOT_SERVER") == "1"
        and bool(os.getenv("STEAM_PUBLISHER_KEY")),
        "note": "SteamCMD 和 ffprobe 仅供相应功能使用。未验证登录状态或权限。",
    }


@dataclass(frozen=True)
class Workspace:
    root: Path
    online: bool = False
    partner_read: bool = False
    cli: bool = False
    readonly: bool = False
    control: bool = False
    builder: Builder | None = None

    def __post_init__(self):
        if self.control and (self.readonly or not self.partner_read or self.cli):
            raise ValueError("控制模式须独立启用，不能与只读模式并用")
        if self.builder and (self.readonly or self.partner_read or self.cli):
            raise ValueError("独立构建进程不能与发行商权限共用")
        if not self.cli and self.partner_read:
            bound = os.environ.get("STEAMPILOT_APP_ID", "")
            if not bound.isdigit() or int(bound) <= 0 or os.environ.get("STEAMPILOT_SERVER") != "1":
                raise ValueError("服务端 MCP 须明确设置 STEAMPILOT_SERVER=1 和 STEAMPILOT_APP_ID")

    def sample(self):
        try:
            return project.read(self.root)["sample"]
        except (OSError, ValueError):
            return False

    def enabled(self):
        blocked = set()
        if not self.cli:
            blocked |= CLI_EXEC
            if not self.control:
                blocked |= APPROVAL
            if not self.partner_read and not self.sample():
                blocked |= BRANCHES
        if not self.online:
            blocked |= PUBLIC
        if not self.partner_read:
            blocked |= PARTNER_READ
        if self.readonly:
            blocked |= MUTATING
        return ACTIONS.keys() - blocked

    def run(self, action: str, **opts) -> dict:
        return self._dispatch(action, opts, operator=False)

    def approve(self, action: str, **opts) -> dict:
        """Called only by an explicit local operator flow, never by generic MCP dispatch."""
        if self.readonly or action not in APPROVAL:
            raise ValueError("该操作不可审批")
        return self._dispatch(action, opts, operator=True)

    def _dispatch(self, action, opts, operator):
        if not self.cli and action in APPROVAL and not operator:
            raise ValueError("必须通过独立确认流程执行")
        if operator and not self.control and not (action == "branches.apply" and self.sample()):
            raise ValueError("未开启受控写入")
        if action not in self.enabled() and not operator:
            raise ValueError("该入口未启用此操作")
        args = ACTIONS[action][1]
        if opts.keys() - {a[0] for a in args}:
            raise ValueError("存在不支持的参数")
        for key, typ, required, _ in args:
            if key not in opts:
                if required:
                    raise ValueError(f"缺少 {key}")
                continue
            val = opts[key]
            if typ == list[str]:
                valid = isinstance(val, list) and all(isinstance(i, str) for i in val)
            else:
                valid = type(val) is typ
            if not valid:
                raise ValueError(f"{key} 参数类型错误")
        root = self.root
        if action == "scan":
            return project.scan(root)
        if action == "store.specs":
            return store.run(root, {}, "specs")
        if action == "review":
            from .review import triage

            return triage(opts["text"])
        if action == "history":
            return {"snapshots": project.history(root)}
        if action == "restore_preview":
            return project.propose(root, project.historic(root, opts["name"]))
        if action == "preview_config":
            return project.propose(root, opts["config"])
        cfg = project.read(root)
        if action == "save":
            if cfg["sample"] and not opts["config"].get("sample"):
                raise ValueError("示例不能改成真实项目，请在游戏目录单独初始化")
            return project.save(root, opts["config"], opts["base"])
        if action == "workspace":
            return {"config": cfg, "revision": project.revision(cfg)}
        if action == "checklist":
            return {"checklist": release.checklist(cfg)}
        if action == "check":
            return release.check(root, cfg)
        if action == "report":
            return release.report(root, cfg)
        if action == "handoff":
            return release.handoff(root, cfg)
        if action.startswith("localization."):
            from . import localization

            result = localization.run(root, cfg, action.split(".")[1], **opts)
            if action == "localization.pull":
                result["proposal"] = project.propose(root, {**cfg, "store": result["store"]})
                if result["proposal"]["base"] != project.revision(cfg):
                    raise ValueError("项目已变更，请重新对照")
            return result
        if action.startswith("studio."):
            from . import studio

            return studio.run(root, cfg, action.split(".")[1], **opts)
        if action in BRANCHES:
            from . import branches

            if not cfg["sample"] and not (self.cli or self.partner_read):
                raise ValueError("未开启发行商读取")
            if action == "branches.apply" and not (self.cli or self.control or cfg["sample"]):
                raise ValueError("真实切换须单独启用控制模式")
            return branches.run(root, cfg, action.split(".")[1], **opts)
        if action in CLI_EXEC | PARTNER_READ | PUBLIC | APPROVAL and cfg["sample"]:
            raise ValueError("示例仅供本地演练，请另行初始化真实项目")
        if (
            not self.cli
            and action in PARTNER_READ
            and str(cfg["app_id"]) != os.getenv("STEAMPILOT_APP_ID")
        ):
            raise ValueError("AppID 与服务端授权范围不符")
        if action in CLI_EXEC and cfg["app_id"] in (0, 480):
            raise ValueError("请先配置属于你的真实 AppID")
        if action == "partner.promote" and opts.get("confirm"):
            raise ValueError("v0.2 已停用直接切换，请先用 branches plan 再用 branches apply")
        group, name = action.split(".")
        if group == "publisher":
            from . import publisher

            return publisher.run(root, cfg, name, **opts)
        if group == "market":
            from . import market

            return market.run(root, cfg, name, **opts)
        module = {"partner": partner, "pipe": pipe, "store": store}[group]
        result = module.run(root, cfg, name, **opts)
        if action == "store.import":
            result["proposal"] = project.propose(root, {**cfg, "store": result["store"]})
            if result["proposal"]["base"] != project.revision(cfg):
                raise ValueError("导入期间原项目已发生变化，请重新预览")
        return result


def compact(data: dict, limit=85000) -> dict:
    """Avoid streaming huge inventories into a model's context window."""
    if len(json.dumps(data, ensure_ascii=False)) <= limit:
        return data
    if "manifest" in data:
        data = {k: v for k, v in data.items() if k != "manifest"}
        data["manifest_omitted"] = "完整清单请查看本地 path 文件"
    if len(json.dumps(data, ensure_ascii=False)) <= limit:
        return data
    return {
        "truncated": True,
        "note": "输出过大，改用 CLI 读取完整结果。",
        "ok": data.get("ok"),
        "counts": data.get("counts"),
        "excerpt": json.dumps(data, ensure_ascii=False)[: limit // 2],
    }
