/**
 * NetMedEx V2.1 — layout_Next interactive rail, drag-resize & chat dock controls.
 */
(function netmedexLayoutNextInit() {
  const WIDTH_KEY = "netmedex_sidebar_width_v2";
  const MIN_WIDTH = 320;
  const MAX_WIDTH = 560;

  function resizeCytoscape() {
    setTimeout(function () {
      const el = document.getElementById("cytoscape-graph");
      if (el && el._cyreg && el._cyreg.cy) {
        try {
          el._cyreg.cy.resize();
        } catch (err) {}
      }
    }, 260);
  }

  function applySavedWidth() {
    try {
      const saved = parseInt(localStorage.getItem(WIDTH_KEY) || "", 10);
      if (saved >= MIN_WIDTH && saved <= MAX_WIDTH) {
        document.documentElement.style.setProperty("--sidebar-width", saved + "px");
      }
    } catch (err) {}
  }

  function bindSidebarResizer() {
    const resizer = document.getElementById("sidebar-resizer");
    const sidebar = document.getElementById("sidebar-container");
    if (!resizer || !sidebar || resizer._nmResizerBound) return;
    resizer._nmResizerBound = true;

    let dragging = false;
    resizer.addEventListener("mousedown", function (e) {
      if (sidebar.classList.contains("sidebar-collapsed")) return;
      dragging = true;
      sidebar.classList.add("is-resizing");
      document.body.style.cursor = "ew-resize";
      document.body.style.userSelect = "none";
      e.preventDefault();
    });

    document.addEventListener("mousemove", function (e) {
      if (!dragging) return;
      const w = Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, e.clientX));
      document.documentElement.style.setProperty("--sidebar-width", w + "px");
    });

    document.addEventListener("mouseup", function () {
      if (!dragging) return;
      dragging = false;
      sidebar.classList.remove("is-resizing");
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      const cur = parseInt(
        getComputedStyle(document.documentElement).getPropertyValue("--sidebar-width"),
        10
      );
      if (cur >= MIN_WIDTH && cur <= MAX_WIDTH) {
        try { localStorage.setItem(WIDTH_KEY, String(cur)); } catch (err) {}
      }
      const el = document.getElementById("cytoscape-graph");
      if (el && el._cyreg && el._cyreg.cy) el._cyreg.cy.resize();
    });
  }

  function syncChatEdgeRestoreVisibility() {
    const btn = document.getElementById("chat-edge-restore-btn");
    const modal = document.getElementById("chat-modal");
    const graphPanel = document.getElementById("cy-graph-container");
    if (!btn || !modal) return;
    const graphVisible = graphPanel && graphPanel.style.visibility !== "hidden" && graphPanel.style.display !== "none";
    const modalOpen = modal.style.display !== "none" && modal.style.display !== "";
    const modalMinimized = modal.classList.contains("is-minimized");
    btn.classList.toggle("show", Boolean(graphVisible && (!modalOpen || modalMinimized)));
  }

  function syncRailActiveTab() {
    const activeLink = document.querySelector("#sidebar-panel-toggle .nav-link.active");
    let activeTab = null;
    if (activeLink) {
      if (activeLink.classList.contains("tab-icon-search")) activeTab = "search";
      else if (activeLink.classList.contains("tab-icon-graph")) activeTab = "graph";
      else if (activeLink.classList.contains("tab-icon-chat")) activeTab = "chat";
    }
    if (!activeTab) return;
    document.querySelectorAll(".rail-tab-btn[data-rail-tab]").forEach(function (btn) {
      btn.classList.toggle("is-active", btn.getAttribute("data-rail-tab") === activeTab);
    });
  }

  function observeSidebarTabs() {
    const toggle = document.getElementById("sidebar-panel-toggle");
    if (toggle && !toggle._nmRailObs) {
      toggle._nmRailObs = new MutationObserver(syncRailActiveTab);
      toggle._nmRailObs.observe(toggle, {
        subtree: true,
        attributes: true,
        attributeFilter: ["class"],
      });
    }
    syncRailActiveTab();
  }

  // Handle rail settings button in capture phase so outside-click handler on
  // document does not immediately close & re-open the popover.
  document.addEventListener(
    "click",
    function (e) {
      if (!e.target.closest("#sidebar-rail-settings-btn")) return;
      e.preventDefault();
      e.stopPropagation();
      const advBtn = document.getElementById("advanced-settings-btn");
      if (advBtn) advBtn.click();
    },
    true
  );

  function observeChatModal() {
    const modal = document.getElementById("chat-modal");
    const graphPanel = document.getElementById("cy-graph-container");
    if (modal && !modal._nmEdgeObs) {
      modal._nmEdgeObs = new MutationObserver(syncChatEdgeRestoreVisibility);
      modal._nmEdgeObs.observe(modal, { attributes: true, attributeFilter: ["style", "class"] });
    }
    if (graphPanel && !graphPanel._nmEdgeObs) {
      graphPanel._nmEdgeObs = new MutationObserver(syncChatEdgeRestoreVisibility);
      graphPanel._nmEdgeObs.observe(graphPanel, { attributes: true, attributeFilter: ["style", "class"] });
    }
    syncChatEdgeRestoreVisibility();
  }

  document.addEventListener("click", function (e) {
    // Resize Cytoscape whenever sidebar collapses/expands
    if (e.target.closest("#sidebar-toggle-btn")) {
      resizeCytoscape();
      return;
    }

    // Inline '«' collapse button or Rail '»' expand button -> delegate to #sidebar-toggle-btn
    if (e.target.closest("#sidebar-inline-collapse-btn") || e.target.closest("#sidebar-rail-expand-btn")) {
      e.preventDefault();
      const toggleBtn = document.getElementById("sidebar-toggle-btn");
      if (toggleBtn) toggleBtn.click();
      return;
    }

    // Collapsed 48px rail tab buttons -> expand sidebar and switch to that tab
    const railTabBtn = e.target.closest(".rail-tab-btn[data-rail-tab]");
    if (railTabBtn) {
      e.preventDefault();
      const tab = railTabBtn.getAttribute("data-rail-tab");
      const sidebar = document.getElementById("sidebar-container");
      if (sidebar && sidebar.classList.contains("sidebar-collapsed")) {
        const toggleBtn = document.getElementById("sidebar-toggle-btn");
        if (toggleBtn) toggleBtn.click();
      }
      const dash = window.dash_clientside;
      if (tab && dash && typeof dash.set_props === "function") {
        dash.set_props("sidebar-panel-toggle", { active_tab: tab });
      }
      document.querySelectorAll(".rail-tab-btn").forEach(function (b) {
        b.classList.toggle("is-active", b === railTabBtn);
      });
      setTimeout(syncRailActiveTab, 60);
      return;
    }

    // Right-edge '< CHAT' restore button -> open or un-minimize floating AI Assistant
    if (e.target.closest("#chat-edge-restore-btn")) {
      e.preventDefault();
      const modal = document.getElementById("chat-modal");
      if (modal && modal.classList.contains("is-minimized")) {
        const minBtn = document.getElementById("floating-chat-minimize-btn");
        if (minBtn) minBtn.click();
        return;
      }
      const expandBtn = document.getElementById("expand-chat-btn");
      if (expandBtn) expandBtn.click();
    }
  });

  // Escape key closes Advanced Settings popover when visible
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    const advPanel = document.getElementById("advanced-settings-collapse");
    if (advPanel && getComputedStyle(advPanel).display !== "none") {
      const closeBtn = document.getElementById("close-advanced-settings-btn");
      if (closeBtn) closeBtn.click();
    }
  });

  function boot() {
    applySavedWidth();
    bindSidebarResizer();
    observeChatModal();
    observeSidebarTabs();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
  setTimeout(boot, 800);
  setInterval(function () {
    bindSidebarResizer();
    observeChatModal();
    observeSidebarTabs();
  }, 2500);
})();
