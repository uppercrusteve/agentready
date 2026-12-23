# agentready [![CI](https://github.com/uppercrusteve/agentready/actions/workflows/ci.yml/badge.svg)](https://github.com/uppercrusteve/agentready/actions/workflows/ci.yml)

离线、确定性、只读的站点审计器：检查一个静态网站对 AI Agent 是否**可读、可解析、可操作**，给出带 `文件:行:列` 证据的具体缺口——不是泛泛 SEO lint，也不执行 JavaScript。

> **TL;DR (English):** agentready is a zero-dependency Python CLI that audits a saved static website (HTML pages plus optional `robots.txt`, `sitemap.xml`, `llms.txt`, `.well-known/agent-card.json`, `openapi.json`) for AI-agent readability and operability. It reports concrete, line-numbered gaps: JS-only shells, missing `<main>`/`<h1>`/`lang`, unnamed controls or buttons, generic/pseudo links, missing labels/`name`/actions, AI-crawler blocks, malformed `llms.txt` or agent cards. It is heuristic and static only: no browser, no JS execution, no network, no LLM, no third-party scanner parity, and not an SEO or accessibility-compliance audit.

## 做什么

一个 AI agent 来访问网站时，通常先拿到初始 HTML、按链接/表单寻找入口，然后读 `robots.txt`、sitemap 或站点提供的 LLM/agent 发现文件。`agentready` 把这条路径上**静态可验证**的缺口列出来，每条带文件、行号、列号、证据片段和修复建议：

**页面级（对每个 `.html/.htm` 页面）**
- `likely_js_rendered`（high）：初始 HTML 可见正文几乎为空、又有 script/空的应用根（`#root`/`#app`/`#__next` 等）——不执行 JS 的抓取器/agent 可能读不到内容。
- `missing_main_landmark`（medium）：没有 `<main>`/`role="main"`，正文与导航/页脚混在一起。
- `no_h1` / `multiple_h1` / `heading_level_skip`（medium/low）：主主题不可辨、主标题不唯一或标题层级跳跃。
- `missing_lang` / `missing_title`（low）：机器不知道页面语言/名称。
- `link_no_accessible_name` / `generic_link_text` / `non_navigating_link`（medium/low）：图标链接无可访问名称、只有 `here/read more`、或用 `href="#"`/`javascript:` 伪装按钮。
- `button_no_accessible_name`（medium）：纯图标/空文本按钮，agent 不知道点击会发生什么。
- `img_missing_alt`（low）：`<img>` 缺 `alt` 属性（`alt=""` 视为装饰图）。
- `form_control_unlabeled` / `form_control_unnamed` / `form_action_missing` / `password_form_get`（medium）：表单字段缺 label/aria-label、缺 `name`、表单没有有效 `action`、密码字段用 GET。
- `jsonld_invalid` / `jsonld_missing`（medium/low）：JSON-LD 解析失败，或页面没有任何 schema.org JSON-LD 实体/动作描述。

**站点级（站点根的发现类文件，可选但影响 agent 可达性）**
- `robots.txt`：按 RFC 9309 风格解析 groups，对常见 AI 用户代理（GPTBot、OAI-SearchBot、ChatGPT-User、ClaudeBot、Claude-Web、anthropic-ai、PerplexityBot、Google-Extended、Applebot-Extended、CCBot、Bytespider、Meta-ExternalAgent、cohere-ai）判断根路径 `/` 是否被 `Disallow: /` 阻止（最长匹配；`Allow: /$` 可覆盖）；检查是否显式声明 AI 策略、`Sitemap:` 是否存在且为绝对 URL。
- `sitemap.xml`：XML 合法、根节点是 `urlset`/`sitemapindex` 且至少有一个 `<loc>`。
- `llms.txt`（或 `llms-full.txt`）：是否有 `# 标题`、`>` 摘要、`- [名称](URL): 说明` 格式的链接；标记格式错误行与过大文件（>100KB）。
- `.well-known/agent-card.json`（或旧式 `agent.json`）：若提供，JSON 必须合法且含 `name`/`description`/`url`/`version`；缺失只作低优先级建议（不是每个网站都需要暴露 A2A agent）。
- `openapi.json` / `.well-known/openapi.json`：若存在，检查 `openapi`/`swagger` 版本与非空 `paths`。

## 怎么跑

```bash
python agentready.py path/to/site_dist              # 审计目录（最多 30 个 HTML 页，index 优先）
python agentready.py path/to/page.html              # 只审计单个 HTML 文件（sidecars 取同目录）
python agentready.py path/to/site_dist --json       # 机读 JSON（适合 CI/二次处理）
python agentready.py path/to/site_dist --max-pages 50 --min-score 75
```

零第三方依赖，Python 3.9+。默认分数 `100 - Σ权重`（high=15 / medium=8 / low=3 / info=0），`--min-score` 默认 60；**只要存在任何 high 项就不通过**。退出码：`0` 通过；`1` 有 high 或低于分数阈值；`2` 参数/路径错误。同一目录多次运行输出确定一致（文件按 index 优先、其余相对路径排序；findings 按文件/行/列排序）。

示例报告行：

```
[HIGH] index.html:12:2 · likely_js_rendered: 初始 HTML 只有 3 个可见词且依赖 script/空应用根；不执行 JS 的 agent 可能读不到正文 — <div id="root">
    修: 在初始 HTML 输出主要内容/标题/摘要，或使用 SSR/静态预渲染，必要时在 <noscript> 给降级内容
[MEDIUM] index.html:20:4 · form_control_unlabeled: 表单控件缺少 label/aria-label（placeholder 不算标签），agent 难以正确填写 — <input type="email" placeholder="Email">
    修: 用 <label for> 关联控件，或加 aria-label/aria-labelledby
```

```bash
python -m unittest discover -s . -t .     # 16 个 unittest
```

## CI

GitHub Actions 在 `push`、`pull_request` 与 `workflow_dispatch` 时，用 Python 3.10、3.12、3.13 运行同一套 16 个 unittest；权限最小化为 `permissions: contents: read`，并用 concurrency 取消同一 ref 的旧运行（`.github/workflows/ci.yml`）。上面的 badge 即工作流状态。

## 诚实边界

- **只看静态文件**：不启动无头浏览器、不执行 JS、不拉取 CSS/外部资源、不联网、不解析 SPA 渲染后的 DOM。`likely_js_rendered` 是启发式（初始 HTML 可见词很少且存在 script/空应用根），短页面或注入统计脚本的页面可人工复核后忽略；静态页面也可能因为内容藏在图片/Canvas 里而不可读，本工具不检查图片文字。
- **不是第三方评分复刻**：规则是本仓按公开 Web 约定（HTML/ARIA 命名与地标、robots 排除规则、Sitemap 协议、llms.txt 结构、schema.org JSON-LD、A2A agent card 基本字段、OpenAPI 基本形状）自写的启发式；没有复用 `erkamyaman/is-agent-ready` 的 Rust 代码或其规则原文，也不声称与 Cloudflare 或其他扫描器的分数/等级一致。
- **不是 SEO lint、不是 WCAG 合规认证**：不检查关键词、meta description、canonical、OpenGraph、性能、移动友好、颜色对比度；无障碍检查只覆盖对 agent 解析/操作影响最大的静态命名/标签/地标，真实无障碍与可用性仍需人工和专用工具复核。
- **表单与操作只是静态可发现性**：`<form action>`/`name`/label 合法不代表服务端真能工作；JS 驱动的点击、验证码、登录态、CSRF、多步流程、A2A agent 是否真的响应，需在真实环境验证。`robots.txt` 仅判断根路径 `/` 的最长匹配规则，不模拟完整爬虫或所有路径。
- **发现类文件是可选采用度**：没有 `llms.txt`、`agent-card.json` 或 `openapi.json` 只给 low 建议，不冒充标准强制项；`llms.txt` 检查是结构性的（标题/摘要/链接格式），不判断内容是否真实、是否过期。A2A agent card 字段随版本演进，这里只检查 `name/description/url/version` 这四个基本字段。
- **样本与范围**：默认最多审计 30 个 HTML 页（`--max-pages` 可调，并报告跳过数）；跳过 `.git/node_modules/__pycache__/.venv/venv/.pytest_cache`；单页 >2MB 只记 low 提示不读内容；忽略表格行与脚本/样式/隐藏元素的文本；JSON-LD 只验证是否为合法对象/数组并提取 `@type`，不验证 schema.org 完整性。
- 修复建议是方向性的，不自动改站点、不生成补丁；任何 high 项应先人工确认是否真的影响你的目标 agent，再决定修或接受。

## 上游

- 问题域来自 2026-12-24 nightshift 雷达（`radar/2026-12-24/raw.json` 220 条、`scored.json` 220 条，A/B/C = 12/92/116）的 `erkamyaman/is-agent-ready`（GitHub API 元数据 MIT，雷达时 63 stars，Rust CLI + agent skill，描述 "Make your website agent-ready"，来源 `search:skills created:>2026-12-17 stars:>5`）。
- 该仓 README 展示了用 Cloudflare 的 agent-readiness 扫描器把站点从 25 分提到 100 分、并开启 A2A Agent Card check 的经验。本仓仅借鉴「网站是否对 AI agent 可读/可操作」这一问题域，用 Python 标准库从零实现静态 HTML/发现文件审计，不复制其 Rust 代码、规则文本、截图或数据。详见 `upstream.md`。

## 许可

MIT，见 `LICENSE`。代码、测试与文档为本仓原创。

## 原创

- 完全自写、零第三方依赖的静态 DOM/发现文件审计器：`html.parser` 构建元素树并记录行列号；直接可见文本提取（排除 script/style/noscript/template/隐藏节点）；ARIA/标签可访问名称解析；表单字段 `label/for`、包裹 label、aria-label、`name`、action、密码 GET 检查；链接/按钮/图片/标题/地标检查；JSON-LD 语法与 `@type` 提取。
- 自写 `robots.txt` 解析与 AI 用户代理根路径最长匹配判断（含 `*` 通配组与 `Allow: /$` 覆盖）、sitemap XML 校验、llms.txt 结构校验、A2A agent card/OpenAPI 基本形状校验。
- 统一的证据模型（`rule/severity/weight/file/line/col/message/evidence/suggestion`）、确定性排序、分数/退出码、JSON 输出、页面数上限与跳过统计。
- 16 个 unittest 覆盖：干净站点 100 分通过与 CLI 输出、JS 空壳、地标/语言/标题/标题层级、链接命名/笼统文本/伪链接、图片 alt 与按钮命名、表单 label/name/action/密码 GET、JSON-LD 合法/非法/缺失、robots 组选择与最长匹配、robots/sitemap 站点发现、llms.txt 结构、agent card 合法/缺失/不完整与旧路径、OpenAPI、页面上限与 index 优先、畸形 HTML 不崩与确定性、空目录/非法参数退出码、单文件输入与报告格式。
