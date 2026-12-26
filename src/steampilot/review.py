"""Private, deterministic triage of review feedback. Only return fixed advice."""

from __future__ import annotations

import re
import unicodedata

_REVIEW = "store/review_process"
# Keep patterns fixed and bounded. Feedback is untrusted data, never a prompt or URL.
_RULES = (
    (
        r"dev(?:eloper)?\s*comp|store packages?|开发者(?:专用|补偿|自用)?(?:程序|软件|许可)?包|商店(?:程序|软件|许可)?包|零售包",
        "送审包与商店包",
        "对比 Developer Comp 与商店包的 Depot ID，逐项核对平台和语言。涉及更改玩家权益时由发行负责人确认。",
        "核对审核账号和玩家可领取的内容清单，再从干净环境通过 Steam 安装测试。",
        _REVIEW,
    ),
    (
        r"\bdepots?\b|\bsteampipe\b|no files|empty install|0 bytes?|内容仓库|内容库|下载为空|没有下载|缺少文件",
        "内容仓库与安装文件",
        "比对实际构建清单、路径映射、排除规则、仓库 ID 及平台和语言筛选，核实仓库已关联相应包。",
        "用目标系统和语言全新安装，检查启动文件和必需数据均已下载。",
        _REVIEW,
    ),
    (
        r"default branch|build.{0,32}(?:live|outdated|wrong)|wrong build|beta branch|默认分支|测试分支|版本不符|版本过旧|构建未生效",
        "待审构建与分支",
        "在 SteamPipe 的 Builds 页比对目标 Build ID 和默认分支。上传或测试分支更新不代表默认分支已更新。",
        "核实待审版本号、发布时间及客户端实装版本。已发行游戏切换默认分支会影响玩家，交由有权人员决定。",
        _REVIEW,
    ),
    (
        r"invalid app config|unpublished|pending changes|配置无效|无效的应用|未发布(?:的)?(?:更改|配置|改动|设置)|待发布",
        "未生效的应用配置",
        "在 Steamworks 查看待发布差异，核对应用 ID、安装目录、平台和启动配置，区分商店改动与应用改动。",
        "负责人确认实际生效的变更后，重新从库安装和启动，排除旧配置影响。",
        _REVIEW,
    ),
    (
        r"redistributable|directx|visual c\+\+|\.net\b|\.dll\b|prerequisite|运行库|可再发行|依赖项|先决条件|缺失依赖",
        "运行依赖",
        "检查发行构建的真实依赖及 Steam 常用可再发行组件设置，排除依赖调试运行库的构建。",
        "在没有开发环境和额外运行库的干净设备上通过 Steam 安装，从库启动游戏。",
        _REVIEW,
    ),
    (
        r"\b(?:launch(?:es|ing|ed)?|executables?|crash(?:es|ing|ed)?|startup)\b|\.exe\b|won.t start|does not start|启动|闪退|崩溃|可执行文件",
        "启动与崩溃",
        "按支持平台核对安装相对路径、启动参数、可执行权限和配套数据文件，保留崩溃日志。",
        "用 Steam 库的开始按钮实测启动、进入玩法及正常退出。不要只直接运行本地程序。",
        _REVIEW,
    ),
    (
        r"(?:five|5)\s*min(?:ute)?s?|playtime|(?:五|5)\s*分钟|游玩时长|游戏时长",
        "Steam 游玩记录",
        "通过 Steam 库启动送审构建，实际游玩至少 5 分钟并正常退出。",
        "检查 Steamworks 清单中的游玩记录与时间窗口，确认已计入本次测试。",
        _REVIEW,
    ),
    (
        r"steam cloud|cloud (?:sync|save)|auto.cloud|云(?:存档|同步|存储|保存|端存档)",
        "云存档",
        "比对游戏实际存档位置和 Steam Cloud 路径、配额及开发者专用选项。",
        "在第一台设备生成可识别的存档并退出，等同步完成后用第二台设备核对进度。",
        _REVIEW,
    ),
    (
        r"achievements?|成就",
        "成就配置与解锁",
        "逐条核对成就 API 名称、唯一显示名、说明和图标，排除占位内容。",
        "在待审构建内按条件实际解锁，再核对 Steam 成就页面及多语言显示。",
        _REVIEW,
    ),
    (
        r"steam input|controller|gamepad|手柄|控制器",
        "手柄与 Steam Input",
        "核对控制器支持向导、Steam Input 配置和商店标记是否符合当前可操作范围。",
        "用所列控制器测试首次启动、菜单、输入提示、核心玩法与退出，记录需键鼠的环节。",
        _REVIEW,
    ),
    (
        r"multiplayer|co.op\b|matchmaking|test account|third.party account|online server|join.{0,25}server|多人|联机|匹配不到|测试账[号户]|服务器|第三方登[录陆]",
        "联机与审核入口",
        "核对联机模式、服务开放时间及审核人员的进入方式。必要的专用测试信息仅通过 Steamworks 审核备注提供。",
        "以首次进入的测试账号从 Steam 安装并复现连接或匹配流程，确认服务时区和可用性。",
        _REVIEW,
    ),
    (
        r"languages?|subtitles?|captions?|locali[sz]ation|full audio|英语|英文|语言|字幕|配音|本地化",
        "语言与字幕支持",
        "对照商店语言表逐列核实界面、完整音频和字幕。无障碍声音字幕还需描述非语言声音，核对英文回退栏。",
        "分别从 Steam 属性或游戏内切换各列出的语言，进入实际对白和菜单检查效果。",
        _REVIEW,
    ),
    (
        r"screenshots?|screen shots?|实机图|截图|截屏",
        "游戏截图",
        "准备至少 5 张不同的实机画面，尺寸至少 1920×1080，比例 16:9。避免将宣传图或过场画面标成玩法。",
        "在商店预览中检查顺序、重复项、玩法标签、分龄标记和画面是否能在对应构建复现。",
        "store/assets/standard",
    ),
    (
        r"capsules?|library (?:assets?|header|hero|logo)|graphical assets?|key art|胶囊|库图|库资源|库徽标|库标志|图形资产|图形素材|主视觉",
        "胶囊与库图",
        "检查各槽位尺寸、游戏名、额外营销文字和标志可读性。库英雄图不含文字，库标志使用透明背景。",
        "逐张查看小尺寸效果、裁切边缘与库标志叠加效果，核对标题和版本。",
        "store/assets",
    ),
    (
        r"trailers?|gameplay video|预告片|宣传片|宣传视频|实机视频",
        "预告片",
        "至少准备一段真实玩法预告片，核对转码完成、商店可见、玩法分类及适龄标签。",
        "在商店预览中完整播放，并对照实际构建，排除误导性的玩法、平台或内容。",
        _REVIEW,
    ),
    (
        r"content survey|age rating|generative ai|ai.generated|ai disclosure|mature content|内容(?:调查|问卷)|分级|成人内容|生成式\s*ai|ai\s*(?:生成|披露|声明)",
        "内容调查与披露",
        "逐项核对内容调查、年龄分级和 AI 使用情况，区分预生成内容与运行时生成内容，由负责人按实际情况回答。",
        "把问卷与商店素材、实际构建对照，在审核备注说明相关内容的访问路径。",
        _REVIEW,
    ),
    (
        r"\bdemos?\b|full game|试玩|试用版|演示版|体验版|完整版",
        "Demo 与本体范围",
        "确认 App ID 与本体关联，分别检查送审包。独立 Demo 页面应明确实际可体验范围，区分完整版专属功能。",
        "以仅获得 Demo 的测试条件安装，按页面逐项核对语言、模式、截图和预告片。",
        "store/application/demos",
    ),
    (
        r"description|about this game|external links?|third.party links?|advertis|文案|描述|关于这款游戏|外链|站外链接|宣传其他",
        "商店描述",
        "具体说明当前玩法，移除外链、其他游戏广告和仿 Steam 按钮。将获奖及媒体评价移到对应栏位。",
        "核对英文回退及各语言版本，逐段对照实际可玩内容，确认基本信息页的专用链接有效。",
        "store/page/description",
    ),
    (
        r"system requirements?|supported platform|macos|linux|系统需求|最低配置|支持平台",
        "平台与系统要求",
        "核对商店标明的平台、每个平台的最低系统要求、可执行文件和仓库。macOS 构建需支持 64 位。",
        "分别从所列平台执行全新安装和启动测试，并检查最低配置能否正常游玩。",
        _REVIEW,
    ),
    (
        r"supported features?|not (?:implemented|available) in|does not match|not representative|missing feature|功能不符|功能未实现|与.{0,20}不符|宣传不符|尚未实现|不一致",
        "商店承诺与构建差异",
        "比对商店勾选功能、文案和实际构建。移除不可用的功能标记，区分当前可用内容和未来计划。",
        "为难以找到的功能准备可复现步骤，在提交备注里说明路径，再从新档重测。",
        _REVIEW,
    ),
)


def triage(text: str) -> dict:
    """Match independent issues without echoing review text or account details."""
    if not isinstance(text, str) or not text.strip() or len(text) > 32_000:
        raise ValueError("请提供 1 至 32000 个字符的审核反馈，先删除账号、口令与其他敏感内容。")
    normalized = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    matches = [
        {
            "title": title,
            "action": action,
            "verify": verify,
            "url": f"https://partner.steamgames.com/doc/{ref}?l=schinese",
        }
        for pattern, title, action, verify, ref in _RULES
        if re.search(pattern, normalized)
    ]
    notes = "依据关键词提供复核线索，可能误判否定句或已解决的问题。请以 Steamworks 原始反馈及最新文档为准。此操作不会提交或发布。"
    if not matches:
        notes = (
            "未匹配到具体问题。请逐条核对原始反馈和送审清单，必要时联系 Steamworks 支持。" + notes
        )
    return {"matches": matches, "notes": notes}
