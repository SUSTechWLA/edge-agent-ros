# SDD-081 控制台深浅双主题与语义配色令牌

## 背景与价值

控制台原有 11 个样式表里有 870 处硬编码颜色、703 种色值，深浅两套观感无法共存：review-compare、exploration-mission、calibration-studio 原生是深色页，其余页面是浅色页；同一状态色在不同页面有的用实心底、有的用浅底，文字对比度也没有统一门槛。现场需要浅色（户外可读），值班和演示需要深色（长时间盯屏、看板观感）。本 SDD 把配色收敛为一套语义令牌，提供顶部一键切换，并给出可复跑的对比度门禁。

## 设计与契约

**Definition（令牌）**：console/web/theme.css 是唯一的令牌提供者。:root 为浅色，:root[data-theme="dark"] 为深色，两套令牌的名字集合必须完全一致（由 tests/test_console_theme.py 校验）。令牌族：--bg/--surface/--surface-2/--surface-hover/--surface-selected、--text/--text-2/--text-3、--border/--border-strong、--brand*、--accent*、--ok*、--warn*、--danger*、--info*、--focus、--shadow-1/--shadow-2/--glow/--sheen/--backdrop、--on-brand/--on-accent、--nav-*、--stage-*。

**Consumer（页面样式表）**：11 个样式表只允许引用令牌，不得新增主题色；例外是舞台（canvas/viewport/frame）、导航条底色与图例色块，它们在两套主题下保持原色，保证画布与图例读数一致。状态色默认实心底配 --on-brand，命中 soft 语义的（badge/chip/notice/banner/row）用 -soft 底配 -fg 字。

**Provider（切换器）**：console/web/theme.js 在 head 内同步加载（无 defer），首帧前把 localStorage 的 edge-theme 写入 documentElement.dataset.theme；默认浅色，不跟随系统 prefers-color-scheme；挂载 .theme-toggle 按钮，文案显示点击后要切到的主题；暴露 window.edgeTheme 的 get/set 并跨标签同步。按钮宿主按优先级逐个 querySelector，不写入会被页面脚本重写 textContent 的元素。

**工具**：

- scripts/console_theme_tokens.py 提供 report / apply / check 三种模式；check 校验所有样式表颜色要么是令牌、要么命中舞台/导航/图例白名单。
- scripts/console_theme_screenshots.mjs 与 scripts/console_theme_probe.js 用本地静态服务加无头 Edge CDP，按页按主题出图，并把可见文本的 WCAG 2.1 AA 对比度与内联颜色样式写成 contrast.json；--strict 时低于阈值即非零退出。渐变背景按色标逐个评估，不透明色标会遮住其后图层，避免把装饰高光误判为缺陷。

**边界**：本 SDD 只改前端静态资源，不触碰 console/server、任务终态、事件契约与 deploy/robot（后者仍只由 scripts/release_robot.py 投影）。

## 验收与证据

- **AC-1** 两套令牌名字集合一致，且都声明 color-scheme。命令：python -m unittest tests.test_console_theme -v。
- **AC-2** 6 个页面（index、campus-mission、exploration-mission、field-review、review-compare、calibration-studio）都在 head 结束前同步加载 theme.js，且 theme.css 是最后一张样式表；页面不再保留 color-scheme 的 meta。命令同 AC-1。
- **AC-3** 任何样式表都不得出现自引用别名（形如 --x: var(--x)）或 var(None)。命令同 AC-1。
- **AC-4** 令牌审计通过。命令：python scripts/console_theme_tokens.py check，期望输出 console theme tokens consistent。
- **AC-5** 9 个采集入口（index 的 5 个页签加 campus-mission、exploration-mission、field-review、review-compare 四个独立页面）乘 2 主题共 18 个组合，可见文本无一低于 WCAG 2.1 AA（大字 3:1、正文 4.5:1），且页面脚本注入的 DOM 内联颜色为 0 处。calibration-studio.html 是 0 秒跳转页，只由 AC-2 校验接线，探针采集的是它跳转到的 index.html#calibration。命令：node scripts/console_theme_screenshots.mjs artifacts/verification/console-theme/v7 --theme both --strict，退出码 0。证据：artifacts/verification/console-theme/v7/contrast.json 与同目录 18 张截图。
- **AC-6** 浅色默认不变、切换结果跨刷新保持。证据：v7 目录下同页的 light 与 dark 截图对照。

未验证：真实后端下的长列表、地图瓦片与点云着色在两套主题下的观感；本轮截图均在无后端（HTTP 404）状态下采集。

## 迁移与回退

- 页面侧无需迁移：旧页面只要在 head 结束前加 theme.js、在自身样式表后加 theme.css 即可；未接入的页面保持原样。
- 回退入口：从 6 个页面移除 theme.js 与 theme.css 引用，并把 console/web 下的样式表还原到本次改动前的提交。theme.css、theme.js 与三个脚本可整体删除，不影响后端。
- 已知限制：浅色主题是按语义重新设计的，不是逐像素还原。首次令牌化时脚本在写清单阶段中断，11 个样式表已落盘改写，原始色值无法从 HEAD、未跟踪文件或 deploy/robot 复原，因此浅色以原主色（墨绿 #115b50、荧光绿 #c8f17c）为基准重新定义。
- 缓存：仅 index.html 使用版本号参数，本次把改动的样式表与主题文件各升一个补丁位；其余页面用相对路径，无缓存参数。

## 变更记录

- 2026-12-04 新增 SDD-081：新增 console/web/theme.css、console/web/theme.js、scripts/console_theme_tokens.py、scripts/console_theme_screenshots.mjs、scripts/console_theme_probe.js、tests/test_console_theme.py；11 个样式表改为语义令牌；6 个页面接入主题与切换按钮。
- 修复：页面别名块自引用与 var(None)；--text 误作品牌底文字；--accent 误作正文色；--on-accent 文字缺强调底；舞台色落到普通面板；实心状态底配 -fg 字；theme.css 的 button.primary 覆盖页面品牌渐变。
- 复测命令：python -m unittest tests.test_console_theme tests.test_selection -v；python scripts/console_theme_tokens.py check；node scripts/console_theme_screenshots.mjs artifacts/verification/console-theme/v7 --theme both --strict。
- 结果：令牌审计一致；18 个页面与主题组合的对比度阻断项 0、内联颜色 0；契约测试通过。
- 待验：接入真实后端后复跑同一套截图与对比度门禁。
