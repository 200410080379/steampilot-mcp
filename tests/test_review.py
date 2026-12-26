import json

import pytest

from steampilot.review import triage


@pytest.mark.parametrize(
    "report,expected",
    [
        (
            "The devcomp package is missing a depot. Invalid app config.",
            {"送审包与商店包", "内容仓库与安装文件", "未生效的应用配置"},
        ),
        (
            "The demo store page lists unsupported features. Missing screenshots and trailer.",
            {"Demo 与本体范围", "游戏截图", "预告片"},
        ),
        (
            "默认分支版本过旧。缺少运行库，启动闪退，五分钟游玩时长未达标。",
            {"待审构建与分支", "运行依赖", "启动与崩溃", "Steam 游玩记录"},
        ),
        (
            "成就、手柄、联机和云存档均未正常工作，附上语言和最低配置。",
            {
                "成就配置与解锁",
                "手柄与 Steam Input",
                "联机与审核入口",
                "云存档",
                "语言与字幕支持",
                "平台与系统要求",
            },
        ),
        (
            "Capsule artwork, AI-generated content survey and About This Game",
            {"胶囊与库图", "内容调查与披露", "商店描述"},
        ),
    ],
)
def test_multi_issue_feedback(report, expected):
    data = triage(report)
    assert expected <= {q["title"] for q in data["matches"]}
    assert "Steamworks" in data["notes"]
    for item in data["matches"]:
        assert item["action"] and item["verify"]
        assert item["url"].startswith("https://partner.steamgames.com/doc/")


def test_feedback_is_not_echoed_and_duplicate_hits_collapse():
    data = triage("预告片 trailer TRAILER 预告片。sensitive@private.test https://untrusted.example")
    assert len(data["matches"]) == 1
    assert "private.test" not in json.dumps(data)
    assert "untrusted.example" not in json.dumps(data)
    other = triage("Something else happened.")
    assert not other["matches"] and "未匹配" in other["notes"]


@pytest.mark.parametrize("bad", [None, "", "   ", "x" * 32001])
def test_invalid_feedback(bad):
    with pytest.raises(ValueError):
        triage(bad)
