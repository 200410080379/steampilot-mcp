# 测试分支管理

> v0.3 通过 MCP 为 AI 提供工具。下方 Python 命令用于维护者复现和测试，使用者无需手动编辑项目文件。

> v0.3 由 AI 通过 MCP 调用。以下 Python 命令仅供维护者诊断，无需用户手动执行或编辑项目。

用于把同一应用中**已经上传的构建**切换到已有的命名测试分支。会影响订阅该分支的玩家或测试人员。工具不创建分支、不上传文件、不切换默认分支，也不会首次发售游戏。新构建的预检和上传请看 [SteamPipe](steampipe.md)。

## 先在本地演练

进入仓库根目录。以下示例使用 `examples/demo`。如果没有激活虚拟环境，在每条命令前加 `uv run --frozen`。

```sh
python -m steampilot --project examples/demo branches status
python -m steampilot --project examples/demo branches plan --branch qa --build-id 1002
```

初始状态是 `qa` 对应 1001，`public` 对应 1000。目标可选 1000、1001、1002 中与当前版本不同的一个。若此前演练过，先看当前状态。第二条命令保存计划，输出含 `plan_id`、`summary`、`expires_at` 和 `confirmation`。

请把以下命令中的 `PLAN_ID` 换成刚返回的完整编号，`CONFIRMATION` 换成逐字一致的确认值。先核对摘要中的应用、分支、原版本与新版本，再执行。沙盒确认值形如 `SAMPLE:999901:qa:1002:ABCDEF`，实际末六位随计划变化。

```sh
python -m steampilot --project examples/demo branches detail --plan-id PLAN_ID
python -m steampilot --project examples/demo branches apply --plan-id PLAN_ID --confirm "CONFIRMATION"
python -m steampilot --project examples/demo branches verify --plan-id PLAN_ID
python -m steampilot --project examples/demo branches history
```

`apply` 会在提交后自动再读一次分支。单独运行 `verify` 只重新查询并保存最新核对结果，绝不再次提交。若需回退，先用原计划编号生成一份**新计划**。

```sh
python -m steampilot --project examples/demo branches rollback --plan-id PLAN_ID
```

检查新摘要中的方向，例如 1002 → 1001。要让回退生效，必须用新计划的编号和确认值重新执行 `apply`。仅已核验且仍处于原目标版本的计划可生成回退计划。若同事后来部署了其他版本，工具会拒绝覆盖。

沙盒仅在 `sample: true` 的本地项目中运行，版本保存在 `.steampilot/branches/sample/`。它没有发行商网络调用。真实计划与沙盒计划使用不同目录、编号前缀和确认值，不能互换。不要将示例改成生产配置，请为自己的项目独立初始化。

## 真实应用及权限

仅在受信任的安全服务端使用。请先核对 [Valve 的发行商密钥说明](https://partner.steamgames.com/doc/webapi_overview/auth)和 [ISteamApps 接口](https://partner.steamgames.com/doc/webapi/ISteamApps)。管理员须给服务进程设置 `STEAMPILOT_SERVER=1`，将 `STEAMPILOT_APP_ID` 绑定到获准的唯一十进制 AppID，并由密钥管理器注入 `STEAM_PUBLISHER_KEY`。请限制密钥权限与来源 IP。不要把密钥复制进项目、命令参数、普通用户端、浏览器或聊天记录。

- **CLI** 使用相同的 `branches` 子命令，将项目目录换成真实项目。确认前请检查 `mode` 为 `live`、摘要包含目标 AppID 和测试分支。原来的 `partner promote` 仅供预览。
- **MCP** 在安全服务端用 `--partner-read` 开放已授权查询与计划。要执行变更须显式启用 `--control`，通过 `pilot_execute_branch` 请求操作者确认。客户端不支持交互确认时不能执行。需要完全只读时使用 `--readonly`，计划、回读结果保存和执行都会写入本地。

确认值用于核对特定计划，**不提供身份认证**。只允许可信操作者和已授权的客户端访问服务端。授权后，测试分支名称、构建号及版本记录可能进入所连接客户端的上下文。

## 如何判断结果

`status` 同时读取 GetAppBuilds、GetAppBetas 和 GetAppDepotVersions。三次读取不构成原子快照。只有明确返回的分支名称和当前 BuildID 才会显示为可管理。数据缺失、重复或冲突时，BuildID 可能为 `null`，不会以最新构建推测线上版本。响应中的描述、账号、密钥及原始文本不会进入分支报告。

计划有效期 15 分钟，时间戳为 UTC。执行前复查项目配置版本、AppID 授权、目标构建和原分支。目标必须能从最近至多 100 条构建中核实，回退也适用该限制。仅支持以字母、数字或下划线开头、其余可含连字符、最长 64 位的命名测试分支。空名称、`public` 和 `default` 被拒绝。AppID 480 被排除在真实操作之外。

| `status` | 含义和下一步 |
| --- | --- |
| `planned` / `expired` | 等待审核或已过期。已过期的计划需要重新生成。 |
| `verified` | 此次读取的分支 BuildID 与目标一致。还需从客户端安装并验证内容和启动。 |
| `pending_confirmation` | Steam 返回了待确认状态。按 Steam 提示完成确认，再运行 `verify`。 |
| `mismatch` | 回读版本不同。请核对其他人员的操作、后台分支状态和可能的传播延迟。 |
| `unknown` | 连接或回读异常，当前结果无法核实。先到 Steamworks 手工查看，再运行 `verify`。 |

`submission` 记录提交时所见的响应，`observed_build_id` 记录最近回读。即使请求超时，分支也可能已经切换。核验只能证明观察到的目标版本，无法断言是谁完成了切换。

同一项目内使用独占锁，提交前落盘一次性执行记录。每份计划最多发起一次写请求，之后只可回读。该分支此前生成的其他计划也会失效。历史最多列出最近 50 份计划，损坏的记录会报告跳过数量。请保护并保留项目私有的 `.steampilot/branches/`，不要清理记录来重试。各项目副本、其他工具与 Steamworks 后台不共享这把锁。Valve 的写接口也没有在这里提供条件更新保证，请协调发布窗口，避免多人同时操作。

本模块已用沙盒和模拟的接口响应测试。尚未使用发行商账号验证真实返回结构、权限和延迟，无法识别的格式会阻止切换。首次接入请从只读状态查询开始。
