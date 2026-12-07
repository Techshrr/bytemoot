(function () {
  "use strict";

  const THEME_STORAGE_KEY = "bm-theme";
  const ANN_STORAGE_KEY = "bm-ann-seen";
  const THEME_CYCLE = ["", "dark", "light"];
  const THEME_LABELS = {
    "": "切换主题（当前：跟随系统）",
    dark: "切换主题（当前：深色护眼）",
    light: "切换主题（当前：浅色纸感）",
  };

  function getSpriteBaseUrl() {
    if (document.documentElement.dataset.iconSprite) {
      return document.documentElement.dataset.iconSprite;
    }
    const existing = document.querySelector("svg.icon use");
    if (existing) {
      const href = existing.getAttribute("href") || "";
      const hashIdx = href.indexOf("#");
      if (hashIdx > 0) {
        return href.slice(0, hashIdx);
      }
    }
    return "/static/web/icons.svg";
  }

  function createIconEl(name, size) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("width", String(size || 14));
    svg.setAttribute("height", String(size || 14));
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", getSpriteBaseUrl() + "#i-" + name);
    svg.appendChild(use);
    return svg;
  }

  function setButtonIconAndText(btn, iconName, text, size) {
    btn.replaceChildren();
    btn.appendChild(createIconEl(iconName, size || 13));
    const span = document.createElement("span");
    span.textContent = text;
    btn.appendChild(span);
  }

  function applyTheme(mode) {
    const root = document.documentElement;
    if (mode === "dark" || mode === "light") {
      root.setAttribute("data-theme", mode);
    } else {
      root.removeAttribute("data-theme");
    }
    const label = THEME_LABELS[mode] || THEME_LABELS[""];
    document.querySelectorAll("[data-theme-toggle]").forEach((toggle) => {
      toggle.hidden = false;
      toggle.dataset.themeMode = mode || "auto";
      toggle.setAttribute("title", label);
      toggle.setAttribute("aria-label", label);
    });
  }

  function initThemeToggle() {
    let saved = "";
    try {
      const value = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (value === "dark" || value === "light") {
        saved = value;
      }
    } catch {
      saved = "";
    }
    applyTheme(saved);
  }

  function extractLanguageLabel(codeEl) {
    if (!codeEl) {
      return "TEXT";
    }
    for (const cls of codeEl.classList) {
      if (cls.startsWith("language-") && cls.length > 9) {
        return cls.slice(9).toUpperCase();
      }
    }
    return "CODE";
  }

  // Zero-innerHTML deterministic DOM syntax highlighter compliant with strict CSP.
  const HASH_COMMENT_LANGS = new Set([
    "BASH", "SH", "SHELL", "ZSH", "PYTHON", "PY", "YAML", "YML", "TOML", "CONF", "NGINX", "INI",
  ]);
  const BASE_TOKEN_PATTERN = [
    "(\\/\\/[^\\n]*)",
    "(\"[^\"\\n]{0,240}\"|'[^'\\n]{0,240}')",
    "(https?:\\/\\/[^\\s'\"`<>]+)",
    "(\\|[^\\n]*\\|)",
    "\\b(SELECT|FROM|WHERE|JOIN|LEFT|ORDER|BY|LIMIT|GROUP|INSERT|INTO|UPDATE|DELETE|CREATE|ALTER|INDEX|AND|OR|NOT|NULL|TRUE|FALSE|def|class|return|import|export|if|then|else|elif|fi|for|while|do|done|case|esac|function|local|sudo|curl|wget|docker|compose|python3?|bash|sh|apt-get|systemctl|nginx|server|location|proxy_pass|proxy_set_header|listen|root|try_files)\\b",
    "(\\b\\d+(?:\\.\\d+)?(?:\\s?(?:MB\\/s|GB\\/s|KB\\/s|MiB|GiB|KiB|IOPS|Mbps|Gbps|ms|us|s|%|k|MHz|GHz|cores?))?\\b)",
    "([A-Za-z_][A-Za-z0-9_ .-]{1,32}(?=\\s*:))",
  ];
  const TOKEN_REGEX_NO_HASH = new RegExp(BASE_TOKEN_PATTERN.join("|"), "g");
  const TOKEN_REGEX_WITH_HASH = new RegExp(["(#[^\\n]*)", ...BASE_TOKEN_PATTERN].join("|"), "g");

  function classifyMatch(m, withHash) {
    const offset = withHash ? 1 : 0;
    if (withHash && m[1]) return "tok-comment";
    if (m[1 + offset]) return "tok-comment";
    if (m[2 + offset] || m[3 + offset]) return "tok-string";
    if (m[4 + offset]) return "tok-table";
    if (m[5 + offset]) return "tok-keyword";
    if (m[6 + offset]) return "tok-number";
    if (m[7 + offset]) return "tok-key";
    return "";
  }

  function highlightLine(line, withHash) {
    const frag = document.createDocumentFragment();
    if (/^\s*[-=~+|]{4,}\s*$/.test(line)) {
      const ruleSpan = document.createElement("span");
      ruleSpan.className = "tok-comment";
      ruleSpan.textContent = line;
      frag.appendChild(ruleSpan);
      return frag;
    }
    const regex = withHash ? TOKEN_REGEX_WITH_HASH : TOKEN_REGEX_NO_HASH;
    regex.lastIndex = 0;
    let last = 0;
    let match;
    while ((match = regex.exec(line)) !== null) {
      if (match.index > last) {
        frag.appendChild(document.createTextNode(line.slice(last, match.index)));
      }
      const cls = classifyMatch(match, withHash);
      if (cls) {
        const span = document.createElement("span");
        span.className = cls;
        span.textContent = match[0];
        frag.appendChild(span);
      } else {
        frag.appendChild(document.createTextNode(match[0]));
      }
      last = regex.lastIndex;
    }
    if (last < line.length) {
      frag.appendChild(document.createTextNode(line.slice(last)));
    }
    return frag;
  }

  function highlightCodeElement(codeEl, rawText, lang) {
    if (!codeEl || !rawText || rawText.length > 60000) {
      return;
    }
    const withHash = HASH_COMMENT_LANGS.has((lang || "").toUpperCase());
    const frag = document.createDocumentFragment();
    const lines = rawText.split("\n");
    for (let i = 0; i < lines.length; i += 1) {
      if (i > 0) {
        frag.appendChild(document.createTextNode("\n"));
      }
      frag.appendChild(highlightLine(lines[i], withHash));
    }
    codeEl.textContent = "";
    codeEl.appendChild(frag);
  }

  async function copyToClipboard(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return;
    }
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.setAttribute("readonly", "");
    document.body.appendChild(helper);
    helper.select();
    const ok = document.execCommand("copy");
    helper.remove();
    if (!ok) {
      throw new Error("copy_failed");
    }
  }

  function enhanceCodeBlocks(root) {
    const scope = root || document;
    const blocks = scope.querySelectorAll(".prose pre");
    blocks.forEach((pre) => {
      if (pre.dataset.codeEnhanced === "1" || pre.closest(".code-block-shell")) {
        return;
      }
      pre.dataset.codeEnhanced = "1";
      const codeEl = pre.querySelector("code");
      const rawText = (codeEl ? codeEl.textContent : pre.textContent) || "";
      const lineCount = rawText.replace(/\n$/, "").split("\n").length;
      const lang = extractLanguageLabel(codeEl);

      if (codeEl) {
        highlightCodeElement(codeEl, rawText, lang);
      }

      const shell = document.createElement("div");
      shell.className = "code-block-shell";

      const header = document.createElement("div");
      header.className = "code-block-header";

      const meta = document.createElement("span");
      meta.textContent = lang + " · " + lineCount + " 行";

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "code-copy-btn icon-inline-btn";
      setButtonIconAndText(copyBtn, "copy", "复制", 12);
      copyBtn.addEventListener("click", async () => {
        try {
          await copyToClipboard(rawText);
          setButtonIconAndText(copyBtn, "check", "已复制", 12);
        } catch {
          setButtonIconAndText(copyBtn, "x", "复制失败", 12);
        }
        window.setTimeout(() => {
          setButtonIconAndText(copyBtn, "copy", "复制", 12);
        }, 1800);
      });

      header.appendChild(meta);
      header.appendChild(copyBtn);

      const bodyWrap = document.createElement("div");
      bodyWrap.className = "code-block-body";

      pre.parentNode.insertBefore(shell, pre);
      shell.appendChild(header);
      bodyWrap.appendChild(pre);
      shell.appendChild(bodyWrap);

      if (lineCount > 14) {
        pre.classList.add("code-block-pre", "is-collapsed");
        const foldBar = document.createElement("div");
        foldBar.className = "code-fold-bar is-overlay";
        const foldBtn = document.createElement("button");
        foldBtn.type = "button";
        foldBtn.className = "code-fold-btn icon-inline-btn";
        setButtonIconAndText(foldBtn, "chevron-down", "展开全部（" + lineCount + " 行）", 13);
        foldBtn.setAttribute("aria-expanded", "false");
        foldBtn.addEventListener("click", () => {
          const collapsed = pre.classList.toggle("is-collapsed");
          foldBar.classList.toggle("is-overlay", collapsed);
          foldBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
          if (collapsed) {
            setButtonIconAndText(foldBtn, "chevron-down", "展开全部（" + lineCount + " 行）", 13);
          } else {
            setButtonIconAndText(foldBtn, "chevron-up", "收起代码", 13);
          }
        });
        foldBar.appendChild(foldBtn);
        bodyWrap.appendChild(foldBar);
      }
    });
  }

  function initComposerToolbar() {
    document.querySelectorAll("[data-md-toolbar]").forEach((bar) => {
      bar.hidden = false;
    });
    document.querySelectorAll("[data-composer-form] textarea[name='body_md']").forEach((area) => {
      if (area.dataset.shortcutBound === "1") {
        return;
      }
      area.dataset.shortcutBound = "1";
      area.addEventListener("keydown", (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
          event.preventDefault();
          const form = area.closest("form");
          if (form) {
            form.requestSubmit();
          }
        }
      });
    });
  }

  function insertIntoTextarea(textarea, before, after, placeholder) {
    const start = textarea.selectionStart || 0;
    const end = textarea.selectionEnd || 0;
    const current = textarea.value;
    const selected = current.slice(start, end) || placeholder;
    const next = current.slice(0, start) + before + selected + after + current.slice(end);
    textarea.value = next;
    textarea.focus();
    const selStart = start + before.length;
    textarea.setSelectionRange(selStart, selStart + selected.length);
  }

  function flashTargetReply(targetId) {
    const el = document.getElementById(targetId);
    if (!el) {
      return;
    }
    el.classList.remove("is-target-flash");
    void el.offsetWidth;
    el.classList.add("is-target-flash");
    window.setTimeout(() => {
      el.classList.remove("is-target-flash");
    }, 1800);
  }

  function replaceElement(target, html) {
    const template = document.createElement("template");
    template.innerHTML = html.trim();
    const replacement = template.content.firstElementChild;
    if (!replacement) {
      target.remove();
      return;
    }
    target.replaceWith(replacement);
  }

  function showFormError(anchor, message) {
    const parent = anchor.parentElement || document.body;
    let banner = parent.querySelector("[data-hx-error]");
    if (!banner) {
      banner = document.createElement("span");
      banner.className = "status-banner is-error";
      banner.setAttribute("role", "alert");
      banner.setAttribute("data-hx-error", "true");
      anchor.insertAdjacentElement("afterend", banner);
    }
    banner.textContent = message;
  }

  function clearFormError(anchor) {
    const parent = anchor.parentElement;
    const banner = parent ? parent.querySelector("[data-hx-error]") : null;
    if (banner) {
      banner.remove();
    }
  }

  function initGlobalEnhancements() {
    const backTop = document.querySelector("[data-back-to-top]");
    if (backTop) {
      const updateBackTop = () => {
        backTop.hidden = window.scrollY < 260;
      };
      updateBackTop();
      window.addEventListener("scroll", updateBackTop, { passive: true });
      backTop.addEventListener("click", () => {
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    }
    const kindSelect = document.querySelector("[data-topic-compose-form] select[name='kind']");
    const lotteryPanel = document.querySelector("[data-lottery-panel]");
    const tradePanel = document.querySelector("[data-trade-panel]");
    if (kindSelect && (lotteryPanel || tradePanel)) {
      const syncComposePanels = () => {
        if (lotteryPanel && kindSelect.value === "LOTTERY") {
          lotteryPanel.open = true;
          const enableBox = lotteryPanel.querySelector("input[name='enable_lottery']");
          if (enableBox) {
            enableBox.checked = true;
          }
        }
        if (tradePanel) {
          const isTrade = ["TRADE_SELL", "TRADE_BUY", "TRADE_GROUP"].includes(kindSelect.value);
          tradePanel.open = isTrade;
        }
      };
      kindSelect.addEventListener("change", syncComposePanels);
      syncComposePanels();
    }

    const annBar = document.querySelector("[data-announcement-bar]");
    const annDialog = document.getElementById("site-announcement-dialog");
    if (annBar) {
      const barKey = annBar.dataset.announcementKey || "";
      try {
        if (barKey && window.localStorage.getItem(ANN_STORAGE_KEY) === barKey) {
          annBar.hidden = true;
        }
      } catch {
        // Ignore storage error.
      }
    }
    if (annDialog) {
      const annKey = annDialog.dataset.announcementKey || "";
      const autoOpen = annDialog.dataset.announcementAuto === "1";
      let seenKey = "";
      try {
        seenKey = window.localStorage.getItem(ANN_STORAGE_KEY) || "";
      } catch {
        seenKey = "";
      }
      if (autoOpen && annKey && seenKey !== annKey && typeof annDialog.showModal === "function") {
        try {
          annDialog.showModal();
        } catch {
          // Ignore modal blockers in headless or nested contexts.
        }
      }
      document.querySelectorAll("[data-open-announcement]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (typeof annDialog.showModal === "function") {
            annDialog.showModal();
          } else {
            annDialog.setAttribute("open", "open");
          }
        });
      });
      document.querySelectorAll("[data-close-announcement]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (typeof annDialog.close === "function") {
            annDialog.close();
          } else {
            annDialog.removeAttribute("open");
          }
        });
      });
      document.querySelectorAll("[data-dismiss-announcement]").forEach((btn) => {
        btn.addEventListener("click", () => {
          try {
            if (annKey) {
              window.localStorage.setItem(ANN_STORAGE_KEY, annKey);
            }
          } catch {
            // Ignore storage restriction.
          }
          if (annBar) {
            annBar.hidden = true;
          }
          if (typeof annDialog.close === "function") {
            annDialog.close();
          } else {
            annDialog.removeAttribute("open");
          }
        });
      });
      annDialog.addEventListener("click", (event) => {
        if (event.target === annDialog && typeof annDialog.close === "function") {
          annDialog.close();
        }
      });
    }

    const calcBox = document.querySelector("[data-escrow-calc]");
    if (calcBox) {
      const amtInput = calcBox.querySelector("[data-calc-amount]");
      const lvlSelect = calcBox.querySelector("[data-calc-level]");
      const drumBox = calcBox.querySelector("[data-calc-drumsticks]");
      const output = calcBox.querySelector("[data-calc-output]");
      const updateCalc = () => {
        if (!amtInput || !lvlSelect || !output) return;
        const yuan = Number(amtInput.value || 0);
        if (!Number.isFinite(yuan) || yuan < 1) {
          output.textContent = "请输入不小于 ¥1 的金额";
          return;
        }
        const cents = Math.round(yuan * 100);
        let tier = "小额普惠档";
        let base = 500;
        if (cents >= 1000000) {
          tier = "超大额封顶档";
          base = Math.max(18000, Math.min(30000, Math.round(cents * 0.015)));
        } else if (cents >= 200000) {
          tier = "大额优享档";
          base = Math.max(5000, Math.min(18000, Math.round(cents * 0.02)));
        } else if (cents >= 20000) {
          tier = "常规标准档";
          base = Math.max(600, Math.min(5000, Math.round(cents * 0.025)));
        }
        const lvl = Number(lvlSelect.value || 0);
        const mult = lvl >= 5 ? 80 : lvl >= 3 ? 90 : 100;
        const afterLvl = Math.round((base * mult) / 100);
        const drumOff = drumBox && drumBox.checked ? Math.min(afterLvl, 500) : 0;
        const finalCents = Math.max(0, afterLvl - drumOff);
        const discText = mult === 100 ? "无等级折扣" : "享 " + (mult / 10) + " 折";
        const drumText = drumOff > 0 ? " + 鸡腿抵扣 ¥" + (drumOff / 100).toFixed(2) : "";
        output.textContent =
          "预估手续费：¥" + (finalCents / 100).toFixed(2) + "（" + tier + " · " + discText + drumText + "）";
      };
      [amtInput, lvlSelect, drumBox].forEach((el) => {
        if (el) el.addEventListener("input", updateCalc);
        if (el) el.addEventListener("change", updateCalc);
      });
      updateCalc();
    }

    document.querySelectorAll("button[data-confirm-dialog], a[data-confirm-dialog]").forEach((trigger) => {
      if (trigger.dataset.confirmBound === "1") return;
      trigger.dataset.confirmBound = "1";
      trigger.addEventListener("click", (event) => {
        if (trigger.dataset.confirmBypass === "1") {
          trigger.dataset.confirmBypass = "0";
          return;
        }
        event.preventDefault();
        const msg = trigger.dataset.confirmDialog || "确认继续执行此操作？";
        let dlg = document.getElementById("bm-confirm-dialog");
        if (!dlg) {
          dlg = document.createElement("dialog");
          dlg.id = "bm-confirm-dialog";
          dlg.className = "bm-dialog";
          dlg.innerHTML =
            '<div class="announcement-dialog-head"><h2 class="confirm-dialog-title">操作确认</h2></div>' +
            '<div class="confirm-dialog-body"><p id="bm-confirm-msg" class="confirm-dialog-msg"></p></div>' +
            '<div class="confirm-dialog-foot">' +
            '<button type="button" class="btn-secondary btn-sm" data-confirm-cancel>取消</button>' +
            '<button type="button" class="btn-sm" data-confirm-ok>确认执行</button>' +
            "</div>";
          dlg.addEventListener("click", (e) => {
            if (e.target === dlg && typeof dlg.close === "function" && dlg.open) dlg.close();
          });
          document.body.appendChild(dlg);
        }
        const msgNode = dlg.querySelector("#bm-confirm-msg");
        if (msgNode) msgNode.textContent = msg;
        const okBtn = dlg.querySelector("[data-confirm-ok]");
        const cancelBtn = dlg.querySelector("[data-confirm-cancel]");
        okBtn.classList.toggle(
          "btn-danger",
          trigger.classList.contains("btn-danger") || trigger.dataset.confirmDanger === "1",
        );
        const cleanup = () => {
          if (typeof dlg.close === "function" && dlg.open) dlg.close();
        };
        okBtn.onclick = () => {
          cleanup();
          trigger.dataset.confirmBypass = "1";
          trigger.click();
        };
        cancelBtn.onclick = cleanup;
        if (typeof dlg.showModal === "function") {
          dlg.showModal();
        }
      });
    });
  }

  document.addEventListener("keydown", (event) => {
    const target = event.target;
    const isInput =
      target instanceof HTMLInputElement ||
      target instanceof HTMLTextAreaElement ||
      target instanceof HTMLSelectElement ||
      (target instanceof HTMLElement && target.isContentEditable);
    const isCmdK = (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k";
    const isSlash = !isInput && !event.ctrlKey && !event.metaKey && !event.altKey && event.key === "/";
    if (isCmdK || isSlash) {
      const searchInput = document.querySelector("[data-global-search]");
      if (searchInput instanceof HTMLInputElement) {
        event.preventDefault();
        searchInput.focus();
        searchInput.select();
      }
    }
  });

  initThemeToggle();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initThemeToggle();
      enhanceCodeBlocks(document);
      initComposerToolbar();
      initGlobalEnhancements();
    });
  } else {
    enhanceCodeBlocks(document);
    initComposerToolbar();
    initGlobalEnhancements();
  }

  document.addEventListener("submit", async function (event) {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.dataset.hxTarget) {
      return;
    }
    event.preventDefault();
    const target = document.getElementById(form.dataset.hxTarget);
    if (!target) {
      form.submit();
      return;
    }
    clearFormError(target);
    const submitter = event.submitter;
    const body = new FormData(form);
    if (submitter && submitter.name) {
      body.set(submitter.name, submitter.value);
    }
    const tokenInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
    const csrfToken = tokenInput ? tokenInput.value : "";
    const buttons = form.querySelectorAll("button, input[type=submit]");
    buttons.forEach((btn) => { btn.disabled = true; });
    try {
      const actionUrl = form.getAttribute("action") || window.location.href;
      const response = await fetch(actionUrl, {
        method: "POST",
        body,
        credentials: "same-origin",
        headers: {
          "HX-Request": "true",
          "X-CSRFToken": csrfToken,
        },
      });
      const redirectTo = response.headers.get("HX-Redirect");
      if (redirectTo && redirectTo.startsWith("/") && !redirectTo.startsWith("//")) {
        window.location.assign(redirectTo);
        return;
      }
      if (response.ok) {
        const html = await response.text();
        if (form.dataset.hxSwap === "remove") {
          target.remove();
        } else {
          replaceElement(target, html);
        }
        return;
      }
      const errMsg = response.status === 429
        ? "操作过于频繁，请稍后再试。"
        : "操作暂时失败，请刷新页面后重试。";
      showFormError(target, errMsg);
      buttons.forEach((btn) => { btn.disabled = false; });
    } catch {
      showFormError(target, "网络连接异常，请稍后再试。");
      buttons.forEach((btn) => { btn.disabled = false; });
    }
  });

  document.addEventListener("click", async function (event) {
    const themeToggle = event.target.closest("[data-theme-toggle]");
    if (themeToggle) {
      const current = document.documentElement.getAttribute("data-theme") || "";
      const idx = THEME_CYCLE.indexOf(current);
      const next = THEME_CYCLE[(idx + 1) % THEME_CYCLE.length];
      try {
        if (next) {
          window.localStorage.setItem(THEME_STORAGE_KEY, next);
        } else {
          window.localStorage.removeItem(THEME_STORAGE_KEY);
        }
      } catch {
        // Ignore storage errors under restricted privacy modes.
      }
      applyTheme(next);
      return;
    }

    const jumpLink = event.target.closest("[data-jump-reply]");
    if (jumpLink) {
      flashTargetReply(jumpLink.dataset.jumpReply);
    }

    const mdWrapBtn = event.target.closest("[data-md-wrap]");
    if (mdWrapBtn) {
      const area = document.querySelector("[data-composer-form] textarea[name='body_md']");
      if (area) {
        const marker = mdWrapBtn.dataset.mdWrap;
        insertIntoTextarea(area, marker, marker, mdWrapBtn.dataset.mdPlaceholder || "文本");
      }
      return;
    }

    const mdBlockBtn = event.target.closest("[data-md-block]");
    if (mdBlockBtn) {
      const area = document.querySelector("[data-composer-form] textarea[name='body_md']");
      if (area) {
        const lang = mdBlockBtn.dataset.mdBlock || "bash";
        insertIntoTextarea(area, "\n```" + lang + "\n", "\n```\n", "# 在此处粘贴命令或输出");
      }
      return;
    }

    const mdPrefixBtn = event.target.closest("[data-md-prefix]");
    if (mdPrefixBtn) {
      const area = document.querySelector("[data-composer-form] textarea[name='body_md']");
      if (area) {
        insertIntoTextarea(area, "\n" + mdPrefixBtn.dataset.mdPrefix, "\n", "引用内容");
      }
      return;
    }

    const quoteButton = event.target.closest("[data-reply-to-id]");
    if (quoteButton) {
      const replyId = quoteButton.dataset.replyToId;
      const floor = quoteButton.dataset.replyFloor || "";
      const input = document.getElementById("id_reply_to_id");
      const banner = document.getElementById("reply-quote-banner");
      const label = document.getElementById("reply-quote-label");
      const textarea = document.getElementById("id_body_md");
      if (input) {
        input.value = replyId;
      }
      if (banner && label) {
        label.textContent = "正在引用 #" + floor + " 楼";
        banner.hidden = false;
      }
      if (textarea) {
        textarea.focus();
      }
      return;
    }

    const clearQuote = event.target.closest("[data-clear-reply-quote]");
    if (clearQuote) {
      const input = document.getElementById("id_reply_to_id");
      const banner = document.getElementById("reply-quote-banner");
      if (input) {
        input.value = "";
      }
      if (banner) {
        banner.hidden = true;
      }
      return;
    }

    const lotteryFillBtn = event.target.closest("[data-lottery-fill]");
    if (lotteryFillBtn) {
      const kw = lotteryFillBtn.dataset.lotteryFill || "";
      const area = document.querySelector("[data-composer-form] textarea[name='body_md']");
      if (area) {
        if (kw && !area.value.includes(kw)) {
          area.value = area.value ? area.value + "\n" + kw : kw;
        }
        area.scrollIntoView({ behavior: "smooth", block: "center" });
        area.focus();
      }
      return;
    }

    const previewButton = event.target.closest("[data-preview-url]");
    if (previewButton) {
      const form = previewButton.closest("form");
      const output = document.getElementById(previewButton.dataset.previewTarget || "");
      const textarea = form ? form.querySelector('textarea[name="body_md"]') : null;
      const tokenInput = form ? form.querySelector('input[name="csrfmiddlewaretoken"]') : null;
      if (!form || !output || !textarea || !tokenInput) {
        return;
      }
      previewButton.disabled = true;
      output.hidden = false;
      output.textContent = "正在生成预览…";
      const body = new FormData();
      body.set("csrfmiddlewaretoken", tokenInput.value);
      body.set("body_md", textarea.value);
      try {
        const response = await fetch(previewButton.dataset.previewUrl, {
          method: "POST",
          body,
          credentials: "same-origin",
          headers: {
            "HX-Request": "true",
            "X-CSRFToken": tokenInput.value,
          },
        });
        const redirectTo = response.headers.get("HX-Redirect");
        if (redirectTo && redirectTo.startsWith("/") && !redirectTo.startsWith("//")) {
          window.location.assign(redirectTo);
          return;
        }
        const allowedStatus = [200, 400, 429, 503].includes(response.status);
        const contentType = response.headers.get("Content-Type") || "";
        const payload = await response.text();
        if (allowedStatus && contentType.includes("text/html") && !payload.includes("<!doctype")) {
          output.innerHTML = payload;
          enhanceCodeBlocks(output);
        } else {
          output.textContent = "预览暂时不可用，请直接提交或稍后再试。";
        }
      } catch {
        output.textContent = "预览暂时不可用，请直接提交或稍后再试。";
      } finally {
        previewButton.disabled = false;
      }
    }
  });
})();
