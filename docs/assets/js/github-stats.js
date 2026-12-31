// Client-side latest release metadata hydrator (version chips + OS asset links).
// Header repo stars/forks are rendered natively by MkDocs Material (no duplicate rows).
// Falls back silently to static HTML links when offline or rate-limited.
(function () {
  var REPO = "shitan198u/immich-go-gui";
  var RELEASE_KEY = "igg_gh_release_v2";
  var RELEASE_TTL_MS = 10 * 60 * 1000;

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "";
    var mb = bytes / (1024 * 1024);
    return mb >= 1 ? mb.toFixed(1) + " MB" : Math.round(bytes / 1024) + " KB";
  }

  function findAsset(assets, matcher) {
    if (!Array.isArray(assets)) return null;
    for (var i = 0; i < assets.length; i++) {
      if (matcher.test(assets[i].name || "")) return assets[i];
    }
    return null;
  }

  var latestRelease = null;

  function isSafeDownloadUrl(url) {
    return typeof url === "string" && url.indexOf("https://github.com/" + REPO + "/") === 0;
  }

  function applyHeroAsset(data) {
    var src = data || latestRelease;
    if (!src || !Array.isArray(src.assets)) return;
    var heroCta = document.querySelector("[data-igg-hero-dl]");
    if (heroCta && heroCta.dataset.preferredAsset) {
      var preferred = findAsset(src.assets, new RegExp(heroCta.dataset.preferredAsset, "i"));
      if (preferred && isSafeDownloadUrl(preferred.browser_download_url)) {
        heroCta.href = preferred.browser_download_url;
      }
    }
  }

  function updateRelease(data) {
    if (!data || !data.tag_name) return;
    latestRelease = data;
    document.querySelectorAll("[data-igg-version-chip]").forEach(function (el) {
      el.textContent = data.tag_name;
    });

    var assets = data.assets || [];
    var mapping = [
      { key: "win-setup", rx: /Windows.*Setup\.exe$/i },
      { key: "win-zip", rx: /Windows.*Portable\.zip$/i },
      { key: "mac-dmg", rx: /macOS.*\.dmg$/i },
      { key: "linux-appimage", rx: /\.AppImage$/i },
      { key: "linux-flatpak", rx: /\.flatpak$/i },
      { key: "linux-deb", rx: /\.deb$/i },
      { key: "linux-rpm", rx: /\.rpm$/i },
      { key: "linux-tar", rx: /Linux.*\.tar\.gz$/i }
    ];

    mapping.forEach(function (item) {
      var asset = findAsset(assets, item.rx);
      if (!asset || !isSafeDownloadUrl(asset.browser_download_url)) return;
      document.querySelectorAll("[data-igg-asset='" + item.key + "']").forEach(function (a) {
        a.href = asset.browser_download_url;
        var sizeEl = a.querySelector("[data-igg-size]");
        if (sizeEl && asset.size) sizeEl.textContent = formatBytes(asset.size);
      });
    });

    applyHeroAsset(data);
  }

  window.iggApplyHeroAsset = function () {
    applyHeroAsset(latestRelease);
  };

  function readCache(key, ttl) {
    try {
      var raw = sessionStorage.getItem(key);
      if (!raw) return null;
      var parsed = JSON.parse(raw);
      if (Date.now() - parsed.ts < ttl) return parsed.data;
    } catch (e) {}
    return null;
  }

  function writeCache(key, data) {
    try {
      sessionStorage.setItem(key, JSON.stringify({ ts: Date.now(), data: data }));
    } catch (e) {}
  }

  function isHardReload() {
    try {
      var nav = window.performance && window.performance.getEntriesByType("navigation");
      return nav && nav.length > 0 && nav[0].type === "reload";
    } catch (e) {
      return false;
    }
  }

  function hydrate() {
    if (!document.querySelector("[data-igg-version-chip], [data-igg-asset]")) return;
    var hardReload = isHardReload();
    var cached = !hardReload && readCache(RELEASE_KEY, RELEASE_TTL_MS);
    if (cached) {
      updateRelease(cached);
      return;
    }
    var fetchOpts = hardReload ? { cache: "reload" } : undefined;
    fetch("https://api.github.com/repos/" + REPO + "/releases/latest", fetchOpts)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.tag_name) return;
        updateRelease(d);
        writeCache(RELEASE_KEY, { tag_name: d.tag_name, assets: d.assets });
      })
      .catch(function () {});
  }

  if (typeof document$ !== "undefined") {
    document$.subscribe(hydrate);
  } else if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", hydrate);
  } else {
    hydrate();
  }
})();
