/* Zero-dependency high-precision SVG chart renderer for TailEdge */
window.TailCharts = (() => {
  const SVG_NS = "http://www.w3.org/2000/svg";

  function el(tag, attrs = {}, text = null) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      node.setAttribute(k, String(v));
    }
    if (text !== null) node.textContent = text;
    return node;
  }

  function fmtVal(v) {
    if (v === 0) return "$0";
    const abs = Math.abs(v);
    if (abs >= 1e6) return "$" + (v / 1e6).toFixed(2) + "M";
    if (abs >= 1e3) return "$" + (v / 1e3).toFixed(1) + "k";
    if (abs >= 1) return "$" + v.toFixed(2);
    if (abs >= 0.001) return "$" + v.toFixed(5);
    return "$" + v.toExponential(2);
  }

  function fmtTime(ts) {
    const d = new Date(ts * 1000);
    const m = String(d.getUTCMonth() + 1).padStart(2, "0");
    const day = String(d.getUTCDate()).padStart(2, "0");
    const hr = String(d.getUTCHours()).padStart(2, "0");
    return `${m}-${day} ${hr}:00`;
  }

  function renderMultiLine(container, config) {
    container.innerHTML = "";
    const { data, lines, band = null, height = 290 } = config;
    if (!data || data.length < 2) {
      container.innerHTML = `<div class="loading">Not enough historical bars to plot.</div>`;
      return;
    }

    const width = Math.max(container.clientWidth || 720, 420);
    const pad = { top: 18, right: 16, bottom: 28, left: 74 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;

    let minY = Infinity;
    let maxY = -Infinity;
    for (const row of data) {
      for (const ln of lines) {
        const val = Number(row[ln.key]);
        if (Number.isFinite(val)) {
          if (val < minY) minY = val;
          if (val > maxY) maxY = val;
        }
      }
    }
    if (band) {
      minY = Math.min(minY, band.min);
      maxY = Math.max(maxY, band.max);
    }
    if (!Number.isFinite(minY) || !Number.isFinite(maxY)) return;
    if (maxY === minY) {
      maxY *= 1.05;
      minY *= 0.95;
    }
    const span = maxY - minY;
    minY = Math.max(0, minY - span * 0.06);
    maxY = maxY + span * 0.06;

    const xOf = (i) => pad.left + (i / (data.length - 1)) * plotW;
    const yOf = (v) => pad.top + ((maxY - v) / (maxY - minY)) * plotH;

    const svg = el("svg", {
      viewBox: `0 0 ${width} ${height}`,
      width: "100%",
      height: height,
      style: "display:block;overflow:visible;",
    });

    // Horizontal gridlines & Y ticks
    const yTicks = 5;
    for (let t = 0; t <= yTicks; t++) {
      const val = minY + ((maxY - minY) * t) / yTicks;
      const y = yOf(val);
      svg.appendChild(
        el("line", {
          x1: pad.left,
          y1: y,
          x2: width - pad.right,
          y2: y,
          stroke: "#1d2636",
          "stroke-width": 1,
        })
      );
      svg.appendChild(
        el(
          "text",
          {
            x: pad.left - 8,
            y: y + 4,
            "text-anchor": "end",
            fill: "#68768a",
            "font-family": "ui-monospace, Menlo, monospace",
            "font-size": 10,
          },
          fmtVal(val)
        )
      );
    }

    // Optional CLMM range band [p_min, p_max]
    if (band) {
      const yTop = Math.max(pad.top, Math.min(pad.top + plotH, yOf(band.max)));
      const yBot = Math.max(pad.top, Math.min(pad.top + plotH, yOf(band.min)));
      if (yBot > yTop) {
        svg.appendChild(
          el("rect", {
            x: pad.left,
            y: yTop,
            width: plotW,
            height: yBot - yTop,
            fill: "rgba(141, 198, 63, 0.11)",
          })
        );
      }
      const compressed = Math.abs(yBot - yTop) < 18;
      for (const [bVal, bLbl] of [
        [band.max, `P_max ${fmtVal(band.max)}`],
        [band.min, `P_min ${fmtVal(band.min)}`],
      ]) {
        const by = yOf(bVal);
        svg.appendChild(
          el("line", {
            x1: pad.left,
            y1: by,
            x2: width - pad.right,
            y2: by,
            stroke: "#8dc63f",
            "stroke-dasharray": "4 4",
            "stroke-width": 1,
            opacity: 0.75,
          })
        );
        if (!compressed) {
          svg.appendChild(
            el(
              "text",
              {
                x: width - pad.right - 4,
                y: by - 4,
                "text-anchor": "end",
                fill: "#8dc63f",
                "font-family": "ui-monospace, Menlo, monospace",
                "font-size": 10,
              },
              bLbl
            )
          );
        }
      }
      if (compressed) {
        svg.appendChild(
          el(
            "text",
            {
              x: width - pad.right - 4,
              y: Math.max(pad.top + 12, yTop - 6),
              "text-anchor": "end",
              fill: "#8dc63f",
              "font-family": "ui-monospace, Menlo, monospace",
              "font-size": 10,
            },
            `CLMM Range [${fmtVal(band.min)} – ${fmtVal(band.max)}]`
          )
        );
      }
    }

    // X ticks (adaptive density so narrow charts never collide)
    const maxTicks = plotW < 440 ? 2 : 4;
    const xCount = Math.min(maxTicks, data.length - 1);
    for (let k = 0; k <= xCount; k++) {
      const idx = Math.round((k / xCount) * (data.length - 1));
      const x = xOf(idx);
      svg.appendChild(
        el(
          "text",
          {
            x,
            y: height - 6,
            "text-anchor": k === 0 ? "start" : k === xCount ? "end" : "middle",
            fill: "#68768a",
            "font-family": "ui-monospace, Menlo, monospace",
            "font-size": 10,
          },
          fmtTime(data[idx].ts)
        )
      );
    }

    // Series paths
    for (const ln of lines) {
      let d = "";
      for (let i = 0; i < data.length; i++) {
        const val = Number(data[i][ln.key]);
        if (!Number.isFinite(val)) continue;
        const cmd = d === "" ? "M" : "L";
        d += `${cmd}${xOf(i).toFixed(1)},${yOf(val).toFixed(1)} `;
      }
      svg.appendChild(
        el("path", {
          d,
          fill: "none",
          stroke: ln.color,
          "stroke-width": ln.width || 2,
          ...(ln.dashed ? { "stroke-dasharray": "5 4" } : {}),
        })
      );
      // Terminal value dot
      const lastIdx = data.length - 1;
      const lastVal = Number(data[lastIdx][ln.key]);
      if (Number.isFinite(lastVal)) {
        svg.appendChild(
          el("circle", {
            cx: xOf(lastIdx),
            cy: yOf(lastVal),
            r: 3.5,
            fill: ln.color,
          })
        );
      }
    }

    container.appendChild(svg);
  }

  return { renderMultiLine, fmtVal, fmtTime };
})();
