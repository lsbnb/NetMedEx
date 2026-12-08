/**
 * NetMedEx V2.1 — layout_Next interactive rail, drag-resize & chat dock controls.
 */
(function netmedexLayoutNextInit() {
  const WIDTH_KEY = "netmedex_sidebar_width_v2";
  const MAX_WIDTH = 560;
  let lastGraphVisible = null;

  function minSidebarWidth() {
    return window.innerWidth <= 960 ? 280 : 320;
  }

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

  function collapseSidebarOnTablet() {
    if (window.innerWidth > 960) return;
    const sidebar = document.getElementById("sidebar-container");
    if (!sidebar || sidebar.classList.contains("sidebar-collapsed")) return;
    const toggleBtn = document.getElementById("sidebar-toggle-btn");
    if (toggleBtn) toggleBtn.click();
  }

  function applySavedWidth() {
    try {
      const saved = parseInt(localStorage.getItem(WIDTH_KEY) || "", 10);
      const minW = minSidebarWidth();
      if (saved >= minW && saved <= MAX_WIDTH) {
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
    let activePointerId = null;

    function finishResize() {
      if (!dragging) return;
      dragging = false;
      if (activePointerId !== null) {
        try { resizer.releasePointerCapture(activePointerId); } catch (err) {}
      }
      activePointerId = null;
      sidebar.classList.remove("is-resizing");
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      const cur = parseInt(
        getComputedStyle(document.documentElement).getPropertyValue("--sidebar-width"),
        10
      );
      if (cur >= minSidebarWidth() && cur <= MAX_WIDTH) {
        try { localStorage.setItem(WIDTH_KEY, String(cur)); } catch (err) {}
      }
      const el = document.getElementById("cytoscape-graph");
      if (el && el._cyreg && el._cyreg.cy) el._cyreg.cy.resize();
    }

    resizer.addEventListener("pointerdown", function (e) {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      if (sidebar.classList.contains("sidebar-collapsed")) return;
      dragging = true;
      activePointerId = e.pointerId;
      try { resizer.setPointerCapture(e.pointerId); } catch (err) {}
      sidebar.classList.add("is-resizing");
      document.body.style.cursor = "ew-resize";
      document.body.style.userSelect = "none";
      e.preventDefault();
    });

    document.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      if (activePointerId !== null && e.pointerId !== activePointerId) return;
      const minW = minSidebarWidth();
      const maxW = Math.max(minW, Math.min(MAX_WIDTH, window.innerWidth - 60));
      const w = Math.max(minW, Math.min(maxW, e.clientX));
      document.documentElement.style.setProperty("--sidebar-width", w + "px");
    });

    document.addEventListener("pointerup", function (e) {
      if (activePointerId !== null && e.pointerId !== activePointerId) return;
      finishResize();
    });

    document.addEventListener("pointercancel", function (e) {
      if (activePointerId !== null && e.pointerId !== activePointerId) return;
      finishResize();
    });
  }

  function syncBodyCollapsedClass() {
    const sidebar = document.getElementById("sidebar-container");
    if (!sidebar) return;
    document.body.classList.toggle(
      "sidebar-is-collapsed",
      sidebar.classList.contains("sidebar-collapsed")
    );
  }

  function observeSidebarCollapsed() {
    const sidebar = document.getElementById("sidebar-container");
    if (sidebar && !sidebar._nmCollapseObs) {
      sidebar._nmCollapseObs = new MutationObserver(syncBodyCollapsedClass);
      sidebar._nmCollapseObs.observe(sidebar, {
        attributes: true,
        attributeFilter: ["class"],
      });
    }
    syncBodyCollapsedClass();
  }

  function syncChatEdgeRestoreVisibility() {
    const btn = document.getElementById("chat-edge-restore-btn");
    const modal = document.getElementById("chat-modal");
    const graphPanel = document.getElementById("cy-graph-container");
    if (!btn || !modal) return;
    const graphVisible = Boolean(
      graphPanel && graphPanel.style.visibility !== "hidden" && graphPanel.style.display !== "none"
    );
    if (lastGraphVisible === false && graphVisible) {
      collapseSidebarOnTablet();
    }
    lastGraphVisible = graphVisible;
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

  // Coarse-pointer (iPad/tablet touch) tap-to-toggle for [data-tooltip] info icons
  function closeAllTapTooltips(except) {
    document.querySelectorAll("[data-tooltip].is-tooltip-open").forEach(function (el) {
      if (el !== except) el.classList.remove("is-tooltip-open");
    });
  }

  document.addEventListener("click", function (e) {
    if (!window.matchMedia || !window.matchMedia("(pointer: coarse)").matches) return;
    const tipTarget = e.target.closest("[data-tooltip]");
    if (!tipTarget) {
      closeAllTapTooltips(null);
      return;
    }
    const willOpen = !tipTarget.classList.contains("is-tooltip-open");
    closeAllTapTooltips(tipTarget);
    tipTarget.classList.toggle("is-tooltip-open", willOpen);
  });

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

    if (e.target.closest("#expand-chat-btn")) {
      collapseSidebarOnTablet();
    }

    // Right-edge '< CHAT' restore button -> open or un-minimize floating AI Assistant
    if (e.target.closest("#chat-edge-restore-btn")) {
      e.preventDefault();
      collapseSidebarOnTablet();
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
    observeSidebarCollapsed();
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
    observeSidebarCollapsed();
    observeChatModal();
    observeSidebarTabs();
  }, 2500);
})();
