// Discovery owns a temporary spotlight. Never put its candidates in the general
// chat store or merge new PubMed hits into the user's applied evidence scope.
(() => {
  const byId = id => document.getElementById(id);
  const set = (id, props) => window.dash_clientside.set_props(id, props);
  let saved, active, sequence = 0;
  function request(paths, token) {
    byId("discovery-panel").classList.remove("is-reading");
    active = null;
    saved.key = ++sequence;
    set("discovery-request", {data: {paths, session: token, key: saved.key}});
  }
  function collapse() {
    byId("discovery-details").open = false;
  }
  function clean(elements) {
    return (elements || []).filter(el => !el.data.discovery_temp);
  }
  function restore(elements) {
    const cy = netmedexChatGraph();
    const before = saved;
    saved = active = null;
    const base = clean(elements);
    if (base.length !== elements.length) set("cy", {elements: base});
    set("twohop-highlight-paths", {data: before.paths});
    set("discovery-request", {data: null});
    if (!cy) return;
    setTimeout(() => {
      if (saved || cy !== netmedexChatGraph()) return;
      cy.stop();
      cy.batch(() => cy.nodes().forEach(n => {
        const pos = before.positions.get(n.id());
        if (pos) n.stop().position(pos);
      }));
      cy.viewport({zoom: before.zoom, pan: before.pan});
    }, 400);
  }
  window.netmedexDiscovery = function(mode, preview, paths, token, elements, selection) {
    const dash = window.dash_clientside;
    const trigger = dash.callback_context.triggered[0]?.prop_id.split(".")[0];
    const cy = netmedexChatGraph();
    const session = JSON.stringify(token);
    const panel = byId("discovery-panel");
    const discovery = mode === "discovery";
    panel.classList.toggle("is-open", discovery);
    if (saved && saved.session !== session) saved = active = null;
    if (!discovery || !cy || !token) {
      if (saved) restore(elements || []);
      return dash.no_update;
    }
    paths = paths || [];
    if (!saved) {
      saved = {session, paths, zoom: cy.zoom(), pan: cy.pan(),
               positions: new Map(cy.nodes().map(n => [n.id(), {...n.position()}]))};
      request(paths, token);
    } else if (trigger === "twohop-highlight-paths" && !paths.some(p => p.source === "discovery")) {
      // A new explicit selection in Path Finder supersedes the previous candidate list.
      saved.paths = paths;
      request(paths, token);
    } else if (trigger === "discovery-preview" && preview && preview.key === saved.key &&
               preview.selection === selection && JSON.stringify(preview.session) === session) {
      active = preview;
      const base = clean(elements);
      if (preview.extra.length || base.length !== elements.length) {
        set("cy", {elements: base.concat(preview.extra)});
      }
      // Keep every path the user selected in Path Finder on the canvas; the candidate under
      // review is added on top instead of replacing them (it used to show one route only).
      const pathKey = p => (p.raw || p.path || []).map(String).join(">");
      const reviewed = pathKey(preview.highlight);
      const selected = (saved.paths || []).filter(p => p && p.source !== "discovery" &&
        (Array.isArray(p.path) || Array.isArray(p.raw)) && pathKey(p) !== reviewed);
      set("twohop-highlight-paths", {data: [preview.highlight, ...selected]});
      byId("discovery-details").scrollTop = 0;
      panel.dispatchEvent(new CustomEvent("discovery-ready", {detail: preview}));
    }
    return dash.no_update;
  };

  document.addEventListener("click", event => {
    if (event.target.closest("#discovery-reopen")) {
      byId("discovery-panel").classList.remove("is-reading");
      byId("discovery-details").open = true;
    }
    if (event.target.closest("#discovery-report")) byId("download-chat-btn")?.click();
    const next = event.target.closest(".nexia-next");
    if (next) {
      const mode = next.dataset.mode;
      const radio = document.querySelector('#chat-use-graph-network input[value="' + mode + '"]');
      if (!radio || radio.disabled) return;
      if (mode === "explore" && byId("chat-modal").classList.contains("is-maximized"))
        byId("floating-chat-maximize-btn")?.click();
      radio.click();
      if (mode === "discovery") byId("discovery-details").open = true;
      const input = byId("chat-input-box");
      if (next.dataset.draft && !input.value.trim())
        set("chat-input-box", {value: next.dataset.draft});
      if (mode !== "discovery") input.focus();
      return;
    }
    if (!saved) return;
    const followup = event.target.closest(".discovery-followup");
    if (followup) {
      const input = byId("chat-input-box");
      const prefix = input.value.trim() ? input.value + "\n" : "";
      set("chat-input-box", {value: prefix + followup.textContent});
      collapse();
      input.focus();
      return;
    }
    if (event.target.closest("#discovery-check")) {
      byId("discovery-details").open = true;
      byId("discovery-details").scrollTop = 0;
    }
    if (event.target.closest("#discovery-ask,#chat-send-btn,#synthesize-from-view-btn")) collapse();
    const button = event.target.closest(".discovery-step");
    if (!button || !active) return;
    const cy = netmedexChatGraph();
    const index = Number(button.dataset.step);
    const toggled = button.classList.contains("selected-step");
    document.querySelectorAll(".selected-step").forEach(b => b.classList.remove("selected-step"));
    button.classList.toggle("selected-step", !toggled);
    const ids = toggled ? active.highlight.path : active.highlight.path.slice(index, index + 2);
    netmedexFocusCollection(cy, cy.nodes().filter(n => ids.includes(n.id())), 90, 1.65);
    if (window.innerWidth < 980) byId("floating-chat-minimize-btn")?.click();
  });
  document.addEventListener("keydown", event => {
    if (saved && event.target.id === "chat-input-box" && event.key === "Enter" && !event.shiftKey) collapse();
  });
})();
