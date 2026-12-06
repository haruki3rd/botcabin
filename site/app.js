(function () {
  "use strict";
  document.documentElement.classList.add("js");
  var cfg = window.BOTCABIN || {};

  function setText(sel, value) {
    document.querySelectorAll(sel).forEach(function (el) {
      el.textContent = value;
    });
  }
  setText("[data-version]", cfg.version || "1.0.0");
  setText("[data-year]", String(new Date().getFullYear()));

  // External links come from config.js; empty values fall back safely.
  ["github", "releases", "docs", "security"].forEach(function (key) {
    var url = cfg[key];
    document.querySelectorAll('[data-link="' + key + '"]').forEach(function (el) {
      if (url) {
        el.setAttribute("href", url);
        el.setAttribute("rel", "noopener");
        el.removeAttribute("aria-disabled");
        el.classList.remove("is-disabled");
      } else {
        el.setAttribute("href", "#download");
        el.setAttribute("aria-disabled", "true");
        el.classList.add("is-disabled");
        if (el.classList.contains("btn")) {
          el.textContent = el.dataset.pending ||
            (document.documentElement.lang.indexOf("en") === 0
              ? "GitHub coming soon" : "GitHub Release 即将上线");
        }
      }
    });
  });

  // Recommend the build that matches the visitor's device. Only Windows is
  // shipping today; macOS/Linux are shown as planned rather than guessed.
  function detectPlatform() {
    var raw = "";
    try {
      raw = (navigator.userAgentData && navigator.userAgentData.platform) ||
        navigator.platform || "";
    } catch (e) {}
    raw = String(raw).toLowerCase();
    if (raw.indexOf("win") >= 0) return "win";
    if (raw.indexOf("mac") >= 0) return "mac";
    if (raw.indexOf("linux") >= 0 || raw.indexOf("x11") >= 0) return "linux";
    return "other";
  }

  var platform = detectPlatform();
  document.documentElement.setAttribute("data-os", platform);
  var osHint = document.querySelector("[data-os-hint]");
  var isEnglish = document.documentElement.lang.indexOf("en") === 0;
  var hints = isEnglish ? {
    win: "Windows detected: the Windows build is recommended.",
    mac: "macOS detected: the Windows build is available for now; macOS is in development.",
    linux: "Linux detected: the Windows build is available for now; Linux is in development.",
    other: "Windows is available now; macOS and Linux are in development."
  } : {
    win: "检测到 Windows：推荐下载 Windows 版。",
    mac: "检测到 macOS：当前可先用 Windows 版；macOS 版正在开发。",
    linux: "检测到 Linux：当前可先用 Windows 版；Linux 版正在开发。",
    other: "当前优先提供 Windows 版；macOS / Linux 正在开发。"
  };
  if (osHint) osHint.textContent = hints[platform] || hints.other;
  document.querySelectorAll("[data-platform]").forEach(function (card) {
    card.classList.toggle("is-detected",
      card.getAttribute("data-platform") === platform);
  });

  var toggle = document.querySelector(".nav-toggle");
  var links = document.querySelector(".nav-links");
  if (toggle && links) {
    toggle.addEventListener("click", function () {
      var open = links.classList.toggle("open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
    links.querySelectorAll("a").forEach(function (a) {
      a.addEventListener("click", function () {
        links.classList.remove("open");
        toggle.setAttribute("aria-expanded", "false");
      });
    });
  }

  if ("IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) {
          e.target.classList.add("in");
          io.unobserve(e.target);
        }
      });
    }, { threshold: 0.12 });
    document.querySelectorAll(".reveal").forEach(function (el) { io.observe(el); });
  } else {
    document.querySelectorAll(".reveal").forEach(function (el) { el.classList.add("in"); });
  }

  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var text = btn.getAttribute("data-copy") || "";
      var done = function () {
        var old = btn.textContent;
        btn.textContent = document.documentElement.lang.indexOf("en") === 0
          ? "Copied" : "已复制";
        setTimeout(function () { btn.textContent = old; }, 1600);
      };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(done).catch(function () {});
      } else {
        var ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand("copy"); done(); } catch (e) {}
        document.body.removeChild(ta);
      }
    });
  });

  // Small, honest release-status hint when download URLs are not configured yet.
  var note = document.querySelector("[data-release-note]");
  if (note && !cfg.releases) {
    note.hidden = false;
  }
})();
