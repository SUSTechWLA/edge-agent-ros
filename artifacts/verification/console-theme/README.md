# 控制台深浅主题验证记录（SDD-081）

- `baseline/`：改动前的浅色截图，用于对照。
- `v7/`：最终证据。18 张截图（9 个采集入口 × 浅/深）与 `contrast.json`（每个入口的可见文本对比度与内联颜色统计）。
- `summary.json`：命令、结果与未验证范围。

复跑：`node scripts/console_theme_screenshots.mjs artifacts/verification/console-theme/v7 --theme both --strict`。
