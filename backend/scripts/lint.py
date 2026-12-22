"""零依赖轻量 lint：Python 语法与基础卫生检查（配合 compileall / pytest 使用）。

检查项：
- 所有 Python 文件可 parse（语法错误）
- 禁止裸 except:、breakpoint()、import pdb
- backend/app 中禁止 print(（运行时用 logging；scripts/ 允许命令行输出）
- 禁止行尾出现明显的占位调试语句 `import pdb; pdb.set_trace()`
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def iter_python_files() -> list[Path]:
    files: list[Path] = []
    for base in ("app", "scripts", "tests"):  # noqa: B007
        directory = ROOT / base
        if directory.exists():
            files.extend(sorted(directory.rglob("*.py")))
    return files


class LintVisitor(ast.NodeVisitor):
    def __init__(self, path: Path, *, app_file: bool) -> None:
        self.path = path
        self.app_file = app_file
        self.errors: list[str] = []

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is None:
            self.errors.append(f"{self.path}:{node.lineno}: bare except 禁止使用，请明确 except Exception")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name):
            if node.func.id == "breakpoint":
                self.errors.append(f"{self.path}:{node.lineno}: 禁止遗留 breakpoint()")
            if node.func.id == "print" and self.app_file and self.path.as_posix() != "app/migrate.py":
                self.errors.append(f"{self.path}:{node.lineno}: backend/app 禁止 print()，请使用 logging")
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name in ("pdb", "ipdb"):
                self.errors.append(f"{self.path}:{node.lineno}: 禁止遗留调试器 import {alias.name}")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module in ("pdb", "ipdb"):
            self.errors.append(f"{self.path}:{node.lineno}: 禁止遗留调试器 import {node.module}")
        self.generic_visit(node)


def run_lint() -> list[str]:
    errors: list[str] = []
    files = iter_python_files()
    for path in files:
        rel = path.relative_to(ROOT)
        if rel.as_posix() == "scripts/lint.py":
            continue
        try:
            source = path.read_text(encoding="utf-8-sig")
            tree = ast.parse(source, filename=str(rel))
        except SyntaxError as exc:
            errors.append(f"{rel}:{exc.lineno}: 语法错误: {exc.msg}")
            continue
        visitor = LintVisitor(rel, app_file=rel.parts[0] == "app")
        visitor.visit(tree)
        errors.extend(visitor.errors)
        if "pdb.set_trace" in source or "breakpoint()" in source:
            # 已在 AST 检查中记录，这里仅兜底字符串形式（避免注释/字符串逃逸）
            for lineno, line in enumerate(source.splitlines(), start=1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if "import pdb" in stripped or "pdb.set_trace" in stripped:
                    msg = f"{rel}:{lineno}: 禁止遗留 pdb 调试代码"
                    if msg not in errors:
                        errors.append(msg)
    return errors


def main() -> int:
    errors = run_lint()
    if errors:
        print(f"python lint failed ({len(errors)} issues):", file=sys.stderr)
        for item in errors:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"python lint OK ({len(iter_python_files())} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
