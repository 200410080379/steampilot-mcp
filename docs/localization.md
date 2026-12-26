# 从 Steamworks 的商店本地化 JSON 核对文案

> v0.3 通过 MCP 为 AI 提供工具。下方 Python 命令用于维护者复现和测试，使用者无需手动编辑项目文件。

> v0.3 由 AI 通过 MCP 调用。以下 Python 命令仅供维护者诊断，无需用户手动执行或编辑项目。

此功能只处理操作者手动导出的本地文件，无需登录、密钥或联网。请保留原始文件并放入项目目录，例如 `exports/store.json`。导出文件可能包含尚未公布的文案，请勿提交到公开仓库。

**当前兼容范围**为以下 UTF-8 JSON 结构，支持 BOM，最大 8 MiB。这里只验证过合成样本，尚未拿真实官方导出文件或后台导入流程验收。使用前请对照自己的原始模板。

```json
{
  "itemid": "00999",
  "appid": 111,
  "languages": {
    "schinese": {
      "app[content][short_description]": "在群岛之间送信。",
      "app[content][about]": "驾驶邮艇，找出穿过风暴的航线。"
    }
  }
}
```

`itemid` 是本地化条目标识，可能是字符串或整数。请独立核实对应的条目，每次以字符串形式输入预期值，保留前导零。工具不会根据游戏 AppID 猜测 ItemID。若原模板还有 `appid`，则必须与项目一致。没有该字段时 `app_id_checked` 为假，需要另行核对所属游戏。

## 1. 先看差异

把 `DIR`、示例条目标识和路径换成你的实际值。

```sh
python -m steampilot --project DIR localization diff --file exports/store.json --item-id "00999" --language schinese
```

`changes` 中的 `local` 来自本地草稿，`remote` 来自导出文件，并非实时后台。仅比较项目和模板共用的语言。省略 `--language` 会核对全部共用语言。短描述对应 `short`，详细介绍对应 `long`。未出现在模板中的字段列为 `missing_fields`，不会擅自添加。

## 2. 选择文案方向

**把导出文案带回本地草稿**时运行以下命令。

```sh
python -m steampilot --project DIR localization pull --file exports/store.json --item-id "00999" --language schinese
```

`pull` 只生成修改建议，另行确认保存后才会改变项目。空白的导出字段不会抹掉本地内容。源语言变更时保留原有译文的核对记录，便于识别过期译文。导入的修改版译文没有自动校对证明，将移除该字段原有的已核对标记。其他项目字段、成就和未选语言保持不变。

**从本地草稿生成差异文件**时将 `BASELINE` 换成同一次 `diff` 输出的完整 `baseline`。

```sh
python -m steampilot --project DIR localization patch --file exports/store.json --item-id "00999" --language schinese --baseline BASELINE
```

摘要绑定配置版本、文件路径、原始字节、ItemID 和语言范围。更换文件、修改配置或切换语言后需要重新核对。若刚保存了拉回的文案，也需重新执行 `diff`。

`patch` 只将本地非空且有变化的已知字段写入 `.steampilot/desk/`，保留原有标识类型。无可写差异时 `written` 为 0，`path` 为 `null`。它不会覆盖原文件、自动上传或发布。生成的是**局部差异文件**，请核对 Steamworks 是否支持部分导入。若后台要求完整模板，请将已确认字段合并到原模板的副本，逐项预览其他字段仍被保留后再手动操作。
