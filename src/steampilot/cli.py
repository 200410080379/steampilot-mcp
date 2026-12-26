"""SteamPilot command line entry points."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__, project
from .builder import Builder
from .common import limited_text, pretty, safe
from .service import ACTIONS, Workspace, doctor


def _options(p):
    p.add_argument("--online", action="store_true", help="允许查询 Steam 公开数据")
    p.add_argument("--readonly", action="store_true", help="隐藏保存、导出和远程写操作")
    p.add_argument(
        "--builder", action="store_true", help="专用构建机，交互确认后可调用绑定的 SteamCMD"
    )
    p.add_argument(
        "--control", action="store_true", help="安全发行商主机，开启测试分支和排行榜的交互确认"
    )
    p.add_argument("--partner-read", action="store_true", help="安全发行商主机的授权查询")
    p.add_argument(
        "--store-backend", action="store_true", help="独立本机进程，选择受信任的商店文案适配器"
    )


def parser():
    p = argparse.ArgumentParser(prog="steampilot", description="SteamPilot MCP 调试命令")
    p.add_argument(
        "--project", type=Path, default=Path("."), help="包含 steam-pilot.json 的游戏项目目录"
    )
    p.add_argument("--version", action="version", version=__version__)
    top = p.add_subparsers(dest="command", required=True)
    init = top.add_parser("init", help="在现有游戏目录创建本地配置，不覆盖")
    init.add_argument("--title", default="")
    init.add_argument("--app-id", type=int, default=0)
    init.add_argument("--kind", choices=["game", "demo"], default="game")
    top.add_parser("doctor", help="检测依赖，不检查登录")
    serve = top.add_parser("serve", help="启动 MCP stdio 进程")
    _options(serve)
    groups = {}
    for key, (desc, fields) in ACTIONS.items():
        sub, cmd = top, key
        if "." in key:
            group, cmd = key.split(".")
            if group not in groups:
                groups[group] = top.add_parser(group).add_subparsers(
                    dest="operation", required=True
                )
            sub = groups[group]
        action = sub.add_parser(cmd.replace("_", "-"), help=desc, description=desc)
        action.set_defaults(action=key)
        for k, typ, required, help_text in fields:
            kw = {"required": required, "help": help_text, "default": argparse.SUPPRESS}
            if typ is bool:
                kw["action"] = "store_true"
            elif typ == list[str]:
                kw["action"] = "append"
            elif typ is dict:
                kw["help"] = "项目内 JSON 文件的相对路径"
            else:
                kw["type"] = typ
            action.add_argument("--" + k.replace("_", "-"), **kw)
    return p


def execute(args):
    opt = vars(args).copy()
    root = opt.pop("project").expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("需要已有项目目录")
    cmd = opt.pop("command")
    if cmd == "init":
        return project.initialize(root, **opt)
    if cmd == "doctor":
        return doctor(root)
    if cmd == "serve":
        store_backend = opt.pop("store_backend", False)
        if store_backend and any(opt.get(k) for k in ("partner_read", "control", "builder")):
            raise ValueError("商店适配器不可与其他私有权限合用")
        control = opt.pop("control", False)
        builder = Builder.configured(root) if opt.pop("builder", False) else None
        w = Workspace(
            root,
            online=opt.pop("online"),
            partner_read=opt.pop("partner_read", False) or control,
            control=control,
            builder=builder,
            readonly=opt.pop("readonly"),
        )
        from .mcp_server import make_server

        link = None
        if store_backend:
            from .storelink import StoreLink

            link = StoreLink.configured(root)
        make_server(w, store_link=link).run(transport="stdio")
        return
    action = opt.pop("action")
    opt.pop("operation", None)
    if action == "studio.receipt":
        path = safe(root, opt["receipt"])
        if path.suffix.lower() != ".json":
            raise ValueError("请提供扩展生成的 JSON 文件")

        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError("回执中有重复字段")
            return dict(pairs)

        opt["receipt"] = json.loads(limited_text(path, 4096), object_pairs_hook=unique)
    if action in {"preview_config", "save"}:
        opt["config"] = project.parse(limited_text(safe(root, opt["config"])))
    return Workspace(root, online=True, partner_read=True, cli=True).run(action, **opt)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = execute(parser().parse_args(argv))
        if data is not None:
            print(pretty(data), end="")
            if data.get("ok") is False or any(
                i["level"] == "error" for i in data.get("issues", [])
            ):
                return 1
        return 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, TypeError, OSError, RuntimeError, ImportError) as e:
        print(pretty({"error": str(e)}), file=sys.stderr, end="")
        return 2


def server_main():
    args = sys.argv[1:]
    # This command has no dispatch path to CLI-only Steam writes.
    p = argparse.ArgumentParser(prog="steampilot-mcp")
    target = p.add_mutually_exclusive_group()
    target.add_argument(
        "--project",
        type=Path,
        help="仅绑定此项目目录，默认为 STEAMPILOT_PROJECT 或当前目录",
    )
    target.add_argument(
        "--demo",
        action="store_true",
        help="Start the bundled read-only Sky Parcel sample. 内置离线演示，不读取你的项目。",
    )
    p.add_argument("--version", action="version", version=__version__)
    _options(p)
    ns = p.parse_args(args)
    ns.command = "serve"
    demo = vars(ns).pop("demo")
    if demo and any((ns.online, ns.builder, ns.control, ns.partner_read, ns.store_backend)):
        p.error("--demo is local and read-only. Remove online, store and Steam account options.")
    try:
        if demo:
            from .demo import sample_project

            with sample_project() as root:
                ns.project = root
                ns.readonly = True
                execute(ns)
        else:
            if ns.project is None:
                ns.project = Path(os.getenv("STEAMPILOT_PROJECT", "."))
            execute(ns)
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        p.error(str(exc))
