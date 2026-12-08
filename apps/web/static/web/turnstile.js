(function () {
  var widgets = [];

  function resolveWidgetTheme() {
    var attr = document.documentElement.getAttribute("data-theme");
    if (attr === "dark" || attr === "light") return attr;
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
      return "dark";
    }
    return "light";
  }

  function renderTurnstileWidgets() {
    if (!window.turnstile || typeof window.turnstile.render !== "function") return;
    var nodes = document.querySelectorAll("[data-turnstile-widget]");
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      if (el.getAttribute("data-turnstile-rendered") === "1") continue;
      var sitekey = el.getAttribute("data-sitekey");
      if (!sitekey) continue;
      var wid = window.turnstile.render(el, {
        sitekey: sitekey,
        action: el.getAttribute("data-action") || "submit",
        theme: resolveWidgetTheme(),
      });
      el.setAttribute("data-turnstile-rendered", "1");
      widgets.push({ el: el, id: wid });
    }
  }

  function pollUntilReady(tries) {
    if (window.turnstile && typeof window.turnstile.render === "function") {
      renderTurnstileWidgets();
      return;
    }
    if (tries > 40) return;
    window.setTimeout(function () {
      pollUntilReady(tries + 1);
    }, 150);
  }

  document.addEventListener("DOMContentLoaded", function () {
    pollUntilReady(0);
    var sendBtns = document.querySelectorAll("[data-otp-send]");
    for (var i = 0; i < sendBtns.length; i++) {
      sendBtns[i].addEventListener("click", function () {
        if (!window.turnstile || typeof window.turnstile.reset !== "function") return;
        window.setTimeout(function () {
          for (var j = 0; j < widgets.length; j++) {
            try {
              window.turnstile.reset(widgets[j].id);
            } catch (e) {}
          }
        }, 600);
      });
    }
  });
})();
