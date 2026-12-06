"""Serve the replay studio over http://127.0.0.1 so localStorage / fetch work.

Usage:
    python serve_studio.py [date YYYY-MM-DD|all] [--no-build] [--port N]

Builds <dataDir>/studio/studio-<date>.html with replay_studio.py, then serves
that directory on a free loopback port and opens the browser. Ctrl+C / closing
the window stops the server.

Data layout: --data-dir > OSU_STEW_DATA_DIR > ~/.osu-map-stew. Falls back to
the legacy workspace layout only when no dataDir was given explicitly and the
default dir has no osu_api_config.json; an explicit dataDir is always honored.
"""
import argparse
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
# Legacy private-workspace layout: <workspace>/osu-map-stew/scripts/<this file>.
LEGACY_ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))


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
OUT = os.path.join(DATA_DIR, "studio")
MEDIA_PATH = os.path.join(OUT, "studio-media.json")
BUILDER = os.path.join(HERE, "replay_studio.py")
# realm-dump is a local helper of the private workspace; when missing it is skipped.
REALM_EXE = os.path.join(LEGACY_ROOT, "realm-dump", "target", "release", "realm-dump.exe")
LAZER_JSON = os.path.join(OUT, "lazer-audio.json")
CFG_PATH = os.path.join(DATA_DIR, "osu_api_config.json")


def _exports_dir(cfg, legacy):
    d = (cfg.get("export_dir") or "").strip()
    if d:
        return os.path.abspath(os.path.expanduser(d))
    if legacy:
        return os.path.join(LEGACY_ROOT, "replays", "exports")
    return os.path.join(DATA_DIR, "replays", "exports")


EXPORTS = _exports_dir({}, _LEGACY)


def refresh_lazer_audio():
    """重建 lazer 音频索引（md5 -> files/<hash> blob）。失败不阻断构建。"""
    try:
        cfg = json.load(open(CFG_PATH, encoding="utf-8"))
        realm = cfg.get("realm_path") or ""
        files_dir = os.path.join(os.path.dirname(realm), "files") if realm else ""
        if not (realm and os.path.exists(realm) and files_dir and os.path.isdir(files_dir)
                and os.path.exists(REALM_EXE)):
            print("[studio] lazer audio index: skipped (missing realm / files / realm-dump.exe)", flush=True)
            return
        print("[studio] refreshing lazer audio index ...", flush=True)
        subprocess.run([REALM_EXE, realm, files_dir, LAZER_JSON], timeout=180)
    except Exception as e:
        print(f"[studio] lazer audio index failed: {e}", flush=True)


def build(date, songs=None):
    base = [sys.executable, BUILDER, "--data-dir", DATA_DIR, "--dir", EXPORTS]
    for s in (songs or []):
        base += ["--songs", s]
    if date.lower() == "all":
        name = "studio-all.html"
        cmd = base + ["--out", os.path.join(OUT, name), "--title", "all exports"]
    else:
        name = f"studio-{date}.html"
        cmd = base + ["--since", date, "--out", os.path.join(OUT, name), "--title", f"{date} session"]
    print("[studio] building", name, "...", flush=True)
    r = subprocess.run(cmd)
    if r.returncode != 0:
        raise SystemExit("build failed")
    return name


def already_serving(port, name):
    """端口被占时判断是不是我们自己的 studio 服务。"""
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/{name}", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def pick_port(preferred, name, open_browser=True):
    """固定端口（换端口会换 localStorage origin）。占用时区分「自己已在跑」和「别人占用」。"""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", preferred))
    except OSError:
        s.close()
        if already_serving(preferred, name):
            url = f"http://127.0.0.1:{preferred}/{name}?v={int(time.time())}"
            print(f"[studio] 服务已在运行，直接打开：{url}", flush=True)
            if open_browser:
                webbrowser.open(url)
            raise SystemExit(0)
        raise SystemExit(
            f"[studio] 端口 {preferred} 被别的程序占用。\n"
            f"         请关掉它，或用 --port 换端口（换端口会让音量/速度记忆重新开始）。"
        )
    s.close()
    return preferred


_media = {"mtime": 0, "data": {}}


def load_media():
    try:
        m = os.path.getmtime(MEDIA_PATH)
        if m != _media["mtime"]:
            _media["data"] = json.load(open(MEDIA_PATH, encoding="utf-8"))
            _media["mtime"] = m
    except Exception:
        pass
    return _media["data"]


def sniff_audio_ct(data: bytes) -> str:
    if data[:4] == b"RIFF":
        return "audio/wav"
    if data[:4] == b"OggS":
        return "audio/ogg"
    if data[:3] == b"ID3":
        return "audio/mpeg"
    if len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        return "audio/mpeg"
    if data[4:8] == b"ftyp":
        return "audio/mp4"
    if data[:4] == b"fLaC":
        return "audio/flac"
    return "application/octet-stream"


AUDIO_CT = {".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav",
            ".m4a": "audio/mp4", ".flac": "audio/flac"}


class Handler(http.server.SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"   # keep-alive：媒体流反复重连会打断缓冲

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=OUT, **kw)

    def log_message(self, fmt, *args):
        pass

    def do_HEAD(self):
        if self.path.startswith("/audio"):
            return self._audio(head=True)
        return super().do_HEAD()

    def do_GET(self):
        if self.path.startswith("/audio"):
            return self._audio(head=False)
        return super().do_GET()

    def _audio(self, head=False):
        if True:
            from urllib.parse import urlparse, parse_qs
            key = (parse_qs(urlparse(self.path).query).get("id") or [""])[0]
            path = load_media().get(key)
            if not path or not os.path.exists(path):
                self.send_error(404, "audio not found")
                return
            try:
                data = open(path, "rb").read()
            except OSError:
                self.send_error(500, "read failed")
                return
            ct = sniff_audio_ct(data)
            total = len(data)
            rng = self.headers.get("Range", "")
            start, end = 0, total - 1
            partial = False
            if rng.startswith("bytes="):
                try:
                    a, _, b = rng[6:].partition("-")
                    if not a and b:
                        start = max(0, total - int(b))
                        end = total - 1
                    else:
                        start = int(a) if a else 0
                        end = int(b) if b else total - 1
                    end = min(end, total - 1)
                    if 0 <= start <= end:
                        partial = True
                except ValueError:
                    start, end, partial = 0, total - 1, False
            body = data[start:end + 1] if partial else data
            if head:
                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(total))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                return
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()


def main():
    global DATA_DIR, _LEGACY, OUT, MEDIA_PATH, LAZER_JSON, CFG_PATH, EXPORTS
    ap = argparse.ArgumentParser()
    ap.add_argument("date", nargs="?", default="all")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--data-dir", default="",
                    help="data directory (default: OSU_STEW_DATA_DIR or ~/.osu-map-stew)")
    ap.add_argument("--songs", action="append", default=None,
                    help="Songs directory, repeatable (forwarded to replay_studio.py)")
    a = ap.parse_args()

    DATA_DIR, _LEGACY = resolve_data_dir(a.data_dir or None)
    OUT = os.path.join(DATA_DIR, "studio")
    MEDIA_PATH = os.path.join(OUT, "studio-media.json")
    LAZER_JSON = os.path.join(OUT, "lazer-audio.json")
    CFG_PATH = os.path.join(DATA_DIR, "osu_api_config.json")
    cfg = {}
    if os.path.exists(CFG_PATH):
        try:
            cfg = json.load(open(CFG_PATH, encoding="utf-8"))
        except (OSError, ValueError) as e:
            ap.error("[studio] cannot read config %s: %s" % (CFG_PATH, e))
    EXPORTS = _exports_dir(cfg, _LEGACY)

    try:
        os.makedirs(OUT, exist_ok=True)
    except OSError as e:
        ap.error("[studio] cannot create output dir %s: %s" % (OUT, e))
    if not a.no_build:
        refresh_lazer_audio()
    name = f"studio-all.html" if a.date.lower() == "all" else f"studio-{a.date}.html"
    if not a.no_build:
        name = build(a.date, a.songs)

    port = pick_port(a.port, name, not a.no_open)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/{name}?v={int(time.time())}"
    print(f"[studio] serving {OUT}", flush=True)
    print(f"[studio] open  {url}", flush=True)
    threading.Timer(0.4, lambda: webbrowser.open(url)).start() if not a.no_open else None
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        print("[studio] stopped", flush=True)


if __name__ == "__main__":
    main()