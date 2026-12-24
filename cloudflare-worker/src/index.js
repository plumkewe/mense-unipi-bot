/**
 * Cloudflare Worker — mense-unipi-worker
 *
 * Gestisce:
 * - Cron unico orario ("0 * * * *") con dispatch su ora reale Europe/Rome (zero dst_update.yml):
 *     00:xx IT -> scraping server-side menu DSU (con SHA-256 content_hash -> 0 write se invariato)
 *     01:xx IT -> trigger workflow_dispatch generate_images.yml (branch orfano 'posts')
 *     09:xx-21:xx IT -> pubblicazione Instagram via Meta Graph API (catch-up automatico con lock su D1)
 * - API REST D1:
 *     GET  /api/bootstrap?site=unipi         (ETag / 304 Not Modified, contratto bot.py)
 *     GET  /api/menu?site=unipi&date=...     (menu singolo giorno o range)
 *     GET  /api/dish/:id_or_code?lang=it|en  (ingredienti esplosi ricorsivamente dai STO + disclaimer)
 *     GET  /api/canteens?site=unipi          (sedi, coordinate, orari, chiusure)
 *     GET  /api/rates                        (tariffe ISEE, combinazioni, abbonamenti/carnet)
 *     GET  /api/shortcuts                    (compatibilità Siri / Comandi Rapidi)
 *     GET  /api/status                       (health + counts + ultimo scrape_runs)
 *     GET  /api/user/settings?telegram_id=.. (protetto: profilo condiviso user_profiles + preferenze)
 *     POST /api/user/settings                (protetto: sync non distruttivo detected_lang vs lang)
 *     POST /api/admin/scrape                 (protetto: forza scraping menu)
 *     POST /api/admin/sync-dove              (protetto: forza sync anagrafica/orari/chiusure da dove-unipi-bot)
 *     POST /api/admin/publish-ig             (protetto: forza publish IG)
 *
 * Secrets opzionali/richiesti (wrangler secret put):
 *   BOT_SECRET         — shared secret per endpoint /api/user/settings e /api/admin/*
 *   DOVE_MENSE_API_KEY — chiave read-only (MENSE_API_KEY) su dove-unipi-worker
 *   GITHUB_TOKEN       — PAT con permesso workflow_dispatch (per generate_images.yml)
 *   IG_ACCESS_TOKEN    — token Meta Graph API (opzionale finché il publish gira su Worker)
 *   IG_USER_ID         — user ID Instagram Business
 */

const SUPPORTED_LANGS = new Set(["it", "en"]);
const DEFAULT_LANG = "en";
const BASE_DB_LANG = "it";
const GROUP_LANG = "it";
const NON_IT_FALLBACK_LANG = "en";
const COURSE_ORDER = {
  Salati: 1,
  "Primi Piatti": 2,
  "Secondi Piatti": 3,
  Contorni: 4,
  Insalatone: 5,
};
const DAY_OFFSETS = {
  lunedi: 0,
  martedi: 1,
  mercoledi: 2,
  giovedi: 3,
  venerdi: 4,
  sabato: 5,
  domenica: 6,
};
const DISCLAIMERS = {
  it: "Tutti i piatti prodotti dalle mense DSU sono preparati in ambienti comuni. Non si esclude la contaminazione crociata con i principali allergeni. Solo i pasti per celiaci seguono un ricettario e un centro cottura dedicati.",
  en: "All dishes prepared in DSU canteens are cooked in shared environments. Cross-contamination with major allergens cannot be ruled out. Only celiac-certified meals use a dedicated recipe book and kitchen.",
};

// ============================================================================
// UTILITY DI BASE (CORS STRETTO, AUTH, ORIGIN CHECK, LANG, DATE, HASH)
// ============================================================================

function getAllowedOrigin(env) {
  return String(env.ALLOWED_WEB_ORIGIN || "https://unipi.lamappa.org").replace(/\/+$/, "");
}

function getCorsHeadersForOrigin(origin, allowedOrigin) {
  const base = {
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, If-None-Match",
    Vary: "Origin",
  };
  if (origin && origin.replace(/\/+$/, "") === allowedOrigin) {
    base["Access-Control-Allow-Origin"] = allowedOrigin;
  }
  return base;
}

function isAllowedWebCaller(request, env) {
  const allowedOrigin = getAllowedOrigin(env);
  const origin = (request.headers.get("Origin") || "").trim();
  if (origin) {
    return origin.replace(/\/+$/, "") === allowedOrigin;
  }
  const referer = (request.headers.get("Referer") || "").trim();
  if (referer) {
    try {
      return new URL(referer).origin === allowedOrigin;
    } catch {
      return false;
    }
  }
  return false;
}

function jsonResponse(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      ...extraHeaders,
    },
  });
}

function normalizeRequestedLang(raw) {
  if (!raw) return DEFAULT_LANG;
  const code = String(raw).replace(/_/g, "-").split("-")[0].trim().toLowerCase();
  if (!code || !/^[a-z]{2,3}$/.test(code)) return DEFAULT_LANG;
  return code;
}

function buildRateTranslationKey(r) {
  if (r.is_scholarship || r.scholarship) return "scholarship";
  const lo = r.min_isee === null || r.min_isee === undefined ? "0" : String(r.min_isee);
  const hi = r.max_isee === null || r.max_isee === undefined ? "inf" : String(r.max_isee);
  return `isee:${lo}:${hi}`;
}

function buildPassTranslationKey(p) {
  const base = p.base_rate === null || p.base_rate === undefined ? "na" : String(p.base_rate);
  const lo = p.min_isee === null || p.min_isee === undefined ? "na" : String(p.min_isee);
  const hi = p.max_isee === null || p.max_isee === undefined ? "inf" : String(p.max_isee);
  return `${p.pass_type}:${p.meals_count}:${base}:${lo}:${hi}`;
}

function parseJsonSafe(raw, fallback) {
  if (!raw || typeof raw !== "string") return fallback;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

async function loadTranslationsMap(db, lang, entityTypes) {
  const map = new Map();
  if (!lang || lang === BASE_DB_LANG || !Array.isArray(entityTypes) || entityTypes.length === 0) {
    return map;
  }
  const langs = lang === "en" ? ["en"] : [lang, "en"];
  const etPh = entityTypes.map(() => "?").join(", ");
  const lgPh = langs.map(() => "?").join(", ");
  try {
    const { results } = await db
      .prepare(
        `SELECT entity_type, entity_id, field, lang, value_type, value
         FROM translations
         WHERE entity_type IN (${etPh}) AND lang IN (${lgPh})`
      )
      .bind(...entityTypes, ...langs)
      .all();
    for (const row of results || []) {
      const k = `${row.entity_type}|${row.entity_id}|${row.field}`;
      const existing = map.get(k);
      if (!existing || (row.lang === lang && existing.lang !== lang)) {
        map.set(k, {
          lang: row.lang,
          value: row.value_type === "json" ? parseJsonSafe(row.value, null) : row.value,
        });
      }
    }
  } catch {
    // Fallback silenzioso al testo base 'it' se la tabella non fosse ancora presente
  }
  return map;
}

async function loadCompactTranslationsBundle(db) {
  const bundle = {};
  try {
    const { results } = await db
      .prepare(
        "SELECT entity_type, entity_id, field, lang, value_type, value FROM translations ORDER BY lang, entity_type, entity_id"
      )
      .all();
    for (const row of results || []) {
      if (!bundle[row.lang]) bundle[row.lang] = {};
      const key = `${row.entity_type}|${row.entity_id}|${row.field}`;
      bundle[row.lang][key] = row.value_type === "json" ? parseJsonSafe(row.value, null) : row.value;
    }
  } catch {
    // Compatibile con DB pre-migrazione
  }
  return bundle;
}

function trValue(trMap, entityType, entityId, field, fallback) {
  const hit = trMap.get(`${entityType}|${entityId}|${field}`);
  if (hit && hit.value !== null && hit.value !== undefined && hit.value !== "") {
    return hit.value;
  }
  return fallback;
}

function normalizeLang(candidate) {
  if (!candidate) return null;
  const code = String(candidate).replace(/_/g, "-").split("-")[0].trim().toLowerCase();
  if (!code) return null;
  if (SUPPORTED_LANGS.has(code)) return code;
  return NON_IT_FALLBACK_LANG;
}

function normName(text) {
  return String(text || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, " ")
    .trim();
}

function getRomeNowParts(now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/Rome",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(now);
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  const hour = parseInt(map.hour, 10) % 24;
  const minute = parseInt(map.minute, 10);
  const dateIso = `${map.year}-${map.month}-${map.day}`;
  return { year: parseInt(map.year, 10), month: parseInt(map.month, 10), day: parseInt(map.day, 10), hour, minute, dateIso };
}

function getMondayIso(dateIso) {
  const [y, m, d] = dateIso.split("-").map((x) => parseInt(x, 10));
  const dt = new Date(Date.UTC(y, m - 1, d, 12, 0, 0));
  const dow = (dt.getUTCDay() + 6) % 7; // 0=Mon..6=Sun
  dt.setUTCDate(dt.getUTCDate() - dow);
  return dt.toISOString().slice(0, 10);
}

function addDaysIso(dateIso, days) {
  const [y, m, d] = dateIso.split("-").map((x) => parseInt(x, 10));
  const dt = new Date(Date.UTC(y, m - 1, d + days, 12, 0, 0));
  return dt.toISOString().slice(0, 10);
}

function timingSafeEqual(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function isAuthorized(request, env) {
  // Fail-closed: richiede esclusivamente BOT_SECRET (mai fallback a TELEGRAM_TOKEN)
  const expected = String(env.BOT_SECRET || "").trim();
  if (!expected) return false;
  const auth = request.headers.get("Authorization") || "";
  const bearer = auth.startsWith("Bearer ") ? auth.slice(7).trim() : "";
  const headerSecret = (request.headers.get("X-Bot-Secret") || "").trim();
  return timingSafeEqual(bearer, expected) || timingSafeEqual(headerSecret, expected);
}

async function sha256Hex(str) {
  const buf = new TextEncoder().encode(str);
  const hash = await crypto.subtle.digest("SHA-256", buf);
  return Array.from(new Uint8Array(hash))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function stripTags(html) {
  return String(html || "")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&quot;/gi, '"')
    .replace(/&#0?39;/gi, "'")
    .replace(/&apos;/gi, "'")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&agrave;/gi, "à")
    .replace(/&egrave;/gi, "è")
    .replace(/&eacute;/gi, "é")
    .replace(/&igrave;/gi, "ì")
    .replace(/&ograve;/gi, "ò")
    .replace(/&ugrave;/gi, "ù")
    .replace(/&Agrave;/g, "À")
    .replace(/&Egrave;/g, "È")
    .replace(/&Eacute;/g, "É")
    .replace(/\s+/g, " ")
    .trim();
}

// ============================================================================
// PARSER HTML MENU SETTIMANALE DSU (esportabile per test Node)
// ============================================================================

export function parseMenuHtml(html, dsuBaseUrl = "https://canteen.dsutoscana.cloud") {
  const result = {};
  const src = String(html || "");
  const sectionRe = /<div[^>]*class="[^"]*tipo_pasto_settimanale[^"]*"[^>]*data-tipo-pasto="([^"]+)"[^>]*>([\s\S]*?)(?=<div[^>]*class="[^"]*tipo_pasto_settimanale|$)/gi;
  let secMatch;

  while ((secMatch = sectionRe.exec(src)) !== null) {
    const mealType = stripTags(secMatch[1]) || "Sconosciuto";
    const sectionBody = secMatch[2];
    result[mealType] = {};

    const dayHeaders = [];
    const dayRe = /<th[^>]*class="[^"]*giorno_della_settimana[^"]*"[^>]*>([\s\S]*?)<\/th>/gi;
    let dMatch;
    while ((dMatch = dayRe.exec(sectionBody)) !== null) {
      dayHeaders.push(stripTags(dMatch[1]));
    }
    for (const day of dayHeaders) result[mealType][day] = {};

    const rowRe = /<tr[^>]*class="[^"]*portata[^"]*"[^>]*>([\s\S]*?)<\/tr>/gi;
    let rMatch;
    while ((rMatch = rowRe.exec(sectionBody)) !== null) {
      const rowBody = rMatch[1];
      const thMatch = /<th[^>]*>([\s\S]*?)<\/th>/i.exec(rowBody);
      if (!thMatch) continue;
      const courseName = stripTags(thMatch[1]);
      if (!courseName) continue;

      const tdRe = /<td[^>]*>([\s\S]*?)<\/td>/gi;
      let tdMatch;
      let colIdx = 0;
      while ((tdMatch = tdRe.exec(rowBody)) !== null) {
        if (colIdx >= dayHeaders.length) break;
        const dayKey = dayHeaders[colIdx++];
        const cellBody = tdMatch[1];
        const dishes = [];
        const pRe = /<p[^>]*class="[^"]*piatto_inline[^"]*"[^>]*>([\s\S]*?)<\/p>/gi;
        let pMatch;
        while ((pMatch = pRe.exec(cellBody)) !== null) {
          const pBody = pMatch[1];
          const text = stripTags(pBody);
          if (!text) continue;
          const aMatch = /href="([^"]+)"/i.exec(pBody);
          let path = null;
          let fullLink = null;
          if (aMatch) {
            const rawHref = aMatch[1].trim();
            if (rawHref.startsWith("http")) {
              try {
                const u = new URL(rawHref);
                path = u.pathname;
              } catch {
                path = null;
              }
              fullLink = `${dsuBaseUrl}/menu#cbp=${rawHref}`;
            } else {
              path = rawHref.startsWith("/") ? rawHref : `/${rawHref}`;
              fullLink = `${dsuBaseUrl}/menu#cbp=${dsuBaseUrl}${path}`;
            }
          }
          dishes.push({ name: text, path, link: fullLink });
        }
        if (dishes.length > 0) {
          result[mealType][dayKey][courseName] = dishes;
        }
      }
    }
  }
  return result;
}

export async function computeMealHash(mealData) {
  const canonical = {};
  for (const cat of Object.keys(mealData).sort()) {
    const dishes = mealData[cat];
    if (!Array.isArray(dishes) || dishes.length === 0) continue;
    canonical[cat] = dishes
      .map((d) => ({
        n: normName(d.name),
        a: [...new Set(d.available_at || [])].sort(),
        l: d.path || "",
      }))
      .sort((x, y) => x.n.localeCompare(y.n));
  }
  return sha256Hex(JSON.stringify(canonical));
}

function buildDsuLink(path, dsuBaseUrl = "https://canteen.dsutoscana.cloud") {
  if (!path) return null;
  if (path.startsWith("http")) return `${dsuBaseUrl}/menu#cbp=${path}`;
  return `${dsuBaseUrl}/menu#cbp=${dsuBaseUrl}${path.startsWith("/") ? path : "/" + path}`;
}

function extractDsuPiattoId(path) {
  const m = /\/piatto\/(\d+)-/.exec(String(path || ""));
  return m ? parseInt(m[1], 10) : null;
}

// ============================================================================
// SCRAPING SERVER-SIDE SU D1 (CON DIFF content_hash)
// ============================================================================

async function initDsuSession(canteenUrl) {
  const cookieMap = new Map();
  let currentUrl = canteenUrl;

  const absorbCookies = (res) => {
    const rawCookies = typeof res.headers.getSetCookie === "function"
      ? res.headers.getSetCookie()
      : (res.headers.get("set-cookie") ? [res.headers.get("set-cookie")] : []);
    for (const raw of rawCookies) {
      const parts = String(raw || "").split(";").map((p) => p.trim());
      if (!parts[0] || !parts[0].includes("=")) continue;
      const eqIdx = parts[0].indexOf("=");
      const name = parts[0].slice(0, eqIdx).trim();
      const val = parts[0].slice(eqIdx + 1).trim();
      const isDelete = parts.slice(1).some((attr) => /^max-age\s*=\s*0$/i.test(attr)) || val === "" || val === "a%3A0%3A%7B%7D";
      if (isDelete) {
        cookieMap.delete(name);
      } else {
        cookieMap.set(name, val);
      }
    }
  };

  for (let hop = 0; hop < 5; hop++) {
    const cookieHeader = Array.from(cookieMap.entries()).map(([k, v]) => `${k}=${v}`).join("; ");
    const res = await fetch(currentUrl, {
      redirect: "manual",
      headers: {
        "User-Agent": "Mozilla/5.0 (compatible; mense-unipi-worker/1.0)",
        ...(cookieHeader ? { Cookie: cookieHeader } : {}),
      },
    });
    absorbCookies(res);
    const location = res.headers.get("location");
    if (res.status >= 300 && res.status < 400 && location) {
      currentUrl = new URL(location, currentUrl).toString();
      continue;
    }
    break;
  }

  return Array.from(cookieMap.entries()).map(([k, v]) => `${k}=${v}`).join("; ");
}

async function fetchDsuWeek(dsuBaseUrl, cookieHeader, timestampSec, tipoMenuId) {
  const body = new URLSearchParams({
    timestamp_selezionato: String(timestampSec),
    tipo_menu_id: String(tipoMenuId),
  });
  const res = await fetch(`${dsuBaseUrl}/ajax_tools/get_week`, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      "X-Requested-With": "XMLHttpRequest",
      "User-Agent": "Mozilla/5.0 (compatible; mense-unipi-worker/1.0)",
      ...(cookieHeader ? { Cookie: cookieHeader } : {}),
    },
    body: body.toString(),
  });
  if (!res.ok) return null;
  return res.json();
}

async function runBatchChunked(db, stmts, chunkSize = 250) {
  const results = [];
  for (let i = 0; i < stmts.length; i += chunkSize) {
    const res = await db.batch(stmts.slice(i, i + chunkSize));
    results.push(...res);
  }
  return results;
}

async function ensureMissingDishesBatched(db, aggregated, dishIdByNorm, recipeCodeByNorm, nowMs) {
  const missing = new Map();
  for (const coursesObj of aggregated.values()) {
    for (const dMap of Object.values(coursesObj)) {
      for (const d of dMap.values()) {
        if (!dishIdByNorm.has(d.name_norm) && !missing.has(d.name_norm)) {
          missing.set(d.name_norm, d);
        }
      }
    }
  }
  if (missing.size === 0) return;

  const stmts = [...missing.values()].map((d) =>
    db
      .prepare(
        "INSERT INTO dishes (dsu_piatto_id, name_it, name_norm, recipe_code, updated_at_ms) VALUES (?, ?, ?, ?, ?) " +
          "ON CONFLICT(name_norm) DO UPDATE SET dsu_piatto_id = COALESCE(dishes.dsu_piatto_id, excluded.dsu_piatto_id), " +
          "recipe_code = COALESCE(dishes.recipe_code, excluded.recipe_code), updated_at_ms = excluded.updated_at_ms " +
          "RETURNING dish_id, name_norm"
      )
      .bind(d.dsu_piatto_id, d.name_it, d.name_norm, recipeCodeByNorm.get(d.name_norm) || null, nowMs)
  );
  const res = await runBatchChunked(db, stmts);
  for (const r of res) {
    const row = r && r.results && r.results[0];
    if (row && row.dish_id && row.name_norm) {
      dishIdByNorm.set(row.name_norm, row.dish_id);
    }
  }
}

async function runMenuScrape(env, targetSite = null, targetCanteenId = null) {
  const db = env.DB;
  const startedMs = Date.now();
  const dsuBaseUrl = String(env.DSU_BASE_URL || "https://canteen.dsutoscana.cloud").replace(/\/+$/, "");
  const maxEmptyWeeks = parseInt(env.MAX_EMPTY_WEEKS || "4", 10);
  const { dateIso: todayIso } = getRomeNowParts(new Date(startedMs));
  const startMonday = getMondayIso(todayIso);

  const clauses = ["is_active = 1", "menu_url IS NOT NULL", "TRIM(menu_url) <> ''"];
  const params = [];
  if (targetSite) {
    clauses.push("site_id = ?");
    params.push(targetSite);
  }
  if (targetCanteenId) {
    clauses.push("canteen_id = ?");
    params.push(targetCanteenId);
  }
  const canteensQuery = db.prepare(
    `SELECT canteen_id, site_id, name, menu_url, tipo_menu_id FROM canteens WHERE ${clauses.join(" AND ")} ORDER BY site_id, sort_order`
  );
  const { results: canteens } = params.length > 0
    ? await canteensQuery.bind(...params).all()
    : await canteensQuery.all();

  // Aggrega per site_id -> date_iso -> meal_type -> course -> Map(nameNorm -> item)
  const aggregated = new Map();
  const failedSites = new Set();
  const sitesWithData = new Set();
  let errorMsg = null;

  // Ogni mensa ha il proprio tipo_menu_id DSU (es. Pisa: martiri=3, betti=4, cammeo=6).
  // Con targetCanteenId valorizzato, una singola invocazione usa ~15 fetch (ben sotto il limite Free di 50).
  const groups = new Map();
  for (const canteen of canteens || []) {
    const tipoId = canteen.tipo_menu_id || 3;
    const gKey = `${canteen.site_id}|${tipoId}`;
    if (!groups.has(gKey)) {
      groups.set(gKey, {
        site_id: canteen.site_id,
        tipo_menu_id: tipoId,
        primary: canteen,
        canteens: [],
      });
    }
    groups.get(gKey).canteens.push(canteen);
  }

  for (const group of groups.values()) {
    const primary = group.primary;
    try {
      const cookie = await initDsuSession(primary.menu_url);
      let currentMonday = startMonday;
      let emptyStreak = 0;

      for (let w = 0; w < 24; w++) {
        const [y, m, d] = currentMonday.split("-").map((x) => parseInt(x, 10));
        const tsSec = Math.floor(Date.UTC(y, m - 1, d, 12, 0, 0) / 1000);
        const data = await fetchDsuWeek(dsuBaseUrl, cookie, tsSec, group.tipo_menu_id);

        let weekHasData = false;
        if (data && data.status === "success" && data.visualizzazione_settimanale) {
          const parsed = parseMenuHtml(data.visualizzazione_settimanale, dsuBaseUrl);
          for (const [mealType, daysObj] of Object.entries(parsed)) {
            if (mealType !== "Pranzo" && mealType !== "Cena") continue;
            for (const [dayLabel, coursesObj] of Object.entries(daysObj)) {
              const firstWord = normName(dayLabel.split(/\s+/)[0]).toLowerCase();
              const offset = DAY_OFFSETS[firstWord];
              if (offset === undefined) continue;
              const dateIso = addDaysIso(currentMonday, offset);
              if (dateIso < todayIso) continue;

              for (const [courseKey, dishes] of Object.entries(coursesObj)) {
                if (!Array.isArray(dishes) || dishes.length === 0) continue;
                weekHasData = true;
                const dayKey = `${group.site_id}|${dateIso}|${mealType}`;
                sitesWithData.add(group.site_id);
                if (!aggregated.has(dayKey)) aggregated.set(dayKey, {});
                const coursesMap = aggregated.get(dayKey);
                if (!coursesMap[courseKey]) coursesMap[courseKey] = new Map();
                const dMap = coursesMap[courseKey];

                for (const dish of dishes) {
                  const nNorm = normName(dish.name);
                  if (!nNorm) continue;
                  if (!dMap.has(nNorm)) {
                    dMap.set(nNorm, {
                      name_it: dish.name.trim().toUpperCase(),
                      name_norm: nNorm,
                      path: dish.path || null,
                      dsu_piatto_id: extractDsuPiattoId(dish.path),
                      available_at: new Set(),
                      canteen_ids: new Set(),
                    });
                  }
                  const entry = dMap.get(nNorm);
                  for (const c of group.canteens) {
                    entry.available_at.add(c.name);
                    entry.canteen_ids.add(c.canteen_id);
                  }
                  if (!entry.path && dish.path) entry.path = dish.path;
                  if (!entry.dsu_piatto_id && dish.path) entry.dsu_piatto_id = extractDsuPiattoId(dish.path);
                }
              }
            }
          }
        }

        if (weekHasData) {
          emptyStreak = 0;
        } else {
          if (data && JSON.stringify(data.errors || "").includes("NOSEASON")) break;
          emptyStreak++;
          if (emptyStreak >= maxEmptyWeeks) break;
        }
        currentMonday = addDaysIso(currentMonday, 7);
      }
    } catch (e) {
      failedSites.add(group.site_id);
      errorMsg = errorMsg ? `${errorMsg}; ${primary.canteen_id}: ${e.message}` : `${primary.canteen_id}: ${e.message}`;
    }
  }

  // Precarica in un solo batch (1 subrequest) giorni esistenti, piatti, ricette e menu_items futuri
  const [existingDaysRes, existingDishesRes, existingRecipesRes, existingItemsRes] = await db.batch([
    db.prepare("SELECT menu_day_id, site_id, date_iso, meal_type, content_hash FROM menu_days WHERE date_iso >= ?").bind(todayIso),
    db.prepare("SELECT dish_id, name_norm FROM dishes"),
    db.prepare("SELECT recipe_code, name_norm FROM recipes WHERE recipe_kind = 'dish'"),
    db
      .prepare(
        "SELECT mi.menu_item_id, mi.menu_day_id, mi.course_key, mi.dish_id " +
          "FROM menu_items mi JOIN menu_days md ON md.menu_day_id = mi.menu_day_id WHERE md.date_iso >= ?"
      )
      .bind(todayIso),
  ]);
  const existingDays = existingDaysRes.results || [];
  const existingMap = new Map(
    existingDays.map((r) => [`${r.site_id}|${r.date_iso}|${r.meal_type}`, r])
  );
  const dishIdByNorm = new Map((existingDishesRes.results || []).map((r) => [r.name_norm, r.dish_id]));
  const recipeCodeByNorm = new Map((existingRecipesRes.results || []).map((r) => [r.name_norm, r.recipe_code]));
  const existingItemIdByKey = new Map(
    (existingItemsRes.results || []).map((r) => [`${r.menu_day_id}|${r.course_key}|${r.dish_id}`, r.menu_item_id])
  );

  let daysChecked = 0;
  let daysUpdated = 0;
  let dishesSeen = 0;
  const nowMs = Date.now();

  // Modalità singola mensa: aggiorna SOLO i collegamenti menu_item_canteens di targetCanteenId
  // usando db.batch() per restare ampiamente sotto il limite Free di 50 subrequest.
  if (targetCanteenId) {
    if (errorMsg || aggregated.size === 0) {
      const finishedMs = Date.now();
      const status = errorMsg ? "error" : "success";
      await db
        .prepare(
          "INSERT INTO scrape_runs (job_type, site_id, started_at_ms, finished_at_ms, duration_ms, days_checked, days_updated, dishes_seen, status, error_message) " +
            "VALUES ('menu', ?, ?, ?, ?, ?, 0, ?, ?, ?)"
        )
        .bind(targetSite || targetCanteenId, startedMs, finishedMs, finishedMs - startedMs, daysChecked, dishesSeen, status, errorMsg)
        .run();
      return { ok: status !== "error", status, canteen_id: targetCanteenId, days_checked: daysChecked, days_updated: 0, dishes_seen: dishesSeen, error: errorMsg };
    }

    await ensureMissingDishesBatched(db, aggregated, dishIdByNorm, recipeCodeByNorm, nowMs);

    // 1 batch upsert per tutti i menu_days della mensa
    const dayKeys = [...aggregated.keys()];
    const dayUpsertStmts = dayKeys.map((dayKey) => {
      const [siteId, dateIso, mealType] = dayKey.split("|");
      return db
        .prepare(
          "INSERT INTO menu_days (site_id, date_iso, meal_type, content_hash, updated_at_ms) VALUES (?, ?, ?, ?, ?) " +
            "ON CONFLICT(site_id, date_iso, meal_type) DO UPDATE SET updated_at_ms = excluded.updated_at_ms " +
            "RETURNING menu_day_id"
        )
        .bind(siteId, dateIso, mealType, `single:${targetCanteenId}:${nowMs}`, nowMs);
    });
    const dayUpsertRes = await runBatchChunked(db, dayUpsertStmts);
    const menuDayIdByKey = new Map();
    for (let i = 0; i < dayKeys.length; i++) {
      const row = dayUpsertRes[i] && dayUpsertRes[i].results && dayUpsertRes[i].results[0];
      if (row && row.menu_day_id) menuDayIdByKey.set(dayKeys[i], row.menu_day_id);
    }

    // 1 batch insert solo per i menu_items mancanti
    const missingItemSpecs = [];
    const seenMissingItemKeys = new Set();
    const linkItemIds = new Set();
    for (const [dayKey, coursesObj] of aggregated.entries()) {
      daysChecked++;
      const menuDayId = menuDayIdByKey.get(dayKey);
      if (!menuDayId) continue;
      for (const [cat, dMap] of Object.entries(coursesObj)) {
        const cOrder = COURSE_ORDER[cat] || 99;
        for (const d of dMap.values()) {
          dishesSeen++;
          const dishId = dishIdByNorm.get(d.name_norm);
          if (!dishId) continue;
          const itemKey = `${menuDayId}|${cat}|${dishId}`;
          const existingMiId = existingItemIdByKey.get(itemKey);
          if (existingMiId) {
            linkItemIds.add(existingMiId);
          } else if (!seenMissingItemKeys.has(itemKey)) {
            seenMissingItemKeys.add(itemKey);
            missingItemSpecs.push({ menuDayId, cat, cOrder, dishId, path: d.path, itemKey });
          }
        }
      }
      daysUpdated++;
    }

    if (missingItemSpecs.length > 0) {
      const miInsertStmts = missingItemSpecs.map((spec) =>
        db
          .prepare(
            "INSERT INTO menu_items (menu_day_id, course_key, course_order, dish_id, dsu_link_path) VALUES (?, ?, ?, ?, ?) " +
              "RETURNING menu_item_id"
          )
          .bind(spec.menuDayId, spec.cat, spec.cOrder, spec.dishId, spec.path)
      );
      const miInsertRes = await runBatchChunked(db, miInsertStmts);
      for (let i = 0; i < missingItemSpecs.length; i++) {
        const row = miInsertRes[i] && miInsertRes[i].results && miInsertRes[i].results[0];
        if (row && row.menu_item_id) {
          existingItemIdByKey.set(missingItemSpecs[i].itemKey, row.menu_item_id);
          linkItemIds.add(row.menu_item_id);
        }
      }
    }

    // 1 batch finale: reset link mensa + reinserimento link + pulizia orfani + bootstrap_version + scrape_runs
    const finishedMs = Date.now();
    const finalStmts = [
      db
        .prepare(
          "DELETE FROM menu_item_canteens WHERE canteen_id = ? AND menu_item_id IN (" +
            "SELECT mi.menu_item_id FROM menu_items mi JOIN menu_days md ON md.menu_day_id = mi.menu_day_id WHERE md.date_iso >= ?" +
            ")"
        )
        .bind(targetCanteenId, todayIso),
      ...[...linkItemIds].map((miId) =>
        db
          .prepare("INSERT OR IGNORE INTO menu_item_canteens (menu_item_id, canteen_id) VALUES (?, ?)")
          .bind(miId, targetCanteenId)
      ),
      db
        .prepare(
          "DELETE FROM menu_items WHERE menu_day_id IN (SELECT menu_day_id FROM menu_days WHERE date_iso >= ?) " +
            "AND NOT EXISTS (SELECT 1 FROM menu_item_canteens mic WHERE mic.menu_item_id = menu_items.menu_item_id)"
        )
        .bind(todayIso),
      db
        .prepare(
          "DELETE FROM menu_days WHERE date_iso >= ? " +
            "AND NOT EXISTS (SELECT 1 FROM menu_items mi WHERE mi.menu_day_id = menu_days.menu_day_id)"
        )
        .bind(todayIso),
      db
        .prepare("INSERT OR REPLACE INTO dataset_meta (key, value, updated_at_ms) VALUES ('bootstrap_version', ?, ?)")
        .bind(String(nowMs), nowMs),
      db
        .prepare(
          "INSERT INTO scrape_runs (job_type, site_id, started_at_ms, finished_at_ms, duration_ms, days_checked, days_updated, dishes_seen, status, error_message) " +
            "VALUES ('menu', ?, ?, ?, ?, ?, ?, ?, 'success', NULL)"
        )
        .bind(`${targetSite || "unipi"}:${targetCanteenId}`, startedMs, finishedMs, finishedMs - startedMs, daysChecked, daysUpdated, dishesSeen),
    ];
    await runBatchChunked(db, finalStmts);
    return { ok: true, status: "success", canteen_id: targetCanteenId, days_checked: daysChecked, days_updated: daysUpdated, dishes_seen: dishesSeen, error: null };
  }

  // Modalità intero sito: batching completo anche per content_hash cambiati
  const changedDays = [];
  for (const [dayKey, coursesObj] of aggregated.entries()) {
    daysChecked++;
    const [siteId, dateIso, mealType] = dayKey.split("|");
    const mealDataForHash = {};
    for (const [cat, dMap] of Object.entries(coursesObj)) {
      mealDataForHash[cat] = [...dMap.values()].map((d) => {
        dishesSeen++;
        return { name: d.name_it, path: d.path, available_at: [...d.available_at] };
      });
    }
    const newHash = await computeMealHash(mealDataForHash);
    const prev = existingMap.get(dayKey);
    if (prev && prev.content_hash === newHash) continue;
    changedDays.push({ dayKey, siteId, dateIso, mealType, newHash, coursesObj });
  }

  if (changedDays.length > 0) {
    await ensureMissingDishesBatched(db, aggregated, dishIdByNorm, recipeCodeByNorm, nowMs);

    const dayUpsertRes = await runBatchChunked(
      db,
      changedDays.map((cd) =>
        db
          .prepare(
            "INSERT INTO menu_days (site_id, date_iso, meal_type, content_hash, updated_at_ms) VALUES (?, ?, ?, ?, ?) " +
              "ON CONFLICT(site_id, date_iso, meal_type) DO UPDATE SET content_hash = excluded.content_hash, updated_at_ms = excluded.updated_at_ms " +
              "RETURNING menu_day_id"
          )
          .bind(cd.siteId, cd.dateIso, cd.mealType, cd.newHash, nowMs)
      )
    );

    const deleteItemStmts = [];
    const miInsertSpecs = [];
    for (let i = 0; i < changedDays.length; i++) {
      const row = dayUpsertRes[i] && dayUpsertRes[i].results && dayUpsertRes[i].results[0];
      if (!row || !row.menu_day_id) continue;
      const menuDayId = row.menu_day_id;
      deleteItemStmts.push(db.prepare("DELETE FROM menu_items WHERE menu_day_id = ?").bind(menuDayId));
      for (const [cat, dMap] of Object.entries(changedDays[i].coursesObj)) {
        const cOrder = COURSE_ORDER[cat] || 99;
        for (const d of dMap.values()) {
          const dishId = dishIdByNorm.get(d.name_norm);
          if (!dishId) continue;
          miInsertSpecs.push({ menuDayId, cat, cOrder, dishId, path: d.path, canteenIds: [...d.canteen_ids] });
        }
      }
      daysUpdated++;
    }
    if (deleteItemStmts.length > 0) await runBatchChunked(db, deleteItemStmts);

    if (miInsertSpecs.length > 0) {
      const miInsertRes = await runBatchChunked(
        db,
        miInsertSpecs.map((spec) =>
          db
            .prepare(
              "INSERT INTO menu_items (menu_day_id, course_key, course_order, dish_id, dsu_link_path) VALUES (?, ?, ?, ?, ?) RETURNING menu_item_id"
            )
            .bind(spec.menuDayId, spec.cat, spec.cOrder, spec.dishId, spec.path)
        )
      );
      const linkStmts = [];
      for (let i = 0; i < miInsertSpecs.length; i++) {
        const row = miInsertRes[i] && miInsertRes[i].results && miInsertRes[i].results[0];
        if (!row || !row.menu_item_id) continue;
        for (const cid of miInsertSpecs[i].canteenIds) {
          linkStmts.push(
            db.prepare("INSERT OR IGNORE INTO menu_item_canteens (menu_item_id, canteen_id) VALUES (?, ?)").bind(row.menu_item_id, cid)
          );
        }
      }
      if (linkStmts.length > 0) await runBatchChunked(db, linkStmts);
    }
  }

  // Rimuove eventuali menu_days futuri obsoleti + aggiorna dataset_meta e scrape_runs in 1 batch
  const cleanupStmts = [];
  for (const prev of existingDays) {
    if (targetSite && prev.site_id !== targetSite) continue;
    if (failedSites.has(prev.site_id) || !sitesWithData.has(prev.site_id)) continue;
    const prevKey = `${prev.site_id}|${prev.date_iso}|${prev.meal_type}`;
    if (!aggregated.has(prevKey)) {
      cleanupStmts.push(db.prepare("DELETE FROM menu_items WHERE menu_day_id = ?").bind(prev.menu_day_id));
      cleanupStmts.push(db.prepare("DELETE FROM menu_days WHERE menu_day_id = ?").bind(prev.menu_day_id));
      daysUpdated++;
    }
  }
  if (daysUpdated > 0) {
    cleanupStmts.push(
      db.prepare("INSERT OR REPLACE INTO dataset_meta (key, value, updated_at_ms) VALUES ('bootstrap_version', ?, ?)").bind(String(nowMs), nowMs)
    );
  }
  const finishedMs = Date.now();
  const status = errorMsg ? (daysChecked > 0 ? "partial" : "error") : "success";
  cleanupStmts.push(
    db
      .prepare(
        "INSERT INTO scrape_runs (job_type, site_id, started_at_ms, finished_at_ms, duration_ms, days_checked, days_updated, dishes_seen, status, error_message) " +
          "VALUES ('menu', ?, ?, ?, ?, ?, ?, ?, ?, ?)"
      )
      .bind(targetSite, startedMs, finishedMs, finishedMs - startedMs, daysChecked, daysUpdated, dishesSeen, status, errorMsg)
  );
  await runBatchChunked(db, cleanupStmts);

  return { ok: status !== "error", status, days_checked: daysChecked, days_updated: daysUpdated, dishes_seen: dishesSeen, error: errorMsg };
}

// ============================================================================
// QUERY BUILDER PER API (BOOTSTRAP, MENU, DISH, CANTEENS, RATES, SHORTCUTS)
// ============================================================================

async function loadCanteensPayload(db, siteId = "unipi", lang = DEFAULT_LANG) {
  const [{ results: cRows }, { results: hRows }, trMap] = await Promise.all([
    db
      .prepare(
        "SELECT canteen_id, site_id, name, short_name, lat, lon, seats, services_json, website_url, menu_url " +
          "FROM canteens WHERE is_active = 1 AND site_id = ? AND menu_url IS NOT NULL AND TRIM(menu_url) <> '' " +
          "ORDER BY sort_order"
      )
      .bind(siteId)
      .all(),
    db
      .prepare(
        "SELECT ch.canteen_id, ch.service_type, ch.weekday, ch.opens_at, ch.closes_at " +
          "FROM canteen_hours ch JOIN canteens c ON c.canteen_id = ch.canteen_id " +
          "WHERE c.site_id = ? AND c.is_active = 1 AND c.menu_url IS NOT NULL AND TRIM(c.menu_url) <> '' " +
          "ORDER BY ch.canteen_id, ch.service_type, ch.weekday, ch.slot_order"
      )
      .bind(siteId)
      .all(),
    loadTranslationsMap(db, lang, ["canteen"]),
  ]);

  const hoursByCanteen = new Map();
  for (const h of hRows || []) {
    if (!hoursByCanteen.has(h.canteen_id)) hoursByCanteen.set(h.canteen_id, {});
    const svcMap = hoursByCanteen.get(h.canteen_id);
    if (!svcMap[h.service_type]) svcMap[h.service_type] = {};
    const wdKey = String(h.weekday);
    if (!svcMap[h.service_type][wdKey]) svcMap[h.service_type][wdKey] = [];
    svcMap[h.service_type][wdKey].push(`${h.opens_at}-${h.closes_at}`);
  }

  return (cRows || []).map((c) => ({
    id: c.canteen_id,
    name: lang === BASE_DB_LANG ? c.name : trValue(trMap, "canteen", c.canteen_id, "name", c.name),
    coordinates: { lat: c.lat, lon: c.lon },
    seats: c.seats,
    services: JSON.parse(c.services_json || "[]"),
    website: c.website_url,
    today_menu_url: c.menu_url,
    opening_hours: hoursByCanteen.get(c.canteen_id) || {},
  }));
}

async function loadFestePayload(db, siteId, lang = DEFAULT_LANG) {
  const [{ results }, trMap, trEnMap] = await Promise.all([
    db
      .prepare(
        "SELECT cl.canteen_id, cl.start_date, cl.end_date, cl.status, cl.note_it " +
          "FROM closures cl JOIN canteens c ON c.canteen_id = cl.canteen_id " +
          "WHERE c.site_id = ? AND c.is_active = 1 AND c.menu_url IS NOT NULL AND TRIM(c.menu_url) <> '' " +
          "ORDER BY cl.canteen_id, cl.start_date"
      )
      .bind(siteId)
      .all(),
    loadTranslationsMap(db, lang, ["closure"]),
    loadTranslationsMap(db, "en", ["closure"]),
  ]);
  const out = {};
  for (const r of results || []) {
    if (!out[r.canteen_id]) out[r.canteen_id] = [];
    const clKey = `${r.canteen_id}:${r.start_date}:${r.end_date}`;
    const noteEn = trValue(trEnMap, "closure", clKey, "note", "");
    const note = lang === BASE_DB_LANG
      ? (r.note_it || "")
      : trValue(trMap, "closure", clKey, "note", noteEn || r.note_it || "");
    out[r.canteen_id].push({
      start_date: r.start_date,
      end_date: r.end_date,
      status: r.status,
      note,
      note_it: r.note_it || "",
      note_en: noteEn,
    });
  }
  return out;
}

async function loadMenuPayload(db, siteId, fromDate, toDate = null, dsuBaseUrl = "https://canteen.dsutoscana.cloud") {
  const params = [siteId, fromDate];
  let rangeClause = "AND md.date_iso >= ?";
  if (toDate) {
    rangeClause += " AND md.date_iso <= ?";
    params.push(toDate);
  }
  const { results } = await db
    .prepare(
      `SELECT md.date_iso, md.meal_type, mi.course_key, d.name_it, d.dsu_piatto_id, d.recipe_code, mi.dsu_link_path,
              GROUP_CONCAT(c.name, '||') AS canteen_names
       FROM menu_days md
       JOIN menu_items mi ON mi.menu_day_id = md.menu_day_id
       JOIN dishes d ON d.dish_id = mi.dish_id
       LEFT JOIN menu_item_canteens mic ON mic.menu_item_id = mi.menu_item_id
       LEFT JOIN canteens c ON c.canteen_id = mic.canteen_id
       WHERE md.site_id = ? ${rangeClause}
       GROUP BY mi.menu_item_id
       ORDER BY md.date_iso, md.meal_type, mi.course_order, d.name_it`
    )
    .bind(...params)
    .all();

  const menu = {};
  for (const r of results || []) {
    if (!menu[r.date_iso]) menu[r.date_iso] = { date: r.date_iso };
    if (!menu[r.date_iso][r.meal_type]) menu[r.date_iso][r.meal_type] = {};
    if (!menu[r.date_iso][r.meal_type][r.course_key]) menu[r.date_iso][r.meal_type][r.course_key] = [];
    menu[r.date_iso][r.meal_type][r.course_key].push({
      name: r.name_it,
      dsu_piatto_id: r.dsu_piatto_id,
      recipe_code: r.recipe_code,
      link: buildDsuLink(r.dsu_link_path, dsuBaseUrl),
      available_at: r.canteen_names ? r.canteen_names.split("||").sort() : [],
    });
  }
  return menu;
}

async function loadRatesPayload(db, lang = DEFAULT_LANG) {
  const [{ results: rateRows }, { results: comboRows }, trMap] = await Promise.all([
    db.prepare("SELECT * FROM rates ORDER BY sort_order, rate_id").all(),
    db.prepare("SELECT combo_key, description_it FROM meal_combinations").all(),
    loadTranslationsMap(db, lang, ["rate", "meal_combination"]),
  ]);
  const rates = (rateRows || []).map((r) => {
    const rateKey = buildRateTranslationKey(r);
    const label = lang === BASE_DB_LANG
      ? r.label_it
      : trValue(trMap, "rate", rateKey, "label", r.label_it);
    return {
      rate_key: rateKey,
      min_isee: r.min_isee,
      max_isee: r.max_isee,
      scholarship: Boolean(r.is_scholarship),
      pasto_completo: r.pasto_completo,
      pasto_ridotto_a: r.pasto_ridotto_a,
      pasto_ridotto_b: r.pasto_ridotto_b,
      pasto_ridotto_c: r.pasto_ridotto_c,
      label,
      original_label: label,
    };
  });
  const combinations = {};
  for (const c of comboRows || []) {
    combinations[c.combo_key] = lang === BASE_DB_LANG
      ? c.description_it
      : trValue(trMap, "meal_combination", c.combo_key, "description", c.description_it);
  }
  return { rates, combinations };
}

async function loadIngredientsPayload(db, menu) {
  const neededRecipes = new Set();
  for (const dayMenu of Object.values(menu || {})) {
    if (!dayMenu || typeof dayMenu !== "object") continue;
    for (const meal of ["Pranzo", "Cena"]) {
      const mealObj = dayMenu[meal];
      if (!mealObj || typeof mealObj !== "object") continue;
      for (const dishes of Object.values(mealObj)) {
        if (!Array.isArray(dishes)) continue;
        for (const d of dishes) {
          if (d && typeof d === "object" && d.recipe_code) {
            neededRecipes.add(String(d.recipe_code).toUpperCase());
          }
        }
      }
    }
  }
  if (neededRecipes.size === 0) {
    return { ingredients_catalog: {}, recipe_ingredients: {} };
  }

  const [{ results: compRows }, { results: ingRows }] = await Promise.all([
    db.prepare("SELECT recipe_code, component_type, sub_recipe_code, ingredient_code FROM recipe_components").all(),
    db.prepare("SELECT ingredient_code, display_name_it, has_allergen, has_datasheet FROM ingredients").all(),
  ]);

  const byRecipe = new Map();
  for (const rc of compRows || []) {
    const code = String(rc.recipe_code || "").toUpperCase();
    if (!code) continue;
    if (!byRecipe.has(code)) byRecipe.set(code, []);
    byRecipe.get(code).push(rc);
  }

  const ingByCode = new Map();
  for (const ing of ingRows || []) {
    if (!ing.ingredient_code) continue;
    const code = String(ing.ingredient_code);
    const label = String(ing.display_name_it || code);
    ingByCode.set(code, {
      it: label,
      en: label,
      a: ing.has_allergen ? 1 : 0,
      d: ing.has_datasheet ? 1 : 0,
    });
  }

  const explode = (rootCode) => {
    const found = new Set();
    const visited = new Set([rootCode]);
    const stack = [{ code: rootCode, depth: 0 }];
    while (stack.length > 0) {
      const { code, depth } = stack.pop();
      const children = byRecipe.get(code) || [];
      for (const ch of children) {
        if (ch.component_type === "ingredient" && ch.ingredient_code) {
          const ic = String(ch.ingredient_code);
          if (ingByCode.has(ic)) found.add(ic);
        } else if (ch.component_type === "sub_recipe" && ch.sub_recipe_code && depth < 4) {
          const sub = String(ch.sub_recipe_code).toUpperCase();
          if (!visited.has(sub)) {
            visited.add(sub);
            stack.push({ code: sub, depth: depth + 1 });
          }
        }
      }
    }
    return Array.from(found).sort((a, b) => {
      const na = ingByCode.get(a).it;
      const nb = ingByCode.get(b).it;
      return na.localeCompare(nb, "it");
    });
  };

  const recipe_ingredients = {};
  const ingredients_catalog = {};
  for (const rCode of neededRecipes) {
    const list = explode(rCode);
    if (list.length > 0) {
      recipe_ingredients[rCode] = list;
      for (const ic of list) {
        if (!(ic in ingredients_catalog)) {
          ingredients_catalog[ic] = ingByCode.get(ic);
        }
      }
    }
  }
  return { ingredients_catalog, recipe_ingredients };
}

async function handleDishLookup(db, identifier, lang) {
  const raw = decodeURIComponent(identifier).trim();
  const isRecipeCode = /^(PTO|STO)\d{5}$/i.test(raw);
  const isNum = /^\d+$/.test(raw);

  let dish = null;
  let recipe = null;
  if (isRecipeCode) {
    recipe = await db
      .prepare("SELECT * FROM recipes WHERE recipe_code = ?")
      .bind(raw.toUpperCase())
      .first();
    if (recipe) {
      dish = await db.prepare("SELECT * FROM dishes WHERE recipe_code = ? LIMIT 1").bind(recipe.recipe_code).first();
    }
  } else if (isNum) {
    dish = await db
      .prepare("SELECT * FROM dishes WHERE dsu_piatto_id = ? OR dish_id = ? LIMIT 1")
      .bind(parseInt(raw, 10), parseInt(raw, 10))
      .first();
    if (dish && dish.recipe_code) {
      recipe = await db.prepare("SELECT * FROM recipes WHERE recipe_code = ?").bind(dish.recipe_code).first();
    }
  } else {
    dish = await db.prepare("SELECT * FROM dishes WHERE name_norm = ? LIMIT 1").bind(normName(raw)).first();
    if (dish && dish.recipe_code) {
      recipe = await db.prepare("SELECT * FROM recipes WHERE recipe_code = ?").bind(dish.recipe_code).first();
    }
  }

  if (!dish && !recipe) {
    return { ok: false, error: "dish_not_found" };
  }

  const recipeCode = recipe ? recipe.recipe_code : null;
  let ingredients = [];
  if (recipeCode) {
    const { results: ingRows } = await db
      .prepare(
        `WITH RECURSIVE tree(code, depth) AS (
           SELECT ?, 0
           UNION ALL
           SELECT rc.sub_recipe_code, t.depth + 1
           FROM tree t
           JOIN recipe_components rc ON rc.recipe_code = t.code
           WHERE rc.component_type = 'sub_recipe' AND t.depth < 4
         )
         SELECT DISTINCT i.ingredient_code, i.display_name_it,
                         i.has_allergen, i.has_datasheet, i.allergen_tags_json
         FROM tree t
         JOIN recipe_components rc ON rc.recipe_code = t.code AND rc.component_type = 'ingredient'
         JOIN ingredients i ON i.ingredient_code = rc.ingredient_code
         ORDER BY i.display_name_it`
      )
      .bind(recipeCode)
      .all();

    ingredients = (ingRows || []).map((i) => ({
      code: i.ingredient_code,
      name: i.display_name_it,
      has_allergen: Boolean(i.has_allergen),
      has_datasheet: Boolean(i.has_datasheet),
      allergen_tags: JSON.parse(i.allergen_tags_json || "[]"),
    }));
  }

  const baseName = (dish && dish.name_it) || (recipe && recipe.name_it) || raw;
  return {
    ok: true,
    dish: {
      dish_id: dish ? dish.dish_id : null,
      dsu_piatto_id: dish ? dish.dsu_piatto_id : null,
      recipe_code: recipeCode,
      name_it: baseName,
      name: baseName,
      has_allergen: recipe ? Boolean(recipe.has_allergen) : null,
      has_datasheet: recipe ? Boolean(recipe.has_datasheet) : null,
      allergen_tags: recipe ? JSON.parse(recipe.allergen_tags_json || "[]") : [],
      ingredients,
    },
    disclaimer: DISCLAIMERS[lang] || DISCLAIMERS.it,
  };
}

// ============================================================================
// GITHUB WORKFLOW DISPATCH & INSTAGRAM PUBLISH (BRANCH ORFANO 'posts')
// ============================================================================

async function triggerGithubWorkflow(env, workflowFile, inputs = {}) {
  if (!env.GITHUB_TOKEN) {
    throw new Error("GITHUB_TOKEN non configurato nei secrets del Worker");
  }
  const owner = env.GITHUB_OWNER || "plumkewe";
  const repo = env.GITHUB_REPO || "mense-unipi-bot";
  const branch = env.GITHUB_CODE_BRANCH || "main";
  const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflowFile}/dispatches`;
  const res = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "mense-unipi-worker",
    },
    body: JSON.stringify({ ref: branch, inputs }),
  });
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(`GitHub API ${res.status}: ${txt}`);
  }
}

async function buildInstagramCaptionFromDb(db, dateIso, canteenId, hasPranzo, hasCena) {
  const [y, m, d] = dateIso.split("-");
  const dateIt = `${d}.${m}.${y}`;
  const canteenRow = await db
    .prepare("SELECT site_id, name FROM canteens WHERE canteen_id = ?")
    .bind(canteenId)
    .first();
  const siteId = (canteenRow && canteenRow.site_id) || "unipi";
  const canteenName = (canteenRow && canteenRow.name) || `Mensa ${canteenId.charAt(0).toUpperCase() + canteenId.slice(1)}`;
  const courseOrder = [
    ["Primi Piatti", "Primi"],
    ["Secondi Piatti", "Secondi"],
    ["Contorni", "Contorni"],
  ];

  const menu = await loadMenuPayload(db, siteId, dateIso, dateIso);
  const dayData = menu[dateIso] || {};

  function getCourses(mealName) {
    const mealData = dayData[mealName] || {};
    const out = [];
    for (const [courseKey, courseLabel] of courseOrder) {
      const dishes = Array.isArray(mealData[courseKey]) ? mealData[courseKey] : [];
      const names = dishes
        .filter((item) => !item.available_at || item.available_at.length === 0 || item.available_at.includes(canteenName))
        .map((item) => {
          const raw = String(item.name || "").trim();
          return raw ? raw.charAt(0).toUpperCase() + raw.slice(1).toLowerCase() : "";
        })
        .filter(Boolean);
      if (names.length > 0) out.push([courseLabel, names]);
    }
    return out;
  }

  function formatMealBlock(label, courses) {
    const block = [label];
    for (const [courseLabel, names] of courses) {
      block.push(`${courseLabel}:`);
      for (const name of names) block.push(`  ${name}`);
    }
    return block.join("\n");
  }

  const pranzoCourses = hasPranzo ? getCourses("Pranzo") : [];
  const cenaCourses = hasCena ? getCourses("Cena") : [];

  const lines = [`${canteenName} - ${dateIt}`, ""];
  if (hasPranzo && hasCena) {
    lines.push("Fai swipe per vedere il menu della cena.");
  } else if (hasPranzo) {
    lines.push("Oggi solo pranzo disponibile.");
  } else if (hasCena) {
    lines.push("Oggi solo cena disponibile.");
  }
  lines.push("");

  if (pranzoCourses.length > 0) {
    lines.push(formatMealBlock("A pranzo:", pranzoCourses), "");
  }
  if (cenaCourses.length > 0) {
    lines.push(formatMealBlock("A cena:", cenaCourses), "");
  }

  lines.push("Buon appetito!", "", `#doveunipi #cibounipibot #mensa #universita #${canteenId}`);
  return lines.join("\n").slice(0, 2200);
}

export async function getCanteenClosureStatus(db, canteenId, dateIso) {
  if (!db || !canteenId || !dateIso) return "normal";
  const row = await db
    .prepare(
      "SELECT status FROM closures WHERE canteen_id = ? AND start_date <= ? AND end_date >= ? " +
        "ORDER BY CASE WHEN status = 'closed' THEN 0 ELSE 1 END, start_date DESC LIMIT 1"
    )
    .bind(canteenId, dateIso, dateIso)
    .first();
  return row?.status ? String(row.status).toLowerCase() : "normal";
}

async function publishInstagramFromPostsBranch(env, forceDateIso = null) {
  if (!env.IG_ACCESS_TOKEN || !env.IG_USER_ID) {
    return { ok: false, skipped: true, reason: "IG_ACCESS_TOKEN / IG_USER_ID non configurati" };
  }
  const db = env.DB;
  const dateIso = forceDateIso || getRomeNowParts().dateIso;
  const canteenId = env.IG_CANTEEN_ID || "martiri";
  const closureStatus = await getCanteenClosureStatus(db, canteenId, dateIso);
  if (closureStatus === "closed") {
    return { ok: true, skipped: true, reason: "canteen_closed", date: dateIso, canteen_id: canteenId };
  }
  const existing = await db
    .prepare("SELECT status, ig_media_id FROM published_posts WHERE date_iso = ? AND canteen_id = ?")
    .bind(dateIso, canteenId)
    .first();
  if (existing && existing.status === "published" && !forceDateIso) {
    return { ok: true, skipped: true, reason: "already_published", ig_media_id: existing.ig_media_id };
  }

  const owner = env.GITHUB_OWNER || "plumkewe";
  const repo = env.GITHUB_REPO || "mense-unipi-bot";
  const postsBranch = env.GITHUB_POSTS_BRANCH || "posts";
  const dateCompact = dateIso.replace(/-/g, "");
  const pranzoUrl = `https://raw.githubusercontent.com/${owner}/${repo}/${postsBranch}/${dateCompact}_pranzo_${canteenId}.jpg`;
  const cenaUrl = `https://raw.githubusercontent.com/${owner}/${repo}/${postsBranch}/${dateCompact}_cena_${canteenId}.jpg`;
  const candidateUrls = [];
  if (closureStatus !== "dinner_only") candidateUrls.push(pranzoUrl);
  if (closureStatus !== "lunch_only") candidateUrls.push(cenaUrl);

  const validUrls = [];
  for (const url of candidateUrls) {
    const head = await fetch(url, { method: "HEAD" });
    if (head.ok) validUrls.push(url);
  }
  if (validUrls.length === 0) {
    return { ok: false, skipped: true, reason: "no_images_found", checked: candidateUrls };
  }

  const hasPranzo = validUrls.includes(pranzoUrl);
  const hasCena = validUrls.includes(cenaUrl);
  const graphBase = "https://graph.facebook.com/v22.0";
  const caption = await buildInstagramCaptionFromDb(db, dateIso, canteenId, hasPranzo, hasCena);

  async function waitForIgContainer(cid, maxAttempts = 10, delayMs = 3000) {
    for (let i = 0; i < maxAttempts; i++) {
      const st = await fetch(
        `${graphBase}/${cid}?fields=status_code,status&access_token=${encodeURIComponent(env.IG_ACCESS_TOKEN)}`
      ).then((x) => x.json());
      if (st.status_code === "FINISHED") return;
      if (st.status_code === "ERROR" || st.status_code === "EXPIRED") {
        throw new Error(`IG container ${cid} failed: ${JSON.stringify(st)}`);
      }
      await new Promise((r) => setTimeout(r, delayMs));
    }
    throw new Error(`IG container ${cid} non pronto dopo ${maxAttempts} tentativi`);
  }

  try {
    let containerId;

    if (validUrls.length === 1) {
      const r = await fetch(`${graphBase}/${env.IG_USER_ID}/media`, {
        method: "POST",
        body: new URLSearchParams({ image_url: validUrls[0], caption, access_token: env.IG_ACCESS_TOKEN }),
      }).then((x) => x.json());
      if (!r.id) throw new Error(`IG container error: ${JSON.stringify(r)}`);
      containerId = r.id;
      await waitForIgContainer(containerId);
    } else {
      const children = [];
      for (const u of validUrls) {
        const r = await fetch(`${graphBase}/${env.IG_USER_ID}/media`, {
          method: "POST",
          body: new URLSearchParams({ image_url: u, is_carousel_item: "true", access_token: env.IG_ACCESS_TOKEN }),
        }).then((x) => x.json());
        if (!r.id) throw new Error(`IG carousel item error: ${JSON.stringify(r)}`);
        await waitForIgContainer(r.id);
        children.push(r.id);
      }
      const r = await fetch(`${graphBase}/${env.IG_USER_ID}/media`, {
        method: "POST",
        body: new URLSearchParams({
          media_type: "CAROUSEL",
          children: children.join(","),
          caption,
          access_token: env.IG_ACCESS_TOKEN,
        }),
      }).then((x) => x.json());
      if (!r.id) throw new Error(`IG carousel error: ${JSON.stringify(r)}`);
      containerId = r.id;
      await waitForIgContainer(containerId);
    }

    const pub = await fetch(`${graphBase}/${env.IG_USER_ID}/media_publish`, {
      method: "POST",
      body: new URLSearchParams({ creation_id: containerId, access_token: env.IG_ACCESS_TOKEN }),
    }).then((x) => x.json());
    if (!pub.id) throw new Error(`IG publish error: ${JSON.stringify(pub)}`);

    await db
      .prepare(
        "INSERT OR REPLACE INTO published_posts (date_iso, canteen_id, status, image_urls_json, ig_media_id, published_at_ms, error_message) " +
          "VALUES (?, ?, 'published', ?, ?, ?, NULL)"
      )
      .bind(dateIso, canteenId, JSON.stringify(validUrls), String(pub.id), Date.now())
      .run();

    return { ok: true, ig_media_id: String(pub.id), urls: validUrls };
  } catch (err) {
    const errMsg = String(err?.message || err).slice(0, 500);
    await db
      .prepare(
        "INSERT OR REPLACE INTO published_posts (date_iso, canteen_id, status, image_urls_json, ig_media_id, published_at_ms, error_message) " +
          "VALUES (?, ?, 'failed', ?, NULL, ?, ?)"
      )
      .bind(dateIso, canteenId, JSON.stringify(validUrls), Date.now(), errMsg)
      .run()
      .catch(() => {});
    throw err;
  }
}

// ============================================================================
// SYNC ANAGRAFICA, ORARI E CHIUSURE DA dove-unipi-bot (ETag + Opzione A)
// ============================================================================

const SERVICE_CODE_LABELS = {
  mensa: "Mensa",
  pizzeria: "Pizzeria",
  prendi_e_vai: "Prendi e vai",
  vegetariani: "Vegetariani",
  gluten_free: "Gluten-free",
  bar: "Bar",
};

function formatServiceLabel(raw) {
  const key = String(raw || "").trim().toLowerCase();
  if (!key) return "";
  if (SERVICE_CODE_LABELS[key]) return SERVICE_CODE_LABELS[key];
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

function mapOverrideToClosure(ov) {
  if (!ov || !ov.start_date || !ov.end_date) return null;
  if (ov.is_closed) {
    return {
      start_date: ov.start_date,
      end_date: ov.end_date,
      status: "closed",
      note_it: ov.note_it || "",
      note_en: ov.note_en || "",
    };
  }
  const intervals = Array.isArray(ov.intervals)
    ? ov.intervals.map((s) => String(s || "").trim()).filter((s) => s.includes("-"))
    : [];
  if (intervals.length === 0) {
    return {
      start_date: ov.start_date,
      end_date: ov.end_date,
      status: "closed",
      note_it: ov.note_it || "",
      note_en: ov.note_en || "",
    };
  }
  let hasLunch = false;
  let hasDinner = false;
  for (const slot of intervals) {
    const opensAt = slot.split("-", 1)[0];
    const hour = parseInt(opensAt.split(":")[0], 10);
    if (!Number.isFinite(hour)) continue;
    if (hour < 16) hasLunch = true;
    else hasDinner = true;
  }
  let status = null;
  if (hasLunch && !hasDinner) status = "lunch_only";
  else if (!hasLunch && hasDinner) status = "dinner_only";
  else return null; // Entrambi pranzo e cena: non compatibile con lo stato legacy closures

  const rangeLabel = intervals.join(", ");
  return {
    start_date: ov.start_date,
    end_date: ov.end_date,
    status,
    note_it: ov.note_it || rangeLabel,
    note_en: ov.note_en || rangeLabel,
  };
}

/**
 * Sincronizza mense UniPi (posizione, posti, servizi, orari e chiusure) da
 * dove-unipi-worker preservando menu_url / tipo_menu_id / dsu_canteen_code / sort_order.
 */
export async function syncPlacesFromDove(env, force = false) {
  const doveService = env.DOVE_SERVICE && typeof env.DOVE_SERVICE.fetch === "function" ? env.DOVE_SERVICE : null;
  const baseUrl = doveService
    ? "https://dove-unipi-worker.internal"
    : String(env.DOVE_WORKER_URL || "").trim().replace(/\/+$/, "");
  const apiKey = String(env.DOVE_MENSE_API_KEY || "").trim();
  if (!baseUrl || !apiKey) {
    return { ok: false, skipped: true, reason: "missing_dove_config" };
  }

  const db = env.DB;
  const startedMs = Date.now();
  const { dateIso: todayIso } = getRomeNowParts(new Date(startedMs));

  const logRun = async (status, updatedCount, errorMessage = null) => {
    const finishedMs = Date.now();
    await db
      .prepare(
        "INSERT INTO scrape_runs " +
          "(job_type, site_id, started_at_ms, finished_at_ms, duration_ms, days_checked, days_updated, dishes_seen, status, error_message) " +
          "VALUES ('dove_sync', 'unipi', ?, ?, ?, 0, ?, 0, ?, ?)"
      )
      .bind(startedMs, finishedMs, finishedMs - startedMs, updatedCount, status, errorMessage)
      .run()
      .catch(() => {});
  };

  try {
    const etagRow = force
      ? null
      : await db.prepare("SELECT value FROM dataset_meta WHERE key = 'dove_places_etag'").first();
    const headers = { Authorization: `Bearer ${apiKey}` };
    if (etagRow?.value) headers["If-None-Match"] = String(etagRow.value);

    const reqUrl = `${baseUrl}/api/places?category=mensa&include=hours,overrides&from_date=${encodeURIComponent(todayIso)}`;
    const resp = doveService
      ? await doveService.fetch(new Request(reqUrl, { method: "GET", headers }))
      : await fetch(reqUrl, { method: "GET", headers });

    if (resp.status === 304) {
      await logRun("success", 0, null);
      return { ok: true, unchanged: true, etag: etagRow?.value || null };
    }
    if (!resp.ok) {
      const msg = `dove-unipi-worker HTTP ${resp.status}`;
      await logRun("error", 0, msg);
      return { ok: false, error: msg };
    }

    const payload = await resp.json();
    const places = payload && payload.ok && Array.isArray(payload.places) ? payload.places : null;
    if (!places || places.length === 0) {
      const msg = "Invalid or empty places payload from dove-unipi-worker";
      await logRun("error", 0, msg);
      return { ok: false, error: msg };
    }

    const nowMs = Date.now();
    const stmts = [
      db.prepare(
        "INSERT INTO sites (site_id, name, is_active) VALUES ('unipi', 'DSU Pisa', 1) " +
          "ON CONFLICT(site_id) DO UPDATE SET name = excluded.name, is_active = 1"
      ),
    ];
    let syncedCount = 0;

    for (let idx = 0; idx < places.length; idx++) {
      const pl = places[idx];
      const canteenId = String(pl?.place_id || "").trim().toLowerCase();
      const name = String(pl?.nome || "").trim();
      if (!canteenId || !name) continue;
      syncedCount++;

      const shortName = name.replace(/^Mensa\s+/i, "").trim() || name;
      const meta = pl.metadata && typeof pl.metadata === "object" ? pl.metadata : {};
      const seats = Number.isFinite(Number(meta.seats)) ? Number(meta.seats) : null;
      const servicesRaw = Array.isArray(meta.services) ? meta.services : [];
      const services = servicesRaw.map(formatServiceLabel).filter(Boolean);
      const lat = pl.lat === null || pl.lat === undefined ? null : Number(pl.lat);
      const lon = pl.lon === null || pl.lon === undefined ? null : Number(pl.lon);

      // Opzione A: ON CONFLICT aggiorna SOLO i campi anagrafici, preservando menu_url / tipo_menu_id / dsu_canteen_code / sort_order.
      stmts.push(
        db
          .prepare(
            "INSERT INTO canteens " +
              "(canteen_id, site_id, name, short_name, lat, lon, seats, services_json, website_url, " +
              "menu_url, tipo_menu_id, dsu_canteen_code, sort_order, is_active, updated_at_ms) " +
              "VALUES (?, 'unipi', ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?, 1, ?) " +
              "ON CONFLICT(canteen_id) DO UPDATE SET " +
              "name = excluded.name, short_name = excluded.short_name, lat = excluded.lat, lon = excluded.lon, " +
              "seats = excluded.seats, services_json = excluded.services_json, website_url = excluded.website_url, " +
              "is_active = 1, updated_at_ms = excluded.updated_at_ms"
          )
          .bind(
            canteenId,
            name,
            shortName,
            Number.isFinite(lat) ? lat : null,
            Number.isFinite(lon) ? lon : null,
            seats,
            JSON.stringify(services),
            pl.website_url || null,
            100 + idx,
            nowMs
          )
      );

      // Orari settimanali (rimpiazzati atomicamente per mensa)
      stmts.push(db.prepare("DELETE FROM canteen_hours WHERE canteen_id = ?").bind(canteenId));
      const ohMap = pl.opening_hours && typeof pl.opening_hours === "object" ? pl.opening_hours : {};
      for (const [svcType, svcData] of Object.entries(ohMap)) {
        const weekly = svcData && typeof svcData.weekly === "object" ? svcData.weekly : {};
        for (const [dayKey, slots] of Object.entries(weekly)) {
          if (!/^[0-6]$/.test(dayKey) || !Array.isArray(slots)) continue;
          const wd = parseInt(dayKey, 10);
          let slotOrder = 0;
          for (const slot of slots) {
            const slotStr = String(slot || "").trim();
            if (!slotStr.includes("-")) continue;
            const [opensAt, closesAt] = slotStr.split("-", 2);
            const hourOpen = parseInt(opensAt.split(":")[0], 10);
            const mealSlot = svcType === "mensa" ? (hourOpen < 16 ? "lunch" : "dinner") : "all";
            stmts.push(
              db
                .prepare(
                  "INSERT OR REPLACE INTO canteen_hours " +
                    "(canteen_id, service_type, weekday, slot_order, opens_at, closes_at, meal_slot) " +
                    "VALUES (?, ?, ?, ?, ?, ?, ?)"
                )
                .bind(canteenId, svcType, wd, slotOrder++, opensAt.trim(), closesAt.trim(), mealSlot)
            );
          }
        }
      }

      // Chiusure / variazioni datate (solo '*' o 'mensa'; 'mensa' vince su '*' a parità di date)
      stmts.push(db.prepare("DELETE FROM closures WHERE canteen_id = ?").bind(canteenId));
      stmts.push(
        db
          .prepare("DELETE FROM translations WHERE entity_type = 'closure' AND entity_id LIKE ?")
          .bind(`${canteenId}:%`)
      );
      const overrides = Array.isArray(pl.schedule_overrides) ? pl.schedule_overrides : [];
      const dedup = new Map();
      for (const ov of overrides) {
        const kind = String(ov?.schedule_kind || "*").trim();
        if (kind !== "*" && kind !== "mensa") continue;
        const mapped = mapOverrideToClosure(ov);
        if (!mapped) continue;
        const dKey = `${mapped.start_date}|${mapped.end_date}`;
        const prev = dedup.get(dKey);
        if (!prev || kind === "mensa") {
          dedup.set(dKey, { ...mapped, kind });
        }
      }
      for (const cl of dedup.values()) {
        stmts.push(
          db
            .prepare(
              "INSERT OR REPLACE INTO closures (canteen_id, start_date, end_date, status, note_it, updated_at_ms) " +
                "VALUES (?, ?, ?, ?, ?, ?)"
            )
            .bind(canteenId, cl.start_date, cl.end_date, cl.status, cl.note_it, nowMs)
        );
        if (cl.note_en && String(cl.note_en).trim()) {
          const clKey = `${canteenId}:${cl.start_date}:${cl.end_date}`;
          const srcHash = (await sha256Hex(String(cl.note_it || ""))).slice(0, 16);
          stmts.push(
            db
              .prepare(
                "INSERT OR REPLACE INTO translations (entity_type, entity_id, field, lang, value_type, value, source_hash, source, updated_at_ms) " +
                  "VALUES ('closure', ?, 'note', 'en', 'text', ?, ?, 'migrated', ?)"
              )
              .bind(clKey, String(cl.note_en).trim(), srcHash, nowMs)
          );
        }
      }
    }

    if (syncedCount === 0) {
      const msg = "No valid mensa entries after filtering dove-unipi-worker payload";
      await logRun("error", 0, msg);
      return { ok: false, error: msg };
    }

    const newEtag = resp.headers.get("ETag") || resp.headers.get("etag") || "";
    if (newEtag) {
      stmts.push(
        db
          .prepare("INSERT OR REPLACE INTO dataset_meta (key, value, updated_at_ms) VALUES ('dove_places_etag', ?, ?)")
          .bind(newEtag, nowMs)
      );
    }
    stmts.push(
      db
        .prepare("INSERT OR REPLACE INTO dataset_meta (key, value, updated_at_ms) VALUES ('bootstrap_version', ?, ?)")
        .bind(String(nowMs), nowMs)
    );

    await runBatchChunked(db, stmts);
    await logRun("success", syncedCount, null);
    return { ok: true, unchanged: false, synced: syncedCount, etag: newEtag || null };
  } catch (err) {
    const msg = String(err?.message || err).slice(0, 500);
    await logRun("error", 0, msg);
    return { ok: false, error: msg };
  }
}

// ============================================================================
// HTTP FETCH & CRON HANDLERS
// ============================================================================

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    const allowedOrigin = getAllowedOrigin(env);
    const reqOrigin = (request.headers.get("Origin") || "").trim();
    const webCors = getCorsHeadersForOrigin(reqOrigin, allowedOrigin);

    if (request.method === "OPTIONS") {
      if (path === "/api/today" && isAllowedWebCaller(request, env)) {
        return new Response(null, { status: 204, headers: webCors });
      }
      return new Response(null, { status: 403 });
    }

    try {
      const db = env.DB;
      const dsuBaseUrl = String(env.DSU_BASE_URL || "https://canteen.dsutoscana.cloud").replace(/\/+$/, "");
      const authed = isAuthorized(request, env);

      // Healthcheck pubblico minimale (dettagli completi solo con BOT_SECRET)
      if (path === "/" || path === "/api/status") {
        if (!authed) {
          return jsonResponse({ ok: true, service: "mense-unipi-worker" });
        }
        const counts = await db.batch([
          db.prepare("SELECT COUNT(*) AS n FROM canteens WHERE is_active = 1"),
          db.prepare("SELECT COUNT(*) AS n FROM menu_days"),
          db.prepare("SELECT COUNT(*) AS n FROM dishes"),
          db.prepare("SELECT COUNT(*) AS n FROM recipes"),
          db.prepare("SELECT COUNT(*) AS n FROM ingredients"),
          db.prepare("SELECT COUNT(*) AS n FROM user_profiles"),
          db.prepare("SELECT value FROM dataset_meta WHERE key = 'bootstrap_version'"),
          db.prepare("SELECT value FROM dataset_meta WHERE key = 'recipe_book_version'"),
        ]);
        const lastRun = await db
          .prepare("SELECT job_type, site_id, finished_at_ms, duration_ms, days_checked, days_updated, status FROM scrape_runs ORDER BY run_id DESC LIMIT 1")
          .first();
        return jsonResponse({
          ok: true,
          service: "mense-unipi-worker",
          bootstrap_version: counts[6]?.results?.[0]?.value || null,
          recipe_book_version: counts[7]?.results?.[0]?.value || null,
          counts: {
            canteens: counts[0]?.results?.[0]?.n || 0,
            menu_days: counts[1]?.results?.[0]?.n || 0,
            dishes: counts[2]?.results?.[0]?.n || 0,
            recipes: counts[3]?.results?.[0]?.n || 0,
            ingredients: counts[4]?.results?.[0]?.n || 0,
            user_profiles: counts[5]?.results?.[0]?.n || 0,
          },
          last_run: lastRun || null,
        });
      }

      // Unico endpoint web: solo menù di OGGI di tutte le mense di Pisa (unipi.lamappa.org o BOT_SECRET)
      if (path === "/api/today" && request.method === "GET") {
        if (!authed && !isAllowedWebCaller(request, env)) {
          return jsonResponse({ ok: false, error: "forbidden" }, 403, webCors);
        }
        const { dateIso: todayIso } = getRomeNowParts();
        const cache = caches.default;
        const cacheKey = new Request(`https://cache.internal/api/today/${todayIso}`, { method: "GET" });
        const cached = await cache.match(cacheKey);
        if (cached) {
          const bodyText = await cached.text();
          return new Response(bodyText, {
            status: 200,
            headers: {
              "Content-Type": "application/json; charset=utf-8",
              "Cache-Control": "public, max-age=300",
              "X-Edge-Cache": "HIT",
              ...webCors,
            },
          });
        }

        const menu = await loadMenuPayload(db, "unipi", todayIso, todayIso, dsuBaseUrl);
        const payload = JSON.stringify({
          ok: true,
          site: "unipi",
          date: todayIso,
          menu: menu[todayIso] || { date: todayIso },
        });
        ctx.waitUntil(
          cache.put(
            cacheKey,
            new Response(payload, {
              status: 200,
              headers: {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "public, max-age=300",
              },
            })
          )
        );
        return new Response(payload, {
          status: 200,
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "public, max-age=300",
            "X-Edge-Cache": "MISS",
            ...webCors,
          },
        });
      }

      // Da qui in poi: TUTTI gli endpoint richiedono BOT_SECRET
      if (!authed) {
        return jsonResponse({ ok: false, error: "unauthorized" }, 401);
      }

      if (path === "/api/bootstrap" && request.method === "GET") {
        const site = url.searchParams.get("site") || "unipi";
        const lang = normalizeRequestedLang(url.searchParams.get("lang"));
        const verRow = await db.prepare("SELECT value FROM dataset_meta WHERE key = 'bootstrap_version'").first();
        const version = verRow ? verRow.value : "0";
        const etag = lang === BASE_DB_LANG ? `"${site}-${version}"` : `"${site}-${lang}-${version}"`;
        const ifNoneMatch = (request.headers.get("If-None-Match") || "").replace(/^W\//i, "").trim();
        if (ifNoneMatch === etag) {
          return new Response(null, {
            status: 304,
            headers: {
              ETag: etag,
              "X-Content-Type-Options": "nosniff",
              "Referrer-Policy": "no-referrer",
            },
          });
        }

        const { dateIso: todayIso } = getRomeNowParts();
        const [canteens, feste, menu, ratesData, translations] = await Promise.all([
          loadCanteensPayload(db, site, lang),
          loadFestePayload(db, site, lang),
          loadMenuPayload(db, site, todayIso, null, dsuBaseUrl),
          loadRatesPayload(db, lang),
          loadCompactTranslationsBundle(db),
        ]);
        return jsonResponse(
          {
            ok: true,
            version,
            site,
            lang,
            menu,
            canteens,
            feste,
            rates: ratesData.rates,
            combinations: ratesData.combinations,
            translations,
          },
          200,
          { ETag: etag, "Cache-Control": "private, max-age=300" }
        );
      }

      if (path === "/api/menu" && request.method === "GET") {
        const site = url.searchParams.get("site") || "unipi";
        const dateParam = url.searchParams.get("date");
        const from = dateParam || url.searchParams.get("from") || getRomeNowParts().dateIso;
        const to = dateParam || url.searchParams.get("to") || null;
        const menu = await loadMenuPayload(db, site, from, to, dsuBaseUrl);
        return jsonResponse({ ok: true, site, from, to, menu });
      }

      if (path.startsWith("/api/dish/") && request.method === "GET") {
        const idOrCode = path.slice("/api/dish/".length);
        const lang = normalizeLang(url.searchParams.get("lang")) || DEFAULT_LANG;
        const payload = await handleDishLookup(db, idOrCode, lang);
        return jsonResponse(payload, payload.ok ? 200 : 404);
      }

      if (path === "/api/canteens" && request.method === "GET") {
        const site = url.searchParams.get("site") || "unipi";
        const lang = normalizeRequestedLang(url.searchParams.get("lang"));
        const [canteens, feste] = await Promise.all([
          loadCanteensPayload(db, site, lang),
          loadFestePayload(db, site, lang),
        ]);
        return jsonResponse({ ok: true, site, lang, canteens, feste });
      }

      if (path === "/api/rates" && request.method === "GET") {
        const lang = normalizeRequestedLang(url.searchParams.get("lang"));
        const [ratesData, passesRes, trMap] = await Promise.all([
          loadRatesPayload(db, lang),
          db.prepare("SELECT * FROM meal_passes ORDER BY pass_type, meals_count, min_isee").all(),
          loadTranslationsMap(db, lang, ["meal_pass"]),
        ]);
        const mealPasses = (passesRes.results || []).map((p) => {
          const passKey = buildPassTranslationKey(p);
          return {
            ...p,
            pass_key: passKey,
            label: lang === BASE_DB_LANG ? p.label_it : trValue(trMap, "meal_pass", passKey, "label", p.label_it),
          };
        });
        return jsonResponse({ ok: true, lang, ...ratesData, meal_passes: mealPasses });
      }

      if (path === "/api/user/settings" && request.method === "GET") {
        const tid = parseInt(url.searchParams.get("telegram_id") || "", 10);
        if (!Number.isFinite(tid)) return jsonResponse({ ok: false, error: "invalid_telegram_id" }, 400);
        const profile = await db
          .prepare("SELECT telegram_id, username, first_name, lang, default_thread_id, is_active FROM user_profiles WHERE telegram_id = ?")
          .bind(tid)
          .first();
        if (!profile) {
          return jsonResponse({ ok: true, has_profile: false, lang: tid < 0 ? GROUP_LANG : DEFAULT_LANG });
        }
        const prefs = await db
          .prepare("SELECT preferred_site_id, preferred_canteen_id, isee_rate_id, notify_daily_menu, notify_meal_scope, notify_dish_alerts FROM user_preferences WHERE telegram_id = ?")
          .bind(tid)
          .first();
        return jsonResponse({ ok: true, has_profile: true, ...profile, preferences: prefs || null });
      }

      if (path === "/api/user/settings" && request.method === "POST") {
        if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
        const body = await request.json();
        const tid = parseInt(String(body.telegram_id ?? ""), 10);
        if (!Number.isFinite(tid)) return jsonResponse({ ok: false, error: "invalid_telegram_id" }, 400);

        const nowMs = Date.now();
        const explicitLang = tid < 0 ? GROUP_LANG : normalizeLang(body.lang);
        const detectedLang = tid < 0 ? GROUP_LANG : (normalizeLang(body.detected_lang) || DEFAULT_LANG);
        const existing = await db.prepare("SELECT lang FROM user_profiles WHERE telegram_id = ?").bind(tid).first();

        let finalLang;
        if (!existing) {
          finalLang = explicitLang || detectedLang || DEFAULT_LANG;
          await db
            .prepare(
              "INSERT INTO user_profiles (telegram_id, username, first_name, lang, default_thread_id, is_active, created_at_ms, updated_at_ms) " +
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?)"
            )
            .bind(tid, body.username || null, body.first_name || null, finalLang, body.default_thread_id || null, nowMs, nowMs)
            .run();
        } else {
          finalLang = explicitLang || existing.lang || detectedLang || DEFAULT_LANG;
          await db
            .prepare(
              "UPDATE user_profiles SET username = COALESCE(?, username), first_name = COALESCE(?, first_name), " +
                "lang = ?, default_thread_id = COALESCE(?, default_thread_id), is_active = 1, updated_at_ms = ? " +
                "WHERE telegram_id = ?"
            )
            .bind(body.username || null, body.first_name || null, finalLang, body.default_thread_id || null, nowMs, tid)
            .run();
        }
        return jsonResponse({ ok: true, telegram_id: tid, lang: finalLang });
      }

      if (path === "/api/admin/users" && request.method === "GET") {
        if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
        const activeOnly = url.searchParams.get("active_only") !== "0";
        const where = activeOnly ? "WHERE telegram_id > 0 AND is_active = 1" : "WHERE telegram_id > 0";
        const { results } = await db
          .prepare(`SELECT telegram_id, lang, is_active FROM user_profiles ${where} ORDER BY telegram_id`)
          .all();
        return jsonResponse({ ok: true, users: results || [] });
      }

      if (path === "/api/admin/users/deactivate" && request.method === "POST") {
        if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
        const body = await request.json();
        const tid = parseInt(String(body.telegram_id ?? ""), 10);
        if (!Number.isFinite(tid) || tid <= 0) return jsonResponse({ ok: false, error: "invalid_telegram_id" }, 400);
        await db
          .prepare("UPDATE user_profiles SET is_active = 0, updated_at_ms = ? WHERE telegram_id = ?")
          .bind(Date.now(), tid)
          .run();
        return jsonResponse({ ok: true, telegram_id: tid, is_active: 0 });
      }

      if (path === "/api/admin/scrape" && request.method === "POST") {
        if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
        const site = url.searchParams.get("site") || null;
        const canteen = url.searchParams.get("canteen") || null;
        const result = await runMenuScrape(env, site, canteen);
        return jsonResponse(result, result.ok ? 200 : 500);
      }

      if (path === "/api/admin/sync-dove" && request.method === "POST") {
        if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
        const force = url.searchParams.get("force") === "1";
        const result = await syncPlacesFromDove(env, force);
        return jsonResponse(result, result.ok || result.skipped ? 200 : 502);
      }

      if (path === "/api/admin/publish-ig" && request.method === "POST") {
        if (!isAuthorized(request, env)) return jsonResponse({ ok: false, error: "unauthorized" }, 401);
        const dateParam = url.searchParams.get("date") || null;
        const result = await publishInstagramFromPostsBranch(env, dateParam);
        return jsonResponse(result, result.ok || result.skipped ? 200 : 500);
      }

      return jsonResponse({ ok: false, error: "not_found" }, 404);
    } catch (e) {
      console.error("Worker error:", e);
      return jsonResponse({ ok: false, error: String(e.message || e) }, 500);
    }
  },

  async scheduled(event, env, ctx) {
    const { hour, minute, dateIso } = getRomeNowParts(new Date());
    const cron = String(event?.cron || "");

    if (cron === "1,5,10 22,23 * * *") {
      if (hour !== 0) return;
      if (minute < 4) {
        ctx.waitUntil(runMenuScrape(env, "unipi", "martiri"));
      } else if (minute < 8) {
        ctx.waitUntil(runMenuScrape(env, "unipi", "betti"));
      } else if (minute < 15) {
        ctx.waitUntil(runMenuScrape(env, "unipi", "cammeo"));
      }
      return;
    }

    if (cron === "0 * * * *" || !cron) {
      if (hour % 6 === 0) {
        ctx.waitUntil(
          syncPlacesFromDove(env).catch((e) => console.error("Sync dove-unipi-bot fallito:", e))
        );
      }
      if (hour === 1) {
        const canteenId = env.IG_CANTEEN_ID || "martiri";
        ctx.waitUntil(
          (async () => {
            const closureStatus = await getCanteenClosureStatus(env.DB, canteenId, dateIso);
            if (closureStatus === "closed") {
              console.log(`Skip generate_images.yml: ${canteenId} chiusa/in festa il ${dateIso}`);
              return;
            }
            await triggerGithubWorkflow(env, "generate_images.yml", { date: dateIso });
          })().catch((e) => console.error("Trigger generate_images fallito:", e))
        );
      } else if (hour >= 9 && hour < 22) {
        ctx.waitUntil(
          publishInstagramFromPostsBranch(env, null).catch((e) =>
            console.error("Publish IG fallito:", e)
          )
        );
      }
    }
  },
};
