// Homepage-only interactive behaviors (zero external dependencies)
(function () {
  var REDUCED_MOTION = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function detectOS() {
    var platform = (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "";
    var ua = navigator.userAgent || "";
    var p = (platform + " " + ua).toLowerCase();
    if (p.indexOf("win") !== -1) return { id: "windows", label: "Windows", asset: "Windows.*Setup\\.exe$" };
    if (p.indexOf("mac") !== -1) return { id: "macos", label: "macOS", asset: "macOS.*\\.dmg$" };
    if (p.indexOf("android") === -1 && p.indexOf("linux") !== -1) return { id: "linux", label: "Linux", asset: "\\.AppImage$" };
    return null;
  }

  function initOSHighlight() {
    var os = detectOS();
    if (!os) return;
    var heroDl = document.querySelector("[data-igg-hero-dl]");
    if (heroDl) {
      var label = heroDl.querySelector("[data-igg-hero-dl-label]");
      if (label) label.textContent = "Download for " + os.label;
      heroDl.dataset.preferredAsset = os.asset;
      if (typeof window.iggApplyHeroAsset === "function") {
        window.iggApplyHeroAsset();
      }
    }
    var card = document.querySelector("[data-igg-dl-card='" + os.id + "']");
    if (card) {
      card.classList.add("igg-dl-card--recommended");
      var badge = card.querySelector("[data-igg-dl-badge]");
      if (badge) badge.hidden = false;
    }
  }

  function initTablist(listSelector, onSelect) {
    document.querySelectorAll(listSelector).forEach(function (tablist) {
      var tabs = Array.prototype.slice.call(tablist.querySelectorAll("[role='tab']"));
      function activate(tab) {
        tabs.forEach(function (t) {
          var selected = t === tab;
          t.setAttribute("aria-selected", selected ? "true" : "false");
          t.setAttribute("tabindex", selected ? "0" : "-1");
          var panelId = t.getAttribute("aria-controls");
          var panel = panelId && document.getElementById(panelId);
          if (panel) panel.hidden = !selected;
        });
        if (onSelect) onSelect(tab);
      }

      tabs.forEach(function (tab, idx) {
        tab.addEventListener("click", function () { activate(tab); });
        tab.addEventListener("keydown", function (e) {
          var next = null;
          if (e.key === "ArrowRight") next = tabs[(idx + 1) % tabs.length];
          else if (e.key === "ArrowLeft") next = tabs[(idx - 1 + tabs.length) % tabs.length];
          else if (e.key === "Home") next = tabs[0];
          else if (e.key === "End") next = tabs[tabs.length - 1];
          if (next) {
            e.preventDefault();
            next.focus();
            activate(next);
          }
        });
      });
    });
  }

  function initStageThemeToggle() {
    var btns = document.querySelectorAll("[data-igg-shot-theme]");
    var imgs = document.querySelectorAll("img[data-src-dark][data-src-light]");
    if (!btns.length || !imgs.length) return;

    function applyTheme(mode) {
      btns.forEach(function (b) {
        b.setAttribute("aria-pressed", b.dataset.iggShotTheme === mode ? "true" : "false");
      });
      imgs.forEach(function (img) {
        var next = mode === "light" ? img.dataset.srcLight : img.dataset.srcDark;
        if (next && img.getAttribute("src") !== next) img.setAttribute("src", next);
      });
    }

    btns.forEach(function (btn) {
      btn.addEventListener("click", function () { applyTheme(btn.dataset.iggShotTheme); });
    });

    function syncFromSiteScheme() {
      var siteScheme = document.body && document.body.getAttribute("data-md-color-scheme");
      applyTheme(siteScheme === "default" ? "light" : "dark");
    }

    // Follow initial site color scheme and subsequent palette toggles
    syncFromSiteScheme();
    if (document.body && typeof MutationObserver !== "undefined") {
      var mo = new MutationObserver(function (mutations) {
        for (var i = 0; i < mutations.length; i++) {
          if (mutations[i].attributeName === "data-md-color-scheme") {
            syncFromSiteScheme();
            break;
          }
        }
      });
      mo.observe(document.body, { attributes: true, attributeFilter: ["data-md-color-scheme"] });
    }
  }

  function initStageVideo() {
    var video = document.querySelector("[data-igg-demo-video]");
    if (!video) return;
    if (REDUCED_MOTION) {
      video.removeAttribute("autoplay");
      video.pause();
      return;
    }
    if ("IntersectionObserver" in window) {
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          var panel = video.closest(".igg-stage__panel");
          if (entry.isIntersecting && panel && !panel.hidden) {
            video.play().catch(function () {});
          } else {
            video.pause();
          }
        });
      }, { threshold: 0.25 });
      io.observe(video);
    }
  }

  function initCliSimulator() {
    var sim = document.querySelector("[data-igg-cli-sim]");
    if (!sim) return;
    var cmdEl = sim.querySelector("[data-igg-cli-cmd]");
    var envEl = sim.querySelector("[data-igg-cli-env]");
    var badgeEl = sim.querySelector("[data-igg-cli-badge]");
    var dryToggle = sim.querySelector("[data-igg-cli-dry]");
    var pauseToggle = sim.querySelector("[data-igg-cli-pause]");
    var chips = sim.querySelectorAll("[data-igg-cli-tab]");

    var modes = {
      "upload-folder": {
        cmd: "immich-go upload from-folder \\\n  --folder-as-album=FOLDER --manage-burst=StackKeepJPEG",
        arg: "/mnt/photos/2026-japan-trip",
        serverless: false,
        env: [
          "IMMICH_GO_UPLOAD_SERVER=https://photos.example.com",
          "IMMICH_GO_UPLOAD_API_KEY=********"
        ],
        adminEnv: "IMMICH_GO_UPLOAD_ADMIN_API_KEY=********"
      },
      "upload-gp": {
        cmd: "immich-go upload from-google-photos \\\n  --include-archived=false",
        arg: "~/Downloads/takeout-*.zip",
        serverless: false,
        env: [
          "IMMICH_GO_UPLOAD_SERVER=https://photos.example.com",
          "IMMICH_GO_UPLOAD_API_KEY=********"
        ],
        adminEnv: "IMMICH_GO_UPLOAD_ADMIN_API_KEY=********"
      },
      "archive-folder": {
        cmd: "immich-go archive from-folder \\\n  --write-to-folder=/mnt/archive/clean",
        arg: "/mnt/photos/unsorted",
        serverless: true,
        env: [],
        adminEnv: null
      },
      "stack": {
        cmd: "immich-go stack \\\n  --manage-raw-jpeg=StackCoverJPG --manage-burst=StackKeepJPEG",
        arg: "",
        serverless: false,
        env: [
          "IMMICH_GO_STACK_SERVER=https://photos.example.com",
          "IMMICH_GO_STACK_API_KEY=********"
        ],
        adminEnv: "IMMICH_GO_STACK_ADMIN_API_KEY=********"
      }
    };

    var current = "upload-folder";
    function render() {
      var m = modes[current];
      var cmd = m.cmd;
      if (dryToggle && dryToggle.checked) cmd += " \\\n  --dry-run";
      if (pauseToggle && !m.serverless) {
        cmd += pauseToggle.checked ? " \\\n  --pause-immich-jobs" : " \\\n  --pause-immich-jobs=false";
      }
      if (m.arg) cmd += " \\\n  " + m.arg;
      cmdEl.textContent = cmd;

      if (m.serverless) {
        envEl.textContent = "# No server or API key emitted for local archive tabs";
        badgeEl.textContent = "Serverless · Local only";
        if (pauseToggle) {
          pauseToggle.checked = false;
          pauseToggle.disabled = true;
        }
      } else {
        var lines = m.env.slice();
        if (pauseToggle && pauseToggle.checked && m.adminEnv) lines.push(m.adminEnv);
        envEl.textContent = lines.join("\n");
        badgeEl.textContent = "Secrets masked · In-memory env";
        if (pauseToggle) pauseToggle.disabled = false;
      }
    }

    chips.forEach(function (chip) {
      chip.addEventListener("click", function () {
        current = chip.dataset.iggCliTab;
        chips.forEach(function (c) {
          c.setAttribute("aria-pressed", c === chip ? "true" : "false");
        });
        render();
      });
    });
    if (dryToggle) dryToggle.addEventListener("change", render);
    if (pauseToggle) pauseToggle.addEventListener("change", render);
    render();
  }

  function initCopyButtons() {
    document.querySelectorAll("[data-igg-copy]").forEach(function (btn) {
      var orig = btn.textContent;
      var resetTimer = null;
      btn.addEventListener("click", function () {
        var text = btn.dataset.iggCopy || "";
        function showFeedback(msg) {
          if (resetTimer !== null) {
            clearTimeout(resetTimer);
            resetTimer = null;
          }
          btn.textContent = msg;
          resetTimer = setTimeout(function () {
            btn.textContent = orig;
            resetTimer = null;
          }, 1600);
        }
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () {
            showFeedback("Copied");
          }).catch(function () {
            showFeedback("Copy failed");
          });
          return;
        }
        try {
          var ta = document.createElement("textarea");
          ta.value = text;
          ta.setAttribute("readonly", "");
          ta.style.position = "fixed";
          ta.style.opacity = "0";
          document.body.appendChild(ta);
          ta.select();
          var ok = document.execCommand && document.execCommand("copy");
          document.body.removeChild(ta);
          showFeedback(ok ? "Copied" : "Copy failed");
        } catch (e) {
          showFeedback("Copy failed");
        }
      });
    });
  }

  function boot() {
    initOSHighlight();
    initTablist("[data-igg-stage-tabs]", function (tab) {
      var titleEl = document.querySelector("[data-igg-window-title]");
      if (titleEl && tab.dataset.windowTitle) titleEl.textContent = tab.dataset.windowTitle;
      var video = document.querySelector("[data-igg-demo-video]");
      if (video) {
        if (tab.dataset.isVideo === "true" && !REDUCED_MOTION) {
          video.play().catch(function () {});
        } else {
          video.pause();
        }
      }
    });
    initTablist("[data-igg-wf-tabs]");
    initStageThemeToggle();
    initStageVideo();
    initCliSimulator();
    initCopyButtons();
  }

  if (typeof document$ !== "undefined") {
    document$.subscribe(boot);
  } else if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
