# -*- coding: utf-8 -*-
"""OA 表单字段字典：单一真源，取代各模块里各写一份的 F 常量。

为什么集中：
- m04/m05/m06 原先在「data 版」和「fill 版」各存一份 F 字典，改一处忘另一处；
- 字段 id 是 OA 页面探针实测值，散着放没法一眼核对，也没法生成对照表。

用法（保持与旧代码同形，改一行即可）：
    from oa_common import form_fields as ff
    F = ff.F("m05")                      # {"合同总金额": "field41345", ...}
    FIXED = ff.fixed("m05")              # {"field41307": "1528", ...}
    PI = ff.detail("m06", "detail0")     # {"费用说明": "field43271", ...}
    BTN = ff.add_button("m06", "detail0")  # "$addbutton0$"

数据文件：`oa_common/form_fields.json`（与代码同仓，改字段先改 json）。
"""
import json
from functools import lru_cache
from pathlib import Path

JSON_PATH = Path(__file__).with_name("form_fields.json")


@lru_cache(maxsize=1)
def _all():
    return json.loads(JSON_PATH.read_text(encoding="utf-8"))


def _form(form):
    d = _all().get(form)
    if not d:
        raise KeyError(f"表单不存在：{form}（可选 {[k for k in _all() if not k.startswith('_')]}）")
    return d


def F(form):
    """主表字段：{业务名: field_id}。"""
    return {f["key"]: f["field_id"] for f in _form(form).get("fields", [])}


def kind_of(form, key):
    """main / detail_row / checkbox / fixed。"""
    for f in _form(form).get("fields", []):
        if f["key"] == key:
            return f.get("kind", "main")
    raise KeyError(f"{form} 无字段 {key}")


def fixed(form):
    """固定值：{field_id: value}`。"""
    return dict(_form(form).get("fixed") or {})


def checkbox(form):
    """复选组：{选项名: field_id}`。"""
    return dict(_form(form).get("checkbox") or {})


def details(form):
    """所有明细表名：['detail0', 'detail4', ...]。"""
    return list((_form(form).get("details") or {}).keys())


def detail(form, name):
    """明细表字段：{业务名: field_id}。"""
    d = (_form(form).get("details") or {}).get(name)
    if not d:
        raise KeyError(f"{form} 无明细表 {name}")
    return {f["key"]: f["field_id"] for f in d.get("fields", [])}


def add_button(form, name):
    d = (_form(form).get("details") or {}).get(name) or {}
    return d.get("add_button", "")


def workflow(form):
    return str(_form(form).get("workflow", ""))


def title_prefix(form):
    return _form(form).get("title_prefix", "")


def summary():
    """给对照卡/自检用：每表单的字段数与构成。"""
    out = []
    for name, d in _all().items():
        if name.startswith("_"):
            continue
        fs = d.get("fields", [])
        kinds = {}
        for f in fs:
            k = f.get("kind", "main")
            kinds[k] = kinds.get(k, 0) + 1
        out.append({
            "form": name, "label": d.get("label", ""), "workflow": d.get("workflow", ""),
            "fields": len(fs), "kinds": kinds,
            "checkbox": len(d.get("checkbox") or {}),
            "fixed": len(d.get("fixed") or {}),
            "details": {k: len(v.get("fields", [])) for k, v in (d.get("details") or {}).items()},
        })
    return out
