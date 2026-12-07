#!/usr/bin/env python3
"""replay studio: pack a whole session of .osr into ONE self-contained HTML.

Why this exists: neomod plays lazer replays smoothly but you can only drag the
timeline and must drop files one at a time. This viewer gives you
  - exact time entry (type 34.6 and hit Enter)
  - frame stepping, +-100ms / +-1s nudges
  - the whole session in a sidebar (no per-file dragging)
  - review points (worst aim) as one-click chips + auto walk-through
  - keys / aim error / per-object timing strip

Data layer reuses osu_replay.py (the parser already validated against lazer).

Usage:
  python replay_studio.py --dir <folder of .osr> [--since 2026-12-06] [--out x.html]
                          [--data-dir <dir>] [--songs <dir> ...]

Data layout: --data-dir > OSU_STEW_DATA_DIR > ~/.osu-map-stew (config, maps/ and
studio/ caches live there). Falls back to the legacy workspace layout only when
you did NOT pass --data-dir / OSU_STEW_DATA_DIR and the default dir has no
osu_api_config.json; an explicit dataDir is always honored as given.
"""
import argparse, base64, hashlib, io, json, math, os, re, sys, bisect

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import osu_replay as R

# Legacy private-workspace layout: <workspace>/osu-map-stew/scripts/<this file>.
# Only used as a backward-compatibility fallback (see resolve_data_dir).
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
# Sound effects ship with the package: scripts/ and assets/ are siblings.
SFX_DIR = os.path.normpath(os.path.join(HERE, "..", "assets", "sfx"))

_ABS_PATH_RE = re.compile(r'''[A-Za-z]:[\\/][^\s'"<>|]*''')


def _redact_paths(s):
    """Replace local absolute paths with .../<basename> so generated artifacts
    (the HTML error list included) never leak machine-specific locations."""
    def sub(m):
        parts = [p for p in re.split(r"[\\/]+", m.group(0)) if p]
        return ".../" + parts[-1] if parts else "..."
    return _ABS_PATH_RE.sub(sub, s)


def _default_replays_dir(cfg, legacy):
    d = (cfg.get("export_dir") or "").strip()
    if d:
        return os.path.abspath(os.path.expanduser(d))
    if legacy:
        return os.path.join(LEGACY_ROOT, "replays", "exports")
    return os.path.join(DATA_DIR, "replays", "exports")


def _bezier(pts, out, depth=0):
    if len(pts) < 2:
        return
    if depth > 18 or len(pts) == 2:
        out.extend(pts[1:])
        return
    # flatness: max distance of control points from the chord
    x0, y0 = pts[0]
    x1, y1 = pts[-1]
    dx, dy = x1 - x0, y1 - y0
    ln = math.hypot(dx, dy) or 1e-9
    flat = True
    for px, py in pts[1:-1]:
        d = abs(dy * (px - x0) - dx * (py - y0)) / ln
        if d > 0.35:
            flat = False
            break
    if flat:
        out.append(pts[-1])
        return
    # de Casteljau split at t=0.5
    def split(ps):
        a = list(ps)
        left, right = [a[0]], [a[-1]]
        while len(a) > 1:
            a = [((a[i][0] + a[i + 1][0]) / 2.0, (a[i][1] + a[i + 1][1]) / 2.0) for i in range(len(a) - 1)]
            left.append(a[0])
            right.insert(0, a[-1])
        return left, right
    L, R = split(pts)
    _bezier(L, out, depth + 1)
    _bezier(R, out, depth + 1)


def _catmull(pts, out):
    if len(pts) < 2:
        return
    ext = [pts[0]] + list(pts) + [pts[-1]]
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for s in range(1, 13):
            t = s / 12.0
            t2, t3 = t * t, t * t * t
            x = 0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t +
                       (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 +
                       (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3)
            y = 0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t +
                       (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 +
                       (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
            out.append((x, y))


def slider_path(pts, ctype, length):
    """-> list of (x,y) in osu px, truncated to the slider's pixel length"""
    raw = []
    if ctype == "L" or len(pts) < 2:
        raw = list(pts)
    elif ctype == "P" and len(pts) >= 3:
        x1, y1 = pts[0]
        x2, y2 = pts[1]
        x3, y3 = pts[2]
        d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
        if abs(d) < 1e-6:
            raw = [pts[0], pts[-1]]
        else:
            ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) +
                  (x3 * x3 + y3 * y3) * (y1 - y2)) / d
            uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) +
                  (x3 * x3 + y3 * y3) * (x2 - x1)) / d
            r = math.hypot(x1 - ux, y1 - uy)
            a1 = math.atan2(y1 - uy, x1 - ux)
            a3 = math.atan2(y3 - uy, x3 - ux)
            a2 = math.atan2(y2 - uy, x2 - ux)
            # go from a1 to a3 the way that passes through a2
            def norm(a):
                while a < 0:
                    a += 2 * math.pi
                return a % (2 * math.pi)
            # choose direction minimizing detour through a2
            sweep_ccw = (norm(a3) - norm(a1)) % (2 * math.pi)
            if (norm(a2) - norm(a1)) % (2 * math.pi) > sweep_ccw:
                sweep_ccw -= 2 * math.pi
            steps = max(6, int(abs(sweep_ccw) * r / 4))
            raw = [(ux + r * math.cos(a1 + sweep_ccw * i / steps),
                    uy + r * math.sin(a1 + sweep_ccw * i / steps)) for i in range(steps + 1)]
    elif ctype == "C":
        raw = [pts[0]]
        _catmull(pts, raw)
    else:
        raw = [pts[0]]
        _bezier(list(pts), raw)
    # truncate by cumulative length
    if length and length > 1:
        acc, cut = 0.0, [raw[0]]
        for i in range(1, len(raw)):
            seg = math.hypot(raw[i][0] - raw[i - 1][0], raw[i][1] - raw[i - 1][1])
            if acc + seg >= length:
                k = (length - acc) / seg if seg > 0 else 0
                cut.append((raw[i - 1][0] + (raw[i][0] - raw[i - 1][0]) * k,
                            raw[i - 1][1] + (raw[i][1] - raw[i - 1][1]) * k))
                raw = cut
                break
            acc += seg
            cut.append(raw[i])
        else:
            raw = cut
    # decimate to ~4px spacing
    out = [raw[0]]
    for p in raw[1:]:
        if math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) >= 4.0:
            out.append(p)
    if out[-1] != raw[-1]:
        out.append(raw[-1])
    return [(round(x, 1), round(y, 1)) for x, y in out]


def parse_map_full(path):
    """-> meta, objs[(t,x,y,kind,endx,endy,path_idx)], paths[list of [(x,y)]]"""
    meta, objs, paths, sec = {}, [], [], None
    for line in io.open(path, encoding="utf-8-sig", errors="replace").read().splitlines():
        ls = line.strip()
        if ls.startswith("[") and ls.endswith("]"):
            sec = ls[1:-1]
            continue
        if sec == "Difficulty":
            for key, dst in (("ApproachRate:", "ar"), ("CircleSize:", "cs"), ("OverallDifficulty:", "od"),
                             ("SliderMultiplier:", "slider_mult"), ("SliderTickRate:", "slider_tick")):
                if ls.startswith(key):
                    try:
                        meta[dst] = float(ls[len(key):].strip())
                    except ValueError:
                        pass
        if sec == "Metadata" and ":" in ls:
            k, v = ls.split(":", 1)
            k = k.strip().lower()
            if k in ("artist", "title", "creator", "version"):
                meta[k] = v.strip()
        if sec == "General" and ls.lower().startswith("audiofilename"):
            meta["audio"] = ls.split(":", 1)[1].strip() if ":" in ls else ""
        if sec == "TimingPoints" and ls and not ls.startswith("//"):
            a = ls.split(",")
            if len(a) >= 7:
                try:
                    tt, beat = float(a[0]), float(a[1])
                    ss = int(a[3]) if a[3] else 0
                    un = int(a[6]) if a[6] else 1
                except ValueError:
                    continue
                sv = (100.0 / -beat) if beat < 0 else 1.0
                meta.setdefault("timings", []).append((tt, beat, un, ss, sv))
        if sec == "HitObjects" and ls:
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
            pidx = -1
            slides, length = 1, 0.0
            if ty & 2 and len(a) > 7:
                try:
                    slides = int(a[6])
                    length = float(a[7])
                except ValueError:
                    slides, length = 1, 0.0
                curve = a[5]
                parts = curve.split("|") if curve else []
                ctype = parts[0][:1].upper() if parts and parts[0] else "B"
                cps = [(x, y)]
                for p in parts[1:]:
                    if ":" in p:
                        try:
                            cps.append(tuple(float(v) for v in p.split(":")[:2]))
                        except ValueError:
                            pass
                if len(cps) >= 2:
                    try:
                        plen = float(a[7])
                    except (ValueError, IndexError):
                        plen = 0.0
                    poly = slider_path(cps, ctype, plen)
                    if len(poly) >= 2:
                        paths.append(poly)
                        pidx = len(paths) - 1
                        ex, ey = poly[-1]
            objs.append((t, x, y, "s" if ty & 2 else "c", ex, ey, pidx, slides, length, a[-1] if len(a) > 5 else "", bool(ty & 4), (ty >> 4) & 7))
    objs.sort()
    meta.setdefault("ar", 5.0)
    meta.setdefault("cs", 4.0)
    meta.setdefault("od", 8.0)
    meta.setdefault("slider_mult", 1.4)
    meta.setdefault("slider_tick", 1.0)
    meta["timings"].sort() if meta.get("timings") else None
    return meta, objs, paths


def preempt_ms(ar):
    """osu stable: AR>5 -> 1200-150*AR... use wiki piecewise."""
    return 1200.0 - 150.0 * (ar - 5.0) if ar > 5 else 1800.0 - 120.0 * ar


def _default_song_dirs():
    """Common osu! Songs locations; no hardcoded drive letters or machine paths.
    Called on demand from main() only -- never at import time."""
    dirs = []
    for env, parts in (("LOCALAPPDATA", ("osu!", "Songs")),   # lazer default
                       ("APPDATA", ("osu", "Songs"))):
        base = os.environ.get(env)
        if base:
            dirs.append(os.path.join(base, *parts))
    for env in ("ProgramFiles", "ProgramFiles(x86)"):         # stable defaults
        base = os.environ.get(env)
        if base:
            dirs.append(os.path.join(base, "osu!", "Songs"))
    # stable at a drive root: enumerate existing drives only (no A-Z blind
    # probing, which can block for seconds on disconnected network drives).
    if hasattr(os, "listdrives"):
        drives = os.listdrives()
    else:
        sd = os.environ.get("SystemDrive")
        drives = [sd + os.sep] if sd else []
    for root in drives:
        if root[:1].upper() in ("A", "B"):
            continue
        dirs.append(os.path.join(root, "osu!", "Songs"))
    seen, out = set(), []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def resolve_song_dirs(cli_songs=None, cfg=None):
    """Songs priority: --songs (repeatable) > OSU_STEW_SONGS (';' or os.pathsep
    separated) > osu_api_config.json songs_dir > common default locations."""
    cfg = cfg or {}
    if cli_songs:
        raw = list(cli_songs)
    elif os.environ.get("OSU_STEW_SONGS"):
        raw = os.environ["OSU_STEW_SONGS"].replace(";", os.pathsep).split(os.pathsep)
    elif cfg.get("songs_dir"):
        raw = [cfg["songs_dir"]]
    else:
        raw = _default_song_dirs()
    return [os.path.abspath(os.path.expanduser(p.strip())) for p in raw if p and p.strip()]


SONG_DIRS = []  # resolved on demand in main(); no disk enumeration at import time
_SONG_IDX_PATH = os.path.join(STUDIO, ".songs-index.json")
_LAZER_AUDIO_PATH = os.path.join(STUDIO, "lazer-audio.json")
_lazer_audio = None


def _cache_read_path(path):
    """Prefer the new dataDir/studio cache. Only in legacy mode (DATA_DIR ==
    LEGACY_ROOT) fall back (read-only) to the old ROOT/output copy; an explicit
    dataDir never reads the old workspace's caches."""
    if os.path.exists(path):
        return path
    if DATA_DIR == LEGACY_ROOT:
        old = os.path.join(LEGACY_ROOT, "output", os.path.basename(path))
        if os.path.exists(old):
            return old
    return path


def _lazer_map():
    global _lazer_audio
    if _lazer_audio is None:
        try:
            _lazer_audio = json.load(open(_cache_read_path(_LAZER_AUDIO_PATH), encoding="utf-8"))
        except Exception:
            _lazer_audio = {}
    return _lazer_audio
_song_idx = None


def _index_songs(cfg):
    """Songs 里每个 .osu 的 md5 -> 音频绝对路径（带磁盘缓存）。"""
    global _song_idx
    if _song_idx is not None:
        return _song_idx
    idx = {}
    try:
        idx = json.load(open(_cache_read_path(_SONG_IDX_PATH), encoding="utf-8"))
    except Exception:
        idx = {}
    roots = SONG_DIRS
    fresh = False
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for name in _songs(root):
            d = os.path.join(root, name)
            try:
                files = os.listdir(d)
            except OSError:
                continue
            auds = [f for f in files if f.lower().endswith((".mp3", ".ogg", ".wav"))]
            if not auds:
                continue
            # 优先 mp3/ogg（.wav 往往是 hitsound）
            auds.sort(key=lambda s: (0 if s.lower().endswith(".mp3") else
                                     1 if s.lower().endswith(".ogg") else 2, s))
            for f in files:
                if not f.lower().endswith(".osu"):
                    continue
                fp = os.path.join(d, f)
                try:
                    raw = open(fp, "rb").read()
                    h = hashlib.md5(raw).hexdigest()
                    txt = raw.decode("utf-8-sig", "replace")
                except OSError:
                    continue
                if h in idx:
                    continue
                pick = None
                for line in txt.splitlines():
                    if line.lower().startswith("audiofilename"):
                        nm = line.split(":", 1)[1].strip() if ":" in line else ""
                        cand = os.path.join(d, nm)
                        if nm and os.path.exists(cand):
                            pick = cand
                        break
                idx[h] = pick or os.path.join(d, auds[0])
                fresh = True
    if fresh:
        try:
            os.makedirs(os.path.dirname(_SONG_IDX_PATH), exist_ok=True)
            io.open(_SONG_IDX_PATH, "w", encoding="utf-8").write(json.dumps(idx))
        except OSError:
            pass
    _song_idx = idx
    return idx
_songs_cache = {}


def _songs(root):
    if root not in _songs_cache:
        try:
            _songs_cache[root] = os.listdir(root)
        except OSError:
            _songs_cache[root] = []
    return _songs_cache[root]


def find_audio(meta, map_path, cfg, md5=None):
    """map 同目录 -> Songs md5 索引 -> Songs 名字模糊匹配。"""
    if md5:
        try:
            hit = _index_songs(cfg).get(md5)
        except Exception:
            hit = None
        if hit and os.path.exists(hit):
            return hit
        lz = _lazer_map().get(md5)
        if lz and os.path.exists(lz):
            return lz
    try:
        adir = os.path.dirname(map_path)
        aname = (meta.get("audio") or "").strip()
        cand = os.path.join(adir, aname) if aname else ""
        if cand and os.path.exists(cand):
            return cand
        auds = [f for f in os.listdir(adir) if f.lower().endswith((".mp3", ".ogg", ".wav"))]
        if len(auds) == 1:
            return os.path.join(adir, auds[0])
    except OSError:
        pass

    roots = SONG_DIRS
    key = ("%s - %s" % (meta.get("artist", ""), meta.get("title", ""))).strip().lower()
    if not key or key == "-":
        return None
    aname = (meta.get("audio") or "").strip()
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for name in _songs(root):
            nl = name.lower()
            if key not in nl:
                continue
            d = os.path.join(root, name)
            cand = os.path.join(d, aname) if aname else ""
            if cand and os.path.exists(cand):
                return cand
            try:
                auds = [f for f in os.listdir(d) if f.lower().endswith((".mp3", ".ogg", ".wav"))]
            except OSError:
                continue
            auds.sort(key=lambda s: (0 if s.lower().endswith(".mp3") else
                                     1 if s.lower().endswith(".ogg") else 2, s))
            if len(auds) >= 1:
                return os.path.join(d, auds[0])
    return None


def one_play(path, cfg, review_n=3):
    h = R.parse_osr(path)
    mp = R.get_map(h["md5"], cfg, MAPS)
    meta, objs, paths = parse_map_full(mp)
    apath = find_audio(meta, mp, cfg, h.get("md5"))
    frames = h["frames"]
    # 中途退出/失败的回放：只统计「实际打到的物件」（头部计数只含已判定对象）
    last_t = frames[-1][0] if frames else 0
    objs = [o for o in objs if o[0] <= last_t + 50]
    FT = [f[0] for f in frames]
    KX = [f[3] & 0x0F for f in frames]
    downs = [frames[i + 1][0] for i in range(len(frames) - 1) if KX[i + 1] and not KX[i]]

    # 逐键上升沿（区分 M1/M2，滚动双押也能对上）
    presses, prev = [], 0
    for f in frames:
        k = f[3] & 0x0F
        for bit in (1, 2):
            if (k & bit) and not (prev & bit):
                presses.append((f[0], f[1], f[2]))
        prev = k
    PT = [p[0] for p in presses]
    used = [False] * len(presses)
    judge_ok = len(presses) >= 0.5 * len(objs) and len(frames) > 50

    cs, od = meta["cs"], meta["od"]
    r = 54.4 - 4.48 * cs
    w300, w100, w50 = 80 - 6 * od, 140 - 8 * od, 200 - 10 * od

    def cur(t):
        i = max(0, min(bisect.bisect_right(FT, t) - 1, len(frames) - 1))
        return frames[i]

    out, worst, calc = [], [], {"300": 0, "100": 0, "50": 0, "miss": 0}
    timings = meta.get("timings") or []
    sm = meta.get("slider_mult", 1.4)

    def timing_at(t):
        beat, ss, sv = 1000.0, 0, 1.0
        for tt, b, un, s, svv in timings:
            if tt > t:
                break
            if un:
                beat = b if b > 0 else beat
                ss = s
            else:
                sv = svv
        return beat, ss, sv

    combo = 0
    combo_col = -1
    for idx, (ot, ox, oy, kind, ex, ey, pidx, slides, length, sample, nc, skip) in enumerate(objs):
        if idx == 0 or nc:
            combo_col += 1
        if nc:
            combo = 0
        combo += 1
        my_combo = combo
        combo += skip
        f = cur(ot)
        aim = math.hypot(f[1] - ox, f[2] - oy)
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

        # ---- 判定估算（先占位，循环结束后用 DP 统一配对）----
        jd = -1

        rec = [round(ot, 1), round(ox, 1), round(oy, 1), kind,
               round(aim / R.PX_PER_MM, 2),
               None if key_err is None else round(key_err, 1),
               None if ex is None else round(ex, 1),
               None if ey is None else round(ey, 1),
               jd, pidx, None, 0, None, None, None, my_combo, combo_col % 4]
        # 采样组：物件 hitSample.normalSet > 时间轴 sampleSet > normal
        beat, ss, sv = timing_at(ot)
        nset = 0
        if sample:
            head = sample.split(":")[0].strip()
            if head.isdigit():
                nset = int(head)
        bank = nset if 1 <= nset <= 3 else (ss if 1 <= ss <= 3 else 1)
        rec[11] = bank - 1
        if kind == "s" and length > 0 and sm > 0 and sv > 0:
            scoring = sm * 100.0 * sv
            vel = scoring / beat if beat > 0 else 1.0
            span_dur = length / vel if vel else 0.0
            tr = meta.get("slider_tick", 1.0) or 1.0
            td = scoring / tr
            ticks = []
            if td > 0 and span_dur > 0:
                d = td
                while d < length - td / 8:
                    for si in range(max(1, slides)):
                        ticks.append(round(ot + si * span_dur + d / vel, 1))
                    d += td
            rec[10] = round(ot + slides * span_dur, 1)
            rec[13] = ticks[:60]
            rec[14] = round(span_dur, 1)
        out.append(rec)
        worst.append((aim, rec))

    # ---- 判定估算：DP + 贪心两套模型，取与头部更接近的那套 ----
    if judge_ok:
        Np, No = len(presses), len(out)

        def skip_obj(j):
            return 200.0 if out[j][3] == "c" else 0.0

        def grade(err, d, tol=1.15, ws=1.0):
            if d > r * tol:
                return 0
            ae = abs(err)
            return 3 if ae <= w300 * ws else (2 if ae <= w100 * ws else (1 if ae <= w50 * ws else 0))

        def slider_free(j):
            ot = out[j][0]
            lo = bisect.bisect_left(FT, ot - 80)
            hi = bisect.bisect_right(FT, ot + 120)
            bd = min((math.hypot(frames[k][1] - out[j][1], frames[k][2] - out[j][2])
                      for k in range(lo, hi)), default=1e9)
            return 3 if bd <= r * 1.25 else 0

        # --- 模型 A：DP ---
        band = 48
        INF = 1e15

        def mcost(i, j):
            d = abs(presses[i][0] - out[j][0])
            return d if d <= 150 else INF

        rows = []
        acc = 0.0
        row0 = {}
        for j in range(min(No, band) + 1):
            row0[j] = (acc, 0)
            if j < No:
                acc += skip_obj(j)
        rows.append(row0)
        for i in range(1, Np + 1):
            cur = {}
            prevr = rows[i - 1]
            for j in range(max(0, i - band), min(No, i + band) + 1):
                best = (INF, -1)
                if j in prevr and prevr[j][0] < best[0]:
                    best = (prevr[j][0], 1)
                if j > 0 and (j - 1) in cur:
                    c = cur[j - 1][0] + skip_obj(j - 1)
                    if c < best[0]:
                        best = (c, 2)
                if j > 0 and (j - 1) in prevr:
                    mc = mcost(i - 1, j - 1)
                    if mc < INF:
                        c = prevr[j - 1][0] + mc
                        if c < best[0]:
                            best = (c, 3)
                if best[1] >= 0:
                    cur[j] = best
            rows.append(cur)

        pair = {}
        if rows[Np]:
            best_j, best_c = None, INF
            for jj, (c0, _) in rows[Np].items():
                tail = sum(skip_obj(k) for k in range(jj, No))
                if c0 + tail < best_c:
                    best_c, best_j = c0 + tail, jj
            i, j = Np, best_j
            while i > 0 or j > 0:
                ch = rows[i].get(j)
                if not ch:
                    break
                if ch[1] == 3:
                    pair[j - 1] = i - 1
                    i -= 1; j -= 1
                elif ch[1] == 2:
                    j -= 1
                elif ch[1] == 1:
                    i -= 1
                else:
                    break

        # 预计算两套「按键→物件」归属，再在容差网格上选与头部最接近的一组
        dp_map = dict(pair)

        used = [False] * Np
        gr_map = {}
        PTl = [p[0] for p in presses]
        for j, rec in enumerate(out):
            ot = rec[0]
            k = bisect.bisect_left(PTl, ot - 150)
            bp, bi = None, -1
            while k < len(PTl) and PTl[k] <= ot + 150:
                if not used[k] and (bp is None or abs(PTl[k] - ot) < abs(bp - ot)):
                    bp, bi = PTl[k], k
                k += 1
            if bi >= 0:
                used[bi] = True
                gr_map[j] = bi

        hdr0 = {"300": h["n300"], "100": h["n100"], "50": h["n50"], "miss": h["miss"]}

        # --- 模型 C：按键到达顺序优先（更接近 lazer「先到的按键先判最早待判物件」）---
        pr_map = {}
        obj_times = [o[0] for o in out]
        judged_set = set()
        for i, (pt, px, py) in enumerate(presses):
            j = bisect.bisect_left(obj_times, pt - w50)
            while j < len(out) and out[j][0] <= pt + w50:
                if j not in judged_set:
                    judged_set.add(j)
                    pr_map[j] = i
                    break
                j += 1

        def eval_model(m):
            err_map = {}
            pairs = []
            for j, rec in enumerate(out):
                if j in m:
                    i = m[j]
                    pt, px, py = presses[i]
                    err_map[j] = round(pt - rec[0], 1)
                    pairs.append((j, pt - rec[0], math.hypot(px - rec[1], py - rec[2])))
            best = None
            for shift in (-8, 0, 8):
                for ws in (0.88, 1.0, 1.12):
                    for tol in (1.0, 1.15):
                        lab = [0] * No
                        for j, rec in enumerate(out):
                            if rec[3] == "s":
                                lab[j] = slider_free(j)
                        for j, err0, dd in pairs:
                            lab[j] = grade(err0 + shift, dd, tol, ws)
                        calc_m = {"300": 0, "100": 0, "50": 0, "miss": 0}
                        for j in range(No):
                            calc_m[("300", "100", "50", "miss")[3 - lab[j]]] += 1
                        diff = sum(abs(calc_m[k] - hdr0[k]) for k in hdr0)
                        if best is None or diff < best[0]:
                            best = (diff, lab, calc_m, err_map)
            return best

        cand = []
        for m in (dp_map, gr_map, pr_map):
            cand.append(eval_model(m))

        # --- 模型 D：逐帧状态机（模拟 lazer 的「按键到来即判最早可判物件 + 超时判 miss」）---
        sim_lab = [-1] * No
        sim_map = {}
        ptr = 0
        prevk = 0
        for fi in range(len(frames)):
            ft, fx, fy, fk = frames[fi]
            fk &= 15
            # 超时未判 → miss
            while ptr < No and out[ptr][0] + w50 < ft:
                if sim_lab[ptr] < 0:
                    sim_lab[ptr] = 0
                ptr += 1
            rising = []
            for bit in (1, 2):
                if (fk & bit) and not (prevk & bit):
                    rising.append(bit)
            prevk = fk
            if not rising:
                continue
            # 每帧的按键只判一颗：最早的可判且光标可及的物件
            for j in range(ptr, min(No, ptr + 6)):
                if sim_lab[j] >= 0:
                    continue
                ot = out[j][0]
                if ot - ft > w50:
                    break
                if abs(ft - ot) > w50:
                    continue
                d = math.hypot(fx - out[j][1], fy - out[j][2])
                if d > r * 1.15:
                    continue
                sim_lab[j] = grade(ft - ot, d, 1.15)
                sim_map[j] = None
                break
        for j in range(No):
            if sim_lab[j] < 0:
                sim_lab[j] = slider_free(j) if out[j][3] == "s" else 0
        sim_calc = {"300": 0, "100": 0, "50": 0, "miss": 0}
        for j in range(No):
            sim_calc[("300", "100", "50", "miss")[3 - sim_lab[j]]] += 1
        sim_diff = sum(abs(sim_calc[k] - hdr0[k]) for k in hdr0)
        # 逐帧状态机没有 press 映射，err 用最近按键近似
        sim_err = {}
        for j in range(No):
            if sim_lab[j] in (3, 2, 1):
                k2 = bisect.bisect_left(PTl, out[j][0])
                cand2 = [i2 for i2 in (k2 - 1, k2) if 0 <= i2 < Np]
                if cand2:
                    i2 = min(cand2, key=lambda q: abs(presses[q][0] - out[j][0]))
                    sim_err[j] = round(presses[i2][0] - out[j][0], 1)
        cand.append((sim_diff, sim_lab, sim_calc, sim_err))
        diff, labels, calc, err_map = min(cand, key=lambda c: c[0])
        for j, rec in enumerate(out):
            rec[8] = labels[j]
            rec[12] = err_map.get(j)

    worst.sort(key=lambda w: -w[0])
    pts = []
    for aim, rec in worst[:review_n]:
        pts.append({"t": round(rec[0] / 1000.0, 2), "aim": rec[4], "kind": rec[3]})

    hdr = {"300": h["n300"], "100": h["n100"], "50": h["n50"], "miss": h["miss"]}
    diff = sum(abs(calc[k] - hdr[k]) for k in hdr)
    tol = max(3, int(len(out) * 0.02))
    info = {"calc": calc, "hdr": hdr, "diff": diff, "ok": judge_ok and diff <= tol}

    return {
        "md5": h["md5"],
        "audio_path": apath,
        "audio_name": (os.path.basename(apath) if apath else None),
        "time_iso": R.ticks_to_iso(h.get("ts_ticks")),
        "acc": round(h["acc"], 2), "miss": h["miss"], "n100": h["n100"], "n50": h["n50"],
        "combo": h["combo"], "mods": h.get("mods"), "objects": len(out),
        "len_ms": round(FT[-1]) if frames else 0,
        "ar": meta["ar"], "cs": meta["cs"], "od": meta["od"],
        "preempt": round(preempt_ms(meta["ar"])),
        "title": os.path.basename(path),
        "frames": [[int(f[0]), round(f[1], 1), round(f[2], 1), f[3] & 0x0F] for f in frames],
        "objs": out,
        "paths": paths,
        "judge": info,
        "points": pts,
    }


def main():
    global DATA_DIR, _LEGACY, CFG, MAPS, STUDIO, SONG_DIRS, _SONG_IDX_PATH, _LAZER_AUDIO_PATH
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="",
                    help="folder of .osr (default: config export_dir, else replays/exports)")
    ap.add_argument("--since", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--title", default="")
    ap.add_argument("--sfxdir", default=SFX_DIR)
    ap.add_argument("--keysfx", default=os.path.join(SFX_DIR, "key.ogg"))
    ap.add_argument("--data-dir", default="",
                    help="data directory (default: OSU_STEW_DATA_DIR or ~/.osu-map-stew)")
    ap.add_argument("--songs", action="append", default=None,
                    help="Songs directory, repeatable (default: OSU_STEW_SONGS, config songs_dir, common locations)")
    a = ap.parse_args()

    DATA_DIR, _LEGACY = resolve_data_dir(a.data_dir or None)
    CFG = os.path.join(DATA_DIR, "osu_api_config.json")
    MAPS = os.path.join(DATA_DIR, "maps")
    STUDIO = os.path.join(DATA_DIR, "studio")
    _SONG_IDX_PATH = os.path.join(STUDIO, ".songs-index.json")
    _LAZER_AUDIO_PATH = os.path.join(STUDIO, "lazer-audio.json")
    cfg = {}
    if os.path.exists(CFG):
        try:
            cfg = json.load(open(CFG, encoding="utf-8"))
        except (OSError, ValueError) as e:
            ap.error("[studio] cannot read config %s: %s" % (CFG, e))
    SONG_DIRS = resolve_song_dirs(a.songs, cfg)
    if not any(os.path.isdir(d) for d in SONG_DIRS):
        print("[studio] no Songs directory found; song audio sampling/preview skipped "
              "(set --songs, OSU_STEW_SONGS or songs_dir in osu_api_config.json)", file=sys.stderr)
    if not a.dir:
        a.dir = _default_replays_dir(cfg, _LEGACY)
    if not os.path.isdir(a.dir):
        ap.error("--dir not found: %s (pass --dir explicitly)" % a.dir)
    files = sorted(f for f in os.listdir(a.dir) if f.endswith(".osr"))
    if a.since:
        files = [f for f in files if a.since in f]
    plays, errs = [], []
    for f in files:
        try:
            p = one_play(os.path.join(a.dir, f), cfg)
            full = R.parse_map(  # metadata for display
                R.get_map(p["md5"], cfg, MAPS))[0]
            p["name"] = "%s - %s [%s]" % (full.get("artist", "?"), full.get("title", "?"), full.get("diff", "?"))
            plays.append(p)
        except Exception as e:
            errs.append({"file": f, "error": _redact_paths(repr(e))})
    plays.sort(key=lambda p: (p.get("time_iso") is None, p.get("time_iso") or ""))

    media = {}
    for pp in plays:
        if pp.get("audio_path"):
            media[pp["md5"]] = pp["audio_path"]
    # audio_path is a local absolute path: it belongs in studio-media.json only,
    # never in the generated HTML (the page fetches /audio?id=<md5> instead).
    for pp in plays:
        pp.pop("audio_path", None)
    out0 = a.out or os.path.join(STUDIO, "studio.html")
    mpath = os.path.join(os.path.dirname(out0), "studio-media.json")
    try:
        if os.path.exists(mpath):
            media = {**json.load(open(mpath, encoding="utf-8")), **media}
    except Exception:
        pass
    try:
        os.makedirs(os.path.dirname(mpath), exist_ok=True)
        io.open(mpath, "w", encoding="utf-8").write(json.dumps(media, ensure_ascii=False))
    except OSError:
        pass

    payload = {"title": a.title or os.path.basename(os.path.normpath(a.dir)),
               "plays": plays, "errors": errs}
    sfx = {}
    notes = {}
    for bank, name in (("normal", "note-normal.ogg"), ("soft", "note-soft.ogg"), ("drum", "note-drum.ogg")):
        p = os.path.join(a.sfxdir, name)
        try:
            if os.path.exists(p):
                notes[bank] = base64.b64encode(open(p, "rb").read()).decode("ascii")
        except OSError:
            pass
    if notes:
        sfx["notes"] = notes
    try:
        if a.keysfx and os.path.exists(a.keysfx):
            sfx["key"] = base64.b64encode(open(a.keysfx, "rb").read()).decode("ascii")
    except OSError:
        pass
    if sfx:
        payload["sfx"] = sfx
    html = TEMPLATE.replace("__DATA__", json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    out = a.out or os.path.join(STUDIO, "studio.html")
    try:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        io.open(out, "w", encoding="utf-8").write(html)
    except OSError as e:
        sys.exit("[studio] cannot write %s: %s" % (out, e))
    print(json.dumps({"out": out, "plays": len(plays), "errors": len(errs),
                      "kb": len(html) // 1024}, ensure_ascii=False))


TEMPLATE = r"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>replay studio</title>
<style>
:root{--bg:#101218;--pan:#171a22;--line:#252a36;--fg:#e7eaf1;--dim:#8b93a7;--acc:#ffd166;--red:#ff5c5c;--blu:#7fb2ff}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.45 "Segoe UI",system-ui,sans-serif;overflow:hidden}
#app{display:flex;height:100vh}
#side{width:300px;flex:0 0 300px;background:var(--pan);border-right:1px solid var(--line);display:flex;flex-direction:column}
#side h1{font-size:13px;margin:0;padding:10px 12px;border-bottom:1px solid var(--line);font-weight:600}
#side h1 small{color:var(--dim);font-weight:400}
#filt{padding:8px 10px;border-bottom:1px solid var(--line);display:flex;flex-direction:column;gap:6px}
#filt .frow{display:flex;align-items:center;gap:6px}
#filt .flab{width:42px;font-size:11px;color:var(--dim);flex:none}
#filt input,#filt select{flex:1;min-width:0;background:#0f1219;color:var(--fg);border:1px solid #2f3646;border-radius:6px;padding:3px 6px;font:12px Consolas,inherit}
#filt button{flex:none;padding:3px 8px;font-size:11px;border-radius:6px}
#filt #fmatch{color:#7cf58c}
#failhdr{font-size:12px;margin:0;padding:8px 12px;border-top:1px solid var(--line);border-bottom:1px solid var(--line);color:var(--dim);font-weight:600}
#failhdr small{font-weight:400;color:#8b93a7}
#failbox{display:flex;flex-direction:column;min-height:0}
#fails{max-height:32%;overflow:auto}
#fails .row{padding:6px 12px}
#fails .row:hover{background:#20242f}
#viewbar{display:flex;gap:8px;padding:8px 10px;border-bottom:1px solid var(--line)}
#viewbar button{flex:1;padding:6px 8px;border-radius:8px}
#failfilter{display:flex;gap:6px;padding:8px 10px;flex-wrap:wrap}
#failfilter button{padding:3px 8px;font-size:11px;border-radius:8px}
#failfilter button.on{background:#2a2f3d;border-color:#4a5470;color:#e7eaf1}
#summary{display:none;overflow:auto;flex:1}
#summary .grp{padding:6px 12px;font-size:11px;color:#8b93a7;background:#141821;border-bottom:1px solid #1d212b;position:sticky;top:0;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
#sumtool{display:none;gap:6px;align-items:center;padding:6px 10px;border-bottom:1px solid var(--line);font-size:11px}
#sumtool input{background:#0f1219;color:var(--fg);border:1px solid #2f3646;border-radius:6px;padding:2px 6px;font:11px Consolas,monospace;width:64px}
#sumtool input#hmin{width:44px}
#sumtool button{padding:3px 8px;font-size:11px;border-radius:6px}
#summary .hot{padding:1px 6px;font-size:10px;border-radius:6px;border-color:#6b5a2a;color:var(--acc)}
#summary .grp2{padding:4px 12px 4px 20px;font-size:11px;color:#6f7890;background:#11151d;border-bottom:1px solid #1a1f29}
#summary .row{padding:5px 12px;cursor:pointer}
#summary .row:hover{background:#20242f}
#summary .tri{padding:8px 12px;border-bottom:1px solid #1a1f29;cursor:pointer}
#summary .tri:hover{background:#20242f}
#summary .tri.on{background:#2b2b1c;box-shadow:inset 3px 0 0 var(--acc)}
#summary .tri .tr1{display:flex;gap:8px;align-items:baseline}
#summary .tri .badge{font:10px/1.7 Consolas,monospace;border-radius:6px;padding:0 6px;border:1px solid #3a4050;color:#8b93a7}
#summary .tri .badge.hi{border-color:#6b5a2a;color:var(--acc)}
#summary .tri .tt{color:var(--dim);font:11px Consolas,monospace}
#summary .tri .tn{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}
#summary .tri .ts{font:11px Consolas,monospace;color:var(--dim)}
#summary .tri .tr2{font-size:11px;color:#c9a95c;margin-top:3px;padding-left:2px}
button:focus-visible,input:focus-visible{outline:2px solid #7fb2ff;outline-offset:2px}
.jd100{color:#7cf58c}.jd50{color:#6fb2ff}.jdmiss{color:#ff5c5c}
#list{overflow:auto;flex:1}
.row{padding:8px 12px;border-bottom:1px solid #1a1f29;cursor:pointer;display:flex;gap:8px;align-items:baseline}
.row .t{color:#6f7890;font-variant-numeric:tabular-nums}
.row .m{font-weight:500}
.row:hover{background:#1d2230}
.row.on{background:#2b2b1c;box-shadow:inset 3px 0 0 var(--acc)}
.row.on .m{color:#ffffff}
@keyframes pulseDot{0%,100%{opacity:.35}50%{opacity:1}}
.row.playing .t::before{content:"▶ ";color:var(--acc)}
.row.playing .t::after{content:" ●";color:#7cf58c;animation:pulseDot 1s infinite}
.row .s .acc{color:#e7eaf1}
.row .t{color:var(--dim);font:11px Consolas,monospace;min-width:38px}
.row .m{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}
.row .s{font:11px Consolas,monospace;color:var(--dim);text-align:right}
.row .s b{color:var(--fg)}
#main{flex:1;display:flex;flex-direction:column;min-width:0}
#bar{display:flex;gap:8px;align-items:center;padding:8px 12px;border-bottom:1px solid var(--line);flex-wrap:wrap}
#bar .title{font-weight:600;margin-right:auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:40vw}
#stage{position:relative;flex:1;min-height:0;display:flex;align-items:center;justify-content:center;background:#0b0d11}
#fade{position:absolute;inset:0;background:#06080c;opacity:0;pointer-events:none;z-index:5}
canvas{display:block}
#hud{position:absolute;left:14px;top:10px;font:12px/1.55 Consolas,monospace;text-shadow:0 1px 3px #000;pointer-events:none;white-space:pre}
#hud b{color:var(--acc)}
#foot{display:flex;gap:8px;align-items:center;padding:8px 12px;border-top:1px solid var(--line);flex-wrap:wrap}
button{background:#1e2330;color:var(--fg);border:1px solid #2f3646;border-radius:5px;padding:4px 9px;cursor:pointer;font-size:12px;font-family:inherit}
button:hover{background:#283043}
button.on{background:#3a3320;border-color:#6b5a2a;color:var(--acc)}
input[type=number]{background:#0f1219;color:var(--fg);border:1px solid #2f3646;border-radius:5px;padding:3px 6px;width:78px;font:13px Consolas,monospace}
input[type=range]{accent-color:var(--acc)}
#tl{flex:1;min-width:120px}
.chip{border-color:#6b5a2a;color:var(--acc)}
.hint{color:var(--dim);font-size:11px}
#errbar{width:100%;display:block;background:#0b0d11;border-top:1px solid var(--line)}
</style></head><body>
<div id="app">
  <aside id="side">
    <h1 id="sidetitle">session <small id="sidecount"></small></h1>
    <div id="viewbar">
      <button id="vtri">分诊</button><button id="vplay" class="on">总览</button><button id="vsum">详情</button><button id="vmap">单图概览</button>
    </div>
    <div id="sumtool">
      <span class="hint">热点</span><input id="hwin" type="number" value="1000" step="250" min="200">
      <span class="hint">ms ≥</span><input id="hmin" type="number" value="2" min="1">
      <button id="csvbtn">导出 CSV</button>
    </div>
    <div id="filt">
      <div class="frow"><span class="flab">图名</span><input id="fname" placeholder="图名 / 谱师 / 难度"></div>
      <div class="frow"><span class="flab">日期</span><select id="fdate"></select></div>
      <div class="frow"><span class="flab">准确率</span>
        <input id="faccmin" type="number" step="0.1" placeholder="min" style="width:58px">
        <span class="hint">~</span>
        <input id="faccmax" type="number" step="0.1" placeholder="max" style="width:58px">
        <button id="fclear">重置</button></div>
      <div class="frow"><span class="hint" id="fmatch"></span></div>
    </div>
    <div id="list"></div>
    <div id="failbox">
      <h1 id="failhdr">失误点 <small id="failcount"></small></h1>
      <div id="failfilter">
        <button data-j="2" class="on">100</button>
        <button data-j="1" class="on">50</button>
        <button data-j="0" class="on">MISS</button>
        <button id="failall">全部</button>
      </div>
      <div id="fails"></div>
    </div>
    <div id="summary"></div>
  </aside>
  <section id="main">
    <div id="bar">
      <span class="title" id="title">—</span>
      <span class="hint" id="meta"></span>
      <button id="prev">▲ 上一把</button><button id="next">▼ 下一把</button>
    </div>
    <div id="stage"><canvas id="cv" width="1024" height="768"></canvas><div id="fade"></div><div id="hud"></div></div>
    <canvas id="errbar" width="1024" height="96"></canvas>
    <div id="foot">
      <button id="pp">▶</button>
      <span class="hint">t =</span>
      <input id="tbox" type="number" step="0.01" min="0" value="0">
      <span class="hint">s</span>
      <button data-jump="-1000">−1s</button><button data-jump="-100">−0.1s</button>
      <button data-jump="-16.7">−帧</button><button data-jump="16.7">+帧</button>
      <button data-jump="100">+0.1s</button><button data-jump="1000">+1s</button>
      <button data-sp="0.25">0.25×</button><button data-sp="0.5">0.5×</button><button data-sp="1" class="on">1×</button>
      <button id="sfx" class="on">♪ 音效</button>
      <input id="volsfx" type="range" min="0" max="100" value="55" style="width:70px" title="音效音量">
      <span class="hint" id="volsfxlab">效 55%</span>
      <button id="errtxt" class="on">± 误差字</button>
      <button id="aload">♪ 载入音频</button>
      <span class="hint">偏移</span><input id="aoff" type="number" value="0" step="10" style="width:62px">
      <input id="afile" type="file" accept="audio/*" style="display:none">
      <input id="vol" type="range" min="0" max="100" value="65" style="width:78px" title="音量">
      <span class="hint" id="vollab">65%</span>
      <input id="tl" type="range" min="0" max="1000" step="0.5" value="0">
      <span class="hint" id="clock">0.00 / 0.00</span>
      <button id="walk">提要</button>
    </div>
    <div id="foot2" style="display:flex;gap:6px;padding:0 12px 8px;flex-wrap:wrap"></div>
  </section>
</div>
<script>
var D = __DATA__;
var COMBO_COL = ['#ffc04d', '#66d97a', '#5aa9ff', '#ff6b81'];
var P = D.plays || [];
var lastErr = '';
window.onerror = function(m, s, l){ lastErr = String(m).slice(0, 80) + '@' + l; return false; };
var LS = {
  get: function(k, d){
    try { var v = localStorage.getItem('studio.' + k); return v === null ? d : JSON.parse(v); }
    catch (e){ return d; }
  },
  set: function(k, v){
    try { localStorage.setItem('studio.' + k, JSON.stringify(v)); } catch (e){}
  }
};
var st = {i:0, t:0, playing:false, speed:1, walk:null, fadeAt:0,
          flt:{2:true,1:true,0:true}, mode:'play', hwin:1000, hmin:2, hoverX:null, focus:null};
var cv = document.getElementById('cv'), ctx = cv.getContext('2d');
var eb = document.getElementById('errbar'), ectx = eb.getContext('2d');
var S = (cv.width - 88) / 512;
var OX = 44, OY = (cv.height - 384 * S) / 2;
var volMul = 0.65;
var volSfx = 0.55;
var errTxtOn = true;
var JD_COLOR = { 3: '#ffffff', 2: '#7cf58c', 1: '#6fb2ff', 0: '#ff5c5c', 4: '#9aa4b8' };
function jname(j){ return j === 3 ? '300' : j === 2 ? '100' : j === 1 ? '50' : j === 0 ? 'MISS' : '?'; }
function judgeText(p){
  var j = p.judge;
  if (!j) return '';
  var c = j.calc, h = j.hdr;
  var fmt = function(o){ return o['300'] + '/' + o['100'] + '/' + o['50'] + '/' + o.miss; };
  if (j.diff === 0) return ' · 判定估算 ' + fmt(c) + '（300/100/50/miss，与头部一致 ✓）';
  if (!j.ok) return ' · ⚠ 判定估算与头部差 ' + j.diff + '，不上色';
  return ' · 判定估算 ' + fmt(c) + ' vs 头部 ' + fmt(h) + '（差 ' + j.diff + '）';
}
var listEl = document.getElementById('list');
var tl = document.getElementById('tl'), tbox = document.getElementById('tbox');
var clock = document.getElementById('clock'), titleEl = document.getElementById('title');
var metaEl = document.getElementById('meta'), hud = document.getElementById('hud');
var chipsEl = document.getElementById('foot2'), ppBtn = document.getElementById('pp');
var RAD = 32;

function pad(n){ return (n<10?'0':'')+n; }
function fmt(ms){ var s = ms/1000; return s.toFixed(2); }

function buildList(){
  var q = (document.getElementById('fname').value || '').toLowerCase().trim();
  var dsel = document.getElementById('fdate').value;
  var lo = parseFloat(document.getElementById('faccmin').value);
  var hi = parseFloat(document.getElementById('faccmax').value);
  listEl.innerHTML = '';
  var shown = 0;
  P.forEach(function(p, i){
    var nice = p.name || p.title;
    if (q && (nice + ' ' + (p.time_iso || '') + ' ' + p.acc).toLowerCase().indexOf(q) < 0) return;
    if (dsel && (p.time_iso || '').slice(0, 10) !== dsel) return;
    if (!isNaN(lo) && p.acc < lo) return;
    if (!isNaN(hi) && p.acc > hi) return;
    shown++;
    var d = document.createElement('div');
    d.className = 'row' + (i===st.i?' on':'');
    var tt = p.time_iso ? p.time_iso.slice(5,16).replace('T',' ') : '--';
    d.innerHTML = '<span class="t">' + tt + '</span>' +
      '<span class="m">' + nice + '</span>' +
      '<span class="s"><b>' + p.acc + '%</b><br>' + p.miss + 'm/' + p.n100 + 'x100</span>';
    d.onclick = function(){ load(i); };
    d.dataset.i = i;
    listEl.appendChild(d);
  });
  var fm = document.getElementById('fmatch');
  if (fm) fm.textContent = shown === P.length ? '' : '筛出 ' + shown + ' / ' + P.length + ' 把';
  if (!shown){
    listEl.innerHTML = '<div class="row"><span class="m" style="color:#8b93a7">没有符合条件的把</span></div>';
  }
}

// —— 分诊：先回答「这次要不要看」，再给「看哪一把、从哪一秒看」 ——
// 依据：社区复盘是例外驱动（分不清早晚 / 分不清 aim 还是 tap / 同一错误反复出现时才看）。
// 所以这一页不按时间排，只按「值得看」排，每一行都能一步落到最差的那一秒。
function median(a){
  if (!a.length) return 0;
  var b = a.slice().sort(function(x, y){ return x - y; });
  var m = b.length >> 1;
  return b.length % 2 ? b[m] : (b[m - 1] + b[m]) / 2;
}
function pctile(a, q){
  if (!a.length) return 0;
  var b = a.slice().sort(function(x, y){ return x - y; });
  var k = Math.min(b.length - 1, Math.max(0, Math.ceil(q * b.length) - 1));
  return b[k];
}
function triOf(p){
  if (p._tri) return p._tri;
  var objs = p.objs || [], pts = p.points || [];
  var maxAim = 0, maxAimT = 0, c = {2: 0, 1: 0, 0: 0}, firstFailT = null;
  for (var i = 0; i < pts.length; i++){
    if (pts[i].aim > maxAim){ maxAim = pts[i].aim; maxAimT = pts[i].t * 1000; }
  }
  var failsT = [];
  for (var k = 0; k < objs.length; k++){
    var o = objs[k], j = o[8];
    if (j < 0 || j > 2) continue;
    c[j]++;
    if (j <= 1) failsT.push(o[0]);
    if (firstFailT === null || o[0] < firstFailT) firstFailT = o[0];
  }
  // 失误成簇：5 秒内最多几颗 miss/50 —— 「同一处反复错」才是值得回看的形状；
  // 100 不算失误（密集图 5 秒里三四个 100 是常态），散落的 miss 也不算。
  failsT.sort(function(a, b){ return a - b; });
  var cluster = 0, clusterT = null;
  for (var l = 0, r = 0; r < failsT.length; r++){
    while (failsT[r] - failsT[l] > 5000) l++;
    if (r - l + 1 > cluster){ cluster = r - l + 1; clusterT = failsT[l]; }
  }
  var n = p.objects || objs.length || 0;
  p._tri = {
    maxAim: maxAim, maxAimT: maxAimT,
    n100r: n > 0 ? (p.n100 || 0) / n * 100 : 0,
    miss: p.miss || c[0] || 0,
    firstFailT: firstFailT,
    cluster: cluster, clusterT: clusterT,
    ok: !!(p.judge && p.judge.ok)
  };
  return p._tri;
}
function buildTriage(){
  var box = document.getElementById('summary');
  box.innerHTML = '';
  var ok = [];
  P.forEach(function(p, i){ var t = triOf(p); if (t.ok) ok.push({ i: i, p: p, t: t }); });
  if (!ok.length){
    box.innerHTML = '<div class="row"><span class="m" style="color:#8b93a7">没有可靠的判定数据，无法分诊</span></div>';
    return;
  }
  var aims = [], n100s = [], accs = [];
  ok.forEach(function(x){
    if (x.t.maxAim > 0) aims.push(x.t.maxAim);
    n100s.push(x.t.n100r);
    accs.push(x.p.acc || 0);
  });
  var p90aim = pctile(aims, 0.9), p90n = pctile(n100s, 0.9), accMed = median(accs);
  var groups = {};
  ok.forEach(function(x){
    var k = x.p.md5 || x.p.name;
    (groups[k] = groups[k] || []).push(x);
  });
  ok.forEach(function(x){
    var g = groups[x.p.md5 || x.p.name], top = 0;
    for (var gi = 0; gi < g.length; gi++) if ((g[gi].p.acc || 0) > top) top = g[gi].p.acc;
    x.gap = g.length >= 2 ? top - (x.p.acc || 0) : 0;
  });
  var hi = 0;
  ok.forEach(function(x){
    var t = x.t, why = [], go = null;
    if (t.cluster >= 4){
      why.push('5s 内 ' + t.cluster + ' 处 miss/50');
      go = t.clusterT;
    }
    if (t.maxAim > 0 && t.maxAim >= Math.max(2.0, p90aim)){
      why.push('aim 超 p90');
      if (go === null) go = t.maxAimT;
    }
    if (t.n100r >= Math.max(8, p90n)){
      why.push('100 超 p90');
      if (go === null) go = t.firstFailT;
    }
    if (x.gap >= 2){
      why.push('同图比最好低 ' + x.gap.toFixed(1) + 'pp');
      if (go === null) go = t.firstFailT;
    }
    if (!why.length && t.miss >= 5 && (x.p.acc || 0) < accMed - 1){
      why.push('miss ' + t.miss + ' · acc 低于中位');
      go = t.firstFailT;
    }
    x.why = why;
    if (why.length) hi++;
    x.go = go === null ? (t.maxAimT || t.firstFailT || 0) : go;
    x.score = t.cluster + (t.maxAim > 0 ? t.maxAim : 0) + t.n100r / 4 + (x.gap > 0 ? x.gap : 0);
  });
  ok.sort(function(a, b){
    if (!!a.why.length !== !!b.why.length) return a.why.length ? -1 : 1;
    return b.score - a.score;
  });
  var head = document.createElement('div');
  head.className = 'grp';
  head.textContent = '分诊：' + P.length + ' 把 · 可靠 ' + ok.length + ' · 值得看 ' + hi +
    (P.length > ok.length ? '（' + (P.length - ok.length) + ' 把判定不可靠不计）' : '') +
    (hi ? ' —— 先看前 3 行，点一行直达那一秒' : ' —— 没有明显异常，可以直接开下一轮');
  box.appendChild(head);
  ok.forEach(function(x){
    var t = x.t, p = x.p;
    var line2 = (x.why.length ? x.why.join(' · ') + ' · ' : '') +
      'aim ' + (t.maxAim > 0 ? t.maxAim.toFixed(2) : '—') + '（p90 ' + p90aim.toFixed(2) + '）· ' +
      '100 ' + t.n100r.toFixed(1) + '%（p90 ' + p90n.toFixed(1) + '%）' +
      (x.why.length ? ' · 先看 ' + tfmt(x.go) : '');
    var d = document.createElement('div');
    d.className = 'tri' + (x.i === st.i ? ' on' : '');
    d.innerHTML =
      '<div class="tr1">' +
      '<span class="badge' + (x.why.length ? ' hi' : '') + '">' + (x.why.length ? '看' : '平') + '</span>' +
      '<span class="tt">' + (p.time_iso ? p.time_iso.slice(11, 16) : '--') + '</span>' +
      '<span class="tn">' + (p.name || p.title) + '</span>' +
      '<span class="ts">' + p.acc + '% · ' + t.miss + 'm/' + (p.n100 || 0) + '×100</span></div>' +
      '<div class="tr2">' + line2 + '</div>';
    d.onclick = function(){
      load(x.i);
      var prev = box.querySelector('.tri.on');
      if (prev) prev.classList.remove('on');
      d.classList.add('on');
      st.playing = false; ppBtn.textContent = '▶';
      st.focus = { t: x.go, until: performance.now() + 2500 };
      seek(Math.max(0, x.go - 800));
      flashFade();
    };
    box.appendChild(d);
  });
}

function play(){ return P[st.i]; }

function load(i){
  st.i = Math.max(0, Math.min(P.length-1, i));
  st.t = 0; st.playing = false; st.walk = null;
  flashFade();
  ppBtn.textContent = '▶';
  var p = play();
  p._jo = !!(p.judge && p.judge.ok);
  if (!p.keyTimes){
    var kt = [], prevK = 0;
    for (var fi = 0; fi < p.frames.length; fi++){
      var kk = p.frames[fi][3] & 15;
      if (kk && !prevK) kt.push(p.frames[fi][0]);
      prevK = kk;
    }
    p.keyTimes = kt;
  }
  RAD = (54.4 - 4.48 * (p.cs||4)) * S;
  tl.max = p.len_ms;
  titleEl.textContent = p.name || p.title;
  metaEl.textContent = p.acc + '% · ' + p.miss + ' miss · ' + p.n100 + '×100 · combo ' + p.combo +
    ' · AR' + p.ar + ' OD' + p.od + ' · ' + (p.time_iso||'') + judgeText(p);
  markPlaying();
  var curRow = listEl.querySelector('.row[data-i="' + i + '"]');
  if (curRow && curRow.scrollIntoView) curRow.scrollIntoView({ block: 'nearest' });
  buildChips();
  buildFails();
  autoAudio();
  seek(0);
}

function buildChips(){
  chipsEl.innerHTML = '';
  var p = play();
  (p.points||[]).forEach(function(pt){
    var b = document.createElement('button');
    b.className = 'chip';
    b.textContent = pt.t.toFixed(2) + 's · ' + (pt.kind==='s'?'滑条':'圆') + ' ' + pt.aim + 'mm';
    b.onclick = function(){ st.walk = null; seek(pt.t*1000 - 400); st.playing = true; last = performance.now(); flashFade(); ppBtn.textContent='⏸'; };
    chipsEl.appendChild(b);
  });
  if (!(p.points||[]).length){ chipsEl.innerHTML = '<span class="hint">没有可看的高 aim 点</span>'; }
}

// 本把的 100 / 50 / MISS 列表（点一条跳过去）
function buildFails(){
  var p = play(), box = document.getElementById('fails');
  box.innerHTML = '';
  if (!p._jo){
    document.getElementById('failcount').textContent = '判定不可靠';
    box.innerHTML = '<div class="row"><span class="m" style="color:#8b93a7">这把判定估算与头部差太多，不列</span></div>';
    return;
  }
  var rows = [], c = { 2: 0, 1: 0, 0: 0 };
  for (var i = 0; i < p.objs.length; i++){
    var o = p.objs[i];
    if (o[8] >= 3 || o[8] < 0) continue;
    rows.push(o);
    c[o[8]]++;
  }
  document.getElementById('failcount').textContent =
    '100×' + c[2] + ' · 50×' + c[1] + ' · MISS×' + c[0];
  setFilterCounts(c);
  rows = rows.filter(function(o){ return st.flt[o[8]]; });
  if (!rows.length){
    box.innerHTML = '<div class="row"><span class="m" style="color:#7cf58c">当前筛选下没有失误点</span></div>';
    return;
  }
  rows.forEach(function(o){
    var d = document.createElement('div');
    d.className = 'row';
    var jd = o[8];
    var col = jd === 2 ? 'jd100' : jd === 1 ? 'jd50' : 'jdmiss';
    var err = (o[12] === null || o[12] === undefined) ? '—'
      : ((o[12] > 0 ? '+' : '') + o[12].toFixed(0) + 'ms');
    d.innerHTML = '<span class="t">' + tfmt(o[0]) + '</span>' +
      '<span class="m ' + col + '">' + (jd === 2 ? '100' : jd === 1 ? '50' : 'MISS') +
      ' · ' + err + ' · ' + (o[3] === 's' ? '滑条' : '圆') + ' ' + o[4].toFixed(1) + 'mm</span>';
    d.onclick = function(){
      st.focus = {t: o[0], until: performance.now() + 2500};
      seek(Math.max(0, o[0] - 1000));
      st.playing = true; last = performance.now(); flashFade();
      if (audioEl){ syncAudio(true); audioEl.play().catch(function(){}); }
      ppBtn.textContent = '⏸'; markPlaying();
    };
    box.appendChild(d);
  });
}

// 全场汇总：所有把的失误点按时间排，点一条跳到那把
var SUMMARY_CAP = 600;

function tfmt(ms){
  var sec = ms / 1000;
  var mm = Math.floor(sec / 60);
  var ss = (sec % 60).toFixed(1);
  if (parseFloat(ss) >= 60){ ss = '00.0'; mm++; }
  if (ss.length < 4) ss = '0' + ss;
  return mm + ':' + ss;
}

function makeFailRow(p, pi, o){
  var d = document.createElement('div');
  d.className = 'row';
  var jd = o[8];
  var col = jd === 2 ? 'jd100' : jd === 1 ? 'jd50' : 'jdmiss';
  var err = (o[12] === null || o[12] === undefined) ? '—'
    : ((o[12] > 0 ? '+' : '') + o[12].toFixed(0) + 'ms');
  d.innerHTML = '<span class="t">' + tfmt(o[0]) + '</span><span class="m ' + col + '">' +
    (jd === 2 ? '100' : jd === 1 ? '50' : 'MISS') + ' · ' + err + ' · ' +
    (o[3] === 's' ? '滑条' : '圆') + ' ' + o[4].toFixed(1) + 'mm</span>';
  d.onclick = function(){
    if (st.i !== pi){ load(pi); }
    st.focus = {t: o[0], until: performance.now() + 2500};
    seek(Math.max(0, o[0] - 1000));
    st.playing = true; last = performance.now(); flashFade();
    if (audioEl){ syncAudio(true); audioEl.play().catch(function(){}); }
    ppBtn.textContent = '⏸'; markPlaying();
  };
  return d;
}

function buildSummary(){
  var box = document.getElementById('summary');
  box.innerHTML = '';
  var total = 0, shown = 0, gc = {2: 0, 1: 0, 0: 0};
  for (var pi = 0; pi < P.length; pi++){
    var p = P[pi];
    if (!(p.judge && p.judge.ok)) continue;
    var rows = [];
    for (var i = 0; i < p.objs.length; i++){
      var o = p.objs[i];
      if (o[8] >= 3 || o[8] < 0) continue;
      if (!st.flt[o[8]]) continue;
      rows.push(o);
    }
    for (var ri = 0; ri < rows.length; ri++) gc[rows[ri][8]]++;
    if (!rows.length) continue;
    total += rows.length;
    if (shown >= SUMMARY_CAP) continue;
    var head = document.createElement('div');
    head.className = 'grp';
    head.textContent = (p.time_iso ? p.time_iso.slice(5, 16).replace('T', ' ') + ' · ' : '') +
      (p.name || p.title) + ' — ' + rows.length + ' 处';
    box.appendChild(head);
    for (var k = 0; k < rows.length && shown < SUMMARY_CAP; k++){
      box.appendChild(makeFailRow(p, pi, rows[k]));
      shown++;
    }
  }
  setFilterCounts(gc);
  setFilterCounts(gc2);
  if (!total){
    box.innerHTML = '<div class="row"><span class="m" style="color:#7cf58c">没有符合条件的失误点</span></div>';
    return;
  }
  if (total > shown){
    var more = document.createElement('div');
    more.className = 'grp';
    more.textContent = '共 ' + total + ' 处，仅显示前 ' + shown + ' 处';
    box.appendChild(more);
  }
}

// 按图聚合：同一张图的多次尝试放一起，标出重复失误的时间热点
function buildByMap(){
  var box = document.getElementById('summary');
  box.innerHTML = '';
  var groups = {}, order = [];
  for (var pi = 0; pi < P.length; pi++){
    var p = P[pi];
    if (!(p.judge && p.judge.ok)) continue;
    var rows = [];
    for (var i = 0; i < p.objs.length; i++){
      var o = p.objs[i];
      if (o[8] >= 3 || o[8] < 0) continue;
      if (!st.flt[o[8]]) continue;
      rows.push(o);
    }
    if (!rows.length) continue;
    var key = p.md5 || p.name;
    if (!groups[key]){ groups[key] = {name: p.name || p.title, plays: []}; order.push(key); }
    groups[key].plays.push({pi: pi, p: p, rows: rows});
  }
  var CAP = 800, shown = 0, total = 0, gc2 = {2: 0, 1: 0, 0: 0};
  order.forEach(function(key){
    var g = groups[key];
    var times = [];
    g.plays.forEach(function(x){ x.rows.forEach(function(o){ times.push(o[0]); }); });
    total += times.length;
    g.plays.forEach(function(x){ x.rows.forEach(function(o){ gc2[o[8]]++; }); });
    var win = st.hwin, bmap = {};
    times.forEach(function(t){ var b = Math.floor(t / win) * win; bmap[b] = (bmap[b] || 0) + 1; });
    var hot = Object.keys(bmap).map(function(k){ return {t: +k, n: bmap[k]}; })
      .filter(function(h){ return h.n >= st.hmin; })
      .sort(function(a, b){ return b.n - a.n; })
      .slice(0, 4);
    var head = document.createElement('div');
    head.className = 'grp';
    var label = document.createElement('span');
    label.textContent = g.name + ' — ' + g.plays.length + ' 次 · 共 ' + times.length + ' 处';
    head.appendChild(label);
    hot.forEach(function(h){
      var hb = document.createElement('button');
      hb.className = 'hot';
      hb.textContent = tfmt(h.t) + '×' + h.n;
      hb.onclick = function(){
        for (var gi = 0; gi < g.plays.length; gi++){
          var x = g.plays[gi];
          for (var r = 0; r < x.rows.length; r++){
            var o = x.rows[r];
            if (o[0] >= h.t && o[0] < h.t + win){
              if (st.i !== x.pi){ load(x.pi); }
              st.playing = false; ppBtn.textContent = '▶';
              seek(Math.max(0, o[0] - 350));
              return;
            }
          }
        }
      };
      head.appendChild(hb);
    });
    box.appendChild(head);
    g.plays.forEach(function(x){
      var sub = document.createElement('div');
      sub.className = 'grp2';
      sub.textContent = (x.p.time_iso ? x.p.time_iso.slice(5, 16).replace('T', ' ') : '') +
        ' · ' + x.p.acc + '% · ' + x.rows.length + ' 处';
      box.appendChild(sub);
      for (var k = 0; k < x.rows.length && shown < CAP; k++){
        box.appendChild(makeFailRow(x.p, x.pi, x.rows[k]));
        shown++;
      }
    });
  });
  setFilterCounts(gc);
  setFilterCounts(gc2);
  if (!total){
    box.innerHTML = '<div class="row"><span class="m" style="color:#7cf58c">没有符合条件的失误点</span></div>';
    return;
  }
  if (total > shown){
    var more = document.createElement('div');
    more.className = 'grp';
    more.textContent = '共 ' + total + ' 处，仅显示前 ' + shown + ' 处';
    box.appendChild(more);
  }
}

// 二分定位帧索引（用于按键历史条的起始帧）
function idxAt(ms){
  var F = play().frames;
  if (!F.length) return 0;
  if (ms <= F[0][0]) return 0;
  var lo = 0, hi = F.length - 1;
  while (lo < hi){
    var mid = (lo + hi + 1) >> 1;
    if (F[mid][0] <= ms) lo = mid; else hi = mid - 1;
  }
  return lo;
}

function frameAt(ms){
  var F = play().frames, lo = 0, hi = F.length-1;
  if (!F.length) return [0,256,192,0];
  if (ms <= F[0][0]) return F[0];
  while (lo < hi){ var mid = (lo+hi+1)>>1; if (F[mid][0] <= ms) lo = mid; else hi = mid-1; }
  return F[lo];
}

// ---- 音效（WebAudio 现场合成，不依赖谱面音频文件）
var actx = null, sfxOn = true, keySfxOn = false, fired = {note:0, key:0}, audioErr = '';
function ensureAudio(){
  if (actx) return actx;
  try {
    var C = window.AudioContext || window.webkitAudioContext;
    if (!C){ audioErr = 'no AudioContext'; return null; }
    actx = new C();
    audioErr = 'ok';
    loadSfx();
  } catch (e){ actx = null; audioErr = String(e && e.message || e); return null; }
  if (actx.state === 'suspended'){ actx.resume(); }
  return actx;
}
var noiseBuf = null;
function initNoise(){
  if (!actx || noiseBuf) return;
  var n = Math.max(64, Math.floor(actx.sampleRate * 0.05));
  noiseBuf = actx.createBuffer(1, n, actx.sampleRate);
  var d = noiseBuf.getChannelData(0);
  for (var i = 0; i < n; i++){
    d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, 3.2);
  }
}
function playHit(vol, freq, dur, q){
  if (!actx) return;
  initNoise();
  var t0 = actx.currentTime;
  vol = vol * volSfx;
  var src = actx.createBufferSource(); src.buffer = noiseBuf;
  var bp = actx.createBiquadFilter(); bp.type = 'bandpass';
  bp.frequency.value = freq; bp.Q.value = q || 0.8;
  var g1 = actx.createGain(); g1.gain.value = vol;
  src.connect(bp); bp.connect(g1); g1.connect(masterNode());
  src.start(t0); src.stop(t0 + dur);
  var o = actx.createOscillator(); o.type = 'sine';
  o.frequency.setValueAtTime(freq * 0.45, t0);
  var g2 = actx.createGain();
  g2.gain.setValueAtTime(vol * 0.55, t0);
  g2.gain.exponentialRampToValueAtTime(0.0001, t0 + dur * 0.9);
  o.connect(g2); g2.connect(masterNode());
  o.start(t0); o.stop(t0 + dur);
}
function noteHit(bank){
  if (!sfxOn || !actx) return;
  var buf = sfxBuf.note[bank] || sfxBuf.note[0];
  if (buf) playBuf(buf, 0.30); else playHit(0.15, 2200, 0.055);
  fired.note++;
}
function keyHit(){ if (!keySfxOn || !actx) return; if (sfxBuf.key) playBuf(sfxBuf.key, 0.22); else playHit(0.08, 3400, 0.03, 1.4); fired.key++; }

// 真实 hitsound（按谱面 hitSample 分 normal/soft/drum）
var sfxBuf = { note: [null, null, null], key: null };
var _master = null;
function masterNode(){
  if (!_master){
    var g = actx.createGain(); g.gain.value = 1.0;
    var comp = actx.createDynamicsCompressor();
    comp.threshold.value = -8;
    comp.knee.value = 6;
    comp.ratio.value = 12;
    comp.attack.value = 0.002;
    comp.release.value = 0.12;
    g.connect(comp); comp.connect(actx.destination);
    _master = g;
  }
  return _master;
}

function playBuf(buf, vol){
  var s = actx.createBufferSource(); s.buffer = buf;
  var g = actx.createGain(); g.gain.value = vol * volSfx;
  s.connect(g); g.connect(masterNode()); s.start(0);
}
function loadSfx(){
  if (!actx || !D.sfx) return;
  var dec = function(b64, cb){
    try {
      var bin = atob(b64), u8 = new Uint8Array(bin.length);
      for (var i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
      actx.decodeAudioData(u8.buffer, cb, function(){});
    } catch (e){}
  };
  if (D.sfx.notes){
    ['normal', 'soft', 'drum'].forEach(function(bk, i){
      if (D.sfx.notes[bk] && !sfxBuf.note[i]) dec(D.sfx.notes[bk], function(buf){ sfxBuf.note[i] = buf; });
    });
  }
  if (D.sfx.key && !sfxBuf.key) dec(D.sfx.key, function(buf){ sfxBuf.key = buf; });
}

function resetPtr(){
  var p = play();
  st.objPtr = 0;
  while (st.objPtr < p.objs.length && p.objs[st.objPtr][0] < st.t) st.objPtr++;
  st.keyPtr = 0;
  while (st.keyPtr < p.keyTimes.length && p.keyTimes[st.keyPtr] < st.t) st.keyPtr++;
}
function updateInputs(){
  var p = play();
  tl.value = st.t;
  tbox.value = (st.t/1000).toFixed(2);
  clock.textContent = fmt(st.t) + ' / ' + fmt(p.len_ms);
}
function fireCross(){
  var p = play(), O = p.objs, K = p.keyTimes;
  while (st.objPtr < O.length && O[st.objPtr][0] <= st.t){ noteHit(O[st.objPtr][11] || 0); st.objPtr++; }
  while (st.keyPtr < K.length && K[st.keyPtr] <= st.t){ st.keyPtr++; }
}

function seek(ms){
  var p = play();
  st.t = Math.max(0, Math.min(p.len_ms, ms));
  resetPtr();
  updateInputs();
  if (audioEl) syncAudio(true);
  draw();
}

function pauseAll(){
  st.playing = false;
  ppBtn.textContent = '▶';
  if (audioEl) audioEl.pause();
  markPlaying();
  try { if (window.__probe) window.__probe(); } catch (e){}
}

// 通过本地服务自动取音轨（http 模式下无需手动选文件）
function autoAudio(){
  if (location.protocol.indexOf('http') !== 0) return;
  var p = play();
  if (!p || !p.md5) return;
  if (audioEl && audioEl.__md5 === p.md5) return;      // 同一张图不重建
  if (audioEl){
    try { audioEl.pause(); audioEl.src = ''; audioEl.load(); } catch (e){}
    audioEl = null;
  }
  var a = new Audio('/audio?id=' + encodeURIComponent(p.md5));
  a.__md5 = p.md5;
  a.preload = 'auto';
  a.volume = Math.min(1, volMul);
  a.addEventListener('error', function(){ if (audioEl === a) audioEl = null; });
  a.addEventListener('loadedmetadata', function(){
    // 只对齐一次；canplay / playing 会反复触发，不能挂在这里（会形成 seek 循环）
    syncAudio(true);
    if (st.playing) a.play().catch(function(){});
  });
  audioEl = a;
  document.getElementById('aload').textContent = '♪ ' + (p.audio_name || '内置音轨');
  syncAudio(true);
}

// 播放中只做「轻微调速」纠偏；硬 seek 会在音频缓冲上反复重定位，听起来就是爆音
var lastDriftFix = 0;
function driftSync(){
  if (!audioEl || !st.playing) return;
  if (audioEl.paused){ audioEl.play().catch(function(){}); return; }
  var now = performance.now();
  if (now - lastDriftFix < 1200) return;
  var target = Math.max(0, (st.t + aOff) / 1000);
  var d = audioEl.currentTime - target;
  if (Math.abs(d) > 1.5){
    lastDriftFix = now;
    try { audioEl.currentTime = target; } catch (e){}
    audioEl.playbackRate = st.speed;
  }
}

// ---- 背景音乐（手动载入本地音频，不随文件分发）
var audioEl = null, aOff = 0;
function syncAudio(force){
  if (!audioEl) return;
  var target = Math.max(0, (st.t + aOff) / 1000);
  if (audioEl.readyState < 1) return;              // 元数据还没到，别设 currentTime
  if (Math.abs(audioEl.currentTime - target) < 0.08 && st.playing) return;
  if (force || Math.abs(audioEl.currentTime - target) > 0.12){
    try { audioEl.currentTime = target; } catch (e){}
  }
  audioEl.playbackRate = st.speed;
  audioEl.volume = Math.min(1, volMul);
}
function bindAudio(file){
  if (audioEl){ audioEl.pause(); audioEl = null; }
  var url = URL.createObjectURL(file);
  audioEl = new Audio(url);
  audioEl.preload = 'auto';
  audioEl.volume = Math.min(1, volMul);
  var nm = file.name;
  document.getElementById('aload').textContent = '♪ ' + (nm.length > 14 ? nm.slice(0, 14) + '…' : nm);
  syncAudio(true);
  if (st.playing) audioEl.play();
}

function draw(){
  var p = play(), F = p.frames, O = p.objs;
  var t = st.t;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = '#0b0d11'; ctx.fillRect(0,0,cv.width,cv.height);
  ctx.strokeStyle = '#1b2030'; ctx.strokeRect(0.5,0.5,cv.width-1,cv.height-1);
  ctx.save();
  ctx.translate(OX, OY);

  var f = frameAt(t);
  // 光标轨迹：按年龄渐隐（lazer 回放的 trail 观感）
  var i, prevG = null;
  for (i = 0; i < F.length; i++){
    var g = F[i];
    if (g[0] > t) break;
    if (g[0] < t - 450){ prevG = g; continue; }
    if (prevG){
      var age = (t - g[0]) / 450;
      var a = Math.max(0, 1 - age);
      ctx.strokeStyle = 'rgba(255,209,102,' + (0.6 * a).toFixed(3) + ')';
      ctx.lineWidth = 0.8 + 2.6 * a;
      ctx.beginPath();
      ctx.moveTo(prevG[1]*S, prevG[2]*S);
      ctx.lineTo(g[1]*S, g[2]*S);
      ctx.stroke();
    }
    prevG = g;
  }
  // 按键反馈：记录最近一次按下的时间（扩散圈跟着光标画）
  var kAge = 9999, pk = 0;
  for (i = 0; i < F.length; i++){
    var gk = F[i];
    if (gk[0] > t) break;
    var kk = gk[3] & 15;
    if (kk && !pk) kAge = t - gk[0];
    pk = kk;
  }

  // objects with approach rings
  for (i=0;i<O.length;i++){
    var o = O[i], ot = o[0], ox = o[1], oy = o[2], kind = o[3], aim = o[4];
    var age = t - ot;
    var appear = t - (ot - p.preempt);
    // 滑条活到自己的尾巴（最多 12 秒），圆/头照旧 350ms
    var life = (kind === 's' && o[10] && o[10] > ot)
      ? Math.min(o[10] - ot + 350, 12000) : 350;
    if (age < -p.preempt || age > life) continue;
    var alpha = age < 0 ? 1 : Math.max(0, 1 - age/life);
    ctx.globalAlpha = alpha;
    var jd = p._jo ? o[8] : -1, col = JD_COLOR[jd >= 0 ? jd : 4];
    ctx.strokeStyle = col;
    ctx.lineWidth = 2.8;
    if (o[9] >= 0 && p.paths && p.paths[o[9]]){
      var poly = p.paths[o[9]];
      // 条形滑条：先铺一条粗轨道（近似游戏里的滑条本体），再压一条细轮廓
      ctx.lineCap = 'round';
      ctx.globalAlpha = alpha * 0.28;
      ctx.lineWidth = Math.max(7, RAD * 0.95);
      ctx.beginPath(); ctx.moveTo(poly[0][0]*S, poly[0][1]*S);
      for (var pi = 1; pi < poly.length; pi++) ctx.lineTo(poly[pi][0]*S, poly[pi][1]*S);
      ctx.stroke();
      ctx.globalAlpha = alpha * 0.75;
      ctx.lineWidth = 1.6;
      ctx.stroke();
      ctx.lineCap = 'butt';
      ctx.globalAlpha = alpha;
    }
    ctx.beginPath(); ctx.arc(ox*S, oy*S, RAD, 0, 6.2832); ctx.stroke();
    // 回看点高亮：点 chip / 失误点后，目标物件脉冲 + 滑条整体描亮 2.5 秒
    if (st.focus && Math.abs(ot - st.focus.t) < 2 && performance.now() < st.focus.until){
      var fp2 = (performance.now() % 800) / 800;
      ctx.globalAlpha = (1 - fp2) * 0.95;
      ctx.strokeStyle = '#ffd166'; ctx.lineWidth = 2.6;
      ctx.beginPath(); ctx.arc(ox*S, oy*S, RAD * (1.2 + 0.7 * fp2), 0, 6.2832); ctx.stroke();
      if (o[9] >= 0 && p.paths && p.paths[o[9]]){
        var fpath = p.paths[o[9]];
        ctx.globalAlpha = 0.55; ctx.lineWidth = 5; ctx.strokeStyle = '#ffd166';
        ctx.beginPath(); ctx.moveTo(fpath[0][0]*S, fpath[0][1]*S);
        for (var fpi = 1; fpi < fpath.length; fpi++) ctx.lineTo(fpath[fpi][0]*S, fpath[fpi][1]*S);
        ctx.stroke();
        ctx.globalAlpha = 0.9; ctx.lineWidth = 2.6; ctx.strokeStyle = '#fff3c4';
        ctx.beginPath(); ctx.moveTo(fpath[0][0]*S, fpath[0][1]*S);
        for (var fpj = 1; fpj < fpath.length; fpj++) ctx.lineTo(fpath[fpj][0]*S, fpath[fpj][1]*S);
        ctx.stroke();
      }
      ctx.globalAlpha = alpha; ctx.lineWidth = 2.8;
    }

    // 折返滑条：尾端画 osu 常见的折返箭头（普通滑条不画任何标记）
    if (kind === 's' && o[9] >= 0 && p.paths && p.paths[o[9]] && age > -p.preempt && age < life){
      var sld = (o[14] > 0 && o[10]) ? Math.round((o[10] - ot) / o[14]) : 1;
      if (sld >= 2){
        var tps = p.paths[o[9]], tlen = tps.length;
        if (tlen >= 2){
          var tail = tps[tlen - 1];
          var ang = Math.atan2(tail[1] - tps[tlen - 2][1], tail[0] - tps[tlen - 2][0]);
          var bx = Math.cos(ang), by = Math.sin(ang);
          var nx = Math.cos(ang + Math.PI / 2), ny = Math.sin(ang + Math.PI / 2);
          var tx = tail[0] * S, ty = tail[1] * S;
          ctx.globalAlpha = alpha;
          ctx.strokeStyle = '#ffd166';
          ctx.lineWidth = 2.6;
          ctx.lineCap = 'round';
          for (var ci = 0; ci < 2; ci++){
            var off = 3 + ci * 7;
            var cx0 = tx - bx * off, cy0 = ty - by * off;
            ctx.beginPath();
            ctx.moveTo(cx0 + nx * 7, cy0 + ny * 7);
            ctx.lineTo(cx0 + bx * 2, cy0 + by * 2);
            ctx.lineTo(cx0 - nx * 7, cy0 - ny * 7);
            ctx.stroke();
          }
          ctx.lineCap = 'butt';
          ctx.globalAlpha = alpha;
        }
      }
    }

    // 滑条球：沿真实路径按时间比例移动
    if (kind === 's' && o[10] && o[9] >= 0 && t >= ot && t <= o[10] && p.paths[o[9]]){
      var poly2 = p.paths[o[9]], total2 = 0, acc2 = 0, k2;
      for (k2 = 1; k2 < poly2.length; k2++)
        total2 += Math.hypot(poly2[k2][0] - poly2[k2-1][0], poly2[k2][1] - poly2[k2-1][1]);
      var dur2 = o[10] - ot;
      // tick 点（按 span 折返取路径比例）
      if (o[13] && o[13].length && o[14] > 0){
        for (var ti = 0; ti < o[13].length; ti++){
          var tv = o[13][ti];
          var sp = Math.floor((tv - ot) / o[14]);
          var fr = ((tv - ot) % o[14]) / o[14];
          if (sp % 2 === 1) fr = 1 - fr;
          var targetT = total2 * Math.min(1, Math.max(0, fr));
          var accT = 0, done = false, k4;
          for (k4 = 1; k4 < poly2.length; k4++){
            var segT = Math.hypot(poly2[k4][0] - poly2[k4-1][0], poly2[k4][1] - poly2[k4-1][1]);
            if (accT + segT >= targetT){
              var kt = segT > 0 ? (targetT - accT) / segT : 0;
              var tx2 = (poly2[k4-1][0] + (poly2[k4][0] - poly2[k4-1][0]) * kt) * S;
              var ty2 = (poly2[k4-1][1] + (poly2[k4][1] - poly2[k4-1][1]) * kt) * S;
              var near = Math.abs(t - tv) < 120;
              ctx.globalAlpha = near ? 1 : 0.4;
              ctx.fillStyle = near ? '#ffffff' : '#8fd0ff';
              ctx.beginPath(); ctx.arc(tx2, ty2, near ? 4.5 : 2.6, 0, 6.2832); ctx.fill();
              ctx.globalAlpha = 1;
              done = true;
              break;
            }
            accT += segT;
          }
          if (done) continue;
        }
      }
      var target2 = total2 * Math.min(1, Math.max(0, (t - ot) / dur2));
      for (k2 = 1; k2 < poly2.length; k2++){
        var seg2 = Math.hypot(poly2[k2][0] - poly2[k2-1][0], poly2[k2][1] - poly2[k2-1][1]);
        if (acc2 + seg2 >= target2){
          var kk2 = seg2 > 0 ? (target2 - acc2) / seg2 : 0;
          ctx.globalAlpha = 1;
          ctx.fillStyle = '#ffffff';
          ctx.beginPath();
          ctx.arc((poly2[k2-1][0] + (poly2[k2][0] - poly2[k2-1][0]) * kk2) * S,
                  (poly2[k2-1][1] + (poly2[k2][1] - poly2[k2-1][1]) * kk2) * S, 4.5, 0, 6.2832);
          ctx.fill();
          break;
        }
        acc2 += seg2;
      }
    }
    if (age >= 0){
      if (jd >= 0){
        ctx.fillStyle = JD_COLOR[jd];
        ctx.beginPath(); ctx.arc(ox*S, oy*S, 4, 0, 6.2832); ctx.fill();
      } else if (aim >= 1.2){
        ctx.fillStyle = '#ff5c5c';
        ctx.beginPath(); ctx.arc(ox*S, oy*S, 3.5, 0, 6.2832); ctx.fill();
      }
    }
    ctx.globalAlpha = 1;
  }

  // cursor（osu 常见大小：外圈 + 内点）
  var cx = f[1]*S, cy = f[2]*S;
  if (kAge < 240){
    var aa = 1 - kAge / 240;
    ctx.strokeStyle = 'rgba(255,255,255,' + (0.7 * aa).toFixed(3) + ')';
    ctx.lineWidth = 2;
    ctx.beginPath(); ctx.arc(cx, cy, 13 + 16 * (1 - aa), 0, 6.2832); ctx.stroke();
  }
  ctx.beginPath(); ctx.arc(cx, cy, 12, 0, 6.2832);
  ctx.fillStyle = 'rgba(18,22,30,0.55)'; ctx.fill();
  ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2.2; ctx.stroke();
  ctx.beginPath(); ctx.arc(cx, cy, 4.5, 0, 6.2832);
  ctx.fillStyle = kAge < 240 ? '#ffffff' : '#ffd166'; ctx.fill();
  ctx.restore();

  // 按键覆盖层：每行 = 键块 + 历史条（同一水平轴，和上面的判定条对齐）
  var kb = f[3];
  var rowH = 26, rowGap = 5, baseX = 16;
  var baseY = cv.height - 14 - 2 * rowH - rowGap - 6;
  var HX = baseX + 52, HW = 176, t0h = t - 2000;
  var iStart = idxAt(t - 2300);

  for (var ki = 0; ki < 2; ki++){
    var bit = ki === 0 ? 1 : 2;
    var on = kb & bit;
    var y = baseY + ki * (rowH + rowGap);

    var kc = bit === 1 ? '#ffd166' : '#7fd4ff';
    var kcFill = bit === 1 ? 'rgba(255,209,102,0.9)' : 'rgba(127,212,255,0.9)';
    ctx.fillStyle = on ? kcFill : 'rgba(36,43,56,0.9)';
    ctx.fillRect(baseX, y, 44, rowH);
    ctx.strokeStyle = on ? kc : '#2f3646';
    ctx.lineWidth = 1.2;
    ctx.strokeRect(baseX + 0.6, y + 0.6, 43.2, rowH - 1.2);
    ctx.fillStyle = on ? '#12141a' : '#8b93a7';
    ctx.font = 'bold 14px Consolas';
    ctx.fillText(ki === 0 ? 'M1' : 'M2', baseX + 8, y + 18);

    var HH = rowH - 12, HY = y + 6;
    ctx.fillStyle = 'rgba(255,255,255,0.05)';
    ctx.fillRect(HX, HY, HW, HH);

    var prevOn = false, startT = 0;
    for (var i3 = iStart; i3 < F.length; i3++){
      var g3 = F[i3];
      if (g3[0] > t) break;
      var on3 = (g3[3] & bit) !== 0;
      if (!prevOn && on3) startT = g3[0];
      if (prevOn && !on3){
        var xa = HX + HW * (startT - t0h) / 2000;
        var xb = HX + HW * (g3[0] - t0h) / 2000;
        var cr = Math.max(HX, xa), cl = Math.min(HX + HW, xb);
        if (cl > cr){
          ctx.fillStyle = bit === 1 ? '#ffd166' : '#7fd4ff';
          ctx.fillRect(cr, HY, cl - cr, HH);
        }
      }
      prevOn = on3;
    }
    if (prevOn){
      var xa2 = Math.max(HX, HX + HW * (startT - t0h) / 2000);
      if (xa2 < HX + HW){
        ctx.fillStyle = bit === 1 ? '#ffd166' : '#7fd4ff';
        ctx.fillRect(xa2, HY, HX + HW - xa2, HH);
      }
    }
  }

  // HUD
  var prev = null, nxt = null;
  for (i=0;i<O.length;i++){
    if (O[i][0] <= t) prev = O[i];
    else { nxt = O[i]; break; }
  }
  function line(o){
    if (!o) return '—';
    var d = o[0] - t;
    return 't=' + (o[0]/1000).toFixed(2) + 's (' + (d>0?'+':'') + d.toFixed(0) + 'ms) ' +
      jname(o[8]) + ' aim ' + o[4].toFixed(2) + 'mm' +
      (o[5]===null ? '' : ' key ' + (o[5]>0?'+':'') + o[5].toFixed(0) + 'ms');
  }
  var keys = f[3];
  hud.textContent = 't = ' + (t/1000).toFixed(2) + 's\nM1 ' + ((keys&1)?'■':'□') + '   M2 ' + ((keys&2)?'■':'□') +
    '\n上一颗 ' + line(prev) + '\n下一颗 ' + line(nxt);
  drawErrBar();
}

function drawErrBar(){
  var p = play(), O = p.objs, t = st.t;
  var dpr = eb.__dpr || 1;
  var W = eb.width / dpr, H = eb.height / dpr;
  ectx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ectx.clearRect(0, 0, W, H);
  ectx.fillStyle = '#0a0c10'; ectx.fillRect(0, 0, W, H);

  var padL = 132, padR = 210, top = 16, bot = H - 16;
  var mid = (top + bot) / 2, half = (bot - top) / 2;
  var od = p.od || 8;
  var w300 = 80 - 6 * od, w100 = 140 - 8 * od, w50 = 200 - 10 * od;
  var tWin = 8000;
  var x0 = padL, xr = W - padR;
  var startT = Math.max(0, t - tWin);

  var d300 = w300 / 110 * half;
  ectx.fillStyle = 'rgba(95,212,138,0.07)';
  ectx.fillRect(x0, mid - d300, xr - x0, d300 * 2);

  [[w100, '#242c3d'], [w50, '#1b2230']].forEach(function(pr){
    var dy = pr[0] / 110 * half;
    ectx.strokeStyle = pr[1]; ectx.lineWidth = 1;
    ectx.beginPath();
    ectx.moveTo(x0, mid - dy); ectx.lineTo(xr, mid - dy);
    ectx.moveTo(x0, mid + dy); ectx.lineTo(xr, mid + dy);
    ectx.stroke();
  });
  ectx.strokeStyle = '#3b4562'; ectx.lineWidth = 1;
  ectx.beginPath(); ectx.moveTo(x0, mid); ectx.lineTo(xr, mid); ectx.stroke();

  ectx.strokeStyle = 'rgba(255,255,255,0.05)';
  for (var g = Math.ceil(startT / 1000) * 1000; g <= t; g += 1000){
    var gx = x0 + (xr - x0) * ((g - startT) / tWin);
    ectx.beginPath(); ectx.moveTo(gx, top); ectx.lineTo(gx, bot); ectx.stroke();
  }

  var list = [];
  for (var i = 0; i < O.length; i++){
    var o = O[i];
    if (o[0] > t) break;
    if (t - o[0] > tWin) continue;
    list.push(o);
  }

  var errs = [], lateN = 0, bw = 5;
  for (var k = 0; k < list.length; k++){
    var oo = list[k];
    var e = (oo[12] === null || oo[12] === undefined) ? 0 : oo[12];
    var jd = oo[8];
    if (jd >= 3) errs.push(e);
    if (e > 0) lateN++;
    var x = x0 + (xr - x0) * ((oo[0] - startT) / tWin);
    var h = Math.max(2, Math.min(1, Math.abs(e) / 110) * half);
    var col;
    if (jd >= 3) col = 'rgba(190,200,215,0.30)';
    else if (jd === 2) col = 'rgba(124,245,140,0.45)';
    else if (jd === 1) col = '#6fb2ff';
    else col = '#ff5c5c';
    ectx.fillStyle = col;
    if (e >= 0) ectx.fillRect(x - bw / 2, mid, bw, h);
    else ectx.fillRect(x - bw / 2, mid - h, bw, h);
  }

  var ur = 0, avg = 0;
  if (errs.length > 1){
    var m = errs.reduce(function(a, b){ return a + b; }, 0) / errs.length;
    var v = errs.reduce(function(a, b){ return a + (b - m) * (b - m); }, 0) / (errs.length - 1);
    ur = Math.sqrt(v) * 10; avg = m;
  }

  var ax = xr + 30, ay = mid - Math.max(-1, Math.min(1, avg / 110)) * half;
  ectx.fillStyle = '#ffd166';
  ectx.beginPath();
  ectx.moveTo(ax, ay); ectx.lineTo(ax - 8, ay - 6); ectx.lineTo(ax - 8, ay + 6);
  ectx.closePath(); ectx.fill();

  ectx.font = '11px Consolas, monospace'; ectx.fillStyle = '#7b849b';
  ectx.fillText('UNSTABLE RATE', 16, 24);
  ectx.font = 'bold 32px Consolas, monospace'; ectx.fillStyle = '#ffd166';
  ectx.fillText(errs.length > 1 ? ur.toFixed(0) : '--', 16, 58);
  ectx.font = '11px Consolas, monospace'; ectx.fillStyle = '#9aa3b8';
  ectx.fillText('早 ' + (errs.length ? Math.round((errs.length - lateN) / errs.length * 100) : 0) +
                '%  晚 ' + (errs.length ? Math.round(lateN / errs.length * 100) : 0) + '%', 16, 78);

  ectx.font = '12px Consolas, monospace'; ectx.fillStyle = '#c9d1e0';
  ectx.fillText('avg ' + (errs.length ? (avg > 0 ? '+' : '') + avg.toFixed(1) + 'ms' : '--'), W - padR + 48, 28);
  ectx.fillText('n ' + errs.length, W - padR + 48, 48);
  ectx.font = '11px Consolas, monospace'; ectx.fillStyle = '#7b849b';
  ectx.fillText('±' + Math.round(w300) + '/' + Math.round(w100) + '/' + Math.round(w50), W - padR + 48, 68);

  // 悬停读数
  if (st.hoverX !== null && st.hoverX >= x0 && st.hoverX <= xr){
    var ht = startT + (st.hoverX - x0) / (xr - x0) * tWin;
    var best = null, bd = 1e9;
    for (var q = 0; q < list.length; q++){
      var dd = Math.abs(list[q][0] - ht);
      if (dd < bd){ bd = dd; best = list[q]; }
    }
    if (best && bd < 400){
      var hx = x0 + (xr - x0) * ((best[0] - startT) / tWin);
      ectx.strokeStyle = 'rgba(255,255,255,0.35)';
      ectx.setLineDash([3, 3]);
      ectx.beginPath(); ectx.moveTo(hx, top); ectx.lineTo(hx, bot); ectx.stroke();
      ectx.setLineDash([]);
      var jd2 = best[8];
      var txt = (best[0] / 1000).toFixed(2) + 's · ' +
        (jd2 === 3 ? '300' : jd2 === 2 ? '100' : jd2 === 1 ? '50' : 'MISS') + ' · ' +
        ((best[12] === null || best[12] === undefined) ? '—' : ((best[12] > 0 ? '+' : '') + best[12].toFixed(0) + 'ms'));
      ectx.font = '12px Consolas, monospace';
      var tw = ectx.measureText(txt).width;
      var tx = Math.min(Math.max(hx - tw / 2, x0), xr - tw);
      ectx.fillStyle = 'rgba(10,12,16,0.92)';
      ectx.fillRect(tx - 6, top - 2, tw + 12, 18);
      ectx.fillStyle = '#e7eaf1';
      ectx.fillText(txt, tx, top + 12);
    }
  }
}

var last = 0, lastDraw = 0;
function advance(ms){
  var p = play();
  st.t = Math.max(0, Math.min(p.len_ms, ms));
  fireCross();
  updateInputs();
}

function loop(now){
  if (st.playing){
    var dt = now - last; last = now;
    var p = play();
    if (!st.walk){
      advance(st.t + dt*st.speed);
      driftSync();
      if (st.t >= p.len_ms){ st.playing = false; ppBtn.textContent='▶'; markPlaying(); }
    } else {
      var w = st.walk;
      if (!w.phase){
        st.t = Math.max(0, w.t*1000 - 1800); resetPtr(); updateInputs();
        if (audioEl) syncAudio(true);          // 巡播跳到下一段时音频一起跳
        flashFade();
        w.phase = 1; w.mark = now;
      } else if (now - w.mark > 3200){
        var pts = p.points || [];
        w.k = w.k + 1;
        if (w.k < pts.length){ w.t = pts[w.k].t; w.phase = 0; }
        else if (st.i+1 < P.length){
          load(st.i+1);
          st.playing = true; ppBtn.textContent='⏸'; last = now;
          var npts = play().points || [];
          st.walk = {t:(npts[0]||{t:0}).t, k:0, phase:0};
          if (audioEl){ syncAudio(true); audioEl.play().catch(function(){}); }
        } else { st.playing = false; st.walk = null; ppBtn.textContent='▶'; }
      } else {
        advance(w.t*1000 - 1800 + (now - w.mark)*st.speed);
        driftSync();
      }
    }
  }
  if (!st.playing || now - lastDraw > 20){ draw(); lastDraw = now; }
  requestAnimationFrame(loop);
}

// ---- controls
ppBtn.onclick = function(){
  ensureAudio();
  if (st.playing){
    st.playing = false; ppBtn.textContent = '▶';
    if (audioEl) audioEl.pause();
  } else {
    st.playing = true; st.walk = null; last = performance.now(); ppBtn.textContent = '⏸';
    if (audioEl){ syncAudio(true); audioEl.play(); }
  }
  markPlaying();
};
document.getElementById('sfx').onclick = function(){
  ensureAudio(); sfxOn = !sfxOn; this.className = sfxOn ? 'on' : '';
};
document.getElementById('volsfx').oninput = function(){
  volSfx = this.value / 100;
  document.getElementById('volsfxlab').textContent = '效 ' + this.value + '%';
  LS.set('volsfx', volSfx);
};
document.getElementById('aload').onclick = function(){ document.getElementById('afile').click(); };
document.getElementById('afile').onchange = function(){
  if (this.files && this.files[0]) bindAudio(this.files[0]);
};
document.getElementById('aoff').onchange = function(){
  var v = parseFloat(this.value);
  if (!isNaN(v)){ aOff = v; LS.set('aoff', aOff); if (audioEl) syncAudio(true); }
};

document.getElementById('errtxt').onclick = function(){
  errTxtOn = !errTxtOn;
  this.className = errTxtOn ? 'on' : '';
  LS.set('errtxt', errTxtOn);
};
document.getElementById('vol').oninput = function(){
  volMul = this.value / 100;
  document.getElementById('vollab').textContent = '歌 ' + this.value + '%';
  LS.set('vol', volMul);
  if (audioEl) audioEl.volume = Math.min(1, volMul);
};
// 点画布上的圆 → 跳到那颗（考虑内边距与缩放）
cv.onclick = function(e){
  var r = cv.getBoundingClientRect();
  var x = ((e.clientX - r.left) / r.width * cv.width - OX) / S;
  var y = ((e.clientY - r.top) / r.height * cv.height - OY) / S;
  var p = play(), best = null, bd = 1e9;
  for (var i = 0; i < p.objs.length; i++){
    var o = p.objs[i];
    if (Math.abs(o[0] - st.t) > 8000) continue;
    var d = (o[1] - x) * (o[1] - x) + (o[2] - y) * (o[2] - y);
    if (d < bd){ bd = d; best = o; }
  }
  if (best && bd < 3600){
    st.playing = false; ppBtn.textContent = '▶';
    seek(best[0]);
  }
};
document.getElementById('prev').onclick = function(){ load(st.i-1); };
document.getElementById('next').onclick = function(){ load(st.i+1); };
document.querySelectorAll('[data-jump]').forEach(function(b){
  b.onclick = function(){ var v = parseFloat(b.dataset.jump); seek(st.t + v); };
});
document.querySelectorAll('[data-sp]').forEach(function(b){
  b.onclick = function(){
    st.speed = parseFloat(b.dataset.sp);
    document.querySelectorAll('[data-sp]').forEach(function(x){ x.className = (x===b?'on':''); });
    LS.set('speed', st.speed);
    if (audioEl) audioEl.playbackRate = st.speed;
  };
});
tl.oninput = function(){ pauseAll(); seek(parseFloat(tl.value)); };
tbox.onchange = function(){
  var v = parseFloat(tbox.value);
  if (!isNaN(v)){ pauseAll(); seek(v*1000); }
};
document.getElementById('walk').onclick = function(){
  var p = play();
  if (!p.points || !p.points.length) return;
  st.walk = {t:p.points[0].t, k:0, phase:0};
  st.playing = true; last = performance.now(); ppBtn.textContent='⏸';
};

// 视图切换：本把 / 全场汇总
function setMode(m){
  st.mode = m;
  var isPlay = m === 'play';
  document.getElementById('vtri').className = m === 'tri' ? 'on' : '';
  document.getElementById('vplay').className = isPlay ? 'on' : '';
  document.getElementById('vsum').className = m === 'sum' ? 'on' : '';
  document.getElementById('vmap').className = m === 'map' ? 'on' : '';
  document.getElementById('list').style.display = isPlay ? 'block' : 'none';
  document.getElementById('filt').style.display = isPlay ? 'flex' : 'none';
  document.getElementById('failbox').style.display = isPlay ? 'flex' : 'none';
  document.getElementById('summary').style.display = isPlay ? 'none' : 'block';
  document.getElementById('sumtool').style.display = (m === 'sum' || m === 'map') ? 'flex' : 'none';
  if (m === 'tri') buildTriage();
  else if (m === 'sum') buildSummary();
  else if (m === 'map') buildByMap();
}
document.getElementById('vtri').onclick = function(){ setMode('tri'); };
document.getElementById('vplay').onclick = function(){ setMode('play'); };
document.getElementById('vsum').onclick = function(){ setMode('sum'); };
document.getElementById('vmap').onclick = function(){ setMode('map'); };

var _fltLabels = {2: '100', 1: '50', 0: 'MISS'};
function setFilterCounts(c){
  document.querySelectorAll('#failfilter button[data-j]').forEach(function(b){
    var j = +b.dataset.j;
    b.textContent = _fltLabels[j] + (c ? ' · ' + (c[j] || 0) : '');
    b.title = c ? (_fltLabels[j] + ' 共 ' + (c[j] || 0) + ' 颗') : _fltLabels[j];
  });
}

function rebuildSide(){
  if (st.mode === 'tri') buildTriage();
  else if (st.mode === 'sum') buildSummary();
  else if (st.mode === 'map') buildByMap();
  else buildFails();
}

// 失误点筛选
document.querySelectorAll('#failfilter button[data-j]').forEach(function(b){
  b.onclick = function(){
    var j = +b.dataset.j;
    st.flt[j] = !st.flt[j];
    b.className = st.flt[j] ? 'on' : '';
    LS.set('flt', st.flt);
    rebuildSide();
  };
});
document.getElementById('failall').onclick = function(){
  st.flt = {2:true, 1:true, 0:true};
  document.querySelectorAll('#failfilter button[data-j]').forEach(function(b){ b.className = 'on'; });
  LS.set('flt', st.flt);
  rebuildSide();
};

// 导出 CSV（当前筛选下的全部失误点）
function exportCSV(){
  var rows = ['date,time_iso,map,judgement,err_ms,kind,aim_mm,off_sec'];
  function add(p, o){
    var jd = o[8] === 2 ? '100' : o[8] === 1 ? '50' : 'MISS';
    rows.push([
      (p.time_iso || '').slice(0, 10),
      p.time_iso || '',
      '"' + String(p.name || p.title || '').replace(/"/g, '""') + '"',
      jd,
      (o[12] === null || o[12] === undefined) ? '' : o[12],
      o[3] === 's' ? 'slider' : 'circle',
      o[4],
      (o[0] / 1000).toFixed(2)
    ].join(','));
  }
  for (var pi = 0; pi < P.length; pi++){
    var p = P[pi];
    if (!(p.judge && p.judge.ok)) continue;
    for (var i = 0; i < p.objs.length; i++){
      var o = p.objs[i];
      if (o[8] >= 3 || o[8] < 0 || !st.flt[o[8]]) continue;
      add(p, o);
    }
  }
  var blob = new Blob(['\ufeff' + rows.join('\n')], {type: 'text/csv;charset=utf-8'});
  var url = URL.createObjectURL(blob);
  var a = document.createElement('a');
  a.href = url;
  a.download = 'studio-fails.csv';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(function(){ URL.revokeObjectURL(url); }, 2000);
}
document.getElementById('csvbtn').onclick = exportCSV;
document.getElementById('hwin').oninput = function(){
  var v = parseInt(this.value, 10);
  if (v >= 200){ st.hwin = v; if (st.mode === 'map') buildByMap(); }
};
document.getElementById('hmin').oninput = function(){
  var v = parseInt(this.value, 10);
  if (v >= 1){ st.hmin = v; if (st.mode === 'map') buildByMap(); }
};
document.addEventListener('keydown', function(e){
  if (e.target && e.target.tagName === 'INPUT' && e.key !== 'Enter') return;
  var k = e.key;
  if (k === ' '){ e.preventDefault(); ppBtn.click(); }
  else if (k === 'ArrowLeft'){ e.preventDefault(); seek(st.t - (e.shiftKey?100:16.7)); }
  else if (k === 'ArrowRight'){ e.preventDefault(); seek(st.t + (e.shiftKey?100:16.7)); }
  else if (k === 'ArrowUp'){ e.preventDefault(); load(st.i-1); }
  else if (k === 'ArrowDown'){ e.preventDefault(); load(st.i+1); }
  else if (k === 'Enter' && e.target === tbox){ tbox.onchange(); }
});

document.getElementById('sidecount').textContent = P.length + ' 把';
// 日期下拉：从会话里抽取
(function(){
  var ds = [];
  P.forEach(function(p){
    var d = (p.time_iso || '').slice(0, 10);
    if (d && ds.indexOf(d) < 0) ds.push(d);
  });
  ds.sort();
  var sel = document.getElementById('fdate');
  var opt = document.createElement('option');
  opt.value = ''; opt.textContent = '全部日期';
  sel.appendChild(opt);
  ds.forEach(function(d){
    var o = document.createElement('option');
    o.value = d; o.textContent = d;
    sel.appendChild(o);
  });
})();
['fname', 'fdate', 'faccmin', 'faccmax'].forEach(function(id){
  var el = document.getElementById(id);
  el.addEventListener('input', buildList);
  el.addEventListener('change', buildList);
});
document.getElementById('fclear').onclick = function(){
  document.getElementById('fname').value = '';
  document.getElementById('fdate').value = '';
  document.getElementById('faccmin').value = '';
  document.getElementById('faccmax').value = '';
  buildList();
};
document.getElementById('fname').addEventListener('keydown', function(e){
  if (e.key === 'Escape'){ this.value = ''; buildList(); }
});
buildList();
load(0);
setMode('tri');
requestAnimationFrame(loop);

// 画布自适应：保持 4:3，随窗口缩放
function fitCanvases(){
  var r = document.getElementById('stage').getBoundingClientRect();
  if (r.width < 40 || r.height < 40) return;
  var sc = Math.min(r.width / 1024, r.height / 768);
  cv.style.width = Math.floor(1024 * sc) + 'px';
  cv.style.height = Math.floor(768 * sc) + 'px';
  var pw = document.getElementById('main').getBoundingClientRect().width;
  var eh = Math.max(88, Math.min(132, Math.round(pw * 0.11)));
  eb.style.width = Math.floor(pw) + 'px';
  eb.style.height = eh + 'px';
  eb.width = Math.floor(pw * (window.devicePixelRatio || 1));
  eb.height = Math.floor(eh * (window.devicePixelRatio || 1));
  eb.__dpr = window.devicePixelRatio || 1;
}
window.addEventListener('resize', fitCanvases);
var DPR = window.devicePixelRatio || 1;
eb.__dpr = DPR;
eb.addEventListener('mousemove', function(e){
  var r = eb.getBoundingClientRect();
  st.hoverX = (e.clientX - r.left) / r.width * (eb.width / DPR);
});
eb.addEventListener('mouseleave', function(){ st.hoverX = null; });

// 切换过渡：DOM 覆盖层闪一下（不依赖 rAF）
function flashFade(){
  var f = document.getElementById('fade');
  if (!f) return;
  f.style.transition = 'none';
  f.style.opacity = '1';
  void f.offsetWidth;
  f.style.transition = 'opacity .26s ease-out';
  f.style.opacity = '0';
}

// 列表实时指示：当前把 + 是否在播
function markPlaying(){
  var rows = document.querySelectorAll('#list .row');
  for (var i = 0; i < rows.length; i++){
    var isCur = (+rows[i].dataset.i === st.i);
    rows[i].className = 'row' + (isCur ? ' on' : '') + (isCur && st.playing ? ' playing' : '');
  }
}

// 恢复偏好（音量 / 速度 / 筛选）
(function(){
  var v = LS.get('vol', 0.65);
  volMul = Math.max(0, Math.min(1, +v || 0.65));
  var vi = document.getElementById('vol');
  vi.value = Math.round(volMul * 100);
  document.getElementById('vollab').textContent = '歌 ' + vi.value + '%';
  var sp = LS.get('speed', 1);
  if (sp === 0.25 || sp === 0.5 || sp === 1){
    st.speed = sp;
    document.querySelectorAll('[data-sp]').forEach(function(b){ b.className = (+b.dataset.sp === sp) ? 'on' : ''; });
  }
  aOff = +LS.get('aoff', 0) || 0;
  document.getElementById('aoff').value = aOff;
  var vs = LS.get('volsfx', 0.55);
  volSfx = Math.max(0, Math.min(1, +vs));
  var vsi = document.getElementById('volsfx');
  vsi.value = Math.round(volSfx * 100);
  document.getElementById('volsfxlab').textContent = '效 ' + vsi.value + '%';
  var et = LS.get('errtxt', true);
  errTxtOn = !!et;
  document.getElementById('errtxt').className = errTxtOn ? 'on' : '';
  var flt = LS.get('flt', null);
  if (flt && typeof flt === 'object'){
    st.flt = flt;
    document.querySelectorAll('#failfilter button[data-j]').forEach(function(b){ b.className = st.flt[+b.dataset.j] ? 'on' : ''; });
  }
})();
fitCanvases();
markPlaying();

// debug probe: ?debug=1 -> report canvas pixel stats as DOM text (headless checks)
if (location.search.indexOf('debug') >= 0){
  var dbg = document.createElement('pre');
  dbg.id = 'dbg';
  dbg.style.cssText = 'position:fixed;right:8px;bottom:8px;font:11px Consolas;color:#6cf;background:#000a;padding:4px 6px;z-index:9;pointer-events:none';
  document.body.appendChild(dbg);
  var probe = function(){
    try { draw(); } catch (e){ lastErr = 'draw:' + e.message; }
    try {
      var img = ctx.getImageData(0, 0, cv.width, cv.height).data;
      var n = 0, dim = 0;
      for (var i = 0; i < img.length; i += 4){
        if (img[i] > 20 || img[i+1] > 20 || img[i+2] > 20) n++;
        if (img[i] || img[i+1] || img[i+2]) dim++;
      }
      var ebImg = ectx.getImageData(0, 0, eb.width, eb.height).data;
      var ebN = 0;
      for (var j = 0; j < ebImg.length; j += 4){ if (ebImg[j+3] > 0) ebN++; }
      dbg.textContent = 'DBG canvas_lit=' + n + ' canvas_nonblack=' + dim + ' errbar_lit=' + ebN +
        ' plays=' + P.length + ' t=' + st.t.toFixed(0) + ' objs=' + play().objs.length +
        ' audio=' + (actx ? actx.state : 'none') + '(' + audioErr + ')' + ' fired=' + fired.note + '/' + fired.key +
        ' paths=' + play().paths.length + ' jok=' + (play()._jo ? 1 : 0) +
        ' vol=' + volMul.toFixed(2) + ' sp=' + st.speed + ' ls=' + (function(){ try { var v = localStorage.getItem('studio.vol'); return v === null ? 'none' : v; } catch(e){ return 'blocked'; } })() +
        ' cw=' + cv.style.width + ' ch=' + cv.style.height + 
        ' px=' + cv.getContext('2d').getImageData(512, 384, 1, 1).data.join('/') + ' at=' + (audioEl ? (audioEl.currentTime.toFixed(2) + (audioEl.paused ? 'p' : 'r')) : '-') + ' au=' + (audioEl ? (audioEl.readyState + '/' + audioEl.networkState + '/' + (audioEl.error ? audioEl.error.code : '-') + '/' + audioEl.playbackRate.toFixed(3) + '/' + (audioEl.buffered.length ? audioEl.buffered.end(0).toFixed(1) : '0')) : '-') + ' err=' + lastErr +
        ' sfx=' + sfxBuf.note.filter(Boolean).length + (sfxBuf.key ? 1 : 0) +
        ' keys=' + (play().keyTimes ? play().keyTimes.length : -1);
    } catch (e){
      dbg.textContent = 'DBG error: ' + e.message;
    }
  };
  probe();
  window.__probe = probe;
  probe();
  setInterval(probe, 500);
}
</script></body></html>"""

if __name__ == "__main__":
    main()