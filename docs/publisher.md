# Steamworks 成就、统计、排行榜与愿望单

> v0.3 通过 MCP 为 AI 提供工具。下方 Python 命令用于维护者复现和测试，使用者无需手动编辑项目文件。

> v0.3 由 AI 通过 MCP 调用。以下 Python 命令仅供维护者诊断，无需用户手动执行或编辑项目。

所有操作以当前项目的 `app_id` 为目标。除明确确认的排行榜创建外，本模块没有写入入口。不会编辑 Steam 成就定义、修改玩家进度或分数、清空榜单、收费、提审或发布。把命令里的 `DIR` 换成真实项目目录。

## 先离线试做一个竞速榜

在仓库根目录运行以下命令，查看拟创建的排行榜和确认短语。练习项目只能预览。

```sh
python -m steampilot --project examples/demo publisher board-plan --name HarborSprint --sort Ascending --display TimeMilliSeconds --trusted
```

这一方案用毫秒表示完成时间，耗时越短排名越高。`--trusted` 表示客户端不能直接提交分数，启用之前请核实已具备可信的服务端记分途径。SteamPilot 不提供代写玩家分数的功能。

| 操作 | 权限与数据 |
| --- | --- |
| `board-plan` | 本地预览，不读取密钥。MCP 对应 `pilot_publisher_board_plan` |
| `players` | 匿名查询当前连接 Steam 的在线人数。使用 MCP 时需开启 `--online` |
| `schema`、`achievements`、`stats`、`boards`、`entries` | 仅受控服务端的发行商读取。MCP 另需 `--partner-read` |
| `create-board` | 内部诊断命令或受信任 MCP 控制模式，确认后可能真实创建 |
| `wishlist` | 仅 CLI，受控服务端的单日财务只读查询，使用独立财务密钥 |

### 服务器授权

1. 将进程部署在受信任的服务器。设置 `STEAMPILOT_SERVER=1` 及 `STEAMPILOT_APP_ID`，后者必须与项目里的十进制 AppID 完全一致。服务器开关不提供身份验证，仍需控制终端、宿主和进程访问权限。
2. 只给需要的进程注入相应密钥。普通私有操作使用 `STEAM_PUBLISHER_KEY`，财务操作使用独立的 `STEAM_FINANCIAL_KEY`。请通过服务端密钥管理器提供，禁止写进项目、命令行参数、客户端配置、工单或对话。按业务限制发行商组、来源 IP 和 AppID。
3. MCP 私有读取建议使用 `steampilot-mcp --project DIR --readonly --partner-read`，先确认模型宿主获准访问相应资料。不要把财务密钥注入 MCP。私有读取开关不会授予创建榜单、执行 SteamCMD 或操作玩家数据的权限。

私有请求直连固定的 `partner.steam-api.com`，通过 `x-webapi-key` 请求头发送凭据，不接受自定义 URL、环境代理或重定向。错误消息不回显服务器正文。参见 [Web API 概述](https://partner.steamgames.com/doc/webapi_overview) 与[密钥权限](https://partner.steamgames.com/doc/webapi_overview/auth)。

## 对照成就和统计

```sh
python -m steampilot --project DIR publisher players
python -m steampilot --project DIR publisher schema --language english
python -m steampilot --project DIR publisher achievements --language schinese
python -m steampilot --project DIR publisher stats --names LETTERS_SENT --names VISITS
```

- `players` 通过公开的 GetNumberOfCurrentPlayers 获取即时在线人数。样本不涵盖离线玩家，不能用于推算销量或日活。
- `schema` 调用 GetSchemaForGame v2，返回成就 API 名称、当前语言下的名称与描述、隐藏标记，以及统计名称和默认值。Valve 将该方法列为用户密钥方法，本工具统一使用受控服务端的发行商身份。未提供语言时使用项目的 `store.primary`。
- `achievements` 将结果逐项对照 `store.achievements[].id` 与该语言下的 `texts`。API 名称区分大小写。查看 `rows` 中的 `local`、`steam` 和 `fields`，再人工核对语言回退及未发布改动。每次比较一门语言，支持[Steam API 语言代码](https://partner.steamgames.com/doc/store/localization/languages)。
- `stats` 使用 GetGlobalStatsForGame 读取 1 至 20 个统计 API 名称的全局汇总。确认相应统计已开启全局聚合。未返回的值列入 `missing`，不会当成零。字符串形式的高精度数字原样保留。

| 对照结果 | 含义 |
| --- | --- |
| `matching` | 两侧已提供的字段经首尾空白处理后一致 |
| `different` | 至少一项可比较的文字不同 |
| `unfilled` | 本地仍缺少名称或对应文字 |
| `unknown` | Steam 未提供可核对的字段，如隐藏成就描述 |
| `local_only`、`steam_only` | 只在本地或本次 Steam 响应中见到该 ID |

对照成功表示已取得数据并完成比较，请另读 `counts` 和 `rows`。这些信息不能证明成就可解锁。参见 [ISteamUserStats](https://partner.steamgames.com/doc/webapi/ISteamUserStats)。

## 查询与创建排行榜

```sh
python -m steampilot --project DIR publisher boards
python -m steampilot --project DIR publisher boards --name HarborSprint
python -m steampilot --project DIR publisher entries --board-id 16 --count 10
python -m steampilot --project DIR publisher board-plan --name HarborSprint --sort Ascending --display TimeMilliSeconds --trusted
```

`boards` 可按名称精确筛选，`total` 表示筛选前总数。将示例的 16 换成查到的 `board_id`。`entries` 最多请求全局前 100 条，只返回名次和分数，不返回 SteamID 或玩家附加信息。

| 选项 | 含义 |
| --- | --- |
| `--name` | 本工具接受 1 至 127 个英文字母、数字、下划线、点和短横线，首字符不能是点或短横线 |
| `--sort` | 默认 Descending，分数越高越好。竞速类通常使用 Ascending |
| `--display` | 默认 Numeric。时间榜可用 TimeSeconds 或 TimeMilliSeconds |
| `--trusted` | 仅允许受信服务端提交分数，默认关闭 |
| `--friends` | 客户端只允许读取好友成绩，默认关闭。发行商仍可读取全局数据 |

**真实创建仅限有权限的管理员。** 先检查预览中的 AppID、榜名、计分方式和权限。示例与 AppID 480 禁止实际创建。以下入口均不支持删除排行榜、清空成绩或修改已有榜单的设置。

- **CLI** 把同一命令中的 `board-plan` 改成 `create-board`，保留全部选项。省略 `--confirm` 仍只预览。追加 `--confirm` 并将本次输出的完整 `confirmation` 字符串作为单个参数传入才会联网。该短语用于核对意图，不提供身份认证。
- **受信任 MCP** 仅在已绑定目标 AppID 的服务器显式开启 `--control` 才会提供 `pilot_create_leaderboard`。服务端通过 MCP 的交互式表单 `elicit` 展示本次确认短语。操作者应自行核对并完整输入。客户端不支持表单、拒绝、取消、超时或短语不匹配时都不会执行。请只连接能够可信地展示表单并由真人作答的宿主。单独的 `--partner-read` 不能启用该操作。

请求前通过 GetLeaderboardsForGame v2 查询现有榜单。发现同名或仅大小写不同的榜单时不发送 POST。缺少有效列表时停止。未找到时调用 FindOrCreateLeaderboard v2，再按返回的编号和名称回读核实。

- `existing` 表示已存在。若有 `unverified_fields`，请在 Steamworks 复核。
- `verified` 表示已读回对应编号、名称及预期配置，无法由此判断其他人是否同时创建了它。
- `conflict` 表示配置不一致，查看 `different_fields`。工具不会修改已存在的榜单。
- `unverified` 或请求超时表示结果尚未确认。请先核对后台，切勿直接重复请求。

参见 [ISteamLeaderboards](https://partner.steamgames.com/doc/webapi/ISteamLeaderboards) 与 [Steam 排行榜概述](https://partner.steamgames.com/doc/features/leaderboards)。

## 单日愿望单

```sh
python -m steampilot --project DIR publisher wishlist --date 2026-12-01
```

此命令需要 Valve 专门的 Financial API Group 及其密钥。**财务密钥自身可访问整个发行商账户下的应用数据。** 本工具把查询限定为绑定 AppID 和单个 GMT 自然日。这项限制只在本工具中生效。请把凭据保存在独立、受控、限制来源 IP 的服务器进程中。

GetAppWishlistReporting v001 返回当日新增、删除、购买、赠礼及可用的地区和语言明细。缺少指标时留空，日期超出可用范围可能只返回 `app_min_date`。日内数字可能变化。这里不拉取全账号的销售流水，销售和愿望单趋势请使用[本地报表导入](partner.md)。参见 [IPartnerFinancialsService](https://partner.steamgames.com/doc/webapi/IPartnerFinancialsService)。

## 验证范围

公开在线人数接口已用公开 AppID 做匿名连通性检查。私有请求、财务查询和创建动作仅用模拟响应验证，未使用真实凭据或修改任何 Steam 记录。响应字段、账号权限和实际可用性仍需获授权的发行商在目标应用上核实。
