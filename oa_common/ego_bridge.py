# -*- coding: utf-8 -*-
"""ego-browser 桥接层：把 JS 交给 ego CLI 执行，收结构化结果。

设计要点（对应 docs\\Spec\\001-ego-browser公共层.md）：
- 一次运行 = 一次 CLI 调用；ego 的 Space 与页面在进程结束后销毁，不跨轮保留状态
- ego 的 console.log 输出在 **stderr**，这里合并两流后按 "@@RESULT@@" 取最后一条
- 凭据从 Windows 凭据管理器取，只在内存中拼进脚本，不落盘；异常输出统一脱敏

典型用法：

    from oa_common.ego_bridge import run_task

    out = run_task('''
        const { task, page } = await oa.openSpace("m02-事项审批");
        await oa.login(page, ACCOUNT, PASSWORD);
        await oa.gotoAdd(page, 475401);
        await oa.fill(page, 'input#requestname', "测试标题");
        return { title: await oa.readValue(page, 'input#requestname') };
    ''')
"""
import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

RESULT_TAG = "@@RESULT@@"
STORAGE_SERVICE = "qwenwork-oa-tus-sound"
LIB_PATH = Path(__file__).with_name("ego_oa.mjs")


def find_ego_exe():
    """定位 ego-browser 可执行文件；找不到抛 FileNotFoundError。"""
    # 1) PATH
    from shutil import which
    hit = which("ego-browser")
    if hit:
        return Path(hit)

    # 2) active_version_dir（ego 自己维护的稳定入口）
    home = Path(os.environ.get("USERPROFILE", ""))
    link = home / ".local" / "share" / "ego" / "active_version_dir"
    for cand in (link / "ego-browser.exe", link / "ego-browser"):
        if cand.exists():
            return cand

    # 3) 退到最新版本目录
    root = Path(r"C:\Program Files\Citro Labs\ego lite\Application")
    if root.is_dir():
        dirs = [d for d in root.iterdir() if d.is_dir() and d.name[:1].isdigit()]
        if dirs:
            newest = max(dirs, key=lambda d: [int(x) for x in d.name.split(".") if x.isdigit()])
            exe = newest / "ego-browser.exe"
            if exe.exists():
                return exe

    raise FileNotFoundError(
        "找不到 ego-browser。请确认已安装 ego lite 并完成 onboarding，"
        "或运行 D:\\workbuddy\\bin\\ego-path-fix.py --fix"
    )


def get_credentials(account=None):
    """取 OA 账号密码；返回 (账号, 密码)。"""
    import keyring
    cred = keyring.get_credential(STORAGE_SERVICE, account)
    if not cred:
        raise RuntimeError(
            f"凭据管理器里没有服务 {STORAGE_SERVICE} 的账号，"
            "请先人工登录一次由旧流程写入，或手工在凭据管理器添加"
        )
    return cred.username, cred.password


def lib_url():
    """ego_oa.mjs 的 file:/// 形式，供脚本 import。"""
    return "file:///" + str(LIB_PATH).replace("\\", "/")


def _mask(text, secrets):
    for s in secrets:
        if s:
            text = text.replace(s, "******")
    return text


def run_js(script, timeout=300, secrets=(), exe=None, result_path=None):
    """执行一段 JS，返回 @@RESULT@@ 那行的 JSON。

    script 里必须显式输出结果（通常用 oa.emit 或 console.log(RESULT_TAG + ...)）。
    """
    exe = Path(exe) if exe else find_ego_exe()
    # ego nodejs 从 stdin 进来的脚本按 CommonJS 编译：顶层 await / return 都不合法。
    # 统一包一层 async IIFE，脚本内部照旧写 await / return（2026-11-23 修）。
    wrapped = ("(async () => {\n" + script.strip() + "\n})()"
               ".catch((e) => { console.error(String((e && e.stack) || e)); process.exit(1); });\n")
    proc = subprocess.run(
        [str(exe), "nodejs"],
        input=wrapped,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    raw = (proc.stdout or "") + "\n" + (proc.stderr or "")

    # 优先读结果文件：ego 崩溃时会吞掉 console 输出，但文件已落盘
    if result_path:
        rp = Path(result_path)
        if rp.exists():
            try:
                data = json.loads(rp.read_text(encoding="utf-8"))
                rp.unlink(missing_ok=True)
                return data
            except Exception:
                pass

    lines = [ln for ln in raw.splitlines() if ln.strip().startswith(RESULT_TAG)]
    if not lines:
        tail = "\n".join(_mask(raw, secrets).strip().splitlines()[-12:])
        raise RuntimeError(
            f"ego 未返回结果（rc={proc.returncode}）。末段输出：\n{tail}"
        )
    payload = lines[-1].strip()[len(RESULT_TAG):]
    try:
        return json.loads(payload)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"结果不是合法 JSON：{payload[:200]}（{e}）") from e


def run_task(body, timeout=300, with_creds=True, account=None):
    """拼装「import 公共层 + 执行任务体 + 输出结果」，返回 dict。

    body 是一段 JS，需要 `return` 一个可 JSON 化的对象；
    公共层以变量 `oa` 可用；with_creds 为真时另有 `ACCOUNT` / `PASSWORD`。
    """
    result_file = Path(tempfile.gettempdir()) / f"ego_result_{uuid.uuid4().hex}.json"
    result_file.unlink(missing_ok=True)
    head = [
        f'const oa = await import("{lib_url()}");',
        f'const RESULT_PATH = {json.dumps(str(result_file).replace(chr(92), "/"))};',
    ]
    secrets = ()
    if with_creds:
        acc, pwd = get_credentials(account)
        head.append(f"const ACCOUNT = {json.dumps(acc, ensure_ascii=False)};")
        head.append(f"const PASSWORD = {json.dumps(pwd, ensure_ascii=False)};")
        secrets = (pwd,)

    script = (
        "\n".join(head)
        + "\nconst __result = await (async () => {\n"
        + body.strip()
        + "\n})();\nawait oa.writeResult(RESULT_PATH, __result);\noa.emit(__result);\n"
    )
    return run_js(script, timeout=timeout, secrets=secrets, result_path=result_file)


if __name__ == "__main__":
    # 自检：找 CLI、取凭据、跑一次空任务
    sys.stdout.reconfigure(encoding="utf-8")
    exe = find_ego_exe()
    print("ego-browser:", exe)
    acc, _ = get_credentials()
    print("凭据账号:", acc)
    out = run_task("return { ok: true, lib: true };", timeout=120)
    print("往返结果:", out)
