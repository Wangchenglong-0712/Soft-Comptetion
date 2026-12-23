"""仓库密钥扫描（零依赖、零网络）：防止 API Key / 私钥被误提交。

用法（仓库根目录或 backend/ 都可）：
    python -X utf8 scripts/check_secrets.py
    python -X utf8 scripts/check_secrets.py --root <repo_root>

设计：
- 仅扫描 git 跟踪文件（无 git 时退化为遍历仓库，跳过二进制/构建/数据目录）；
- 匹配高置信度密钥形态（私钥块、sk-、AKIA、ghp_、AIza、xox* 等）；
- 文档/示例中的占位符（xxxx/example/placeholder/你的 等）不算泄露；
- 只打印命中路径/行号/规则名，不打印密钥原文。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")),
    ("api_sk_key", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}")),
    ("aws_access_key", re.compile(r"(?<![A-Z0-9])AKIA[0-9A-Z]{16}(?![A-Z0-9])")),
    ("github_token", re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}")),
    ("google_api_key", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}")),
    ("slack_token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("stripe_secret", re.compile(r"sk_live_[0-9a-zA-Z]{16,}")),
)

_PLACEHOLDER_HINTS = (
    "example",
    "placeholder",
    "your-",
    "your_",
    "xxxx",
    "dummy",
    "fake",
    "sample",
    "你的",
    "示例",
    "占位",
    "test-token",
)

_SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
    "data",
    "venv",
    ".venv",
}
_SKIP_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".webp",
    ".pdf",
    ".zip",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".pyc",
    ".woff",
    ".woff2",
    ".map",
}


def is_placeholder(line: str) -> bool:
    lowered = line.lower()
    return any(hint in lowered for hint in _PLACEHOLDER_HINTS)


def scan_text(text: str, *, path: str = "<text>") -> list[dict]:
    """扫描文本内容，返回命中列表（不含密钥原文）。"""
    findings: list[dict] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or is_placeholder(line):
            continue
        for rule, pattern in PATTERNS:
            if pattern.search(line):
                findings.append({"path": path, "line": lineno, "rule": rule})
    return findings


def iter_candidate_files(root: Path) -> list[Path]:
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=str(root),
            capture_output=True,
            check=False,
            timeout=30,
        )
        if proc.returncode == 0 and proc.stdout:
            files = []
            for raw in proc.stdout.split(b"\0"):
                if not raw:
                    continue
                rel = raw.decode("utf-8", errors="replace")
                files.append(root / rel)
            return [path for path in files if path.is_file()]
    except (OSError, subprocess.SubprocessError):
        pass
    files: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts[:-1]):
            continue
        if path.suffix.lower() in _SKIP_SUFFIXES:
            continue
        files.append(path)
    return files


def is_scannable(path: Path) -> bool:
    if path.suffix.lower() in _SKIP_SUFFIXES:
        return False
    try:
        if path.stat().st_size > 2_000_000:
            return False
    except OSError:
        return False
    return True


def scan_repository(root: Path) -> list[dict]:
    findings: list[dict] = []
    for path in iter_candidate_files(root):
        if not is_scannable(path):
            continue
        try:
            text = path.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        if ".env.example" in rel:
            # 示例配置只检查私钥块/真实 token 形态，占位符行由 placeholder 规则跳过
            pass
        findings.extend(scan_text(text, path=rel))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch secret scanner")
    parser.add_argument("--root", default="", help="仓库根目录（默认自动向上查找）")
    args = parser.parse_args(argv)
    if args.root:
        root = Path(args.root).resolve()
    else:
        here = Path(__file__).resolve()
        repo_root = here.parents[2]
        root = repo_root if (repo_root / ".git").exists() else here.parents[1]
    findings = scan_repository(root)
    if findings:
        print(f"secret scan failed ({len(findings)} suspicious lines):", file=sys.stderr)
        for item in findings[:50]:
            print(f"  - {item['path']}:{item['line']} [{item['rule']}]", file=sys.stderr)
        return 1
    print("secret scan OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
