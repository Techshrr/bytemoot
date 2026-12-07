(function () {
  "use strict";

  var THEME_KEY = "bm-theme";
  var LEGACY_THEME_KEY = "bytemoot-theme";
  var root = document.documentElement;
  var themeBtn = document.querySelector("[data-console-theme]");

  function applyTheme(mode) {
    if (mode === "light" || mode === "dark") {
      root.setAttribute("data-theme", mode);
    } else {
      root.removeAttribute("data-theme");
      mode = "auto";
    }
    if (themeBtn) {
      var label =
        mode === "dark" ? "主题：深色（点击切为浅色）"
        : mode === "light" ? "主题：浅色（点击跟随系统）"
        : "主题：跟随系统（点击切为深色）";
      themeBtn.setAttribute("aria-label", label);
      themeBtn.setAttribute("title", label);
      themeBtn.setAttribute("data-theme-mode", mode);
      var useEl = themeBtn.querySelector("use");
      if (useEl) {
        var href = useEl.getAttribute("href") || "";
        var prefix = href.split("#")[0];
        var iconName = mode === "dark" ? "moon" : mode === "light" ? "sun" : "monitor";
        if (prefix) {
          useEl.setAttribute("href", prefix + "#i-" + iconName);
        }
      }
    }
  }

  try {
    var savedTheme = localStorage.getItem(THEME_KEY);
    if (!savedTheme) {
      savedTheme = localStorage.getItem(LEGACY_THEME_KEY);
      if (savedTheme) localStorage.setItem(THEME_KEY, savedTheme);
    }
    applyTheme(savedTheme || "auto");
  } catch (e) {
    applyTheme("auto");
  }

  if (themeBtn) {
    themeBtn.addEventListener("click", function () {
      var cur = root.getAttribute("data-theme") || "auto";
      var next = cur === "auto" ? "dark" : cur === "dark" ? "light" : "auto";
      try {
        localStorage.setItem(THEME_KEY, next);
      } catch (e) {}
      applyTheme(next);
    });
  }

  var sidebar = document.getElementById("console-sidebar");
  var menuBtn = document.querySelector("[data-console-menu]");
  if (sidebar && menuBtn) {
    menuBtn.addEventListener("click", function () {
      var isOpen = sidebar.classList.toggle("is-open");
      menuBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
    });
    document.addEventListener("click", function (ev) {
      if (
        sidebar.classList.contains("is-open") &&
        !sidebar.contains(ev.target) &&
        !menuBtn.contains(ev.target)
      ) {
        sidebar.classList.remove("is-open");
        menuBtn.setAttribute("aria-expanded", "false");
      }
    });
  }

  var selectAll = document.querySelector("[data-select-all]");
  if (selectAll) {
    selectAll.addEventListener("change", function () {
      document.querySelectorAll("[data-row-check]").forEach(function (box) {
        box.checked = selectAll.checked;
      });
    });
  }

  document.querySelectorAll("[data-confirm]").forEach(function (btn) {
    btn.addEventListener("click", function (ev) {
      if (btn.dataset.confirmed === "1") {
        btn.dataset.confirmed = "0";
        return;
      }
      ev.preventDefault();
      var msg = btn.dataset.confirm || "确认执行此敏感管理操作？";
      var dlg = document.getElementById("console-confirm-dialog");
      if (!dlg) {
        dlg = document.createElement("dialog");
        dlg.id = "console-confirm-dialog";
        dlg.className = "c-dialog";
        dlg.innerHTML =
          '<div class="c-dialog-head">敏感操作确认</div>' +
          '<div class="c-dialog-body"><p id="c-dialog-msg"></p></div>' +
          '<div class="c-dialog-foot">' +
          '<button type="button" class="c-btn c-btn-sec c-btn-sm" data-c-cancel>取消</button>' +
          '<button type="button" class="c-btn c-btn-sm" data-c-ok>确认执行</button>' +
          "</div>";
        dlg.addEventListener("click", function (e) {
          if (e.target === dlg && dlg.open) dlg.close();
        });
        document.body.appendChild(dlg);
      }
      dlg.querySelector("#c-dialog-msg").textContent = msg;
      var okBtn = dlg.querySelector("[data-c-ok]");
      okBtn.classList.toggle("c-btn-danger", btn.classList.contains("c-btn-danger"));
      okBtn.onclick = function () {
        dlg.close();
        btn.dataset.confirmed = "1";
        btn.click();
      };
      dlg.querySelector("[data-c-cancel]").onclick = function () {
        dlg.close();
      };
      if (typeof dlg.showModal === "function") {
        dlg.showModal();
      }
    });
  });

  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (ev) {
      var submitter = (ev && ev.submitter) || document.activeElement;
      if (submitter && submitter.tagName === "BUTTON" && submitter.type === "submit") {
        submitter.setAttribute("aria-busy", "true");
      }
    });
  });
})();
