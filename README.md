# SteamPilot MCP

[English](docs/agent.en.md) · [下载 v0.5.0](https://github.com/200410080379/steampilot-mcp/releases/tag/v0.5.0) · [构建检查与 GitHub Actions](docs/build-preflight.md) · [工程识别](docs/intake.md) · [文案与翻译](docs/agent-copy.md) · [后台草稿](docs/storelink.md) · [发版核对](docs/brief.md)

An MCP server for checking Steam releases with your AI assistant. Try the [offline demo](docs/agent.en.md#try-the-offline-demo) or [check a build in GitHub Actions](docs/build-preflight.md) without a Steam account.

**让 AI 助手从游戏工程开始准备 Steam 发行。** SteamPilot 是一个按项目隔离的 stdio MCP 服务。宿主启动服务后，助手可以识别工程、提议设置、撰写多语言商店介绍、查找试玩版误带的正式版内容，并核对发版证据。每次修改只需传入变更字段，助手用计划编号保存。

v0.5 只安装一个入口 steampilot-mcp。没有桌面应用、网页服务、浏览器扩展或独立聊天接口。本地流程不要求用户编写 JSON、维护 CSV 或另配模型密钥。登录、平台授权和高影响操作仍由有权限的人决定。

## 先让助手试一次

安装 [uv](https://docs.astral.sh/uv/) 后，可以在任意目录用下面一条命令给 Codex 注册示例。首次下载可能需要联网。安装包内含虚构项目[云海邮局](examples/demo/README.md)，无需克隆仓库、提供自己的工程或登录 Steam。

~~~sh
codex mcp add steampilot-demo -- uvx --from https://github.com/200410080379/steampilot-mcp/releases/download/v0.5.0/steampilot_mcp-0.5.0-py3-none-any.whl steampilot-mcp --demo
~~~

在加载该 MCP 的对话里试试这句话，支持 MCP 提示词的客户端也可以直接选择 `demo_walkthrough`。

> 检查这个 Steam 试玩版。找出哪些文件不该交付、哪个成就漏译，预览最小修复再放弃，并核对沙盒 qa 分支是不是构建 1001。不要保存或上传。

预期能看到 `Full/storm.txt`、`FIRST_STAMP` 缺失的英文说明和缺少的商店素材。`qa=1001` 只来自模拟数据。`--demo` 使用独立临时目录，忽略 `STEAMPILOT_PROJECT`，强制只读，不能与真实项目或任何联网权限一起使用。正常退出会清理临时副本。

其他客户端可使用[演示用 stdio 配置](docs/mcp.demo.json)。已安装 wheel 时，直接让客户端以 `steampilot-mcp --demo` 启动。要移除上面的 Codex 示例配置，可运行 `codex mcp remove steampilot-demo`。

## 只检查打好的游戏包

使用只读工具 `pilot_check_build`。在已有导出目录时，AI 可以直接检查启动文件、必须交付的文件、禁带内容、未取回的 Git LFS 资源和可能误带的私密文件。无需 AppID、Steam 登录或预先建档。

> 检查项目下的 out/windows 试玩包。启动文件是 SkyParcel.exe，必须有 SkyParcel.pck，外部目录和 Godot 资源包内都不能出现 Full/*。只列问题和复查方法，不要运行或上传。

给 Godot 4 独立资源包设置 `godot_forbidden`，可发现打包后留下的 `Full/Storm.tscn.remap`。需要将构建交接给其他机器时，可以按需核对文件摘要。[中文使用说明](docs/steampipe.md)和 [GitHub Actions 示例](docs/build-preflight.md)使用相同的打包规则。

## 接入真实项目

使用 Python 3.11 或更新版本。下面的命令从 GitHub Release 安装，先以只读方式绑定你的游戏目录。将示例路径替换为实际位置，需要保存本地计划时再移除 --readonly。

~~~sh
uv tool install https://github.com/200410080379/steampilot-mcp/releases/download/v0.5.0/steampilot_mcp-0.5.0-py3-none-any.whl
codex mcp add steampilot -- steampilot-mcp --project "/absolute/path/to/game" --readonly
~~~

[通用 MCP 客户端配置示例](docs/mcp.example.json)默认只读。也可在源码目录用 uvx --from . steampilot-mcp 启动。客户端的工作目录不确定时请用绝对路径。游戏目录须已存在，**不要求预先存在配置文件**。每个实例绑定一个游戏，未传 --project 时取 STEAMPILOT_PROJECT 或启动目录。避免绑定整个个人目录。

可直接告诉助手：

> 先识别我的工程和可用的交付文件，建立 Steam 发行草稿。没有证据的应用编号、平台和语言请列出来。先给我看改动，确认后只保存本地。下一步准备简中、英文和日文文案，不要宣传试玩版里没有的功能。

1. 助手先调 pilot_begin 和 pilot_discover。新项目通过 pilot_prepare_project 建立候选。已有项目可用 pilot_configure 只改指定字段。
2. pilot_edit_copy 仅提交改动的文案和成就。pilot_translation_queue 分页返回缺译、原文变更、待复核项与前后摘要。翻译由宿主模型完成，服务检查占位符和并发冲突。
3. pilot_fix_packaging 可以提议排除明确命中规则的文件。它不删除源文件。pilot_view_art 可按已配置的素材槽或截图编号给支持图像的宿主查看预览，使用前确认素材允许交给该宿主。
4. 查看 diff，存在 next_offset 时继续调用 pilot_plan_details。用户允许后用 pilot_commit 保存，或用 pilot_discard 放弃。计划仅在当前进程有效，最多保留 8 个，有效期 15 分钟。过期、被替换或旧版本失效时重新预览。
5. 本地保存会更新 steam-pilot.json，并在 .steampilot/history 中备份原配置。用 pilot_history 和 pilot_revert_config 可以预览恢复。不会因恢复快照而重新勾选已经撤销的验证记录。
6. 运行 pilot_release_brief 获取构建摘要、阻断项、未核实事项和建议操作。指定 public 或 publisher 且有相应授权时，才额外读取公开页面或分支。分支号吻合不代表安装包内容一致或游戏可玩。

普通项目默认提供 **47 个工具、5 个提示词和 3 个资源**。只读、沙盒和各授权模式的工具清单不同。推荐让助手按实际发现的工具工作，从 pilot_begin 开始，避免凭名称假设授权。

## 后台需要什么权限

| 模式 | 主要用途 | 限制 |
| --- | --- | --- |
| 默认本地模式 | 建档、文案、成就、素材、构建、审核反馈与运营资料 | 不连接 Steam。可写本地项目；只想预览请加 --readonly |
| --online | 核对公开页面、在线人数、玩家评价、最多五款游戏对比 | 匿名公开查询，不能读取后台草稿 |
| --store-backend | 通过独立安装的第三方 steamworks-mcp 0.5.3 读取、比对和有条件地保存短描述、详细介绍 | 单独的可信本机进程。首次连接须确认授权并亲自登录。可加 --readonly。写入前须满足上游首次验证 |
| --builder | 已缓存登录的构建机使用 SteamCMD 预览或上传 | 绑定目标 AppID、工作目录和程序。上传可影响指定测试分支，需单独确认 |
| --partner-read | 受控发行商服务器读取构建、分支、Depot、统计和排行榜 | 管理员通过进程环境绑定单一 AppID，可加 --readonly |
| --control | 受控服务器在读取基础上切换命名测试分支、申请回退和创建排行榜 | 每次真实执行须单独确认。默认分支不允许切换 |

**商店、构建、发行商三种私有权限用不同的进程。** 不把账号、API 密钥、验证码或浏览器资料交给模型。只读也可能让宿主看到私有文案、路径和素材，请使用信任的客户端及服务。把游戏项目的 steam-pilot.json、.steampilot/、构建和报表加入自己的忽略规则。

### 让 AI 操作未发布的商店文案

[按文档接入商店适配器](docs/storelink.md)。只有在你有权管理目标应用、适用协议允许并信任第三方时启用。该适配器使用第三方网页机制，非 Valve 保证的官方商店写入 API。默认不开启，也不随包安装第三方程序。

- pilot_store_connect 请求一次连接授权。第三方有独立条款时另行确认。仅在第三方专用窗口完成 Steam 登录和 Steam Guard。
- pilot_store_read 查看未发布文案。pilot_store_pull 提议把选定语言的非空内容带回本地。pilot_store_plan 预览另一方向的修改，可限定一种语言。
- pilot_store_apply 用最新计划请求审批，展示修改前后文本，重新核对 AppID、ItemID、原文及本地版本。写后独立回读，结果不确定时不重试。**上游要求每个 AppID 首次完成一次真实的快照回写验证。** 本服务不代做这项可能影响其他字段的验证，没有通过时会停止写入。
- 没有实现修改商店标签或图片的后台写入、自动提审、定价、代签问卷、银行操作或首次发售。商店文案草稿、发布商店页、构建上传与游戏发售是不同操作。

### 确认机制

本地改动计划的编号不代表用户授权。启用本地写入后，助手可以调用保存工具；若需每次人工审核，请在宿主中为写入工具开启审批。远程写入和商店连接另用 MCP elicitation 表单。只启用能把表单展示给真人、不会自动代答的受信任客户端。缺少支持、拒绝、超时或确认内容不符时停止。

## 专题文档

- [测试分支切换、回读和回退](docs/branches.md) · [构建脚本、内容清单与 SteamCMD](docs/steampipe.md)
- [商店文案及素材规格](docs/store.md) · [可选导出模板比对](docs/localization.md)
- [公开页面核对和竞品](docs/market.md) · [运营数据](docs/partner.md) · [成就与排行榜](docs/publisher.md)
- [版本记录和验证范围](WORK_LOG.md)

## 离线验证

~~~sh
uv sync --frozen
uv run --frozen pytest -q
uv run --frozen python scripts/verify_agent.py
uv run --frozen python scripts/verify_demo.py
uv run --frozen ruff check src tests scripts
uv build --no-sources
~~~

验收脚本在独立临时目录创建最小游戏样本，使用 MCP 客户端走建档、文案编辑、翻译和发行检查。缺少必要资料时预期得到 blocked。第三方网页行为、真实发行商接口、上传和写入权限均需在授权环境单独验收。测试不使用你的真实账号。

本项目是独立第三方工具，未获 Valve 官方背书。Steam 与 Steamworks 为 Valve 商标。源码采用 [MIT 许可](LICENSE)，不包含 Steamworks SDK、SteamCMD、第三方商店适配器程序或商业游戏内容。
