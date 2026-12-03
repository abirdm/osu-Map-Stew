#!/usr/bin/env python
"""calc_shape.py — 全表预计算「串/跳形态」列, 生成 osu_shape.csv 供 osu_plan 按 shape 筛图。

用法 (在插件目录运行):
  python scripts/calc_shape.py --csv <dataDir>/osu_maps_joined.csv --out <dataDir>/osu_shape.csv [--limit N] [--sleep 0.15]

输出列: BID,stream_pct_60,jump_pct_150,jump_pct_200,med_px,domB,shape
  stream_pct_60 = %<60px (under60) ; jump_pct_150 = %>150px ; jump_pct_200 = %>200px
  med_px = 相邻物件间距中位数 ; domB = 时长加权主 BPM (保留 1 位小数) ; shape = JUMP/STREAM/FLOW
  阈值沿用 osu_map_shape.shape(): %>200px>=25 -> JUMP ; %<60px>=40 -> STREAM ; 否则 FLOW。
  注意: 间距锚点含滑条头, 判 JUMP 后仍须核对 slider_control (滑条主导图会误判)。

断点续跑: --out 已存在时, 里面已有的 BID 直接跳过; 新结果逐行追加并 flush, 中断可重跑。
.osu 原文缓存复用 osu_map_shape.fetch_osu (maps/bid_<id>.osu, 免密钥)。
进度每 50 张打一行到 stderr; 失败 (网络/解析) 重试 2 次后记 stderr 并继续。
"""
import argparse
import csv
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from osu_map_shape import fetch_osu, shape, CACHE  # noqa: E402

FIELDS = ["BID", "stream_pct_60", "jump_pct_150", "jump_pct_200", "med_px", "domB", "shape"]


def load_done(path):
    """读已有结果里的 BID 集合 (断点续跑)。"""
    done = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                try:
                    done.add(int(r["BID"]))
                except (KeyError, TypeError, ValueError):
                    continue
    return done


def fmt(v):
    """数值保留 1 位小数; None -> 空串。"""
    return "" if v is None else "%.1f" % v


def main():
    ap = argparse.ArgumentParser(description="预计算串/跳形态列 -> osu_shape.csv")
    ap.add_argument("--csv", required=True, help="本地图库 CSV (含 BID 列), 如 osu_maps_joined.csv")
    ap.add_argument("--out", required=True, help="输出 CSV, 如 osu_shape.csv (已存在则续跑)")
    ap.add_argument("--limit", type=int, default=0, help="本次最多新算 N 张 (0=不限)")
    ap.add_argument("--sleep", type=float, default=0.15, help="网络请求间隔秒数, 默认 0.15")
    a = ap.parse_args()

    bids, seen = [], set()
    with open(a.csv, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            try:
                bid = int(r["BID"])
            except (KeyError, TypeError, ValueError):
                continue
            if bid not in seen:
                seen.add(bid)
                bids.append(bid)

    done = load_done(a.out)
    skipped = sum(1 for b in bids if b in done)
    todo = [b for b in bids if b not in done]
    if a.limit > 0:
        todo = todo[:a.limit]
    print("# total=%d skip=%d todo=%d%s" % (
        len(bids), skipped, len(todo),
        (" (limit=%d)" % a.limit) if a.limit > 0 else ""), file=sys.stderr)

    outdir = os.path.dirname(os.path.abspath(a.out))
    if outdir:
        os.makedirs(outdir, exist_ok=True)
    new_file = not os.path.exists(a.out) or os.path.getsize(a.out) == 0
    ok = fail = 0
    with open(a.out, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(FIELDS)
            f.flush()
        for i, bid in enumerate(todo, 1):
            # 与 fetch_osu 的缓存判据一致: 命中缓存就不发请求, 也不 sleep。
            p = os.path.join(CACHE, "bid_%d.osu" % bid)
            cached = os.path.exists(p) and os.path.getsize(p) > 200
            sh, err = None, None
            for attempt in range(3):  # 首次 + 重试 2 次
                try:
                    sh = shape(fetch_osu(bid))
                    if sh is None:
                        raise ValueError("shape() returned None (<2 objects)")
                    break
                except Exception as e:
                    sh, err = None, e
                    if attempt < 2:
                        time.sleep(max(a.sleep, 0.5) * (attempt + 1))
            if sh is None:
                fail += 1
                print("fail %d: %s" % (bid, err), file=sys.stderr)
            else:
                w.writerow([bid, fmt(sh["under60"]), fmt(sh["over150"]),
                            fmt(sh["over200"]), fmt(sh["dmed"]),
                            fmt(sh["dombpm"]), sh["tag"]])
                f.flush()
                ok += 1
            if i % 50 == 0:
                print("# progress %d/%d (ok=%d fail=%d)" % (i, len(todo), ok, fail),
                      file=sys.stderr)
            if not cached and a.sleep > 0:
                time.sleep(a.sleep)
    print("# done: ok=%d skip=%d fail=%d -> %s" % (ok, skipped, fail, a.out),
          file=sys.stderr)


if __name__ == "__main__":
    main()