/* 告别鱼言鱼语 · 面板逻辑（纯原生 JS，无构建步骤） */
(function () {
  "use strict";

  const Bridge = window.AstrBotPluginView || window.AstrBotPluginPage || null;

  // 三个库的语义不同，形态选项的说明也必须不同：
  // 禁止词/鱼言鱼语＝"出现即命中"；正向词＝"没出现才命中"（要求必须包含）
  const KIND_LABEL = {
    forbidden: { single: "单独词", parallel: "并列词", template: "模板句", any: "任一词" },
    positive: { single: "单独词", parallel: "并列词", template: "模板句", any: "任一词" },
    fish: { single: "单独词", parallel: "并列词", template: "模板句", any: "任一词" },
  };

  const KIND_OPTIONS = {
    forbidden: [
      ["single", "单独词（出现即命中）"],
      ["any", "任一词（出现其中任意一个就命中）"],
      ["parallel", "并列词（几个词同时出现才命中）"],
      ["template", "模板句（几个词按顺序出现才命中）"],
      ["regex", "正则（自己写匹配规则，一条覆盖多种写法）"],
    ],
    fish: [
      ["single", "单独词（出现即命中）"],
      ["any", "任一词（出现其中任意一个就命中）"],
      ["parallel", "并列词（几个词同时出现才命中）"],
      ["template", "模板句（几个词按顺序出现才命中）"],
      ["regex", "正则（自己写匹配规则，一条覆盖多种写法）"],
    ],
    positive: [
      ["single", "单独词（没出现才命中＝要求包含它）"],
      ["any", "任一词（出现任意一个就算达标）"],
      ["parallel", "并列词（一个都没出现才命中＝出现任意一个就算达标）"],
      ["template", "模板句（句式没凑齐才命中＝要求包含这个句式）"],
      ["regex", "正则（自己写匹配规则，一条覆盖多种写法）"],
    ],
  };

  const LIB_META = {
    forbidden: {
      title: "禁止词",
      desc: "说了就改：出现即算候选，交判定模型确认；并列词要全部出现才算。",
    },
    positive: {
      title: "正向词",
      desc: "该出现却没出现：没达到要求才算候选。单独词＝没出现才命中；并列词＝出现任意一个就算达标；模板句＝句式没凑齐才命中（慎用，重写要整句套模板）。",
    },
    fish: {
      title: "鱼言鱼语",
      desc: "默认自带 17 条内置词条（可关、可删）。每条词条自带替换示例，重写时参考，示例语气权重最高。示例总数少于 3 条时本库不参与检索；要重新生成示例，先「清除所有示例」或单条「清空示例」。",
    },
  };

  const state = {
    settings: {},
    lexicons: { forbidden: [], positive: [], fish: [] },
    libraries: [],
    providers: [],
    basis: { keys: [], titles: {}, defaults: {} },
    currentLib: "fish",
    editingId: null,
    conflicts: [],
    settingsDirty: false,
  };

  // ------------------------------------------------------------ 基础工具
  function $(id) { return document.getElementById(id); }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        const value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key === "html") node.innerHTML = value;
        else if (key.indexOf("on") === 0) node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value === true ? "" : value);
      });
    }
    (children || []).forEach(function (child) {
      if (child === null || child === undefined) return;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    });
    return node;
  }

  function toast(message, kind) {
    const wrap = $("toasts");
    const node = el("div", { class: "toast " + (kind || ""), text: message });
    wrap.appendChild(node);
    setTimeout(function () {
      node.style.opacity = "0";
      node.style.transition = "opacity .25s";
      setTimeout(function () { node.remove(); }, 260);
    }, kind === "err" ? 5200 : 3000);
  }

  function askConfirm(title, text) {
    return new Promise(function (resolve) {
      $("confirm-title").textContent = title || "确认";
      $("confirm-text").textContent = text || "";
      const mask = $("confirm-mask");
      mask.classList.add("show");
      function cleanup(result) {
        mask.classList.remove("show");
        $("confirm-ok").removeEventListener("click", onOk);
        $("confirm-cancel").removeEventListener("click", onCancel);
        resolve(result);
      }
      function onOk() { cleanup(true); }
      function onCancel() { cleanup(false); }
      $("confirm-ok").addEventListener("click", onOk);
      $("confirm-cancel").addEventListener("click", onCancel);
    });
  }

  // 两种情况都会走到这里：
  // ① 走插件页桥：父窗口已经把响应剥成 payload（{settings, lexicons, ...}），没有 ok 信封
  // ② 自己 directFetch：拿到的是后端原始 {ok, data} 信封
  // 所以这里不能假设"一定有信封"，要按形状判断。
  function normalize(raw) {
    let cur = raw;
    for (let i = 0; i < 3; i += 1) {
      if (!cur || typeof cur !== "object" || Array.isArray(cur)) break;
      if ("ok" in cur) return cur;                       // 后端原始信封
      if ("status" in cur && "data" in cur) {            // AstrBot 面板外层信封
        cur = cur.data;
        continue;
      }
      break;
    }
    if (cur && typeof cur === "object" && !Array.isArray(cur)) {
      // 桥已经剥过壳：整块就是业务 payload
      return { ok: true, data: cur };
    }
    return { ok: false, error: "面板接口返回异常：" + JSON.stringify(raw).slice(0, 120) };
  }

  // 三选一对话框（问"要不要保存"这类需要三个出口的场景）
  // 文本输入弹窗（新建词库/重命名用）
  function askInput(title, text, value, placeholder) {
    return new Promise(function (resolve) {
      const mask = el("div", { class: "mask show" });
      const dialog = el("div", { class: "dialog", style: "width:min(460px,100%)" });
      dialog.appendChild(el("h2", { text: title }));
      if (text) dialog.appendChild(el("div", { class: "hint", text: text }));
      const input = el("input", { type: "text", value: value || "", autocomplete: "off" });
      if (placeholder) input.placeholder = placeholder;
      dialog.appendChild(el("div", { class: "field" }, [input]));
      const foot = el("div", { class: "foot" });
      function close(result) { mask.remove(); resolve(result); }
      foot.appendChild(el("button", { class: "ghost", text: "取消", onclick: function () { close(null); } }));
      foot.appendChild(el("button", { class: "primary", text: "确定", onclick: function () { close(input.value.trim()); } }));
      dialog.appendChild(foot);
      mask.appendChild(dialog);
      mask.addEventListener("click", function (ev) { if (ev.target === mask) close(null); });
      document.body.appendChild(mask);
      setTimeout(function () { input.focus(); input.select(); }, 30);
      input.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") { ev.preventDefault(); close(input.value.trim()); }
      });
    });
  }

  function askChoice(title, text, options) {
    return new Promise(function (resolve) {
      const mask = el("div", { class: "mask show" });
      const dialog = el("div", { class: "dialog", style: "width:min(480px,100%)" });
      dialog.appendChild(el("h2", { text: title }));
      dialog.appendChild(
        el("div", { class: "hint", style: "font-size:13px;color:var(--text);line-height:1.8;margin-bottom:4px", text: text })
      );
      const foot = el("div", { class: "foot" });
      function close(value) {
        mask.remove();
        resolve(value);
      }
      options.forEach(function (opt) {
        foot.appendChild(
          el("button", {
            class: opt.primary ? "primary" : "ghost",
            text: opt.label,
            onclick: function () { close(opt.value); },
          })
        );
      });
      dialog.appendChild(foot);
      mask.appendChild(dialog);
      mask.addEventListener("click", function (ev) { if (ev.target === mask) close(null); });
      document.body.appendChild(mask);
    });
  }

  function unwrap(res) {
    return normalize(res);
  }

  // 面板有两种打开方式：
  // ① 从 AstrBot 插件页里以 iframe 打开 → 走插件页桥（父窗口转发请求）
  // ② 直接访问 /api/v1/plugins/extensions/<plugin>/panel → 自己 fetch 同源接口
  const IN_IFRAME = (function () {
    try {
      return window.parent && window.parent !== window;
    } catch (err) {
      return true;
    }
  })();

  function pluginNameFromLocation() {
    const path = window.location.pathname || "";
    const patterns = [
      /\/plugins\/extensions\/([^/]+)\//,
      /\/plugins\/([^/]+)\/views\//,
      /\/plugins\/([^/]+)\//,
    ];
    for (let i = 0; i < patterns.length; i += 1) {
      const m = path.match(patterns[i]);
      if (m) return decodeURIComponent(m[1]);
    }
    return "";
  }

  async function directFetch(method, endpoint, payload) {
    const name = pluginNameFromLocation();
    if (!name) throw new Error("无法从地址推断插件名，请从 AstrBot 插件页打开面板");
    let url = "/api/v1/plugins/extensions/" + encodeURIComponent(name) + "/" + endpoint;
    const options = { method: method, credentials: "same-origin", headers: {} };
    if (method === "GET") {
      const query = new URLSearchParams(payload || {}).toString();
      if (query) url += "?" + query;
    } else {
      options.headers["Content-Type"] = "application/json; charset=utf-8";
      options.body = JSON.stringify(payload || {});
    }
    const res = await fetch(url, options);
    if (!res.ok) throw new Error("接口返回 " + res.status);
    return await res.json();
  }

  function withTimeout(promise, ms) {
    return new Promise(function (resolve, reject) {
      const timer = setTimeout(function () {
        reject(new Error("请求超时（" + ms + "ms）"));
      }, ms);
      promise.then(function (value) {
        clearTimeout(timer);
        resolve(value);
      }, function (err) {
        clearTimeout(timer);
        reject(err);
      });
    });
  }

  async function call(method, endpoint, payload) {
    if (IN_IFRAME && Bridge) {
      let bridgeError = null;
      try {
        const raw = method === "GET"
          ? await withTimeout(Bridge.apiGet(endpoint, payload || {}), 15000)
          : await withTimeout(Bridge.apiPost(endpoint, payload || {}), 15000);
        const data = normalize(raw);
        if (data.ok) return data.data;
        bridgeError = new Error(data.error || "接口调用失败");
      } catch (err) {
        bridgeError = err;
      }
      // 桥不通就退回同源直连（iframe 与面板同源，有 cookie 会话就能用）
      try {
        const raw = await directFetch(method, endpoint, payload);
        const data = normalize(raw);
        if (data.ok) return data.data;
        throw new Error(data.error || "接口调用失败");
      } catch (err) {
        throw new Error(
          "插件页桥失败：" + (bridgeError && bridgeError.message ? bridgeError.message : bridgeError) +
          "；同源直连也失败：" + (err && err.message ? err.message : err)
        );
      }
    }
    const raw = await directFetch(method, endpoint, payload);
    const data = normalize(raw);
    if (!data.ok) throw new Error(data.error || "接口调用失败");
    return data.data;
  }

  // 长耗时调用（试跑/生成示例会调模型，十几秒很正常，不能用 15s 的桥超时）
  async function callLong(endpoint, payload, ms) {
    const budget = ms || 180000;
    try {
      const raw = await withTimeout(directFetch("POST", endpoint, payload), budget);
      const data = normalize(raw);
      if (!data.ok) throw new Error(data.error || "接口调用失败");
      return data.data;
    } catch (err) {
      if (IN_IFRAME && Bridge) {
        const raw = await withTimeout(Bridge.apiPost(endpoint, payload || {}), budget);
        const data = normalize(raw);
        if (data.ok) return data.data;
        throw new Error(data.error || "接口调用失败");
      }
      throw err;
    }
  }

  // ------------------------------------------------------------ 数据加载
  async function loadState() {
    const data = await call("GET", "state");
    applyState(data);
  }

  function applyState(data) {
    state.settings = data.settings || {};
    state.lexicons = data.lexicons || { forbidden: [], positive: [], fish: [] };
    state.libraries = data.libraries || [];
    state.providers = data.providers || [];
    state.basis = data.basis || { keys: [], titles: {}, defaults: {} };
    state.meta = data.meta || {};
    state.conflicts = data.conflicts || [];
    state.stats = data.stats || { totals: {}, recent: [] };
    state.positions = data.positions || [];
    state.detects = data.detects || [];
    // 分步渲染：某一步出错不该让整页空白（上一版就是这里连坐，界面全空）
    const steps = [
      ["顶部状态", renderChips],
      ["词库标签", renderLibBar],
      ["词库列表", renderLibrary],
      ["设置表单", fillSettings],
    ];
    const errors = [];
    steps.forEach(function (step) {
      try {
        step[1]();
      } catch (err) {
        errors.push(step[0] + "：" + (err && err.message ? err.message : err));
      }
    });
    if (errors.length) {
      showBanner("面板部分区域渲染失败（数据已拿到）：" + errors.join("；"));    } else if (state.conflicts && state.conflicts.length) {
      showBanner(
        "词库里有问题条目，这些词不会正常生效：" +
        state.conflicts.map(function (c) {
          if (c.kind === "duplicate") {
            return "「" + c.word + "」在" + (c.lib_title || c.lib) + "库里重复了 " + c.labels.length + " 次";
          }
          return "「" + c.word + "」同时出现在禁止词（" + c.forbidden_label + "）与正向词（" + c.positive_label + "）";
        }).join("；") +
        "。重复或冲突的条目两边都不判，请删掉多余的。"
      );
    } else if (state.meta && state.meta.fish_ready === false) {
      const count = state.meta.fish_example_count || 0;
      const need = state.meta.fish_min_examples || 3;
      showBanner(
        "鱼言鱼语库当前只有 " + count + " 条示例用语（至少 " + need + " 条才会参与检索），" +
        "所以现在只按禁止词／正向词检索，鱼言鱼语不生效。到「词库 → 鱼言鱼语」点「一键生成示例」补上即可。"
      );
    } else {
      hideBanner();
    }
  }

  function libOf(key) {
    const value = state.lexicons[key];
    if (value && Array.isArray(value.items)) return value;
    return { enabled: true, items: [] };
  }

  // 常驻错误条：toast 会自己消失，出错时得留个痕迹，不然面板一片空白看不出原因
  function showBanner(message) {
    let banner = $("error-banner");
    if (!banner) {
      banner = el("div", { id: "error-banner", class: "banner" }, [
        el("div", { class: "banner-text" }),
        el("button", {
          class: "banner-close",
          type: "button",
          title: "关闭提示",
          text: "×",
          onclick: function () {
            banner.style.display = "none";
          },
        }),
      ]);
      document.body.insertBefore(banner, document.body.firstChild);
    }
    const text = banner.querySelector(".banner-text");
    if (text) text.textContent = message;
    else banner.textContent = message;
    banner.style.display = "flex";
  }

  function hideBanner() {
    const banner = $("error-banner");
    if (banner) banner.style.display = "none";
  }

  function renderChips() {
    const chips = $("chips");
    chips.innerHTML = "";
    const enabled = !!state.settings.enabled;
    const observe = !!state.settings.observe_only;
    chips.appendChild(el("span", { class: "chip " + (enabled ? "on" : "") },
      ["插件 ", el("b", { text: enabled ? "已启用" : "已关闭" })]));
    chips.appendChild(el("span", { class: "chip " + (observe ? "warn" : "") },
      ["模式 ", el("b", { text: observe ? "观察（调试）" : "标准" })]));
    const total = ["forbidden", "positive", "fish"]
      .map(function (k) { return libOf(k).items.length; })
      .reduce(function (a, b) { return a + b; }, 0);
    chips.appendChild(el("span", { class: "chip" }, ["词条 ", el("b", { text: String(total) })]));
    const judge = state.settings.judge_provider_id || "跟随对话模型";
    const rewrite = state.settings.rewrite_provider_id || "跟随对话模型";
    chips.appendChild(el("span", { class: "chip" }, ["判定 ", el("b", { text: judge })]));
    chips.appendChild(el("span", { class: "chip" }, ["重写 ", el("b", { text: rewrite })]));
  }

  // 风格库＝鱼言鱼语 + 用户自建库（靠示例判断语气）
  function isStyleLib(key) {
    const info = state.lexicons[key] || {};
    return key !== "forbidden" && key !== "positive";
  }

  function currentLibTitle() {
    const found = (state.libraries || []).filter(function (x) { return x.key === state.currentLib; })[0];
    return found ? found.title : state.currentLib;
  }

  function renderLibBar() {
    const bar = $("libbar");
    bar.innerHTML = "";
    state.libraries.forEach(function (lib) {
      const info = libOf(lib.key);
      const active = lib.key === state.currentLib;
      const btn = el("button", {
        class: "libbtn " + (active ? "active" : ""),
        onclick: function () { state.currentLib = lib.key; renderLibBar(); renderLibrary(); },
      }, [
        lib.title,
        el("span", { class: "count", text: String(info.items.length) }),
        info.enabled ? null : el("span", { class: "count", text: "· 已关" }),
      ]);
      bar.appendChild(btn);
    });
    bar.appendChild(
      el("button", {
        class: "libbtn ghost",
        title: "新建一个和鱼言鱼语功能一样的词库",
        onclick: async function () {
          const name = await askInput("新建词库", "给它起个名字（例：客服腔、翻译腔、我的口癖）。功能与鱼言鱼语库完全一致：可填替换示例、可一键生成示例、有触发阈值。", "", "词库名称");
          if (!name) return;
          try {
            const data = await call("POST", "lexicon", { action: "create_library", name: name });
            state.lexicons = data.lexicons || state.lexicons;
            await refreshLexicons();
            await loadState();
            toast("已创建词库「" + name + "」", "ok");
          } catch (err) { toast(err.message, "err"); }
        },
      }, ["＋ 新建词库"])
    );
  }

  function thresholdText(item) {
    if (item.threshold_mode === "ratio" && item.ratio > 0) {
      const basis = (state.basis.titles || {})[item.ratio_basis] || item.ratio_basis;
      const pct = (item.ratio * 100).toFixed(item.ratio < 0.1 ? 1 : 0);
      return item.lib === "positive" || state.currentLib === "positive"
        ? basis + " ≥" + pct + "%（不足则命中）"
        : basis + " ≥" + pct + "%";
    }
    const n = item.threshold_count || 1;
    if (state.currentLib === "positive") {
      return n > 1 ? "少于 " + n + " 次即命中" : "没出现即命中";
    }
    return n > 1 ? "≥" + n + " 次" : "出现即命中";
  }

  function kindLabel(lib, kind) {
    return (KIND_LABEL[lib] || KIND_LABEL.forbidden)[kind] || kind;
  }

  function renderLibrary() {
    const key = state.currentLib;
    const isStyle = key !== "forbidden" && key !== "positive";
    const libMeta = (state.libraries || []).filter(function (x) { return x.key === key; })[0] || {};
    const meta = LIB_META[key] || { title: libMeta.title || key, desc: "" };
    const info = libOf(key);
    $("lib-title").textContent = meta.title;
    $("lib-desc").textContent = meta.desc;
    $("lib-enabled").checked = !!info.enabled;
    // 风格库（鱼言鱼语 + 自建库）：显示"触发阈值"（命中几条才判定）
    const triggerWrap = $("trigger-wrap");
    if (triggerWrap) {
      triggerWrap.style.display = isStyle ? "inline-flex" : "none";
      if (isStyle) $("lib-trigger").value = info.trigger_min_matches || 2;
    }
    // 自建词库：可重命名/删除
    if ($("btn-rename-lib")) {
      const custom = libMeta.builtin === false;
      $("btn-rename-lib").style.display = custom ? "" : "none";
      $("btn-delete-lib").style.display = custom ? "" : "none";
    }
    $("btn-gen-all").style.display = isStyle ? "" : "none";
    if ($("btn-restore-builtin")) {
      $("btn-restore-builtin").style.display = key === "fish" ? "" : "none";
    }

    const host = $("lex-table");
    host.innerHTML = "";
    const items = info.items || [];
    if (!items.length) {
      host.appendChild(el("div", { class: "empty" }, [
        "这个库还没有词条。点右上角「+ 新增词条」。",
      ]));
      return;
    }

    const table = el("table");
    const head = el("tr", null, [
      el("th", { text: "开关", style: "width:56px" }),
      el("th", { text: "词条" }),
      el("th", { text: "形态", style: "width:82px" }),
      el("th", { text: "阈值", style: "width:180px" }),
      isStyle ? el("th", { text: "替换示例" }) : null,
      el("th", { text: "操作", style: "width:200px" }),
    ]);
    table.appendChild(el("thead", null, [head]));

    const tbody = el("tbody");
    items.forEach(function (item) {
      const toggle = el("input", {
        type: "checkbox",
        onchange: function (ev) { toggleItem(item, ev.target.checked); },
      });
      toggle.checked = !!item.enabled;

      const wordsText = item.words.join(" ・ ");
      const showActual = item.label && item.label !== wordsText;
      const words = el("div", null, [
        el("span", { class: "words", text: item.label || wordsText }),
        item.builtin ? el("span", { class: "tag builtin", text: "内置", style: "margin-left:6px" }) : null,
        item.force ? el("span", { class: "tag builtin", text: "强制", style: "margin-left:6px" }) : null,
        showActual
          ? el("div", { class: "muted", text: "实际词条：" + wordsText, style: "font-size:12px" })
          : null,
        item.note ? el("div", { class: "muted", text: item.note, style: "font-size:12px" }) : null,
      ]);

      const examples = el("div", { class: "examples" },
        item.examples && item.examples.length
          ? [item.examples.join("；")]
          : [el("span", { class: "muted", text: "（还没有示例）" })]);

      const actions = el("td", { class: "actions" }, [
        el("button", { class: "small ghost row-edit", text: "编辑", onclick: function () { openDialog(item); } }),
        isStyle
          ? el("button", {
              class: "small ghost",
              text: "生成示例",
              title: "只给这一条生成示例（会单独调用一次模型，比较费 token）",
              onclick: function (ev) { generateExamples([item.id], false, ev.target); },
            })
          : null,
        isStyle && (item.examples || []).length
          ? el("button", {
              class: "small ghost row-clear",
              text: "清空示例",
              title: "只清空这一条的替换示例（清完可以单独重新生成）",
              onclick: async function () {
                try {
                  const data = await call("POST", "lexicon", {
                    action: "clear_examples", lib: key, id: item.id,
                  });
                  if (data.cleared) toast("已清空这条的示例", "ok");
                  await refreshLexicons();
                } catch (err) { toast(err.message, "err"); }
              },
            })
          : null,
        item.builtin
          ? null
          : el("button", {
              class: "small danger",
              text: "删除",
              onclick: function () { deleteItem(item); },
            }),
      ]);

      tbody.appendChild(el("tr", { class: item.enabled ? "" : "row-disabled" }, [
        el("td", null, [el("label", { class: "switch" }, [toggle])]),
        el("td", null, [words]),
        el("td", null, [el("span", { class: "tag", text: item.match_mode === "regex" ? "正则" : kindLabel(key, item.kind) })]),
        el("td", null, [el("span", { class: "muted", text: thresholdText(item) })]),
        isStyle ? el("td", null, [examples]) : null,
        actions,
      ]));
    });
    table.appendChild(tbody);
    host.appendChild(table);
  }

  // ------------------------------------------------------------ 词条操作
  async function toggleItem(item, enabled) {
    try {
      await call("POST", "lexicon", { action: "toggle", lib: state.currentLib, id: item.id, enabled: enabled });
      item.enabled = enabled;
      renderLibrary();
      toast(enabled ? "已开启" : "已关闭", "ok");
    } catch (err) {
      toast(err.message, "err");
      renderLibrary();
    }
  }

  async function deleteItem(item) {
    const yes = await askConfirm("删除词条", "确定删除「" + (item.label || item.words.join("・")) + "」？内置词条不能删，只能关开关。");
    if (!yes) return;
    try {
      await call("POST", "lexicon", { action: "delete", lib: state.currentLib, id: item.id });
      toast("已删除", "ok");
      await refreshLexicons();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function refreshLexicons() {
    const data = await call("GET", "state");
    state.lexicons = data.lexicons || state.lexicons;
    renderLibBar();
    renderLibrary();
  }

  // ------------------------------------------------------------ 编辑弹窗
  function fillKindOptions(selected) {
    const select = $("dlg-kind");
    select.innerHTML = "";
    let found = false;
    (KIND_OPTIONS[state.currentLib] || KIND_OPTIONS.forbidden).forEach(function (pair) {
      const option = el("option", { value: pair[0], text: pair[1] });
      if (pair[0] === selected) { option.selected = true; found = true; }
      select.appendChild(option);
    });
    // 兜底：没有匹配项时选第一个，避免下拉变成空白、保存时提交空形态
    if (!found && select.options.length) select.selectedIndex = 0;
  }

  function updateThresholdUI() {
    const mode = $("dlg-threshold-mode").value;
    const isRatio = mode === "ratio";
    const lib = state.currentLib;
    $("dlg-count-wrap").style.display = isRatio ? "none" : "";
    $("dlg-ratio-wrap").style.display = isRatio ? "" : "none";
    $("dlg-basis-field").style.display = isRatio ? "" : "none";
    if (lib === "positive") {
      $("dlg-count-label").textContent = "次数阈值（少于这个次数才命中）";
      $("dlg-threshold-hint").textContent = isRatio
        ? "正向词：占比低于这个比例才算缺失。例：1% 表示占比不到 1% 就提示补上。"
        : "正向词：没达到这个次数才算缺失。填 1 表示『完全没出现』才命中。";
    } else {
      $("dlg-count-label").textContent = "次数阈值（达到这个次数才命中）";
      $("dlg-threshold-hint").textContent = isRatio
        ? "达到这个比例才算命中。比例阈值没有默认值，必须自己填（例：1 表示 1%）。"
        : "达到这个次数才算命中。填 1 表示出现一次就命中。";
    }
  }

  function fillBasisSelect(selected) {
    const select = $("dlg-basis");
    select.innerHTML = "";
    (state.basis.keys || []).forEach(function (key) {
      const title = (state.basis.titles || {})[key] || key;
      const option = el("option", { value: key, text: title });
      if (key === selected) option.selected = true;
      select.appendChild(option);
    });
  }

  function fillPositionSelect(selected) {
    const select = $("dlg-position");
    if (!select) return;
    select.innerHTML = "";
    const options = (state.positions && state.positions.length)
      ? state.positions
      : [
          { key: "auto", title: "自动（让模型决定）" },
          { key: "head", title: "整条消息开头" },
          { key: "tail", title: "整条消息末尾" },
        ];
    options.forEach(function (opt) {
      const option = el("option", { value: opt.key, text: opt.title });
      if (opt.key === selected) option.selected = true;
      select.appendChild(option);
    });
  }

  function fillDetectSelect(selected) {
    const select = $("dlg-detect");
    if (!select) return;
    select.innerHTML = "";
    const options = (state.detects && state.detects.length)
      ? state.detects
      : [
          { key: "standard", title: "标准（词出现在句子里就算满足）" },
          { key: "enhanced", title: "增强（必须出现在句首/句尾）" },
        ];
    options.forEach(function (opt) {
      const option = el("option", { value: opt.key, text: opt.title });
      if (opt.key === selected) option.selected = true;
      select.appendChild(option);
    });
  }

  function openDialog(item) {
    state.editingId = item ? item.id : null;
    const isStyle = isStyleLib(state.currentLib);
    const isFish = state.currentLib === "fish";
    const isPositive = state.currentLib === "positive";
    // 内置词条：词表由程序提供（改 tone_table.json 才生效），界面上只让看/让改开关
    const builtinLocked = !!(item && item.builtin);
    $("dlg-kind").disabled = builtinLocked;
    $("dlg-words").disabled = builtinLocked;
    $("dlg-words-preview").textContent = "";
    $("dlg-title").textContent = item ? "编辑词条" : "新增词条";
    fillKindOptions(item ? (item.match_mode === "regex" ? "regex" : item.kind) : "single");
    $("dlg-words").value = item ? item.words.join(" | ") : "";
    $("dlg-label").value = item ? item.label : "";
    $("dlg-threshold-mode").value = item && item.threshold_mode === "ratio" ? "ratio" : "count";
    $("dlg-threshold").value = item ? item.threshold_count || 1 : 1;
    $("dlg-ratio").value = item && item.ratio > 0 ? Math.round(item.ratio * 1000) / 10 : 1;
    fillBasisSelect(item ? item.ratio_basis : "chars");
    $("dlg-examples").value = item ? (item.examples || []).join("\n") : "";
    $("dlg-note").value = item ? item.note : "";
    $("dlg-examples-field").style.display = isStyle ? "" : "none";
    // 高嫌疑只对鱼言鱼语库有意义
    const alwaysField = $("dlg-always-field");
    if (alwaysField) {
      alwaysField.style.display = isStyle ? "" : "none";
      $("dlg-always").checked = !!(item && item.always);
    }
    // 强制补上 / 摆放位置 只对正向词有意义
    $("dlg-force-field").style.display = isPositive ? "" : "none";
    $("dlg-force").checked = !!(item && item.force);
    $("dlg-position-field").style.display = isPositive ? "" : "none";
    fillPositionSelect(item ? item.position || "auto" : "auto");
    $("dlg-detect-field").style.display = isPositive ? "" : "none";
    fillDetectSelect(item ? item.detect || "standard" : "standard");
    updateWordsHint();
    updateWordsPreview();
    updateThresholdUI();
    if (builtinLocked) {
      $("dlg-words-hint").textContent =
        "内置词条的词表由程序提供，这里不能改（改插件目录下的 tone_table.json 才生效）。" +
        "想加自己的词，关掉这条另建一条即可。";
      $("dlg-words-preview").textContent = "";
    }
    $("mask").classList.add("show");
  }

  function closeDialog() {
    $("mask").classList.remove("show");
    state.editingId = null;
  }

  function updateWordsHint() {
    const kind = $("dlg-kind").value;
    const positive = state.currentLib === "positive";
    if (kind === "regex") {
      $("dlg-words-hint").textContent =
        "写一条 Python 正则。例：[算记还的比个][账帐] 能同时覆盖「算帐／记帐／的帐」；" +
        "多种写法用竖线 | 连接：[算记还的比个][账帐]|[账帐][算计单本]（正则里的逗号是普通字符，不是分隔符）";
      $("dlg-words").placeholder = "[算记还的比个][账帐]";
      return;
    }
    const hints = positive
      ? {
          single: "填一个词。这句回复里没出现它 → 命中（要求必须包含这个字符）",
          parallel: "多个词用竖线或顿号分隔。出现其中任意一个就算达标，一个都没出现才命中",
          template: "多个词按顺序分隔。句式没凑齐才命中（重写模型要被要求把整句改成这个句式，慎用）",
        }
      : {
          single: "填一个词，例：说白了",
          any: "多个词用竖线或顿号分隔，出现其中任意一个就算命中（「几个写法任选其一」就用这个）",
          parallel: "多个词用竖线或顿号分隔，【全部出现】才算命中，例：不是 | 而是。只想命中其中一个（比如 帐|账）请改选「任一词」。",
          template: "多个词按顺序分隔，需按顺序出现才算命中，例：不是 | 而是",
        };
    $("dlg-words-hint").textContent = hints[kind] || "";
    $("dlg-words").placeholder = kind === "single" ? (positive ? "~" : "说白了") : "不是 | 而是";
  }

  function splitWords(raw) {
    return String(raw || "")
      .split(/[|｜、,，;；\n]+/)
      .map(function (x) { return x.trim(); })
      .filter(function (x) { return x.length > 0; });
  }

  // 边填边显示"会被拆成几段"，直接回答"分隔符到底用哪个"这个问题
  function updateWordsPreview() {
    const kind = $("dlg-kind").value;
    const host = $("dlg-words-preview");
    if (kind === "regex") {
      const pattern = $("dlg-words").value.trim();
      if (!pattern) { host.textContent = ""; return; }
      try {
        new RegExp(pattern); // 先用 JS 正则粗验一下语法，Python 语法基本兼容
        host.textContent = "将作为正则使用：" + pattern;
        host.style.color = "";
      } catch (err) {
        host.textContent = "⚠ 正则可能写错了：" + err.message;
        host.style.color = "var(--danger)";
      }
      return;
    }
    const words = splitWords($("dlg-words").value);
    if (!words.length) { host.textContent = ""; return; }
    if (kind === "single" && words.length > 1) {
      host.textContent = "⚠ 单独词只能有一个，现在识别到 " + words.length + " 段——如果这是并列词请把形态切过去";
      host.style.color = "var(--danger)";
      return;
    }
    const marked = words.map(function (w, i) { return (i + 1) + "、" + w; }).join("  ");
    host.textContent = (kind === "single" ? "识别为 1 个词：" : "识别为 " + words.length + " 段（按顺序）：") + marked;
    host.style.color = "";
  }

  async function saveDialog() {
    const rawKind = $("dlg-kind").value;
    const isRegex = rawKind === "regex";
    const rawWords = $("dlg-words").value;
    // 正则模式整条当一条规则，不能按分隔符拆（正则里的逗号、竖线都是语法）
    const words = isRegex ? [rawWords.trim()] : splitWords(rawWords);
    if (!words.length || !words[0]) { toast("词条内容不能为空", "err"); return; }
    const kind = isRegex ? "single" : rawKind;
    const mode = $("dlg-threshold-mode").value;
    const ratioPercent = parseFloat($("dlg-ratio").value) || 0;
    if (mode === "ratio" && ratioPercent <= 0) {
      toast("选了「按比例」就必须填具体比例（例如 1 表示 1%）", "err");
      return;
    }
    const payload = {
      kind: kind,
      words: words,
      match_mode: isRegex ? "regex" : "literal",
      label: $("dlg-label").value.trim(),
      threshold_mode: mode,
      threshold_count: Math.max(1, parseInt($("dlg-threshold").value, 10) || 1),
      ratio: mode === "ratio" ? Math.min(1, ratioPercent / 100) : 0,
      ratio_basis: $("dlg-basis").value,
      note: $("dlg-note").value.trim(),
      always: isStyleLib(state.currentLib) ? $("dlg-always").checked : false,
      force: state.currentLib === "positive" ? $("dlg-force").checked : false,
      position: state.currentLib === "positive" ? $("dlg-position").value : "auto",
      detect: state.currentLib === "positive" ? $("dlg-detect").value : "standard",
      examples: $("dlg-examples").value
        .split("\n")
        .map(function (x) { return x.trim(); })
        .filter(Boolean),
    };
    if (state.editingId) payload.id = state.editingId;
    try {
      await call("POST", "lexicon", { action: "upsert", lib: state.currentLib, item: payload });
      closeDialog();
      toast(state.editingId ? "已保存" : "已新增", "ok");
      await refreshLexicons();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ------------------------------------------------------------ 示例生成
  async function generateExamples(ids, onlyMissing, btn) {
    const isAll = !ids;
    const countMissing = function () {
      return libOf(state.currentLib).items.filter(function (i) {
        return onlyMissing ? !((i.examples || []).length) : true;
      }).length;
    };
    let count = isAll ? countMissing() : ids.length;
    if (!count && isAll) {
      // 面板可能停在旧数据上（比如词库刚被脚本改过），先拉一次最新状态再决定
      await refreshLexicons();
      count = countMissing();
      if (!count) { toast("所有词条都已有示例，不需要再生成", "ok"); return; }
    }
    if (!count) { toast("没有需要生成示例的词条", "ok"); return; }
    const yes = await askConfirm(
      "生成示例用语",
      "将为 " + count + " 条词条生成示例，一次调完整库（约几百到几千 token，视词条数而定）。\n" +
        "生成后请务必人工审一遍，示例本身出问题比不改更糟。继续吗？"
    );
    if (!yes) return;
    if (btn) { btn.disabled = true; btn.textContent = "生成中…"; }
    try {
      const result = await callLong("generate_examples", {
        lib: state.currentLib,
        ids: ids || null,
        only_missing: !!onlyMissing,
      }, 240000);
      state.lexicons = result.lexicons || state.lexicons;
      renderLibrary();
      await refreshLexicons();
      const errors = (result.errors || []).join("；");
      const byId = {};
      libOf(state.currentLib).items.forEach(function (it) { byId[it.id] = it.label || it.id; });
      const detail = Object.keys(result.examples || {})
        .map(function (id) {
          const list = result.examples[id] || [];
          return list.length ? byId[id] + "：" + list.join(" / ") : "";
        })
        .filter(Boolean)
        .join("\n");
      if (result.generated) {
        hideBanner();
        toast("已生成 " + result.generated + " 条示例（约 " + result.tokens + " token）" + (errors ? "｜" + errors : ""), "ok");
      } else {
        showBanner("这次没有生成任何示例：" + (errors || "模型返回为空，点「生成示例」重试即可"));
        toast("没有生成示例" + (errors ? "：" + errors : ""), "err");
      }
      if (detail) state.lastGenerated = detail;
    } catch (err) {
      toast(err.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = isAll ? "一键生成示例" : "生成示例"; }
    }
  }

  // ------------------------------------------------------------ 设置
  function providerOptions(select, current) {
    select.innerHTML = "";
    select.appendChild(el("option", { value: "", text: "跟随当前对话模型（默认）" }));
    state.providers.forEach(function (p) {
      const text = p.model ? p.id + "（" + p.model + "）" : p.id;
      const option = el("option", { value: p.id, text: text });
      if (p.id === current) option.selected = true;
      select.appendChild(option);
    });
    if (current && !state.providers.some(function (p) { return p.id === current; })) {
      const option = el("option", { value: current, text: current + "（未在列表中找到，可能已失效）" });
      option.selected = true;
      select.appendChild(option);
    }
  }

  function parseFallbackIds(raw) {
    return String(raw || "")
      .split(/[,，]/)
      .map(function (x) { return x.trim(); })
      .filter(Boolean);
  }

  function renderFallbackList(current) {
    const host = $("set-fallback-list");
    host.innerHTML = "";
    const chosen = parseFallbackIds(current);
    if (!state.providers.length) {
      host.appendChild(el("span", { class: "muted", text: "没有读到可用模型列表" }));
      return;
    }
    state.providers.forEach(function (p) {
      const box = el("input", { type: "checkbox", value: p.id });
      box.checked = chosen.indexOf(p.id) >= 0;
      const label = p.model ? p.id + "（" + p.model + "）" : p.id;
      host.appendChild(el("label", { class: "checkitem" }, [box, el("span", { text: label })]));
    });
    // 不在列表里的（配置里手填过、或模型已下线）留给手填框
    const known = state.providers.map(function (p) { return p.id; });
    const extra = chosen.filter(function (id) { return known.indexOf(id) < 0; });
    $("set-fallback-extra").value = extra.join(",");
  }

  function collectFallbackIds() {
    const picked = [];
    document.querySelectorAll("#set-fallback-list input[type=checkbox]").forEach(function (box) {
      if (box.checked) picked.push(box.value);
    });
    parseFallbackIds($("set-fallback-extra").value).forEach(function (id) {
      if (picked.indexOf(id) < 0) picked.push(id);
    });
    return picked.join(",");
  }

  function fillSettings() {
    const s = state.settings;
    $("set-enabled").checked = !!s.enabled;
    $("set-observe").checked = !!s.observe_only;
    providerOptions($("set-judge-provider"), s.judge_provider_id || "");
    providerOptions($("set-rewrite-provider"), s.rewrite_provider_id || "");
    renderFallbackList(s.fallback_provider_ids || "");
    $("set-judge-timeout").value = s.judge_timeout_seconds || 20;
    $("set-rewrite-timeout").value = s.rewrite_timeout_seconds || 30;
    $("set-min-chars").value = s.min_chars || 6;
    $("set-max-chars").value = s.reply_max_chars || 1200;
    $("set-min-len").value = s.rewrite_min_len_percent === 0 || s.rewrite_min_len_percent ? s.rewrite_min_len_percent : 55;
    $("set-max-len").value = s.rewrite_max_len_percent === 0 || s.rewrite_max_len_percent ? s.rewrite_max_len_percent : 170;
    $("set-merge").checked = !!s.merge_judge_rewrite;
    $("set-read-context").checked = s.read_context === undefined ? true : !!s.read_context;
    $("set-minimal").checked = s.rewrite_minimal_change === undefined ? true : !!s.rewrite_minimal_change;
    $("set-enhance").checked = !!s.rewrite_enhance;
    $("set-rewrite-all").checked = !!s.rewrite_all;
    $("set-global").checked = !!s.global_check;
    $("set-strict-guard").checked = !!s.strict_marked_guard;
    $("set-global-every").value = s.global_check_every || 3;
    $("set-global-lexicon").checked = s.global_full_lexicon === undefined ? true : !!s.global_full_lexicon;
    $("set-judge-advice").checked = s.judge_advice === undefined ? true : !!s.judge_advice;
    $("set-judge-persona").checked = s.judge_persona === undefined ? true : !!s.judge_persona;
    $("set-rewrite-persona").checked = s.rewrite_persona === undefined ? true : !!s.rewrite_persona;
    $("set-judge-prompt").value = s.judge_extra_prompt || "";
    $("set-rewrite-prompt").value = s.rewrite_extra_prompt || "";
    if ($("set-blacklist")) $("set-blacklist").value = s.blacklist || "";
    $("set-persona-name").value = s.example_persona_name || "";
    $("set-log-keep").value = s.log_keep_turns || 200;
    state.settingsDirty = false;
    updateSaveBar();
  }

  async function saveSettings() {
    const payload = {
      enabled: $("set-enabled").checked,
      observe_only: $("set-observe").checked,
      judge_provider_id: $("set-judge-provider").value,
      rewrite_provider_id: $("set-rewrite-provider").value,
      fallback_provider_ids: collectFallbackIds(),
      judge_timeout_seconds: parseFloat($("set-judge-timeout").value) || 20,
      rewrite_timeout_seconds: parseFloat($("set-rewrite-timeout").value) || 30,
      min_chars: parseInt($("set-min-chars").value, 10) || 6,
      reply_max_chars: parseInt($("set-max-chars").value, 10) || 1200,
      rewrite_min_len_percent: Math.max(0, Math.min(1000, parseInt($("set-min-len").value, 10) || 0)),
      rewrite_max_len_percent: Math.max(0, Math.min(1000, parseInt($("set-max-len").value, 10) || 0)),
      merge_judge_rewrite: $("set-merge").checked,
      read_context: $("set-read-context").checked,
      rewrite_minimal_change: $("set-minimal").checked,
      rewrite_enhance: $("set-enhance").checked,
      rewrite_all: $("set-rewrite-all").checked,
      global_check: $("set-global").checked,
      strict_marked_guard: $("set-strict-guard").checked,
      global_check_every: Math.max(1, Math.min(20, parseInt($("set-global-every").value, 10) || 3)),
      global_full_lexicon: $("set-global-lexicon").checked,
      judge_advice: $("set-judge-advice").checked,
      judge_persona: $("set-judge-persona").checked,
      rewrite_persona: $("set-rewrite-persona").checked,
      judge_extra_prompt: $("set-judge-prompt").value,
      rewrite_extra_prompt: $("set-rewrite-prompt").value,
      example_persona_name: $("set-persona-name").value.trim(),
      log_keep_turns: parseInt($("set-log-keep").value, 10) || 200,
      mode: "standard",
      max_rewrite_per_turn: 1,
    };
    try {
      await call("POST", "settings", { settings: payload });
      Object.assign(state.settings, payload);
      state.settingsDirty = false;
      renderChips();
      updateSaveBar();
      toast("设置已保存", "ok");
      return true;
    } catch (err) {
      toast(err.message, "err");
      return false;
    }
  }

  // ------------------------------------------------------------ 未保存提示
  function markDirty() {
    if (state.settingsDirty) return;
    state.settingsDirty = true;
    updateSaveBar();
  }

  function updateSaveBar() {
    const text = $("save-bar-text");
    if (!text) return;
    if (state.settingsDirty) {
      text.textContent = "有改动还没保存";
      text.className = "savebar-text dirty";
    } else {
      text.textContent = "设置已保存";
      text.className = "savebar-text saved";
    }
  }

  // 离开设置页前，若还有未保存的改动，问一句要不要存
  async function confirmLeaveSettings(nextTab) {
    if (!state.settingsDirty) return true;
    const choice = await askChoice(
      "设置还没保存",
      "你在「设置」里改过内容，但还没点保存。现在离开会丢掉这些改动。",
      [
        { label: "保存并离开", value: "save", primary: true },
        { label: "不保存，直接离开", value: "discard" },
        { label: "留在这里", value: null },
      ]
    );
    if (choice === null) return false;
    if (choice === "save") return await saveSettings();
    state.settingsDirty = false;
    updateSaveBar();
    return true;
  }

  // ------------------------------------------------------------ 试跑
  function renderPreview(result) {
    const host = $("preview-result");
    host.innerHTML = "";
    const hits = result.hits || [];
    const verdict = result.verdict;

    const card = el("div", { class: "card" });
    card.appendChild(el("h2", { text: "结果" }));

    const kv = el("div", { class: "kv" });
    kv.appendChild(el("div", { class: "k", text: "是否跳过" }));
    kv.appendChild(el("div", { text: result.skipped || "—（走完了流程）" }));
    kv.appendChild(el("div", { class: "k", text: "命中" }));
    kv.appendChild(el("div", null, hits.length
      ? hits.map(function (h) {
          return el("span", { class: "pill " + h.lib, text: "[" + h.lib_title + "] " + h.label, style: "margin-right:6px" });
        })
      : [el("span", { class: "muted", text: "无" })]));
    kv.appendChild(el("div", { class: "k", text: "判定" }));
    kv.appendChild(el("div", null, [verdict
      ? el("span", { text: (verdict.fish ? "算鱼言鱼语" : "判为正常表达") + (verdict.reason ? "｜" + verdict.reason : "") })
      : el("span", { class: "muted", text: "未调用判定模型" })]));
    if (verdict && verdict.sentences && verdict.sentences.length) {
      kv.appendChild(el("div", { class: "k", text: "标记句" }));
      kv.appendChild(el("div", null, verdict.sentences.map(function (s) {
        return el("div", { class: "muted", text: "· " + s.text + (s.fix ? "（" + s.fix + "）" : "") });
      })));
    }
    kv.appendChild(el("div", { class: "k", text: "token" }));
    kv.appendChild(el("div", { text: "判定 " + (result.judge_tokens || 0) + " / 重写 " + (result.rewrite_tokens || 0) }));
    kv.appendChild(el("div", { class: "k", text: "耗时" }));
    kv.appendChild(el("div", { text: "判定 " + (result.judge_ms || 0) + "ms / 重写 " + (result.rewrite_ms || 0) + "ms" }));
    if (result.error) {
      kv.appendChild(el("div", { class: "k", text: "错误" }));
      kv.appendChild(el("div", { text: result.error, style: "color:var(--danger)" }));
    }
    card.appendChild(kv);

    const original = el("div", { class: "field", style: "margin-top:12px" }, [
      el("label", { text: "原文" }),
      el("div", { class: "mono", text: result.text || "" }),
    ]);
    card.appendChild(original);

    const after = el("div", { class: "field" }, [
      el("label", { text: result.changed ? "改写后" : "改写后（未改动）" }),
      el("div", { class: "mono", text: result.final_text || result.text || "", style: result.changed ? "color:var(--ok)" : "" }),
    ]);
    card.appendChild(after);
    host.appendChild(card);
  }

  async function runPreview() {
    const text = $("preview-text").value.trim();
    if (!text) { toast("先填一段文本", "err"); return; }
    const btn = $("btn-preview");
    btn.disabled = true;
    btn.textContent = "跑着呢…";
    try {
      const result = await callLong("preview", {
        text: text,
        context: ($("preview-context") ? $("preview-context").value.trim() : ""),
      }, 180000);
      renderPreview(result);
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "开始试跑";
    }
  }

  // ------------------------------------------------------------ 日志
  function renderLogs(entries) {
    const host = $("logs-list");
    host.innerHTML = "";
    const totals = (state.stats && state.stats.totals) || {};
    const summary = el("div", { class: "hint", style: "margin-bottom:10px;line-height:1.9" }, [
      "有 token 记录的轮次 " + (totals.token_turns || 0) + " ｜ 平均每轮 " +
        (totals.avg_tokens_per_turn || 0) + " token（判定 " + (totals.avg_judge_per_call || 0) +
        " + 重写 " + (totals.avg_rewrite_per_call || 0) + "）" +
        (totals.turns_checked ? " ｜ 自检 " + totals.turns_checked + " 轮、命中 " +
          (totals.hit_turns || 0) + " 轮（" + Math.round((totals.hit_rate || 0) * 100) + "%）" : ""),
      el("div", {
        text: "口径说明：平均值只按「有 token 记录的轮次」算——没命中词条的轮次不花钱、也不记录，" +
          "别拿总 token 去除「自检轮数」，那样会算得偏高。",
        style: "margin-top:4px",
      }),
    ]);
    host.appendChild(summary);
    $("logs-hint").textContent = entries.length
      ? "下面是最近 " + entries.length + " 条命中记录（最新的在上面）。"
      : "还没有记录。观察模式下，命中词条的消息会记在这里。";
    if (!entries.length) return;
    entries.forEach(function (entry) {
      const item = el("div", { class: "logitem" });
      const meta = el("div", { class: "meta" }, [
        el("span", { text: entry.time || "" }),
        el("span", { text: entry.observe ? "观察" : (entry.changed ? "已改写" : "未改写") }),
        entry.skipped ? el("span", { text: "跳过：" + entry.skipped }) : null,
      entry.model_output
        ? el("details", { style: "margin-top:6px" }, [
            el("summary", { class: "muted", text: "看模型原始输出" }),
            el("div", { class: "muted", style: "white-space:pre-wrap;font-size:12px;margin-top:4px", text: entry.model_output }),
          ])
        : null,
        el("span", { text: "token " + ((entry.judge_tokens || 0) + (entry.rewrite_tokens || 0)) }),
      ]);
      item.appendChild(meta);
      item.appendChild(styleButtons(entry.changed ? (entry.final_text || entry.text) : entry.text));
      const hits = entry.hits || [];
      if (hits.length) {
        item.appendChild(el("div", null, hits.map(function (h) {
          return el("span", { class: "pill " + h.lib, text: h.label, style: "margin-right:6px" });
        })));
      }
      item.appendChild(el("div", { class: "before", text: "原文：" + (entry.text || "") }));
      if (entry.final_text) {
        item.appendChild(el("div", { class: "after", text: "改写：" + entry.final_text }));
      }
      host.appendChild(item);
    });
  }

  // ------------------------------------------------------------ 统计
  function fmtNum(n) {
    n = Number(n) || 0;
    if (n >= 1000000) return (n / 1000000).toFixed(1) + "M";
    if (n >= 1000) return (n / 1000).toFixed(1) + "k";
    return String(Math.round(n));
  }

  function fmtPct(v) {
    return (Number(v || 0) * 100).toFixed(1).replace(/\.0$/, "") + "%";
  }

  function svgEl(name, attrs) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", name);
    Object.keys(attrs || {}).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    return node;
  }

  function ensureTip(host) {
    let tip = host.querySelector(".chart-tip");
    if (!tip) {
      tip = el("div", { class: "chart-tip" });
      host.appendChild(tip);
    }
    return tip;
  }

  function showTip(host, tip, html, x, y) {
    tip.innerHTML = html;
    tip.style.display = "block";
    const rect = host.getBoundingClientRect();
    const left = Math.max(4, Math.min(rect.width - 190, x - 90));
    tip.style.left = left + "px";
    tip.style.top = Math.max(4, y - 8) + "px";
  }

  function chartWidth(host) {
    const w = host.clientWidth || 720;
    return Math.max(320, Math.min(w, 1600));
  }

  function drawLineChart(host, points, opts) {
    host.innerHTML = "";
    if (!points.length) {
      host.appendChild(el("div", { class: "empty", text: "还没有数据——先让它跑几条回复。" }));
      return;
    }
    const W = chartWidth(host), H = 220, padL = 46, padR = 16, padT = 16, padB = 28;
    const innerW = W - padL - padR, innerH = H - padT - padB;
    const maxY = opts.maxY || 1;
    const stepX = points.length > 1 ? innerW / (points.length - 1) : 0;
    const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H });

    [0, 0.25, 0.5, 0.75, 1].forEach(function (t) {
      const y = padT + innerH * (1 - t);
      svg.appendChild(svgEl("line", { class: "grid", x1: padL, y1: y, x2: W - padR, y2: y }));
      const label = svgEl("text", { class: "label", x: 8, y: y + 4 });
      label.textContent = opts.yFormat ? opts.yFormat(t * maxY) : String(Math.round(t * maxY));
      svg.appendChild(label);
    });

    const coords = points.map(function (p, i) {
      return {
        x: padL + stepX * i,
        y: padT + innerH * (1 - Math.min(1, (p.value || 0) / maxY)),
        p: p,
      };
    });
    const d = coords.map(function (c, i) {
      return (i ? "L" : "M") + c.x.toFixed(1) + "," + c.y.toFixed(1);
    }).join(" ");
    svg.appendChild(svgEl("path", { class: "line", d: d }));

    const tip = ensureTip(host);
    coords.forEach(function (c) {
      const dot = svgEl("circle", { class: "dot", cx: c.x, cy: c.y, r: 4 });
      dot.addEventListener("mouseenter", function (ev) {
        showTip(host, tip, opts.tip ? opts.tip(c.p) : String(c.p.value),
          ev.clientX - host.getBoundingClientRect().left, ev.clientY - host.getBoundingClientRect().top);
      });
      dot.addEventListener("mouseleave", function () { tip.style.display = "none"; });
      svg.appendChild(dot);
    });

    [0, Math.floor(points.length / 2), points.length - 1].forEach(function (i, k) {
      if (k > 0 && i <= 0) return;
      const c = coords[i];
      if (!c) return;
      const label = svgEl("text", { class: "label", x: c.x, y: H - 8, "text-anchor": "middle" });
      label.textContent = points[i].label;
      svg.appendChild(label);
    });
    svg.appendChild(svgEl("line", { class: "axis", x1: padL, y1: H - padB, x2: W - padR, y2: H - padB }));
    host.appendChild(svg);
  }

  function drawBarChart(host, points, opts) {
    host.innerHTML = "";
    if (!points.length || !points.some(function (p) { return (p.value || 0) > 0; })) {
      host.appendChild(el("div", { class: "empty", text: "还没有消耗记录——等它跑几条真实回复就有了。" }));
      return;
    }
    const W = chartWidth(host), H = 220, padL = 52, padR = 16, padT = 16, padB = 28;
    const innerW = W - padL - padR, innerH = H - padT - padB;
    const maxY = Math.max(1, Math.max.apply(null, points.map(function (p) { return p.value || 0; })));
    const slot = innerW / points.length;
    const barW = Math.max(6, Math.min(34, slot * 0.55));
    const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H });

    [0, 0.5, 1].forEach(function (t) {
      const y = padT + innerH * (1 - t);
      svg.appendChild(svgEl("line", { class: "grid", x1: padL, y1: y, x2: W - padR, y2: y }));
      const label = svgEl("text", { class: "label", x: 8, y: y + 4 });
      label.textContent = fmtNum(t * maxY);
      svg.appendChild(label);
    });

    const tip = ensureTip(host);
    points.forEach(function (p, i) {
      const h = innerH * ((p.value || 0) / maxY);
      const x = padL + slot * i + (slot - barW) / 2;
      const bar = svgEl("rect", {
        class: "bar", x: x, y: padT + innerH - h, width: barW, height: Math.max(1, h), rx: 3,
      });
      bar.addEventListener("mouseenter", function (ev) {
        const rect = host.getBoundingClientRect();
        showTip(host, tip, opts.tip ? opts.tip(p) : p.label + "：" + fmtNum(p.value),
          ev.clientX - rect.left, ev.clientY - rect.top);
      });
      bar.addEventListener("mouseleave", function () { tip.style.display = "none"; });
      svg.appendChild(bar);
    });
    [0, points.length - 1].forEach(function (i) {
      const label = svgEl("text", {
        class: "label", x: padL + slot * i + slot / 2, y: H - 8, "text-anchor": "middle",
      });
      label.textContent = points[i].label;
      svg.appendChild(label);
    });
    svg.appendChild(svgEl("line", { class: "axis", x1: padL, y1: H - padB, x2: W - padR, y2: H - padB }));
    host.appendChild(svg);
  }

  function seriesFrom(daily, days) {
    const out = [];
    const today = new Date();
    for (let i = days - 1; i >= 0; i -= 1) {
      const d = new Date(today.getTime() - i * 86400000);
      const key = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" +
        String(d.getDate()).padStart(2, "0");
      const row = (daily || {})[key] || {};
      out.push({
        label: key.slice(5).replace("-", "/"),
        date: key,
        turns: row.turns || 0,
        hitTurns: row.hit_turns || 0,
        hitRate: row.hit_rate || 0,
        tokens: row.tokens || 0,
        inputOther: row.input_other || 0,
        inputCached: row.input_cached || 0,
        outputTokens: row.output_tokens || 0,
        judgeTokens: row.judge_tokens || 0,
        rewriteTokens: row.rewrite_tokens || 0,
        exampleTokens: row.example_tokens || 0,
        avgTokens: row.avg_tokens_per_turn || 0,
        rewriteTurns: row.rewrite_turns || 0,
      });
    }
    return out;
  }

  async function loadStats() {
    let data;
    try {
      data = await call("GET", "stats");
    } catch (err) {
      showBanner("统计读取失败：" + err.message);
      return;
    }
    state.stats = data;
    const totals = data.totals || {};
    const days = parseInt(($("stats-range") || {}).value || "14", 10);
    const series = seriesFrom(data.daily || {}, days);

    const cards = [
      { k: "自检轮次", v: String(totals.turns_checked || 0), s: "命中 " + (totals.hit_turns || 0) + " 次" },
      { k: "命中率", v: fmtPct(totals.hit_rate), s: "命中轮次 ÷ 自检轮次" },
      { k: "平均消耗", v: fmtNum(totals.avg_tokens_per_turn) + " token", s: "每次真正调用模型" },
      { k: "缓存命中率", v: fmtPct(totals.cache_hit_rate), s: "命中输入 ÷ 全部输入" },
      { k: "输入(未命中)", v: fmtNum(totals.input_other), s: "按全价计费" },
      { k: "输入(命中)", v: fmtNum(totals.input_cached), s: "按缓存价计费" },
      { k: "输出", v: fmtNum(totals.output_tokens), s: "含思考 token" },
    ];
    const host = $("stat-cards");
    host.innerHTML = "";
    cards.forEach(function (c) {
      host.appendChild(el("div", { class: "statcard" }, [
        el("div", { class: "k", text: c.k }),
        el("div", { class: "v", text: c.v }),
        el("div", { class: "s", text: c.s }),
      ]));
    });

    const hitPoints = series.filter(function (p) { return p.turns > 0; }).map(function (p) {
      return { label: p.label, value: p.hitRate, turns: p.turns, hitters: p.hitTurns };
    });
    drawLineChart($("chart-hitrate"), hitPoints, {
      maxY: 1,
      yFormat: function (v) { return Math.round(v * 100) + "%"; },
      tip: function (p) {
        return "<b>" + p.date + "</b><br>命中率 " + fmtPct(p.value) +
          "<br>命中 " + p.hitters + " / 自检 " + p.turns;
      },
    });

    const tokenPoints = series.map(function (p) {
      return {
        label: p.label, date: p.date, value: p.tokens,
        judge: p.judgeTokens, rewrite: p.rewriteTokens, example: p.exampleTokens,
        turns: p.turns, hitTurns: p.hitTurns, rewriteTurns: p.rewriteTurns,
        avgTokens: p.avgTokens,
      };
    });
    drawBarChart($("chart-tokens"), tokenPoints, {
      tip: function (p) {
        return "<b>" + p.date + "</b><br>合计 " + fmtNum(p.value) + " token" +
          "<br>判定 " + fmtNum(p.judge) + " · 重写 " + fmtNum(p.rewrite) + " · 示例 " + fmtNum(p.example) +
          "<br>自检 " + p.turns + " · 命中 " + p.hitTurns + " · 改写 " + p.rewriteTurns +
          (p.avgTokens ? "<br>平均 " + fmtNum(p.avgTokens) + " token/次" : "");
      },
    });

    const table = el("table", { class: "table" }, [
      el("thead", null, [el("tr", null, ["日期", "自检", "命中", "命中率", "改写", "未命中", "命中", "输出", "合计"].map(function (h) {
        return el("th", { text: h });
      }))]),
    ]);
    const tbody = el("tbody");
    series.slice().reverse().forEach(function (p) {
      if (!p.turns && !p.tokens) return;
      tbody.appendChild(el("tr", null, [
        el("td", { text: p.date }),
        el("td", { text: String(p.turns) }),
        el("td", { text: String(p.hitTurns) }),
        el("td", { text: fmtPct(p.hitRate) }),
        el("td", { text: String(p.rewriteTurns) }),
        el("td", { text: fmtNum(p.inputOther) }),
        el("td", { text: fmtNum(p.inputCached) }),
        el("td", { text: fmtNum(p.outputTokens) }),
        el("td", { text: fmtNum(p.tokens) }),
      ]));
    });
    if (!tbody.children.length) {
      tbody.appendChild(el("tr", null, [el("td", { colspan: "9", class: "muted", text: "暂无数据" })]));
    }
    table.appendChild(tbody);
    $("stats-table").innerHTML = "";
    $("stats-table").appendChild(table);
  }

  // ------------------------------------------------------------ 存档 / 黑名单
  function fmtSlotTime(text) { return text || ""; }

  async function loadArchives() {
    const host = $("archive-list");
    try {
      const data = await call("GET", "archives");
      state.archives = data.slots || [];
      state.lastApplied = data.last_applied || "";
    } catch (err) {
      host.innerHTML = "";
      host.appendChild(el("div", { class: "muted", text: "读取存档失败：" + err.message }));
      return;
    }
    host.innerHTML = "";
    if (!state.archives.length) {
      host.appendChild(el("div", { class: "muted", text: "还没有存档。" }));
      return;
    }
    const table = el("table", { class: "table" }, [
      el("thead", null, [el("tr", null, ["时间", "名称", "词条数", "类型", "操作"].map(function (h) {
        return el("th", { text: h });
      }))]),
    ]);
    const tbody = el("tbody");
    state.archives.forEach(function (slot) {
      const isLive = slot.kind === "live";
      const actions = el("td", { class: "actions" }, []);
      if (isLive) {
        actions.appendChild(el("span", { class: "muted", style: "font-size:12px", text: "始终等于当前设置·不可应用·不可删" }));
      } else {
        actions.appendChild(el("button", {
          class: "small ghost", text: "应用",
          onclick: async function () {
            const yes = await askConfirm(
              "应用存档",
              "用「" + slot.name + "」覆盖当前设置与词库？\n" +
                "当前未保存的设置会先自动备份一份（如果已有相同存档就不重复备份）。"
            );
            if (!yes) return;
            try {
              let res = await call("POST", "archives", { action: "apply", id: slot.id });
              if (res && res.needs_backup_confirm) {
                const go = await askConfirm(
                  "自动备份已达上限",
                  "自动备份已经有 " + (res.backup_limit || 20) + " 份，再保存会丢掉最早的一份：" +
                    "「" + res.oldest_backup + "」。\n\n" +
                    "如果那份还想留着，先去存档列表把它「重命名」——重命名后它会变成一般存档，不再占自动备份的名额。\n\n" +
                    "仍然继续吗？"
                );
                if (!go) return;
                res = await call("POST", "archives", {
                  action: "apply", id: slot.id, force_backup: true,
                });
              }
              if (res && res.same) {
                toast("这个存档和当前配置完全一致，不用应用", "ok");
                await loadArchives();
                return;
              }
              await loadState();
              await loadArchives();
              toast("已应用「" + slot.name + "」" + (res && res.backup ? "，当前设置已备份" : ""), "ok");
            } catch (err) { toast(err.message, "err"); }
          },
        }));
        actions.appendChild(el("button", {
          class: "small ghost", text: "导出",
          onclick: async function () {
            try {
              const data = await call("POST", "archives", { action: "export", id: slot.id });
              downloadJson("鱼言鱼语存档-" + slot.name + ".json", data.payload);
            } catch (err) { toast(err.message, "err"); }
          },
        }));
        if (state.lastApplied === slot.id) {
          actions.appendChild(el("button", {
            class: "small", text: "覆写到该存档",
            title: "把当前设置写回这个存档（原内容会丢）",
            onclick: async function () {
              const yes = await askConfirm(
                "覆写到该存档",
                "把当前设置与词库覆写进「" + slot.name + "」？\n原有的存档内容会丢失，无法恢复。"
              );
              if (!yes) return;
              try {
                await call("POST", "archives", { action: "overwrite", id: slot.id });
                await loadArchives();
                toast("已覆写「" + slot.name + "」", "ok");
              } catch (err) { toast(err.message, "err"); }
            },
          }));
        }
        actions.appendChild(el("button", {
          class: "small ghost", text: "重命名",
          onclick: async function () {
            const name = await askInput("重命名存档", "给这份存档换个名字（只影响显示）。", slot.name, "存档名称");
            if (!name || name === slot.name) return;
            try {
              await call("POST", "archives", { action: "rename", id: slot.id, name: name });
              await loadArchives();
              toast("已重命名为「" + name + "」", "ok");
            } catch (err) { toast(err.message, "err"); }
          },
        }));
        actions.appendChild(el("button", {
          class: "small danger", text: "删除",
          onclick: async function () {
            const yes = await askConfirm(
              "删除存档",
              "「" + slot.name + "」删除后不可恢复。确定删除吗？"
            );
            if (!yes) return;
            try {
              await call("POST", "archives", { action: "delete", id: slot.id });
              await loadArchives();
              toast("已删除", "ok");
            } catch (err) { toast(err.message, "err"); }
          },
        }));
      }
      tbody.appendChild(el("tr", null, [
        el("td", { text: slot.created_at || "" }),
        el("td", { text: slot.name }),
        el("td", { text: String(slot.items || 0) }),
        el("td", null, [el("span", { class: "tag", text: slot.kind_label || (isLive ? "实时" : "手动") })]),
        actions,
      ]));
    });
    table.appendChild(tbody);
    host.appendChild(table);
  }

  function downloadJson(filename, data) {
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(url); a.remove(); }, 500);
  }

  async function loadLogs() {
    try {
      const data = await call("GET", "logs", { limit: 50 });
      renderLogs(data.entries || []);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ------------------------------------------------------------ 事件绑定
  function activateTab(name) {
    const tab = document.querySelector('.tab[data-view="' + name + '"]');
    if (!tab) return false;
    document.querySelectorAll(".tab").forEach(function (t) { t.classList.remove("active"); });
    document.querySelectorAll(".view").forEach(function (v) { v.classList.remove("active"); });
    tab.classList.add("active");
    const view = $("view-" + name);
    if (view) view.classList.add("active");
    if (name === "logs") loadLogs();
    if (name === "stats") loadStats();
    if (name === "settings") loadArchives();
    if (name === "archive") loadArchives();
    if (name === "style") loadStyle();
    return true;
  }

  function bindEvents() {
    $("tabs").addEventListener("click", async function (ev) {
      const tab = ev.target.closest(".tab");
      if (!tab) return;
      const target = tab.dataset.view;
      const activeTab = document.querySelector(".tab.active");
      const current = activeTab ? activeTab.dataset.view : "";
      if (target === current) return;
      if (current === "settings") {
        const ok = await confirmLeaveSettings(target);
        if (!ok) return;
      }
      activateTab(target);
      if (window.history && window.history.replaceState) {
        window.history.replaceState(null, "", "#" + target);
      }
    });

    // 设置页任何改动都标记为"未保存"
    const settingsView = $("view-settings");
    if (settingsView) {
      settingsView.addEventListener("input", markDirty);
      settingsView.addEventListener("change", markDirty);
    }
    window.addEventListener("beforeunload", function (ev) {
      if (state.settingsDirty) {
        ev.preventDefault();
        ev.returnValue = "";
      }
    });

    $("lib-enabled").addEventListener("change", async function (ev) {      try {
        await call("POST", "lexicon", {
          action: "library_enabled", lib: state.currentLib, enabled: ev.target.checked,
        });
        libOf(state.currentLib).enabled = ev.target.checked;
        renderLibBar();
        toast(ev.target.checked ? "已启用该词库" : "已关闭该词库", "ok");
      } catch (err) {
        toast(err.message, "err");
        ev.target.checked = !ev.target.checked;
      }
    });

    const triggerInput = $("lib-trigger");
    if (triggerInput) {
      triggerInput.addEventListener("change", async function (ev) {
        const value = Math.max(1, Math.min(20, parseInt(ev.target.value, 10) || 2));
        try {
          await call("POST", "lexicon", {
            action: "library_threshold", lib: state.currentLib, threshold: value,
          });
          libOf(state.currentLib).trigger_min_matches = value;
          toast("触发阈值已设为 " + value + " 条", "ok");
        } catch (err) {
          toast(err.message, "err");
        }
      });
    }

    $("btn-rename-lib").addEventListener("click", async function () {
      const current = currentLibTitle();
      const name = await askInput("重命名词库", "改个名字（只影响显示，词条和示例都保留）。", current, "词库名称");
      if (!name || name === current) return;
      try {
        await call("POST", "lexicon", { action: "rename_library", lib: state.currentLib, name: name });
        await loadState();
        toast("已改名为「" + name + "」", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-delete-lib").addEventListener("click", async function () {
      const title = currentLibTitle();
      const yes = await askConfirm(
        "删除词库",
        "「" + title + "」里的所有词条和示例都会被删掉，不能撤销。确定？"
      );
      if (!yes) return;
      try {
        await call("POST", "lexicon", { action: "delete_library", lib: state.currentLib });
        state.currentLib = "fish";
        await loadState();
        toast("已删除词库「" + title + "」", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-new").addEventListener("click", function () { openDialog(null); });
    $("dlg-kind").addEventListener("change", function () { updateWordsHint(); updateWordsPreview(); });
    $("dlg-words").addEventListener("input", updateWordsPreview);
    $("dlg-threshold-mode").addEventListener("change", updateThresholdUI);
    $("dlg-cancel").addEventListener("click", closeDialog);
    $("dlg-save").addEventListener("click", saveDialog);
    $("mask").addEventListener("click", function (ev) {
      if (ev.target === $("mask")) closeDialog();
    });

    $("btn-reset-thresholds").addEventListener("click", async function () {
      const yes = await askConfirm("恢复默认阈值", "把这个词库所有词条的次数阈值恢复为 1、比例阈值关闭。词条本身与示例不受影响。");
      if (!yes) return;
      try {
        const data = await call("POST", "lexicon", { action: "reset_thresholds", lib: state.currentLib });
        toast("已恢复 " + data.reset + " 条词条的阈值", "ok");
        await refreshLexicons();
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-clear-examples").addEventListener("click", async function () {
      const title = currentLibTitle();
      const yes = await askConfirm(
        "清除所有示例",
        "把「" + title + "」里所有词条的替换示例清空（词条本身保留）。清完之后就能重新「一键生成示例」，也可以只给个别词条单独生成。继续吗？"
      );
      if (!yes) return;
      try {
        const data = await call("POST", "lexicon", { action: "clear_examples", lib: state.currentLib });
        toast("已清除 " + data.cleared + " 条词条的示例", "ok");
        await refreshLexicons();
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-restore-builtin").addEventListener("click", async function () {
      const yes = await askConfirm(
        "恢复内置词条",
        "把默认内置的 17 条鱼言鱼语词条找回来：已经删掉的会重新加回，还在的会按出厂内容刷新词条（示例保留）。继续吗？"
      );
      if (!yes) return;
      try {
        const data = await call("POST", "lexicon", { action: "restore_builtin" });
        await loadState();
        toast("已恢复内置词条", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-gen-all").addEventListener("click", function (ev) {
      generateExamples(null, true, ev.target);
    });

    $("stats-range").addEventListener("change", function () { loadStats(); });

    $("btn-diagnostics").addEventListener("click", async function () {
      try {
        const data = await callLong("diagnostics", {}, 60000);
        downloadJson("鱼言鱼语诊断-" + new Date().toISOString().slice(0, 10) + ".json", data.payload);
        toast(data.saved_to ? "已导出（服务器也存了一份）" : "已导出", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-save-blacklist").addEventListener("click", async function () {
      try {
        await call("POST", "settings", { settings: { blacklist: $("set-blacklist").value } });
        toast("黑名单已保存", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-style-new").addEventListener("click", async function () {
      const name = await askInput("新建风格档案", "给它起个名字（例：默认档案、客服模式）", "默认档案", "档案名称");
      if (!name) return;
      try {
        await call("POST", "style", { action: "create", name: name });
        await loadStyle();
        toast("已新建档案「" + name + "」", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-style-rename").addEventListener("click", async function () {
      const pid = $("style-profile").value;
      if (!pid) return;
      const name = await askInput("重命名档案", "只影响显示名字。", "", "新名字");
      if (!name) return;
      try {
        await call("POST", "style", { action: "update", id: pid, name: name });
        await loadStyle();
        toast("已重命名", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-style-delete").addEventListener("click", async function () {
      const pid = $("style-profile").value;
      if (!pid) return;
      const yes = await askConfirm("删除档案", "删除后样本与提示词都会丢，确定吗？");
      if (!yes) return;
      try {
        await call("POST", "style", { action: "delete", id: pid });
        await loadStyle();
        toast("已删除", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("style-profile").addEventListener("change", async function () {
      try {
        await call("POST", "style", { action: "activate", id: $("style-profile").value });
        await loadStyle();
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-style-save").addEventListener("click", async function () {
      const pid = $("style-profile").value;
      if (!pid) { toast("先新建一个档案", "err"); return; }
      try {
        await call("POST", "style", {
          action: "update",
          id: pid,
          prompt: $("style-prompt").value,
          enabled: $("style-enabled").checked,
        });
        await loadStyle();
        toast("已保存", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("style-enabled").addEventListener("change", async function () {
      const pid = $("style-profile").value;
      if (!pid) return;
      try {
        await call("POST", "style", { action: "update", id: pid, enabled: $("style-enabled").checked });
        toast($("style-enabled").checked ? "已启用注入" : "已停用（不再注入）", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-style-distill").addEventListener("click", async function (ev) {
      const pid = $("style-profile").value;
      if (!pid) { toast("先新建一个档案", "err"); return; }
      const btn = ev.target;
      btn.disabled = true;
      btn.textContent = "提炼中…";
      try {
        const res = await callLong("style", { action: "distill", id: pid });
        $("style-prompt").value = res.prompt || "";
        await loadStyle();
        toast("提炼完成，已填入提示词（记得点保存）", "ok");
        if (res.ai_patterns && res.ai_patterns.length) {
          showBanner("这次提炼识别到的 AI 腔：" + res.ai_patterns.slice(0, 4).join("；"));
        }
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btn.disabled = false;
        btn.textContent = "提炼风格（消耗一次调用）";
      }
    });

    $("btn-style-ab").addEventListener("click", async function (ev) {
      const pid = $("style-profile").value;
      if (!pid) { toast("先新建一个档案", "err"); return; }
      const btn = ev.target;
      btn.disabled = true;
      btn.textContent = "对比生成中…（可能要 1~3 分钟）";
      const host = $("style-ab-result");
      host.innerHTML = "";
      host.appendChild(el("div", {
        class: "muted",
        text: "正在生成对比：每段文本会用「不注入风格」和「注入风格」各重写一次。请勿关闭页面…",
      }));
      try {
        const res = await callLong("style", { action: "ab_test", id: pid, count: 2 }, 600000);
        host.innerHTML = "";
        host.appendChild(el("div", {
          class: "prompt-title",
          text: "对比结果（共 " + res.total + " 段，由你自己判断哪版更好）" +
            (res.skipped ? "｜" + res.skipped + " 段有一侧没通过校验" : ""),
        }));
        (res.results || []).forEach(function (r, idx) {
          const block = el("div", { style: "margin:14px 0;padding:10px;border:1px solid var(--line);border-radius:8px" }, [
            el("div", { class: "muted", text: "原文（模型腔）：" }),
            el("div", { style: "white-space:pre-wrap;margin-bottom:6px", text: r.text || "" }),
            el("div", { style: "font-weight:600;color:var(--brand)", text: "A · 不注入风格提示词" }),
            el("div", { style: "white-space:pre-wrap;margin-bottom:4px", text: r.off || "" }),
            r.off_ok ? null : el("div", { class: "muted", style: "color:var(--danger)", text: r.off_note || "" }),
            el("div", { style: "font-weight:600;color:var(--brand);margin-top:6px", text: "B · 注入风格提示词" }),
            el("div", { style: "white-space:pre-wrap", text: r.on || "" }),
            r.on_ok ? null : el("div", { class: "muted", style: "color:var(--danger)", text: r.on_note || "" }),
          ]);
          host.appendChild(block);
        });
        host.scrollIntoView({ block: "nearest" });
        toast("对比已生成", "ok");
      } catch (err) {
        host.innerHTML = "";
        host.appendChild(el("div", {
          class: "muted",
          text: "生成对比失败：" + (err && err.message ? err.message : err) +
            "（如果等了很久，可能是模型太慢；可以把文本改短一点再试）",
        }));
        toast(err.message, "err");
      } finally {
        btn.disabled = false;
        btn.textContent = "对比重写效果（约 4 次调用）";
      }
    });

    $("btn-style-export").addEventListener("click", async function () {
      try {
        const data = await call("POST", "style", { action: "export" });
        downloadJson("风格档案.json", data.payload);
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-style-import").addEventListener("click", function () { $("style-file").click(); });

    $("style-file").addEventListener("change", function (ev) {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = async function () {
        try {
          const payload = JSON.parse(String(reader.result || "{}"));
          await call("POST", "style", { action: "import", data: payload });
          await loadStyle();
          toast("已导入", "ok");
        } catch (err) { toast(err.message, "err"); }
      };
      reader.readAsText(file);
      ev.target.value = "";
    });

    $("btn-archive-save").addEventListener("click", async function () {
      const name = await askInput(
        "导出当前设置到存档槽",
        "起个名字（留空则用当前时间命名）。会先查重：和已有手动/备份存档完全一致时不会重复保存。",
        "",
        "存档名称（可留空）"
      );
      if (!name) return;
      try {
        const res = await call("POST", "archives", { action: "save", name: name });
        if (res && res.duplicate) {
          toast("当前设置已在存档中重复：「" + res.duplicate_name + "」", "err");
          await loadArchives();
          return;
        }
        await loadArchives();
        toast("已保存「" + (res && res.slot ? res.slot.name : name) + "」", "ok");
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-archive-export").addEventListener("click", async function () {
      try {
        const data = await call("POST", "archives", { action: "export_current" });
        downloadJson("鱼言鱼语配置.json", data.payload);
      } catch (err) { toast(err.message, "err"); }
    });

    $("btn-archive-import").addEventListener("click", function () { $("archive-file").click(); });
    $("archive-file").addEventListener("change", function (ev) {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = async function () {
        try {
          const payload = JSON.parse(String(reader.result || "{}"));
          let res = await call("POST", "archives", { action: "import", data: payload });
          if (res && res.needs_backup_confirm) {
            const go = await askConfirm(
              "自动备份已达上限",
              "自动备份已经有 " + (res.backup_limit || 20) + " 份，再保存会丢掉最早的一份：" +
                "「" + res.oldest_backup + "」。\n\n继续吗？"
            );
            if (!go) { ev.target.value = ""; return; }
            res = await call("POST", "archives", { action: "import", data: payload, force_backup: true });
          }
          await loadState();
          await loadArchives();
          toast("已导入", "ok");
        } catch (err) { toast("导入失败：" + err.message, "err"); }
        ev.target.value = "";
      };
      reader.readAsText(file, "utf-8");
    });

    $("btn-save-settings").addEventListener("click", saveSettings);
    $("btn-preview").addEventListener("click", runPreview);
    $("btn-preview-fill").addEventListener("click", function () {
      $("preview-text").value = "这不是钱的问题，而是信任的问题。说白了就是不想干。希望这些对你有帮助。";
    });
    $("btn-logs-refresh").addEventListener("click", loadLogs);
    $("btn-logs-clear").addEventListener("click", async function () {
      const yes = await askConfirm("清空日志", "清空后观察日志不可恢复（不影响词库与设置）。");
      if (!yes) return;
      try {
        await call("POST", "logs", { action: "clear" });
        toast("已清空", "ok");
        loadLogs();
      } catch (err) { toast(err.message, "err"); }
    });
  }

  // ------------------------------------------------------------ 风格档案
  const STYLE_KIND_LABELS = {
    good_character: "贴合角色",
    good_funny: "够有趣",
    bad_ai: "太 AI 了",
    bad_offrole: "脱离角色",
  };

  async function loadStyle() {
    try {
      const data = await call("GET", "style");
      state.style = data;
      const profiles = data.profiles || [];
      const select = $("style-profile");
      select.innerHTML = "";
      profiles.forEach(function (p) {
        const opt = el("option", { value: p.id, text: p.name || p.id });
        if (data.summary && data.summary.active === p.id) opt.selected = true;
        select.appendChild(opt);
      });
      const active = data.active || {};
      $("style-prompt").value = active.prompt || "";
      $("style-enabled").checked = active.enabled === undefined ? true : !!active.enabled;
      const s = data.summary || {};
      $("style-meta").textContent =
        profiles.length + " 个档案｜样本 " + (s.samples || 0) + " 条（好 " + (s.good || 0) +
        " / 太AI " + ((s.counts && s.counts.bad_ai) || 0) + " / 脱离角色 " + ((s.counts && s.counts.bad_offrole) || 0) + "）" +
        (s.prompt_length ? "｜提示词 " + s.prompt_length + " 字" : "｜提示词为空（不注入）") +
        (s.distilled_at ? "｜上次提炼 " + s.distilled_at : "");
      renderStyleSamples(active);
    } catch (err) {
      toast("读取风格档案失败：" + err.message, "err");
    }
  }

  function renderStyleSamples(profile) {
    const host = $("style-samples");
    host.innerHTML = "";
    const samples = (profile && profile.samples) || [];
    $("style-sample-count").textContent = String(samples.length);
    if (!samples.length) {
      host.appendChild(el("div", { class: "muted", text: "还没有样本。去「观察日志」给几条回复点一下评价。" }));
      return;
    }
    const groups = {};
    samples.forEach(function (s) { (groups[s.kind] = groups[s.kind] || []).push(s); });
    Object.keys(STYLE_KIND_LABELS).forEach(function (kind) {
      const rows = groups[kind] || [];
      if (!rows.length) return;
      host.appendChild(el("div", { class: "prompt-title", style: "margin-top:12px", text: STYLE_KIND_LABELS[kind] + "（" + rows.length + "）" }));
      rows.forEach(function (row) {
        host.appendChild(el("div", { class: "row", style: "gap:8px;align-items:flex-start;margin:6px 0" }, [
          el("div", { style: "flex:1 1 auto;font-size:13px;white-space:pre-wrap", text: row.text }),
          row.note ? el("div", { class: "muted", style: "flex:0 1 160px;font-size:12px", text: "备注：" + row.note }) : null,
          el("button", {
            class: "small danger", text: "删除",
            onclick: async function () {
              try {
                await call("POST", "style", { action: "remove_sample", id: profile.id, sample_id: row.id });
                await loadStyle();
              } catch (err) { toast(err.message, "err"); }
            },
          }),
        ]));
      });
    });
  }

  async function markStyle(text, kind) {
    const pid = ($("style-profile") || {}).value;
    if (!pid) { toast("先在「风格」页新建一个档案", "err"); return; }
    const note = (kind === "good_character" || kind === "good_funny")
      ? ""
      : (window.prompt("哪里不对？（可留空）", "") || "");
    try {
      const res = await call("POST", "style", { action: "add_sample", id: pid, kind: kind, text: text, note: note, source: "log" });
      toast("已记录：" + (STYLE_KIND_LABELS[kind] || kind) + (res.sample ? "（共 " + (res.summary.samples || 0) + " 条样本）" : ""), "ok");
    } catch (err) { toast(err.message, "err"); }
  }

  function styleButtons(text) {
    return el("div", { class: "row", style: "gap:6px;margin-top:6px" }, [
      el("button", { class: "small ghost", text: "👍 贴合角色", onclick: function () { markStyle(text, "good_character"); } }),
      el("button", { class: "small ghost", text: "👍 够有趣", onclick: function () { markStyle(text, "good_funny"); } }),
      el("button", { class: "small danger", text: "👎 太 AI 了", onclick: function () { markStyle(text, "bad_ai"); } }),
      el("button", { class: "small danger", text: "👎 脱离角色", onclick: function () { markStyle(text, "bad_offrole"); } }),
    ]);
  }

  // ------------------------------------------------------------ 启动
  async function boot() {
    try {
      bindEvents();
    } catch (err) {
      showBanner("面板初始化失败：" + (err && err.message ? err.message : err));
      return;
    }
    if (IN_IFRAME && !Bridge) {
      toast("插件页桥没有加载成功，改走同源直连试试。", "err");
    }
    try {
      await loadState();
      const initial = (window.location.hash || "").replace("#", "");
      if (initial) activateTab(initial);
    } catch (err) {
      const message = "读取面板数据失败：" + (err && err.message ? err.message : err);
      showBanner(message + "（可试试直接打开 /api/v1/plugins/extensions/插件名/panel）");
      toast(message, "err");
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  // 切回这个窗口时拉一次最新词库，避免面板停在旧数据上（比如词库刚被脚本改过）
  let focusTimer = null;
  let resizeTimer = null;
  window.addEventListener("resize", function () {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () {
      if (document.getElementById("view-stats") && document.getElementById("view-stats").classList.contains("active")) {
        loadStats();
      }
    }, 200);
  });

  window.addEventListener("focus", function () {
    if (focusTimer) clearTimeout(focusTimer);
    focusTimer = setTimeout(function () {
      if (state.lexicons && state.currentLib) {
        refreshLexicons().catch(function () { /* 拉不到就保持现状 */ });
      }
    }, 400);
  });
})();
