#!/usr/bin/env python3
"""Deterministic multi-repo git diff extractor for PRD architecture diff visualization.

Extracts compact file/symbol summaries, classifies boilerplate/DDL/modified/added/deleted
files, and computes GitLab MR diff SHA1 anchor URLs without feeding raw diffs to an LLM.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


BOILERPLATE_PATTERNS = (
    re.compile(r"(^|/)app/RequestForm/Data/.*\.php$"),
    re.compile(r"(^|/)go\.sum$"),
    re.compile(r"(^|/)package-lock\.json$"),
    re.compile(r"(^|/)yarn\.lock$"),
    re.compile(r"(^|/)pnpm-lock\.yaml$"),
    re.compile(r"(^|/)composer\.lock$"),
    re.compile(r"\.pb\.go$"),
    re.compile(r"(^|/)mock_[^/]+\.go$"),
    re.compile(r"(^|/)vendor/"),
    re.compile(r"(^|/)dist/"),
)

DDL_PATTERNS = (
    re.compile(r"\.sql$", re.IGNORECASE),
    re.compile(r"(^|/)migrations?/", re.IGNORECASE),
)

SYMBOL_PATTERNS = (
    re.compile(r"^\+\s*(?:public|protected|private)?\s*(?:static\s+)?function\s+([A-Za-z_]\w*)\s*\("),
    re.compile(r"^\+\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\("),
    re.compile(r"^\+\s*def\s+([A-Za-z_]\w*)\s*\("),
    re.compile(r"^\+\s*(?:class|interface|trait|type)\s+([A-Za-z_]\w*)"),
    re.compile(r"^\+\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([`\"'\w\.]+)", re.IGNORECASE),
    re.compile(r"^\+\s*CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+(?:IF\s+NOT\s+EXISTS\s+)?([`\"'\w\.]+)", re.IGNORECASE),
    re.compile(r"^\+\s*ALTER\s+TABLE\s+([`\"'\w\.]+)", re.IGNORECASE),
)

SQL_COL_LINE_RE = re.compile(
    r"^([+-])\s*`?([A-Za-z_][A-Za-z0-9_]*)`?\s+"
    r"(?:BIGINT|INT|TINYINT|SMALLINT|VARCHAR|CHAR|STRING|TEXT|DECIMAL|DOUBLE|FLOAT|BOOLEAN|BOOL|"
    r"DATETIME|DATE|TIMESTAMP|BITMAP|HLL|JSON|JSONB|ARRAY|MAP|STRUCT|COMMENT\b)",
    re.IGNORECASE,
)
SQL_KEYWORDS = {
    "select", "from", "where", "and", "or", "as", "on", "union", "create", "replace",
    "view", "table", "alter", "primary", "unique", "duplicate", "aggregate", "key",
    "partition", "distributed", "properties", "index", "comment", "cast", "sum",
    "coalesce", "case", "when", "then", "else", "end", "null", "not", "default",
    "engine", "values", "group", "order", "by", "having", "left", "right", "inner",
    "join", "with", "into", "insert", "update", "delete", "set", "drop", "add",
}

HUNK_HEADER_RE = re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@(.*)$")


def remote_to_web_url(remote_url: str) -> str:
    """Convert git SSH/HTTPS remote URL to clean HTTPS web repo URL (strips credentials & .git)."""
    raw = (remote_url or "").strip()
    if not raw:
        return ""
    if raw.endswith(".git"):
        raw = raw[:-4]
    # ssh://git@host:port/group/repo
    m_ssh_scheme = re.match(r"^ssh://(?:[^@]+@)?([^/:]+)(?::\d+)?/(.+)$", raw)
    if m_ssh_scheme:
        return f"https://{m_ssh_scheme.group(1)}/{m_ssh_scheme.group(2).lstrip('/')}"
    # git@host:group/repo
    m_scp = re.match(r"^(?:[^@]+@)?([A-Za-z0-9._-]+):(.+)$", raw)
    if m_scp and "://" not in raw:
        return f"https://{m_scp.group(1)}/{m_scp.group(2).lstrip('/')}"
    # http(s)://[user:pass@]host[:port]/group/repo
    m_http = re.match(r"^(https?://)(?:[^@/]+@)?(.+)$", raw)
    if m_http:
        return f"{m_http.group(1)}{m_http.group(2).rstrip('/')}"
    return ""


def build_gitlab_compare_file_url(web_url: str, base_sha: str, head_sha: str, filepath: str) -> str:
    if not web_url or not base_sha or not head_sha:
        return ""
    # Use /compare/ (without /-/) for compatibility with both legacy GitLab (<13) and modern GitLab (redirects cleanly)
    return f"{web_url.rstrip('/')}/compare/{base_sha}...{head_sha}#{gitlab_diff_anchor(filepath)}"


def run_git(repo_path: str, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", "-C", repo_path, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {repo_path}: {proc.stderr.strip()}")
    return proc.stdout


def gitlab_diff_anchor(filepath: str) -> str:
    return hashlib.sha1(filepath.encode("utf-8")).hexdigest()


def build_gitlab_file_url(mr_url: str, filepath: str) -> str:
    if not mr_url:
        return ""
    base = mr_url.rstrip("/")
    if not base.endswith("/diffs"):
        base = f"{base}/diffs"
    return f"{base}#{gitlab_diff_anchor(filepath)}"


def classify_file(path: str, git_status: str) -> str:
    norm = path.replace("\\", "/")
    if any(p.search(norm) for p in DDL_PATTERNS):
        return "ddl"
    if any(p.search(norm) for p in BOILERPLATE_PATTERNS):
        return "boilerplate"
    if git_status.startswith("D"):
        return "deleted"
    if git_status.startswith("A"):
        return "added"
    if git_status.startswith("R"):
        return "renamed"
    return "modified"


def extract_symbols_and_hunks(
    repo_path: str,
    diff_range: str,
    filepath: str,
    is_sql: bool = False,
) -> tuple[list[str], list[int], list[dict[str, str]]]:
    try:
        patch = run_git(repo_path, ["diff", "--no-renames", "-U0", diff_range, "--", filepath])
    except RuntimeError:
        return [], [], []
    symbols: list[str] = []
    seen: set[str] = set()
    first_lines: list[int] = []
    sql_cols: list[dict[str, str]] = []
    seen_cols: set[tuple[str, str]] = set()
    for line in patch.splitlines():
        hm = HUNK_HEADER_RE.match(line)
        if hm:
            ln = int(hm.group(1))
            if ln > 0 and len(first_lines) < 6:
                first_lines.append(ln)
            ctx = hm.group(2).strip()
            if ctx and len(symbols) < 8:
                fn_m = re.search(
                    r"(?:function|func|def|class|CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW))\s+(?:IF\s+NOT\s+EXISTS\s+)?([`\"'A-Za-z_][\w\.`\"']*)",
                    ctx,
                    re.IGNORECASE,
                )
                if fn_m:
                    sym = fn_m.group(1).strip("`\"'")
                    if sym and sym not in seen:
                        seen.add(sym)
                        symbols.append(sym)
            continue
        if is_sql and (line.startswith("+") or line.startswith("-")) and not line.startswith(("+++", "---")):
            cm = SQL_COL_LINE_RE.match(line)
            if cm and len(sql_cols) < 16:
                op, col = cm.group(1), cm.group(2)
                if col.lower() not in SQL_KEYWORDS and (op, col) not in seen_cols:
                    seen_cols.add((op, col))
                    sql_cols.append({"op": op, "col": col})
        if line.startswith("+") and not line.startswith("+++"):
            for pat in SYMBOL_PATTERNS:
                sm = pat.match(line)
                if sm:
                    sym = sm.group(1).strip("`\"'")
                    if sym and sym not in seen and len(symbols) < 8:
                        seen.add(sym)
                        symbols.append(sym)
                    break
    return symbols, first_lines, sql_cols


def parse_repo_arg(spec: str) -> tuple[str, str, str]:
    """Parse NAME=PATH::BASE..HEAD (or NAME=PATH:BASE..HEAD safely handling Windows drive letters)."""
    if "=" not in spec:
        raise ValueError(f"Invalid --repo format (expected NAME=PATH::BASE..HEAD): {spec}")
    name, rest = spec.split("=", 1)
    if "::" in rest:
        repo_path, diff_range = rest.rsplit("::", 1)
    else:
        # Handle Windows drive letters like D:\repo:abc..def by splitting on the last ':'
        idx = rest.rfind(":")
        if idx <= 1:
            raise ValueError(f"Missing diff range in --repo: {spec}")
        repo_path, diff_range = rest[:idx], rest[idx + 1 :]
    return name.strip(), repo_path.strip(), diff_range.strip()


def extract_repo_summary(
    name: str,
    repo_path: str,
    diff_range: str,
    mr_url: str = "",
    prev_ref: str = "",
) -> dict[str, Any]:
    numstat_out = run_git(repo_path, ["diff", "--no-renames", "--numstat", diff_range])
    status_out = run_git(repo_path, ["diff", "--no-renames", "--name-status", diff_range])
    commits_out = run_git(repo_path, ["log", "--oneline", diff_range])

    base_expr, head_expr = ("", "HEAD")
    if ".." in diff_range:
        sep = "..." if "..." in diff_range else ".."
        base_expr, head_expr = diff_range.split(sep, 1)
    head_sha = ""
    base_sha = ""
    head_full_sha = ""
    base_full_sha = ""
    web_url = ""
    try:
        head_full_sha = run_git(repo_path, ["rev-parse", head_expr or "HEAD"]).strip()
        head_sha = head_full_sha[:9]
    except RuntimeError:
        pass
    if base_expr:
        try:
            base_full_sha = run_git(repo_path, ["rev-parse", base_expr]).strip()
            base_sha = base_full_sha[:9]
        except RuntimeError:
            pass
    try:
        remote_raw = run_git(repo_path, ["remote", "get-url", "origin"]).strip()
        web_url = remote_to_web_url(remote_raw)
    except RuntimeError:
        pass
    compare_base = base_full_sha or base_sha
    compare_head = head_full_sha or head_sha
    compare_url = (
        f"{web_url.rstrip('/')}/compare/{compare_base}...{compare_head}"
        if (web_url and compare_base and compare_head)
        else ""
    )

    latest_rework_files: set[str] = set()
    prev_sha = ""
    if prev_ref:
        try:
            prev_sha = run_git(repo_path, ["rev-parse", "--short=9", prev_ref]).strip()
            delta_out = run_git(repo_path, ["diff", "--name-only", f"{prev_ref}..{head_expr or 'HEAD'}"])
            latest_rework_files = {
                ln.strip().replace("\\", "/") for ln in delta_out.splitlines() if ln.strip()
            }
        except RuntimeError:
            pass

    status_map: dict[str, str] = {}
    for line in status_out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        code = parts[0].strip()
        path = parts[-1].strip().replace("\\", "/")
        status_map[path] = code

    files: list[dict[str, Any]] = []
    total_add = 0
    total_del = 0
    category_counts: dict[str, int] = {}

    for line in numstat_out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        add_s, del_s, raw_path = parts[0], parts[1], parts[-1]
        path = raw_path.replace("\\", "/")
        added = int(add_s) if add_s.isdigit() else 0
        deleted = int(del_s) if del_s.isdigit() else 0
        total_add += added
        total_del += deleted
        git_st = status_map.get(path, "M")
        cat = classify_file(path, git_st)
        category_counts[cat] = category_counts.get(cat, 0) + 1

        symbols, hunk_lines, sql_cols = ([], [], [])
        if cat != "boilerplate":
            symbols, hunk_lines, sql_cols = extract_symbols_and_hunks(
                repo_path, diff_range, path, is_sql=path.lower().endswith(".sql")
            )

        entry: dict[str, Any] = {
            "repo": name,
            "path": path,
            "git_status": git_st,
            "category": cat,
            "added": added,
            "deleted": deleted,
            "symbols": symbols,
            "hunk_lines": hunk_lines,
            "gitlab_anchor": gitlab_diff_anchor(path),
        }
        if sql_cols:
            entry["sql_columns"] = sql_cols
        if mr_url:
            entry["gitlab_url"] = build_gitlab_file_url(mr_url, path)
        elif compare_url:
            entry["gitlab_url"] = build_gitlab_compare_file_url(web_url, compare_base, compare_head, path)
        if prev_ref:
            entry["in_latest_rework"] = path in latest_rework_files
        files.append(entry)

    commits = [ln.strip() for ln in commits_out.splitlines() if ln.strip()]
    return {
        "name": name,
        "repo_path": repo_path,
        "range": diff_range,
        "base_sha": base_sha,
        "prev_sha": prev_sha,
        "head_sha": head_sha,
        "web_url": web_url,
        "compare_url": compare_url,
        "mr_url": mr_url,
        "commit_count": len(commits),
        "commits": commits[:25],
        "file_count": len(files),
        "latest_rework_file_count": len(latest_rework_files) if prev_ref else None,
        "insertions": total_add,
        "deletions": total_del,
        "category_counts": category_counts,
        "files": files,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extract compact deterministic multi-repo git diff summary for PRD architecture visualization."
    )
    parser.add_argument(
        "--repo",
        action="append",
        required=True,
        help="Repository spec: NAME=PATH::BASE..HEAD (repeatable for multi-repo PRDs)",
    )
    parser.add_argument(
        "--mr-url",
        action="append",
        default=[],
        help="Optional GitLab MR URL mapping: NAME=https://gitlab.example.com/.../merge_requests/123",
    )
    parser.add_argument(
        "--prev-ref",
        action="append",
        default=[],
        help="Optional previous reviewed commit/ref per repo to mark latest rework delta files: NAME=SHA",
    )
    parser.add_argument(
        "--prev-summary",
        default="",
        help="Optional previous diff-summary.json path; auto-loads each repo's head_sha as prev_ref",
    )
    parser.add_argument(
        "--output",
        "-o",
        default="",
        help="Output JSON path (defaults to stdout)",
    )
    args = parser.parse_args(argv)

    mr_map: dict[str, str] = {}
    for item in args.mr_url:
        if "=" not in item:
            parser.error(f"Invalid --mr-url format (expected NAME=URL): {item}")
        k, v = item.split("=", 1)
        mr_map[k.strip()] = v.strip()

    prev_map: dict[str, str] = {}
    if args.prev_summary:
        prev_path = Path(args.prev_summary)
        if prev_path.exists():
            prev_data = json.loads(prev_path.read_text(encoding="utf-8"))
            for r in prev_data.get("repos", []):
                if r.get("name") and r.get("head_sha"):
                    prev_map[str(r["name"]).strip()] = str(r["head_sha"]).strip()
    for item in args.prev_ref:
        if "=" not in item:
            parser.error(f"Invalid --prev-ref format (expected NAME=SHA): {item}")
        k, v = item.split("=", 1)
        prev_map[k.strip()] = v.strip()

    repos_out = []
    all_file_keys: list[str] = []
    total_files = 0
    total_add = 0
    total_del = 0

    for spec in args.repo:
        name, repo_path, diff_range = parse_repo_arg(spec)
        summary = extract_repo_summary(
            name,
            repo_path,
            diff_range,
            mr_url=mr_map.get(name, ""),
            prev_ref=prev_map.get(name, ""),
        )
        repos_out.append(summary)
        total_files += summary["file_count"]
        total_add += summary["insertions"]
        total_del += summary["deletions"]
        for f in summary["files"]:
            all_file_keys.append(f"{name}:{f['path']}")

    payload = {
        "schema_version": 1,
        "totals": {
            "repos": len(repos_out),
            "files": total_files,
            "insertions": total_add,
            "deletions": total_del,
        },
        "repos": repos_out,
        "all_files": all_file_keys,
    }

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
