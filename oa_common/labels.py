# -*- coding: utf-8 -*-
"""状态与类型的中文名（单一真源，2026-11-12）。

为什么单独一个文件：中文名原来散在三处——`tools/export_view.py` 的
KIND_CN/STATUS_CN、`oa_common/dashboard.py` 的 Q_WORD、以及各 CLI 只打代码。
改一次译名要动三处，必然漏。收口到这里，看板、字段卡、命令行、状态统计共用。

约定：**代码在前、中文在后**（`m04 供应商建档`、`queued 待发草稿`）。
这样既能直接对上库里的值，人也不用查表。
"""
from __future__ import annotations

# 任务类型（queue.kind）
KIND_CN = {
    "m01in": "申购需求",
    "m02": "事项审批",
    "m04": "供应商新增",
    "m05": "合同会签",
    "m06": "付款申请",
    "danju": "单据类",
    "recv": "银行回单",
    "cert": "供应商证照",
    "accept": "验收资料",
    "archive": "归档",
}

# 任务状态（queue.status）
STATUS_CN = {
    "new": "新建",
    "parsing": "解析中",
    "parsed": "已解析",
    "queued": "待发草稿",
    "drafting": "填报中",
    "drafted": "已存草稿",
    "submitted": "已提交",
    "archived": "已归档",
    "offline": "线下付款",          # <2000 免 OA：纸质签字后付款，回单到即归档
    "failed": "异常",
    "needs_human": "待确认",
    "needs_agent": "待识别",
}


def kind(code: str) -> str:
    """`m04` → `m04 供应商建档`；不认识的代码原样返回。"""
    code = str(code or "")
    return f"{code} {KIND_CN[code]}" if code in KIND_CN else code


def status(code: str) -> str:
    """`queued` → `queued 待发草稿`；不认识的代码原样返回。"""
    code = str(code or "")
    return f"{code} {STATUS_CN[code]}" if code in STATUS_CN else code


def kind_cn(code: str) -> str:
    """只要中文名（看板表格这类不需要代码的地方用）。"""
    return KIND_CN.get(str(code or ""), str(code or ""))


def status_cn(code: str) -> str:
    return STATUS_CN.get(str(code or ""), str(code or ""))
