import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import agentready as ar


CLEAN_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<title>Acme Docs</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"WebSite","name":"Acme"}</script>
</head>
<body>
<header><nav><a href="/docs">文档</a></nav></header>
<main>
<h1>Acme 文档</h1>
<p>这里介绍 Acme 的公开文档与使用入口，内容在静态 HTML 中完整可读。</p>
<h2>快速开始</h2>
<p>用下面的搜索表单查找页面，或阅读后续链接。</p>
<form action="/search" method="post">
<label for="q">搜索</label><input id="q" name="q" type="text">
<button type="submit">搜索</button>
</form>
<img src="diagram.png" alt="架构流程图">
</main>
<footer><a href="/privacy">隐私说明</a></footer>
</body>
</html>
"""
CLEAN_ROBOTS = """User-agent: *
Allow: /

User-agent: GPTBot
Allow: /

Sitemap: https://example.com/sitemap.xml
"""
CLEAN_SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://example.com/</loc></url></urlset>
"""
CLEAN_LLMS = """# Acme Docs

> Acme 的公开文档与使用入口。

## Docs

- [Quickstart](https://example.com/docs/quickstart): 五分钟上手
"""
CLEAN_CARD = {
    "name": "Acme Support",
    "description": "Answers Acme product questions",
    "url": "https://example.com/agent",
    "version": "1.0.0",
}


def write_site(root: Path, pages=None, sidecars=None):
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in (
        pages if pages is not None else {"index.html": CLEAN_HTML}
    ).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    files = {
        "robots.txt": CLEAN_ROBOTS,
        "sitemap.xml": CLEAN_SITEMAP,
        "llms.txt": CLEAN_LLMS,
        ".well-known/agent-card.json": json.dumps(CLEAN_CARD),
    }
    if sidecars is not None:
        for k, v in sidecars.items():
            if v is None:
                files.pop(k, None)
            else:
                files[k] = v
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def rules(result):
    return [f["rule"] for f in result["findings"]]


def page_findings(html, rel="index.html"):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / rel
        p.write_text(html, encoding="utf-8")
        return ar.audit_page(p, rel)


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ar.main(argv)
    return code, out.getvalue(), err.getvalue()


class AgentReadyTest(unittest.TestCase):
    def test_clean_site_passes_with_full_score(self):
        with tempfile.TemporaryDirectory() as td:
            write_site(Path(td))
            r = ar.audit_site(Path(td))
        self.assertTrue(r["passed"], r["findings"])
        self.assertEqual(r["score"], 100.0)
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["summary"]["pages_audited"], 1)
        self.assertEqual(
            r["sidecars"],
            {
                "robots": True,
                "sitemap": True,
                "llms_txt": "llms.txt",
                "agent_card": ".well-known/agent-card.json",
            },
        )
        self.assertEqual(r["pages"][0]["jsonld_types"], ["WebSite"])
        # 不是 SEO lint：clean fixture 没有 meta description/canonical/OG，仍应通过
        self.assertNotIn("meta", CLEAN_HTML.lower().replace("<head>", ""))

    def test_clean_site_cli_json_and_human_output(self):
        with tempfile.TemporaryDirectory() as td:
            write_site(Path(td))
            code, out, err = run_cli([td, "--json"])
            self.assertEqual(code, 0, err)
            data = json.loads(out)
            self.assertTrue(data["passed"])
            self.assertEqual(data["tool"], "agentready")
            code2, out2, _ = run_cli([td])
            self.assertEqual(code2, 0)
            self.assertIn("通过", out2)
            self.assertIn("agentready", out2)

    def test_js_only_shell_is_high_finding(self):
        html = """<!doctype html><html lang="en"><head><title>App</title></head>
<body><div id="root"></div><script src="/app.js"></script></body></html>"""
        findings, meta = page_findings(html)
        high = [f for f in findings if f["rule"] == "likely_js_rendered"]
        self.assertEqual(len(high), 1)
        self.assertEqual(high[0]["severity"], "high")
        self.assertEqual(high[0]["line"], 2)
        self.assertIn('id="root"', high[0]["evidence"])
        # hidden/noscript text does not rescue a JS shell
        html_hidden = html.replace(
            '<div id="root"></div>',
            '<div id="root"></div><noscript>Enable JS please read docs</noscript><script>var x="ignored prose here";</script>',
        )
        f2, _ = page_findings(html_hidden)
        self.assertIn("likely_js_rendered", [f["rule"] for f in f2])

    def test_landmarks_lang_title_headings(self):
        html = """<html><head></head><body><div><h2>Topic</h2><h4>Deep</h4></div></body></html>"""
        fs, _ = page_findings(html)
        rs = [f["rule"] for f in fs]
        for rule in (
            "missing_main_landmark",
            "missing_lang",
            "missing_title",
            "no_h1",
            "heading_level_skip",
        ):
            self.assertIn(rule, rs, rule)
        self.assertTrue(all(f["line"] >= 1 for f in fs))
        # single h1 + h2 + h3 does not trigger heading_level_skip; multiple h1 flagged low
        good = '<html lang="zh"><head><title>T</title></head><body><main><h1>A</h1><h2>B</h2><h3>C</h3></main></body></html>'
        rg = [f["rule"] for f in page_findings(good)[0]]
        self.assertNotIn("heading_level_skip", rg)
        multi = '<html lang="zh"><head><title>T</title></head><body><main><h1>A</h1><h1>B</h1></main></body></html>'
        rm = [f["rule"] for f in page_findings(multi)[0]]
        self.assertIn("multiple_h1", rm)

    def test_link_accessible_names_generic_text_and_pseudo_links(self):
        html = """<html lang="en"><head><title>T</title></head><body><main><h1>T</h1>
<a href="/x"><svg><title>Home</title></svg></a>
<a href="/detail">read more</a>
<a href="#">Do thing</a>
<a href="javascript:void(0)">Run</a>
<a href="/ok" aria-label="Open account settings">Settings</a>
<a href="/labeled">click here</a>
<a href="/img"><img src="i.png" alt="Pricing table"></a>
</main></body></html>"""
        fs, meta = page_findings(html)
        by = {f["rule"]: f for f in fs}
        self.assertIn("generic_link_text", by)
        self.assertIn("non_navigating_link", by)
        # /detail read more + /labeled click here are both generic; aria-label link not counted
        self.assertIn("共 2 处", by["generic_link_text"]["message"])
        self.assertEqual(by["generic_link_text"]["line"], 3)
        self.assertNotIn("link_no_accessible_name", by)
        html2 = '<html lang="en"><head><title>T</title></head><body><main><h1>T</h1><a href="/x"></a><a href="/y"><span></span></a></main></body></html>'
        f2, _ = page_findings(html2)
        self.assertIn("link_no_accessible_name", [f["rule"] for f in f2])
        self.assertEqual(
            sum(1 for f in f2 if f["rule"] == "link_no_accessible_name"), 1
        )

    def test_images_and_buttons(self):
        html = """<html lang="en"><head><title>T</title></head><body><main><h1>T</h1>
<img src="a.png"><img src="b.png" alt=""><img src="c.png" alt="Diagram">
<button><svg viewBox="0 0 1 1"></svg></button>
<button aria-label="Close dialog"></button>
<button type="button">Save</button>
</main></body></html>"""
        fs, _ = page_findings(html)
        by = {f["rule"]: f for f in fs}
        self.assertIn("img_missing_alt", by)
        self.assertEqual(by["img_missing_alt"]["line"], 2)
        self.assertIn("a.png", by["img_missing_alt"]["evidence"])
        self.assertNotIn("b.png", by["img_missing_alt"]["evidence"])
        self.assertIn("button_no_accessible_name", by)
        self.assertEqual(by["button_no_accessible_name"]["line"], 3)

    def test_form_controls_labels_names_actions_password(self):
        html = """<html lang="en"><head><title>T</title></head><body><main><h1>T</h1>
<form action="#" method="get">
<input type="email" placeholder="Email">
<input type="password" name="pw">
<label>Bio <textarea></textarea></label>
<select><option>A</option></select>
<button type="submit"><span></span></button>
</form>
<form action="/submit" method="post"><label>Name <input name="name"></label><input type="hidden" name="csrf" value="x"><input type="submit" value="Send"></form>
</main></body></html>"""
        fs, meta = page_findings(html)
        by = {f["rule"]: f for f in fs}
        for rule in (
            "form_control_unlabeled",
            "form_control_unnamed",
            "form_action_missing",
            "password_form_get",
        ):
            self.assertIn(rule, by, rule)
        # email placeholder doesn't count; select has no label; password has name but no label
        self.assertEqual(
            len([l for l in by["form_action_missing"]["message"] if l == "行"]), 0
        )
        self.assertEqual(meta["forms"], 2)
        # hidden + submit inputs are not flagged as unlabeled/unnamed; wrapped label works
        self.assertIn(
            "共 3 处", by["form_control_unlabeled"]["message"]
        )  # email + password + select; wrapped label not flagged
        html_ok = """<html lang="zh"><head><title>T</title></head><body><main><h1>T</h1>
<form action="/search" method="post"><label for="q">搜索</label><input id="q" name="q" type="text"><button type="submit">搜索</button></form>
</main></body></html>"""
        fs_ok, _ = page_findings(html_ok)
        self.assertNotIn("form_control_unlabeled", [f["rule"] for f in fs_ok])
        self.assertNotIn("form_action_missing", [f["rule"] for f in fs_ok])
        self.assertNotIn("password_form_get", [f["rule"] for f in fs_ok])

    def test_jsonld_invalid_missing_and_valid_types(self):
        base = '<html lang="en"><head><title>T</title>{}</head><body><main><h1>T</h1><p>Hello static docs content here with enough words.</p></main></body></html>'
        missing, _ = page_findings(base.format(""))
        self.assertIn("jsonld_missing", [f["rule"] for f in missing])
        invalid, _ = page_findings(
            base.format(
                '<script type="application/ld+json">{"@type": "Thing", bad}</script>'
            )
        )
        self.assertIn("jsonld_invalid", [f["rule"] for f in invalid])
        valid, meta = page_findings(
            base.format(
                '<script type="application/ld+json">[{"@type":"Article"},{"@type":"FAQPage"}]</script>'
            )
        )
        self.assertNotIn("jsonld_missing", [f["rule"] for f in valid])
        self.assertNotIn("jsonld_invalid", [f["rule"] for f in valid])
        self.assertEqual(meta["jsonld_types"], ["Article", "FAQPage"])

    def test_robots_parser_blocking_allow_override_and_wildcard(self):
        groups, sitemaps = ar._parse_robots(
            "User-agent: *\nDisallow: /\n\nUser-agent: GPTBot\nAllow: /\nDisallow: /private\n\nSitemap: https://x.test/s.xml\n"
        )
        self.assertEqual(sitemaps, [(8, "https://x.test/s.xml")])
        self.assertEqual(
            ar._robots_block(groups, "GPTBot")[0], False
        )  # specific group wins; Allow:/ matches
        self.assertEqual(
            ar._robots_block(groups, "ClaudeBot")[0], True
        )  # wildcard group blocks
        self.assertEqual(
            ar._robots_block(groups, "GPTBot")[1], 5
        )  # winning Allow: / line
        groups2, _ = ar._parse_robots(
            "User-agent: GPTBot\nDisallow: /\nAllow: /$\nUser-agent: ClaudeBot\nDisallow: /\n"
        )
        self.assertEqual(
            ar._robots_block(groups2, "GPTBot")[0], False
        )  # longer Allow:/$ overrides
        self.assertEqual(ar._robots_block(groups2, "ClaudeBot"), (True, 5, "/"))

    def test_robots_and_sitemap_site_findings(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(
                root,
                sidecars={
                    "robots.txt": "User-agent: GPTBot\nDisallow: /\nUser-agent: ClaudeBot\nDisallow: /\nSitemap: /relative.xml\n",
                    "sitemap.xml": "<urlset><url><loc>not closed</urlset>",
                },
            )
            r = ar.audit_site(root)
        by = {}
        for f in r["findings"]:
            by.setdefault(f["rule"], []).append(f)
        self.assertIn("ai_crawlers_blocked", by)
        self.assertIn(
            "Blocked" if False else "GPTBot", by["ai_crawlers_blocked"][0]["evidence"]
        )
        self.assertIn("robots_sitemap_not_absolute", by)
        self.assertIn("sitemap_invalid", by)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(
                root,
                sidecars={
                    "robots.txt": None,
                    "sitemap.xml": None,
                    "llms.txt": None,
                    ".well-known/agent-card.json": None,
                },
            )
            r2 = ar.audit_site(root)
        rs2 = rules(r2)
        for rule in (
            "robots_missing",
            "sitemap_missing",
            "llms_txt_missing",
            "agent_card_missing",
        ):
            self.assertIn(rule, rs2)
        self.assertLess(
            r2["score"], 100
        )  # missing optional sidecars cost low-severity points
        self.assertTrue(r2["passed"])  # low findings alone don't block pass

    def test_llms_txt_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(
                root,
                sidecars={
                    "llms.txt": "# T\n\nNo blockquote\n\n- bad link line\n- [Ok](https://example.com/a): real desc\n"
                },
            )
            r = ar.audit_site(root)
        rs = rules(r)
        self.assertIn("llms_txt_no_summary", rs)
        self.assertIn("llms_txt_malformed", rs)
        self.assertNotIn("llms_txt_no_title", rs)
        self.assertNotIn("llms_txt_no_links", rs)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(root, sidecars={"llms.txt": "no title\n> summary\n"})
            r2 = ar.audit_site(root)
        rs2 = rules(r2)
        self.assertIn("llms_txt_no_title", rs2)
        self.assertIn("llms_txt_no_links", rs2)

    def test_agent_card_and_openapi(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(root, sidecars={".well-known/agent-card.json": "{bad json"})
            r = ar.audit_site(root)
        self.assertIn("agent_card_invalid", rules(r))
        self.assertFalse(r["passed"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(
                root,
                sidecars={
                    ".well-known/agent-card.json": json.dumps({"name": "X"}),
                    "openapi.json": "{bad",
                },
            )
            r2 = ar.audit_site(root)
        self.assertIn("agent_card_incomplete", rules(r2))
        self.assertIn("openapi_invalid", rules(r2))
        # legacy agent.json accepted; valid openapi accepted
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(
                root,
                sidecars={
                    ".well-known/agent-card.json": None,
                    ".well-known/agent.json": json.dumps(CLEAN_CARD),
                    "openapi.json": json.dumps(
                        {"openapi": "3.1.0", "paths": {"/x": {}}}
                    ),
                },
            )
            r3 = ar.audit_site(root)
        self.assertNotIn("agent_card_missing", rules(r3))
        self.assertNotIn("openapi_incomplete", rules(r3))
        self.assertEqual(r3["sidecars"]["agent_card"], ".well-known/agent.json")

    def test_max_pages_limit_and_index_first(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(
                root,
                pages={
                    "index.html": CLEAN_HTML,
                    "a.html": CLEAN_HTML,
                    "b.html": CLEAN_HTML,
                    "z/c.html": CLEAN_HTML,
                },
                sidecars={},
            )
            r = ar.audit_site(root, max_pages=2)
        self.assertEqual(r["summary"]["pages_audited"], 2)
        self.assertEqual(r["summary"]["pages_skipped"], 2)
        self.assertEqual([p["file"] for p in r["pages"]], ["index.html", "a.html"])

    def test_malformed_html_does_not_crash_and_deterministic(self):
        html = "<html lang='en'><head><title>T</title></head><body><main><h1>Title</h1><p>enough static words here for content</p><div><span></main></body>"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(root, pages={"index.html": html}, sidecars={})
            r1 = ar.audit_site(root)
            r2 = ar.audit_site(root)
        self.assertEqual(
            json.dumps(r1, sort_keys=True, ensure_ascii=False),
            json.dumps(r2, sort_keys=True, ensure_ascii=False),
        )
        self.assertIsInstance(r1["score"], float)

    def test_thresholds_empty_dir_and_invalid_cli(self):
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "empty"
            empty.mkdir()
            code, out, _ = run_cli([str(empty)])
            self.assertEqual(code, 1)
            self.assertIn("no_html_pages", out)
            for argv in (
                [str(Path(td) / "missing")],
                [str(empty), "--max-pages", "0"],
                [str(empty), "--min-score", "-1"],
            ):
                code, _, err = run_cli(argv)
                self.assertEqual(code, 2, argv)
                self.assertTrue(err.strip())
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_site(root)
            code, out, _ = run_cli([str(root / "index.html"), "--json"])
            self.assertEqual(code, 0)
            data = json.loads(out)
            # single file: sidecars in same folder, one page audited
            self.assertEqual(data["summary"]["pages_audited"], 1)
            code2, _, _ = run_cli([str(root / "index.html"), "--min-score", "100.5"])
            self.assertEqual(code2, 1)

    def test_file_input_single_page_and_report_sections(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "page.html"
            p.write_text(
                '<html><head></head><body><div id="root"></div><script src="a.js"></script></body></html>',
                encoding="utf-8",
            )
            r = ar.audit_site(p)
            self.assertEqual(r["summary"]["pages_audited"], 1)
            text = ar.format_report(r)
            self.assertIn("agentready", text)
            self.assertIn("HIGH", text)
            self.assertIn("修:", text)


if __name__ == "__main__":
    unittest.main()
