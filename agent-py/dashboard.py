#!/usr/bin/env python3
"""Read-only local web dashboard for tbaMUD memory map and live.log tail.

Stdlib only. Run:
    python3 agent-py/dashboard.py
Then open http://127.0.0.1:8787
"""

from __future__ import annotations

import argparse
import collections
import http.server
import json
import pathlib
import re
import urllib.parse
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_MEMORY = HERE / "memory_agy.json"
DEFAULT_LOG = HERE / "runs" / "live.log"

DIR_DELTAS: dict[str, tuple[int, int, int]] = {
    "n": (0, -1, 0),
    "s": (0, 1, 0),
    "e": (1, 0, 0),
    "w": (-1, 0, 0),
    "u": (0, 0, 1),
    "d": (0, 0, -1),
}

LANDMARK_KEYWORDS = ("temple", "bakery", "weapon shop", "pet shop", "donation", "general store", "armory", "magic shop")

HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>tbaMUD Agent Dashboard</title>
<style>
  :root {
    --bg: #0f1419;
    --panel: #161d26;
    --border: #273240;
    --text: #e6edf3;
    --muted: #8b98a5;
    --accent: #38bdf8;
    --green: #4ade80;
    --yellow: #facc15;
    --red: #f87171;
    --purple: #c084fc;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    background: var(--bg);
    color: var(--text);
    height: 100vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 8px 14px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    font-size: 12px;
    flex-wrap: wrap;
  }
  .title { font-weight: 700; color: var(--accent); font-size: 14px; }
  .stats { display: flex; gap: 14px; color: var(--muted); flex-wrap: wrap; }
  .stats b { color: var(--text); }
  main {
    flex: 1;
    display: grid;
    grid-template-columns: 1.45fr 1fr;
    min-height: 0;
  }
  #map-pane {
    position: relative;
    background: radial-gradient(circle at 50% 50%, #131b24 0%, #0d1218 100%);
    border-right: 1px solid var(--border);
    overflow: hidden;
  }
  #map-canvas {
    width: 100%;
    height: 100%;
    display: block;
    cursor: grab;
  }
  #map-canvas:active { cursor: grabbing; }
  .map-controls {
    position: absolute;
    top: 10px;
    left: 10px;
    display: flex;
    gap: 6px;
    z-index: 2;
  }
  button {
    background: rgba(22, 29, 38, 0.92);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 4px 9px;
    font: inherit;
    font-size: 11px;
    cursor: pointer;
  }
  button:hover { border-color: var(--accent); }
  .legend {
    position: absolute;
    bottom: 10px;
    left: 10px;
    background: rgba(22, 29, 38, 0.9);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 11px;
    color: var(--muted);
    display: flex;
    gap: 12px;
  }
  .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 4px; vertical-align: middle; }
  #room-inspector {
    position: absolute;
    top: 10px;
    right: 10px;
    width: 280px;
    max-width: calc(100% - 20px);
    background: rgba(22, 29, 38, 0.95);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    font-size: 11px;
    display: none;
    z-index: 2;
  }
  #room-inspector h3 { margin: 0 0 6px; font-size: 12px; color: var(--accent); }
  #room-inspector .row { margin: 4px 0; color: var(--muted); word-break: break-word; }
  #room-inspector .row b { color: var(--text); }
  #side-pane {
    display: flex;
    flex-direction: column;
    min-height: 0;
    background: var(--panel);
  }
  .tabs {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 6px 10px;
    border-bottom: 1px solid var(--border);
    gap: 8px;
  }
  .tab-btns { display: flex; gap: 6px; }
  .tab-btn.active { border-color: var(--accent); color: var(--accent); }
  #log-view, #mobs-view, #score-view, #eq-view, #inv-view {
    flex: 1;
    overflow: auto;
    padding: 10px 12px;
    font-size: 11.5px;
    line-height: 1.45;
  }
  #mobs-view, #score-view, #eq-view, #inv-view { display: none; }
  .log-line { white-space: pre-wrap; word-break: break-word; }
  .log-apfel { color: var(--accent); }
  .log-cmd { color: var(--green); }
  .log-banner { color: var(--purple); font-weight: 600; }
  .log-err { color: var(--red); }
  .log-reload { color: var(--yellow); font-weight: 600; }
  .log-dim { color: var(--muted); }
  table { width: 100%; border-collapse: collapse; font-size: 11px; }
  th, td { text-align: left; padding: 4px 6px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); position: sticky; top: 0; background: var(--panel); }
  .safe { color: var(--green); }
  .unsafe { color: var(--red); }
  pre.score-box {
    margin: 0;
    padding: 10px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 6px;
    white-space: pre-wrap;
  }
</style>
</head>
<body>
<header>
  <span class="title">tbaMUD Agent Dashboard</span>
  <div class="stats">
    <span>Room: <b id="st-room">-</b></span>
    <span>Rooms: <b id="st-rooms">0</b></span>
    <span>Layer: <b id="st-layer">z=0</b></span>
    <span>Log: <b id="st-ver">-</b></span>
    <span>Updated: <b id="st-time">-</b></span>
  </div>
</header>
<main>
  <section id="map-pane">
    <div class="map-controls">
      <button id="btn-center">Center</button>
      <button id="btn-zin">+</button>
      <button id="btn-zout">-</button>
      <button id="btn-zup">Up (z+1)</button>
      <button id="btn-zdn">Down (z-1)</button>
    </div>
    <canvas id="map-canvas"></canvas>
    <div id="room-inspector"></div>
    <div class="legend">
      <span><span class="dot" style="background:#38bdf8"></span>Current</span>
      <span><span class="dot" style="background:#facc15"></span>Landmark</span>
      <span><span class="dot" style="background:#f97316"></span>Unexplored exit</span>
      <span><span class="dot" style="background:#f87171"></span>Failed exit</span>
      <span><span class="dot" style="background:#c084fc"></span>Stairs (u/d)</span>
    </div>
  </section>
  <section id="side-pane">
    <div class="tabs">
      <div class="tab-btns">
        <button class="tab-btn active" data-tab="log">live.log</button>
        <button class="tab-btn" data-tab="mobs">Monsters</button>
        <button class="tab-btn" data-tab="score">Score</button>
        <button class="tab-btn" data-tab="eq">Equipment</button>
        <button class="tab-btn" data-tab="inv">Inventory</button>
      </div>
      <label style="font-size:11px;color:var(--muted);cursor:pointer;">
        <input type="checkbox" id="chk-autoscroll" checked> Auto-scroll
      </label>
    </div>
    <div id="log-view"></div>
    <form id="override-form" style="display:flex;gap:6px;padding:8px 10px;border-top:1px solid var(--border);background:var(--bg);">
      <input id="override-input" type="text" placeholder="Manual override command (e.g. flee, recall, score)..." style="flex:1;background:var(--panel);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:5px 8px;font:inherit;font-size:11.5px;">
      <button type="submit">Send</button>
    </form>
    <div id="mobs-view"></div>
    <div id="score-view"></div>
    <div id="eq-view"></div>
    <div id="inv-view"></div>
  </section>
</main>
<script>
const canvas = document.getElementById('map-canvas');
const ctx = canvas.getContext('2d');
let state = null;
let layout = { nodes: [], byKey: {} };
let view = { x: 0, y: 0, scale: 1, z: 0, initialized: false };
let dragging = false, dragMoved = false, lastX = 0, lastY = 0;
let selectedKey = null;

function shortTitle(key) {
  return (key || '').split(' | ')[0].split(' [')[0];
}

function isLandmark(key) {
  const t = shortTitle(key).toLowerCase();
  return ['temple', 'bakery', 'weapon shop', 'pet shop', 'donation', 'general store', 'armory', 'magic shop'].some(k => t.includes(k));
}

function buildLayout(rooms, currentRoom) {
  const byKey = {};
  const occupied = new Set();
  const keys = Object.keys(rooms || {});
  if (!keys.length) return { nodes: [], byKey };

  const deltas = { n:[0,-1,0], s:[0,1,0], e:[1,0,0], w:[-1,0,0], u:[0,0,1], d:[0,0,-1] };
  const roots = [];
  const temple = keys.find(k => k.toLowerCase().startsWith('the temple of midgaard'));
  if (temple) roots.push(temple);
  if (currentRoom && rooms[currentRoom] && !roots.includes(currentRoom)) roots.push(currentRoom);
  for (const k of keys) if (!roots.includes(k)) roots.push(k);

  let compOffsetX = 0;
  for (const root of roots) {
    if (byKey[root]) continue;
    const queue = [[root, compOffsetX, 0, 0]];
    let maxX = compOffsetX;
    while (queue.length) {
      const [key, x, y, z] = queue.shift();
      if (byKey[key]) continue;
      let px = x, py = y;
      let step = 0;
      while (occupied.has(`${px},${py},${z}`) && step < 40) {
        step++;
        px = x + ((step % 2 === 0 ? -1 : 1) * Math.ceil(step / 2));
        py = y + (step % 3 === 0 ? 1 : 0);
      }
      occupied.add(`${px},${py},${z}`);
      byKey[key] = { key, x: px, y: py, z, info: rooms[key] };
      if (px > maxX) maxX = px;
      const nb = (rooms[key] && rooms[key].neighbors) || {};
      for (const [d, dst] of Object.entries(nb)) {
        if (!rooms[dst] || byKey[dst] || !deltas[d]) continue;
        const [dx, dy, dz] = deltas[d];
        queue.push([dst, px + dx, py + dy, z + dz]);
      }
    }
    compOffsetX = maxX + 3;
  }
  return { nodes: Object.values(byKey), byKey };
}

function resizeCanvas() {
  const dpr = window.devicePixelRatio || 1;
  const r = canvas.getBoundingClientRect();
  canvas.width = Math.max(1, Math.floor(r.width * dpr));
  canvas.height = Math.max(1, Math.floor(r.height * dpr));
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  drawMap();
}

function centerOn(key) {
  const n = layout.byKey[key];
  const r = canvas.getBoundingClientRect();
  if (!n) {
    view.x = r.width / 2;
    view.y = r.height / 2;
    return;
  }
  view.z = n.z;
  const spacing = 52;
  view.x = r.width / 2 - n.x * spacing * view.scale;
  view.y = r.height / 2 - n.y * spacing * view.scale;
  document.getElementById('st-layer').textContent = `z=${view.z}`;
}

function drawMap() {
  const r = canvas.getBoundingClientRect();
  ctx.clearRect(0, 0, r.width, r.height);
  if (!state) return;

  const spacing = 52;
  const boxW = 30, boxH = 20;
  const toScreen = (nx, ny) => [nx * spacing * view.scale + view.x, ny * spacing * view.scale + view.y];
  const layerNodes = layout.nodes.filter(n => n.z === view.z);

  ctx.save();
  // Edges
  for (const n of layerNodes) {
    const [sx, sy] = toScreen(n.x, n.y);
    const nb = n.info.neighbors || {};
    const failed = new Set(n.info.failed || []);
    const exits = n.info.exits || [];
    for (const ex of exits) {
      const dstKey = nb[ex];
      const dst = dstKey ? layout.byKey[dstKey] : null;
      if (dst && dst.z === view.z) {
        const [tx, ty] = toScreen(dst.x, dst.y);
        ctx.strokeStyle = '#334155';
        ctx.lineWidth = Math.max(1, 1.5 * view.scale);
        ctx.beginPath();
        ctx.moveTo(sx, sy);
        ctx.lineTo(tx, ty);
        ctx.stroke();
      } else if (!dst && ['n','s','e','w'].includes(ex)) {
        const dmap = { n:[0,-1], s:[0,1], e:[1,0], w:[-1,0] };
        const [dx, dy] = dmap[ex];
        const len = 18 * view.scale;
        ctx.strokeStyle = failed.has(ex) ? '#f87171' : '#f97316';
        ctx.lineWidth = Math.max(1, 1.6 * view.scale);
        ctx.beginPath();
        ctx.moveTo(sx, sy);
        ctx.lineTo(sx + dx * len, sy + dy * len);
        ctx.stroke();
      }
    }
  }

  // Nodes
  for (const n of layerNodes) {
    const [sx, sy] = toScreen(n.x, n.y);
    const w = boxW * view.scale, h = boxH * view.scale;
    const isCurrent = n.key === state.current_room;
    const isSelected = n.key === selectedKey;
    const landmark = isLandmark(n.key);
    const exits = n.info.exits || [];
    const hasStairs = exits.includes('u') || exits.includes('d');

    ctx.fillStyle = isCurrent ? '#0c4a6e' : (landmark ? '#422006' : '#1e293b');
    ctx.strokeStyle = isCurrent ? '#38bdf8' : (isSelected ? '#e6edf3' : (landmark ? '#facc15' : (hasStairs ? '#c084fc' : '#475569')));
    ctx.lineWidth = isCurrent || isSelected ? 2.2 : 1.2;
    ctx.beginPath();
    ctx.roundRect(sx - w/2, sy - h/2, w, h, 4 * view.scale);
    ctx.fill();
    ctx.stroke();

    if (view.scale >= 0.72) {
      ctx.fillStyle = isCurrent ? '#e0f2fe' : '#cbd5e1';
      ctx.font = `${Math.max(8, 8.5 * view.scale)}px ui-monospace, monospace`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      const label = shortTitle(n.key).replace(/^The\s+/i, '').slice(0, 7);
      ctx.fillText(label, sx, sy);
    }
  }
  ctx.restore();
}

function showInspector(key) {
  const el = document.getElementById('room-inspector');
  const n = layout.byKey[key];
  if (!n) { el.style.display = 'none'; return; }
  const nb = Object.entries(n.info.neighbors || {}).map(([d, k]) => `${d}→${shortTitle(k)}`).join(', ') || 'none';
  const failed = (n.info.failed || []).join(', ') || 'none';
  el.innerHTML = `
    <h3>${shortTitle(key)}</h3>
    <div class="row"><b>Layer:</b> z=${n.z}</div>
    <div class="row"><b>Exits:</b> ${(n.info.exits || []).join(', ') || 'none'}</div>
    <div class="row"><b>Neighbors:</b> ${nb}</div>
    <div class="row"><b>Failed:</b> ${failed}</div>
  `;
  el.style.display = 'block';
}

function renderLog(lines) {
  const el = document.getElementById('log-view');
  const html = (lines || []).map(line => {
    const esc = line.replace(/&/g,'&amp;').replace(/</g,'&lt;');
    let cls = 'log-line';
    if (esc.includes('[APFEL')) cls += ' log-apfel';
    else if (esc.includes('[CMD ->]')) cls += ' log-cmd';
    else if (esc.includes('=== ')) cls += ' log-banner';
    else if (esc.includes('[HOT RELOAD]')) cls += ' log-reload';
    else if (/error|failed|lost|dead|PANIC/i.test(esc)) cls += ' log-err';
    else if (esc.includes('[WAIT') || esc.includes('# version:')) cls += ' log-dim';
    return `<div class="${cls}">${esc}</div>`;
  }).join('');
  el.innerHTML = html;
  if (document.getElementById('chk-autoscroll').checked) {
    el.scrollTop = el.scrollHeight;
  }
}

let mobSort = { col: 'xp', dir: -1 };

function renderMobs(s) {
  const consider = s.mob_consider || {};
  const xp = s.mob_xp || {};
  const names = Array.from(new Set([...Object.keys(consider), ...Object.keys(xp)]));
  const safeRank = (n) => {
    const v = (consider[n] || {}).safe;
    return v === true ? 0 : (v === false ? 2 : 1);
  };
  names.sort((a, b) => {
    let cmp = 0;
    if (mobSort.col === 'xp') cmp = (xp[a] || 0) - (xp[b] || 0);
    else if (mobSort.col === 'safe') cmp = safeRank(a) - safeRank(b);
    else if (mobSort.col === 'consider') cmp = ((consider[a] || {}).verdict || '').localeCompare((consider[b] || {}).verdict || '');
    else cmp = a.localeCompare(b);
    if (cmp !== 0) return cmp * mobSort.dir;
    const sr = safeRank(a) - safeRank(b);
    return sr !== 0 ? sr : a.localeCompare(b);
  });
  const arrow = (col) => mobSort.col === col ? (mobSort.dir > 0 ? ' ▲' : ' ▼') : '';
  const rows = names.map(name => {
    const c = consider[name] || {};
    const safeCls = c.safe === true ? 'safe' : (c.safe === false ? 'unsafe' : '');
    const safeTxt = c.safe === true ? 'safe' : (c.safe === false ? 'avoid' : '-');
    return `<tr><td>${name}</td><td class="${safeCls}">${safeTxt}</td><td>${c.verdict || '-'}</td><td>${xp[name] ?? '-'}</td></tr>`;
  }).join('');
  const viewEl = document.getElementById('mobs-view');
  viewEl.innerHTML = `<table><thead><tr><th data-col="mob" style="cursor:pointer">Mob${arrow('mob')}</th><th data-col="safe" style="cursor:pointer">Safe${arrow('safe')}</th><th data-col="consider" style="cursor:pointer">Consider${arrow('consider')}</th><th data-col="xp" style="cursor:pointer">XP${arrow('xp')}</th></tr></thead><tbody>${rows}</tbody></table>`;
  viewEl.querySelectorAll('th[data-col]').forEach(th => {
    th.onclick = () => {
      const col = th.dataset.col;
      mobSort = mobSort.col === col ? { col, dir: -mobSort.dir } : { col, dir: col === 'xp' ? -1 : 1 };
      renderMobs(state || s);
    };
  });
}

function renderScore(s) {
  const deaths = (s.deaths || []).slice(-3).reverse().map(d =>
    `${d.ts || '?'} @ ${d.room || '?'} (cmd=${d.cmd || '?'}) — ${d.killer_hint || ''}`
  );
  const deathBox = deaths.length
    ? `\n\nRecent Deaths:\n${deaths.join('\n')}`
    : '';
  const runs = (s.recent_runs || []).slice(-5).reverse().map(r => {
    const rev = r.revisit_ratio !== undefined ? ` | Revisit ${(Number(r.revisit_ratio) * 100).toFixed(0)}%` : '';
    const ghost = r.ghost_exits !== undefined ? ` | Ghost ${r.ghost_exits}` : '';
    const guard = r.guard_intervention_rate !== undefined ? ` | Guard ${Number(r.guard_intervention_rate).toFixed(1)}%` : '';
    return `${r.timestamp || '?'} | ${r.model || '?'} | ${r.steps_run ?? '?'} steps | XP ${r.xp_gain >= 0 ? '+' : ''}${r.xp_gain ?? 0} (${r.xp_per_min ?? 0}/min) | Gold +${r.gold_gain ?? 0} | Kills ${r.kills ?? 0} | Deaths ${r.deaths ?? 0}${rev}${ghost}${guard}`;
  });
  const runsBox = runs.length
    ? `\n\nRecent Runs (summaries.jsonl):\n${runs.join('\n')}`
    : '';
  document.getElementById('score-view').innerHTML = `<pre class="score-box">${((s.score || 'No score yet.') + deathBox + runsBox).replace(/</g,'&lt;')}</pre>`;
}

function renderEquipment(s) {
  document.getElementById('eq-view').innerHTML = `<pre class="score-box">${(s.equipment || 'No equipment snapshot yet. Run eq in-game.').replace(/</g,'&lt;')}</pre>`;
}

function renderInventory(s) {
  document.getElementById('inv-view').innerHTML = `<pre class="score-box">${(s.inventory || 'No inventory snapshot yet.').replace(/</g,'&lt;')}</pre>`;
}

async function poll() {
  try {
    const res = await fetch('/api/state');
    state = await res.json();
    layout = buildLayout(state.rooms, state.current_room);
    if (!view.initialized) {
      view.initialized = true;
      centerOn(state.current_room || Object.keys(state.rooms)[0]);
    }
    document.getElementById('st-room').textContent = shortTitle(state.current_room) || '-';
    document.getElementById('st-rooms').textContent = state.room_count;
    document.getElementById('st-ver').textContent = state.version || '-';
    document.getElementById('st-time').textContent = new Date().toLocaleTimeString();
    renderLog(state.log_lines);
    renderMobs(state);
    renderScore(state);
    renderEquipment(state);
    renderInventory(state);
    if (selectedKey) showInspector(selectedKey);
    drawMap();
  } catch (err) {
    document.getElementById('st-ver').textContent = 'offline';
  }
}

canvas.addEventListener('mousedown', e => { dragging = true; dragMoved = false; lastX = e.clientX; lastY = e.clientY; });
window.addEventListener('mousemove', e => {
  if (!dragging) return;
  const dx = e.clientX - lastX, dy = e.clientY - lastY;
  if (Math.abs(dx) + Math.abs(dy) > 3) dragMoved = true;
  view.x += dx; view.y += dy;
  lastX = e.clientX; lastY = e.clientY;
  drawMap();
});
window.addEventListener('mouseup', e => {
  if (dragging && !dragMoved) {
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const spacing = 52;
    let best = null, bestDist = 20 * view.scale;
    for (const n of layout.nodes) {
      if (n.z !== view.z) continue;
      const sx = n.x * spacing * view.scale + view.x;
      const sy = n.y * spacing * view.scale + view.y;
      const d = Math.hypot(mx - sx, my - sy);
      if (d < bestDist) { bestDist = d; best = n.key; }
    }
    selectedKey = best;
    showInspector(best);
    drawMap();
  }
  dragging = false;
});
canvas.addEventListener('wheel', e => {
  e.preventDefault();
  const factor = e.deltaY < 0 ? 1.12 : 0.89;
  const rect = canvas.getBoundingClientRect();
  const mx = e.clientX - rect.left, my = e.clientY - rect.top;
  view.x = mx - (mx - view.x) * factor;
  view.y = my - (my - view.y) * factor;
  view.scale = Math.max(0.35, Math.min(2.6, view.scale * factor));
  drawMap();
}, { passive: false });

document.getElementById('btn-center').onclick = () => { if (state) { centerOn(state.current_room || Object.keys(state.rooms)[0]); drawMap(); } };
document.getElementById('btn-zin').onclick = () => { view.scale = Math.min(2.6, view.scale * 1.2); drawMap(); };
document.getElementById('btn-zout').onclick = () => { view.scale = Math.max(0.35, view.scale * 0.83); drawMap(); };
document.getElementById('btn-zup').onclick = () => { view.z += 1; document.getElementById('st-layer').textContent = `z=${view.z}`; drawMap(); };
document.getElementById('btn-zdn').onclick = () => { view.z -= 1; document.getElementById('st-layer').textContent = `z=${view.z}`; drawMap(); };

document.querySelectorAll('.tab-btn').forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const tab = btn.dataset.tab;
    document.getElementById('log-view').style.display = tab === 'log' ? 'block' : 'none';
    document.getElementById('override-form').style.display = tab === 'log' ? 'flex' : 'none';
    document.getElementById('mobs-view').style.display = tab === 'mobs' ? 'block' : 'none';
    document.getElementById('score-view').style.display = tab === 'score' ? 'block' : 'none';
    document.getElementById('eq-view').style.display = tab === 'eq' ? 'block' : 'none';
    document.getElementById('inv-view').style.display = tab === 'inv' ? 'block' : 'none';
  };
});

document.getElementById('override-form').addEventListener('submit', async e => {
  e.preventDefault();
  const input = document.getElementById('override-input');
  const cmd = input.value.trim();
  if (!cmd) return;
  input.value = '';
  try {
    const res = await fetch('/api/override', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ command: cmd }),
    });
    if (!res.ok) throw new Error('failed');
    input.placeholder = `Queued: ${cmd}`;
    setTimeout(() => { input.placeholder = 'Manual override command (e.g. flee, recall, score)...'; }, 2000);
  } catch (err) {
    input.placeholder = 'Override failed (server offline?)';
  }
});

window.addEventListener('resize', resizeCanvas);
resizeCanvas();
poll();
setInterval(poll, 1500);
</script>
</body>
</html>
"""


def _tail_log(log_path: pathlib.Path, max_lines: int = 160) -> tuple[str, list[str]]:
    if not log_path.exists():
        return "missing", []
    version = "unknown"
    tail: collections.deque[str] = collections.deque(maxlen=max_lines)
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, raw in enumerate(fh):
                line = raw.rstrip("\n")
                if idx == 0 and line.startswith("# version: "):
                    version = line[len("# version: "):]
                tail.append(line)
    except OSError:
        return "error", []
    return version, list(tail)


def _infer_current_room(rooms: dict[str, Any], log_lines: list[str]) -> str | None:
    for line in reversed(log_lines):
        m = re.search(r"->\s+(.+?\[[^\]]+\])", line)
        if m and m.group(1).strip() in rooms:
            return m.group(1).strip()
        m2 = re.search(r"Arrived at\s+(.+?\[[^\]]+\])", line)
        if m2 and m2.group(1).strip() in rooms:
            return m2.group(1).strip()
    if not rooms:
        return None
    return max(rooms.items(), key=lambda kv: float(kv[1].get("updated_at", 0.0)))[0]


def _infer_latest_block(log_lines: list[str], header: str) -> str:
    """Scan live.log backwards for the most recent server block containing `header`."""
    for idx in range(len(log_lines) - 1, -1, -1):
        if header not in log_lines[idx]:
            continue
        start = idx
        while start > 0 and not re.match(r"^\[\d{2}:\d{2}:\d{2}\]\s+\[SERVER\]", log_lines[start]):
            start -= 1
        end = idx + 1
        while end < len(log_lines) and not re.match(r"^\[\d{2}:\d{2}:\d{2}\]\s+\[(?:APFEL|CMD|===|WAIT)", log_lines[end]):
            end += 1
        cleaned = [re.sub(r"^\[\d{2}:\d{2}:\d{2}\]\s*(?:\[SERVER\]\s*)?", "", l) for l in log_lines[start:end]]
        return "\n".join(l for l in cleaned if l or cleaned.index(l) > 0).strip()
    return ""


def _load_recent_runs(summaries_path: pathlib.Path, limit: int = 10) -> list[dict[str, Any]]:
    if not summaries_path.exists():
        return []
    rows: collections.deque[dict[str, Any]] = collections.deque(maxlen=limit)
    try:
        with summaries_path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return list(rows)


def load_dashboard_state(memory_path: pathlib.Path, log_path: pathlib.Path) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if memory_path.exists():
        try:
            data = json.loads(memory_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
    rooms = data.get("rooms", {}) if isinstance(data, dict) else {}
    version, log_lines = _tail_log(log_path)
    current_room = _infer_current_room(rooms, log_lines)
    return {
        "version": version,
        "room_count": len(rooms),
        "current_room": current_room,
        "rooms": rooms,
        "score": data.get("latest_score", ""),
        "equipment": data.get("latest_equipment") or _infer_latest_block(log_lines, "You are using:"),
        "inventory": data.get("latest_inventory") or _infer_latest_block(log_lines, "You are carrying:"),
        "mob_consider": data.get("mob_consider", {}),
        "mob_xp": data.get("mob_xp", {}),
        "mob_yield": data.get("mob_yield", {}),
        "deaths": data.get("deaths", [])[-5:],
        "recent_runs": _load_recent_runs(log_path.parent / "summaries.jsonl", limit=10),
        "log_lines": log_lines,
    }


def make_handler(memory_path: pathlib.Path, log_path: pathlib.Path):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path == "/" or path == "/index.html":
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/state":
                payload = json.dumps(load_dashboard_state(memory_path, log_path)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path != "/api/override":
                self.send_response(404)
                self.end_headers()
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                cmd = str(body.get("command", "")).strip()
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
                self.send_response(400)
                self.end_headers()
                return
            if not cmd or "\n" in cmd or "\r" in cmd:
                self.send_response(400)
                self.end_headers()
                return
            queue_path = log_path.parent / "override.queue"
            queue_path.parent.mkdir(parents=True, exist_ok=True)
            with queue_path.open("a", encoding="utf-8") as fh:
                fh.write(cmd + "\n")
            resp = json.dumps({"ok": True, "queued": cmd}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Local web dashboard for tbaMUD agent map and live.log")
    parser.add_argument("--memory", type=pathlib.Path, default=DEFAULT_MEMORY)
    parser.add_argument("--log", type=pathlib.Path, default=DEFAULT_LOG)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()

    server = http.server.ThreadingHTTPServer((args.host, args.port), make_handler(args.memory, args.log))
    print(f"Dashboard running at http://{args.host}:{args.port} (memory={args.memory}, log={args.log})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
