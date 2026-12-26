# 公开商店页核对与竞品比较

> v0.3 通过 MCP 为 AI 提供工具。下方 Python 命令用于维护者复现和测试，使用者无需手动编辑项目文件。

> v0.3 由 AI 通过 MCP 调用。以下 Python 命令仅供维护者诊断，无需用户手动执行或编辑项目。

这些操作只读取公开页面和评价。它们不登录后台，不需要发行商密钥，不会改写商店页、配置或本地文件。联网时仅使用既有的 Steam 公开查询，商店草稿不会交给查询接口。

将 `DIR` 替换为已有 `steam-pilot.json` 的真实项目目录。示例项目禁用联网。CLI 中显式运行下方命令即发起查询。MCP需在启动时加 `--online` 才能使用。查询默认使用简体中文 `schinese` 与美国商店 `US`，两者可分别指定。

## 核对自己的公开页面

```sh
python -m steampilot --project DIR market verify --language schinese --country CN
```

一次查询获取配置中 AppID 的公开商店快照。工具对照名称、产品类型、Windows / macOS / Linux 支持情况、指定语言的长短描述、截图和预告片数量。长描述取自公开接口的 `about_the_game` 字段，字段缺失就保留为未知。独立商店页未开启的 Demo 只检查本体公开的 Demo 列表中是否有它的 AppID。

每条结果都有字段名 `field`、本地值 `expected` 和公开值 `actual`。文字会折叠空白并去掉 HTML 和部分 BBCode。长文显示首个不同位置附近的片段。数量相同不能证明图片内容、顺序或清晰度一致。

| 返回字段 | 如何处理 |
| --- | --- |
| `differences` | 可比字段有差异。打开返回的 `url`，在相同语言和地区复核，再检查本地资料是否过期。 |
| `possible_fallback` | 公开文字匹配本地另一语言，或中文草稿含汉字但公开文字只有非汉字且含拉丁字母。请人工切换语言确认。 |
| `unknown` | 接口缺值、无法访问或字段不能比较。无法据此判断是否撤下、是否过审。 |
| `unfilled` | 本地缺少目标语言文案或未登记素材列表。空列表不会被当作期望线上数量为零。 |
| `matching` | 在这次公开响应里，可比值与本地相同。 |

`ok` 表示是否取得可用响应。请另看 `status`（`match`、`different`、`incomplete`、`unavailable`）及各组明细。公开数据可能受地区、缓存和语言回退影响，无法确认后台草稿或审核队列状态。

## 对照 1 至 5 款游戏

```sh
python -m steampilot --project DIR market compare --apps 620 --apps 400 --language schinese --country US
```

按输入顺序查看 `rows`。每个有效且不重复的 AppID 最多请求一次商店资料和一次公开评价，不会重试。重复或无效编号标为 `skipped`。两项都可用时为 `ok`，只取得其中一项时为 `partial`，两项都失败时为 `unavailable`。单个游戏失败后仍会继续查询其他游戏。至少取得一项结果时顶层 `ok` 为真。

- `store` 提供公开介绍、类型、开发商、发行商、发行日、公开价格和折扣、平台、语言、截图、预告片与 Demo 数量。缺少价格不等同于免费。优先看 `is_free` 和 `coming_soon`。
- `reviews` 给出指定语言最近一页的样本数、正负评价数、样本好评比例和差评主题。每款最多取 50 条，含非 Steam 购买。国家参数仅用于商店。空样本的好评比例为 `null`，`query_total` 与 `query_score` 来自 Steam 返回的查询摘要。
- `summary` 汇总已知平台支持情况、素材数量中位数和每个差评主题出现的游戏数。请同时看各项有效分母 `known`。主题按中英文关键词统计，同一条差评可以命中多类。建议回到商店核实具体问题，尤其注意样本量、折扣和发售时间差异。

公开售价、单页评价比例和素材数量不足以推断销量、收入或市场规模。数据来自 [Steam 商店](https://store.steampowered.com/) 的公开 appdetails 响应与 [IUserReviewsService](https://partner.steamgames.com/doc/webapi/IUserReviewsService)。
