"""文档一致性门禁（零新增依赖）。

用法（backend/ 目录，或项目根目录）：
    python -X utf8 backend/scripts/check_docs.py

校验项：
  1. 必需文件存在（README.md / 环境说明.txt / 依赖锁文件）；
  2. README 本地 Markdown 链接与页内锚点全部指向真实存在的文件/标题；
  3. README / 环境说明中提到的 scripts/*.py|ps1|sh|mjs 均真实存在；
  4. VERSION、frontend/package.json、Android 默认 versionName 与文档版本号一致；
  5. README / 环境说明 的迁移版本与 backend/app/migrations.py 最新迁移一致；
  6. README / 环境说明 记录的前端与 Android 测试数量与实际源码中的测试数量一致。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
ENV_NOTES = ROOT / "环境说明.txt"
MIGRATIONS = ROOT / "backend" / "app" / "migrations.py"
ANDROID_GRADLE = ROOT / "android" / "app" / "build.gradle.kts"
PACKAGE_JSON = ROOT / "frontend" / "package.json"

LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[^)]*)?\)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*```")
SCRIPT_RE = re.compile(r"(?<![\w/.-])scripts/([\w.-]+\.(?:py|ps1|sh|mjs))")
PATH_REF_RE = re.compile(
    r"(?<![\w/.-])((?:backend|frontend|deploy|android)/[\w./-]+\.(?:py|ps1|sh|mjs|json|lock|conf|service|example|kts|js|vue|md|txt))(?![\w])"
)


def _slug(heading: str) -> str:
    """GitHub 风格标题锚点（保留中英文与数字，空格转连字符，去掉标点）。"""
    text = heading.strip().lower().replace("`", "")
    kept = "".join(ch for ch in text if ch.isalnum() or ch in (" ", "-", "_"))
    return re.sub(r"\s+", "-", kept.strip())


def _iter_unfenced(text: str):
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            yield lineno, line


def _headings(text: str) -> set[str]:
    result: set[str] = set()
    for _, line in _iter_unfenced(text):
        match = HEADING_RE.match(line)
        if match:
            result.add(_slug(match.group(2)))
    return result


def check_readme_links(errors: list[str], readme: str, slugs: set[str]) -> int:
    checked = 0
    for lineno, line in _iter_unfenced(readme):
        for match in LINK_RE.finditer(line):
            target = match.group(1).strip("<>")
            if not target or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("//"):
                continue  # 外链 / mailto
            if target.startswith("#"):
                anchor = target[1:]
                if anchor and anchor not in slugs:
                    errors.append(f"README.md:{lineno} 页内锚点不存在: {target}")
                checked += 1
                continue
            path_part, _, anchor = target.partition("#")
            candidate = (ROOT / path_part).resolve()
            try:
                candidate.relative_to(ROOT.resolve())
            except ValueError:
                errors.append(f"README.md:{lineno} 链接越出仓库: {target}")
                continue
            if not candidate.exists():
                errors.append(f"README.md:{lineno} 链接目标不存在: {target}")
            elif anchor and candidate.suffix.lower() == ".md":
                local_slugs = {_slug(h) for _, l in _iter_unfenced(candidate.read_text(encoding="utf-8")) if (h := (HEADING_RE.match(l) or [None, None, None])[2])}
                if anchor not in local_slugs:
                    errors.append(f"README.md:{lineno} 链接锚点不存在: {target}")
            checked += 1
    return checked


def check_script_refs(errors: list[str], docs: dict[str, str]) -> int:
    checked = 0
    for name, text in docs.items():
        for script in sorted(set(SCRIPT_RE.findall(text))):
            if not any((base / script).is_file() for base in (ROOT / "scripts", ROOT / "backend" / "scripts", ROOT / "frontend" / "scripts")):
                errors.append(f"{name} 引用的脚本不存在: scripts/{script}")
            checked += 1
        for ref in sorted(set(PATH_REF_RE.findall(text))):
            if not (ROOT / ref).exists():
                errors.append(f"{name} 引用的路径不存在: {ref}")
            checked += 1
    return checked


def check_versions(errors: list[str], readme: str, env_notes: str) -> str:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    package_version = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["version"]
    if package_version != version:
        errors.append(f"frontend/package.json 版本 {package_version} != VERSION {version}")
    gradle_text = ANDROID_GRADLE.read_text(encoding="utf-8")
    gradle_match = re.search(r'versionName\s*=\s*\([^)]*\)\s*\.orNull\s*\?\:\s*"([^"]+)"', gradle_text)
    if gradle_match and gradle_match.group(1) != version:
        errors.append(f"android 默认 versionName {gradle_match.group(1)} != VERSION {version}")
    if f"v{version}" not in readme:
        errors.append(f"README 未提及当前版本 v{version}")
    if f"版本: {version}" not in env_notes:
        errors.append(f"环境说明.txt 未记录当前版本 {version}")
    return version


def check_migrations(errors: list[str], readme: str, env_notes: str) -> str:
    text = MIGRATIONS.read_text(encoding="utf-8")
    versions = re.findall(r'version="(\d{4}_[a-z0-9_]+)"', text)
    if not versions:
        errors.append("未在 backend/app/migrations.py 找到迁移版本")
        return ""
    latest = max(versions)
    number = latest[:4]
    if f"迁移 {number}" not in readme:
        errors.append(f"README 架构图未同步最新迁移编号 迁移 {number}")
    if latest not in env_notes:
        errors.append(f"环境说明.txt 未记录最新迁移 {latest}")
    return latest


def check_test_counts(errors: list[str], readme: str, env_notes: str) -> tuple[int, int]:
    frontend_tests = 0
    for file_path in sorted((ROOT / "frontend" / "tests").glob("*.test.mjs")):
        frontend_tests += len(re.findall(r"^test\(", file_path.read_text(encoding="utf-8"), flags=re.MULTILINE))
    if f"前端 **{frontend_tests} 项**" not in readme:
        errors.append(f"README 记录的前端测试数量与源码实际数量 {frontend_tests} 不一致")
    if f"前端: {frontend_tests} 项" not in env_notes:
        errors.append(f"环境说明.txt 记录的前端测试数量与源码实际数量 {frontend_tests} 不一致")

    android_tests = 0
    for file_path in sorted((ROOT / "android" / "app" / "src" / "test").rglob("*.kt")):
        android_tests += len(re.findall(r"^\s*@Test\b", file_path.read_text(encoding="utf-8"), flags=re.MULTILINE))
    if f"Android **{android_tests} 项**" not in readme:
        errors.append(f"README 记录的 Android 测试数量与源码实际数量 {android_tests} 不一致")
    if f"Android: {android_tests} 项" not in env_notes:
        errors.append(f"环境说明.txt 记录的 Android 测试数量与源码实际数量 {android_tests} 不一致")
    return frontend_tests, android_tests


def run_checks(root: Path | None = None) -> list[str]:
    global ROOT, README, ENV_NOTES, MIGRATIONS, ANDROID_GRADLE, PACKAGE_JSON
    if root is not None:
        ROOT = Path(root).resolve()
        README = ROOT / "README.md"
        ENV_NOTES = ROOT / "环境说明.txt"
        MIGRATIONS = ROOT / "backend" / "app" / "migrations.py"
        ANDROID_GRADLE = ROOT / "android" / "app" / "build.gradle.kts"
        PACKAGE_JSON = ROOT / "frontend" / "package.json"

    errors: list[str] = []
    required = [
        README,
        ENV_NOTES,
        ROOT / "backend" / "requirements.lock",
        ROOT / "frontend" / "package-lock.json",
        MIGRATIONS,
        ANDROID_GRADLE,
    ]
    for path in required:
        if not path.is_file():
            errors.append(f"必需文件缺失: {path.relative_to(ROOT).as_posix()}")
    if errors:
        return errors

    readme = README.read_text(encoding="utf-8")
    env_notes = ENV_NOTES.read_text(encoding="utf-8")
    slugs = _headings(readme)

    link_count = check_readme_links(errors, readme, slugs)
    script_count = check_script_refs(errors, {"README.md": readme, "环境说明.txt": env_notes})
    version = check_versions(errors, readme, env_notes)
    latest = check_migrations(errors, readme, env_notes)
    frontend_tests, android_tests = check_test_counts(errors, readme, env_notes)

    if errors:
        return errors
    print(
        "docs check OK: "
        f"links={link_count} scripts={script_count} version={version} migration={latest} "
        f"frontend_tests={frontend_tests} android_tests={android_tests}"
    )
    return []


def main() -> int:
    errors = run_checks()
    for error in errors:
        print(f"docs check failed: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
