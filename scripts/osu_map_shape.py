#!/usr/bin/env python
"""osu_map_shape.py - 谱面「形状」筛图工具（串 / 跳 / flow 判别 + 主 BPM 校验）

为什么需要它:
  star rating 和 BPM 无法区分「串图」和「跳图」。2026-11-29 的 snap 诊断就因此选错:
  5009901 (4.62星/188BPM) 和 5445060 (4.68星/200BPM) 星数相近, 但前者 46.7% 的相邻物件
  间距 <60px (纯串), 后者 70.7% >150px (纯跳)。只按 star+BPM 筛, 必然 50% 概率选错。

  BPM 也常被误导: 直接用 osu! 第一个 timing point 会拿到前奏的慢 BPM。
  例: 1403163 / 1204485 / 1734548 三张 Heikousen 的第一 BPM 是 148, 但主 BPM 是 191。

用法:
  (脚本位于本包 scripts/ 下; 用 --csv 指向插件数据目录 (dataDir) 里的
   osu_maps_joined.csv, --csv 按当前工作目录解析相对路径。
   注意: HERE 按脚本所在目录(scripts/)解析, osu_api_config.json 不在该目录时
   自动跳过 API 校验, 不影响串/跳判别与 domB 计算。)

  # 1) 直接看几张图
  python scripts/osu_map_shape.py --bids 2995328,2891180,1385399

  # 2) 从本地图库 CSV 里筛「跳图」(BPM 主力区, 跳距够大)
  python scripts/osu_map_shape.py --csv <dataDir>/osu_maps_joined.csv --bpm 140:165 --stars 3.9:5.1 \
      --ar-min 9 --len 60:150 --min-over200 15

  # 3) 筛「串图」(练串用)
  python scripts/osu_map_shape.py --csv <dataDir>/osu_maps_joined.csv --bpm 160:200 --min-under60 40

输出列:
  BID domB apiB star  AR  sec  nps  med  p90  >150 >200 <60  tag  map
  domB = 时长加权主 BPM (可信) ; apiB = osu! API 报的 bpm (可能等于第一 timing point)
  tag  = STREAM(串) / JUMP(跳) / FLOW(混合)

口径:
  间距 = 相邻物件锚点 (圆或滑条头) 的欧氏距离, 单位为 osu! 像素 (512x384 坐标系)。
  %>200px 高 => 跳图 ; %<60px 高 => 串图 ; 两者都低 => flow/混合。
"""
import argparse
import csv
import json
import math
import os
import statistics
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _pick_data_dir():
    """数据目录与插件 index.js 的 dataDir 一致。

    优先 OSU_STEW_DATA_DIR；否则若脚本祖先里能同时找到 osu_api_config.json /
    osu_maps_joined.csv（旧工作区布局），沿用该目录；否则 ~/.osu-map-stew。
    """
    env = os.environ.get("OSU_STEW_DATA_DIR")
    if env:
        return os.path.expanduser(env)
    d = HERE
    for _ in range(4):
        if (os.path.exists(os.path.join(d, "osu_api_config.json"))
                or os.path.exists(os.path.join(d, "osu_maps_joined.csv"))):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return os.path.join(os.path.expanduser("~"), ".osu-map-stew")


DATA_DIR = _pick_data_dir()
CACHE = os.path.join(DATA_DIR, "maps")
CFG_PATH = os.path.join(DATA_DIR, "osu_api_config.json")
UA = {"User-Agent": "osu-coach/1.0"}

_tok = [None]


def token(cfg):
    if _tok[0]:
        return _tok[0]
    req = urllib.request.Request(
        "https://osu.ppy.sh/oauth/token",
        data=urllib.parse.urlencode({
            "client_id": cfg["client_id"], "client_secret": cfg["client_secret"],
            "grant_type": "client_credentials", "scope": "public"}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Accept": "application/json", **UA})
    _tok[0] = json.load(urllib.request.urlopen(req, timeout=40))["access_token"]
    return _tok[0]


def api(cfg, path):
    req = urllib.request.Request("https://osu.ppy.sh/api/v2/" + path,
                                 headers={"Authorization": "Bearer " + token(cfg),
                                          "Accept": "application/json", **UA})
    return json.loads(urllib.request.urlopen(req, timeout=40).read().decode())


def fetch_osu(bid):
    """取 .osu 原文, 缓存在 maps/bid_<id>.osu."""
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, "bid_%d.osu" % bid)
    if os.path.exists(p) and os.path.getsize(p) > 200:
        return open(p, "rb").read().decode("utf-8", "replace")
    raw = urllib.request.urlopen(urllib.request.Request(
        "https://osu.ppy.sh/osu/%d" % bid, headers=UA), timeout=45).read()
    with open(p, "wb") as f:
        f.write(raw)
    return raw.decode("utf-8", "replace")


def parse_map(txt):
    """返回 (objects[(t,x,y)], timing[(t,beat_length)])。"""
    sec = None
    objs, tps = [], []
    last_t = 0.0
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            sec = s
            continue
        if sec == "[HitObjects]" and s and not s.startswith("//"):
            p = s.split(",")
            if len(p) < 5:
                continue
            try:
                objs.append((float(p[2]), float(p[0]), float(p[1])))
            except ValueError:
                continue
        elif sec == "[TimingPoints]" and s and not s.startswith("//"):
            v = s.split(",")
            if len(v) < 7:
                continue
            try:
                t, bl = float(v[0]), float(v[1])
            except ValueError:
                continue
            last_t = max(last_t, t)
            if v[6].strip() == "1" and bl > 0:
                tps.append((t, bl))
    return sorted(objs), tps, last_t


def dominant_bpm(tps, last_t):
    """时长加权主 BPM —— 比「第一个 timing point」可靠。"""
    if not tps:
        return None
    dur = {}
    for i, (t, bl) in enumerate(tps):
        end = tps[i + 1][0] if i + 1 < len(tps) else max(last_t, t)
        dur[bl] = dur.get(bl, 0.0) + max(0.0, end - t)
    return 60000.0 / max(dur, key=dur.get)


def shape(txt):
    objs, tps, last_t = parse_map(txt)
    if len(objs) < 2:
        return None
    d = [math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip(objs, objs[1:])]
    ds = sorted(d)
    n = len(ds)
    span = (objs[-1][0] - objs[0][0]) / 1000.0
    q = lambda x: ds[min(n - 1, int(x * n))]
    over150 = 100.0 * sum(1 for v in ds if v > 150) / n
    over200 = 100.0 * sum(1 for v in ds if v > 200) / n
    under60 = 100.0 * sum(1 for v in ds if v < 60) / n
    if over200 >= 25:
        tag = "JUMP"
    elif under60 >= 40:
        tag = "STREAM"
    else:
        tag = "FLOW"
    return dict(nobj=len(objs), span=span, nps=(len(objs) / span) if span else 0,
                dmed=statistics.median(ds), dp90=q(0.90), dmax=ds[-1],
                over150=over150, over200=over200, under60=under60,
                dombpm=dominant_bpm(tps, last_t), tag=tag)


def fmt_row(bid, sh, meta):
    return "%-9d %-6.1f %-6s %-5.2f %-4s %-4d %-5.2f %-5.0f %-5.0f %-6.1f %-6.1f %-6.1f %-7s %s - %s [%s]" % (
        bid,
        sh["dombpm"] or -1,
        ("%.0f" % meta["api_bpm"]) if meta.get("api_bpm") else "-",
        meta.get("stars") or -1,
        ("%.1f" % meta["ar"]) if meta.get("ar") is not None else "-",
        int(meta.get("sec") or sh["span"]),
        sh["nps"], sh["dmed"], sh["dp90"],
        sh["over150"], sh["over200"], sh["under60"], sh["tag"],
        (meta.get("artist") or "?")[:24], (meta.get("title") or "?")[:30],
        (meta.get("version") or "?")[:22])


HEADER = ("%-9s %-6s %-6s %-5s %-4s %-4s %-5s %-5s %-5s %-6s %-6s %-6s %-7s %s"
          % ("BID", "domB", "apiB", "star", "AR", "sec", "nps", "med", "p90",
             ">150", ">200", "<60", "tag", "map"))


def range_arg(s):
    lo, _, hi = s.partition(":")
    return float(lo or "-1e9"), float(hi or "1e9")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bids", help="逗号分隔的 BID 列表")
    ap.add_argument("--csv", help="本地图库 CSV (如 osu_maps_joined.csv)")
    ap.add_argument("--bpm", help="主 BPM 区间, 例 140:165")
    ap.add_argument("--stars", help="星数区间, 例 3.9:5.1")
    ap.add_argument("--ar-min", type=float, help="AR 下限")
    ap.add_argument("--len", help="时长(秒)区间, 例 60:150")
    ap.add_argument("--status", default="ranked", help="只保留该状态, 默认 ranked")
    ap.add_argument("--min-over200", type=float, dest="min_over200", help="%%>200px 下限")
    ap.add_argument("--min-under60", type=float, dest="min_under60", help="%%<60px 下限")
    ap.add_argument("--top", type=int, default=15, help="只显示前 N 条 (按 >200px 降序)")
    ap.add_argument("--no-api", action="store_true", help="跳过 osu! API (不校验 ranked/主 BPM 对照)")
    a = ap.parse_args()

    cfg = None
    if not a.no_api and os.path.exists(CFG_PATH):
        cfg = json.load(open(CFG_PATH, encoding="utf-8"))

    bids = []
    meta = {}
    if a.bids:
        bids = [int(x) for x in a.bids.replace(" ", "").split(",") if x]
    elif a.csv:
        rows = list(csv.DictReader(open(a.csv, encoding="utf-8-sig")))
        bpm_r = range_arg(a.bpm) if a.bpm else None
        star_r = range_arg(a.stars) if a.stars else None
        len_r = range_arg(a.len) if a.len else None
        for r in rows:
            try:
                bid = int(r["BID"])
                bpm = float(r["BPM"]); st = float(r["Stars"])
                ar = float(r["AR"]); ln = float(r["LengthSec"])
            except (KeyError, ValueError):
                continue
            if a.status and (r.get("Status") or "").lower() != a.status:
                continue
            if bpm_r and not (bpm_r[0] <= bpm <= bpm_r[1]):
                continue
            if star_r and not (star_r[0] <= st <= star_r[1]):
                continue
            if a.ar_min is not None and ar < a.ar_min:
                continue
            if len_r and not (len_r[0] <= ln <= len_r[1]):
                continue
            bids.append(bid)
            meta[bid] = dict(stars=st, ar=ar, sec=int(ln),
                             artist=r.get("Artist"), title=r.get("Title"),
                             version=r.get("Version"), csv_bpm=bpm)
        print("# CSV 预筛: %d 张候选" % len(bids), file=sys.stderr)
    else:
        ap.error("需要 --bids 或 --csv")

    out = []
    rejected = []
    for bid in bids:
        try:
            sh = shape(fetch_osu(bid))
        except Exception as e:
            print("skip %d: %s" % (bid, e), file=sys.stderr)
            continue
        if sh is None:
            continue
        m = meta.setdefault(bid, {})
        if cfg:
            try:
                b = api(cfg, "beatmaps/%d" % bid)
                m.update(stars=b["difficulty_rating"], ar=b["ar"], sec=b["total_length"],
                         artist=b["beatmapset"]["artist"], title=b["beatmapset"]["title"],
                         version=b["version"], api_bpm=b.get("bpm"),
                         status=b.get("status"), ranked=b.get("ranked"))
            except Exception as e:
                print("api %d: %s" % (bid, e), file=sys.stderr)
        # 主 BPM 硬门槛: 用 dombpm, 不用 CSV/API
        if bpm_r := (range_arg(a.bpm) if a.bpm else None):
            if not (bpm_r[0] <= (sh["dombpm"] or 0) <= bpm_r[1]):
                rejected.append((bid, "domB=%.0f 超出 %s" % (sh["dombpm"] or 0, a.bpm), sh, m))
                continue
        if a.min_over200 is not None and sh["over200"] < a.min_over200:
            continue
        if a.min_under60 is not None and sh["under60"] < a.min_under60:
            continue
        if m.get("status") and "rank" in str(m["status"]) and m.get("ranked") != 1:
            rejected.append((bid, "ranked!=1 (%s)" % m.get("status"), sh, m))
            continue
        out.append((bid, sh, m))

    out.sort(key=lambda x: -x[1]["over200"])
    print(HEADER)
    for bid, sh, m in out[:a.top]:
        print(fmt_row(bid, sh, m))
    if rejected:
        print("\n# 被拒 %d 张:" % len(rejected), file=sys.stderr)
        for bid, why, sh, m in rejected:
            if m.get("csv_bpm") and sh["dombpm"] and abs(m["csv_bpm"] - sh["dombpm"]) > 1:
                why += " ; CSV BPM=%.0f 是错的" % m["csv_bpm"]
            print("  %-9d %s" % (bid, why), file=sys.stderr)


if __name__ == "__main__":
    main()
