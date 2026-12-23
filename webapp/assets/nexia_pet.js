// One sprite clock for the welcome screen, progress card, graph launcher and chat.
// All signals stay in the browser. The pet never submits a question or changes the graph.
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const key = "netmedex.nexia.pause";
  // Row, then frame durations in milliseconds. Rows 9 and 10 form a clockwise gaze loop.
  const clips = {
    idle: [0, 2100, 110, 110, 140, 140, 320],
    right: [1, 120, 120, 120, 120, 120, 120, 120, 220],
    left: [2, 120, 120, 120, 120, 120, 120, 120, 220],
    wave: [3, 140, 140, 140, 280],
    jump: [4, 140, 140, 140, 140, 280],
    failed: [5, 140, 140, 140, 140, 140, 140, 140, 240],
    waiting: [6, 150, 150, 150, 150, 150, 260],
    working: [7, 120, 120, 120, 120, 120, 220],
    review: [8, 140, 140, 140, 140, 140, 280],
  };

  // Each tap gets a different jump. Heights are relative to the sprite, so
  // the same movements fit the small header and the large welcome screen.
  const jumps = [
    { pose: "jump", height: 32, tilt: 0, hops: 1 },
    { pose: "wave", height: 21, tilt: -16, hops: 1 },
    { pose: "jump", height: 22, tilt: 9, hops: 2 },
    { pose: "wave", height: 26, tilt: 16, hops: 1 },
  ];
  function randomJump(previous) {
    const choices = jumps.filter(jump => jump !== previous);
    return choices[Math.floor(Math.random() * choices.length)];
  }

  // Coordinates in board pixels, with the origin between the feet. Each
  // two-link leg folds outward while the boots remain planted on the deck.
  function balance(rider) {
    const head = rider.querySelector(".nexia-pet");
    const ctx = rider.querySelector("canvas").getContext("2d");
    const ink = "#092342";
    const heart = new Path2D("M0 -3 L-3 -6 C-4 -9 -1 -10 0 -8 C1 -10 4 -9 3 -6 Z");
    function link(x, y, u, v, width, fill) {
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.lineTo(u, v);
      ctx.strokeStyle = ink;
      ctx.lineWidth = width + 2;
      ctx.stroke();
      ctx.strokeStyle = fill;
      ctx.lineWidth = width;
      ctx.stroke();
    }
    function joint(x, y, rx, ry, color) {
      ctx.beginPath();
      ctx.ellipse(x, y, rx, ry, 0, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.lineWidth = 1;
      ctx.strokeStyle = ink;
      ctx.stroke();
    }
    return function pose(shift, bend, lean, reach, nod, salute) {
      ctx.setTransform(3, 0, 0, 3, 114, 141);
      ctx.clearRect(-38, -47, 76, 54);
      ctx.lineCap = "round";
      const hipY = -15 + bend * 5;
      const shoulderX = shift + Math.sin(lean) * 9;
      const shoulderY = hipY - Math.cos(lean) * 9;
      for (const side of [-1, 1]) {
        const hipX = shift + side * 3;
        const foot = side * 11;
        const dx = foot - hipX;
        const dy = -3 - hipY;
        const fold = side * Math.sqrt(Math.max(0, 8.6 ** 2 / (dx * dx + dy * dy) - .25));
        const kneeX = hipX + dx / 2 + dy * fold;
        const kneeY = hipY + dy / 2 - dx * fold;
        link(hipX, hipY, kneeX, kneeY, 4, "#b1cce1");
        link(kneeX, kneeY, foot, -3, 4, "white");
        joint(kneeX, kneeY, 2.6, 2.4, "#489ac1");
        joint(foot + side, -2.1, 4.7, 2.3, "white");
        link(foot - 3 + side, -.8, foot + 3 + side, -.8, .9, "#00e5ed");

        // Counterbalance with one arm reaching ahead and the other trailing.
        const shoulder = shoulderX + side * 6;
        const angle = side * reach + .15 - (side === 1 ? salute : 0);
        const elbowX = shoulder + side * 8 * Math.cos(angle + .32);
        const elbowY = shoulderY + 8 * Math.sin(angle + .32);
        const wrist = angle - .36 - (side === 1 ? salute * .65 : 0);
        const handX = elbowX + side * 8 * Math.cos(wrist);
        const handY = elbowY + 8 * Math.sin(wrist);
        link(shoulder, shoulderY, elbowX, elbowY, 3.7, "white");
        link(elbowX, elbowY, handX, handY, 3.3, "#e1f6ff");
        joint(elbowX, elbowY, 2.2, 2.2, "#537ba0");
        joint(handX, handY, 3.1, 2.8, "#477399");
        joint(handX + side, handY + 1, 1, 1, ink);
      }
      ctx.save();
      ctx.translate(shift, hipY);
      ctx.rotate(lean);
      joint(0, 0, 5, 2.4, "#365272");
      joint(0, -6, 7, 6.7, "white");
      ctx.fillStyle = "#ff6250";
      ctx.fill(heart);
      ctx.restore();
      // Only the helmet uses the original atlas. Pivot at the neck.
      head.style.transform = 'translate(' + shoulderX + 'px,' + (14 + shoulderY) +
        'px) rotate(' + nod + 'rad)';
    };
  }

  // The front SVG has a 100px period. Compute the height and tangent of the
  // cubic at the board centre, including the speed of the moving water.
  function surf(track, stopped) {
    const front = track.querySelector(".front");
    const rider = track.querySelector(".nexia-rider");
    const pose = balance(rider);
    const spray = rider.querySelector(".nexia-spray");
    let frame, lastTime, time = 0, takeoff = -1;
    let trick = jumps[0];
    let bank = 0, phase = 0, lean = 0, nod = 0, bend = .4, reach = 0;
    function ride(now) {
      if (stopped() || !track.clientWidth) {
        frame = null;
        return;
      }
      const dt = Math.min(.05, (now - lastTime) / 1000);
      time += dt;
      lastTime = now;
      const span = Math.max(0, track.clientWidth - 84);
      phase += dt * Math.PI / Math.max(3, span / 105);
      const x = 16 + span * (1 - Math.cos(phase)) / 2;
      const travel = Math.sin(phase);
      const turn = Math.cos(phase);
      const direction = Math.tanh(4 * travel);
      const water = (time * 51) % 100;
      const cycle = ((x + 26 - water + 100) % 100) / 50;
      const side = cycle < 1 ? -1 : 1;
      const fraction = cycle % 1;
      // Invert x(t) for the two equal halves of the wave.
      let t = fraction;
      for (let i = 0; i < 3; i++) {
        t -= (t * (1.5 - 1.5 * t + t * t) - fraction) / (1.5 - 3 * t + 3 * t * t);
      }
      const height = side * 21 * t * (1 - t);
      const slope = side * 21 * (1 - 2 * t) / (75 - 150 * t + 150 * t * t);
      const elapsed = time - takeoff;
      const jump = Math.min(1, Math.max(0, (elapsed - .13) / .72));
      const arc = (jump * trick.hops) % 1;
      const lift = 4 * arc * (1 - arc);
      const load = Math.max(0, 1 - Math.abs(elapsed - .12) / .12);
      const land = Math.max(0, 1 - Math.abs(elapsed - .88) / .14);
      const follow = (value, target, rate) => value + (target - value) * (1 - Math.exp(-dt * rate));
      bank = follow(bank, Math.atan(slope) * .64, 18);
      const angle = bank + direction * lift *
        ((arc - .5) * 68 + trick.tilt) * Math.PI / 180;

      // Bank into turns, compress in troughs and absorb the landing. The
      // upper body follows the hips with a lag, keeping the gaze near level.
      const shift = 2.4 * turn + .9 * Math.sin(phase * 3);
      bend = follow(bend, Math.min(1, .26 + .25 * turn * turn + .04 * height +
        .12 * Math.sin(phase * 4) + .72 * (load + land) + .26 * lift), 17);
      lean = follow(lean, .2 * travel + .19 * turn - angle * .8, 10);
      nod = follow(nod, lean * .42 - angle * .65 + .06 * Math.sin(phase * 3), 7);
      reach = follow(reach, -lean - .32 * Math.sin(phase * 3) - angle * .45, 8);
      pose(shift, bend, lean, reach, nod, trick.pose === "wave" ? lift : 0);
      front.style.transform = 'translateX(' + (water - 100) + 'px)';
      rider.style.transform = 'translate(' + x + 'px,' + (height - trick.height * .68 * lift) +
        'px) rotate(' + angle + 'rad)';
      spray.style.left = (25 - direction * 24) + "px";
      spray.style.opacity = Math.abs(travel) * (1 - lift);
      spray.style.scale = travel < 0 ? "-1 1" : "1 1";
      frame = requestAnimationFrame(ride);
    }
    function sync() {
      if (stopped() || !track.clientWidth) {
        cancelAnimationFrame(frame);
        frame = null;
        takeoff = -1;
        rider.style.transform = "";
        front.style.transform = "";
        pose(0, .4, 0, .1, 0, 0);
        spray.style.opacity = 0;
      } else if (!frame) {
        lastTime = performance.now();
        frame = requestAnimationFrame(ride);
      }
    }
    track.addEventListener("click", () => {
      if (stopped() || time - takeoff <= 1) return;
      trick = randomJump(trick);
      takeoff = time;
    });
    pose(0, .4, 0, .1, 0, 0);
    new ResizeObserver(sync).observe(track);
    return sync;
  }

  function init() {
    const toggle = byId("nexia-motion-toggle");
    const submit = byId("submit-button");
    const thinking = byId("nexia-thinking-indicator");
    const paths = byId("path-search-status");
    const graph = byId("cy-graph-container");
    if (!toggle || !submit || !thinking || !paths || !graph || !byId("nexia-greet") || !byId("nexia-welcome-greet") || !byId("chat-use-graph-network")) return false;

    const sprites = Array.from(document.querySelectorAll(".nexia-pet:not(.nexia-rider .nexia-pet)"));
    let searchingPaths = false;
    let paused = false;
    try { paused = localStorage.getItem(key) === "1"; } catch { /* private browsing */ }
    let state, timer, gazeTimer, pointerFrame;
    const stopped = () => paused || motion.matches || document.hidden;
    const tracks = Array.from(document.querySelectorAll(".nexia-ocean-wave"));
    const surfers = tracks.map(track => surf(track, stopped));
    const greetings = [byId("nexia-greet"), byId("nexia-welcome-greet")];
    let previousJump;
    let reactions = [];
    function react() {
      if (stopped()) return;
      if (thinking.classList.contains("is-active")) {
        thinking.querySelector(".nexia-ocean-wave").click();
        return;
      }
      const jump = randomJump(previousJump);
      previousJump = jump;
      play(jump.pose, true);
      // Keep the button's hit area still. The launcher can switch to the
      // header mid-jump, so animate both with the same timing.
      const frames = [{ transform: "none" }];
      for (let i = 0; i < jump.hops; i++) {
        frames.push(
          { transform: "scale(1.06, .90)", easing: "ease-out" },
          { transform: "translateY(-" + jump.height + "%) rotate(" + jump.tilt + "deg)", easing: "ease-in" },
          { transform: "scale(1.05, .92)" },
          { transform: "none" }
        );
      }
      reactions.forEach(animation => animation.cancel());
      reactions = sprites.map(sprite => sprite.animate(frames, {
        duration: jump.hops === 2 ? 840 : 660, easing: "linear"
      }));
    }
    function draw(row, col) {
      const position = (col * 100 / 7) + "% " + (row * 10) + "%";
      for (const sprite of sprites) {
        sprite.style.backgroundPosition = position;
        sprite.dataset.pose = state;
      }
    }
    function busy() {
      if (thinking.classList.contains("is-active")) return "working";
      if (submit.disabled) {
        const status = byId("progress-status").textContent;
        if (status.includes("Step 1/2")) return "right";
        if (status.includes("Step 2/2")) return "left";
        return "working";
      }
      if (searchingPaths && paths.hasAttribute("data-dash-is-loading")) return "review";
      return null;
    }
    function play(action = "idle", restart = false) {
      const next = stopped() ? "still" : busy() || action;
      if (!restart && state === next) return;
      state = next;
      clearTimeout(timer);
      clearTimeout(gazeTimer);
      if (state === "still") return draw(0, 6);
      const [row, ...times] = clips[state];
      let index = 0;
      function tick() {
        if (index === times.length) {
          if (state !== "idle" && !busy()) return play();
          index = 0;
        }
        draw(row, index);
        timer = setTimeout(tick, times[index++]);
      }
      tick();
    }
    function syncMotion() {
      document.documentElement.classList.toggle("nexia-still", stopped());
      if (stopped()) reactions.forEach(animation => animation.cancel());
      for (const control of [...greetings, ...tracks]) control.disabled = paused || motion.matches;
      surfers.forEach(sync => sync());
      toggle.hidden = motion.matches;
      toggle.textContent = paused ? "Resume animation" : "Pause animation";
      play();
    }
    toggle.addEventListener("click", () => {
      paused = !paused;
      try { localStorage.setItem(key, paused ? "1" : "0"); } catch { /* session only */ }
      syncMotion();
    });
    motion.addEventListener("change", syncMotion);
    document.addEventListener("visibilitychange", syncMotion);
    greetings.forEach(button => button.addEventListener("click", react));
    byId("chat-use-graph-network").addEventListener("change", () => play("review"));
    document.addEventListener("click", e => {
      if (e.target.closest(".path-focus-btn, .chat-path-line")) play("jump");
    });

    // Only observe callback outputs. Never watch the sprite styles or Cytoscape redraws.
    const observe = (node, options, update) => new MutationObserver(update).observe(node, options);
    const content = { childList: true, characterData: true, subtree: true };
    const attribute = name => ({ attributes: true, attributeFilter: [name] });
    observe(byId("progress-status"), content, () => { if (submit.disabled) play(); });
    observe(submit, attribute("disabled"), () => {
      if (submit.disabled) play();
      else if (byId("output").querySelector(".alert-danger")) play("failed");
      else play(graph.style.visibility === "visible" ? "jump" : "waiting");
    });
    observe(byId("output"), content, () => {
      if (byId("output").querySelector(".alert-danger")) play("failed");
    });
    observe(paths, attribute("data-dash-is-loading"), () => {
      if (!searchingPaths || paths.hasAttribute("data-dash-is-loading")) return;
      searchingPaths = false;
      play(paths.textContent.startsWith("✓") ? "jump" : "waiting");
    });
    byId("discovery-panel")?.addEventListener("discovery-ready", event => {
      play(event.detail.warning ? "review" : "jump");
    });
    observe(thinking, attribute("class"), () => {
      const last = byId("chat-messages").lastElementChild;
      const failed = last?.matches(".nexia-reply-error") || last?.querySelector(".nexia-reply-error");
      play(failed ? "failed" : "jump");
    });
    byId("chat-edge-restore-btn").addEventListener("click", react);
    byId("path-find-btn").addEventListener("click", () => {
      searchingPaths = true;
      play("review");
    });

    document.addEventListener("pointermove", event => {
      if (event.pointerType !== "mouse" || pointerFrame || !["idle", "look"].includes(state)) return;
      pointerFrame = requestAnimationFrame(() => {
        pointerFrame = null;
        if (stopped() || !["idle", "look"].includes(state)) return;
        const target = sprites.find(el => el.getClientRects().length && getComputedStyle(el).visibility === "visible");
        if (!target) return;
        const box = target.getBoundingClientRect();
        const dx = event.clientX - box.left - box.width / 2;
        const dy = event.clientY - box.top - box.height / 2;
        if (Math.hypot(dx, dy) < 14) return play();
        const dir = (Math.round(Math.atan2(dx, -dy) * 8 / Math.PI) + 16) % 16;
        clearTimeout(timer);
        clearTimeout(gazeTimer);
        state = "look";
        draw(9 + Math.floor(dir / 8), dir % 8);
        gazeTimer = setTimeout(() => play(), 950);
      });
    }, { passive: true });
    syncMotion();
    play("wave");
    return true;
  }

  // Dash mounts the layout after loading assets.
  if (!init()) {
    const mount = new MutationObserver(() => { if (init()) mount.disconnect(); });
    mount.observe(document.body, { childList: true, subtree: true });
  }
})();
