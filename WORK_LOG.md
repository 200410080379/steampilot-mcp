# SteamPilot MCP · 版本记录和验证范围

## 2026-12-27 · v0.5.0

- 直接用 `steampilot-mcp --demo` 启动云海邮局，无需克隆仓库、绑定游戏目录或接入 Steam。安装包只带明确列出的七个样本文件。[配置示例](docs/mcp.demo.json)与 [Codex 命令](README.md)使用同一个版本。
- [demo.py](src/steampilot/demo.py) 逐项校验内置内容，兼容 uv 的硬链接安装，创建独立的短期只读副本。项目目录仍拒绝打包硬链接。演示模式拒绝与联网、真实项目及私有权限组合。只读资源和提示词不再指导助手调用不可用的保存工具。
- 本地 Python 3.11 和 3.13 各通过 616 项测试。通过 [verify_demo.py](scripts/verify_demo.py) 走真实 stdio，确认禁带文件、英文成就漏译、预览放弃、模拟 qa 分支和退出清理。原 [24 次调用验收](scripts/verify_agent.py) 也通过。未登录、写入或发布任何真实 Steam 内容。
- 更新样本时同步核对 wheel 中的清单、内容校验值与上述验证脚本。测试自定义游戏仍使用 `--project`，勿直接修改已安装样本。

## 2026-12-27 · v0.4.0

- `pilot_check_build` 和 [GitHub Action](docs/build-preflight.md) 共用 [交付目录检查](src/steampilot/preflight.py)。支持不建档、不接入 Steam 的成品目录检查，按需生成和复核交付摘要。MCP 返回分页的相对路径，Action 输出固定代码和汇总。
- [SteamPipe](src/steampilot/pipe.py) 识别标准 Git LFS 指针，按已有的 Info.plist 核对 macOS 启动项。[Godot 包内检查](src/steampilot/godot_pack.py) 可选，支持普通独立 PCK 的目录格式 2、3 和 4。要求核对时，缺失或不可核对的包会阻断。正式项目配置和暂存复查共用相同规则。
- macOS arm64，Python 3.11 与 3.13 各通过 600 项 pytest。`scripts/verify_agent.py` 完成 24 次 stdio MCP 调用，涵盖无配置构建核对、禁带规则和摘要复核。未执行游戏、登录 Steam、上传构建或写入商店。
- `scripts/verify_godot.py` 使用本机 Godot 4.7.2 无界面导出同一临时工程的两份资源包。启用排除规则前的 7 条记录中命中一个完整关卡路径，排除后的 5 条记录中没有命中。启动文件是占位文本。其他版本的重跑入口见 [CI](.github/workflows/test.yml)。
- 后续重点是根据真实项目的匿名反馈补充误报样本。包内检查只读可核查的目录，无法判断玩法是否能到达某一场景。所有真实后台能力仍需单独授权验收。

## 2026-12-26 · v0.3.0

首个公开版本。通过标准输入输出连接 AI 助手，运行本地检查无需 Steam 登录。

### 本轮改动

- agent.py、agent_tools.py 提供新项目初始化、局部设置、精确排除文件、受限素材预览、计划分页与一次性提交。恢复快照不能借机恢复已失效的人工确认。MCP 默认不再提供旧扩展的导出和回执写入。
- intake.py 识别工程、构建、商店素材与编号冲突。copydesk.py 负责商店和成就局部编辑、翻译摘要和变量核对。brief.py 在发版时汇总本地检查、用户选择的可用证据、未知项与建议动作。
- storelink.py、store_tools.py 适配外部第三方 steamworks-mcp 0.5.3。在独立授权进程中按应用限制商店文案读取、拉回、计划、交互审批和写后回读。不调用还原快照或发布工具。详见 [商店适配边界](docs/storelink.md)。
- 入口见 [中文说明](README.md) 和 [英文说明](docs/agent.en.md)。scripts/verify_agent.py 在临时目录里通过真实 MCP 客户端运行，不需用户填写表格。

### 验收和后续

- macOS arm64，Python 3.11 与 3.13 各通过 509 项 pytest，Ruff 静态检查和格式检查通过。空白 Godot 样本运行 21 次 MCP 工具调用，3 次本地提交和 4 个校对字段均通过；原工程未改动，缺失材料时正确返回阻断。
- 商店桥使用本地合成上游，测试双层 stdio 和交互拒绝、版本变化、身份校验、单语言写入、读回差异。未用真实账号登录、写入商店草稿或上传游戏。
- 后续在独立获准环境先用只读权限检查真实商店 AppID、ItemID、字段和第三方版本。首次真实文案写需要上游独立回写验证；本服务不能保证该验证仅涉及目标文案，因此不代做。未核实真实响应、游戏实机启动或 Valve 审核。
