#!/usr/bin/env python3
"""Build a self-contained, seekable HTML replay viewer for one .osr.

Why: lazer's built-in viewer cannot seek, and no maintained third-party viewer
reads current lazer .osr files (osrparse 7.0.1 chokes on lazer's float
coordinates; circleguard's last release predates that). This re-uses the proven
parser in osu_replay.py and renders in the browser instead of a GUI toolkit.

Usage:
  python replay_view.py <file.osr> [--at 59.6:label,32.8:label] [--out x.html]
                        [--data-dir <dir>]
"""
import argparse, json, os, sys, io, math, bisect, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import osu_replay as R

# Legacy private-workspace layout: <workspace>/osu-map-stew/scripts/<this file>.
LEGACY_ROOT = os.path.dirname(os.path.dirname(HERE))


def resolve_data_dir(cli_value=None, quiet=False):
    """dataDir priority: --data-dir > OSU_STEW_DATA_DIR > ~/.osu-map-stew.

    Backward compatibility: only when the user did NOT explicitly choose a
    dataDir (default ~/.osu-map-stew) and it has no osu_api_config.json while
    the legacy workspace ROOT does, fall back to that ROOT. An explicit
    --data-dir / OSU_STEW_DATA_DIR is always respected, even without a config.
    """
    raw = cli_value or os.environ.get("OSU_STEW_DATA_DIR")
    explicit = bool(raw)
    data_dir = os.path.abspath(os.path.expanduser(raw or os.path.join("~", ".osu-map-stew")))
    if not os.path.exists(os.path.join(data_dir, "osu_api_config.json")):
        if not explicit and os.path.exists(os.path.join(LEGACY_ROOT, "osu_api_config.json")):
            if not quiet:
                print("[studio] using legacy workspace layout: %s" % LEGACY_ROOT, file=sys.stderr)
            return LEGACY_ROOT, True
        if explicit and not quiet:
            print("[studio] no osu_api_config.json in %s; using it anyway" % data_dir, file=sys.stderr)
    return data_dir, False


DATA_DIR, _LEGACY = resolve_data_dir(quiet=True)
CFG = os.path.join(DATA_DIR, "osu_api_config.json")
MAPS = os.path.join(DATA_DIR, "maps")
STUDIO = os.path.join(DATA_DIR, "studio")


def parse_map_full(path):
    """objects with slider end point: [(t, x, y, kind, ex, ey)]"""
    objs, sec = [], None
    for line in io.open(path, encoding="utf-8-sig", errors="replace").read().splitlines():
        ls = line.strip()
        if ls.startswith("[") and ls.endswith("]"):
            sec = ls[1:-1]
            continue
        if sec != "HitObjects" or not ls:
            continue
        a = ls.split(",")
        if len(a) < 5:
            continue
        try:
            x, y, t, ty = float(a[0]), float(a[1]), float(a[2]), int(a[3])
        except ValueError:
            continue
        if ty & 8:
            continue
        ex = ey = None
        if ty & 2:
            curve = a[5] if len(a) > 5 else ""
            pts = [p for p in curve.split("|")[1:] if ":" in p]
            if pts:
                try:
                    ex, ey = [float(v) for v in pts[-1].split(":")]
                except ValueError:
                    pass
        objs.append((t, x, y, "slider" if ty & 2 else "circle", ex, ey))
    objs.sort()
    return objs


def build(osr_path, points, cfg):
    h = R.parse_osr(osr_path)
    mp = R.get_map(h["md5"], cfg, MAPS)
    meta, _ = R.parse_map(mp)
    objs = parse_map_full(mp)

    frames = h["frames"]
    FT = [f[0] for f in frames]
    KX = [f[3] & 0x0F for f in frames]
    downs = [frames[i + 1][0] for i in range(len(frames) - 1) if KX[i + 1] and not KX[i]]

    def cur(t):
        i = max(0, min(bisect.bisect_right(FT, t) - 1, len(frames) - 1))
        return frames[i]

    # per-object precomputed metrics, same conventions as osu_replay.py
    out_objs = []
    for idx, (ot, ox, oy, kind, ex, ey) in enumerate(objs):
        cx, cy = cur(ot)[1], cur(ot)[2]
        aim_px = math.hypot(cx - ox, cy - oy)
        gap = (ot - objs[idx - 1][0]) if idx > 0 else None
        key_err = None
        if gap is not None and gap >= 300:
            j = bisect.bisect_left(downs, ot - 110)
            best = None
            while j < len(downs) and downs[j] <= ot + 110:
                v = downs[j] - ot
                if best is None or abs(v) < abs(best):
                    best = v
                j += 1
            if best is not None:
                key_err = best
        out_objs.append([round(ot, 1), round(ox, 1), round(oy, 1), kind,
                         round(aim_px / R.PX_PER_MM, 2),
                         None if key_err is None else round(key_err, 1),
                         None if ex is None else round(ex, 1),
                         None if ey is None else round(ey, 1)])

    data = {
        "cs": meta.get("cs") or 4.0,
        "map": "%s - %s [%s]" % (meta.get("artist", "?"), meta.get("title", "?"), meta.get("diff", "?")),
        "time_iso": R.ticks_to_iso(h.get("ts_ticks")),
        "acc": round(h["acc"], 2), "miss": h["miss"], "n100": h["n100"], "combo": h["combo"],
        "mods": h.get("mods"), "len_ms": round(FT[-1]),
        "frames": [[f[0], round(f[1], 1), round(f[2], 1), f[3] & 0x0F] for f in frames],
        "objs": out_objs,
        "points": points,
    }
    return data


TEMPLATE = r"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>replay view — __TITLE__</title>
<style>
:root{--bg:#12141a;--fg:#e8eaf0;--dim:#8b93a7;--acc:#ffd166}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:13px/1.5 "Segoe UI",system-ui,sans-serif}
header{padding:8px 14px;border-bottom:1px solid #262a35;display:flex;gap:16px;
flex-wrap:wrap;align-items:baseline}
h1{font-size:13px;font-weight:600;margin:0;color:var(--fg)}
.meta{color:var(--dim);font-size:12px}
#wrap{position:relative;max-width:1024px;margin:0 auto}
canvas{display:block;width:100%;background:#0b0d11;cursor:crosshair}
#hud{position:absolute;left:10px;top:10px;font:12px/1.6 Consolas,monospace;
color:var(--fg);text-shadow:0 1px 3px #000;pointer-events:none;white-space:pre}
#hud b{color:var(--acc)}
.bar{display:flex;gap:8px;align-items:center;max-width:1024px;margin:6px auto;padding:0 2px}
input[type=range]{flex:1;accent-color:#ffd166}
button{background:#1e2330;color:var(--fg);border:1px solid #2f3646;border-radius:5px;
padding:3px 9px;cursor:pointer;font-size:12px}
button:hover{background:#283043}button.on{background:#3a3320;border-color:#6b5a2a}
.seekrow{display:flex;gap:6px;flex-wrap:wrap;max-width:1024px;margin:0 auto 10px;padding:0 2px}
.seekrow button{font-size:12px}
.seekrow .pt{border-color:#6b5a2a;color:#ffd166}
.time{font-family:Consolas,monospace;min-width:96px;text-align:right;color:var(--dim)}
</style></head><body>
<header><h1>__TITLE__</h1><span class="meta" id="meta"></span></header>
<div id="wrap"><canvas id="cv" width="1024" height="768"></canvas>
<div id="hud"></div></div>
<div class="bar">
  <button id="pp">▶ 播放</button>
  <button data-sp="0.25">0.25×</button><button data-sp="0.5">0.5×</button>
  <button data-sp="1" class="on">1×</button>
  <input id="tl" type="range" min="0" max="1000" value="0" step="0.2">
  <span class="time" id="tlab">0.0 s</span>
</div>
<div class="seekrow" id="seekrow"></div>
<script>
const D = __DATA__;
const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
const S = cv.width / 512;
const RAD = (54.4 - 4.48 * (D.cs || 4)) * S;
const F = D.frames, O = D.objs, FT = F.map(f => f[0]);
const LEN = D.len_ms;
let t = 0, playing = false, speed = 1, last = 0;

document.getElementById('meta').textContent =
  `${D.acc}% · ${D.miss} miss · ${D.n100}×100 · combo ${D.combo} · ${D.time_iso || ''}`;

const tl = document.getElementById('tl'), tlab = document.getElementById('tlab');
tl.max = LEN;

// timeline markers for review points
const row = document.getElementById('seekrow');
D.points.forEach(p => {
  const b = document.createElement('button');
  b.className = 'pt';
  b.textContent = `${p.t.toFixed(1)}s${p.label ? ' · ' + p.label : ''}`;
  b.onclick = () => { t = p.t * 1000; playing = false; sync(); };
  row.appendChild(b);
});
function mk(label, fn) { const b = document.createElement('button'); b.textContent = label; b.onclick = fn; row.appendChild(b); }
mk('−0.5s', () => { t = Math.max(0, t - 500); sync(); });
mk('−0.1s', () => { t = Math.max(0, t - 100); sync(); });
mk('+0.1s', () => { t = Math.min(LEN, t + 100); sync(); });
mk('+0.5s', () => { t = Math.min(LEN, t + 500); sync(); });

function sync() { tl.value = t; draw(); }
tl.oninput = () => { t = +tl.value; playing = false; pp.textContent = '▶ 播放'; draw(); };
document.querySelectorAll('[data-sp]').forEach(b => b.onclick = () => {
  speed = +b.dataset.sp;
  document.querySelectorAll('[data-sp]').forEach(x => x.classList.toggle('on', x === b));
});
const pp = document.getElementById('pp');
pp.onclick = () => { playing = !playing; pp.textContent = playing ? '⏸ 暂停' : '▶ 播放'; last = performance.now(); };
cv.onclick = e => {
  const r = cv.getBoundingClientRect();
  const x = (e.clientX - r.left) / r.width * 512, y = (e.clientY - r.top) / r.height * 384;
  // jump to the object nearest the clicked point (in map coords)
  let best = null, bd = 1e9;
  for (const o of O) {
    if (Math.abs(o[0] - t) > 4000) continue;
    const d = (o[1] - x) ** 2 + (o[2] - y) ** 2;
    if (d < bd) { bd = d; best = o; }
  }
  if (best) { t = best[0]; playing = false; pp.textContent = '▶ 播放'; sync(); }
};

function frameAt(ms) {
  let lo = 0, hi = FT.length - 1;
  if (ms <= FT[0]) return F[0];
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (FT[mid] <= ms) lo = mid; else hi = mid - 1; }
  return F[lo];
}

function draw() {
  ctx.clearRect(0, 0, cv.width, cv.height);
  // playfield-ish backdrop
  ctx.fillStyle = '#0b0d11'; ctx.fillRect(0, 0, cv.width, cv.height);
  ctx.strokeStyle = '#1b2030'; ctx.lineWidth = 1; ctx.strokeRect(0.5, 0.5, cv.width - 1, cv.height - 1);

  const f = frameAt(t);
  // cursor trail (400ms)
  ctx.lineWidth = 2; ctx.strokeStyle = 'rgba(255,209,102,0.35)'; ctx.beginPath();
  let started = false;
  for (const g of F) { if (g[0] < t - 400) continue; if (g[0] > t) break; if (!started) { ctx.moveTo(g[1] * S, g[2] * S); started = true; } else ctx.lineTo(g[1] * S, g[2] * S); }
  ctx.stroke();

  // objects in window
  for (const o of O) {
    const [ot, ox, oy, kind, aim, kerr, ex, ey] = o;
    const age = t - ot;
    if (age < -900 || age > 350) continue;
    const alive = Math.max(0, 1 - Math.max(0, age) / 350);
    ctx.globalAlpha = age < 0 ? 0.75 : alive;
    ctx.beginPath(); ctx.arc(ox * S, oy * S, RAD, 0, 7);
    ctx.strokeStyle = kind === 'slider' ? '#7fb2ff' : '#9aa4b8'; ctx.lineWidth = 2; ctx.stroke();
    if (kind === 'slider' && ex != null) {
      ctx.beginPath(); ctx.moveTo(ox * S, oy * S); ctx.lineTo(ex * S, ey * S);
      ctx.strokeStyle = 'rgba(127,178,255,0.35)'; ctx.stroke();
    }
    // per-object aim error marker (red tick) if notable
    if (age >= 0 && aim >= 1.2) {
      ctx.beginPath(); ctx.arc(ox * S, oy * S, 3, 0, 7); ctx.fillStyle = '#ff5c5c'; ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  // cursor
  ctx.beginPath(); ctx.arc(f[1] * S, f[2] * S, 5, 0, 7);
  ctx.fillStyle = '#ffd166'; ctx.fill(); ctx.strokeStyle = '#000'; ctx.lineWidth = 1; ctx.stroke();

  // keys
  const k = f[3];
  ctx.font = '14px Consolas'; ctx.fillStyle = '#8b93a7';
  ctx.fillText('M1 ' + (k & 1 ? '■' : '□') + '   M2 ' + (k & 2 ? '■' : '□'), 12, cv.height - 14);

  // HUD: nearest objects + error
  let prev = null, nxt = null;
  for (const o of O) { if (o[0] <= t) prev = o; else { nxt = o; break; } if (o[0] > t + 4000) break; }
  const rel = (o) => o ? (o[0] - t).toFixed(0) + 'ms' : '—';
  const line = (o) => o ? `t=${(o[0] / 1000).toFixed(2)}s ${rel(o)} aim ${o[4].toFixed(2)}mm${o[5] == null ? '' : ' key ' + o[5] + 'ms'}` : '—';
  document.getElementById('hud').innerHTML =
    `t = <b>${(t / 1000).toFixed(2)}s</b>\n按键 ${k ? '按下' : '松开'}\n上一颗 ${line(prev)}\n下一颗 ${line(nxt)}`;
  tlab.textContent = (t / 1000).toFixed(1) + ' s';
}

function loop(now) {
  if (playing) {
    const dt = (now - last) / 1000 * speed;
    last = now; t += dt * 1000;
    if (t >= LEN) { t = LEN; playing = false; pp.textContent = '▶ 播放'; }
    tl.value = t;
  }
  draw();
  requestAnimationFrame(loop);
}
new URLSearchParams(location.hash.slice(1)).forEach((v, k) => { if (k === 't') t = +v * 1000; });
requestAnimationFrame(loop);
</script></body></html>"""


def render_png(data, t_ms, out_path):
    """Static snapshot of the same scene (for pasting into chat / docs)."""
    from PIL import Image, ImageDraw, ImageFont
    W, H = 1024, 768
    S = W / 512.0
    rad = (54.4 - 4.48 * (data.get("cs") or 4.0)) * S
    img = Image.new("RGB", (W, H), "#0b0d11")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=16)
        small = ImageFont.load_default(size=13)
    except TypeError:
        font = small = ImageFont.load_default()

    frames = data["frames"]
    t = min(t_ms, data["len_ms"])
    cur = frames[0]
    for f in frames:
        if f[0] <= t:
            cur = f
        else:
            break

    # trail 400ms
    trail = [(f[1] * S, f[2] * S) for f in frames if t - 400 <= f[0] <= t]
    if len(trail) > 1:
        d.line(trail, fill=(255, 209, 102, 120), width=2)

    for ot, ox, oy, kind, aim, kerr, ex, ey in data["objs"]:
        age = t - ot
        if age < -900 or age > 350:
            continue
        col = "#7fb2ff" if kind == "slider" else "#9aa4b8"
        if ex is not None:
            d.line([(ox * S, oy * S), (ex * S, ey * S)], fill="#2a3a55", width=2)
        d.ellipse([ox * S - rad, oy * S - rad, ox * S + rad, oy * S + rad], outline=col, width=2)
        if age >= 0 and aim >= 1.2:
            d.ellipse([ox * S - 4, oy * S - 4, ox * S + 4, oy * S + 4], fill="#ff5c5c")

    d.ellipse([cur[1] * S - 5, cur[2] * S - 5, cur[1] * S + 5, cur[2] * S + 5], fill="#ffd166")

    def line_of(o):
        if not o:
            return "—"
        return "t=%.2fs aim %.2fmm%s" % (o[0] / 1000.0, o[4], "" if o[5] is None else " key %+.0fms" % o[5])

    prev = nxt = None
    for o in data["objs"]:
        if o[0] <= t:
            prev = o
        elif nxt is None:
            nxt = o
            break
    k = cur[3]
    d.text((14, 12), "t = %.2fs   %s" % (t / 1000.0, data["map"]), fill="#e8eaf0", font=font)
    d.text((14, 40), "prev  " + line_of(prev), fill="#9aa4b8", font=small)
    d.text((14, 60), "next  " + line_of(nxt), fill="#9aa4b8", font=small)
    d.text((14, H - 34), "M1 %s   M2 %s   |   %s%%  %s miss" % (
        "■" if k & 1 else "□", "■" if k & 2 else "□", data["acc"], data["miss"]), fill="#8b93a7", font=small)
    img.save(out_path)
    return out_path


def main():
    global DATA_DIR, _LEGACY, CFG, MAPS, STUDIO
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--at", default="", help="seconds[:label] comma separated")
    ap.add_argument("--out")
    ap.add_argument("--png", type=float, default=None, help="also render a snapshot at this second")
    ap.add_argument("--pngout", default=None)
    ap.add_argument("--data-dir", default="",
                    help="data directory (default: OSU_STEW_DATA_DIR or ~/.osu-map-stew)")
    a = ap.parse_args()
    DATA_DIR, _LEGACY = resolve_data_dir(a.data_dir or None)
    CFG = os.path.join(DATA_DIR, "osu_api_config.json")
    MAPS = os.path.join(DATA_DIR, "maps")
    STUDIO = os.path.join(DATA_DIR, "studio")
    cfg = {}
    if os.path.exists(CFG):
        try:
            cfg = json.load(open(CFG, encoding="utf-8"))
        except (OSError, ValueError) as e:
            sys.exit("[studio] cannot read config %s: %s" % (CFG, e))
    pts = []
    for chunk in [c for c in a.at.split(",") if c.strip()]:
        tv, _, lab = chunk.partition(":")
        pts.append({"t": float(tv), "label": lab.strip()})
    data = build(a.file, pts, cfg)
    title = data["map"]
    html = TEMPLATE.replace("__TITLE__", title).replace("__DATA__", json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    out = a.out or os.path.join(STUDIO, "replay-view.html")
    try:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with io.open(out, "w", encoding="utf-8") as f:
            f.write(html)
    except OSError as e:
        sys.exit("[studio] cannot write %s: %s" % (out, e))
    png = None
    if a.png is not None:
        png = a.pngout or os.path.join(STUDIO, "replay-shot.png")
        try:
            d = os.path.dirname(png)
            if d:
                os.makedirs(d, exist_ok=True)
            render_png(data, a.png * 1000.0, png)
        except OSError as e:
            sys.exit("[studio] cannot write %s: %s" % (png, e))
    print(json.dumps({"out": out, "map": title, "len_ms": data["len_ms"], "png": png,
                      "frames": len(data["frames"]), "objs": len(data["objs"]),
                      "points": pts, "kb": len(html) // 1024}, ensure_ascii=False))


if __name__ == "__main__":
    main()