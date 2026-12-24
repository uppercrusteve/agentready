#!/usr/bin/env python
"""agentready: 离线、确定性的 HTML 站点 AI-agent 可读/可操作性审计器。

只读本地静态站点目录（或单个 HTML 文件）：不启动浏览器、不执行 JS、不联网、不调用模型。
检查真实 HTML/DOM 事实与站点根的发现类文件（robots.txt / llms.txt / sitemap.xml /
.well-known/agent-card.json / openapi.json），给出带文件:行:列证据的缺口与修复建议。
不是 SEO lint、不是无障碍合规认证，也不声称与任何第三方扫描器评分一致。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from fnmatch import fnmatch
from html.parser import HTMLParser
from pathlib import Path

__version__ = "0.1.0"
DEFAULT_MIN_SCORE = 60.0
DEFAULT_MAX_PAGES = 30
MAX_FILE_BYTES = 2 * 1024 * 1024
WEIGHTS = {"high": 15, "medium": 8, "low": 3, "info": 0}
VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
SKIP_TEXT = {"script", "style", "template", "head"}
HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
GENERIC_LINK_TEXT = {
    "click here",
    "here",
    "read more",
    "more",
    "learn more",
    "link",
    "this",
    "this link",
    "点击这里",
    "点击此处",
    "这里",
    "更多",
    "了解更多",
    "详情",
    "详情页",
    "点这里",
}
AI_BOTS = [
    "GPTBot",
    "OAI-SearchBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-Web",
    "anthropic-ai",
    "PerplexityBot",
    "Google-Extended",
    "Applebot-Extended",
    "CCBot",
    "Bytespider",
    "Meta-ExternalAgent",
    "cohere-ai",
]
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}
LLMS_LINK_RX = re.compile(r"^- \[[^\]]+\]\([^)]+\)(?::\s*\S.*)?$")


class Element:
    __slots__ = ("tag", "attrs", "line", "col", "parent", "children")

    def __init__(self, tag, attrs, line, col, parent=None):
        self.tag, self.attrs, self.line, self.col, self.parent = (
            tag,
            attrs,
            line,
            col,
            parent,
        )
        self.children = []


class TreeParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Element("#document", {}, 1, 0)
        self.stack = [self.root]
        self.elements = []
        self.parse_errors = 0

    def _node(self, tag, attrs, push):
        line, col = self.getpos()
        node = Element(
            tag,
            {k.lower(): (v if v is not None else "") for k, v in attrs},
            line,
            col,
            self.stack[-1],
        )
        self.stack[-1].children.append(node)
        self.elements.append(node)
        if push and tag not in VOID:
            self.stack.append(node)
        return node

    def handle_starttag(self, tag, attrs):
        self._node(tag, attrs, True)

    def handle_startendtag(self, tag, attrs):
        self._node(tag, attrs, False)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _hidden(node: Element) -> bool:
    return (
        "hidden" in node.attrs
        or node.attrs.get("aria-hidden", "").lower() == "true"
        or bool(HIDDEN_STYLE.search(node.attrs.get("style", "")))
    )


def _collect_text(node, skip=SKIP_TEXT, include_alt=False):
    out = []
    for c in node.children:
        if isinstance(c, str):
            out.append(c)
        elif c.tag in skip or c.tag == "noscript" or _hidden(c):
            continue
        else:
            if include_alt and c.tag == "img":
                alt = c.attrs.get("alt", "").strip()
                if alt:
                    out.append(alt)
            if c.tag == "svg":
                for t in c.children:
                    if isinstance(t, Element) and t.tag == "title":
                        out.append(_collect_text(t, skip=set()))
                continue
            out.append(_collect_text(c, skip=skip, include_alt=include_alt))
    return " ".join(out)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]", text))


def _accessible_name(node: Element, ids: dict[str, Element]) -> str:
    for key in ("aria-label", "title"):
        v = node.attrs.get(key, "").strip()
        if v:
            return v
    labelled = node.attrs.get("aria-labelledby", "").strip()
    if labelled:
        parts = [
            ids[i].attrs.get("aria-label", "") or _collect_text(ids[i])
            for i in labelled.split()
            if i in ids
        ]
        if any(p.strip() for p in parts):
            return _norm(" ".join(parts))
    return _norm(
        _collect_text(node, skip={"script", "style", "template"}, include_alt=True)
    )


def _snippet(node: Element, limit=120) -> str:
    attrs = []
    for k, v in node.attrs.items():
        if k in ("class", "style", "data-reactroot"):
            continue
        attrs.append(f'{k}="{v[:60]}"')
    s = "<" + node.tag + (" " + " ".join(attrs) if attrs else "") + ">"
    return s[:limit]


def _finding(rule, severity, file, line, col, message, evidence="", suggestion=""):
    return {
        "rule": rule,
        "severity": severity,
        "weight": WEIGHTS[severity],
        "file": file,
        "line": line,
        "col": col,
        "message": message,
        "evidence": _norm(evidence)[:160],
        "suggestion": suggestion,
    }


def _capped(findings, rule, severity, file, violations, message, suggestion):
    """violations: [(line, col, evidence)]；每页每规则只计一次分，证据列出前 3 条。"""
    if not violations:
        return
    violations = sorted(violations, key=lambda v: (v[0], v[1]))
    line, col, evidence = violations[0]
    extra = (
        f"（共 {len(violations)} 处：行 "
        + "、".join(str(v[0]) for v in violations[:5])
        + "）"
        if len(violations) > 1
        else ""
    )
    ev = " | ".join(str(v[2]) for v in violations[:3])[:160]
    findings.append(
        _finding(rule, severity, file, line, col, message + extra, ev, suggestion)
    )


def audit_page(path: Path, rel: str) -> tuple[list, dict]:
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        return [
            _finding(
                "page_too_large",
                "low",
                rel,
                1,
                0,
                f"文件超过 {MAX_FILE_BYTES // 1024}KB，跳过内容审计",
                str(len(raw)),
            )
        ], {"file": rel, "skipped": True}
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", "replace")
    parser = TreeParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception as e:  # HTMLParser 很宽容；极端畸形输入给低优先级提示
        parser.parse_errors += 1
        return [
            _finding(
                "html_parse_error",
                "low",
                rel,
                1,
                0,
                f"HTML 解析出现异常（已尽量继续）: {e}",
                text[:80],
            )
        ], {"file": rel}
    els = parser.elements
    by_id = {e.attrs.get("id"): e for e in els if e.attrs.get("id")}
    body = next((e for e in els if e.tag == "body"), parser.root)
    visible = _norm(_collect_text(body))
    words = _word_count(visible)
    findings: list[dict] = []
    scripts = [
        e
        for e in els
        if e.tag == "script"
        and (e.attrs.get("src") or _collect_text(e, skip=set()).strip())
    ]
    app_roots = [
        e
        for e in els
        if (
            e.attrs.get("id", "").lower()
            in ("root", "app", "__next", "__nuxt", "__app")
            or e.attrs.get("data-reactroot") is not None
        )
    ]
    empty_shell = next(
        (e for e in app_roots if not _collect_text(e, skip=set()).strip()), None
    )
    if (words < 20 and scripts) or (
        words < 80
        and scripts
        and empty_shell is not None
        and _word_count(_collect_text(empty_shell, skip=set())) == 0
    ):
        ev = _snippet(empty_shell or scripts[0])
        findings.append(
            _finding(
                "likely_js_rendered",
                "high",
                rel,
                (empty_shell or scripts[0]).line,
                (empty_shell or scripts[0]).col,
                f"初始 HTML 只有 {words} 个可见词且依赖 script/空应用根；不执行 JS 的 agent 可能读不到正文",
                ev,
                "在初始 HTML 输出主要内容/标题/摘要，或使用 SSR/静态预渲染，必要时在 <noscript> 给降级内容",
            )
        )
    # main landmark
    if not any(
        e.tag == "main" or e.attrs.get("role", "").lower() == "main" for e in els
    ):
        html_el = next((e for e in els if e.tag == "html"), None) or parser.root
        findings.append(
            _finding(
                "missing_main_landmark",
                "medium",
                rel,
                html_el.line,
                html_el.col,
                '缺少 <main> 或 role="main" 主内容地标，agent 难以区分正文与导航/页脚',
                _snippet(html_el),
                "用 <main> 包住该页面的唯一主体内容（不要包 header/nav/footer）",
            )
        )
    # language and title
    html_el = next((e for e in els if e.tag == "html"), None)
    if html_el is None or not html_el.attrs.get("lang", "").strip():
        findings.append(
            _finding(
                "missing_lang",
                "low",
                rel,
                (html_el or parser.root).line,
                (html_el or parser.root).col,
                "<html> 缺少 lang 属性，机器难以确认页面语言",
                _snippet(html_el or parser.root),
                '设置 <html lang="zh-CN"> 等真实语言标签',
            )
        )
    title_el = next((e for e in els if e.tag == "title"), None)
    if title_el is None or not _collect_text(title_el, skip=set()).strip():
        findings.append(
            _finding(
                "missing_title",
                "low",
                rel,
                1,
                0,
                "缺少非空 <title>，agent 难以命名该页面",
                "",
                "给出唯一、描述页面主题的 <title>",
            )
        )
    # headings
    heads = [e for e in els if re.fullmatch(r"h[1-6]", e.tag)]
    h1s = [e for e in heads if e.tag == "h1"]
    if not h1s:
        if heads:
            ev, ln, col = _snippet(heads[0]), heads[0].line, heads[0].col
        else:
            ev, ln, col = "<body> no headings", body.line, body.col
        findings.append(
            _finding(
                "no_h1",
                "medium",
                rel,
                ln,
                col,
                "页面没有 <h1>，主主题对机器不可辨",
                ev,
                "为页面主体加一个描述性 <h1>",
            )
        )
    elif len(h1s) > 1:
        findings.append(
            _finding(
                "multiple_h1",
                "low",
                rel,
                h1s[1].line,
                h1s[1].col,
                f"页面有 {len(h1s)} 个 <h1>，主次可能混淆",
                " | ".join(
                    _collect_text(h, skip={"script", "style"})[:40] for h in h1s[:3]
                ),
                "全页保留一个主 <h1>，分区标题降为 <h2>",
            )
        )
    prev = 0
    for h in heads:
        lv = int(h.tag[1])
        if prev and lv > prev + 1:
            findings.append(
                _finding(
                    "heading_level_skip",
                    "low",
                    rel,
                    h.line,
                    h.col,
                    f"标题层级从 h{prev} 跳到 h{lv}，依赖文档大纲的 agent/工具会误判结构",
                    _collect_text(h, skip={"script", "style"})[:80],
                    "补齐中间层级或按顺序使用标题标签",
                )
            )
            break
        prev = lv
    # links
    generic, unnamed_links, pseudo = [], [], []
    for a in (e for e in els if e.tag == "a"):
        href = a.attrs.get("href")
        if href is None:
            continue
        name = _accessible_name(a, by_id)
        if not name:
            if not any(
                isinstance(x, Element)
                and x.tag == "img"
                and x.attrs.get("alt", "").strip()
                for x in a.children
            ):
                unnamed_links.append((a.line, a.col, _snippet(a)))
        else:
            explicit = bool(
                a.attrs.get("aria-label", "").strip()
                or a.attrs.get("title", "").strip()
            )
            if not explicit and name.lower().strip(" .。!！") in GENERIC_LINK_TEXT:
                generic.append((a.line, a.col, f"{_snippet(a)} text={name!r}"))
        if href.strip().lower().startswith("javascript:") or (
            href.strip() == "#" and a.attrs.get("role", "").lower() != "button"
        ):
            pseudo.append((a.line, a.col, f"{_snippet(a)} href={href!r}"))
    _capped(
        findings,
        "link_no_accessible_name",
        "medium",
        rel,
        unnamed_links,
        "存在没有可访问名称的链接（图标/空文本）",
        "给链接加可读文本、aria-label 或给内部图片写有意义的 alt",
    )
    _capped(
        findings,
        "generic_link_text",
        "low",
        rel,
        generic,
        "链接文本过于笼统（如 here/read more），agent 无法在不看上下文时知道去处",
        "把链接文本改成目标页面/动作名，或用 aria-label 补充",
    )
    _capped(
        findings,
        "non_navigating_link",
        "low",
        rel,
        pseudo,
        '链接用 href="#" 或 javascript: 伪装按钮，抓取/跟随链接的 agent 会得到空跳转',
        '真实跳转用 URL；页面内动作改用 <button type="button">',
    )
    # images
    no_alt = [
        (e.line, e.col, _snippet(e))
        for e in els
        if e.tag == "img" and "alt" not in e.attrs
    ]
    _capped(
        findings,
        "img_missing_alt",
        "low",
        rel,
        no_alt,
        '存在没有 alt 属性的 <img>（装饰图可写 alt=""）',
        '信息图写简洁 alt，纯装饰图写 alt=""',
    )
    # buttons
    no_name_btn = []
    for b in (e for e in els if e.tag == "button"):
        name = _accessible_name(b, by_id)
        if not name:
            no_name_btn.append((b.line, b.col, _snippet(b)))
    _capped(
        findings,
        "button_no_accessible_name",
        "medium",
        rel,
        no_name_btn,
        "存在没有可访问名称的 <button>（纯图标/空文本），agent 不知道点击会发生什么",
        "给按钮加可读文本、aria-label 或 aria-labelledby",
    )
    # form controls inside forms
    label_for = {
        l.attrs.get("for", "").strip()
        for l in els
        if l.tag == "label" and l.attrs.get("for", "").strip()
    }

    def inside_label(e):
        p = e.parent
        while p is not None:
            if p.tag == "label":
                return True
            p = p.parent
        return False

    unlabeled, unnamed, bad_action, pwd_get = [], [], [], []
    for form in (e for e in els if e.tag == "form"):
        action = form.attrs.get("action", "").strip()
        if not action or action == "#" or action.lower().startswith("javascript:"):
            bad_action.append((form.line, form.col, _snippet(form)))
        method = form.attrs.get("method", "get").lower()
        for c in (
            e
            for e in els
            if e.tag in ("input", "select", "textarea") and _is_descendant(e, form)
        ):
            typ = c.attrs.get("type", "text").lower() if c.tag == "input" else c.tag
            if c.tag == "input" and typ in (
                "hidden",
                "submit",
                "button",
                "reset",
                "image",
            ):
                if typ in ("submit", "button", "reset") and not (
                    _accessible_name(c, by_id) or c.attrs.get("value", "").strip()
                ):
                    no_name_btn.append((c.line, c.col, _snippet(c)))
                continue
            has_label = (
                (c.attrs.get("id", "").strip() in label_for)
                or inside_label(c)
                or any(
                    c.attrs.get(k, "").strip()
                    for k in ("aria-label", "aria-labelledby", "title")
                )
            )
            if not has_label:
                unlabeled.append((c.line, c.col, _snippet(c)))
            if not c.attrs.get("name", "").strip():
                unnamed.append((c.line, c.col, _snippet(c)))
            if c.tag == "input" and typ == "password" and method == "get":
                pwd_get.append((form.line, form.col, _snippet(form)))
    _capped(
        findings,
        "form_control_unlabeled",
        "medium",
        rel,
        unlabeled,
        "表单控件缺少 label/aria-label（placeholder 不算标签），agent 难以正确填写",
        "用 <label for> 关联控件，或加 aria-label/aria-labelledby",
    )
    _capped(
        findings,
        "form_control_unnamed",
        "medium",
        rel,
        unnamed,
        "表单控件缺少 name 属性，提交时字段无法被服务端识别",
        "给每个需提交的 input/select/textarea 加稳定 name",
    )
    _capped(
        findings,
        "form_action_missing",
        "medium",
        rel,
        bad_action,
        "表单没有有效 action（空/#/javascript:），agent 不知道向哪里提交",
        '给 <form action="/真实提交路径" method="post"> 明确的提交地址',
    )
    _capped(
        findings,
        "password_form_get",
        "medium",
        rel,
        pwd_get,
        "密码字段所在表单使用 GET，凭据可能进入 URL/日志",
        '密码表单设置 method="post"',
    )
    # structured data
    jsonlds = [
        e
        for e in els
        if e.tag == "script"
        and e.attrs.get("type", "").lower().split(";")[0].strip()
        == "application/ld+json"
    ]
    types = []
    invalid = []
    for s in jsonlds:
        try:
            data = json.loads(_collect_text(s, skip=set()))
            objs = data if isinstance(data, list) else [data]
            for o in objs:
                if isinstance(o, dict) and "@type" in o:
                    types.append(str(o["@type"]))
            if not any(isinstance(o, dict) for o in objs):
                invalid.append((s.line, s.col, "JSON-LD 不是对象/对象数组"))
        except Exception as e:
            invalid.append((s.line, s.col, f"{type(e).__name__}: {e}"))
    if invalid:
        _capped(
            findings,
            "jsonld_invalid",
            "medium",
            rel,
            invalid,
            "JSON-LD 结构化数据无法解析，agent 读不到实体/动作含义",
            "修正 JSON 语法并用 schema.org 的 @context/@type 描述实体",
        )
    elif not types:
        findings.append(
            _finding(
                "jsonld_missing",
                "low",
                rel,
                1,
                0,
                "页面没有 schema.org JSON-LD，机器需要靠猜来理解页面实体/动作",
                "",
                "按页面真实内容加 WebSite/Article/Product/FAQPage/Organization 等 JSON-LD，不要编造未展示的数据",
            )
        )
    return findings, {
        "file": rel,
        "words": words,
        "scripts": len(scripts),
        "headings": [h.tag for h in heads],
        "jsonld_types": types,
        "forms": sum(1 for e in els if e.tag == "form"),
        "links": sum(1 for e in els if e.tag == "a"),
    }


def _is_descendant(node: Element, ancestor: Element) -> bool:
    p = node.parent
    while p is not None:
        if p is ancestor:
            return True
        p = p.parent
    return False


# ---------------------------------------------------------------- site-level sidecars


def _parse_robots(text: str):
    groups, cur, sitemaps = [], None, []
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip().lower(), val.strip()
        if key == "sitemap":
            sitemaps.append((no, val))
        elif key == "user-agent":
            if cur is None or cur["rules"]:
                cur = {"agents": [], "rules": []}
                groups.append(cur)
            cur["agents"].append(val.lower())
        elif key in ("allow", "disallow") and cur is not None:
            cur["rules"].append((key, val, no))
    return groups, sitemaps


def _robots_block(groups, bot: str):
    """返回 (blocked, line, rule)；只判断根路径 '/' 的最长匹配规则。"""
    chosen = [g for g in groups if any(a == bot.lower() for a in g["agents"])]
    if not chosen:
        chosen = [g for g in groups if "*" in g["agents"]]
    if not chosen:
        return False, 0, ""
    best = None  # (length, allow_bool, line, pattern)
    for g in chosen:
        for kind, pattern, line in g["rules"]:
            if not pattern:
                continue
            anchored = pattern.endswith("$")
            pat = pattern[:-1] if anchored else pattern
            if fnmatch("/", pat) or (not anchored and pat == "/"):
                cand = (len(pattern), kind == "allow", line, pattern)
                if best is None or cand[:2] > best[:2]:
                    best = cand
    if best is None:
        return False, 0, ""
    return (not best[1]), best[2], best[3]


def _check_sidecars(root: Path, findings: list):
    def add(rule, sev, file, line, col, message, evidence="", suggestion=""):
        findings.append(
            _finding(rule, sev, file, line, col, message, evidence, suggestion)
        )

    robots = root / "robots.txt"
    sitemap_line = None
    if not robots.is_file():
        add(
            "robots_missing",
            "low",
            "robots.txt",
            1,
            0,
            "站点根没有 robots.txt；无法显式声明 AI 爬虫策略或 Sitemap 位置",
            "",
            "添加 robots.txt，按真实意愿声明 AI 用户代理规则并列出 Sitemap",
        )
    else:
        rtext = robots.read_text(encoding="utf-8-sig", errors="replace")
        groups, sitemaps = _parse_robots(rtext)
        blocked = []
        for bot in AI_BOTS:
            is_blocked, line, pattern = _robots_block(groups, bot)
            if is_blocked:
                blocked.append(
                    (line, 0, f"{bot} 被 Disallow: {pattern} 阻止（行 {line}）")
                )
        if blocked:
            _capped(
                findings,
                "ai_crawlers_blocked",
                "medium",
                "robots.txt",
                blocked,
                "部分 AI 用户代理在 robots.txt 中被根路径禁止，AI agent 可能无法读取站点",
                "确认是否有意屏蔽这些爬虫；只屏蔽不需要的 bot，并保留内容/搜索类 agent 的 Allow",
            )
        named = {a for g in groups for a in g["agents"]}
        if not any(b.lower() in named for b in AI_BOTS):
            add(
                "robots_no_ai_policy",
                "low",
                "robots.txt",
                1,
                0,
                "robots.txt 没有显式提及任何常见 AI 用户代理；策略只靠通配或未声明",
                "",
                "如希望被 AI agent 正确遵守，可显式列出相关用户代理的 Allow/Disallow",
            )
        sitemap_line = sitemaps[0][0] if sitemaps else None
        if not sitemaps:
            add(
                "robots_no_sitemap",
                "low",
                "robots.txt",
                1,
                0,
                "robots.txt 没有 Sitemap: 行",
                "",
                "若站点有 sitemap.xml，在 robots.txt 写出绝对 URL",
            )
        else:
            for no, val in sitemaps:
                if not re.match(r"^https?://", val):
                    add(
                        "robots_sitemap_not_absolute",
                        "low",
                        "robots.txt",
                        no,
                        0,
                        "Sitemap 值不是绝对 http(s) URL",
                        val,
                        "robots.txt 的 Sitemap 需要完整 URL",
                    )
                    break
        robots_text = rtext
    # sitemap.xml
    sm = root / "sitemap.xml"
    if not sm.is_file():
        add(
            "sitemap_missing",
            "low",
            "sitemap.xml",
            1,
            0,
            "站点根没有 sitemap.xml；agent 难以枚举可抓取页面",
            "",
            "生成 sitemap.xml 并在 robots.txt 中声明",
        )
    else:
        try:
            tree = ET.parse(sm)
            r = tree.getroot()
            tag = r.tag.split("}")[-1].lower()
            locs = [
                e
                for e in r.iter()
                if e.tag.split("}")[-1].lower() == "loc" and (e.text or "").strip()
            ]
            if tag not in ("urlset", "sitemapindex"):
                add(
                    "sitemap_invalid",
                    "medium",
                    "sitemap.xml",
                    1,
                    0,
                    "sitemap.xml 根节点不是 urlset/sitemapindex",
                    tag,
                    "使用标准 sitemap 协议",
                )
            elif not locs:
                add(
                    "sitemap_empty",
                    "medium",
                    "sitemap.xml",
                    1,
                    0,
                    "sitemap.xml 没有任何 <loc> 条目",
                    "",
                    "至少列出站点主要公开页面的绝对 URL",
                )
        except ET.ParseError as e:
            add(
                "sitemap_invalid",
                "medium",
                "sitemap.xml",
                getattr(e, "position", (1, 0))[0],
                0,
                f"sitemap.xml 不是合法 XML: {e}",
                "",
                "修正 XML 语法并用命名空间 http://www.sitemaps.org/schemas/sitemap/0.9",
            )
    # llms.txt
    llms = next(
        (p for p in (root / "llms.txt", root / "llms-full.txt") if p.is_file()), None
    )
    llms_name = "llms.txt"
    if llms is None:
        add(
            "llms_txt_missing",
            "low",
            "llms.txt",
            1,
            0,
            "站点根没有 llms.txt；agent 没有面向 LLM 的精选页面/入口索引（可选，但有助于发现关键内容）",
            "",
            "可选：在站点根放 llms.txt，给出站点标题、简短摘要与带说明的关键链接",
        )
    else:
        llms_name = llms.name
        ltext = llms.read_text(encoding="utf-8-sig", errors="replace")
        llines = ltext.splitlines()
        nonempty = [(i + 1, l.strip()) for i, l in enumerate(llines) if l.strip()]
        if len(ltext.encode("utf-8")) > 100 * 1024:
            add(
                "llms_txt_large",
                "low",
                llms_name,
                1,
                0,
                "llms.txt 超过 100KB，可能不够精炼",
                str(len(ltext.encode("utf-8"))),
                "把长尾细节放 llms-full.txt，主索引保持精选",
            )
        if not nonempty or not nonempty[0][1].startswith("# "):
            add(
                "llms_txt_no_title",
                "medium",
                llms_name,
                1,
                0,
                "llms.txt 第一行非空内容不是 '# 标题'",
                nonempty[0][1][:80] if nonempty else "",
                "按 llms.txt 约定以 '# 站点/项目名' 开头",
            )
        title_no = nonempty[0][0] if nonempty else 1
        has_summary = any(
            l.startswith(">") and l[1:].strip()
            for no, l in nonempty
            if no > title_no and not l.startswith("##")
        )
        if not has_summary:
            add(
                "llms_txt_no_summary",
                "low",
                llms_name,
                title_no,
                0,
                "llms.txt 缺少 '>' 引用格式的摘要",
                "",
                "在标题后加一段 > 摘要，说明站点是什么、适合谁",
            )
        links, malformed, h2s = 0, [], 0
        for no, l in nonempty:
            if l.startswith("## "):
                h2s += 1
            elif l.startswith("- "):
                if LLMS_LINK_RX.match(l):
                    links += 1
                else:
                    malformed.append((no, 0, l[:100]))
        if malformed:
            _capped(
                findings,
                "llms_txt_malformed",
                "medium",
                llms_name,
                malformed,
                "llms.txt 的链接条目不是 '- [名称](URL): 说明' 形式",
                "每个链接用 Markdown 列表项，URL 后用冒号写一句真实说明",
            )
        if links == 0:
            add(
                "llms_txt_no_links",
                "medium",
                llms_name,
                1,
                0,
                "llms.txt 没有任何合法链接条目",
                "",
                "至少列出核心页面/文档的 Markdown 链接；不要列出不存在的页面",
            )
    # A2A agent card
    card = next(
        (
            p
            for p in (
                root / ".well-known" / "agent-card.json",
                root / ".well-known" / "agent.json",
            )
            if p.is_file()
        ),
        None,
    )
    if card is None:
        add(
            "agent_card_missing",
            "low",
            ".well-known/agent-card.json",
            1,
            0,
            "没有 .well-known/agent-card.json（A2A agent 卡片）；若站点提供可调用 agent，应发布机器可读名片",
            "",
            "可选：如暴露 A2A agent，在 .well-known/agent-card.json 放合法 JSON，至少含 name/description/url/version",
        )
    else:
        rel = card.relative_to(root).as_posix()
        try:
            data = json.loads(card.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("顶层不是 JSON 对象")
            missing = [
                k
                for k in ("name", "description", "url", "version")
                if not (isinstance(data.get(k), str) and data.get(k).strip())
            ]
            if missing:
                add(
                    "agent_card_incomplete",
                    "medium",
                    rel,
                    1,
                    0,
                    "agent card 缺少基本字段: " + ", ".join(missing),
                    "",
                    "补齐 name/description/url/version；按你采用的 A2A 版本补齐 capabilities/skills 等字段",
                )
        except Exception as e:
            add(
                "agent_card_invalid",
                "high",
                rel,
                1,
                0,
                f"agent card 不是合法 JSON 对象: {type(e).__name__}: {e}",
                "",
                "修正 JSON 并对照 A2A 规范验证字段",
            )
    # openapi (optional)
    for cand in (root / "openapi.json", root / ".well-known" / "openapi.json"):
        if cand.is_file():
            rel = cand.relative_to(root).as_posix()
            try:
                data = json.loads(cand.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict) or not (
                    ("openapi" in data or "swagger" in data)
                    and isinstance(data.get("paths"), dict)
                    and data["paths"]
                ):
                    add(
                        "openapi_incomplete",
                        "low",
                        rel,
                        1,
                        0,
                        "openapi.json 缺少 openapi/swagger 版本或非空 paths",
                        "",
                        "按 OpenAPI 规范提供版本与至少一个真实路径",
                    )
            except Exception as e:
                add(
                    "openapi_invalid",
                    "medium",
                    rel,
                    1,
                    0,
                    f"openapi.json 无法解析: {type(e).__name__}: {e}",
                    "",
                    "修正 JSON/OpenAPI 结构",
                )
            break
    return {
        "robots": robots.is_file(),
        "sitemap": sm.is_file(),
        "llms_txt": llms.name if llms else None,
        "agent_card": card.relative_to(root).as_posix() if card else None,
    }


def collect_pages(root: Path, max_pages: int):
    files = []
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in (".html", ".htm"):
            continue
        rel_parts = p.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        files.append(p)
    files.sort(
        key=lambda p: (
            0 if p.name.lower() in ("index.html", "index.htm") else 1,
            p.relative_to(root).as_posix(),
        )
    )
    return files[:max_pages], max(0, len(files) - max_pages)


def audit_site(
    target: Path,
    max_pages: int = DEFAULT_MAX_PAGES,
    min_score: float = DEFAULT_MIN_SCORE,
) -> dict:
    if not target.exists():
        raise FileNotFoundError(str(target))
    if target.is_file():
        root = target.parent
        pages = [target]
        skipped = 0
    else:
        root = target
        pages, skipped = collect_pages(root, max_pages)
    findings, page_stats = [], []
    for p in pages:
        rel = p.relative_to(root).as_posix()
        f, meta = audit_page(p, rel)
        findings.extend(f)
        page_stats.append(meta)
    if not pages:
        findings.append(
            _finding(
                "no_html_pages",
                "high",
                ".",
                1,
                0,
                "在目标目录里没有找到 .html/.htm 页面",
                "",
                "传入站点构建目录或单个 HTML 文件",
            )
        )
    sidecars = _check_sidecars(root, findings)
    findings.sort(key=lambda f: (f["file"], f["line"], f["col"], f["rule"]))
    penalty = sum(f["weight"] for f in findings)
    score = max(0.0, 100.0 - penalty)
    counts = {
        sev: sum(1 for f in findings if f["severity"] == sev)
        for sev in ("high", "medium", "low", "info")
    }
    passed = counts["high"] == 0 and score >= min_score
    return {
        "tool": "agentready",
        "version": __version__,
        "root": str(target),
        "score": round(score, 1),
        "passed": passed,
        "thresholds": {"min_score": min_score, "max_pages": max_pages},
        "summary": {
            "pages_audited": len(page_stats),
            "pages_skipped": skipped,
            "findings": len(findings),
            **counts,
        },
        "sidecars": sidecars,
        "pages": page_stats,
        "findings": findings,
    }


def format_report(r: dict) -> str:
    s = r["summary"]
    lines = [
        f"agentready {r['version']} · 离线 AI-agent 可读/可操作性审计（静态 HTML，不执行 JS）",
        f"结论: {'通过' if r['passed'] else '有缺口需修复'} | 分数 {r['score']}/100（阈值 {r['thresholds']['min_score']:g}） | 审计 {s['pages_audited']} 页（跳过 {s['pages_skipped']}）",
        f"缺口: high={s['high']} medium={s['medium']} low={s['low']} | 文件探测: robots={r['sidecars']['robots']} sitemap={r['sidecars']['sitemap']} llms.txt={r['sidecars']['llms_txt']} agent_card={r['sidecars']['agent_card']}",
        "",
    ]
    if not r["findings"]:
        lines.append(
            "没有发现规则命中；这只是静态启发式通过，不保证真实 agent 可完成所有任务。"
        )
    else:
        for f in r["findings"]:
            ev = f" — {f['evidence']}" if f["evidence"] else ""
            lines.append(
                f"[{f['severity'].upper()}] {f['file']}:{f['line']}:{f['col']} · {f['rule']}: {f['message']}{ev}"
            )
            if f["suggestion"]:
                lines.append(f"    修: {f['suggestion']}")
        lines.append("")
        lines.append(
            "先修 high，再看 medium；修复后重跑。没有 headless 浏览器执行结果，也没有语义判断。"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    p = argparse.ArgumentParser(
        prog="agentready",
        description="离线审计静态站点是否对 AI agent 可读/可操作：HTML、robots、llms.txt、sitemap、agent-card 等带证据缺口。",
    )
    p.add_argument("target", help="站点目录（扫描其中 .html/.htm）或单个 HTML 文件")
    p.add_argument("--json", action="store_true", help="输出机读 JSON")
    p.add_argument(
        "--max-pages",
        type=int,
        default=DEFAULT_MAX_PAGES,
        help=f"最多审计页面数（默认 {DEFAULT_MAX_PAGES}）",
    )
    p.add_argument(
        "--min-score",
        type=float,
        default=DEFAULT_MIN_SCORE,
        help=f"通过分数下限（默认 {DEFAULT_MIN_SCORE:g}）；有 high 永不通过",
    )
    p.add_argument("--version", action="version", version=f"agentready {__version__}")
    args = p.parse_args(argv)
    if args.max_pages <= 0 or args.min_score < 0:
        print(
            "agentready: max-pages 与 min-score 必须 >= 0（max-pages 需为正）",
            file=sys.stderr,
        )
        return 2
    try:
        result = audit_site(Path(args.target), args.max_pages, args.min_score)
    except OSError as e:
        print(f"agentready: 读不了目标: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_report(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
