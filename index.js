/**
 * osu! 煲图 — model-facing osu!api v2 tools + replay diagnostics.
 *
 * Tools:
 *   - osu_user        profile statistics
 *   - osu_best        top scores with beatmap star ratings
 *   - osu_recent      recent scores (passes and, optionally, fails)
 *   - osu_snapshot    compact coaching summary (profile + top + recent)
 *   - osu_configure   save clientId/clientSecret/userId/mode
 *   - osu_status      report whether credentials are ready (no secrets)
 *   - osu_collections read osu!lazer collections (now with searchable beatmap IDs)
 *   - osu_plan        generate a training-table candidate list (CSV + collections)
 *   - osu_replay      parse .osr replays into aim/timing/UR + review_points/hotspots/history
 *   - osu_export      one-click realm replay export (realm-scores.exe) + optional batch analysis
 *
 * Credentials resolve from plugin config first, then fall back to
 * `osu_api_config.json` in the plugin data directory (dataDir) so a bundle
 * re-install never bricks the tools.
 */
import { readFileSync, writeFileSync, appendFileSync, statSync, mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import os from 'node:os'
import path from 'node:path'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import z from '@deepseek-ai/schemastery'

const execFileP = promisify(execFile)

export const name = 'osu-map-stew'

/** Services this plugin requires. */
export const inject = ['tools', 'skills']

const skillDir = fileURLToPath(new URL('.', import.meta.url))
const skillContent = readFileSync(new URL('./SKILL.md', import.meta.url), 'utf8')
const REPLAY_SCRIPT = new URL('./scripts/osu_replay.py', import.meta.url)

/** Default data directory: ~/.osu-map-stew (override with the dataDir config). */
const DEFAULT_DATA_DIR = path.join(os.homedir(), '.osu-map-stew')

/** Resolve the active data directory from plugin config or OSU_STEW_DATA_DIR (supports a leading ~). */
function resolveDataDir(config) {
  const raw = (config && config.dataDir) || process.env.OSU_STEW_DATA_DIR || DEFAULT_DATA_DIR
  if (raw === '~') return os.homedir()
  if (raw.startsWith('~/') || raw.startsWith('~\\')) return path.join(os.homedir(), raw.slice(2))
  return raw
}

/** All mutable files live under dataDir so the package never writes next to itself. */
function dataPaths(config) {
  const dir = resolveDataDir(config)
  return {
    dir,
    configFile: path.join(dir, 'osu_api_config.json'),
    mapsCsv: path.join(dir, 'osu_maps_joined.csv'),
    shapeCsv: path.join(dir, 'osu_shape.csv'),
    bidOverride: path.join(dir, 'bid_override.csv'),
    historyFile: path.join(dir, 'metrics_history.jsonl'),
    exportStateFile: path.join(dir, 'osu_export_state.json'),
    collectionsFile: path.join(dir, 'collections.txt'),
    mapsDir: path.join(dir, 'maps'),
    tmpDir: path.join(dir, '.tmp'),
  }
}

/** Windows: %APPDATA%/osu/exports (osu!lazer); other platforms: <dataDir>/replays. */
function defaultReplayDir(dataDir) {
  if (process.platform === 'win32' && process.env.APPDATA) {
    return path.join(process.env.APPDATA, 'osu', 'exports')
  }
  return path.join(dataDir, 'replays')
}

/** Windows: %APPDATA%/osu/client.realm; other platforms: the XDG data dir. */
function defaultRealmPath() {
  if (process.platform === 'win32' && process.env.APPDATA) {
    return path.join(process.env.APPDATA, 'osu', 'client.realm')
  }
  return path.join(os.homedir(), '.local', 'share', 'osu', 'client.realm')
}

/** pythonPath: OSU_STEW_PYTHON, then the DSH-bundled python, then python3/python. */
const DEFAULT_PYTHON = (() => {
  if (process.env.OSU_STEW_PYTHON) return process.env.OSU_STEW_PYTHON
  if (process.env.DSH_HOME) {
    const bundled = path.join(process.env.DSH_HOME, 'dsh-runtimes', 'dsh-next-primary-runtime', 'dependencies', 'python', 'python.exe')
    try { statSync(bundled); return bundled } catch { /* fall through */ }
  }
  return process.platform === 'win32' ? 'python' : 'python3'
})()

function parseCollections(config, { optional = false } = {}) {
  const file = dataPaths(config).collectionsFile
  let text
  try {
    text = readFileSync(file, 'utf8').replace(/^\uFEFF/, '')
  } catch {
    if (optional) return {}
    throw new Error('osu-coach: 找不到收藏夹文件：' + file + '。请把 collections.txt 放到插件数据目录（dataDir），或用 osu!lazer 收藏夹导出工具生成；详见 README。')
  }
  const collections = {}
  let cur = ''
  for (const raw of text.split('\n')) {
    const line = raw.replace(/\r$/, '')
    const m = line.match(/^=== 收藏夹: (.+) ===$/)
    if (m) {
      cur = m[1]
      collections[cur] = []
    } else if (cur && line.trim()) {
      collections[cur].push(line.trim())
    }
  }
  return collections
}

function readJsonFile(file) {
  try { return JSON.parse(readFileSync(file, 'utf8')) } catch { return null }
}

function writeJsonFile(file, obj) {
  try {
    mkdirSync(path.dirname(file), { recursive: true })
    writeFileSync(file, JSON.stringify(obj, null, 2) + '\n')
    return true
  } catch { return false }
}

/** Merge plugin config with the dataDir `osu_api_config.json` fallback. */
function eff(config) {
  const p = dataPaths(config)
  const f = readJsonFile(p.configFile) || {}
  return {
    dataDir: p.dir,
    clientId: config.clientId || f.client_id || '',
    clientSecret: config.clientSecret || f.client_secret || '',
    userId: config.userId || f.user_id || 0,
    mode: config.mode || f.mode || 'osu',
    peripheralVersion: config.peripheralVersion || f.peripheral_version || '',
    realmPath: config.realmPath || f.realm_path || defaultRealmPath(),
    exportDir: config.exportDir || f.export_dir || defaultReplayDir(p.dir),
    replayDir: config.replayDir || f.replay_dir || defaultReplayDir(p.dir),
    realmScoresExe: config.realmScoresExe || f.realm_scores_exe || process.env.OSU_STEW_REALM_EXE || path.join(p.dir, 'realm-scores.exe'),
    configFile: p.configFile,
  }
}

/** Plugin config schema (schemastery). */
export const Config = z.object({
  clientId: z.string().default('').description('osu! OAuth client id.'),
  clientSecret: z.string().default('').description('osu! OAuth client secret.'),
  userId: z.number().default(0).description('Default osu! user id to query.'),
  mode: z.union([z.const('osu'), z.const('taiko'), z.const('fruits'), z.const('mania')]).default('osu').description('Default game mode.'),
  dataDir: z.string().default('').description('插件数据目录；留空 = 环境变量 OSU_STEW_DATA_DIR 或 ~/.osu-map-stew。'),
  pythonPath: z.string().default(DEFAULT_PYTHON).description('Python 3 可执行文件路径；默认依次尝试 OSU_STEW_PYTHON、DSH 内置 python、python3/python。'),
  peripheralVersion: z.string().default('').description('外设配置串，写入 metrics_history（可空）。'),
  realmPath: z.string().default('').description('osu!lazer client.realm 路径（osu_export 用；留空按平台默认）。'),
  exportDir: z.string().default('').description('回放导出目录（osu_export 用；留空用平台默认 exports 目录）。'),
  realmScoresExe: z.string().default('').description('realm 导出 exe 路径（可选、需自备；留空用 OSU_STEW_REALM_EXE 或 dataDir/realm-scores.exe）。'),
  replayDir: z.string().default('').description('批量回放目录（osu_replay 缺省 dir；Windows 默认 %APPDATA%/osu/exports）。'),
})

const BASE = 'https://osu.ppy.sh'

const tokenCache = new Map()

async function token(cfg) {
  const key = `${cfg.clientId}:${cfg.clientSecret}`
  const hit = tokenCache.get(key)
  if (hit && hit.token && Date.now() < hit.expiresAt) return hit.token
  if (hit && hit.pending) return hit.pending
  if (!cfg.clientId || !cfg.clientSecret) {
    throw new Error('osu-coach: clientId/clientSecret are not configured; run osu_configure or set osu_api_config.json (osu! OAuth client credentials).')
  }
  const pending = (async () => {
    const ctrl = new AbortController()
    const timer = setTimeout(() => ctrl.abort(), 30000)
    try {
      const res = await fetch(`${BASE}/oauth/token`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({
          client_id: cfg.clientId,
          client_secret: cfg.clientSecret,
          grant_type: 'client_credentials',
          scope: 'public',
        }),
        signal: ctrl.signal,
      })
      if (!res.ok) {
        const text = await res.text().catch(() => '')
        throw new Error(`osu-coach: token request failed (HTTP ${res.status})${text ? `: ${text.slice(0, 500)}` : ''}`)
      }
      const data = await res.json()
      if (!data.access_token) throw new Error('osu-coach: token response missing access_token')
      const expires = Number(data.expires_in)
      const safeExpires = Number.isFinite(expires) && expires > 0 ? expires : 3600
      const ttl = Math.max(60, safeExpires - 60)
      const entry = { token: data.access_token, expiresAt: Date.now() + ttl * 1000 }
      tokenCache.set(key, entry)
      return entry.token
    } finally {
      clearTimeout(timer)
    }
  })()
  const mine = { pending }
  tokenCache.set(key, mine)
  try {
    return await pending
  } catch (e) {
    if (tokenCache.get(key) === mine) tokenCache.delete(key)
    throw e
  }
}

async function api(cfg, path, signal) {
  const t = await token(cfg)
  const res = await fetch(`${BASE}/api/v2${path}`, { headers: { Authorization: `Bearer ${t}` }, signal })
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    throw new Error(`osu-coach: api ${path} failed (HTTP ${res.status})${text ? `: ${text.slice(0, 1000)}` : ''}`)
  }
  return res.json()
}

function renderJson(_args, value) {
  const s = typeof value === 'string' ? value : JSON.stringify(value, null, 2)
  return [{ type: 'text', text: s }]
}

const OBJECT_OUTPUT = {
  schema: { type: 'object', additionalProperties: true },
  render: renderJson,
}
const ARRAY_OUTPUT = {
  schema: { type: 'array' },
  render: renderJson,
}

const ID_PARAM = { type: 'integer', description: 'osu! user id; defaults to the configured user.' }
const MODE_PARAM = { type: 'string', enum: ['osu', 'taiko', 'fruits', 'mania'], description: 'Game mode; defaults to the configured mode ("osu").' }

function resolveUid(args, cfg) {
  const v = args.userId ?? cfg.userId
  if (!v) throw new Error('osu-coach: provide a userId argument or set it in the plugin config.')
  return v
}
function resolveMode(args, cfg) {
  return args.mode ?? cfg.mode
}

/** Improvement indicator (ii): expected playtime for pp ÷ actual playtime (community-fitted, 10k sample). */
function iiMetric(pp, playtimeSeconds) {
  if (!pp || !playtimeSeconds) return null
  const hours = playtimeSeconds / 3600
  if (hours <= 0) return null
  const expected = -12 + 0.0781 * pp + 6.01e-6 * pp * pp
  return {
    playtime_hours: Math.round(hours * 10) / 10,
    expected_playtime_hours: Math.round(expected * 10) / 10,
    ii: Math.round((expected / hours) * 100) / 100,
  }
}

/** Condense one osu! score to the coaching-relevant fields. */
function score(entry) {
  return {
    pp: entry.pp ?? null,
    accuracy: entry.accuracy ?? null,
    rank: entry.rank ?? null,
    mods: entry.mods ?? [],
    max_combo: entry.max_combo ?? null,
    beatmap: {
      title: entry.beatmapset?.title ?? null,
      artist: entry.beatmapset?.artist ?? null,
      version: entry.beatmap?.version ?? null,
      difficulty_rating: entry.beatmap?.difficulty_rating ?? null,
      bpm: entry.beatmap?.bpm ?? null,
      ar: entry.beatmap?.ar ?? null,
      cs: entry.beatmap?.cs ?? null,
      od: entry.beatmap?.accuracy ?? null,
    },
  }
}

/** Minimal RFC-4180 CSV parser (handles quoted fields / commas / CRLF). */
function parseCSV(text) {
  const rows = []
  let row = []
  let field = ''
  let inQ = false
  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (inQ) {
      if (c === '"') {
        if (text[i + 1] === '"') { field += '"'; i++ } else inQ = false
      } else field += c
    } else if (c === '"') {
      inQ = true
    } else if (c === ',') {
      row.push(field); field = ''
    } else if (c === '\n') {
      row.push(field); rows.push(row); row = []; field = ''
    } else if (c !== '\r') {
      field += c
    }
  }
  if (field.length || row.length) { row.push(field); rows.push(row) }
  return rows
}

let mapsIndex = null
let mapsIndexPath = null
let mapsIndexMtime = 0
function loadMapsIndex(config) {
  const file = dataPaths(config).mapsCsv
  let mtime = 0
  try { mtime = statSync(file).mtimeMs } catch { mtime = 0 }
  if (!mtime) {
    throw new Error('osu-coach: 找不到谱面索引：' + file + '。请在插件配置里设 dataDir，把 osu_maps_joined.csv 放进去（格式见 README）。')
  }
  if (mapsIndex && mapsIndexPath === file && mapsIndexMtime === mtime) return mapsIndex
  const text = readFileSync(file, 'utf8').replace(/^\uFEFF/, '')
  const rows = parseCSV(text)
  const header = rows[0]
  const idx = {}
  for (let i = 1; i < rows.length; i++) {
    const r = rows[i]
    if (r.length < header.length) continue
    const o = {}
    header.forEach((h, j) => { o[h] = r[j] })
    const key = `${o.Title} [${o.Version}]`.toLowerCase()
    if (!(key in idx)) idx[key] = o
  }
  mapsIndex = idx
  mapsIndexPath = file
  mapsIndexMtime = mtime
  return idx
}

/** BID 回退表：dataDir/bid_override.csv 的 name（与收藏夹 full 同格式）-> beatmap_id。
 *  按路径缓存；文件缺失/解析失败 => 空 Map，静默降级，不阻塞插件加载。 */
let bidOverridesCache = null
let bidOverridesPath = null
function loadBidOverrides(config) {
  const file = dataPaths(config).bidOverride
  if (bidOverridesCache && bidOverridesPath === file) return bidOverridesCache
  const map = new Map()
  try {
    const text = readFileSync(file, 'utf8').replace(/^\uFEFF/, '')
    const rows = parseCSV(text)
    const col = {}
    ;(rows[0] || []).forEach((h, j) => { col[h] = j })
    if (col.name == null || col.beatmap_id == null) return map
    for (let i = 1; i < rows.length; i++) {
      const r = rows[i]
      const name = r[col.name]
      const rawBid = (r[col.beatmap_id] ?? '').trim()
      if (!name || !/^\d+$/.test(rawBid)) continue
      const key = name.toLowerCase()
      if (!map.has(key)) map.set(key, Number(rawBid))
    }
  } catch { /* 静默降级：文件缺失/不可读/解析异常 => 空 Map */ }
  bidOverridesCache = map
  bidOverridesPath = file
  return map
}

let mapsAll = null
let mapsAllMtime = 0
let mapsAllPath = null
function loadMapsAll(config) {
  // 按 mtime 失效：改 osu_maps_joined.csv 之后不必重启插件就能生效。
  const file = dataPaths(config).mapsCsv
  let mtime = 0
  try { mtime = statSync(file).mtimeMs } catch { mtime = 0 }
  if (!mtime) {
    throw new Error('osu-coach: 找不到谱面索引：' + file + '。请在插件配置里设 dataDir，把 osu_maps_joined.csv 放进去（格式见 README）。')
  }
  if (mapsAll && mapsAllMtime === mtime && mapsAllPath === file) return mapsAll
  const text = readFileSync(file, 'utf8').replace(/^\uFEFF/, '')
  const rows = parseCSV(text)
  const header = rows[0]
  const out = []
  for (let i = 1; i < rows.length; i++) {
    const r = rows[i]
    if (r.length < header.length) continue
    const o = {}
    header.forEach((h, j) => { o[h] = r[j] })
    out.push(o)
  }
  mapsAll = out
  mapsAllMtime = mtime
  mapsAllPath = file
  return out
}

let shapeMapCache = null
let shapeMapMtime = -1
let shapeMapPath = null
/** BID -> {shape, stream_pct_60, jump_pct_200, med_px} from dataDir/osu_shape.csv
 *  (precomputed by scripts/calc_shape.py).
 *  按 mtime 失效：预计算续跑追加后不必重启插件就能筛到新图。 */
function loadShapeMap(config, { required = false } = {}) {
  const file = dataPaths(config).shapeCsv
  let mtime = 0
  try { mtime = statSync(file).mtimeMs } catch { mtime = 0 }
  if (!mtime) {
    // 只有真的按 shape 筛选时才强制要求；否则允许缺省（shape 列返回 null）。
    if (!required) return new Map()
    throw new Error('osu-coach: 找不到 shape 表：' + file + '。请在插件配置里设 dataDir，把 osu_shape.csv 放进去（格式见 README）。')
  }
  if (shapeMapCache && shapeMapMtime === mtime && shapeMapPath === file) return shapeMapCache
  const map = new Map()
  try {
    const text = readFileSync(file, 'utf8').replace(/^\uFEFF/, '')
    const rows = parseCSV(text)
    const col = {}
    ;(rows[0] || []).forEach((h, j) => { col[h] = j })
    const num = (v) => (v == null || v === '' ? null : Number(v))
    for (let i = 1; i < rows.length; i++) {
      const r = rows[i]
      const bid = num(r[col.BID])
      if (!bid) continue
      map.set(bid, {
        shape: r[col.shape] || null,
        stream_pct_60: num(r[col.stream_pct_60]),
        jump_pct_200: num(r[col.jump_pct_200]),
        med_px: num(r[col.med_px]),
      })
    }
  } catch { /* unreadable/corrupt => empty map */ }
  shapeMapCache = map
  shapeMapMtime = mtime
  shapeMapPath = file
  return map
}

function readHistory(config) {
  const file = dataPaths(config).historyFile
  try {
    const out = []
    for (const raw of readFileSync(file, 'utf8').split('\n')) {
      const line = raw.replace(/\r$/, '').trim()
      if (!line) continue
      try { out.push(JSON.parse(line)) } catch { /* skip malformed line */ }
    }
    return out
  } catch { return [] }
}

function appendHistory(rec, config) {
  try {
    const file = dataPaths(config).historyFile
    mkdirSync(path.dirname(file), { recursive: true })
    appendFileSync(file, JSON.stringify(rec) + '\n')
  } catch { /* non-fatal */ }
}

/** Tool outputs must be lossless JSON: round-trip drops -0 (JSON.stringify(-0)==="0")
 *  and NaN/Infinity (→ null), which the DSH tool layer rejects with "not lossless JSON". */
function jsonSafe(v) {
  return typeof v === 'number' || (v && typeof v === 'object') ? JSON.parse(JSON.stringify(v)) : v
}

/** Local-timezone YYYY-MM-DD (e.g. 2026-11-26) — avoids UTC date drift for UTC+8 users. */
function localDate() {
  const d = new Date()
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/** Date → 本地时区 YYYY-MM-DD（与 localDate 同一时区逻辑，用于把 API 的 UTC created_at 落到本地日期）。 */
function localDateOf(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/** 共享回放分析：调 python → 解析 JSON → 追加 history（record:false 时跳过）。
 *  osu_replay 与 osu_export 复用；history:true 早退与默认 dir 逻辑留在 osu_replay.execute。 */
async function runReplay(args, config, exec) {
  const p = dataPaths(config)
  const py = config.pythonPath || DEFAULT_PYTHON
  const argv = [
    fileURLToPath(REPLAY_SCRIPT),
    '--config', p.configFile,
    '--mapsdir', p.mapsDir,
  ]
  if (args.file) argv.push('--file', args.file)
  if (args.dir) argv.push('--dir', args.dir)
  if (args.since) argv.push('--since', args.since)
  if (args.review != null) argv.push('--review', String(Math.min(20, Math.max(0, Math.trunc(Number(args.review)) || 0))))
  if (args.hotspots != null) argv.push('--hotspots', String(Math.min(20, Math.max(0, Math.trunc(Number(args.hotspots)) || 0))))
  if (args.warmup != null) argv.push('--warmup', String(Math.max(0, Math.trunc(Number(args.warmup)) || 0)))
  let stdout = ''
  try {
    const res = await execFileP(py, argv, {
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
      maxBuffer: 64 * 1024 * 1024,
      timeout: args.dir ? 270000 : 160000,
      windowsHide: true,
      signal: exec?.signal,
    })
    stdout = res.stdout
    const result = JSON.parse(stdout.replace(/^\uFEFF/, ''))
    if (result && typeof result.error === 'string' && result.error) {
      throw new Error('osu-coach: ' + result.error)
    }
    if (result?.aggregate?.plays > 0 && args.record !== false) {
      const plays = result.plays || []
      const med = (a) => {
        if (!a.length) return null
        const s = a.slice().sort((x, y) => x - y)
        const m = Math.floor(s.length / 2)
        return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2
      }
      const urs = plays.map((p) => p.UR).filter((v) => typeof v === 'number')
      const aims = plays.map((p) => p.aim_median_mm).filter((v) => typeof v === 'number')
      const modCount = {}
      for (const p of plays) {
        const m = p.mods == null || p.mods === 0 ? 'NM' : 'mods:' + p.mods
        modCount[m] = (modCount[m] || 0) + 1
      }
      const urMed = med(urs)
      const aimMed = med(aims)
      // 瞄准尾部：中位数稳在 0.37–0.41mm 时 snap 问题仍会出现，p90/max 才是信号。
      const p90Med = med(plays.map((p) => p.aim_p90_mm).filter((v) => typeof v === 'number'))
      const maxes = plays.map((p) => p.aim_max_mm).filter((v) => typeof v === 'number')
      const maxMax = maxes.length ? Math.max(...maxes) : null
      const agg = result.aggregate
      const day = localDate()
      const c = eff(config)
      // API 最近 50 条窗口：只数 created_at 本地日期 == 记录日期的 pass/fail。
      // API 失败 / 无凭据 → 两字段 null，绝不因此让整次分析失败。
      let apiPass = null
      let apiFail = null
      try {
        if (c.clientId && c.clientSecret && c.userId) {
          const recent = await api(c, `/users/${encodeURIComponent(c.userId)}/scores/recent?mode=${encodeURIComponent(c.mode || 'osu')}&limit=50&include_fails=1`, exec?.signal)
          let pass = 0
          let fail = 0
          for (const r of Array.isArray(recent) ? recent : []) {
            if (!r.created_at) continue
            const d = new Date(r.created_at)
            if (Number.isNaN(d.getTime())) continue
            if (localDateOf(d) !== day) continue
            if (r.passed) pass += 1
            else fail += 1
          }
          apiPass = pass
          apiFail = fail
        }
      } catch (apiErr) {
        // 取消不算 API 失败：保留取消语义，交给外层 catch
        if (exec?.signal?.aborted) throw apiErr
      }
      appendHistory({
        date: day,
        session_id: 's' + Date.now(),
        plays: agg.plays,
        objects: agg.objects,
        miss_rate: agg.miss_rate,
        n100_rate: agg.n100_rate,
        ur_median: urMed != null ? Math.round(urMed * 10) / 10 : null,
        aim_median_mm: aimMed != null ? Math.round(aimMed * 100) / 100 : null,
        aim_p90_mm: p90Med != null ? Math.round(p90Med * 100) / 100 : null,
        aim_max_mm: maxMax != null ? Math.round(maxMax * 100) / 100 : null,
        mods_breakdown: modCount,
        review_classes: null,
        session_start: agg.session_start ?? null,
        session_end: agg.session_end ?? null,
        session_span_min: agg.session_span_min ?? null,
        session_wall_min: agg.session_wall_min ?? null,
        warmup_plays: agg.warmup_plays ?? null,
        maps_unique: agg.maps_unique ?? null,
        max_attempt: agg.max_attempt ?? null,
        api_pass: apiPass,
        api_fail: apiFail,
        peripheral_version: c.peripheralVersion || null,
      }, config)
    }
    return jsonSafe(result)
  } catch (e) {
    if (exec?.signal?.aborted) throw new Error('osu-coach: replay analysis cancelled')
    const detail = e.stderr || e.message || String(e)
    const out = stdout || e.stdout || ''
    const head = out ? '\nSTDOUT_HEAD: ' + out.slice(0, 1500) : ''
    const tail = out && out.length > 1500 ? '\nSTDOUT_TAIL: ' + out.slice(-1500) : ''
    throw new Error('osu-coach: replay analysis failed (python ' + py + '): ' + String(detail).slice(0, 2000) + head + tail)
  }
}

/** Enrich a "Artist - Title [Version]" collection entry with local beatmap IDs. */
function enrichMap(full, idx, overrides) {
  const i = full.lastIndexOf(' [')
  let version = ''
  let title = full
  if (i >= 0) {
    version = full.slice(i + 2).replace(/\]$/, '')
    title = full.slice(0, i)
  }
  const t = title.includes(' - ') ? title.split(' - ').slice(1).join(' - ') : title
  const m = idx[(t + ' [' + version + ']').toLowerCase()]
  // idx 未命中时才查 BID 回退表（name 与 full 同格式）；只补 bid，bpm/stars/ar 保持 null。
  const fallbackBid = m ? null : (overrides.get(full.toLowerCase()) ?? null)
  return {
    name: full,
    title: t,
    version,
    bid: m ? Number(m.BID) : fallbackBid,
    bpm: m ? Number(m.BPM) : null,
    stars: m ? Number(m.Stars) : null,
    ar: m ? Number(m.AR) : null,
  }
}

export function apply(ctx, config) {
  const editor = ctx.get('configEditor')
  const entry = ctx.fiber?.entry

  ctx.skills.register({
    name: 'osu-map-stew',
    description: 'osu! 煲图（白饭砖家的图煲）— osu! coaching playbook: the DigitalHypno skill framework, a data-to-diagnosis method, and the training rules (S-farm, tension control, finger control, injury red lines).',
    whenToUse: 'When the user asks for osu! coaching, skill assessment, map recommendations, or a training plan, or asks to interpret osu! player data or replay analysis.',
    content: skillContent,
    source: 'custom',
    resourceBase: { kind: 'directory', path: skillDir },
  })

  ctx.tools.register({
    name: 'osu_status',
    description: 'Report whether osu! API credentials are configured, plus the default user id and mode. Never reveals the client secret.',
    parameters: { type: 'object', properties: {} },
    output: OBJECT_OUTPUT,
    timeoutMs: 10000,
    isConcurrencySafe: () => true,
    execute() {
      const c = eff(config)
      return {
        ready: !!(c.clientId && c.clientSecret),
        clientId: c.clientId || '(not set)',
        clientSecret: c.clientSecret ? '(set)' : '(not set)',
        userId: c.userId || null,
        mode: c.mode || 'osu',
        configFile: c.configFile,
      }
    },
  })

  ctx.tools.register({
    name: 'osu_user',
    description: "Fetch a player's osu! profile statistics: pp, accuracy, rank, playcount, play time, total hits, and grade counts.",
    parameters: {
      type: 'object',
      properties: { userId: ID_PARAM, mode: MODE_PARAM },
    },
    output: OBJECT_OUTPUT,
    timeoutMs: 30000,
    isConcurrencySafe: () => true,
    async execute(args, exec) {
      const cfg = eff(config)
      const m = resolveMode(args, cfg)
      const u = await api(cfg, `/users/${encodeURIComponent(resolveUid(args, cfg))}/${encodeURIComponent(m)}`, exec.signal)
      const g = u.statistics?.grade_counts ?? {}
      return {
        username: u.username,
        id: u.id,
        mode: m,
        pp: u.statistics?.pp ?? null,
        accuracy: u.statistics?.hit_accuracy ?? null,
        global_rank: u.statistics?.global_rank ?? null,
        country_rank: u.statistics?.country_rank ?? null,
        playcount: u.statistics?.play_count ?? null,
        playtime_hours: u.statistics?.play_time ? Math.round((u.statistics.play_time / 3600) * 10) / 10 : null,
        total_hits: u.statistics?.total_hits ?? null,
        grade_counts: { ss: g.ss ?? 0, ssh: g.ssh ?? 0, s: g.s ?? 0, sh: g.sh ?? 0, a: g.a ?? 0 },
      }
    },
  })

  ctx.tools.register({
    name: 'osu_best',
    description: "Fetch a player's top osu! scores with beatmap star rating, BPM, AR/CS/OD, mods, rank and accuracy.",
    parameters: {
      type: 'object',
      properties: {
        userId: ID_PARAM,
        mode: MODE_PARAM,
        limit: { type: 'integer', description: 'Number of scores, 1-100; defaults to 100.' },
      },
    },
    output: ARRAY_OUTPUT,
    timeoutMs: 30000,
    isConcurrencySafe: () => true,
    async execute(args, exec) {
      const cfg = eff(config)
      const limit = Math.min(100, Math.max(1, args.limit ?? 100))
      const list = await api(cfg, `/users/${encodeURIComponent(resolveUid(args, cfg))}/scores/best?mode=${encodeURIComponent(resolveMode(args, cfg))}&limit=${limit}`, exec.signal)
      return list.map(score)
    },
  })

  ctx.tools.register({
    name: 'osu_recent',
    description: "Fetch a player's recent osu! scores, including passes and optionally fails.",
    parameters: {
      type: 'object',
      properties: {
        userId: ID_PARAM,
        mode: MODE_PARAM,
        limit: { type: 'integer', description: 'Number of scores, 1-50; defaults to 50.' },
        includeFails: { type: 'boolean', description: 'Include failed plays; defaults to true.' },
      },
    },
    output: ARRAY_OUTPUT,
    timeoutMs: 30000,
    isConcurrencySafe: () => true,
    async execute(args, exec) {
      const cfg = eff(config)
      const limit = Math.min(50, Math.max(1, args.limit ?? 50))
      const fails = args.includeFails === false ? 0 : 1
      const list = await api(cfg, `/users/${encodeURIComponent(resolveUid(args, cfg))}/scores/recent?mode=${encodeURIComponent(resolveMode(args, cfg))}&limit=${limit}&include_fails=${fails}`, exec.signal)
      return list.map((entry) => ({
        passed: entry.passed ?? true,
        accuracy: entry.accuracy ?? null,
        rank: entry.rank ?? null,
        mods: entry.mods ?? [],
        beatmap: {
          title: entry.beatmapset?.title ?? null,
          artist: entry.beatmapset?.artist ?? null,
          version: entry.beatmap?.version ?? null,
          difficulty_rating: entry.beatmap?.difficulty_rating ?? null,
        },
      }))
    },
  })

  ctx.tools.register({
    name: 'osu_snapshot',
    description: 'Fetch a compact osu! coaching snapshot: profile stats (incl. improvement indicator ii), top-100 summary (S/A counts, avg accuracy, top 10) and recent-play summary (pass/fail, avg accuracy).',
    parameters: {
      type: 'object',
      properties: { userId: ID_PARAM, mode: MODE_PARAM },
    },
    output: OBJECT_OUTPUT,
    timeoutMs: 60000,
    isConcurrencySafe: () => true,
    async execute(args, exec) {
      const cfg = eff(config)
      const uid = resolveUid(args, cfg)
      const m = resolveMode(args, cfg)
      const signal = exec.signal
      const [u, best, recent] = await Promise.all([
        api(cfg, `/users/${encodeURIComponent(uid)}/${encodeURIComponent(m)}`, signal),
        api(cfg, `/users/${encodeURIComponent(uid)}/scores/best?mode=${encodeURIComponent(m)}&limit=100`, signal),
        api(cfg, `/users/${encodeURIComponent(uid)}/scores/recent?mode=${encodeURIComponent(m)}&limit=50&include_fails=1`, signal),
      ])
      const g = u.statistics?.grade_counts ?? {}
      const passed = recent.filter((r) => r.passed)
      const failed = recent.filter((r) => !r.passed)
      const avg = (arr) => {
        const vals = arr.map((x) => x.accuracy).filter((v) => typeof v === 'number' && Number.isFinite(v))
        return vals.length ? vals.reduce((s, x) => s + x * 100, 0) / vals.length : null
      }
      const isS = (r) => typeof r.rank === 'string' && r.rank.startsWith('S')
      const ppVal = u.statistics?.pp ?? null
      const ii = iiMetric(ppVal, u.statistics?.play_time ?? null)
      return {
        user: {
          username: u.username,
          id: u.id,
          pp: ppVal,
          accuracy: u.statistics?.hit_accuracy ?? null,
          global_rank: u.statistics?.global_rank ?? null,
          playtime_hours: ii?.playtime_hours ?? null,
          expected_playtime_hours: ii?.expected_playtime_hours ?? null,
          ii: ii?.ii ?? null,
          grade_counts: { ss: g.ss ?? 0, ssh: g.ssh ?? 0, s: g.s ?? 0, sh: g.sh ?? 0, a: g.a ?? 0 },
        },
        top100: {
          count: best.length,
          S_count: best.filter(isS).length,
          A_count: best.filter((b) => b.rank === 'A').length,
          avg_accuracy: avg(best),
          top: best.slice(0, 10).map(score),
        },
        recent: {
          pass: passed.length,
          fail: failed.length,
          avg_accuracy: avg(passed),
          S_count: passed.filter(isS).length,
        },
      }
    },
  })

  ctx.tools.register({
    name: 'osu_configure',
    description: 'Save the osu! 煲图 config (clientId, clientSecret, userId, mode) to this profile and to osu_api_config.json in the plugin data directory (dataDir). Only fields you provide are changed; omitted fields keep their current value.',
    parameters: {
      type: 'object',
      properties: {
        clientId: { type: 'string', description: 'osu! OAuth client id.' },
        clientSecret: { type: 'string', description: 'osu! OAuth client secret.' },
        userId: { type: 'integer', description: 'Default osu! user id to query.' },
        mode: { type: 'string', enum: ['osu', 'taiko', 'fruits', 'mania'], description: 'Default game mode (e.g. "osu").' },
      },
    },
    output: OBJECT_OUTPUT,
    timeoutMs: 30000,
    isConcurrencySafe: () => false,
    async execute(args) {
      const updates = {}
      if (args.clientId !== undefined) updates.clientId = args.clientId
      if (args.clientSecret !== undefined) updates.clientSecret = args.clientSecret
      if (args.userId !== undefined) updates.userId = args.userId
      if (args.mode !== undefined) updates.mode = args.mode
      if (Object.keys(updates).length === 0) {
        throw new Error('osu-coach: provide at least one field (clientId, clientSecret, userId, mode) to configure')
      }
      if (editor !== undefined && entry !== undefined) {
        await editor.edit(entry, (current) => ({ ...current, ...updates }))
      }
      const before = eff(config)
      const merged = {
        clientId: updates.clientId ?? before.clientId,
        clientSecret: updates.clientSecret ?? before.clientSecret,
        userId: updates.userId ?? before.userId,
        mode: updates.mode ?? before.mode,
      }
      // 保留用户手写在 dataDir JSON 里的其它键（realm_path / export_dir / replay_dir 等），只覆盖这四项。
      const prevJson = readJsonFile(before.configFile) || {}
      const fileSaved = writeJsonFile(before.configFile, {
        ...prevJson,
        client_id: merged.clientId,
        client_secret: merged.clientSecret,
        user_id: merged.userId,
        mode: merged.mode,
      })
      tokenCache.clear()
      return {
        saved: Object.keys(updates),
        configFileSaved: fileSaved,
        clientId: updates.clientId ?? '(unchanged)',
        clientSecret: updates.clientSecret === undefined ? '(unchanged)' : '(set)',
        userId: updates.userId ?? '(unchanged)',
        mode: updates.mode ?? '(unchanged)',
      }
    },
  })

  ctx.tools.register({
    name: 'osu_collections',
    description: "Read the player's osu!lazer beatmap collections (favorite folders). Omit 'name' to list all collections with map counts; pass 'name' to list that collection's maps with searchable beatmap IDs (bid), BPM, star rating and AR.",
    parameters: {
      type: 'object',
      properties: {
        name: { type: 'string', description: 'Collection name (e.g. "Jump", "A to S to SS"); omit to list all collections with counts.' },
      },
    },
    output: OBJECT_OUTPUT,
    timeoutMs: 10000,
    isConcurrencySafe: () => true,
    execute(args) {
      const data = parseCollections(config)
      if (args.name) {
        const key = Object.keys(data).find((k) => k === args.name || k.toLowerCase() === args.name.toLowerCase())
        if (!key) {
          throw new Error('osu-coach: collection not found: ' + args.name + '. Available: ' + Object.keys(data).join(', '))
        }
        const idx = loadMapsIndex(config)
        const overrides = loadBidOverrides(config)
        return {
          collection: key,
          count: data[key].length,
          maps: data[key].map((m) => enrichMap(m, idx, overrides)),
        }
      }
      return {
        collections: Object.entries(data)
          .map(([name, maps]) => ({ name, count: maps.length }))
          .sort((a, b) => b.count - a.count),
      }
    },
  })

  ctx.tools.register({
    name: 'osu_replay',
    description: 'Parse osu! .osr replay file(s) into diagnostics. Single mode (file) returns per-play aim error (full + isolated-note aim), isolated-note timing (mean/SD/UR/early%), a 10-segment aim profile, plus 待回看点 review_points (top worst-aim + hardest hotspot windows, each with keys + hit_err_ms and a blank class field to fill read/skill/focus) and 提神点 hotspots. Batch mode (dir, defaults to the lazer exports folder) returns a session trend table + aggregate and auto-appends the summary to metrics_history.jsonl. Pass history:true to read the cross-session trend. warmup:N flags the first N plays (timestamp order) as warmup; record:false skips the history append. Note: frames are ~59Hz and per-object miss localization is NOT provided.',
    parameters: {
      type: 'object',
      properties: {
        file: { type: 'string', description: 'Absolute path to a single .osr replay file.' },
        dir: { type: 'string', description: 'Directory of .osr files to analyze in batch. Defaults to the osu!lazer exports folder.' },
        since: { type: 'string', description: 'Only include files whose name contains this date, e.g. "2026-11-26".' },
        review: { type: 'integer', description: 'Number of worst-aim points to surface in review_points; defaults to 3.' },
        hotspots: { type: 'integer', description: 'Number of hotspot windows to surface; defaults to 3.' },
        history: { type: 'boolean', description: 'Read the metrics_history.jsonl cross-session trend instead of analyzing.' },
        warmup: { type: 'integer', description: '标记按时间序前 N 把为热身（warmup:true，其余 false；缺时间戳的把手不参与计数、不带 warmup 键）；不传 = plays 不带 warmup 键，不猜。' },
        record: { type: 'boolean', description: '是否把会话摘要追加进 metrics_history.jsonl；默认 true。false 跳过追加（供测试 / 重分析）。' },
      },
    },
    output: OBJECT_OUTPUT,
    timeoutMs: 300000,
    isConcurrencySafe: () => false,
    async execute(args, exec) {
      if (args.history) {
        return { history: readHistory(config) }
      }
      if (!args.file && !args.dir) {
        // default to the configured replay directory so a bare call "just works"
        args = { ...args, dir: eff(config).replayDir }
      }
      return runReplay(args, config, exec)
    },
  })

  ctx.tools.register({
    name: 'osu_export',
    description: 'One-click export of osu!lazer replays from client.realm via realm-scores.exe (realm-scores.exe is optional and NOT bundled; provide your own), then batch-analyze them (analyze defaults to true). 需先退出 osu!（游戏运行时 realm 被独占锁）。增量水位存插件数据目录（dataDir）的 osu_export_state.json（last_export_date = 上次导出时的 UTC 日期，failed>0 时不推进）：导出用水位过滤，分析默认按**今天**本地日期过滤（避免把昨天已分析过的再计一遍）；since 显式覆盖：导出 = ≥该日的范围（exe 按 UTC 日期过滤），分析 = 仅文件名含该 UTC 日期子串的当天把（不是范围）。full:true 忽略水位全量扫（去重靠 exe：目标文件已存在就跳过）。record:false 透传给分析、跳过 history 追加。',
    parameters: {
      type: 'object',
      properties: {
        since: { type: 'string', description: 'YYYY-MM-DD；显式覆盖水位：导出 = ≥该日的范围（exe 按 UTC 日期过滤），分析 = 仅文件名含该日期子串的当天把（不是范围）。' },
        outDir: { type: 'string', description: '覆盖导出输出目录（缺省 = config exportDir / dataDir 的 osu_api_config.json export_dir / 平台默认 exports）。' },
        full: { type: 'boolean', description: '默认 false。true = 忽略水位、不带 --since 全量扫；去重靠 exe（已存在的文件跳过）。' },
        analyze: { type: 'boolean', description: '默认 true：导出成功后自动跑批量回放分析（未给 since 时按今天本地日期过滤）。' },
        record: { type: 'boolean', description: '默认 true，透传给分析；false 跳过 metrics_history.jsonl 追加（供测试 / 重分析）。' },
      },
    },
    output: OBJECT_OUTPUT,
    timeoutMs: 480000,
    isConcurrencySafe: () => false,
    async execute(args, exec) {
      const c = eff(config)
      const exe = c.realmScoresExe
      const realm = c.realmPath
      const outDir = args.outDir || c.exportDir
      // a. 存在性检查：缺哪个指哪个
      try { statSync(exe) } catch {
        throw new Error('osu-coach: 找不到 realm-scores.exe：' + exe + '（realm-scores.exe 可选、需自备，不随包分发；检查 realmScoresExe / realm_scores_exe 配置）')
      }
      try { statSync(realm) } catch {
        throw new Error('osu-coach: 找不到 realm 数据库：' + realm + '（检查 realmPath / realm_path 配置）')
      }
      // b. 进程检测：osu!（lazer=osu!.exe / stable=osu.exe）运行时 realm 被独占锁
      let processCheck = 'ok'
      let runningPid = null
      try {
        const tl = await execFileP('tasklist', ['/FO', 'CSV', '/NH'], { windowsHide: true, timeout: 15000 })
        for (const line of String(tl.stdout).replace(/^\uFEFF/, '').split('\n')) {
          const m = line.match(/^"([^"]+)","(\d+)"/)
          if (m && /^osu!?\.exe$/i.test(m[1])) { runningPid = m[2]; break }
        }
      } catch (e) {
        // tasklist 本身失败不阻塞：realm 真被锁时 exe 自己会报错
        processCheck = 'failed: ' + String(e.message || e).slice(0, 200)
      }
      if (runningPid) {
        throw new Error(`osu-coach: osu! 正在运行（PID ${runningPid}），realm 被锁，请先退出游戏再导出`)
      }
      // c. 子进程临时目录：沙箱下写不了系统 TMP，一律用 dataDir/.tmp
      const p = dataPaths(config)
      const tmp = p.tmpDir
      mkdirSync(tmp, { recursive: true })
      const env = { ...process.env, TMP: tmp, TEMP: tmp }
      // d. 水位：坏 / 缺当 {}；since 显式覆盖 > full 忽略水位 > 上次导出日期。
      //    last_export_date 语义 = 上次导出时的 UTC 日期（对齐 exe 文件名 / r.date 的 UTC 口径，不是本地日期）。
      const state = readJsonFile(p.exportStateFile) || {}
      const sinceUsed = args.since || (args.full ? '' : (state.last_export_date || ''))
      // e. 导出（exe 自带去重：目标文件存在就跳过）
      let exp
      try {
        exp = await execFileP(exe, ['export', realm, outDir, ...(sinceUsed ? ['--since', sinceUsed] : [])], {
          env,
          windowsHide: true,
          timeout: 180000,
          maxBuffer: 16 * 1024 * 1024,
          signal: exec?.signal,
        })
      } catch (e) {
        if (exec?.signal?.aborted) throw new Error('osu-coach: 导出已取消')
        const tail = (s) => String(s || '').slice(-1500)
        throw new Error('osu-coach: realm 导出失败（osu! 是否还在运行？）: ' + String(e.message || e).slice(0, 500) + '\nSTDERR_TAIL: ' + tail(e.stderr) + '\nSTDOUT_TAIL: ' + tail(e.stdout))
      }
      const expOut = String(exp.stdout || '')
      const cnt = (re) => { const m = expOut.match(re); return m ? Number(m[1]) : null }
      const counts = {
        exported: cnt(/新导出\s*:\s*(\d+)/),
        skipped: cnt(/已存在跳过\s*:\s*(\d+)/),
        missing: cnt(/缺\s*blob\s*:\s*(\d+)/),
        failed: cnt(/复制失败\s*:\s*(\d+)/),
        no_replay: cnt(/无可导回放\s*:\s*(\d+)/),
      }
      // f. 成功后写回水位：last_export_date = 本次导出时的 UTC 日期（对齐 exe 文件名 / r.date 的 UTC 口径）。
      //    failed>0 时不推进日期水位（保留旧值，让下次增量导出重试复制失败件）；
      //    last_export_at / last_counts 仍照常更新。
      const watermarkUpdated = writeJsonFile(p.exportStateFile, {
        last_export_date: (counts.failed || 0) > 0 ? (state.last_export_date || null) : new Date().toISOString().slice(0, 10),
        last_export_at: new Date().toISOString(),
        last_counts: counts,
      })
      const result = {
        exported: counts.exported,
        skipped: counts.skipped,
        missing: counts.missing,
        failed: counts.failed,
        no_replay: counts.no_replay,
        since_used: sinceUsed,
        out_dir: outDir,
        watermark_updated: watermarkUpdated,
        process_check: processCheck,
      }
      // g. 分析默认按今天本地日期过滤（导出用水位、分析用今天）；分析失败不推翻导出结果（取消除外：向上抛出）
      if (args.analyze !== false) {
        try {
          result.analysis = await runReplay({ dir: outDir, since: args.since || localDate(), record: args.record }, config, exec)
        } catch (e) {
          if (exec?.signal?.aborted) throw e  // 取消不算分析失败：保留取消语义，不写 analysis_error
          result.analysis_error = String(e.message || e).slice(0, 2000)
        }
      }
      return result
    },
  })

  ctx.tools.register({
    name: 'osu_plan',
    description: 'Generate a training-table candidate list from osu_maps_joined.csv / osu_shape.csv / collections.txt in the plugin data directory (dataDir). Filter by BPM / star / AR / OD / length ranges / shape, an optional collection name, and optional exclusion of maps already S-ranked in the player top-100. Returns rows of BID | 图名 | ★ | BPM | AR | OD | 时长 | 收藏夹 | shape (plus stream_pct_60 / jump_pct_200; null when shape data is missing for a BID).',
    parameters: {
      type: 'object',
      properties: {
        minBpm: { type: 'number', description: 'Minimum BPM.' },
        maxBpm: { type: 'number', description: 'Maximum BPM.' },
        minStars: { type: 'number', description: 'Minimum star rating.' },
        maxStars: { type: 'number', description: 'Maximum star rating.' },
        minAr: { type: 'number', description: 'Minimum approach rate.' },
        maxAr: { type: 'number', description: 'Maximum approach rate.' },
        minOd: { type: 'number', description: 'Minimum overall difficulty (OD).' },
        maxOd: { type: 'number', description: 'Maximum overall difficulty (OD).' },
        minLen: { type: 'number', description: 'Minimum map length in seconds.' },
        maxLen: { type: 'number', description: 'Maximum map length in seconds.' },
        collection: { type: 'string', description: 'Restrict to one collection name (e.g. "A to S to SS").' },
        shape: { type: 'string', enum: ['JUMP', 'STREAM', 'FLOW'], description: 'Filter by spacing shape (JUMP/STREAM/FLOW), requires osu_shape.csv.' },
        excludeS: { type: 'boolean', description: 'Exclude maps already S-ranked in the player top-100. Defaults to true (requires a configured userId).' },
        limit: { type: 'integer', description: 'Max rows to return; defaults to 30.' },
      },
    },
    output: OBJECT_OUTPUT,
    timeoutMs: 60000,
    isConcurrencySafe: () => true,
    async execute(args, exec) {
      const cfg = eff(config)
      const all = loadMapsAll(config)
      const shapeMap = loadShapeMap(config, { required: !!args.shape })
      const collections = parseCollections(config, { optional: true })
      const member = {}
      for (const [cname, maps] of Object.entries(collections)) {
        for (const full of maps) {
          const i = full.lastIndexOf(' [')
          const version = i >= 0 ? full.slice(i + 2).replace(/\]$/, '') : ''
          const title = i >= 0 ? full.slice(0, i) : full
          const t = title.includes(' - ') ? title.split(' - ').slice(1).join(' - ') : title
          const key = (t + ' [' + version + ']').toLowerCase()
          if (!member[key]) member[key] = []
          member[key].push(cname)
        }
      }
      let sIds = null
      if (args.excludeS !== false) {
        if (!cfg.userId) throw new Error('osu-coach: excludeS (default true) requires a configured userId; set it via osu_configure, or pass excludeS:false.')
        const best = await api(cfg, `/users/${encodeURIComponent(cfg.userId)}/scores/best?mode=${encodeURIComponent(cfg.mode || 'osu')}&limit=100`, exec.signal)
        sIds = new Set(best.filter((b) => typeof b.rank === 'string' && b.rank.startsWith('S')).map((b) => b.beatmap?.id).filter(Boolean))
      }
      const num = (v) => (v == null || v === '' ? null : Number(v))
      const rows = []
      for (const m of all) {
        const bpm = num(m.BPM)
        const stars = num(m.Stars)
        const ar = num(m.AR)
        const od = num(m.OD)
        const len = num(m.LengthSec)
        const bid = num(m.BID)
        if (!bid) continue
        if (m.Status && !/ranked|approved|loved/i.test(m.Status)) continue
        if (args.minBpm != null && (bpm == null || bpm < args.minBpm)) continue
        if (args.maxBpm != null && (bpm == null || bpm > args.maxBpm)) continue
        if (args.minStars != null && (stars == null || stars < args.minStars)) continue
        if (args.maxStars != null && (stars == null || stars > args.maxStars)) continue
        if (args.minAr != null && (ar == null || ar < args.minAr)) continue
        if (args.maxAr != null && (ar == null || ar > args.maxAr)) continue
        if (args.minOd != null && (od == null || od < args.minOd)) continue
        if (args.maxOd != null && (od == null || od > args.maxOd)) continue
        if (args.minLen != null && (len == null || len < args.minLen)) continue
        if (args.maxLen != null && (len == null || len > args.maxLen)) continue
        const sh = shapeMap.get(bid)
        // shape 未知的 BID 在按 shape 筛时跳过，不猜。
        if (args.shape && sh?.shape !== args.shape) continue
        if (sIds && sIds.has(bid)) continue
        const key = (m.Title + ' [' + m.Version + ']').toLowerCase()
        const colls = member[key] || []
        if (args.collection && !colls.some((c) => c.toLowerCase() === String(args.collection).toLowerCase())) continue
        rows.push({
          bid,
          map: `${m.Artist} - ${m.Title} [${m.Version}]`,
          stars: stars ?? null,
          bpm: bpm ?? null,
          ar: ar ?? null,
          od: od ?? null,
          length_sec: len ?? null,
          collection: colls,
          shape: sh?.shape ?? null,
          stream_pct_60: sh?.stream_pct_60 ?? null,
          jump_pct_200: sh?.jump_pct_200 ?? null,
        })
      }
      rows.sort((a, b) => (a.stars ?? 0) - (b.stars ?? 0) || (a.bpm ?? 0) - (b.bpm ?? 0))
      const limit = Math.min(200, Math.max(1, args.limit ?? 30))
      return { count: rows.length, rows: rows.slice(0, limit) }
    },
  })
}
