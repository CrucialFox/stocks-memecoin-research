/* Minimal SVG line charts: one y-axis, recessive grid, 2px lines, crosshair + tooltip,
   legend for >=2 series plus direct end labels (<=4 series). Colors come from CSS tokens. */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs = {}) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    return n;
  };
  const tip = () => document.getElementById("tooltip");

  function niceTicks(min, max, n = 4) {
    if (!isFinite(min) || !isFinite(max)) return [];
    if (min === max) { min -= 1; max += 1; }
    const span = max - min, step0 = span / n;
    const mag = Math.pow(10, Math.floor(Math.log10(step0)));
    const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => span / s <= n + 0.5) || mag * 10;
    const out = [];
    for (let v = Math.ceil(min / step) * step; v <= max + 1e-9; v += step) out.push(+v.toFixed(10));
    return out;
  }

  function fmtDate(ms) {
    const d = new Date(ms);
    return d.toISOString().slice(0, 10);
  }

  /** series: [{name, color: 'var(--series-1)', points: [[ms, y], ...]}] */
  function lineChart(container, series, opts = {}) {
    container.textContent = "";
    container.classList.add("chart");
    series = series.filter(s => s.points && s.points.length);
    if (!series.length) {
      const p = document.createElement("p"); p.className = "empty"; p.textContent = opts.empty || "No data to chart.";
      container.appendChild(p); return;
    }
    const W = opts.width || 760, H = opts.height || 240, pad = { l: 56, r: series.length > 1 && series.length <= 4 ? 96 : 16, t: 10, b: 26 };
    const fy = opts.yFormat || (v => v.toFixed(2));
    let xs = [], ys = [];
    series.forEach(s => s.points.forEach(([x, y]) => { if (y != null && isFinite(y)) { xs.push(x); ys.push(y); } }));
    const x0 = Math.min(...xs), x1 = Math.max(...xs);
    let y0 = Math.min(...ys), y1 = Math.max(...ys);
    if (opts.baseline != null) { y0 = Math.min(y0, opts.baseline); y1 = Math.max(y1, opts.baseline); }
    const yp = (y1 - y0) * 0.06 || 1; y0 -= yp; y1 += yp;
    const X = x => pad.l + (x - x0) / ((x1 - x0) || 1) * (W - pad.l - pad.r);
    const Y = y => pad.t + (1 - (y - y0) / ((y1 - y0) || 1)) * (H - pad.t - pad.b);
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.label || "line chart" });
    // grid + y ticks
    for (const t of niceTicks(y0, y1, 4)) {
      svg.appendChild(el("line", { x1: pad.l, x2: W - pad.r, y1: Y(t), y2: Y(t), stroke: "var(--grid)", "stroke-width": 1 }));
      const tx = el("text", { x: pad.l - 6, y: Y(t) + 4, "text-anchor": "end", "font-size": 11, fill: "var(--muted)" });
      tx.textContent = fy(t); svg.appendChild(tx);
    }
    if (opts.baseline != null) svg.appendChild(el("line", { x1: pad.l, x2: W - pad.r, y1: Y(opts.baseline), y2: Y(opts.baseline), stroke: "var(--axis)", "stroke-width": 1 }));
    // x ticks (dates)
    const nx = 5;
    for (let i = 0; i <= nx; i++) {
      const xv = x0 + (x1 - x0) * i / nx;
      const tx = el("text", { x: X(xv), y: H - 6, "text-anchor": i === 0 ? "start" : i === nx ? "end" : "middle", "font-size": 11, fill: "var(--muted)" });
      tx.textContent = fmtDate(xv); svg.appendChild(tx);
    }
    svg.appendChild(el("line", { x1: pad.l, x2: W - pad.r, y1: H - pad.b, y2: H - pad.b, stroke: "var(--axis)", "stroke-width": 1 }));
    // lines
    series.forEach(s => {
      const d = s.points.filter(p => p[1] != null && isFinite(p[1])).map((p, i) => `${i ? "L" : "M"}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join("");
      svg.appendChild(el("path", { d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    });
    // direct end labels (<=4 series), nudged apart
    if (series.length > 1 && series.length <= 4) {
      const ends = series.map(s => { const p = s.points[s.points.length - 1]; return { s, y: Y(p[1]) }; }).sort((a, b) => a.y - b.y);
      for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 13) ends[i].y = ends[i - 1].y + 13;
      ends.forEach(e => {
        const t = el("text", { x: W - pad.r + 6, y: e.y + 4, "font-size": 11, fill: "var(--ink-2)" });
        t.textContent = e.s.name.length > 14 ? e.s.name.slice(0, 13) + "…" : e.s.name; svg.appendChild(t);
      });
    }
    // crosshair + tooltip
    const cross = el("line", { y1: pad.t, y2: H - pad.b, stroke: "var(--axis)", "stroke-width": 1, visibility: "hidden" });
    svg.appendChild(cross);
    const dots = series.map(s => { const c = el("circle", { r: 4, fill: s.color, stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" }); svg.appendChild(c); return c; });
    const hit = el("rect", { x: pad.l, y: pad.t, width: W - pad.l - pad.r, height: H - pad.t - pad.b, fill: "transparent" });
    svg.appendChild(hit);
    const nearest = (pts, x) => { let lo = 0, hi = pts.length - 1; while (hi - lo > 1) { const m = (lo + hi) >> 1; if (pts[m][0] < x) lo = m; else hi = m; } return Math.abs(pts[lo][0] - x) < Math.abs(pts[hi][0] - x) ? pts[lo] : pts[hi]; };
    hit.addEventListener("mousemove", ev => {
      const r = svg.getBoundingClientRect();
      const sx = (ev.clientX - r.left) / r.width * W;
      const xv = x0 + (sx - pad.l) / (W - pad.l - pad.r) * (x1 - x0);
      cross.setAttribute("x1", sx); cross.setAttribute("x2", sx); cross.setAttribute("visibility", "visible");
      const t = tip(); t.textContent = "";
      const head = document.createElement("div"); head.className = "t"; head.textContent = fmtDate(xv); t.appendChild(head);
      series.forEach((s, i) => {
        const p = nearest(s.points, xv);
        dots[i].setAttribute("cx", X(p[0])); dots[i].setAttribute("cy", Y(p[1])); dots[i].setAttribute("visibility", "visible");
        const row = document.createElement("div");
        const sw = document.createElement("span"); sw.style.cssText = `display:inline-block;width:10px;height:3px;margin-right:6px;vertical-align:middle;background:${s.color}`;
        row.appendChild(sw); row.appendChild(document.createTextNode(`${s.name}: ${fy(p[1])}`));
        t.appendChild(row);
      });
      t.hidden = false;
      t.style.left = Math.min(window.innerWidth - 290, ev.clientX + 14) + "px";
      t.style.top = (ev.clientY + 14) + "px";
    });
    hit.addEventListener("mouseleave", () => { tip().hidden = true; cross.setAttribute("visibility", "hidden"); dots.forEach(d => d.setAttribute("visibility", "hidden")); });
    container.appendChild(svg);
    if (series.length > 1) {
      const lg = document.createElement("div"); lg.className = "legend";
      series.forEach(s => { const it = document.createElement("span"); const i = document.createElement("i"); i.style.background = s.color; it.appendChild(i); it.appendChild(document.createTextNode(s.name)); lg.appendChild(it); });
      container.appendChild(lg);
    }
    if (opts.caption) { const c = document.createElement("div"); c.className = "muted small"; c.textContent = opts.caption; container.appendChild(c); }
  }

  function sparkline(values) {
    const v = (values || []).filter(x => x != null && isFinite(x));
    const svg = el("svg", { viewBox: "0 0 100 28", preserveAspectRatio: "none", class: "spark", "aria-hidden": "true" });
    if (v.length < 2) return svg;
    const mn = Math.min(...v), mx = Math.max(...v);
    const d = v.map((y, i) => `${i ? "L" : "M"}${(i / (v.length - 1) * 100).toFixed(2)},${(26 - (y - mn) / ((mx - mn) || 1) * 24).toFixed(2)}`).join("");
    svg.appendChild(el("path", { d, fill: "none", stroke: "var(--series-1)", "stroke-width": 1.5, "vector-effect": "non-scaling-stroke" }));
    return svg;
  }

  window.Charts = { lineChart, sparkline };
})();
