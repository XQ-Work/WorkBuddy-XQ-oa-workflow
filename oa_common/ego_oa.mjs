/**
 * ego-browser 公共层：把 OA 的重复动作收在一处。
 *
 * 用法（由 Python 侧 ego_bridge.run_task 拼装后交给 CLI 执行）：
 *   const oa = await import("file:///.../ego_oa.mjs");
 *   const { task, page } = await oa.openSpace("m02-事项审批");
 *   await oa.login(page, ACCOUNT, PASSWORD);
 *   await oa.gotoAdd(page, 475401);
 *   await oa.fill(page, 'input#requestname', "测试");
 *   return { url: await page.url() };
 *
 * 约定：
 * - 每次运行都是新进程，Space 与页面在结束后销毁，不要指望跨轮保留状态
 * - 输出统一走 oa.emit(obj)，桥接层靠 "@@RESULT@@" 前缀识别
 * - 只点「保存」，永不点「提交」
 */

export const BASE = "http://oa.tus-sound.com";
export const RESULT_TAG = "@@RESULT@@";

/** 开一个 Space 并拿到首页 Page */
export async function openSpace(name) {
  let task;
  try {
    task = await taskSpace(name);
  } catch (e) {
    // 同名 Space 被上一轮残留占住时 resolveTaskSpace 会直接失败，
    // 换一个唯一名重开一次（2026-11-25 实测 m02 连续三次崩在这一步）
    const alt = name + "-" + Date.now().toString(36);
    task = await taskSpace(alt);
  }
  return { task, page: task.page("p1") };
}

/** 输出结构化结果（stdout 通道；进程崩溃时会被吞掉，关键结果请用 writeResult） */
export function emit(obj) {
  console.log(RESULT_TAG + JSON.stringify(obj));
}

/**
 * 把结果写进文件。ego 在异常退出时会丢掉未 flush 的 console 输出，
 * 但已写入磁盘的文件不受影响——关键结果必须走这条。
 */
export async function writeResult(path, obj) {
  const fs = await import("node:fs/promises");
  await fs.writeFile(path, JSON.stringify(obj), "utf-8");
}

/** 普通日志，桥接层原样带回，便于排错 */
export function log(msg) {
  console.log(String(msg));
}

/**
 * 登录。成功返回落地 URL；失败抛错。
 * 注意：ego 的 console.log 输出在 stderr，桥接层已合并两流。
 */
export async function login(page, account, password, opts = {}) {
  const timeout = opts.timeout ?? 30000;
  // 登录页有慢资源（图片/统计脚本），等 load 会 30 秒超时；DOM 就绪足够填表
  await page.goto(BASE + "/login/Login.jsp?logintype=1",
                  { waitUntil: "commit", timeout: 20000 });
  await page.waitForSelector('input[name="loginid"]', { state: "visible", timeout: 30000 });
  await page.fill('input[name="loginid"]', account);
  await page.fill('input[name="userpassword"]', password);
  await page.click('input[name="login"]', { label: "登录 OA" });
  await page.waitForTimeout(opts.settleMs ?? 5000);
  const url = await page.url();
  if (url.includes("Login.jsp")) {
    throw new Error("登录失败，仍停在登录页：" + url);
  }
  return url;
}

/**
 * 打开新增流程表单。
 * @param {number|string} workflowId 流程号，如事项审批 475401
 * @param {string} readySelector 就绪判据，默认事项审批的事项类型下拉
 */
export async function gotoAdd(page, workflowId, readySelector = 'select[name="field493136"]', opts = {}) {
  const url =
    BASE + "/workflow/request/AddRequest.jsp?workflowid=" + workflowId +
    "&isagent=0&beagenter=0";
  await page.goto(url, { timeout: opts.timeout ?? 40000 });
  await page.waitForTimeout(opts.settleMs ?? 6000);
  await page.waitForSelector(readySelector, { timeout: opts.readyTimeout ?? 20000 });
  return page.url();
}

/**
 * 打开**已有草稿**的编辑页（2026-11-18 实测：保存后仍是同一单，requestid 不变）。
 *
 * 两个坑必须绕开，否则只会拿到空壳或「没有权限」：
 *   1) `f_weaver_belongto_userid` 是权限上下文，缺了直接无权限；
 *   2) referer 必须是 OA 内部页——直接 goto 编辑页时 bodyiframe 不加载。
 *      所以先落 ViewRequest，再从页面内 location.href 跳。
 *
 * @param {string|number} requestid 草稿单号
 * @param {object} opts { userId, refererMs, settleMs, timeout }
 */
export async function openDraft(page, requestid, opts = {}) {
  const userId = String(opts.userId ?? "1925");
  await page.goto(viewRequestUrl(requestid), { waitUntil: "domcontentloaded", timeout: opts.timeout ?? 45000 });
  await page.waitForTimeout(opts.refererMs ?? 6000);

  const url =
    BASE + "/workflow/request/ManageRequestNoForm.jsp?" +
    "viewdoc=&fromFlowDoc=" +
    "&f_weaver_belongto_userid=" + userId +
    "&f_weaver_belongto_usertype=0&fromtest=0&uselessFlag=" +
    "&requestid=" + String(requestid) +
    "&isrequest=0&isovertime=0&isaffirmance=&reEdit=1" +
    "&seeflowdoc=0&isworkflowdoc=0&isfromtab=false&isSubmitDirect=";

  await page.evaluate((u) => { window.location.href = u; }, url);
  await page.waitForTimeout(opts.settleMs ?? 9000);
  return page.url();
}

/** 填值（动作自动下探 iframe） */
export async function fill(page, selector, value) {
  await page.fill(selector, String(value));
}

/** 按下标选下拉 */
export async function selectIndex(page, selector, index) {
  await page.selectOption(selector, { index });
}

/** 按可见文本选下拉 */
export async function selectText(page, selector, text) {
  await page.selectOption(selector, { label: text });
}

/** 递归遍历 iframe 读一个控件的值；找不到返回 null */
export async function readValue(page, selector) {
  return page.evaluate((sel) => {
    const walk = (doc) => {
      try {
        const el = doc.querySelector(sel);
        if (el) return el;
      } catch (e) {}
      for (const f of doc.querySelectorAll("iframe")) {
        try {
          const r = walk(f.contentDocument);
          if (r) return r;
        } catch (e) {}
      }
      return null;
    };
    const el = walk(document);
    if (!el) return null;
    if (el.tagName === "SELECT") {
      return el.selectedIndex >= 0 ? el.options[el.selectedIndex].text.trim() : "";
    }
    return el.value ?? "";
  }, selector);
}

/** 下拉里所有可见文本，用于确认选项是否已加载 */
export async function readOptions(page, selector) {
  return page.evaluate((sel) => {
    const walk = (doc) => {
      try {
        const el = doc.querySelector(sel);
        if (el) return el;
      } catch (e) {}
      for (const f of doc.querySelectorAll("iframe")) {
        try {
          const r = walk(f.contentDocument);
          if (r) return r;
        } catch (e) {}
      }
      return null;
    };
    const el = walk(document);
    return el ? Array.from(el.options).map((o) => o.text.trim()) : [];
  }, selector);
}

/** 汇总顶层与所有 iframe 的可见文本（截断，防爆量） */
export async function readText(page, limit = 1500) {
  return page.evaluate((cap) => {
    const acc = [];
    const walk = (doc) => {
      try {
        if (doc.body) acc.push(doc.body.innerText.slice(0, cap));
      } catch (e) {}
      for (const f of doc.querySelectorAll("iframe")) {
        try {
          walk(f.contentDocument);
        } catch (e) {}
      }
    };
    walk(document);
    return acc.join("\n");
  }, limit);
}

/**
 * 点「保存」（只存草稿，不提交），轮询到 requestid。
 *
 * 为什么不用 page.url() 轮询：OA 保存后会整页跳转，ego 在跳转瞬间对页面对象
 * 的任何调用都会因 stale execution context 把整个进程崩掉（实测）。
 * 这里改为 Node 侧延时 + task.tabs()，从标签页层面读 URL，绕开页面上下文。
 *
 * @param {object} task openSpace 返回的 task
 * @returns {{saved:boolean, requestid:string, url:string, signal:string}}
 */
export async function saveAndWait(page, task, opts = {}) {
  const timeoutMs = opts.timeoutMs ?? 60000;
  const stepMs = opts.stepMs ?? 2000;

  try {
    await page.click('input.e8_btn_top[value=保存]', { label: "保存草稿" });
  } catch (e) {
    return { saved: false, requestid: "", url: "", signal: "click-failed: " + String(e).slice(0, 160) };
  }

  const rounds = Math.ceil(timeoutMs / stepMs);
  let lastUrl = "";
  for (let i = 0; i < rounds; i++) {
    await new Promise((r) => setTimeout(r, stepMs));
    let tabs = [];
    try {
      tabs = await task.tabs();
    } catch (e) {
      continue;
    }
    for (const t of tabs) {
      const u = t.url || "";
      if (u) lastUrl = u;
      const m = u.match(/requestid=(\d+)/i);
      if (m) return { saved: true, requestid: m[1], url: u, signal: "tabs" };
    }
  }
  return { saved: false, requestid: "", url: lastUrl, signal: "timeout" };
}

/**
 * 上传附件：给可见的 file input 打临时标记，再用 setInputFiles 写入。
 *
 * 为什么不用「点按钮 + waitForFileChooser」：OA 的「选取多个文件」是 SWFUpload 风格，
 * 走选择器会让 ego 报 Cannot find context with specified id 并崩掉整个进程。
 * file input 的 id 每次加载动态生成，所以用属性标记定位。
 *
 * 上传后必须用 Node 侧延时：上传器会重载子 frame，此时任何页面调用都会撞 stale context。
 */
export async function uploadFiles(page, filePaths, opts = {}) {
  const marked = await page.evaluate(() => {
    const docs = [];
    const collect = (doc) => {
      docs.push(doc);
      for (const f of doc.querySelectorAll("iframe")) {
        try {
          collect(f.contentDocument);
        } catch (e) {}
      }
    };
    collect(document);

    const all = [];
    for (const doc of docs) {
      for (const el of doc.querySelectorAll('input[type="file"]')) all.push(el);
    }
    if (all.length === 0) return null;

    const visible = all.filter((el) => el.getClientRects().length > 0);
    const target = visible.find((el) => el.multiple) || visible[0] || all[0];
    target.setAttribute("data-ego-upload", "1");
    return { total: all.length, visible: visible.length, multiple: !!target.multiple };
  });

  if (!marked) throw new Error("表单里没有 input[type=file]");
  await page.setInputFiles('[data-ego-upload="1"]', filePaths);
  await new Promise((r) => setTimeout(r, opts.settleMs ?? 6000));
  return filePaths.length;
}

/**
 * 给递归 iframe 里第一个「可见」的匹配元素打临时标记。
 *
 * 为什么要标记：ego 不支持 `:visible` 伪类，而 OA 表单里同名控件有多份隐藏副本
 * （主表单 + 各 iframe 的模板副本），直接 page.fill 会打到隐藏的那份上。
 * 打标记前会先清掉全文档的旧标记，避免选到上一轮的元素。
 *
 * @returns {boolean} 是否命中可见元素
 */
export async function markVisible(page, selector, attr = "data-ego-hit", opts = {}) {
  const tries = opts.tries ?? 4;
  let lastErr = "";
  for (let i = 0; i < tries; i++) {
    try {
      const ok = await page.evaluate(([sel, a]) => {
        const docs = [];
        const walk = (doc) => {
          docs.push(doc);
          for (const f of doc.querySelectorAll("iframe")) {
            try { walk(f.contentDocument); } catch (e) {}
          }
        };
        walk(document);

        for (const d of docs) {
          try {
            for (const el of d.querySelectorAll("[" + a + "]")) el.removeAttribute(a);
          } catch (e) {}
        }

        for (const d of docs) {
          let els = [];
          try { els = Array.from(d.querySelectorAll(sel)); } catch (e) {}
          for (const el of els) {
            if (el.getClientRects().length > 0) {
              el.setAttribute(a, "1");
              return true;
            }
          }
        }
        return false;
      }, [selector, attr]);
      return ok;
    } catch (e) {
      // OA 的字段联动会重建 iframe，重建瞬间 evaluate 会撞
      // "Cannot find context with specified id"，等一拍重试即可。
      lastErr = String(e);
      await page.waitForTimeout(opts.retryMs ?? 900);
    }
  }
  throw new Error("定位可见元素失败(" + selector + ")：" + lastErr.slice(0, 120));
}

/** 按可见文本选下拉（自动挑可见的那一份） */
export async function selectByLabel(page, name, label, opts = {}) {
  const ok = await markVisible(page, `select[name="${name}"]`, "data-ego-hit", opts);
  if (!ok) throw new Error("找不到可见下拉 " + name);
  await page.selectOption('[data-ego-hit="1"]', { label }, { timeout: opts.timeout ?? 10000 });
  if (opts.settleMs) await page.waitForTimeout(opts.settleMs);
}

/**
 * 按 name 填值。优先真实输入（OA 才认），失败退回 JS 设值 + 派发 input/change。
 * requestname 这类字段在 iframe 里有多份同名副本，直接 page.fill 会因不唯一而超时。
 */
export async function fillByName(page, name, value, opts = {}) {
  const v = String(value);
  try {
    const ok = await markVisible(page, `input[name="${name}"],textarea[name="${name}"]`);
    if (ok) {
      await page.fill('[data-ego-hit="1"]', v, { timeout: opts.timeout ?? 8000 });
      return;
    }
  } catch (e) {
    // 落到 JS 兜底
  }
  const done = await page.evaluate(([nm, val]) => {
    const docs = [];
    const walk = (doc) => {
      docs.push(doc);
      for (const f of doc.querySelectorAll("iframe")) {
        try { walk(f.contentDocument); } catch (e) {}
      }
    };
    walk(document);
    let el = null;
    for (const d of docs) {
      const els = d.querySelectorAll(`input[name="${nm}"],textarea[name="${nm}"]`);
      for (const e of els) {
        if (e.getClientRects().length > 0) { el = e; break; }
        if (!el) el = e;
      }
      if (el && el.getClientRects().length > 0) break;
    }
    if (!el) return false;
    el.value = val;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }, [name, v]);
  if (!done) throw new Error("找不到输入框 " + name);
}

/** 读回按 name 的控件当前值（递归 iframe，取可见或在先者） */
export async function readByName(page, name) {
  return page.evaluate((nm) => {
    const docs = [];
    const walk = (doc) => {
      docs.push(doc);
      for (const f of doc.querySelectorAll("iframe")) {
        try { walk(f.contentDocument); } catch (e) {}
      }
    };
    walk(document);
    let fallback = null;
    for (const d of docs) {
      for (const el of d.querySelectorAll(`select[name="${nm}"],input[name="${nm}"],textarea[name="${nm}"]`)) {
        if (el.getClientRects().length > 0) {
          if (el.tagName === "SELECT") {
            return el.selectedIndex >= 0 ? el.options[el.selectedIndex].text.trim() : "";
          }
          return el.value ?? "";
        }
        if (!fallback) fallback = el;
      }
    }
    if (!fallback) return null;
    if (fallback.tagName === "SELECT") {
      return fallback.selectedIndex >= 0 ? fallback.options[fallback.selectedIndex].text.trim() : "";
    }
    return fallback.value ?? "";
  }, name);
}

/**
 * 通过 OA 的「放大镜」弹窗选人/选供应商——**唯一能正确回填记录 ID 的路径**。
 *
 * 为什么不用行内联想：联想（pickSuggest）能把名称写进 `fid__` 输入框，但不会回写
 * `fid` 这个隐藏 ID 字段，保存后 OA 认为该字段未关联（乙方/收款单位空白）。
 * 弹窗选中走的是 OA 自己的 onShowBrowserOk，ID + 名称一起回填。
 *
 * 流程：点 `{fid}_browserbtn` → 等弹窗（有 btncancel）→ 填第一个 `con*_value` 条件框
 * → 点 btnsearch → 轮询含关键词的链接并点击 → 读回 pair。
 *
 * @returns {{ok:boolean, id:string, name:string, clicked?:string, err?:string}}
 */
export async function pickByBrowser(page, fieldId, keyword, opts = {}) {
  const btnId = fieldId + "_browserbtn";
  const clicked = await page.evaluate((bid) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      const b = d.getElementById(bid);
      if (b) { b.click(); return true; }
    }
    return false;
  }, btnId).catch(() => false);
  if (!clicked) return { ok: false, id: "", name: "", err: "找不到放大镜按钮 " + btnId };

  // 等弹窗内容帧出现（有取消按钮即为已渲染）
  let ready = false;
  for (let i = 0; i < 20 && !ready; i++) {
    await page.waitForTimeout(600);
    ready = await page.evaluate(() => {
      const docs = [];
      const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
      walk(document);
      for (const d of docs) {
        const b = d.getElementById("btncancel");
        if (b && b.getClientRects().length > 0) return true;
      }
      return false;
    }).catch(() => false);
  }
  if (!ready) return { ok: false, id: "", name: "", err: "弹窗未打开" };

  // 查询条件：弹窗里第一个可见的 conNNNNN_value 文本框
  const condName = await page.evaluate(() => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      if (!d.getElementById("btncancel")) continue;
      for (const el of d.querySelectorAll('input[name^="con"][name$="_value"]')) {
        if (el.getClientRects().length > 0 && el.type === "text") return el.name;
      }
    }
    return "";
  }).catch(() => "");

  if (condName && keyword) {
    // 运算符默认是「等于」，供应商全称常对不上（少字/多字就 0 结果）→ 先改成「包含」
    await page.evaluate((cn) => {
      const docs = [];
      const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
      walk(document);
      for (const d of docs) {
        const inp = d.querySelector('input[name="' + cn + '"]');
        if (!inp) continue;
        const row = inp.closest("tr");
        const sel = row && row.querySelector("select");
        if (!sel) return false;
        const hit = Array.from(sel.options).find((o) => (o.textContent || "").includes("包含"));
        if (!hit) return false;
        sel.value = hit.value;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        return true;
      }
      return false;
    }, condName).catch(() => false);

    await fillRaw(page, `input[name="${condName}"]`, keyword).catch(() => false);
    await page.waitForTimeout(400);
  }

  await page.evaluate(() => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      const b = d.getElementById("btnsearch");
      if (b && b.getClientRects().length > 0) { b.click(); return true; }
    }
    return false;
  }).catch(() => false);

  // 轮询结果并点选：优先完全含全称的链接，其次含前缀的
  const pre = keyword.length > 4 ? keyword.slice(0, 4) : keyword;
  let picked = "";
  for (let i = 0; i < 16 && !picked; i++) {
    await page.waitForTimeout(600);
    picked = await page.evaluate(([kw, p]) => {
      const docs = [];
      const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
      walk(document);
      let short = null, contains = null;
      for (const d of docs) {
        for (const a of d.querySelectorAll("a")) {
          if (a.getClientRects().length === 0) continue;
          const t = (a.textContent || "").trim();
          if (!t || !t.includes(p)) continue;
          // 2026-12-04 实测踩到：分公司名以母公司全称为前缀（上海凯泉泵业（集团）有限公司
          // 武汉分公司 contains 上海凯泉泵业（集团）有限公司），原来 includes(kw) 就点，
          // 结果会签乙方选成武汉分公司。改为「全称完全相等」优先，含全称的降为候选。
          if (t === kw) { a.click(); return t; }
          if (!contains && t.includes(kw)) contains = a;
          if (!short) short = a;
        }
      }
      const hit = contains || short;
      if (hit) { hit.click(); return (hit.textContent || "").trim(); }
      return "";
    }, [keyword, pre]).catch(() => "");
  }

  await page.waitForTimeout(2500);
  const pair = await readPair(page, fieldId).catch(() => ({ id: "", name: "" }));

  // 没选中就把弹窗关掉，避免挡住后续字段
  if (!pair.id && !pair.name) {
    await page.evaluate(() => {
      const docs = [];
      const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
      walk(document);
      for (const d of docs) {
        const b = d.getElementById("btncancel");
        if (b) { b.click(); return true; }
      }
      return false;
    }).catch(() => false);
    await page.waitForTimeout(800);
  }

  // 只回填了名称、ID 还空着，等于没关联（保存后 OA 视为未选）——必须判失败，不能算 ok
  if (!pair.id) {
    return { ok: false, id: "", name: pair.name, clicked: picked,
             err: pair.name ? "只回填名称、ID 为空（该名称在弹窗里检索不到，需人工点选）"
                            : "弹窗里没有匹配结果" };
  }
  return { ok: true, id: pair.id, name: pair.name, clicked: picked };
}

/**
 * 明细表文本框专用：JS 聚焦 + 键盘真敲。
 *
 * 为什么不能用 fill / JS 赋值：OA 明细表（detailN）的文本框只在**真按键事件**下
 * 把值同步进内部模型。JS 赋值后 DOM 有值，保存时被清空（实测付款申请 detail0 的费用说明/
 * 发票张数/费用金额、detail4 的发票号码/内容/金额，保存后全空；隐藏字段反而存住了）。
 * 而 ego 的 page.fill 到不了 iframe 里的这些控件（报 element is not visible）。
 *
 * 用法：await oa.typeInto(page, 'input[name="field43293_0"]', "2642...")
 */
export async function typeInto(page, selector, value, opts = {}) {
  const v = String(value);
  const focused = await page.evaluate((sel) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      let els = [];
      try { els = Array.from(d.querySelectorAll(sel)); } catch (e) {}
      const el = els.find((x) => x.getClientRects().length > 0) || els[0];
      if (!el) continue;
      try { el.focus(); el.select && el.select(); } catch (e) {}
      const ae = el.ownerDocument.activeElement;
      return ae === el;
    }
    return false;
  }, selector).catch(() => false);
  if (!focused) return { ok: false, mode: "no-focus" };

  // 先清空：有选中就直接敲会替换；没选中先按退格把旧值删掉
  await page.keyboard.type(v, { delay: opts.delay ?? 12 });
  await page.waitForTimeout(120);

  // 敲完必须失焦：OA 的 onchange（checkinput2 之类）只在 blur/change 时把值写进模型
  await page.evaluate((sel) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      const el = d.querySelector(sel);
      if (!el) continue;
      try { el.dispatchEvent(new Event("change", { bubbles: true })); } catch (e) {}
      try { el.blur(); } catch (e) {}
      const w = el.ownerDocument && el.ownerDocument.defaultView;
      if (w && w.jQuery) { try { w.jQuery(el).trigger("change").trigger("blur"); } catch (e) {} }
      return true;
    }
    return false;
  }, selector).catch(() => false);
  await page.waitForTimeout(200);

  const back = await page.evaluate((sel) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      const el = d.querySelector(sel);
      if (el) return el.value;
    }
    return null;
  }, selector).catch(() => null);

  return { ok: back === v, mode: "type", got: back };
}

/**
 * 按任意选择器填值（用于明细行 `field43271_0` 这类带行号的控件）。
 * 先试真实输入，失败退回 JS 设值 + 派发事件。
 * ⚠ 返回 true 只代表 DOM 里写进去了，**不代表 OA 收下**（保存后可能被清空）。
 * 需要确认落库的字段用 fillStrict。
 */
export async function fillRaw(page, selector, value, opts = {}) {
  const v = String(value);
  try {
    const ok = await markVisible(page, selector);
    if (ok) {
      await page.fill('[data-ego-hit="1"]', v, { timeout: opts.timeout ?? 8000 });
      return true;
    }
  } catch (e) {}
  return page.evaluate(([sel, val]) => {
    const docs = [];
    const walk = (doc) => {
      docs.push(doc);
      for (const f of doc.querySelectorAll("iframe")) {
        try { walk(f.contentDocument); } catch (e) {}
      }
    };
    walk(document);
    for (const d of docs) {
      let els = [];
      try { els = Array.from(d.querySelectorAll(sel)); } catch (e) {}
      const el = els.find((x) => x.getClientRects().length > 0) || els[0];
      if (!el) continue;
      el.value = val;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    }
    return false;
  }, [selector, v]).catch(() => false);
}

/**
 * 必须落库的字段用这个：真输入优先，JS 退路里补 keydown/keyup/blur 和 jQuery 触发器。
 *
 * 为什么需要它：明细行的文本框用 JS 直接赋值时，DOM 有值、OA 内部模型没更新，
 * 保存后整列被清空（2026-11-08 付款申请电子发票实测：号码/内容/金额三条保存后全空，
 * 而同样是 JS 赋值的隐藏字段「开票日期」却存住了）。
 *
 * 返回 { ok, mode }，mode = "fill"（真输入）/ "js"（退路）。
 */
export async function fillStrict(page, selector, value) {
  const v = String(value);
  try {
    const hit = await markVisible(page, selector);
    if (hit) {
      await page.fill('[data-ego-hit="1"]', v, { timeout: 8000 });
      return { ok: true, mode: "fill" };
    }
  } catch (e) {}

  const got = await page.evaluate(([sel, val]) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    let el = null;
    for (const d of docs) {
      let els = [];
      try { els = Array.from(d.querySelectorAll(sel)); } catch (e) {}
      el = els.find((x) => x.getClientRects().length > 0) || els[0];
      if (el) break;
    }
    if (!el) return null;
    try { el.focus(); } catch (e) {}
    el.value = val;
    for (const t of ["keydown", "keypress", "input", "keyup", "change", "blur"]) {
      try { el.dispatchEvent(new Event(t, { bubbles: true })); } catch (e) {}
    }
    const w = el.ownerDocument && el.ownerDocument.defaultView;
    if (w && w.jQuery) {
      try { w.jQuery(el).trigger("change").trigger("blur"); } catch (e) {}
    }
    return el.value;
  }, [selector, v]).catch(() => null);

  return { ok: got === v, mode: "js" };
}

/** 按任意选择器读值（递归 iframe） */
export async function readRaw(page, selector) {
  return page.evaluate((sel) => {
    const docs = [];
    const walk = (doc) => {
      docs.push(doc);
      for (const f of doc.querySelectorAll("iframe")) {
        try { walk(f.contentDocument); } catch (e) {}
      }
    };
    walk(document);
    for (const d of docs) {
      let els = [];
      try { els = Array.from(d.querySelectorAll(sel)); } catch (e) {}
      const el = els.find((x) => x.getClientRects().length > 0) || els[0];
      if (!el) continue;
      if (el.tagName === "SELECT") {
        return el.selectedIndex >= 0 ? el.options[el.selectedIndex].text.trim() : "";
      }
      return el.value ?? "";
    }
    return null;
  }, selector).catch(() => null);
}

/**
 * 读浏览器类字段的 (id, 显示名)。
 *
 * OA 的放大镜字段是「两个 input + 一个 span」：`fid` 存记录 ID（hidden），
 * `fid__` 存显示名称，`{fid}span` 是给人看的那段文字。
 * 三个都可能被回填，所以都读，谁有值用谁。
 */
export async function readPair(page, fieldId) {
  return page.evaluate((fid) => {
    const docs = [];
    const walk = (doc) => {
      docs.push(doc);
      for (const f of doc.querySelectorAll("iframe")) {
        try { walk(f.contentDocument); } catch (e) {}
      }
    };
    walk(document);
    let id = "";
    let name = "";
    for (const d of docs) {
      if (!id) {
        const h = d.querySelector(`input[name="${fid}"]`);
        if (h) id = h.value || "";
      }
      // 显示名优先取 span：OA 在 `fid__` 输入框里会把「清除」图标也写成一个 x，
      // 直接从输入框读会得到「公司名x」（实测付款单位字段）。
      if (!name) {
        const sp = d.getElementById(fid + "span");
        const t = sp ? (sp.textContent || "").trim() : "";
        if (t) name = t;
      }
      if (!name) {
        const h = d.querySelector(`input[name="${fid}__"]`);
        if (h) name = h.value || "";
      }
    }
    name = name.replace(/\s*[x×]\s*$/i, "").trim();
    return { id, name };
  }, fieldId);
}

/**
 *
 * 做法照原 Playwright 实现：点联想框 → 打字 → 退格一位触发 keyup 查询 →
 * 等 ac_results 下拉出现 → 点含名称前缀的项 → 回读校验。
 * ego 没有 locator，所以候选行用 evaluate 打标记后再 click。
 *
 * @returns {{ok:boolean, val:string, picked:boolean, cand:number}}
 */
export async function pickSuggest(page, fieldId, keyword, opts = {}) {
  const prefix = keyword.length > 4 ? keyword.slice(0, 4) : keyword;
  const waitMs = opts.waitMs ?? 6000;

  // 联想框：优先 #innerContent{fid}div，退到字段 td
  let boxed = false;
  let boxErr = "";
  for (let t = 0; t < 4 && !boxed; t++) {
    try {
      boxed = await page.evaluate((fid) => {
        const docs = [];
        const walk = (doc) => {
          docs.push(doc);
          for (const fr of doc.querySelectorAll("iframe")) {
            try { walk(fr.contentDocument); } catch (e) {}
          }
        };
        walk(document);
        for (const d of docs) {
          let el = d.querySelector("#innerContent" + fid + "div");
          if (!el) {
            const h = d.querySelector('input[name="' + fid + '"]');
            el = h ? (h.closest("td") || h) : null;
          }
          if (el && el.getClientRects().length > 0) {
            el.setAttribute("data-ego-link", "1");
            return true;
          }
        }
        return false;
      }, fieldId);
    } catch (e) {
      boxErr = String(e);
      await page.waitForTimeout(900);
    }
  }

  if (!boxed) return { ok: false, val: "", picked: false, cand: 0, err: "找不到联想框 " + boxErr.slice(0, 80) };

  // 焦点必须落在 `{fid}__` 这个 input 上。
  // OA 把它做成 0 尺寸（e8_browserInput，宽度靠 span 撑），page.focus 会因
  // 「none can be focused」超时，点外层 div 又会把焦点丢给相邻字段（实测落到
  // 下一个浏览器字段的 __ 框），所以只能用 JS 直接 focus。
  const focused = await page.evaluate((fid) => {
    const docs = [];
    const walk = (doc) => {
      docs.push(doc);
      for (const fr of doc.querySelectorAll("iframe")) {
        try { walk(fr.contentDocument); } catch (e) {}
      }
    };
    walk(document);
    for (const d of docs) {
      let inp = d.getElementById(fid + "__");
      if (!inp) inp = d.querySelector('input[name="' + fid + '__"]');
      if (inp && !inp.disabled) {
        inp.focus();
        inp.click && inp.click();
        return d.activeElement === inp ? "ok" : "not-active";
      }
    }
    return "no-input";
  }, fieldId).catch((e) => "ERR " + String(e).slice(0, 80));

  if (focused !== "ok") {
    // 退路：点联想框容器
    try { await page.click('[data-ego-link="1"]', { force: true, timeout: 6000 }); } catch (e) {}
  }
  await page.waitForTimeout(300);

  // 两种打法：焦点进得去就用真键盘；进不去就直接派发键盘事件。
  // OA 在这个 input 上绑了 onkeydown="__browserNamespace__.delByBS(event,'{fid}__',2,false,{})"，
  // 删一位即触发联想查询，所以只要事件能派到该元素就行，不必真有焦点。
  let typedBy = "none";
  if (focused === "ok") {
    try {
      await page.keyboard.type(keyword, { delay: opts.delay ?? 70 });
      await page.waitForTimeout(250);
      await page.keyboard.press("Backspace");
      typedBy = "keyboard";
    } catch (e) {
      typedBy = "keyboard-fail";
    }
  }
  if (typedBy !== "keyboard") {
    const ok = await page.evaluate(([fid, kw]) => {
      const docs = [];
      const walk = (doc) => {
        docs.push(doc);
        for (const f of doc.querySelectorAll("iframe")) {
          try { walk(f.contentDocument); } catch (e) {}
        }
      };
      walk(document);
      for (const d of docs) {
        let inp = d.getElementById(fid + "__");
        if (!inp) inp = d.querySelector('input[name="' + fid + '__"]');
        if (!inp) continue;
        inp.value = kw;
        inp.dispatchEvent(new Event("input", { bubbles: true }));
        const mk = (t) => new KeyboardEvent(t, { key: "Backspace", keyCode: 8, which: 8, bubbles: true });
        inp.dispatchEvent(mk("keydown"));
        inp.dispatchEvent(mk("keyup"));
        return true;
      }
      return false;
    }, [fieldId, keyword]).catch(() => false);
    typedBy = ok ? "js-events" : "none";
  }
  await page.waitForTimeout(1200);

  // 轮询候选，出现即点（.ac_over 是高亮项，优先点它）
  let cand = 0;
  let picked = false;
  const deadline = Date.now() + waitMs;
  while (Date.now() < deadline && !picked) {
    await page.waitForTimeout(600);
    try {
    cand = await page.evaluate(([pre, fid]) => {
      const docs = [];
      const walk = (doc) => {
        docs.push(doc);
        for (const fr of doc.querySelectorAll("iframe")) {
          try { walk(fr.contentDocument); } catch (e) {}
        }
      };
      walk(document);
      let n = 0;
      let target = null;
      let over = null;
      for (const d of docs) {
        // 只认联想下拉容器，避免点到正文里的同名文字
        const boxes = d.querySelectorAll(".ac_results");
        for (const b of boxes) {
          for (const li of b.querySelectorAll("li")) {
            if (li.getClientRects().length === 0) continue;
            const t = (li.textContent || "").trim();
            if (!t || !t.includes(pre)) continue;
            n++;
            if (!target) target = li;
            if (li.classList.contains("ac_over")) over = li;
          }
        }
      }
      const pick = over || target;
      if (pick) pick.setAttribute("data-ego-pick", "1");
      return n;
    }, [prefix, fieldId]);
    } catch (e) { cand = 0; }

    if (cand > 0) {
      // 先试回车：ac_results 里高亮项（ac_over）回车即选中，比点 li 更贴 OA 的绑定方式
      try { await page.keyboard.press("Enter"); } catch (e) {}
      await page.waitForTimeout(800);
      const got1 = await readPair(page, fieldId).catch(() => ({ id: "", name: "" }));
      if (got1.id || got1.name) { picked = true; break; }
      try {
        await page.click('[data-ego-pick="1"]', { force: true, timeout: 3000 });
        picked = true;
      } catch (e) {
        // 点不中就此作罢，交给外层判定
      }
    }
  }

  await page.waitForTimeout(1200);
  const pair = await readPair(page, fieldId).catch(() => ({ id: "", name: "" }));
  const val = pair.name || pair.id || "";
  let typed = "";
  try {
    typed = await page.evaluate((fid) => {
      const docs = [];
      const walk = (doc) => {
        docs.push(doc);
        for (const fr of doc.querySelectorAll("iframe")) {
          try { walk(fr.contentDocument); } catch (e) {}
        }
      };
      walk(document);
      for (const d of docs) {
        const el = d.querySelector("#innerContent" + fid + "div");
        if (el && el.getClientRects().length > 0) return (el.textContent || "").trim().slice(0, 30);
      }
      return "";
    }, fieldId);
  } catch (e) {}
  return { ok: !!val, val: val || "", picked, cand, typed, id: pair.id, focused };
}

/** 判断当前页是否还停在登录页（用于诊断） */
export async function isLoginPage(page) {
  return page.evaluate(() => !!document.querySelector('input[name="loginid"]'));
}

/**
 * 按字段计划批量填值（递归进 iframe，可见元素优先）。
 * items: [{ kind: "text"|"area"|"select"|"check", name, value, desc }]
 * 返回 [{ name, desc, applied }]
 *
 * 说明：ego 的 page.fill 不接受 :visible 伪类，而这个表单存在隐藏的重复控件，
 * 所以这里在页面内自己挑「可见的那个」，再补发 input/change 事件。
 */
export async function applyFields(page, items) {
  return page.evaluate((plan) => {
    const docs = [];
    const collect = (doc) => {
      docs.push(doc);
      for (const f of doc.querySelectorAll("iframe")) {
        try {
          collect(f.contentDocument);
        } catch (e) {}
      }
    };
    collect(document);

    const pick = (name) => {
      let fallback = null;
      for (const doc of docs) {
        const els = Array.from(
          doc.querySelectorAll(
            `select[name="${name}"],input[name="${name}"],textarea[name="${name}"]`
          )
        );
        for (const el of els) {
          if (el.getClientRects().length > 0) return el;
          if (!fallback) fallback = el;
        }
      }
      return fallback;
    };

    return plan.map((it) => {
      const el = pick(it.name);
      if (!el) return { name: it.name, desc: it.desc, applied: false, why: "not-found" };
      try {
        if (it.kind === "select") {
          const want = String(it.value || "").trim();
          const opts = Array.from(el.options);
          let idx = opts.findIndex((o) => o.text.trim() === want);
          if (idx < 0) idx = opts.findIndex((o) => o.text.trim().includes(want));
          if (idx >= 0) el.selectedIndex = idx;
          el.dispatchEvent(new Event("change", { bubbles: true }));
        } else if (it.kind === "check") {
          el.checked = true;
          el.dispatchEvent(new Event("change", { bubbles: true }));
        } else {
          el.value = String(it.value ?? "");
          el.dispatchEvent(new Event("input", { bubbles: true }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
        }
        return { name: it.name, desc: it.desc, applied: true };
      } catch (e) {
        return { name: it.name, desc: it.desc, applied: false, why: String(e).slice(0, 80) };
      }
    });
  }, items);
}

/** 读回校验，返回 [{ name, desc, got, ok }]；check 看 checked，select 比选中项文本 */
export async function verifyFields(page, items) {
  return page.evaluate((plan) => {
    const docs = [];
    const collect = (doc) => {
      docs.push(doc);
      for (const f of doc.querySelectorAll("iframe")) {
        try {
          collect(f.contentDocument);
        } catch (e) {}
      }
    };
    collect(document);

    const pick = (name) => {
      let fallback = null;
      for (const doc of docs) {
        const els = Array.from(
          doc.querySelectorAll(
            `select[name="${name}"],input[name="${name}"],textarea[name="${name}"]`
          )
        );
        for (const el of els) {
          if (el.getClientRects().length > 0) return el;
          if (!fallback) fallback = el;
        }
      }
      return fallback;
    };

    return plan.map((it) => {
      const el = pick(it.name);
      if (!el) return { name: it.name, desc: it.desc, got: null, ok: false };
      if (it.kind === "check") {
        return { name: it.name, desc: it.desc, got: el.checked ? "1" : "0", ok: !!el.checked };
      }
      if (it.kind === "select") {
        const t = el.selectedIndex >= 0 ? el.options[el.selectedIndex].text.trim() : "";
        return {
          name: it.name,
          desc: it.desc,
          got: t,
          ok: t === String(it.value || "").trim(),
        };
      }
      const v = String(el.value ?? "");
      return { name: it.name, desc: it.desc, got: v, ok: v.trim() === String(it.value ?? "").trim() };
    });
  }, items);
}

/**
 * 保存后回读：打开只读页，按字段名取 input/textarea 的 value。
 *
 * 为什么单列一个函数：核对落库**只能读 value**——只读页的 innerText 不含输入框内容，
 * 用 innerText 判断会得到“全空”的假象（2026-11-08 付款申请踩过）。
 *
 * @param {object} page
 * @param {string[]} names 例如 ["field43293_0", "requestname"]
 * @returns {Promise<object>} { 名称: 值 }
 */
export async function readSaved(page, names) {
  return page.evaluate((list) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    const out = {};
    for (const d of docs) {
      for (const e of d.querySelectorAll("input,textarea")) {
        const n = e.name || e.id || "";
        if (list.includes(n)) out[n] = e.value ?? "";
      }
    }
    return out;
  }, names);
}

/** 打开某张请求的只读页（唯一可用的查看入口，其它 JSP 多返回 404） */
export function viewRequestUrl(requestid) {
  return "http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid=" + requestid;
}
