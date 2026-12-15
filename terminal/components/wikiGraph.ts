// Layout and label placement for the wiki graph. Pure functions: no DOM, deterministic output.

export type Pt = { x: number; y: number };
export type Edge = { from: string; to: string };

// Fruchterman-Reingold with deterministic start positions. `anchor` is pinned to the centre.
export function layout(ids: string[], edges: Edge[], anchor?: string): Map<string, Pt> {
  const n = ids.length;
  const index = new Map(ids.map((id, i) => [id, i]));
  const px = new Float64Array(n);
  const py = new Float64Array(n);
  const spread = 60 * Math.sqrt(Math.max(n, 1));
  ids.forEach((id, i) => {
    // Golden-angle spiral: well-connected nodes (listed first) start near the middle.
    const r = id === anchor ? 0 : spread * Math.sqrt((i + 1) / n);
    px[i] = r * Math.cos(i * 2.39996) * 1.35;
    py[i] = r * Math.sin(i * 2.39996);
  });
  const links = edges
    .map((e) => [index.get(e.from), index.get(e.to)] as const)
    .filter((l): l is readonly [number, number] => l[0] !== undefined && l[1] !== undefined && l[0] !== l[1]);
  const ideal = 60;
  const pinned = anchor === undefined ? -1 : (index.get(anchor) ?? -1);
  const dx = new Float64Array(n);
  const dy = new Float64Array(n);
  const steps = n > 90 ? 160 : 300;
  for (let step = 0; step < steps; step++) {
    const heat = ideal * 1.6 * (1 - step / steps) + 1;
    dx.fill(0);
    dy.fill(0);
    for (let i = 0; i < n; i++)
      for (let j = i + 1; j < n; j++) {
        let ex = px[i] - px[j];
        let ey = py[i] - py[j];
        let d = Math.hypot(ex, ey);
        if (d < 0.01) {
          ex = (i % 2 ? 1 : -1) * 0.5;
          ey = 0.3;
          d = Math.hypot(ex, ey);
        }
        // Repulsion falls off with distance; a hard floor keeps circles from touching.
        const f = (ideal * ideal) / d + (d < 42 ? (42 - d) * 2 : 0);
        dx[i] += (ex / d) * f;
        dy[i] += (ey / d) * f;
        dx[j] -= (ex / d) * f;
        dy[j] -= (ey / d) * f;
      }
    for (const [a, b] of links) {
      const ex = px[a] - px[b];
      const ey = py[a] - py[b];
      const d = Math.hypot(ex, ey) || 0.01;
      const f = (d * d) / ideal;
      dx[a] -= (ex / d) * f;
      dy[a] -= (ey / d) * f;
      dx[b] += (ex / d) * f;
      dy[b] += (ey / d) * f;
    }
    for (let i = 0; i < n; i++) {
      dx[i] -= px[i] * 0.45; // gravity keeps detached pieces in view
      dy[i] -= py[i] * 0.6;
      const m = Math.hypot(dx[i], dy[i]) || 1;
      const s = Math.min(m, heat) / m;
      px[i] += i === pinned ? 0 : dx[i] * s;
      py[i] += i === pinned ? 0 : dy[i] * s;
    }
  }
  return new Map(ids.map((id, i) => [id, { x: px[i], y: py[i] }]));
}

export function bounds(points: Iterable<Pt>) {
  let x0 = Infinity,
    y0 = Infinity,
    x1 = -Infinity,
    y1 = -Infinity;
  for (const p of points) {
    x0 = Math.min(x0, p.x);
    y0 = Math.min(y0, p.y);
    x1 = Math.max(x1, p.x);
    y1 = Math.max(y1, p.y);
  }
  return x0 === Infinity ? { x0: -1, y0: -1, x1: 1, y1: 1 } : { x0, y0, x1, y1 };
}

export type View = { x: number; y: number; k: number };

// View that fits all points into a w×h viewport with room for labels.
export function fit(points: Iterable<Pt>, w: number, h: number): View {
  const b = bounds(points);
  const pad = 56;
  const bw = Math.max(b.x1 - b.x0, 1);
  const bh = Math.max(b.y1 - b.y0, 1);
  const k = Math.max(0.2, Math.min(2, (w - pad * 2) / bw, (h - pad * 2) / bh));
  return { k, x: w / 2 - ((b.x0 + b.x1) / 2) * k, y: h / 2 - ((b.y0 + b.y1) / 2) * k };
}

export function width(text: string, size: number) {
  let w = 0;
  for (const ch of text) w += ch.charCodeAt(0) >= 0x1100 ? size : size * 0.58;
  return w;
}

export function clip(text: string, max: number) {
  let w = 0;
  let out = '';
  for (const ch of text) {
    w += ch.charCodeAt(0) >= 0x1100 ? 2 : 1;
    if (w > max) return out + '…';
    out += ch;
  }
  return out;
}

export type Candidate = { id: string; x: number; y: number; r: number; text: string; priority: number };

// Greedy, highest priority first: a label is shown only if it overlaps no placed label or node circle.
// Coordinates are screen pixels, so the result depends on zoom but not on panning.
export function placeLabels(items: Candidate[], size: number, forced: Set<string>) {
  const boxes: [number, number, number, number][] = items.map((c) => [c.x - c.r, c.y - c.r, c.x + c.r, c.y + c.r]);
  const own = new Map(items.map((c, i) => [c.id, i]));
  const shown = new Set<string>();
  const hit = (b: [number, number, number, number], skip: number) =>
    boxes.some((o, i) => i !== skip && b[0] < o[2] && b[2] > o[0] && b[1] < o[3] && b[3] > o[1]);
  for (const c of [...items].sort((a, b) => b.priority - a.priority)) {
    const w = width(c.text, size) + 6;
    const box: [number, number, number, number] = [c.x - w / 2, c.y + c.r + 2, c.x + w / 2, c.y + c.r + size + 6];
    if (!forced.has(c.id) && hit(box, own.get(c.id)!)) continue;
    shown.add(c.id);
    boxes.push(box);
  }
  return shown;
}
