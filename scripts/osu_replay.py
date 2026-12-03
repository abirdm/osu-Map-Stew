#!/usr/bin/env python3
"""osu-coach replay analyzer (single .osr or batch over a directory).

Usage:
  osu_replay.py --file <path.osr> [--config cfg.json] [--mapsdir dir]
  osu_replay.py --dir <dir> [--since yyyy-mm-dd] [--warmup N] [--config cfg.json] [--mapsdir dir]

Reads osu! OAuth credentials from the config JSON (client_id/client_secret),
downloads missing beatmaps by checksum from the osu! API, and prints ONE JSON
object to stdout. No secrets are echoed.
"""
import lzma, struct, os, sys, json, math, bisect, io, urllib.request, urllib.parse, statistics as st, argparse, datetime

PX_PER_MM = 28.03
# .osr 头时间戳纪元（都是 100ns tick、UTC 口径）：
#   lazer 写的 = .NET ticks（自 0001-01-01）；stable 老回放 = Windows ticks（自 1601-01-01）。
# 2026-12-01 实测核对：lazer 头 ticks 按 .NET 纪元解出 = 文件名日期 = API created_at（UTC），
# 例：Yuki Onna 头 ticks → 10:15:07 UTC == 文件名 (2026-12-01 10_15) == API 2026-12-01T10:15:07Z。
DOTNET_EPOCH_TICKS = 621355968000000000  # 0001-01-01 → 1970-01-01 的 100ns 数
WIN_EPOCH_TICKS = 116444736000000000     # 1601-01-01 → 1970-01-01 的 100ns 数


def ticks_to_iso(ticks):
    """.osr 头时间戳 → 本地时区 ISO 串（秒精度）。两个纪元数值范围不重叠，按量级判别，不猜：
    >=6e17 → .NET 纪元（lazer）；1e17~6e17 → Windows 纪元（stable）；其余 → None。
    0 / 异常 / 解出 2000~2100 年之外一律给 None。"""
    try:
        if not ticks or ticks <= 0:
            return None
        if ticks >= 600000000000000000:
            secs = (ticks - DOTNET_EPOCH_TICKS) // 10000000
        elif ticks >= 100000000000000000:
            secs = (ticks - WIN_EPOCH_TICKS) // 10000000
        else:
            return None
        if secs < 946684800 or secs > 4102444800:  # 2000-01-01 ~ 2100-01-01 之外视为异常
            return None
        dt = datetime.datetime.fromtimestamp(secs, datetime.timezone.utc).astimezone()
        return dt.replace(microsecond=0).isoformat()
    except Exception:
        return None
_token = [None]
_token_cfg = [None]


def load_cfg(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def token(cfg):
    if _token[0] is not None and _token_cfg[0] is cfg.get("client_id"):
        return _token[0]
    req = urllib.request.Request(
        "https://osu.ppy.sh/oauth/token",
        data=urllib.parse.urlencode({
            "client_id": cfg["client_id"], "client_secret": cfg["client_secret"],
            "grant_type": "client_credentials", "scope": "public"}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Accept": "application/json", "User-Agent": "osu-coach/1.0"})
    _token[0] = json.load(urllib.request.urlopen(req, timeout=40))["access_token"]
    _token_cfg[0] = cfg.get("client_id")
    return _token[0]


def dl(url, hdrs, tries=3):
    last = None
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=45).read()
        except Exception as e:
            last = e
            if i < tries - 1:
                import time; time.sleep(2 + 2 * i)
    raise last


def get_map(md5, cfg, mapsdir):
    path = os.path.join(mapsdir, md5 + ".osu")
    if os.path.exists(path) and os.path.getsize(path) > 200:
        return path
    bm = json.loads(dl("https://osu.ppy.sh/api/v2/beatmaps/lookup?checksum=" + md5,
                       {"Authorization": "Bearer " + token(cfg), "Accept": "application/json",
                        "User-Agent": "osu-coach/1.0"}).decode())
    raw = dl("https://osu.ppy.sh/osu/%d" % bm["id"], {"User-Agent": "osu-coach/1.0"})
    os.makedirs(mapsdir, exist_ok=True)
    with open(path, "wb") as f:
        f.write(raw)
    return path


def parse_osr(path):
    d = open(path, "rb").read()
    p = [0]
    def rdf(f):
        n = struct.calcsize(f)
        v = struct.unpack_from(f, d, p[0])[0]
        p[0] += n
        return v
    def rs():
        p[0] += 1
        ln = 0; sh = 0
        while True:
            b = d[p[0]]; p[0] += 1
            ln |= (b & 0x7F) << sh
            if not b & 0x80:
                break
            sh += 7
        s = d[p[0]:p[0] + ln].decode("utf-8", "replace")
        p[0] += ln
        return s
    h = {}
    rdf("<b"); rdf("<i")
    h["md5"] = rs(); rs(); rs()
    for k in ("n300", "n100", "n50", "geki", "katsu", "miss"):
        h[k] = rdf("<H")
    h["score"] = rdf("<i"); h["combo"] = rdf("<H"); rdf("<b"); h["mods"] = rdf("<i"); rs()
    h["ts_ticks"] = rdf("<q")  # 头时间戳（lazer=.NET ticks / stable=Windows ticks，见 ticks_to_iso），原来被丢弃
    rl = rdf("<i")
    raw = d[p[0]:p[0] + rl]
    txt = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(raw).decode("utf-8", "replace")
    frames = []; t = 0
    for chunk in txt.split(","):
        if not chunk:
            continue
        f = chunk.split("|")
        if len(f) < 4:
            continue
        try:
            dt, x, y, k = int(f[0]), float(f[1]), float(f[2]), int(f[3])
        except ValueError:
            continue
        if dt < -1000 and x == 0 and y == 0 and k == 0:
            break
        t += dt
        frames.append((t, x, y, k))
    h["frames"] = frames
    n = h["n300"] + h["n100"] + h["n50"] + h["miss"]
    h["judged"] = n
    h["acc"] = (300 * h["n300"] + 100 * h["n100"] + 50 * h["n50"]) / (300 * n) * 100 if n else 0
    return h


def parse_map(path):
    objs, sec, meta = [], None, {}
    for line in io.open(path, encoding="utf-8-sig", errors="replace").read().splitlines():
        ls = line.strip()
        if ls.startswith("[") and ls.endswith("]"):
            sec = ls[1:-1]; continue
        if sec == "Metadata":
            if ls.startswith("Title:"): meta["title"] = ls[6:].strip()
            elif ls.startswith("Artist:"): meta["artist"] = ls[7:].strip()
            elif ls.startswith("Version:"): meta["diff"] = ls[8:].strip()
        elif sec == "Difficulty":
            if ls.startswith("CircleSize:"): meta["cs"] = float(ls[11:].strip())
            elif ls.startswith("ApproachRate:"): meta["ar"] = float(ls[13:].strip())
        elif sec == "HitObjects":
            a = ls.split(",")
            if len(a) < 4: continue
            try:
                x, y, tt, ty = float(a[0]), float(a[1]), float(a[2]), int(a[3])
            except ValueError:
                continue
            if ty & 0b1000: continue
            objs.append((x, y, tt, ty))
    if "ar" not in meta: meta["ar"] = 5.0
    return meta, objs


def hotspots(objs, n=3, window_ms=4000):
    """Top-N hardest ~4s windows: start_sec, notes, density/s, avg_jump_px."""
    if not objs:
        return []
    times = [o[2] for o in objs]
    wins = {}
    for i in range(len(objs)):
        start = objs[i][2]
        end = start + window_ms
        j = bisect.bisect_right(times, end)
        if j - i < 2:
            continue
        chunk = objs[i:j]
        notes = len(chunk)
        density = notes / (window_ms / 1000.0)
        dists = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(chunk, chunk[1:])]
        avg_jump = st.mean(dists) if dists else 0.0
        score = density * avg_jump
        if start not in wins or score > wins[start]["score"]:
            wins[start] = dict(start_sec=round(start / 1000.0, 1), start_ms=int(start), end_ms=int(end),
                               notes=notes, density=round(density, 2), avg_jump_px=round(avg_jump, 1),
                               score=score)
    top = sorted(wins.values(), key=lambda w: -w["score"])[:n]
    for w in top:
        w.pop("score", None)
    return top


def analyze(osr, cfg, mapsdir, detail=False, review_n=3, hotspot_n=3):
    h = parse_osr(osr)
    mp = get_map(h["md5"], cfg, mapsdir)
    meta, objs = parse_map(mp)
    frames = h["frames"]
    FT = [f[0] for f in frames]
    KX = [f[3] & 0x0F for f in frames]
    downs = [frames[i + 1][0] for i in range(len(frames) - 1) if KX[i + 1] and not KX[i]]
    def cur(tm):
        i = max(0, min(bisect.bisect_right(FT, tm) - 1, len(frames) - 1))
        return frames[i][1], frames[i][2]
    cs = meta.get("cs") or 4.0
    r_screen = (512.0 / 16.0) * (1 - 0.7 * (cs - 5) / 5.0) * (1080.0 / 384.0)

    aims = []
    dxs = []
    dys = []
    aims_iso = []
    dxs_iso = []
    dys_iso = []
    offs = []
    dec = [None] * 10
    total = objs[-1][2] if objs else 1
    seg_aim = [[] for _ in range(10)]
    worst = []

    for idx, (ox, oy, ot, ty) in enumerate(objs):
        cx, cy = cur(ot)
        aim = math.hypot(cx - ox, cy - oy)
        dx = cx - ox
        dy = oy - cy  # up positive (screen y is down)
        aims.append(aim)
        dxs.append(dx); dys.append(dy)
        seg = min(9, int(ot / total * 10))
        seg_aim[seg].append(aim)
        if idx > 0 and ot - objs[idx - 1][2] >= 300:
            aims_iso.append(aim)
            dxs_iso.append(dx); dys_iso.append(dy)
            j = bisect.bisect_left(downs, ot - 110)
            best = None
            while j < len(downs) and downs[j] <= ot + 110:
                v = downs[j] - ot
                if best is None or abs(v) < abs(best):
                    best = v
                j += 1
            if best is not None:
                offs.append(best)
        gap = (ot - objs[idx - 1][2]) if idx > 0 else None
        worst.append((aim, ot, ox, oy, dx, dy, gap))

    worst.sort(key=lambda w: -w[0])

    out = dict(
        map="%s - %s [%s]" % (meta.get("artist", "?"), meta.get("title", "?"), meta.get("diff", "?")),
        md5=h["md5"],
        time_iso=ticks_to_iso(h.get("ts_ticks")),
        len_sec=round(FT[-1] / 1000.0, 1) if frames else None,  # 回放最后一帧时刻 = 实际游玩时长
        title=meta.get("title", "?"), artist=meta.get("artist", "?"), diff=meta.get("diff", "?"),
        cs=meta.get("cs"), ar=meta.get("ar"),
        acc=round(h["acc"], 2), miss=h["miss"], n100=h["n100"], n50=h["n50"],
        judged=h["judged"], combo=h["combo"], score=h["score"], objects=len(objs), mods=h.get("mods"),
        coverage=round(FT[-1] / total * 100, 1) if objs else None,
        aim=dict(
            median_px=round(st.median(aims), 1) if aims else None,
            median_mm=round(st.median(aims) / PX_PER_MM, 2) if aims else None,
            p90_px=round(sorted(aims)[int(len(aims) * 0.9)], 1) if aims else None,
            p90_mm=round(sorted(aims)[int(len(aims) * 0.9)] / PX_PER_MM, 2) if aims else None,
            max_px=round(max(aims), 1) if aims else None,
            max_mm=round(max(aims) / PX_PER_MM, 2) if aims else None,
            radius_px=round(r_screen, 1),
            within_radius_pct=round(sum(1 for a in aims if a <= r_screen) / len(aims) * 100, 1) if aims else None,
            mean_dx_mm=round(st.mean(dxs) / PX_PER_MM, 3) if dxs else None,
            mean_dy_mm=round(st.mean(dys) / PX_PER_MM, 3) if dys else None,
        ),
        aim_isolated=dict(
            n=len(aims_iso),
            median_px=round(st.median(aims_iso), 1) if aims_iso else None,
            median_mm=round(st.median(aims_iso) / PX_PER_MM, 2) if aims_iso else None,
            p90_px=round(sorted(aims_iso)[int(len(aims_iso) * 0.9)], 1) if aims_iso else None,
            p90_mm=round(sorted(aims_iso)[int(len(aims_iso) * 0.9)] / PX_PER_MM, 2) if aims_iso else None,
            max_px=round(max(aims_iso), 1) if aims_iso else None,
            max_mm=round(max(aims_iso) / PX_PER_MM, 2) if aims_iso else None,
            mean_dx_mm=round(st.mean(dxs_iso) / PX_PER_MM, 3) if dxs_iso else None,
            mean_dy_mm=round(st.mean(dys_iso) / PX_PER_MM, 3) if dys_iso else None,
            within_radius_pct=round(sum(1 for a in aims_iso if a <= r_screen) / len(aims_iso) * 100, 1) if aims_iso else None,
        ),
        timing=dict(
            isolated_n=len(offs),
            mean_offset_ms=round(st.mean(offs), 1) if offs else None,
            median_ms=round(st.median(offs), 1) if offs else None,
            sd_ms=round(st.pstdev(offs), 1) if len(offs) > 2 else None,
            UR=round(10 * st.pstdev(offs), 1) if len(offs) > 2 else None,
            early_pct=round(sum(1 for o in offs if o < 0) / len(offs) * 100, 1) if offs else None,
        ),
    )
    if detail:
        out["deciles"] = [
            dict(seg=i + 1, n=len(seg_aim[i]),
                 aim_median_px=round(st.median(seg_aim[i]), 1) if seg_aim[i] else None)
            for i in range(10) if seg_aim[i]
        ]
        out["worst_aim"] = [
            dict(aim_px=round(w[0], 1), aim_mm=round(w[0] / PX_PER_MM, 2),
                 aim_dx_mm=round(w[4] / PX_PER_MM, 2), aim_dy_mm=round(w[5] / PX_PER_MM, 2),
                 t_ms=int(w[1]), x=int(w[2]), y=int(w[3]))
            for w in worst[:8]
        ]
        hs = hotspots(objs, n=hotspot_n)
        out["hotspots"] = hs
        # 待回看点：worst-aim 前 N + 每个提神点窗口内 aim 最差的那颗；归类由人在回放里填 read/skill/focus
        points, seen = [], set()
        def add(aim, ot, ox, oy, dx, dy, gap, source):
            if int(ot) in seen:
                return
            seen.add(int(ot))
            ki = max(0, min(bisect.bisect_right(FT, ot) - 1, len(frames) - 1))
            keys = KX[ki]
            hit_err = None
            if gap is not None and gap >= 300:
                j = bisect.bisect_left(downs, ot - 110)
                best = None
                while j < len(downs) and downs[j] <= ot + 110:
                    v = downs[j] - ot
                    if best is None or abs(v) < abs(best):
                        best = v
                    j += 1
                if best is not None:
                    hit_err = round(best, 1)
            points.append({"t_ms": int(ot), "t_sec": round(ot / 1000.0, 1),
                           "aim_px": round(aim, 1), "aim_mm": round(aim / PX_PER_MM, 2),
                           "aim_dx_mm": round(dx / PX_PER_MM, 2), "aim_dy_mm": round(dy / PX_PER_MM, 2),
                           "x": int(ox), "y": int(oy), "keys": keys, "hit_err_ms": hit_err,
                           "source": source, "class": ""})
        for w in worst[:review_n]:
            add(w[0], w[1], w[2], w[3], w[4], w[5], w[6], "worst_aim")
        for h in hs:
            for w in worst:
                if h["start_ms"] <= w[1] <= h["end_ms"]:
                    add(w[0], w[1], w[2], w[3], w[4], w[5], w[6], "hotspot")
                    break
        points.sort(key=lambda p: p["t_ms"])
        out["review_points"] = points
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    ap.add_argument("--dir")
    ap.add_argument("--since")
    ap.add_argument("--config")
    ap.add_argument("--mapsdir")
    ap.add_argument("--review", type=int, default=3)
    ap.add_argument("--hotspots", type=int, default=3)
    ap.add_argument("--warmup", type=int, default=None,
                    help="标记按时间序前 N 把为热身（warmup:true 其余 false；缺时间戳的把手不参与计数、不带 warmup 键）；不传则 plays 不带 warmup 键，不猜")
    a = ap.parse_args()
    if a.warmup is not None:
        a.warmup = max(0, a.warmup)
    cfg = load_cfg(a.config) if a.config else {}
    mapsdir = a.mapsdir or os.path.join(os.path.dirname(os.path.abspath(a.config or ".")), "maps")
    os.makedirs(mapsdir, exist_ok=True)

    if a.file:
        r = analyze(a.file, cfg, mapsdir, detail=True, review_n=a.review, hotspot_n=a.hotspots)
        r["file"] = os.path.basename(a.file)
        print(json.dumps(r, ensure_ascii=False))
        return

    if a.dir:
        d = a.dir
    elif os.name == "nt" and os.environ.get("APPDATA"):
        d = os.path.join(os.environ["APPDATA"], "osu", "exports")
    else:
        d = os.path.join(os.path.dirname(os.path.abspath(a.config or ".")), "replays")
    if not os.path.isdir(d):
        print(json.dumps({"error": "dir not found: " + d}, ensure_ascii=False))
        return
    files = sorted(f for f in os.listdir(d) if f.endswith(".osr"))
    if a.since:
        files = [f for f in files if a.since in f]
    plays, errors = [], []
    for f in files:
        try:
            r = analyze(os.path.join(d, f), cfg, mapsdir)
            plays.append(dict(
                time=f.split("(")[-1].replace(").osr", ""),
                time_iso=r.get("time_iso"), len_sec=r.get("len_sec"), md5=r.get("md5"),
                map=r["map"], acc=r["acc"], miss=r["miss"], n100=r["n100"], n50=r["n50"],
                combo=r["combo"], objects=r["objects"], coverage=r["coverage"], mods=r.get("mods"),
                aim_median_px=r["aim"]["median_px"], aim_median_mm=r["aim"]["median_mm"],
                aim_p90_px=r["aim"].get("p90_px"), aim_p90_mm=r["aim"].get("p90_mm"),
                aim_max_px=r["aim"].get("max_px"), aim_max_mm=r["aim"].get("max_mm"),
                aim_mean_dx_mm=r["aim"].get("mean_dx_mm"), aim_mean_dy_mm=r["aim"].get("mean_dy_mm"),
                aim_iso_p90_mm=r["aim_isolated"].get("p90_mm"), aim_iso_max_mm=r["aim_isolated"].get("max_mm"),
                UR=r["timing"]["UR"], mean_offset_ms=r["timing"]["mean_offset_ms"],
                early_pct=r["timing"]["early_pct"], isolated_n=r["timing"]["isolated_n"],
            ))
        except Exception as e:
            errors.append({"file": f, "error": repr(e)})
    # B6: 按头部时间戳排序（缺失时间戳的把排最后、保持文件名序），再按谱面 md5 编同图第几把（仅本批次内）
    plays.sort(key=lambda p: (p.get("time_iso") is None, p.get("time_iso") or ""))
    attempt_seen = {}
    timed_i = 0  # B7 返工：warmup 只对有时间戳的把计数（按 timed 下标）；缺 ts 的把不参与前 N、也不标 warmup 键
    for p in plays:
        if p.get("time_iso") is None:
            p["attempt"] = None  # 时间戳缺失，无法排进时间序，不猜
        else:
            attempt_seen[p["md5"]] = attempt_seen.get(p["md5"], 0) + 1
            p["attempt"] = attempt_seen[p["md5"]]
            if a.warmup is not None:
                p["warmup"] = timed_i < a.warmup
            timed_i += 1
    agg = dict(
        plays=len(plays), errors=len(errors),
        objects=sum(p["objects"] for p in plays),
        miss=sum(p["miss"] for p in plays),
        n100=sum(p["n100"] for p in plays),
        miss_rate=round(sum(p["miss"] for p in plays) / max(1, sum(p["objects"] for p in plays)) * 100, 2),
        n100_rate=round(sum(p["n100"] for p in plays) / max(1, sum(p["objects"] for p in plays)) * 100, 2),
    )
    # B6: 会话时间跨度 / 热身 / 图去重统计（口径全部是「本批次」，不跨批）
    timed = [p for p in plays if p.get("time_iso")]
    if timed:
        t0 = datetime.datetime.fromisoformat(timed[0]["time_iso"])
        t1 = datetime.datetime.fromisoformat(timed[-1]["time_iso"])
        span_min = (t1 - t0).total_seconds() / 60.0
        agg["session_start"] = timed[0]["time_iso"]
        agg["session_end"] = timed[-1]["time_iso"]
        agg["session_span_min"] = round(span_min, 1)  # 首把开始 → 末把开始
        agg["session_wall_min"] = round(span_min + (timed[-1].get("len_sec") or 0) / 60.0, 1)  # 再加末把时长
    else:
        agg["session_start"] = None
        agg["session_end"] = None
        agg["session_span_min"] = None
        agg["session_wall_min"] = None
    agg["warmup_plays"] = a.warmup  # 未传 --warmup 时为 None
    agg["maps_unique"] = len({p["md5"] for p in plays if p.get("md5")})
    attempts = [p["attempt"] for p in plays if p.get("attempt") is not None]
    agg["max_attempt"] = max(attempts) if attempts else None
    # overall UR across all isolated-note offsets is not computed here; keep per-play.
    # 瞄准尾部指标：中位数会把 snap 问题藏起来，p90 / max 才看得出来。
    p90s = [p["aim_p90_px"] for p in plays if p.get("aim_p90_px") is not None]
    maxs = [p["aim_max_px"] for p in plays if p.get("aim_max_px") is not None]
    if p90s:
        agg["aim_p90_median_px"] = round(st.median(p90s), 1)
    if maxs:
        agg["aim_max_px"] = round(max(maxs), 1)
    print(json.dumps({"aggregate": agg, "plays": plays, "errors": errors}, ensure_ascii=False))


if __name__ == "__main__":
    main()
