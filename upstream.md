# upstream — agentready

## 借鉴了谁

- 主上游：`erkamyaman/is-agent-ready`（GitHub: https://github.com/erkamyaman/is-agent-ready ，MIT，雷达采集时 63 stars、9 forks，创建于 2026-12-19，pushedAt 2026-12-23；描述 "Make your website agent-ready. Rust CLI and agent skill."）。
- 选题信号：2026-12-24 `radar/2026-12-24/raw.json` 由 `search:skills created:>2026-12-17 stars:>5` 收录，`scored.json` 为 B 档 44.8（push≤3d、new、permissive）。同日 A 档以大型 skill 合集为主，真正新且窄的站点侧需求是「让网站对 AI agent 可读/可操作」；该类工具面向网站主人与开发者，离线可测、受众广，且我们的已发布仓库里没有同类静态审计器。

## 借鉴了什么

- 仅借鉴问题域与两个切入点（来自其公开 README 的前段）：
  1. 网站需要让 AI agent 可读/可操作，而不仅是让人浏览；
  2. agent-readiness 包含机器可读的发现/能力声明（其 README 提到 Cloudflare 扫描器的 **A2A Agent Card check**；我们没有该扫描器，因此在工具里把 `.well-known/agent-card.json` 作为可选的静态发现文件来检查）。
- 没有读取或复制其 Rust 源码、规则清单/原文、评分公式、截图、Excel 对比数据或 skill 文本。`agentready` 的每条规则、证据格式、阈值与分数都是本仓独立设计的，依据是公开 Web 约定：
  - HTML 语义地标/标题/表单标签/可访问名称（HTML Living Standard、WAI-ARIA 常见约定）；
  - robots.txt 用户代理组与 Allow/Disallow 最长匹配（RFC 9309 思路，仅根路径 `/` 简化实现）；
  - Sitemap 协议（urlset/sitemapindex、`<loc>`、绝对 URL）；
  - llms.txt 公开约定（`# 标题`、`> 摘要`、`##` 小节、`- [名称](URL): 说明` 链接）；
  - A2A Agent Card 基本字段（`.well-known/agent-card.json` 或旧 `agent.json` 的 `name/description/url/version`；仅作基本形状校验）；
  - schema.org JSON-LD（只解析语法与 `@type`）；
  - OpenAPI/Swagger 基本形状（版本字段 + 非空 `paths`）。

## 许可

- 上游 `erkamyaman/is-agent-ready`：MIT（GitHub API `license.spdx_id = MIT`）。
- 本仓 `agentready`：MIT，见 `LICENSE`，版权人 `agentready contributors`。
- 仅使用 Python 标准库（`html.parser`、`xml.etree.ElementTree`、`fnmatch`、`json`、`argparse` 等），无第三方依赖；无许可证冲突，无 vendor 代码。

## 我们加了什么 / 原创边界

- 一个完全离线、确定性、零依赖的 Python 单文件审计器，适合放进站点构建后检查或 CI；不联网、不执行 JS、不启动浏览器、不调用模型，也不依赖任何第三方扫描服务。
- 自写 HTML 节点树 + 行列号定位、可见文本提取（排除脚本/样式/模板/noscript/隐藏节点）、可访问名称解析（aria-label/labelledby/title/内部图片 alt/SVG title）、表单语义检查（label for、包裹 label、字段 name、form action、密码 GET）、链接/按钮/图片/标题检查、JSON-LD 语法与类型提取。
- 自写站点发现层：robots 组与根路径最长匹配（含 `Allow: /$` 覆盖 `Disallow: /` 与 `*` 通配组）、sitemap XML、llms.txt 结构、A2A agent card、OpenAPI 的基本形状检查；这些是上游 README 未给出细节的独立实现。
- 统一证据模型（`rule/severity/weight/file/line/col/message/evidence/suggestion`）、分数与 high 一票否决、`--json`、`--max-pages`/`--min-score`、确定性输出、跳过计数与 16 个离线 unittest。
- 明确边界：不是泛泛 SEO lint，不是 WCAG 合规认证，不保证与 Cloudflare/其他扫描器评分一致；不实际执行表单、不验证 A2A agent 是否在线、不检查 robots 非根路径、不判断 llms.txt 内容真伪；没有 `llms.txt`/agent card 只作 low 建议。
