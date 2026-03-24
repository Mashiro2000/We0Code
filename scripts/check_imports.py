#!/usr/bin/env python3
"""递归检查 we0_agent/ 下所有 .py 文件的导入错误。"""
import ast
import sys
import importlib
import importlib.util
from pathlib import Path

ROOT = Path(__file__).parent.parent
PKG = ROOT / "we0_agent"

errors = []

for py_file in sorted(PKG.rglob("*.py")):
    rel = py_file.relative_to(ROOT)
    # 1. 语法检查
    try:
        source = py_file.read_text(encoding="utf-8")
        ast.parse(source, filename=str(py_file))
    except SyntaxError as e:
        errors.append(f"[SyntaxError] {rel}:{e.lineno}: {e.msg}")
        continue

    # 2. 收集 import 语句（只静态分析，不执行）
    try:
        tree = ast.parse(source)
    except Exception:
        continue

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                spec = importlib.util.find_spec(alias.name) if alias.name else None
                if spec is None:
                    # 只报 we0_agent 内部模块找不到的情况
                    if alias.name.startswith("we0_agent"):
                        errors.append(
                            f"[ImportError] {rel}:{node.lineno}: cannot import '{alias.name}'"
                        )
        elif isinstance(node, ast.ImportFrom):
            if not node.module:
                continue
            mod = node.module
            # 只检查 we0_agent 内部引用
            if not mod.startswith("we0_agent"):
                continue
            mod_path = ROOT / Path(mod.replace(".", "/"))
            as_pkg = (mod_path / "__init__.py").exists()
            as_mod = (mod_path.with_suffix(".py")).exists()
            if not as_pkg and not as_mod:
                errors.append(
                    f"[ImportError] {rel}:{node.lineno}: module '{mod}' not found"
                )
                continue
            # 检查 from X import name 的 name 是否存在于目标模块
            if as_mod:
                target_file = mod_path.with_suffix(".py")
            else:
                target_file = mod_path / "__init__.py"
            try:
                target_src = target_file.read_text(encoding="utf-8")
                target_tree = ast.parse(target_src)
            except Exception:
                continue
            # 收集目标模块顶层定义的名字
            defined = set()
            for n in ast.walk(target_tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    defined.add(n.name)
                elif isinstance(n, ast.Assign):
                    for t in n.targets:
                        if isinstance(t, ast.Name):
                            defined.add(t.id)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    if isinstance(n, ast.Import):
                        for alias in n.names:
                            defined.add(alias.asname or alias.name.split(".")[0])
                    elif isinstance(n, ast.ImportFrom):
                        for alias in n.names:
                            defined.add(alias.asname or alias.name)
            for alias in node.names:
                if alias.name == "*":
                    continue
                if alias.name not in defined:
                    errors.append(
                        f"[ImportError] {rel}:{node.lineno}: "
                        f"cannot import name '{alias.name}' from '{mod}'"
                    )

if errors:
    print(f"Found {len(errors)} error(s):\n")
    for e in errors:
        print(" ", e)
    sys.exit(1)
else:
    print("All imports OK.")
