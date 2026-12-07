(function () {
  function $(id) { return document.getElementById(id); }

  function isOpen() {
    var panel = $("ac-chat-panel");
    return panel && !panel.hidden;
  }

  function ensureFrame() {
    var panel = $("ac-chat-panel");
    if (panel.querySelector("iframe.ac-chat-frame")) return;
    var frame = document.createElement("iframe");
    frame.className = "ac-chat-frame";
    frame.title = "AI 客服";
    frame.src = "/?embed=1";
    panel.appendChild(frame);
  }

  function openPanel() {
    var panel = $("ac-chat-panel");
    var launcher = $("ac-chat-open");
    var close = $("ac-chat-close");
    if (!panel || !launcher || !close) return;
    panel.hidden = false;
    launcher.setAttribute("aria-expanded", "true");
    ensureFrame();
    close.focus();
  }

  function closePanel() {
    var panel = $("ac-chat-panel");
    var launcher = $("ac-chat-open");
    if (!panel || !launcher) return;
    if (panel.hidden) return;
    panel.hidden = true;
    launcher.setAttribute("aria-expanded", "false");
    launcher.focus();
  }

  function togglePanel() {
    if (isOpen()) closePanel();
    else openPanel();
  }

  function build() {
    if ($("ac-chat-open")) return;
    var body = document.body;
    if (!body) return;

    var launcher = document.createElement("button");
    launcher.id = "ac-chat-open";
    launcher.className = "ac-chat-launcher";
    launcher.type = "button";
    launcher.setAttribute("aria-controls", "ac-chat-panel");
    launcher.setAttribute("aria-expanded", "false");
    launcher.textContent = "詢問 AI 客服";

    var panel = document.createElement("div");
    panel.id = "ac-chat-panel";
    panel.className = "ac-chat-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "AI 客服");
    panel.hidden = true;

    var header = document.createElement("div");
    header.className = "ac-chat-header";

    var title = document.createElement("span");
    title.className = "ac-chat-title";
    title.textContent = "AI 客服（目前支援冷氣）";

    var close = document.createElement("button");
    close.id = "ac-chat-close";
    close.className = "ac-chat-close";
    close.type = "button";
    close.textContent = "關閉";

    header.appendChild(title);
    header.appendChild(close);
    panel.appendChild(header);
    body.appendChild(launcher);
    body.appendChild(panel);

    launcher.addEventListener("click", function () { togglePanel(); });
    close.addEventListener("click", function () { closePanel(); });
  }

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || typeof target.closest !== "function") return;
    if (target.closest("[data-ac-open]")) {
      event.preventDefault();
      openPanel();
    }
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") closePanel();
  });

  if (document.body) build();
  else document.addEventListener("DOMContentLoaded", build);
})();
