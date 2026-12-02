(function () {
  "use strict";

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
