/* Motion layer: numbers count up, the nav indicator slides, cards follow the cursor, content reveals in sequence.
   Everything is skipped when the visitor prefers reduced motion. */
(function () {
  const reduced = (() => { try { return matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; } })();

  /* ---------------- count-up for KPI values ("3.14M", "25%", "1,234", "-48.50") */
  const NUM = /^([^\d\-−]*)([\-−]?[\d,]*\.?\d+)(.*)$/;
  function countUp(el) {
    if (el.dataset.counted) return;
    el.dataset.counted = "1";
    const text = el.textContent.trim();
    const m = text.match(NUM);
    if (!m || reduced) return;
    const [, pre, raw, post] = m;
    const target = parseFloat(raw.replace(/,/g, "").replace("−", "-"));
    if (!isFinite(target) || target === 0) return;
    const decimals = (raw.split(".")[1] || "").length;
    const commas = raw.includes(",");
    const fmt = (v) => {
      let s = Math.abs(v).toFixed(decimals);
      if (commas) s = Number(s).toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
      return (v < 0 ? "-" : "") + s;
    };
    const dur = 900 + Math.min(500, Math.abs(target) % 400);
    const t0 = performance.now();
    el.textContent = pre + fmt(0) + post;
    const tick = (now) => {
      const p = Math.min(1, (now - t0) / dur);
      const e = 1 - Math.pow(1 - p, 4);
      el.textContent = pre + fmt(target * e) + post;
      if (p < 1) requestAnimationFrame(tick);
      else el.textContent = text;
    };
    requestAnimationFrame(tick);
  }

  /* only count when the number scrolls into view */
  const io = "IntersectionObserver" in window ? new IntersectionObserver((entries) => {
    entries.forEach((en) => { if (en.isIntersecting) { io.unobserve(en.target); countUp(en.target); } });
  }, { threshold: 0.4 }) : null;
  const COUNT_SEL = ".kpi .value, .mvalue";
  function watchNumbers(root) {
    (root.matches && root.matches(COUNT_SEL) ? [root] : [...root.querySelectorAll(COUNT_SEL)]).forEach((el) => {
      if (el.dataset.counted || el.dataset.watched) return;
      el.dataset.watched = "1";
      io ? io.observe(el) : countUp(el);
    });
  }

  /* ---------------- sliding indicator on the nav rail */
  const nav = document.getElementById("viewNav");
  const ind = nav && nav.querySelector(".rail-ind");
  function moveIndicator() {
    if (!ind) return;
    const a = nav.querySelector("button.active");
    if (!a) { ind.style.opacity = 0; return; }
    const horizontal = getComputedStyle(nav).flexDirection === "row";
    ind.classList.toggle("h", horizontal);
    if (horizontal) {
      ind.style.transform = `translateX(${a.offsetLeft + a.offsetWidth * 0.25}px)`;
      ind.style.width = a.offsetWidth * 0.5 + "px";
      ind.style.height = "";
    } else {
      ind.style.transform = `translateY(${a.offsetTop + 12}px)`;
      ind.style.height = a.offsetHeight - 24 + "px";
      ind.style.width = "";
    }
    ind.style.opacity = 1;
  }
  if (nav) {
    new MutationObserver(moveIndicator).observe(nav, { subtree: true, attributes: true, attributeFilter: ["class"] });
    addEventListener("resize", moveIndicator);
    requestAnimationFrame(() => { moveIndicator(); requestAnimationFrame(() => nav.classList.add("ready")); });
  }

  /* ---------------- cursor glow on cards */
  const GLOW = ".mcard, .decision, .tile, .lib-card, .icard, .agent-empty > div, .welcome-agent, .feature";
  if (!reduced && matchMedia("(hover: hover)").matches) {
    document.addEventListener("pointermove", (e) => {
      const c = e.target.closest && e.target.closest(GLOW);
      if (!c) return;
      const r = c.getBoundingClientRect();
      c.style.setProperty("--mx", `${e.clientX - r.left}px`);
      c.style.setProperty("--my", `${e.clientY - r.top}px`);
    }, { passive: true });
  }

  /* ---------------- stagger children of new answers / briefs / grids */
  function stagger(root) {
    if (reduced) return;
    const groups = root.matches && root.matches(".answer, .brief") ? [root] : [...root.querySelectorAll(".answer, .brief")];
    groups.forEach((g) => {
      if (g.dataset.staggered) return;
      g.dataset.staggered = "1";
      [...g.children].forEach((ch, i) => { ch.style.setProperty("--i", i); ch.classList.add("reveal"); });
    });
    root.querySelectorAll?.(".metric-grid, .lib-grid, .decisions, .findings, .insight-grid, .fc-grid").forEach((grid) => {
      [...grid.children].forEach((ch, i) => { if (!ch.classList.contains("reveal")) { ch.style.setProperty("--i", i); ch.classList.add("reveal"); } });
    });
  }

  new MutationObserver((muts) => {
    for (const m of muts) for (const n of m.addedNodes) if (n.nodeType === 1) { watchNumbers(n); stagger(n); try { paintTones(n); } catch {} }
  }).observe(document.body, { childList: true, subtree: true });
  watchNumbers(document.body);

  /* theme button spins when pressed */
  const tb = document.getElementById("themeBtn");
  tb && tb.addEventListener("click", () => { tb.classList.remove("spin"); void tb.offsetWidth; tb.classList.add("spin"); });
})();
