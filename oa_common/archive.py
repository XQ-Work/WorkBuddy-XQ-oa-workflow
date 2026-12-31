# -*- coding: utf-8 -*-
"""采购项目档案 项目夹定位 + 双轨归档（查阅轨定稿册组装 / 台账快照）。

双轨：
  · 任务轨 = paths.ARCHIVE（记录/项目档案）—— 过程全量，办结后原地不动，供机器重跑/对账。
  · 查阅轨 = paths.ARCHIVED_SMALL / ARCHIVED_LARGE（归档/日常采购·采购合同）——
             从交付区(paths.DELIVER)按“功能”组装一份定稿册，一项目一夹、①②③业务顺序、
             夹名带〔办结日期〕；同时把整套台账快照刷进 归档/台账快照。
归档=组装副本(零删除)，取出=把定稿册移入 运行/state/归档取出回收，记录轨始终不受影响。
"""
import datetime
import re
import shutil
from pathlib import Path

from oa_common import paths, projcode


def norm(s):
    return re.sub(r"[（）()【】\[\]\s\-_·、,，:：]", "", s or "")


class AmbiguousProject(RuntimeError):
    """同名项目有多个候选：停下来让人指定编号，不猜（2026-11-17）。"""

    def __init__(self, matter, cands):
        self.matter = matter
        self.candidates = [c.name for c in cands]
        super().__init__(f"「{matter}」有 {len(cands)} 个候选项目夹：{'、'.join(self.candidates)}")


# 交付区“功能” -> 查阅册里的浏览名（顺序=人看档案的业务直觉顺序，非流程编号）。
# 合同口径：档案放“用印合同”（已盖章生效版），未盖章原件属过程件留在任务轨。
# 2026-11-17 补 01 申购单：`03` 三节定的 9 类里，它的定稿就是「签批链完整的扫描件」，
# 而签字件只进项目夹、不进交付区，所以必须从项目夹取（见 _project_file）。
BROWSE_ORDER = [
    ("申购单", "申购单"),                       # 01
    ("事项审批", "事项审批"),                   # 02
    ("比质比价报告单", "比质比价报告"),           # 03
    ("报价单", "供应商报价单及资质"),             # 04（原来简称「报价单」，与文件名不一致）
    ("合同会签", "合同会签"),                   # 05（顺序修正：会签在合同前）
    ("__合同__", "采购合同"),                   # 06 特殊：优先用印合同，回退未盖章采购合同
    ("付款单", "付款单"),                       # 07 申请书
    ("付款申请", "付款流程"),                   # 07 OA 审批记录（原来漏了）
    ("验收单", "验收资料"),                     # 08 合并件
    ("发票", "发票"),                          # 08
    ("其他", "其他"),
]

# 功能 -> 项目夹阶段夹：归档优先取**项目夹里的定稿件**（签字扫描件、用印件），
# 没有才回退交付区的生成件。这样签字回传的图片才会进归档册（2026-11-17）。
STAGE_OF = {
    "申购单": "01_申购单",
    "事项审批": "02_事项审批",
    "比质比价报告单": "03_比质比价",
    "报价单": "04_报价资质",
    "合同会签": "05_合同会签",
    "__合同__": "06_采购合同",
    "付款单": "07_付款",
    "付款申请": "07_付款",
    "发票": "08_验收资料",     # 规范：发票属 08；老项目仍可能在 07，_project_file 会回退
    "验收单": "08_验收资料",
}
# 阶段夹里这些不是归档件（生成件原件、说明文字），取件时跳过
_STAGE_SKIP_EXTS = {".xlsx", ".xls", ".xlsm", ".docx", ".doc", ".txt", ".json", ".csv"}

# 取件时的类型关键词（同一阶段夹里区分多类件）
KIND_KEYS = {
    "申购单": ("申购单", "采购申请", "申请表"),
    "事项审批": ("事项审批",),
    "比质比价报告单": ("比质比价", "比价"),
    "报价单": ("报价单", "资质", "报价"),
    "合同会签": ("合同会签", "流程会签"),
    "__合同__": ("采购合同", "合同"),
    "付款单": ("付款单",),
    "付款申请": ("付款流程", "付款申请"),   # 名称写「付款流程」，别被付款单抢走
    "验收单": ("验收资料", "验收单"),          # 固定资产单另列，别被当普通验收单取走
    "固定资产验收单": ("固定资产",),
    "发票": ("发票",),
    "银行回单": ("回单",),
}
# 银行回单永远占最后格：到=真实付款凭证→〔办结〕；未到=放待补占位→〔归档·待付〕，
# 回单到后重跑归档自动补入并升级。
RECEIPT_LABEL = "银行回单"
# 生成物料（送签/做账表单，非真实凭证）：单列一组，进册末尾「生成物料」子夹并标注
GEN_ITEMS = [
    ("验收单", "验收单"),
    ("付款单", "付款单"),
]
GEN_SUBDIR = "生成物料（非真实凭证）"


def _ord(i):
    return f"{i + 1:02d}"       # 册内序号：01 起两位数，不用符号


def _ledger_dir():
    return paths.DATA / "记录/台账"


def _code_matter(folder_name):
    """从 '20261110001-高效沉淀池遮阳板〔办结…〕' 或旧 '2026-009-xx' 解析 code + matter。

    2026-11-10：统一走 projcode.parse，同时认新旧编号并剥〔状态〕括号。
    """
    p = projcode.parse(folder_name)
    return (p["code"], p["short"]) if p else (None, folder_name)


def _latest_deliver(func, matter):
    """交付/func 里匹配该事项、日期前缀最新的那份 PDF。"""
    if func == "__合同__":
        return _latest_deliver("用印合同", matter) or _latest_deliver("采购合同", matter)
    from oa_common import deliver as _dv
    files = _dv.find_delivered(func, matter, newest=False)
    return files[-1] if files else None


def _pick_latest(files, matter):
    nm = norm(matter)
    cands = [(re.match(r"^(\d{8})", f.name).group(1) if re.match(r"^(\d{8})", f.name) else "00000000", f)
             for f in files if (nm and nm in norm(f.name))]
    return max(cands)[1] if cands else None


RECEIPT_STAGE = "09_银行回单"
RECEIPT_EXTS = {".pdf", ".png", ".jpg", ".jpeg"}
IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}
PAID_MARK = "人工确认已付.txt"       # 回单确实取不到时的人工出口（archive --paid 写入）
_PAGE_TAIL = re.compile(r"[_\-\s]?(\d{1,3})$")


def _img_to_pdf(imgs, out):
    """多张图 → 一个多页 PDF。实现委托给 upload_doc，归档与上传共用同一套版式。"""
    from oa_common import upload_doc
    return upload_doc.img_to_pdf(imgs, out)


def _page_group(src):
    """同目录、同前缀的连续页：`申购单（X）_01.jpg` + `_02.jpg` → 一组。

    单张（没有页码尾缀）时只返回自己；非图片也只返回自己。
    """
    if src.suffix.lower() not in IMG_EXTS:
        return [src]
    base = _PAGE_TAIL.sub("", src.stem)
    grp = [f for f in src.parent.iterdir()
           if f.is_file() and f.suffix.lower() in IMG_EXTS
           and _PAGE_TAIL.sub("", f.stem) == base]

    def _no(f):
        m = re.search(r"(\d{1,3})$", f.stem)
        return int(m.group(1)) if m else 0

    return sorted(grp or [src], key=lambda f: (_no(f), f.name))


def proj_dir(code, matter=""):
    """按编号前缀在任务轨找项目夹（带〔状态〕后缀也命中）。

    编号精确唯一才返回；同名多候选返回 None，交上层停下——不猜（与 project_dir 同口径）。
    """
    root = paths.ARCHIVE
    if not root.is_dir():
        return None
    code = str(code or "").strip()
    if code:
        hits = [d for d in sorted(root.iterdir())
                if d.is_dir() and (d.name == code or d.name.startswith(code + "-"))]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return None
    nm = norm(matter)
    if nm:
        hits = []
        for d in sorted(root.iterdir()):
            if not d.is_dir():
                continue
            p = projcode.parse(d.name) or {}
            if norm(p.get("short", "")) == nm:
                hits.append(d)
        if len(hits) == 1:
            return hits[0]
    return None


def _in_stage(proj, stage=RECEIPT_STAGE):
    """项目夹某阶段夹里的文件，按 mtime 倒序（最新在前）。"""
    d = Path(proj) / stage
    if not d.is_dir():
        return []
    files = [f for f in d.rglob("*") if f.is_file() and f.suffix.lower() in RECEIPT_EXTS]
    return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)


def _paid_files(proj):
    """已经证明「这笔付了」的文件：真回单在前（mtime 倒序），人工确认标记排末尾。"""
    got = _in_stage(proj)
    mark = Path(proj) / RECEIPT_STAGE / PAID_MARK
    if mark.is_file():
        got.append(mark)
    return got


def _latest_receipt(code=None, matter=""):
    """回单「到位」判据（用户确认 2026-11-17：看到银行回单即办结）。

    ① 本项目夹 `09_银行回单\\` 里有回单（或 `人工确认已付.txt`）→ 已付。
       **这是唯一权威判据，不看文件名**——回单名只表达收款人/金额/日期，本来就不含事项名；
    ② 回退扫回单区（`10_投料\\银行回单`，含已完成\\<收款人>\\），按事项名匹配，
       用来兼容 m07 还没归位、或摘要写了事项名但尚未被 match_archive 处理的历史件；
    ③ 都没有 → 未付。
    """
    proj = proj_dir(code, matter)
    if proj:
        got = _paid_files(proj)
        if got:
            return got[0]
    root = Path(paths.RECEIPT_DIR)      # 2026-11-17 修：原写死 工作/银行回单（该目录并不存在）
    if not root.is_dir():
        return None
    return _pick_latest([f for f in root.rglob("*") if f.suffix.lower() in RECEIPT_EXTS], matter)


ALT_STAGE = {"发票": ["07_付款"], "验收单": ["07_付款"]}


# 08 合并件的三个源件（用户 2026-11-25：验收资料 = 验收单 + 入库单 + 现场照片）
_08_KINDS = ("验收单", "入库单", "现场照片")


def _collect_08(proj):
    """按类别取 08 源件；缺哪件就跳过哪件（用户 2026-11-25 方案 A）。

    货物：入库单 + 验收单 + 现场照片；固定资产：固定资产件 + 照片；
    服务/工程：验收（竣工）单 + 照片。照片全场景可选。
    """
    d = Path(proj) / "08_验收资料"
    if not d.is_dir():
        return []
    kinds = _08_KINDS
    try:
        from oa_common import kit as _kit
        cat = _kit.category_of(proj)
        if cat == "固定资产":
            kinds = ("固定资产", "现场照片")
        elif cat in ("服务", "工程"):
            kinds = ("验收单", "现场照片")
    except Exception:
        pass
    out = []
    for k in kinds:
        hits = [f for f in d.rglob("*.pdf")
                if k in f.name and not f.name.startswith("08 验收资料")]
        if hits:
            out.append(sorted(hits, key=lambda f: (-f.stat().st_size))[0])
    return out


def _merge_pdfs(files, dst):
    import pymupdf
    doc = pymupdf.open()
    for f in files:
        s = pymupdf.open(str(f))
        doc.insert_pdf(s)
        s.close()
    doc.save(str(dst))
    doc.close()


def _project_file(func, code, matter):
    """项目夹对应阶段夹里的定稿件：签字/用印扫描件优先，其次最新。

    只认项目夹里实际有的件；生成件原件（xlsx / docx 等）不算归档件，跳过。
    """
    stage = STAGE_OF.get(func)
    if not stage:
        return None
    proj = proj_dir(code, matter)
    if not proj:
        return None
    stages = [stage] + ALT_STAGE.get(func, [])
    d = next((Path(proj) / x for x in stages if (Path(proj) / x).is_dir()), None)
    if d is None:
        return None
    files = [f for f in d.rglob("*")
             if f.is_file() and f.suffix.lower() not in _STAGE_SKIP_EXTS]
    if not files:
        return None
    # 按类型筛：同一阶段夹里可能有多类件（07 有付款单+付款流程、08 有验收资料+发票），
    # 只按体积/时间挑会把付款单当成付款流程、把验收资料当成发票（2026-11-25 实测）
    keys = KIND_KEYS.get(func, ())
    if keys:
        same = [f for f in files if any(k in f.name for k in keys)]
        # 夹里有件但没有这一类 → 就是「没有」，不能拿别的件顶上（2026-12-07 修）：
        # 08_验收资料 只有发票时，原来会把发票当验收单抄进定稿册，册里凭空多一张
        # 「08 验收单」，内容和发票一模一样（20261123001 实测 153731 字节、同 mtime）。
        if not same:
            return None
        files = same

    def _rank(f):
        signed = any(k in f.name for k in ("签字", "签章", "用印", "扫描"))
        try:
            st = f.stat()
            mt, sz = st.st_mtime, st.st_size
        except OSError:
            mt, sz = 0, 0
        # 体积定胜负：系统生成的空白模板几十~百来 KB，真实扫描件通常几百 KB 以上。
        # 原来只按 mtime 取最新，结果把当天生成的空报告选进了定稿册（2026-11-24）
        return (signed, sz, mt)

    return max(files, key=_rank)


def _resolve(item, matter, code=None):
    func, label = item
    if func == "__回单__":
        return _latest_receipt(code, matter), label
    hit = _project_file(func, code, matter)     # ① 项目夹定稿件（签字扫描件）
    if not hit:                                # ② 回退交付区生成件
        hit = _latest_deliver(func, matter)
        if not hit and func == "合同会签":       # 历史交付件仍叫「流程会签」
            hit = _latest_deliver("流程会签", matter)
    return hit, label


def is_paid(code=None, matter=""):
    """付款态：本项目 `09_银行回单` 有回单 = 已付清 = 办结（用户确认 2026-11-17）。

    `<2000` 线下付款同样按这条判——只要回单进了 09 夹就算办结。
    兼容老写法 `is_paid("事项名")`：只传一个非编号参数时按事项名处理。
    """
    if not matter and code and not re.match(r"^(\d{8}\d{3}|\d{4}-\d{3})$", str(code).strip()):
        code, matter = None, code
    return _latest_receipt(code, matter) is not None


def build_browse_folder(code, matter, amt, big, done_date=None, dry=False):
    """从交付区/回单区组装一册定稿 → 归档/架/code-matter〔状态+日期〕。
    回单到→〔办结〕；未到→〔归档·待付〕且末格留“银行回单（待补）”占位。
    主件按业务顺序进册根；验收单/付款单等生成物料单列「生成物料」子夹并标注。

    归档册统一 PDF（用户确认 2026-11-17）：图片转 PDF，同前缀多图合并为多页 PDF；
    项目夹里的原图不动（入架是复制，不是移动）。
    """
    done_date = done_date or datetime.date.today().strftime("%Y%m%d")
    shelf = projcode.shelf_dir(code, big)   # 40_归档\<年份>\<采购合同|日常采购>
    try:                                   # 金额美化：整数去掉 .0
        amt_disp = int(float(amt)) if amt not in (None, "") else ""
    except (TypeError, ValueError):
        amt_disp = amt
    amt_tag = f"·金额：{amt_disp}" if amt_disp not in (None, "") else ""
    receipt = _latest_receipt(code, matter)
    state = "办结" if receipt else "归档·待付"
    dest = shelf / f"{code}-{matter}〔{state}{done_date}〕"
    picked = []

    def _sha(f):
        import hashlib
        return hashlib.sha256(Path(f).read_bytes()).hexdigest()

    def emit(items, target_dir, start=0, skip_dupes=False):
        """按连续序号写主件/生成物料，返回下一个可用序号。

        归档册统一 PDF（用户确认 2026-11-17）：源件是图片时转 PDF；
        同前缀多图（`_01/_02`）合并为一份多页 PDF。项目夹仍留原图——入架是复制。
        """
        k = start
        for it in items:
            src, _ = _resolve(it, matter, code)
            if not src:
                continue
            is_img = src.suffix.lower() in IMG_EXTS
            ext = ".pdf" if is_img else src.suffix
            # 统一命名（用户 2026-11-21）：NN 类型（项目 状态）金额：X.pdf
            from oa_common import naming_std as _ns
            _sg = any(t in src.name for t in ("已签字", "签字", "扫描"))
            _st = any(t in src.name for t in ("已用印", "用印", "签章"))
            # 传 it[0]（类型键），不能传 it[1]（显示名）：显示名「比质比价报告」
            # 不在 STAGE_NO 里，会丢掉 03 前缀（2026-11-25 修）。
            # 06 用的是特殊键 __合同__，要换成真类型名再查编号。
            _kind = "采购合同" if it[0] == "__合同__" else it[0]
            _nm = _ns.archive_name(_kind, matter, amt, ext, signed=_sg, stamped=_st)
            # 08 合并件：验收单 + 入库单 + 现场照片 合成一份多页「08 验收资料」
            if _kind == "验收单":
                grp = _collect_08(proj_dir(code, matter))
                if len(grp) >= 2:
                    _mname = _ns.archive_name("验收资料", matter, amt, "pdf")
                    if skip_dupes and (dest / _mname).exists():
                        continue          # 主件已有同一份合并件，生成物料不再重复
                    out = target_dir / _mname
                    if not dry:
                        target_dir.mkdir(parents=True, exist_ok=True)
                        _merge_pdfs(grp, out)
                    picked.extend(grp)
                    k += 1
                    continue
            # 生成物料只收系统生成件：与主件同哈希的不再抄一份（2026-11-25）
            if skip_dupes and not dry:
                # 与主件（dest 根）或已收的生成物料同哈希 → 不重复收
                pool = list(dest.glob("*.pdf")) + list(target_dir.glob("*.pdf"))
                if any(_sha(x) == _sha(src) for x in pool):
                    continue
            out = target_dir / _nm
            if not dry:
                target_dir.mkdir(parents=True, exist_ok=True)
                if is_img:
                    grp = _page_group(src)
                    _img_to_pdf(grp, out)
                    picked.extend(grp)
                else:
                    shutil.copy2(str(src), str(out))
                    picked.append(src)
            else:
                picked.append(src)
            k += 1
        return k

    nxt = emit(BROWSE_ORDER, dest)           # 主件（真实/生效凭证）
    if not dry and not dest.is_dir():
        dest.mkdir(parents=True, exist_ok=True)   # 交付区一件都没匹配上时，后面还要写回单/占位
    # 银行回单永远占末格
    if receipt:
        from oa_common import naming_std as _ns
        is_img = receipt.suffix.lower() in IMG_EXTS
        ext = ".pdf" if is_img else receipt.suffix
        # 回单编号固定取类型号 09（用户确认 2026-11-25）。
        # 原写法用"第几个进册"当序号，前面只到 01/02 时就编成 03，与命名规范对不上。
        if receipt.name == PAID_MARK:
            # 人工确认标记要一眼可辨：归档册里不能和真回单长得一样
            out = dest / (f"{_ns.STAGE_NO.get('银行回单', '09')} 银行回单（人工确认已付·{matter}）"
                          f"金额：{amt_disp}{ext}")
        else:
            out = dest / _ns.archive_name("银行回单", matter, amt, ext)
        if not dry:
            if is_img:
                _img_to_pdf([receipt], out)
            else:
                shutil.copy2(str(receipt), str(out))
        picked.append(receipt)
    elif not dry:
        from oa_common import naming_std as _ns2
        (dest / f"{_ns2.STAGE_NO.get('银行回单', '09')} {RECEIPT_LABEL}"
                 "（待补·回单到即自动补入并升级办结）.txt").write_text(
            "本单交付文档已归档，但银行回单尚未收到，付款未确认。\n"
            "回单一到，重跑 `archive {code}`（或 m07 回单归位）即自动把回单补进本格，"
            "并把本册从〔归档·待付〕升级为〔办结〕。".format(code=code), encoding="utf-8")
    emit(GEN_ITEMS, dest / GEN_SUBDIR, skip_dupes=True)   # 生成物料：只收系统生成件
    return dest, picked


def remove_browse_folder(code):
    """取出：把该编号的定稿册移进 运行/state/归档取出回收（零删除，可再找回）。
    回收目标名带时分秒 + 撞名自动加序号，避免同日重复归档/取出互相覆盖。"""
    trash = paths.STATE / "归档取出回收"
    moved = []
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    shelves = []
    root = paths.ARCHIVE_ROOT                     # 40_归档
    if root.is_dir():
        # 现行层级：40_归档\<架>\<年>（2026-11-23 用户改，架在上）
        for _sn in ("采购合同", "日常采购"):
            _sh = root / _sn
            if _sh.is_dir():
                shelves.append(_sh)
                shelves += [y for y in _sh.iterdir() if y.is_dir() and y.name[:4].isdigit()]
        # 兼容旧层级：40_归档\<年>\<架>
        for y in root.iterdir():
            if y.is_dir() and y.name[:4].isdigit():
                shelves += [y / "采购合同", y / "日常采购"]
    for shelf in shelves:
        if not shelf.is_dir():
            continue
        for d in shelf.iterdir():
            if d.is_dir() and _code_matter(d.name)[0] == code:
                trash.mkdir(parents=True, exist_ok=True)
                base = f"{stamp}-{d.name}"
                dst = trash / base
                n = 1
                while dst.exists():
                    n += 1
                    dst = trash / f"{base}#{n}"
                d.rename(dst)
                moved.append(dst)
    return moved


# ---------- 台账快照：整套记录型台账随档留一份 ----------
# 通配“记录/台账”里所有含“台账”的 .xlsx（自动适配 01_~06_ 前缀），归档台账另计不重复。
_SNAP_EXCLUDE = "归档台账"        # 归档台账已是 归档/归档台账.xlsx 分身，不再进快照
_SNAP_SUBDIRS = ["单据流水"]      # 采购台账_YYYY / 付款台账_YYYY（真实账号原样随档，用户本机）


def refresh_snapshots(dry=False):
    """把 记录/台账 的整套记录型台账 + 进度总览刷新进 归档/台账快照。
    改名/换前缀后残留的旧快照副本移入 state/快照旧版回收（零删除），保持快照与源一致。"""
    snap = paths.ARCHIVE_ROOT / "台账快照（随档留一份）"   # 原漏了 40_ 前缀，误建了 OA工作流\归档\
    src_led = _ledger_dir()
    src_files = [f for f in sorted(src_led.glob("*.xlsx"))
                 if "台账" in f.name and _SNAP_EXCLUDE not in f.name and not f.name.startswith("~")]
    want = {f.name for f in src_files}
    copied = []
    if not dry:
        snap.mkdir(parents=True, exist_ok=True)
        # 清掉源里已不存在的旧快照（改名/删除导致）
        stale = paths.STATE / "快照旧版回收"
        for g in snap.glob("*.xlsx"):
            if g.name not in want and not g.name.startswith("~"):
                stale.mkdir(parents=True, exist_ok=True)
                g.rename(stale / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{g.name}")
        for f in src_files:
            shutil.copy2(str(f), str(snap / f.name))
            copied.append(f.name)
    else:
        copied = [f.name for f in src_files]
    for sub in _SNAP_SUBDIRS:
        sdir = src_led / sub
        if sdir.is_dir():
            t = snap / sub
            if not dry:
                t.mkdir(parents=True, exist_ok=True)
            for f in sorted(sdir.iterdir()):
                if f.suffix.lower() in (".xls", ".xlsx") and not f.name.startswith("~"):
                    if not dry:
                        shutil.copy2(str(f), str(t / f.name))
                    copied.append(f"{sub}/{f.name}")
    if paths.BOARD.exists():
        if not dry:
            shutil.copy2(str(paths.BOARD), str(paths.ARCHIVE_ROOT / "进度总览（快照）.xlsx"))
        copied.append("进度总览（快照）.xlsx")
    return copied


def _amt_of(proj):
    """主档里的金额（预估优先，其次合同额），用于同名项目消歧。"""
    import sqlite3
    code = Path(proj).name.split("-")[0]
    try:
        c = sqlite3.connect(str(paths.DB))
        r = c.execute("select est_amount, contract_amount from projects where code=?",
                      (code,)).fetchone()
        c.close()
        for v in (r or ()):
            if v not in (None, "", 0):
                return float(v)
    except Exception:
        pass
    return None


def project_dir(matter_name, create=True, amount=None):
    """返回项目夹 Path（不建子目录）。

    2026-11-17（用户确认）：先按**精确简称**匹配，再退回唯一包含匹配；
    命中多个候选就停（AmbiguousProject），不再“撞到第一个就复用”——
    同名项目同时存在时，靠名字猜必然串件，宁可停下来问。
    """
    keys = [matter_name]
    for suf in ("申购单", "申购", "采购", "服务", "及耗材", "明细", "修改", "终版", "定稿"):
        for k in list(keys):
            if k.endswith(suf) and len(k) - len(suf) >= 2:
                keys.append(k[:-len(suf)])
    nk = [norm(k) for k in keys if len(norm(k)) >= 2]

    if paths.ARCHIVE.is_dir():
        dirs = [d for d in sorted(paths.ARCHIVE.iterdir(), reverse=True) if d.is_dir()]
        # ① 精确简称（20261117001-维修用品 → 维修用品）；先认原名，再认去尾缀变体
        shorts = [(d, norm((projcode.parse(d.name) or {}).get("short", ""))) for d in dirs]
        full = [d for d, s in shorts if s and s == norm(matter_name)]
        if len(full) == 1:
            return full[0]
        if len(full) > 1:
            # 同名多候选时先按金额消歧：单据金额与某个项目的预估/合同额完全相等才认
            if amount is not None:
                hit = [d for d in full if _amt_of(d) is not None
                       and abs(_amt_of(d) - float(amount)) < 0.01]
                if len(hit) == 1:
                    return hit[0]
            raise AmbiguousProject(matter_name, full)
        exact = [d for d, s in shorts if s and s in nk]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise AmbiguousProject(matter_name, exact)
        # ② 包含匹配只在唯一时采用，且**只用原名**、不用去尾缀变体（2026-11-23）：
        #    「维修用品及耗材」若剥成「维修用品」，会误中「高效过滤棉及其他维修用品」。
        _kb = [norm(matter_name)] if len(norm(matter_name)) >= 4 else []
        loose = [d for d in dirs if any(k in norm(d.name) for k in _kb)]
        # 2026-12-02（全流程验证 P1-04）：包含匹配必须带金额佐证。
        # 原来只要名字互为子串就认，「潜污泵配件12月」被并进「潜污泵配件（12月）」且不报错。
        # 给了金额却对不上的，一律不补全（宁可不认，也不串件）；没给金额才维持原行为。
        if amount is not None and loose:
            _hit = [d for d in loose if _amt_of(d) is not None
                    and abs(_amt_of(d) - float(amount)) < 0.01]
            loose = _hit
        if len(loose) == 1:
            print(f"    [夹] 「{matter_name}」按包含匹配命中 {loose[0].name}")
            return loose[0]
        if len(loose) > 1:
            raise AmbiguousProject(matter_name, loose)

    if not create:
        return None
    # 新规则（用户确认 2026-11-08）：YYYYMMDDNNN，当日序号跨日归零，
    # 先 mkdir 占位成功才算取到，10 次被占则报错不猜号。
    d = projcode.alloc(paths.ARCHIVE, matter_name)
    # 2026-11-13（复盘 W6）：建夹即登记主档，避免「有夹无主档、账实不符」。
    # 登记失败不拦建夹（钱的事后面还要补），但要吵一声。
    try:
        from oa_common import moneyline
        p = projcode.parse(d.name) or {}
        if p.get("code"):
            moneyline.upsert_project(p["code"], matter_name)
            print(f"    [主档] 新建项目夹 {p['code']}，已同步登记主档")
    except Exception as e:
        print(f"    [主档] 登记失败（不影响建夹）：{str(e)[:80]}")
    return d


def new_project_dir(matter_name):
    """出单专用：永远新取号，不复用同名夹（用户确认 2026-12-02）。

    规则：只要是从「生成申购单」开始的一律算新项目；项目名允许重复，靠前缀编号区分。
    因此这里既不查已有夹，也不做任何名称匹配——正是 P1-02/P1-04 的根治点。
    """
    d = projcode.alloc(paths.ARCHIVE, matter_name)
    try:
        from oa_common import moneyline
        p = projcode.parse(d.name) or {}
        if p.get("code"):
            moneyline.upsert_project(p["code"], matter_name)
            print(f"    [主档] 新建项目夹 {p['code']}，已同步登记主档")
    except Exception as e:
        print(f"    [主档] 登记失败（不影响建夹）：{str(e)[:80]}")
    return d


_DONE_RE = None


def last_done_date(code):
    """取该项目上一次归档时的〔办结/待付YYYYMMDD〕（2026-12-02，修 P1-06）。

    取出时整册被移进 运行/state/归档取出回收/<stamp>-<原目录名>，原日期就在目录名里。
    归档时沿用它，`取出→再归档` 才不会把 20261127 刷成当天。
    """
    global _DONE_RE
    if _DONE_RE is None:
        import re as _re
        _DONE_RE = _re.compile(r"〔(?:办结|归档·待付)(\d{8})〕")
    # ① 归档架上已有该册 → 用它自己的日期（待付→办结 这类「册子还在」的场景）。
    #    回收区里可能躺着更早的历史记录，直接取会倒退（实测 20261123009 册子是 20261201，
    #    回收区最新记录却是 20261127）。
    try:
        if paths.ARCHIVE_ROOT.is_dir():
            for d in sorted(paths.ARCHIVE_ROOT.rglob(f"{code}-*"), reverse=True):
                if d.is_dir():
                    m = _DONE_RE.search(d.name)
                    if m:
                        return m.group(1)
    except Exception:
        pass
    # ② 册子已不在架（取出过）→ 从回收区找最近一次
    trash = paths.STATE / "归档取出回收"
    if not trash.is_dir():
        return None
    for d in sorted(trash.iterdir(), reverse=True):     # 目录前缀是 yyyymmdd-HHMMSS
        if not d.is_dir() or f"{code}-" not in d.name:
            continue
        m = _DONE_RE.search(d.name)
        if m:
            return m.group(1)
    return None
