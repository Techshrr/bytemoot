(function () {
  "use strict";

  const THEME_STORAGE_KEY = "bm-theme";
  const THEME_CYCLE = ["", "dark", "light"];
  const THEME_LABELS = {
    "": "主题: 自动",
    dark: "主题: 暗黑",
    light: "主题: 浅色",
  };

  function applyTheme(mode) {
    const root = document.documentElement;
    if (mode === "dark" || mode === "light") {
      root.setAttribute("data-theme", mode);
    } else {
      root.removeAttribute("data-theme");
    }
    const toggle = document.querySelector("[data-theme-toggle]");
    if (toggle) {
      toggle.hidden = false;
      toggle.textContent = THEME_LABELS[mode] || THEME_LABELS[""];
    }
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

      const shell = document.createElement("div");
      shell.className = "code-block-shell";

      const header = document.createElement("div");
      header.className = "code-block-header";

      const meta = document.createElement("span");
      meta.textContent = lang + " · " + lineCount + " 行";

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "code-copy-btn";
      copyBtn.textContent = "复制";
      copyBtn.addEventListener("click", async () => {
        try {
          await copyToClipboard(rawText);
          copyBtn.textContent = "已复制";
        } catch {
          copyBtn.textContent = "复制失败";
        }
        window.setTimeout(() => {
          copyBtn.textContent = "复制";
        }, 1800);
      });

      header.appendChild(meta);
      header.appendChild(copyBtn);

      pre.parentNode.insertBefore(shell, pre);
      shell.appendChild(header);
      shell.appendChild(pre);

      if (lineCount > 14) {
        pre.classList.add("code-block-pre", "is-collapsed");
        const foldBar = document.createElement("div");
        foldBar.className = "code-fold-bar";
        const foldBtn = document.createElement("button");
        foldBtn.type = "button";
        foldBtn.className = "code-fold-btn";
        foldBtn.textContent = "展开全部（" + lineCount + " 行）";
        foldBtn.setAttribute("aria-expanded", "false");
        foldBtn.addEventListener("click", () => {
          const collapsed = pre.classList.toggle("is-collapsed");
          foldBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
          foldBtn.textContent = collapsed ? "展开全部（" + lineCount + " 行）" : "收起代码";
        });
        foldBar.appendChild(foldBtn);
        shell.appendChild(foldBar);
      }
    });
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

  initThemeToggle();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initThemeToggle();
      enhanceCodeBlocks(document);
    });
  } else {
    enhanceCodeBlocks(document);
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
        label.textContent = "正在引用 #" + floor + " 楼（编号 " + replyId + "）";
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
