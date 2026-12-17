# SDD-150 · 官网中英文双语与按访问者默认语言

## 背景与价值

官网（[docs/site](../site/index.html)，由 `.github/workflows/project-pages.yml` 发布到 `https://sustechwla.github.io/edge-agent-ros/`）的 8 个公开页面只有中文：首页 `index.html`、`lab.html`、`harness.html`、`atlas/index.html`、`explore/index.html`、`missions/index.html`、`survey/index.html`、`survey/raw.html`，另有跳转桩 `player/index.html`。

可复现输入：用 `en-US` 语言、`Europe/Berlin` 时区的浏览器打开任一页面。实际结果：全部中文，页眉没有语言入口。期望结果：默认英文，可切回中文并记住选择。不改的话，海外访问者读不到实验结论和复测入口。

本次解决：共享运行时、每页字典、页眉开关和按访问者自动判定默认语言。不解决：英文的服务端渲染与搜索引擎收录（`og:*`、`twitter:*` 分享标签保持中文）、`player/index.html` 的动态切换（其 CSP `default-src 'none'` 禁止脚本，改为静态双语）、数据文件内容与实验结论本身。

## 设计与契约

### 扩展点与所有者

| 项目 | 本次设计 |
|---|---|
| 扩展入口 | 既有静态站点的页面与页面脚本；新增共享运行时 [i18n.js](../site/i18n.js) 和每页字典 `*.i18n.js`，不新增构建步骤 |
| Definition | 字典条目 `key: [中文, English]`，键为 ASCII 并带页面前缀；运行时 `EdgeI18N.t/put/attr/apply/use/toggle/resolve`、`EdgeI18N.lang` 和事件 `edge:langchange` |
| Provider | `docs/site/i18n.js`（无依赖，在 `<head>` 同步加载）；各页 `<script defer src="<dict>?v=i18n-1">` 在页面脚本之前加载 |
| Consumer | 8 个公开页面及其页面脚本（含 `docs/site-src/*` 的打包产物）；机器人运行时、Console 与任务链路不消费 |
| 状态所有者 | 语言选择写在 `sessionStorage` 与 `localStorage` 的 `edge-agent-lang`；URL `?lang=` 优先；词条由各页字典持有 |
| 上下文与证据 | 页面测试统一 `locale: zh-CN`、`timezoneId: Asia/Shanghai` 以保持原中文断言；静态契约 [site_i18n_contract.mjs](../../tests/site_i18n_contract.mjs) |
| 宿主变更 | 无宿主变更；只改站点静态文件、Pages 工作流和测试选择器 |

### 语言判定与渲染

- 判定顺序：`?lang=zh|en`（同时写入 `sessionStorage`，分享链接在本标签页内保持）→ `sessionStorage`/`localStorage` 的 `edge-agent-lang` → 浏览器首选语言以 `zh` 开头 → 时区属于中国（`Asia/Shanghai`、`Chongqing`、`Harbin`、`Urumqi`、`Kashgar`、`Hong_Kong`、`Macau`、`Taipei`）→ 否则英文；没有任何信息时回退中文。
- 英文模式下运行时给 `<html>` 加 `i18n-pending`，页面样式 `html.i18n-pending body{visibility:hidden}` 隐藏中文标记，`DOMContentLoaded` 应用字典后移除，1.5 s 超时兜底移除。
- 静态文本用 `data-i18n`（仅文本）、`data-i18n-html`（整段 `innerHTML`）、`data-i18n-attr="aria-label:key;…"`；动态文本用 `put`/`attr`；画布文字用 `t()` 并监听 `edge:langchange` 重绘，不重置播放、试算或选中帧。
- 词条缺失（字典加载失败或缓存过期）时，标记元素与 `put`/`attr` 保留已有的中文和属性，不显示键名；`put`/`attr` 可带兜底文本。画布文字由 `t()` 产出，页面脚本不含中文原文，字典缺失时会显示键名。
- `<title>` 与 `<meta name="description">` 随语言切换；`og:*`、`twitter:*` 保持中文。
- 开关：`<button class="lang" type="button" data-lang-toggle data-i18n="chrome.lang.switch" data-i18n-attr="aria-label:chrome.lang.aria">`，位于页眉且窄屏可见。
- 换版：运行时与字典统一带 `?v=i18n-1`；发布后词条变化须同步提升版本标记（本次为首次发布），`tests/site_i18n_contract.mjs` 固定当前标记。

### 生命周期与旧行为

| 场景 | 新请求 | 已受理/在途工作 | 证据、资源与责任方 |
|---|---|---|---|
| 首次打开 | 同步运行时先判定语言；英文先隐藏正文再显示 | 无在途任务；页面初始状态不变 | 浏览器中英文检查与截图 |
| 切换语言 | `toggle()` 就地重绘标记文本与属性并派发 `edge:langchange` | 播放、试算、选中帧等状态保持 | 浏览器检查 |
| 字典缺失或过期 | 静态标记保留中文，不显示键名；`t()` 回退到中文原文或给定兜底 | 已有交互不受影响 | 契约测试 |
| 存储不可用 | 读写存储失败时忽略，只影响记忆，不影响显示 | — | 契约测试 |
| 旧页面与旧缓存 | 无 `data-i18n` 标记的旧页面不受运行时影响 | — | Pages 工作流 |
| 回退 | 撤销本次改动即回到单语页面 | — | Git 回退 |

## 验收与证据

| AC | 输入 / 故障 | 可独立观察的预期 | 测试入口 | 实测结果 / 证据 |
|---|---|---|---|---|
| AC-1 | `en-US` + `Europe/Berlin` 打开 8 个页面 | 默认英文，页眉开关可切回中文，刷新后保持 | 契约测试、浏览器检查 | 通过。浏览器检查 8 页 × 2 视口 × 5 场景共 712 项全部 PASS、0 FAIL；默认英文，切回中文写入 `edge-agent-lang`，刷新与跨页保持 |
| AC-2 | `zh-CN` + `Asia/Shanghai` 打开 8 个页面 | 默认中文；默认 HTML 的中文文字、顺序、`href`、`id`、`class` 不变 | 七组站点契约、各页浏览器测试 | 通过。`node --test` 八个契约文件 60/60；9 个页面测试全部 exit 0；基线比对 8 页可见文字、`id`、`href`、`class` 与 `sustech/main` 一致，仅 `explore/index.html` 多一个 `class="find"` 包裹层（样式已抵消） |
| AC-3 | `?lang=en`、`?lang=zh` 分享链接 | 覆盖自动判定，并在本标签页内保持 | 契约测试 | 通过。`zh-CN` 环境带 `?lang=en` 得英文，`en-US` 环境带 `?lang=zh` 得中文；浏览器检查两种链接在 8 页、两种视口均成立 |
| AC-4 | 字典与页面脚本 | 页面脚本无中文；`t`/`put`/`attr` 只用存在的键；每条词条为 `[中文, English]` 且英文不含中文 | `node --test tests/site_i18n_contract.mjs` | 通过，8/8 |
| AC-5 | 原有契约与数据 | 七组站点契约通过；`missions/mission.json`、`endurance.json`、`survey/*.json`、`lab-data.js`、`harness-data.js`、`harness-observer.js` 字节不变 | `node --test tests/site_contract.mjs` 等 | 通过。八个契约文件 60/60；上述数据文件与 `explore/manifest.json`、`*.bin` 在 `git status` 中无改动 |
| AC-6 | 跳转桩 | `player/index.html` 不依赖脚本，保留跳转，同时显示中英文 | 契约测试 | 通过。契约断言该页无 `<script`、保留 `../survey/index.html` 跳转，标题与链接同时含中英文 |
| AC-7 | 词条缺失 | 静态标记保留中文，不显示键名 | 契约测试 | 通过。缺键时标记元素保留已有中文，`put`/`attr` 保留当前文本与属性并可接受兜底文本 |

## 迁移与回退

- 无数据迁移，不涉及机器人运行时、插件或任务数据。
- 发布：合并到 `main` 后由 `Project Pages` 工作流校验并发布；`tests/site_i18n_contract.mjs` 已接入该工作流的路径、稀疏检出和 `node --test` 列表，测试选择器把它归入仓库阶段。
- 回退：整体撤销本次提交即可恢复单语页面；单独删除 `i18n.js`、字典和 `data-i18n*` 标记会留下失效的脚本引用，应优先整体撤销。
- 已知限制：英文仅客户端渲染，搜索引擎与分享卡片仍取中文 HTML；`player/index.html` 静态双语；禁用脚本时页面保持中文；字典缺失时画布上由 `t()` 产出的文字显示键名；时区在中国而浏览器语言不是中文时默认中文（照顾使用英文界面的国内开发者，外国访客在中国境内需手动切换一次，选择会被记住）；错误提示等由动态变量拼装的文本在切换语言后保持产生时的语言。

## 变更记录

- 2026-12-17 基线与计划。基线为 `sustech/main` 5f3b33f，七组站点契约 52 项通过，`node tests/site_home.cjs` 四种视口通过。计划：新增共享运行时与每页字典，改造 8 个公开页面并重建打包页面，补双语契约测试并接入 Pages 工作流，写本规格与索引。本条只记基线，实测见下一条。
- 2026-12-17 实现与实测。8 个公开页面与 `player/index.html` 完成双语改造，新增共享运行时与 7 份字典，双语契约接入 Pages 工作流与测试选择器。复测命令与结果：`node --test` 八个站点契约文件 60/60；`node .ci-results/tools/i18n-check.cjs all --wait 5000 --sweep --shots` 712 项 PASS、0 FAIL；`node .ci-results/tools/home-scroll-check.cjs` 28 项 PASS（旧写法下切换语言会把页面从顶部拉回详情，修复后不动）；`node .ci-results/tools/baseline-compare.cjs` 8 页可见文字、`id`、`href`、`class` 与基线一致，仅 `explore/index.html` 多一个 `class="find"` 包裹层；9 个页面测试全部 exit 0；`python tests/test_selection.py` 32 项、`python scripts/check_sdd.py --base sustech/main`、`python tests/document_contract.py` 4 项、`python tests/repository_contract.py` 7 项通过；`node docs/site-src/{missions,survey,explore}/build.cjs --check` 通过；`git diff --check` 干净。审阅后修正三处：语言切换不再触发窄屏详情滚动，路障提示与路线复用说明的英文措辞。待验范围：`docs/site-src/harness/build.cjs --check` 在本次改动前即与 `harness-scene.js` 不一致（该文件本次未改），未重建；浏览器检查与页面测试只用 Chromium（Edge 无头与 Playwright Chromium），Safari、Firefox 与移动端真机未测；海外真实访问者与搜索引擎收录未测。
