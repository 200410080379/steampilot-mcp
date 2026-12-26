# SteamPipe 构建核对

> AI 通过 MCP 调用这些功能。下方 Python 命令供维护者复现和测试，使用者无需手动编辑项目文件。

SteamPilot 可以在没有 Steam 账号的情况下检查打包文件、版本差异和目标分支。运行 SteamCMD 需要显式使用 CLI 或单独授权的构建 MCP。官方预览和实际上传都需要登录 Steam。上传不会让游戏首次开售。

## 先检查一个导出目录

助手可直接调用只读的 `pilot_check_build`。示例中的路径均为相对路径。目录指向项目下的成品目录，其他文件名相对于安装目录。

```json
{
  "directory": "out/windows",
  "platform": "windows",
  "launch": "SkyParcel.exe",
  "required": ["SkyParcel.pck"],
  "forbidden": ["Full/*", "*.psd"],
  "godot_forbidden": ["res://Full/*"],
  "fingerprint": true
}
```

- `directory` 必须是专门的交付子目录。启动文件和 `required` 按准确的大小写核对，必要文件不能是空文件。`forbidden` 支持 `*`、`?`，忽略大小写。没有斜杠时匹配任意层级的文件名，有斜杠时匹配完整相对路径，通配符可以跨层级。检查不更改打包范围。
- `godot_forbidden` 可选。仅供独立的普通 Godot 4 PCK 文件，检查包内目录及 `.remap`、`.import` 对应的原始路径。启用后如果找不到独立包、目录格式不支持或无法完整核对，会返回阻断。遇到 `pipe.pck_forbidden` 应调整引擎导出预设并重建。不会自动排除整个资源包。配置过的项目也可以通过 `pilot_configure` 的 `packaging.godot_forbidden` 保存规则。
- 默认检查目录、文件属性、可能的 Git LFS 指针和适用的 macOS 启动信息。`fingerprint` 会额外读取完整文件。把可信的上一次结果传给 `expected_digest`，可以核对交付文件、启动路径、平台及非 Windows 的可执行属性。此摘要不能用于授权上传。
- 每页最多 20 条，按 `next_offset` 继续。`blocked` 表示发现阻断，`needs_review` 表示仍有提醒或人工检查，`local_checks_clear` 只说明指定本地检查通过。没有验证能否正常启动、商店页设置或 Steam 审核。
- [GitHub Actions 设置](build-preflight.md)通过相同的规则检查构建。脚本日志只输出规则代码、数量和固定建议。GitHub 仍可能显示工作流显式填写的参数，公开仓库请使用无敏感信息的路径和规则。此步骤不需要 Steam 凭据。

## 1. 配置构建

将以下字段合并到项目的 `steam-pilot.json`。编号仅用于说明，请换成自己在 Steamworks 核准的编号。一个内容仓库对应一个独立的导出目录。

```json
{
  "title": "My Game Demo",
  "app_id": 1234,
  "kind": "demo",
  "base_app_id": 1233,
  "platforms": ["windows"],
  "build": {
    "branch": "",
    "depots": [
      {
        "id": 4567,
        "platform": "windows",
        "root": "build/windows",
        "launch": "Game.exe",
        "exclude": ["*.pdb", "logs/*"]
      }
    ],
    "demo_forbidden": ["Full/*"],
    "store_depots": [4567],
    "dev_depots": [4567],
    "source_vdf": "",
    "previous_manifest": "",
    "preview_listing": ""
  }
}
```

- `root` 相对项目目录，`launch` 相对仓库的安装根目录。路径区分大小写。JSON 中使用正斜线最方便，Windows 反斜线需写成 `\\`。一个平台可以有多个仓库，至少一个要填写启动文件。共享仓库用 `shared` 且留空启动项。macOS 支持填写程序路径或 `.app` 包名，后者仅检查 `Contents/MacOS` 下是否有程序，签名、启动方式和实际运行仍需人工测试。
- `exclude` 与 `demo_forbidden` 不区分大小写，支持 `*` 和 `?`。无斜线按任意层级的文件名匹配，有斜线匹配完整相对路径，星号可跨层级。先排除，再检查 Demo 禁带文件。禁带规则命中会报错，工具不会修改源文件，也无法判断某个关卡是否能在游戏里进入。
- `store_depots`、`dev_depots` 填玩家包和开发者包关联的 DepotID。空列表表示待查。若已填但缺少启动文件所在仓库，会阻止进入上传流程。可选、共享和额外仓库的差异需要复核。平台映射来自你的配置，VDF 本身不能证明线上平台、地区或包权益正确。
- `branch` 留空仅上传。填写已有的测试分支名会在上传脚本中加上 `SetLive`，可能立刻影响订阅这个分支的人。允许字母、数字、下划线和连字符，最多 64 位。不能使用默认分支、`public` 或单独的 `-`。
- 目录应只包含可公开交付的成品。工具拒绝路径越界、重复或嵌套仓库、符号链接、打包硬链接和若干敏感文件名，例如 `.env`、`config.vdf`、私钥和 `steam_appid.txt`。这项检查无法发现改名的密钥、源码中的令牌或素材授权问题。请先审阅导出目录。

## 2. 离线审阅

将命令中的 `DIR` 换成项目目录。若使用项目虚拟环境，也可以在命令前加 `uv run --frozen`。

```sh
python -m steampilot --project DIR pipe manifest
python -m steampilot --project DIR pipe vdf
python -m steampilot --project DIR pipe inspect --vdf scripts/app.vdf
python -m steampilot --project DIR pipe compare --previous releases/last-approved.json
```

`manifest` 成功后写入 `.steampilot/build/manifest.json`。清单列出每个文件的安装路径、大小、可执行标志和 SHA-256，以及排除项。再次生成会替换当前清单。要保留基准，请把已验证的清单另存为项目内、导出目录外的 JSON，再传给 `compare` 或填写 `previous_manifest`。对照结果以 `DepotID/安装路径` 列出新增、移除和内容或执行权限改变的文件。

`vdf` 返回两份只供核对的文本。将 `vdf` 字段的文本保存到项目根目录可用 `inspect` 对照。`staged_vdf` 展示实际预览的私有暂存目录映射。两份预览都不包含 `SetLive`。外部 VDF 永远不会被执行。

`inspect` 支持 UTF-8 的 AppBuild 和常用 DepotBuild 子集。可核对内联或同项目内独立的仓库脚本、相对内容目录、FileMapping、Recursive 和 FileExclusion。支持脚本目录相对的 `../content`，最终引用必须在项目内。脚本上限 2 MB。绝对路径、条件指令和 include 不受支持。安装脚本、文件属性、复杂重映射及引擎特有通配符语义仍需对照 SteamCMD 预览。若将 `source_vdf` 填入配置，每次检查都会核对该脚本。

### 从 SteamPipe Preview 复核

可将开发者实际取得的预览文件表整理成 UTF-8 CSV，填写 `build.preview_listing` 为项目内 CSV 路径。每行一个文件，大小以字节为单位。

```csv
depot_id,path,size
4567,Game.exe,123456
4567,data/intro.pak,10000
```

工具按仓库与安装路径报告遗漏、额外文件和大小差异。CSV 与历史 JSON 各限 64 MB。这里没有假定 Valve 原生 `.manifest` 是 CSV，也没有验证二进制清单解析。两个同样大小的文件仍可能不同。更新版本时请用新导出的 CSV，暂时没有数据时留空。

## 3. 从 CLI 显式启动 SteamCMD

请先阅读 [Valve 上传文档](https://partner.steamgames.com/doc/sdk/uploading?l=schinese)。在可信环境中使用专用构建账号，事先通过官方 SteamCMD 完成 Steam Guard 登录。请勿将密码、Steam Guard 验证码或 `config.vdf` 交给 SteamPilot。示例项目和 AppID 480 仅允许离线操作。

1. 生成清单并人工核对目标 AppID、仓库、分支和文件。保存返回的 `digest`。
2. 需要官方预览时，在 CLI 中将 `DIGEST` 换成该摘要。SteamCMD 会联网，脚本使用 `Preview 1`，不会上传构建。

```sh
python -m steampilot --project DIR pipe preview --steamcmd /trusted/steamcmd.sh --account BUILDER --confirm DIGEST
```

3. 需要实际上传时，复核所有警告。将下方整段确认值替换为 `manifest` 返回的 `upload_confirmation`。分支位的 `-` 代表仅上传。每次操作都应由有权限的人明确决定。

```sh
python -m steampilot --project DIR pipe upload --steamcmd /trusted/steamcmd.sh --account BUILDER --confirm "UPLOAD:1234:-:DIGEST"
```

Windows 使用已安装的 `steamcmd.exe` 绝对路径。只能指定项目外的可信 SteamCMD 程序，文件名校验不能证明来源。确认值用于发现内容或目标变化，不是口令、权限系统或一次性票据。请保护 CLI 的执行权限。

执行前会重新计算摘要，并在独立临时目录复制和复核待交付文件。请预留至少一份成品和构建缓存的空间。只有由 SteamPilot 重新生成的脚本会传给 SteamCMD。执行完成后清理暂存目录，符合要求的预览 `.manifest` 文件保存到 `.steampilot/build/preview/<digest>/`。控制台原文不会传回模型。超时、登录失败或缺少成功标记时，结果为 `unknown`，请先在 Steamworks 核对构建历史，避免重复上传。

取得 BuildID 后仍应核对测试分支并实际安装、启动。SteamPilot 不会通过这条命令切换默认分支或触发[正式开售](https://partner.steamgames.com/doc/store/releasing?l=schinese)。本仓库测试使用模拟进程，尚未用发行商账号验证 SteamCMD 各版本的实际输出。

## 4. 给 MCP 单独授予构建权限

在准备上传的可信主机上先完成官方 SteamCMD 的账号登录。构建权限默认关闭，不能与 `--readonly`、`--partner-read` 或 `--control` 同时启用。不要给此进程配置发行商或财务密钥。构建调用仅继承系统路径、用户目录、临时目录和语言等必要环境变量，不传递 `STEAM_PUBLISHER_KEY`、`STEAM_FINANCIAL_KEY` 等凭据。

### 命令行启动 MCP

在启动进程的环境里配置这三项。赋值由主机操作者完成，不能通过游戏项目或 MCP 参数选择程序、账号或其他应用。

| 环境变量 | 设置 |
| --- | --- |
| `STEAMPILOT_APP_ID` | 与项目一致的十进制 AppID。演示项目和 480 不能授权。 |
| `STEAMPILOT_STEAMCMD` | 项目目录外可信程序的绝对路径。使用可执行的 `steamcmd`、`steamcmd.sh` 或 `steamcmd.exe`，不能是链接。 |
| `STEAMPILOT_ACCOUNT` | 已有登录缓存的构建账号名。只填账号名，切勿输入密码、令牌或验证码。 |

按需选择以下一个入口。每次启动仅绑定一个项目目录和应用。程序或账号变更时需重新启动并授权。

```sh
python -m steampilot --project DIR serve --builder
steampilot-mcp --project DIR --builder
```


### 每次确认的内容

1. 选择 `preview` 或 `upload`。工具先生成本地清单，显示 AppID、文件数、总字节数、摘要和目标。预览需要联网，不上传。实际上传时，命名测试分支可能立即更新，分支为空仅上传。
2. 检查本地 `.steampilot/build/manifest.json`、提示与目标，按界面要求输入本次完整短语。MCP 仅提供 `pilot_run_builder`，它只接受操作类型，通过可信客户端的交互表单请求人工输入。模型不能提供确认短语。缺少表单支持、拒绝、输入错误或交互超时都不会执行。
3. MCP 的确认票据仅在本次进程中有效，最长 10 分钟。重新准备会使上一张票据失效。确认时会消费票据，失败也不能重放。CLI 直接执行使用上一节的摘要确认机制。
4. 程序检查项目、配置、程序文件和审阅清单是否发生变化，再对实际暂存内容核对摘要。若 SteamCMD 自更新，请确认更新来源，重新授权并生成清单。不要把文件名和元数据检查当成对 SteamCMD 来源的认证。

构建 MCP 只应由可信操作者使用，禁止把带构建权限的服务开放到其他网络。若需要上传后单独审核分支切换，可先留空构建分支，取得 BuildID 后在独立的发行商服务端使用[测试分支管理](branches.md)。
