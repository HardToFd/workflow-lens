#!/usr/bin/env python3
"""Unit tests for tools/prd_arch_diff extractor and renderer."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from tools.prd_arch_diff import extract_diff_summary as extractor
from tools.prd_arch_diff import render_arch_diff as renderer


class PrdArchDiffTests(unittest.TestCase):
    def test_parse_repo_arg_windows_and_posix(self) -> None:
        self.assertEqual(
            extractor.parse_repo_arg(r"backend-app=D:\work\repo::abc..def"),
            ("backend-app", r"D:\work\repo", "abc..def"),
        )
        self.assertEqual(
            extractor.parse_repo_arg(r"backend-app=D:\work\repo:abc..def"),
            ("backend-app", r"D:\work\repo", "abc..def"),
        )

    def test_classify_file_categories(self) -> None:
        self.assertEqual(extractor.classify_file("sql/ods/ods_table.sql", "M"), "ddl")
        self.assertEqual(
            extractor.classify_file("app/RequestForm/Data/AdManager/SaveForm.php", "A"),
            "boilerplate",
        )
        self.assertEqual(extractor.classify_file("internal/foo/bar.go", "D"), "deleted")
        self.assertEqual(extractor.classify_file("internal/foo/new.go", "A"), "added")
        self.assertEqual(extractor.classify_file("internal/foo/old.go", "M"), "modified")

    def test_reconcile_coverage_pass_and_uncovered_detection(self) -> None:
        diff_summary = {
            "totals": {"repos": 1, "files": 3, "insertions": 120, "deletions": 10},
            "repos": [
                {
                    "name": "app",
                    "mr_url": "https://gitlab.example.com/team/app/-/merge_requests/42",
                    "files": [
                        {"repo": "app", "path": "src/service.php", "added": 80, "deleted": 10, "category": "modified"},
                        {"repo": "app", "path": "src/old.php", "added": 0, "deleted": 0, "category": "deleted"},
                        {"repo": "app", "path": "app/RequestForm/Data/GenForm.php", "added": 40, "deleted": 0, "category": "boilerplate"},
                    ],
                }
            ],
        }
        spec_ok = {
            "prd_id": "PRD-TEST",
            "title": "Test Arch Diff",
            "layout": "layered",
            "nodes": [
                {"id": "svc", "layer": 0, "name": "Service", "role": "Core", "state": "modified", "files": ["app:src/service.php"]},
                {"id": "old", "layer": 0, "name": "OldConsumer", "role": "Legacy", "state": "removed", "files": ["app:src/old.php"]},
            ],
            "edges": [{"from": "old", "to": "svc", "state": "removed", "label": "已下线"}],
            "muted_files": [{"group": "Form", "files": ["app:app/RequestForm/Data/GenForm.php"]}],
            "prd_items": [{"id": "p1", "label": "需求1", "status": "pass", "requirement": "R", "actual": "A", "verify": "V"}],
            "pre_deploy_alerts": [{"level": "ddl", "text": "先执行 DDL"}],
        }
        cov_ok = renderer.reconcile_coverage(spec_ok, diff_summary, {})
        self.assertTrue(cov_ok["ok"])
        self.assertEqual(cov_ok["covered_files"], 3)
        self.assertEqual(cov_ok["uncovered"], [])

        # Verify GitLab SHA1 anchor URL generation
        expected_sha = hashlib.sha1(b"src/service.php").hexdigest()
        svc_files = cov_ok["enriched_node_files"]["svc"]
        self.assertEqual(
            svc_files[0]["gitlab_url"],
            f"https://gitlab.example.com/team/app/-/merge_requests/42/diffs#{expected_sha}",
        )

        # Render HTML and verify offline self-containment + Removed phase + no CDN
        html_out = renderer.render_html(spec_ok, cov_ok)
        self.assertNotIn("https://www.gstatic.com", html_out)
        self.assertIn("diff-rem", html_out)
        self.assertIn("文件覆盖 3/3 ✓", html_out)
        self.assertIn("先执行 DDL", html_out)
        self.assertIn(expected_sha, html_out)

        # Missing file detection
        spec_missing = dict(spec_ok, muted_files=[])
        cov_bad = renderer.reconcile_coverage(spec_missing, diff_summary, {})
        self.assertFalse(cov_bad["ok"])
        self.assertEqual(len(cov_bad["uncovered"]), 1)
        self.assertEqual(cov_bad["uncovered"][0]["path"], "app/RequestForm/Data/GenForm.php")

        # Strict coverage CLI exit code 2
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            spec_p = td_path / "spec.json"
            diff_p = td_path / "diff.json"
            out_p = td_path / "out.html"
            spec_p.write_text(json.dumps(spec_missing), encoding="utf-8")
            diff_p.write_text(json.dumps(diff_summary), encoding="utf-8")
            rc = renderer.main(["--spec", str(spec_p), "--diff-summary", str(diff_p), "--strict-coverage", "-o", str(out_p)])
            self.assertEqual(rc, 2)

    def test_pipeline_layout_and_mr_handoff_markdown(self) -> None:
        spec = {
            "prd_id": "PRD-PIPE",
            "title": "Pipeline Test",
            "layout": "pipeline",
            "animation_mode": "migration",
            "layer_headers": ["0. 源端", "1. 同步引擎", "2. 数仓存储"],
            "nodes": [
                {"id": "src", "layer": 0, "name": "GAQL", "role": "Source", "state": "modified", "files": ["cli:a.go"]},
                {"id": "old", "layer": 1, "name": "OldGoConsumer", "role": "Legacy", "state": "removed", "files": ["cli:old.go"]},
                {"id": "mid", "layer": 1, "name": "Flink", "role": "Stream", "state": "added", "files": ["cli:b.go"]},
                {"id": "dst", "layer": 2, "name": "Doris", "role": "Sink", "state": "ddl", "files": ["dwd:c.sql"]},
            ],
            "edges": [
                {"from": "src", "to": "old", "state": "removed", "label": "下线"},
                {"from": "src", "to": "mid", "state": "added", "label": "app_id"},
                {"from": "mid", "to": "dst", "state": "added", "risk": True, "label": "先 ALTER"},
            ],
            "prd_items": [{"id": "r1", "label": "补字段", "status": "warn", "requirement": "R1", "actual": "A1", "verify": "NOT_RUN"}],
        }
        cov = renderer.reconcile_coverage(spec, None, {})
        html_out = renderer.render_html(spec, cov)
        self.assertIn("pipeline auto-layout", html_out)
        self.assertIn('data-anim="migration"', html_out)
        self.assertIn("diff-cutover", html_out)
        self.assertIn("1. 同步引擎", html_out)
        md = renderer.render_mr_handoff_markdown(spec, cov)
        self.assertIn("PRD-PIPE", md)
        self.assertIn("先 ALTER", md)

    def test_rework_versioning_history_and_delta_badge(self) -> None:
        diff_summary = {
            "totals": {"repos": 1, "files": 2, "insertions": 50, "deletions": 5},
            "repos": [
                {
                    "name": "app",
                    "head_sha": "be3e2642e",
                    "prev_sha": "687f24c24",
                    "files": [
                        {"repo": "app", "path": "src/a.php", "added": 30, "deleted": 0, "category": "added", "in_latest_rework": False},
                        {"repo": "app", "path": "src/b.php", "added": 20, "deleted": 5, "category": "modified", "in_latest_rework": True},
                    ],
                }
            ],
        }
        spec = {
            "prd_id": "PRD-RW",
            "title": "Rework Test",
            "layout": "layered",
            "revision": {"version": "v3", "rework_id": "RW-002", "summary": "修复边界空值"},
            "rework_history": [
                {"version": "v1", "rework_id": "初版", "sha": "111111111", "summary": "初版实现", "nodes": ["n1"]},
                {"version": "v2", "rework_id": "RW-001", "sha": "687f24c24", "summary": "首轮返修", "nodes": ["n2"]},
                {"version": "v3", "rework_id": "RW-002", "sha": "be3e2642e", "summary": "修复边界空值", "nodes": ["n2"]},
            ],
            "nodes": [
                {"id": "n1", "layer": 0, "name": "NodeA", "role": "New", "state": "added", "files": ["app:src/a.php"]},
                {"id": "n2", "layer": 1, "name": "NodeB", "role": "Mod", "state": "modified", "files": ["app:src/b.php"]},
            ],
            "edges": [{"from": "n1", "to": "n2", "state": "added"}],
            "prd_items": [],
        }
        cov = renderer.reconcile_coverage(spec, diff_summary, {})
        rev = renderer.resolve_revision(spec, cov)
        self.assertEqual(rev["label"], "v3 · RW-002")
        self.assertEqual(rev["head_ref"], "be3e2642e")
        self.assertEqual(rev["prev_ref"], "687f24c24")

        html_out = renderer.render_html(spec, cov, revision=rev)
        self.assertIn("[v3 · RW-002]", html_out)
        self.assertIn("v3 · RW-002 @ be3e2642e", html_out)
        self.assertIn("返修：", html_out)
        self.assertIn("v2 (RW-001)", html_out)
        self.assertIn("class=\"rw-tag\"", html_out)

        md = renderer.render_mr_handoff_markdown(spec, cov, revision=rev)
        self.assertIn("[v3 · RW-002]", md)
        self.assertIn("相对 `687f24c24`", md)
        self.assertIn("### 返修版本历史", md)

    def test_lineage_mode_and_schema_delta_contract(self) -> None:
        spec = {
            "prd_id": "DW-TEST",
            "title": "纯数仓建模",
            "layout": "pipeline",
            "animation_mode": "lineage",
            "layer_headers": ["0. DWD", "1. DWS"],
            "nodes": [
                {
                    "id": "dwd",
                    "layer": 0,
                    "name": "dwd_role_wide",
                    "role": "DWD · DupKey",
                    "state": "ddl",
                    "contract": "DUPLICATE KEY(event_at) · DAY 分区",
                    "schema_delta": [{"op": "+", "col": "first_create_at", "note": "新增"}],
                    "files": [],
                },
                {
                    "id": "dws",
                    "layer": 1,
                    "name": "dws_role_hourly",
                    "role": "DWS · 汇总",
                    "state": "modified",
                    "schema_delta": [{"op": "-", "col": "vip_level", "note": "移除"}],
                    "files": [],
                },
            ],
            "edges": [{"from": "dwd", "to": "dws", "state": "modified", "risk": True, "label": "DupKey防重插"}],
            "prd_items": [],
        }
        cov = renderer.reconcile_coverage(spec, None, {})
        html_out = renderer.render_html(spec, cov)
        self.assertIn('data-anim="lineage"', html_out)
        self.assertIn("1.表与DDL变更", html_out)
        self.assertIn("2.口径与血缘波及", html_out)
        self.assertIn("inspContract", html_out)
        self.assertIn("inspSchema", html_out)
        self.assertIn("first_create_at", html_out)
        self.assertIn("DUPLICATE KEY(event_at)", html_out)

    def test_no_dangling_edge_and_pixel_text_fit(self) -> None:
        spec = {
            "prd_id": "BRIDGE-TEST",
            "title": "防悬空边与卡片文字防溢出",
            "layout": "pipeline",
            "animation_mode": "migration",
            "nodes": [
                {"id": "new_cli", "layer": 0, "name": "worker_task_media_asset_long_name", "role": "Go CLI", "state": "added", "files": []},
                {"id": "old_go", "layer": 1, "name": "queue_google_asset_sync", "role": "Legacy Daemon", "state": "removed", "files": []},
            ],
            "edges": [
                {"from": "new_cli", "to": "old_go", "state": "removed", "label": "旧消费断流"},
            ],
            "prd_items": [],
        }
        cov = renderer.reconcile_coverage(spec, None, {})
        html_out = renderer.render_html(spec, cov)
        self.assertIn("only-bridge", html_out)
        self.assertNotIn('class="arch-edge only-before edge-rem"', html_out)
        # Long identifier must be pixel-fitted with ellipsis, while 23-char identifier fits cleanly in 244px card
        self.assertIn("queue_google_asset_sync</text>", html_out)
        self.assertLessEqual(
            renderer.estimate_text_px(
                renderer.fit_svg_text("worker_task_media_asset_long_name", 212.0, 14.5, mono=True),
                14.5,
                mono=True,
            ),
            212.0 + 14.5,
        )

    def test_repo_badges_and_multi_repo_filter(self) -> None:
        diff_summary = {
            "totals": {"repos": 2, "files": 2, "insertions": 10, "deletions": 2},
            "repos": [
                {
                    "name": "worker-cli",
                    "head_sha": "fb93f0a36",
                    "files": [{"repo": "worker-cli", "path": "asset.go", "added": 8, "deleted": 0, "category": "added"}],
                },
                {
                    "name": "ingest-svc",
                    "head_sha": "a08cd78b2",
                    "files": [{"repo": "ingest-svc", "path": "old.go", "added": 2, "deleted": 2, "category": "modified"}],
                },
            ],
        }
        spec = {
            "prd_id": "MULTI-REPO",
            "title": "多仓标识测试",
            "layout": "pipeline",
            "nodes": [
                {"id": "n1", "layer": 0, "name": "cli_task", "role": "CLI", "state": "added", "files": ["worker-cli:asset.go"]},
                {"id": "n2", "layer": 1, "name": "daemon", "role": "Daemon", "state": "modified", "files": ["ingest-svc:old.go"]},
            ],
            "edges": [{"from": "n1", "to": "n2", "state": "added"}],
            "prd_items": [],
        }
        cov = renderer.reconcile_coverage(spec, diff_summary, {})
        html_out = renderer.render_html(spec, cov)
        self.assertIn("仓库：", html_out)
        self.assertIn('data-repo="worker-cli"', html_out)
        self.assertIn('data-repo="ingest-svc"', html_out)
        self.assertIn('class="repo-tag"', html_out)
        self.assertIn('data-repos="worker-cli"', html_out)
        self.assertIn('data-repos="ingest-svc"', html_out)

    def test_remote_to_web_url_and_auto_gitlab_compare_link(self) -> None:
        self.assertEqual(
            extractor.remote_to_web_url("git@gitlab.example.com:team/data-warehouse.git"),
            "https://gitlab.example.com/team/data-warehouse",
        )
        self.assertEqual(
            extractor.remote_to_web_url("ssh://git@gitlab.example.com:2222/team/repo.git"),
            "https://gitlab.example.com/team/repo",
        )
        self.assertEqual(
            extractor.remote_to_web_url("https://oauth2:secret@gitlab.example.com/team/repo.git"),
            "https://gitlab.example.com/team/repo",
        )
        auto_url = extractor.build_gitlab_compare_file_url(
            "https://gitlab.example.com/team/repo", "aaa111", "bbb222", "sql/a.sql"
        )
        self.assertIn("/compare/aaa111...bbb222#", auto_url)
        self.assertNotIn("/-/compare/", auto_url)

        # Renderer falls back to diff_summary's auto gitlab_url when --mr-url is omitted
        diff_summary = {
            "totals": {"repos": 1, "files": 1, "insertions": 2, "deletions": 0},
            "repos": [
                {
                    "name": "dw",
                    "head_sha": "bbb222",
                    "files": [
                        {
                            "repo": "dw",
                            "path": "sql/a.sql",
                            "added": 2,
                            "deleted": 0,
                            "category": "ddl",
                            "gitlab_url": auto_url,
                        }
                    ],
                }
            ],
        }
        spec = {
            "prd_id": "AUTO-URL",
            "title": "自动 GitLab 链接",
            "layout": "pipeline",
            "nodes": [
                {"id": "a", "layer": 0, "name": "tbl_a", "role": "ODS", "state": "untouched", "files": []},
                {"id": "b", "layer": 1, "name": "tbl_b", "role": "DWD", "state": "untouched", "files": []},
                {"id": "c", "layer": 2, "name": "tbl_c", "role": "VIEW", "state": "ddl", "files": ["dw:sql/a.sql"]},
            ],
            # Cross-column skip edge (layer 0 -> layer 2)
            "edges": [{"from": "a", "to": "c", "state": "modified", "label": "跨列直连"}],
            "prd_items": [],
        }
        cov = renderer.reconcile_coverage(spec, diff_summary, {})
        self.assertEqual(cov["enriched_node_files"]["c"][0]["gitlab_url"], auto_url)
        html_out = renderer.render_html(spec, cov)
        self.assertIn(auto_url, html_out)
        self.assertIn("<title>tbl_c — VIEW [dw]</title>", html_out)
        self.assertIn("dblclick", html_out)

    def test_pipeline_zero_card_crossing_prd_fallback_and_new_ddl_visibility(self) -> None:
        import re

        spec = {
            "prd_id": "PRD-GEOM",
            "title": "复杂拓扑防穿卡与 PRD 绑定回归",
            "layout": "pipeline",
            "animation_mode": "standard",
            "layer_headers": ["0. 源端", "1. CLI", "2. 服务", "3. MQ", "4. ODS"],
            "nodes": [
                {"id": "api", "layer": 0, "name": "Google Ads API v26", "role": "GAQL", "state": "untouched", "files": []},
                {"id": "auth", "layer": 0, "name": "Doris 账号 + Redis", "role": "Token", "state": "untouched", "files": []},
                {"id": "cli", "layer": 1, "name": "google_report CLI", "role": "CLI", "state": "modified", "files": ["cli:run.go"]},
                {"id": "guard", "layer": 1, "name": "既有日报与 FB/TT", "role": "Guard", "state": "guard", "files": []},
                {"id": "svc", "layer": 2, "name": "Google 时段采集服务", "role": "19指标", "state": "added", "files": ["cli:hourly.go"]},
                {"id": "reg", "layer": 2, "name": "Google Topic 注册表", "role": "Topic", "state": "modified", "files": ["cli:init.go"]},
                {"id": "mq", "layer": 3, "name": "CKafka 双小时 Topic", "role": "Topic", "state": "added", "files": []},
                {"id": "flink", "layer": 3, "name": "Stream Flink 1.16", "role": "Flink", "state": "added", "files": []},
                {"id": "ods1", "layer": 4, "name": "ods_ad_google_campaign_hourly", "role": "29列", "state": "ddl", "files": ["dw:ods1.sql"]},
                {"id": "ods2", "layer": 4, "name": "ods_ad_google_ad_group_hourly", "role": "31列", "state": "ddl", "files": ["dw:ods2.sql"]},
            ],
            "edges": [
                {"from": "api", "to": "svc", "state": "added", "risk": True, "label": "429按Token熔断"},
                {"from": "auth", "to": "svc", "state": "untouched"},
                {"from": "cli", "to": "svc", "state": "added"},
                {"from": "cli", "to": "guard", "state": "untouched"},
                {"from": "reg", "to": "svc", "state": "modified"},
                {"from": "svc", "to": "mq", "state": "added"},
                {"from": "mq", "to": "flink", "state": "added"},
                {"from": "flink", "to": "ods1", "state": "added", "risk": True, "label": "先建表/ALTER"},
                {"from": "flink", "to": "ods2", "state": "added", "risk": True, "label": "勿与系列表相加"},
            ],
            "prd_items": [
                {"id": "AC-1", "label": "采集与429", "status": "pass", "requirement": "hourly.go GAQL 429 采集", "actual": "done", "verify": "ok"},
                {"id": "AC-2", "label": "双表DDL一致", "status": "pass", "requirement": "ods_ad_google_campaign_hourly 双表 DDL", "actual": "done", "verify": "ok"},
            ],
        }
        diff_summary = {
            "totals": {"repos": 2, "files": 5, "insertions": 100, "deletions": 2},
            "repos": [
                {
                    "name": "cli",
                    "files": [
                        {"repo": "cli", "path": "run.go", "git_status": "M", "added": 5, "deleted": 1, "category": "modified"},
                        {"repo": "cli", "path": "hourly.go", "git_status": "A", "added": 50, "deleted": 0, "category": "added"},
                        {"repo": "cli", "path": "init.go", "git_status": "M", "added": 5, "deleted": 1, "category": "modified"},
                    ],
                },
                {
                    "name": "dw",
                    "files": [
                        {"repo": "dw", "path": "ods1.sql", "git_status": "A", "added": 20, "deleted": 0, "category": "ddl"},
                        {"repo": "dw", "path": "ods2.sql", "git_status": "A", "added": 20, "deleted": 0, "category": "ddl"},
                    ],
                },
            ],
        }
        cov = renderer.reconcile_coverage(spec, diff_summary, {})
        boxes, _w, _h, mode = renderer.compute_layout(spec)
        geoms, _eb = renderer.build_edge_geometry(spec["edges"], boxes, mode)

        # 1. Zero edge segments may cross any node box interior
        endpoints = []
        for g in geoms:
            pts = [(float(a), float(b)) for a, b in re.findall(r"[ML]\s*([\d.]+)\s+([\d.]+)", g["d"])]
            endpoints.append((round(pts[-1][0], 1), round(pts[-1][1], 1)))
            for i in range(len(pts) - 1):
                x1, y1 = pts[i]
                x2, y2 = pts[i + 1]
                for nid, b in boxes.items():
                    nx1, ny1, nx2, ny2 = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
                    if abs(y1 - y2) < 0.2 and ny1 + 1 < y1 < ny2 - 1:
                        self.assertFalse(max(x1, x2) > nx1 + 1 and min(x1, x2) < nx2 - 1, f"H-seg crosses {nid}: {g['d']}")
                    if abs(x1 - x2) < 0.2 and nx1 + 1 < x1 < nx2 - 1:
                        self.assertFalse(max(y1, y2) > ny1 + 1 and min(y1, y2) < ny2 - 1, f"V-seg crosses {nid}: {g['d']}")

        # 2. Zero duplicate arrowhead endpoints
        self.assertEqual(len(endpoints), len(set(endpoints)), f"Duplicate arrow endpoints: {endpoints}")

        # 3. Rendered HTML has PRD bindings, full table names without truncation, and new DDL marked only-after
        html_out = renderer.render_html(spec, cov)
        self.assertIn('data-prds="AC-1"', html_out)
        self.assertIn('data-prds="AC-2"', html_out)
        self.assertIn("ods_ad_google_campaign_hourly</text>", html_out)
        self.assertIn("ods_ad_google_ad_group_hourly</text>", html_out)
        self.assertIn('data-node="ods1"', html_out)
        self.assertIn("only-after node-ddl", html_out)


if __name__ == "__main__":
    unittest.main()
