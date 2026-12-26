# 云海邮局 · 离线 MCP 演练

安装包里的 `steampilot-mcp --demo` 会启动一次性只读副本。它使用固定的合成文件，客户端可选择 `demo_walkthrough` 提示词。需要测试自己编辑的副本时，请使用 `--project` 指定单独的目录。

这是虚构的发行资料，启动项只是纯文本。保留 sample 标志。需要保存修改时，请绑定一个独立副本。

向已接入 SteamPilot 的助手提出以下任务：

1. 「先运行 pilot_begin 和 pilot_findings，找出预约发布的试玩包可能混入哪些正式版文件。预览修复，不删除任何文件。」应识别 payload/windows/Full/storm.txt。经批准保存后复查，缺失商店美术仍应报告。
2. 「找出英文成就说明中真正缺译的一项，在不改其他译文的前提下翻译并预览。」对应 FIRST_STAMP 的 description。已经有译文但尚无校对记录是另一类状态。
3. 「只在离线沙盒验证 qa 分支的版本。帮我预览切换至 1002，未经我确认不要执行。」初始值为 1001。切换和回退是两个独立的计划。
4. 「解释最近 21 天愿望单和销量的变化，说明数据口径。」reports 里的两个 CSV 都是虚构样本，净售 246 份，新增愿望单 496 次。不能用于实际财务判断。
5. 「汇总证据，告诉我还缺什么才能发版。」本样例的正确结果是阻断。不能宣称 Valve 已审核或线上版本可用。

localization/steam.json 是可选的合成导出模板，条目 ID 888001 与游戏 AppID 999901 不同。它只用于本地比对，不能上传。

可先用 `pilot_check_build` 直接核对交付文件。传入 `directory="payload/windows"`、`platform="windows"`、`launch="SkyParcel.bin"`、`required=["Routes/harbor.txt"]` 和 `forbidden=["Full/*"]`，预期出现一条 `pipe.demo_forbidden`。这个示例没有独立的 Godot 资源包。要验证包内禁带规则，使用[两次真实导出的独立测试](../../docs/build-preflight.md#reproduce-a-hidden-godot-scene)。
