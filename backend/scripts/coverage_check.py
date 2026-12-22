"""零依赖后端覆盖率统计（Python 3.12 sys.monitoring 低开销行覆盖率，不引入 coverage.py）。

用法（backend/ 目录）：
    python -X utf8 scripts/coverage_check.py -q -p no:cacheprovider --min 50

脚本在进程内运行 pytest，记录 backend/app 下所有 Python 文件的已执行行，
与 AST/dis 可执行行对比输出总覆盖率、各模块覆盖率（最低 N 个）并可用 --min 作为门禁阈值。
"""

from __future__ import annotations

import argparse
import dis
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = (ROOT / "app").resolve()


def _executable_lines(path: Path) -> set[int]:
    source = path.read_text(encoding="utf-8-sig")
    code = compile(source, str(path), "exec")
    lines: set[int] = set()

    def walk(obj: types.CodeType) -> None:
        for _, lineno in dis.findlinestarts(obj):
            if lineno:
                lines.add(lineno)
        for const in obj.co_consts:
            if isinstance(const, types.CodeType):
                walk(const)

    walk(code)
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch zero-dependency coverage runner")
    parser.add_argument("--min", type=float, default=0.0, help="最低总覆盖率百分比（默认仅报告）")
    parser.add_argument("--show", type=int, default=10, help="显示覆盖率最低的模块数量")
    args, unknown = parser.parse_known_args(argv)
    pytest_args = [item for item in unknown if item != "--"]
    if not pytest_args:
        pytest_args = ["-q", "-p", "no:cacheprovider"]

    if not hasattr(sys, "monitoring"):
        print("sys.monitoring 不可用（需要 Python 3.12+）", file=sys.stderr)
        return 2

    executed: dict[Path, set[int]] = {}
    monitoring = sys.monitoring
    tool_id = None
    for candidate in (3, 4, 5, 2, 1):
        try:
            monitoring.use_tool_id(candidate, "wingwatch_cov")
            tool_id = candidate
            break
        except ValueError:
            continue
    if tool_id is None:
        print("无法分配 sys.monitoring tool id", file=sys.stderr)
        return 2

    def on_line(code: types.CodeType, line_number: int):
        filename = code.co_filename
        if not filename or filename.startswith("<"):
            return monitoring.DISABLE
        try:
            path = Path(filename).resolve()
        except OSError:
            return monitoring.DISABLE
        if APP_DIR in path.parents:
            executed.setdefault(path, set()).add(int(line_number))
        return monitoring.DISABLE

    monitoring.register_callback(tool_id, monitoring.events.LINE, on_line)
    monitoring.set_events(tool_id, monitoring.events.LINE)

    import pytest

    exit_code = 1
    try:
        exit_code = int(pytest.main(pytest_args))
    finally:
        monitoring.set_events(tool_id, 0)
        monitoring.register_callback(tool_id, monitoring.events.LINE, None)
        monitoring.free_tool_id(tool_id)

    rows: list[tuple[float, Path, int, int]] = []
    total_lines = 0
    total_hit = 0
    for path in sorted(APP_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        lines = _executable_lines(path)
        if not lines:
            continue
        hit = len(lines & executed.get(path.resolve(), set()))
        total_lines += len(lines)
        total_hit += hit
        rows.append((hit / len(lines) * 100.0, path.relative_to(ROOT), hit, len(lines)))
    pct = (total_hit / total_lines * 100.0) if total_lines else 0.0
    print("\n=== backend coverage summary ===")
    print(f"app line coverage: {pct:.1f}% ({total_hit}/{total_lines} executable lines)")
    rows.sort(key=lambda item: (item[0], item[1].as_posix()))
    for rate, rel, hit, total in rows[: max(0, args.show)]:
        print(f"  {rate:5.1f}%  {hit:4d}/{total:<4d}  {rel.as_posix()}")
    if pct < float(args.min):
        print(f"coverage gate failed: {pct:.1f}% < {args.min:.1f}%", file=sys.stderr)
        return 1
    if exit_code not in (0, 5):
        return exit_code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
