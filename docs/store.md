# 商店文案、翻译与素材

> v0.3 通过 MCP 为 AI 提供工具。下方 Python 命令用于维护者复现和测试，使用者无需手动编辑项目文件。

> v0.3 由 AI 通过 MCP 调用。以下 Python 命令仅供维护者诊断，无需用户手动执行或编辑项目。

SteamPilot 只检查项目中提供的资料。先确定当前检查的是本体还是 Demo，并把手上的内容清单放入 `steam-pilot.json`。下例可合并到已有项目的 `store` 对象。其余语言、成就和文件按实际情况补充。

```json
{
  "primary": "schinese",
  "languages": ["schinese", "english"],
  "pitch": "观察风向，沿浮岛航线投递三封信。",
  "features": ["分拣信件", "收集邮戳"],
  "full_only": ["暴风群岛", "Storm Archipelago"],
  "separate_demo_page": true,
  "texts": {
    "schinese": {
      "short": "驾驶邮艇，在日落前送完三封信。",
      "long": "先分拣信件，再选择航线。到达灯塔即可收集第一枚邮戳。"
    }
  },
  "achievements": [
    {
      "id": "FIRST_STAMP",
      "texts": {
        "schinese": {"name": "来自灯塔的问候", "description": "收集第一枚邮戳。"}
      }
    }
  ],
  "assets": {"header": "art/header.png"},
  "screenshots": ["screens/01.jpg"],
  "trailers": ["videos/gameplay.mp4"]
}
```

## 文案和翻译

以下命令中 `DIR` 为项目目录。所有素材和 CSV 参数都用项目相对路径。源语言须列在 `store.languages`，语言采用 [Steam API 代码](https://partner.steamgames.com/doc/store/localization/languages?l=schinese)，如韩语为 `koreana`。游戏内语言由顶层 `game_languages` 表示，与商店文案分开。英文回退栏须填写，名称和文案应与实际内容一致。

```sh
python -m steampilot --project DIR store draft
python -m steampilot --project DIR store translations --language english --limit 20
python -m steampilot --project DIR store export
python -m steampilot --project DIR store import --path .steampilot/store/translations.csv
python -m steampilot --project DIR store audit
```

- `draft` 根据标题、定位和可用功能给出源语言模板，供手工改写。不会自行补全卖点。
- `translations` 列出缺失和过期字段，供翻译人员或 MCP 宿主处理。模块本身不调用翻译服务。交给外部模型前先确认文案可以共享。
- `export` 在 `.steampilot/store/translations.csv` 写入带 UTF-8 BOM 的内部工作表。再次导出时，内容不同的旧表另存为带摘要的同目录副本。**此表只供本工具往返，不能直接上传 Steamworks。**
- 保留表头和原有列，校对后填写 `target`。空值不删除已有翻译。如果人工确认现有译文仍然适用，可在该行 `reviewed` 写 `yes`。不要编辑语言、字段键或两个 SHA-256 摘要。可能被表格软件解释为公式的文本会在导出时加单引号。使用表格软件时建议整表以文本导入，保留引号、换行和前导零。
- `import` 校验后返回拟更新的商店配置段，按客户端显示的变更确认流程保存。重复行、未知目标、源文变更及冲突的译文改动都会阻止整批导入。成就按固定 `id` 识别，列表重排不会改变对应关系。
- 保存后 `translation_hashes` 记录校对时各字段的原文摘要。之后更改原文会触发过期提示。未建立摘要的既有译文无法判断新旧，可先在工作表中人工核对并标记。来源摘要用于比对编辑版本，不能证明翻译准确性。

## 从已有源图生成候选尺寸

```sh
python -m steampilot --project DIR store specs
python -m steampilot --project DIR store resize --source art/branded.png --hero art/clean.png --logo art/transparent.png --icon art/icon.png
```

只必填 `--source`。输出到 `.steampilot/store/assets/`，再次运行会覆盖同名输出。源图请保存在该目录外。将满意的文件相对路径填入 `store.assets`。默认跳过会放大原图的尺寸，明确需要时才加 `--upscale`。

| 参数 | 输出字段与像素 | 人工核对 |
| --- | --- | --- |
| `--source` | `header` 920×430、`small` 462×174、`main` 1232×706、`vertical` 748×896、`library_capsule` 600×900、`library_header` 920×430 | 带标题的主视觉会居中裁切。检查小图识别度和竖图截断 |
| `--hero` | `library_hero` 3840×1240 PNG、可选 `background` 1438×810 | 使用无字原画，主体保留在中间，预览标志叠加 |
| `--logo` | `library_logo` 透明 PNG，宽 1280 或高 720 | 保持长宽比，检查实际透明背景与可读性 |
| `--icon` | `shortcut_icon` 256×256 PNG、`app_icon` 184×184 JPEG | 保持比例，JPEG 空白处填黑。另接受 512×512 PNG 或 ICO 快捷方式图标 |

## 如何解读检查结果

- **错误**表示缺少本地资料、配置相互矛盾或明确规格不符。常规商店页和独立 Demo 页须至少 5 张 16:9、1920×1080 以上的玩法截图，至少一段展示玩法的预告片。如果 Demo 没有独立商店页，设置 `separate_demo_page` 为 `false`，改为人工核实需要的商店资料。
- **警告**包含本地建议和可疑内容。短描述超过 300 字符仅作提示，具体上限以后台为准。Demo 按 `full_only` 原词逐语言匹配，请提供所有译名。即使一句话明确说明仅限完整版，仍可能触发复核。截图去重只比较解码后的相同像素。
- **人工复核**包括真实玩法、适龄标记、图像中的文字、语言可用性、成就解锁、审核结果及预告片转码进度。报告不能确定 Steam 上当前的设置。
- 图片读取支持静态 PNG、JPEG、ICO 和 WebP，单张至多 128 MiB、4800 万像素。WebP 可作转换源图。CSV 上限 8 MiB。单批检查前 200 张截图、前 20 个不同视频路径。以上为本地处理限制。
- 可选安装可信的、支持 `fd` 协议的 ffprobe，置于项目外的 PATH。只检测 MP4、MOV、WMV，仅读取打开的媒体文件，禁用网络、播放列表和 MOV 外部引用。缺少组件或检测失败会提示人工核对。H.264、AAC、16:9、最高 1080p、约 30 或 60 fps 和 5000 Kbps 以上均按建议提示。

规则对照于 2026-12-25。详见 Valve 的[审核流程](https://partner.steamgames.com/doc/store/review_process?l=schinese)、[商店描述](https://partner.steamgames.com/doc/store/page/description?l=schinese)、[Demo 要求](https://partner.steamgames.com/doc/store/application/demos?l=schinese)、[截图与胶囊](https://partner.steamgames.com/doc/store/assets/standard?l=schinese)、[库图](https://partner.steamgames.com/doc/store/assets/libraryassets?l=schinese)、[图标](https://partner.steamgames.com/doc/store/assets/community?l=schinese)和[预告片](https://partner.steamgames.com/doc/store/trailer?l=schinese)。
