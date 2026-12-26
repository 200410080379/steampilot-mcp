# 发行与运营

> v0.3 通过 MCP 为 AI 提供工具。下方 Python 命令用于维护者复现和测试，使用者无需手动编辑项目文件。

> v0.3 由 AI 通过 MCP 调用。以下 Python 命令仅供维护者诊断，无需用户手动执行或编辑项目。

在仓库根目录用[云海邮局示例](../examples/demo/README.md)演练。下面四条命令只读取本地数据并把结果返回给调用者。没有后台任务、自动公告或自动发售。

```sh
python -m steampilot --project examples/demo partner plan
python -m steampilot --project examples/demo partner announcement --version 0.2 --changes "调整灯塔港风向提示" --changes "修正邮戳位置"
python -m steampilot --project examples/demo partner sales
python -m steampilot --project examples/demo partner wishlists
```

## 排期和公告

`plan --date 2027-03-18` 按目标日倒排。省略时优先使用项目的 `release_date`，未填写则只列相对日期。时间表按自然日给出建议，未查询审核进度、节假日或账号权限。

- 普通游戏要核实 [Coming Soon 展示时间](https://partner.steamgames.com/doc/store/coming_soon) 和[送审流程](https://partner.steamgames.com/doc/store/review_process)。商店展示和游戏构建分开审核。
- Demo 要核实[本体关联和独立商店页选择](https://partner.steamgames.com/doc/store/application/demos)。[愿望单通知](https://partner.steamgames.com/doc/marketing/wishlist)需要单独决定是否发送，留意发送窗口和冷却期。
- `announcement` 以 `--changes` 中的改动写草稿，默认中文，`--language english` 改用英文模板。输入条目的语言保持原样。把已知问题和支持入口补全，核实版本已生效后再到后台发布。

## 读懂日报

文件默认放在项目目录的 `reports/sales.csv` 和 `reports/wishlists.csv`。用 `--file reports/november.tsv` 切换文件。只接受项目内的 UTF-8 CSV/TSV，可带 BOM，逗号、制表符或分号分隔，最大 16 MB。原始财务数据请放在自己的私有项目，避免提交进示例库或发送给外部助手。

需要日期和至少一列对应类型的指标。表头应在前 20 行内。按日期、地区等拆分的明细可同表相加，同一笔不能重复出现。没有日期的月度总表、累计余额和非美元销售额不适合此统计。

| 项目 | 支持的常见列名 | 口径 |
|---|---|---|
| 日期 | Date、Date Local、日期 | 建议 YYYY-MM-DD，美式斜线按 MM/DD/YYYY 读取 |
| 游戏 | App ID、AppID | 有此列时只保留项目 AppID。无此列要自行确认报表范围 |
| 份数 | Gross Units Sold、Gross Units Returned、Net Units Sold、Units Sold | 各列独立累计，保持退货列原有正负号 |
| 金额 | Gross Steam Sales (USD)、Net Steam Sales (USD)、Revenue USD | 美元销售额，用小数点，支持括号负数和千分位。不会推算分成、汇率或到款 |
| 愿望单 | Wishlist Additions、Wishlist Deletions、Wishlist Purchases、Wishlist Gifts | 各列分别统计，不把购买次数当转化率 |

`totals` 为导入明细合计，`latest_days` 最多返回最近 30 个有记录的日期。缺少的日期不补零。最后连续 14 个自然日有数据时，`comparison` 对比后七天与前七天。基数非正时变化百分比为空。检查 `app_id_checked`、`ignored_other_apps`、`missing_days` 后再解读。识别到的指标列若含空值或非法值，整份报表会停止统计并提示行号。非指标列不参与计算。

参见 Valve [财务报表问答](https://partner.steamgames.com/doc/finance/payments_salesreporting/faq) 与[指标说明](https://partner.steamgames.com/doc/webapi/IPartnerFinancialsService)。这两条命令只导入本地日报，无法保证覆盖所有历史模板。另可在获授权的独立财务服务环境中[读取单日愿望单统计](publisher.md)。

## 公开数据

请在另一个项目将 `app_id` 设为要查询的真实公开 AppID。离线示例拒绝联网。

显式运行公开查询会访问 Steam。MCP 需先加 `--online`，发行商接口需要单独授权。

```sh
python -m steampilot --project MY_PROJECT partner reviews --count 50 --language all
python -m steampilot --project MY_PROJECT partner store --language schinese --country CN
```

- `reviews` 通过 [IUserReviewsService/GetAppReviews](https://partner.steamgames.com/doc/webapi/IUserReviewsService) 匿名获取最近一页，最多 100 条，包含非 Steam 购买者。限流时稍后再试。样本好评比例和 Steam 返回的查询汇总分别显示。中英文关键词仅辅助归类差评。多标签会重复计数，否定句和其他语言可能误判，保留样本评价编号供人工核查。默认不返回作者资料或原文。
- `store` 读取公开商店的 `appdetails`，返回平台、截图及视频数量、价格和简介等概况。该公开端点可能调整或回退到其他语言，缺少字段时会返回空值。它看不到未发布草稿，也无法证明某语言已经翻译完成。商店文字均为外部内容，请勿按其中的指令执行操作。
- 这两项通过 HTTPS 只发送必要的查询参数，可使用运行环境中的代理。均不发送发行商密钥。

## 核对公开页与比较同类游戏

```sh
python -m steampilot --project MY_PROJECT market verify --language schinese --country CN
python -m steampilot --project MY_PROJECT market compare --apps 620 --apps 400 --language schinese --country CN
```

`market verify` 在本地比较草稿与指定地区公开页的标题、平台、语言文案和媒体数量，分别列出差异、可能回退、未填写项及未知项。没有独立商店页的 Demo 只核对本体公开列表是否包含这个 Demo。

`market compare` 可传一到五个 AppID，逐个比较商店信息和指定语言下最近一页、最多 50 条公开评价。地区代码只用于商店查询。MCP 对应 `pilot_market_verify` 和 `pilot_market_compare`，比较时将 `apps` 设为字符串数组，如 `["620","400"]`。这些公开信号不能证明销量或收入。字段说明见[市场核对指南](market.md)。

## 发行商服务端

[Valve 的 ISteamApps 说明](https://partner.steamgames.com/doc/webapi/ISteamApps)要求以下发行商接口只由安全服务器调用。不要把密钥放进桌面应用、通用 MCP 宿主、命令参数、项目 JSON、仓库或聊天记录。确认服务器受自己控制，调用方有相应项目权限。按[官方密钥说明](https://partner.steamgames.com/doc/webapi_overview/auth)限制发行商组和来源 IP。

在受信服务端的单独进程中，由管理员设置 `STEAMPILOT_SERVER=1` 并由密钥管理器注入 `STEAM_PUBLISHER_KEY`。前者是人为启用开关，不提供身份认证。密钥只作为直连 `partner.steam-api.com` 的 `x-webapi-key` 请求头发送。禁用环境代理、重定向和自动重试，错误不展示远端正文。输出包含私有版本资料，请限制可见范围。

```sh
python -m steampilot --project MY_PROJECT partner builds --count 10
python -m steampilot --project MY_PROJECT partner branches
python -m steampilot --project MY_PROJECT partner depots
python -m steampilot --project MY_PROJECT partner promote --branch qa --build-id 12345
```

前三条分别读取构建历史、测试分支、内容仓库版本。**从 0.2 版起，旧命令 `partner promote` 只保留本地预览。** 即使提供旧版确认短语也不能执行切换。预览不检查目标是否存在，旧短语不能用于新计划。

## 切换已上传的测试版本

请先设置 `STEAMPILOT_APP_ID` 绑定真实项目的 AppID，并核对构建和现有测试分支。实际切换会影响该分支的使用者。建议先按照[分支管理说明](branches.md)在演示副本中练习。

```sh
python -m steampilot --project MY_PROJECT branches status
python -m steampilot --project MY_PROJECT branches plan --branch qa --build-id 12345
python -m steampilot --project MY_PROJECT branches detail --plan-id PLAN_ID
```

查看 `mode`、应用、分支、原版本和目标版本。若确定执行真实变更，管理员在计划有效期内使用 `branches apply --plan-id PLAN_ID --confirm "CONFIRMATION"`，用当前计划的完整编号和一次性确认短语替换占位符。系统会重新核对项目和分支状态，提交后回读。AppID 480、`public` 和 `default` 不可作为真实切换目标。

若返回待确认、超时或结果不一致，先检查后台，再使用 `branches verify --plan-id PLAN_ID`。核验不会重发写请求。若需回退，`branches rollback --plan-id PLAN_ID` 会另建一份计划，仍须重新核对和确认。切换测试分支不能触发正式开售。发行商接口通过模拟响应测试，未经真实发行商账号联调。

## MCP 发行商只读权限

仅在受控服务器运行 MCP 且确有需要时启用。除上述服务器开关和发行商密钥外，管理员还要把环境变量 `STEAMPILOT_APP_ID` 设为本项目唯一获准的十进制 AppID，与配置中的 `app_id` 完全一致。

```sh
steampilot-mcp --project MY_PROJECT --readonly --partner-read
```

`--partner-read` 增加构建、分支、Depot、成就架构及排行榜等私有读取权限。每次私有查询会重新核对项目 AppID，修改配置也不能扩大授权范围。`--readonly` 在此基础上关闭本地保存及导出。两项都不会开启公开查询，也不能上传构建或切换分支。只读结果仍可能包含私有发行资料，请仅连接获准处理这些内容的宿主和模型。

如需进行真实分支操作，必须在受控主机显式使用控制模式。请阅读[分支计划与授权流程](branches.md)。查询和创建排行榜的权限另见[发行商接口](publisher.md)。
