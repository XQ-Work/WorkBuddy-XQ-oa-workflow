"""CLI 参数一致性检查（2026-11-12）。

背景：P4 删掉了 `--no-write-back` 参数，但 m06 里还留着一处 `args.no_write_back`，
结果是「草稿存成功、队列没回写」——报错发生在最后一行，前面全绿，很容易漏。

本脚本静态扫描所有含 add_argument 的模块，找出「用了但没声明」的 args 属性。
只做静态分析，不执行任何业务代码。

用法：
    python tools/check_cli.py          # 有问题返回码 1
    python tools/check_cli.py -v       # 打印每个文件的声明/使用统计
"""
import ast
import glob
import io
import sys


def scan(path):
    src = io.open(path, encoding="utf-8").read()
    # 只检查真正用 argparse 解析命令行入口的文件：
    # 库文件里也可能有名为 args 的局部变量（如 queue_db 的 list_tasks），避免误报
    if "add_argument" not in src or "parse_args" not in src:
        return None
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None

    declared, has_parser = set(), False
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "add_argument":
            has_parser = True
            for a in n.args:                      # 位置参数（不带 -）
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    if a.value.startswith("-"):
                        declared.add(a.value.lstrip("-").replace("-", "_"))
                    else:
                        declared.add(a.value)
            for kw in n.keywords:                 # dest 显式指定
                if kw.arg == "dest" and isinstance(kw.value, ast.Constant):
                    declared.add(str(kw.value.value))
    for n in ast.walk(tree):                      # 子命令与前缀/默认值挂载
        if not isinstance(n, ast.Call):
            continue
        name = getattr(n.func, "attr", "")
        if name == "add_subparsers":              # sub = ap.add_subparsers(dest="cmd")
            for kw in n.keywords:
                if kw.arg == "dest" and isinstance(kw.value, ast.Constant):
                    declared.add(str(kw.value.value))
        elif name == "set_defaults":              # p.set_defaults(fn=cmd_list)
            for kw in n.keywords:
                if kw.arg:
                    declared.add(kw.arg)
    if not has_parser:
        return None

    used = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "args":
            used.add(n.attr)
        if (isinstance(n, ast.Call) and getattr(n.func, "id", "") == "getattr"
                and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id == "args"):
            if len(n.args) > 1 and isinstance(n.args[1], ast.Constant):
                used.add(str(n.args[1].value))     # getattr(args, "x", None) 也算
    used.discard("__dict__")
    # 同一文件里可能另有局部变量也叫 args（队列库的 list_tasks 就是 list），
    # 这类容器的内置方法不是 argparse 属性，排除掉
    used -= {"append", "extend", "pop", "index", "count", "sort", "remove", "copy", "insert"}
    return declared, used


def main():
    verbose = "-v" in sys.argv
    problems, files = [], 0
    for f in glob.glob("**/*.py", recursive=True):
        if "__pycache__" in f:
            continue
        got = scan(f)
        if not got:
            continue
        files += 1
        declared, used = got
        missing = sorted(used - declared)
        if verbose:
            print(f"  {f}: 声明 {len(declared)} / 使用 {len(used)}")
        if missing:
            problems.append((f, missing))

    for f, m in problems:
        print(f"[缺参] {f}  ->  {', '.join(m)}")
    print(f"扫描 {files} 个 CLI 模块，问题 {len(problems)} 个")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
