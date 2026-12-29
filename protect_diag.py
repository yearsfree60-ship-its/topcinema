#!/usr/bin/env python3
"""تشخيص حماية موقع: يجمع بيانات خام فقط في diag_out/ (دون استنتاجات ودون تنزيل محتوى)."""
import json, os, platform, re, socket, ssl, subprocess, sys, time, traceback
from pathlib import Path
from urllib.parse import urlsplit

import requests

URL = os.environ["TARGET_URL"].strip()
MODE = os.environ.get("NET_MODE", "direct")
OUT = Path("diag_out") / MODE
P = urlsplit(URL)
BASE = f"{P.scheme}://{P.netloc}"
BARE = P.netloc.removeprefix("www.")
PROXY = None
REPORT = {"url": URL, "mode": MODE, "time_utc": time.strftime("%F %T", time.gmtime())}
HEADERS = ("server", "cf-ray", "cf-mitigated", "cf-cache-status", "content-type", "location",
           "set-cookie", "accept-ch", "critical-ch", "retry-after", "alt-svc", "x-powered-by")


def section(name, fn):
    print(f"▶ {name}", flush=True)
    try:
        REPORT[name] = fn()
    except Exception as e:   # نُبقي ما جُمع جزئيًا ونضيف الخطأ إليه
        partial = REPORT.get(name) if isinstance(REPORT.get(name), dict) else {}
        REPORT[name] = {**partial, "exception": f"{type(e).__name__}: {e}"[:500],
                        "trace": traceback.format_exc()[-1500:]}
        print(f"  ⚠️ {REPORT[name]['exception']}", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)   # حفظ تدريجي: لا يضيع شيء إن انهار قسم لاحق
    (OUT / "report.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2), "utf-8")


def page_facts(text):
    def find(rx):
        m = re.search(rx, text, re.S | re.I)
        return m.group(1).strip()[:200] if m else None
    return {"title": find(r"<title[^>]*>(.*?)</title>"), "cType": find(r"cType:\s*['\"]([^'\"]+)"),
            "cZone": find(r"cZone:\s*['\"]([^'\"]+)"), "cRay": find(r"cRay:\s*['\"]([^'\"]+)"),
            "turnstile_marker": "turnstile" in text.lower(), "length": len(text)}


def network():
    ips = sorted({a[4][0] for a in socket.getaddrinfo(P.hostname, 443)})
    px = {"https": PROXY, "http": PROXY} if PROXY else None
    out = {"dns": ips, "proxy": PROXY}
    for name, url in (("site_trace", f"{BASE}/cdn-cgi/trace"), ("egress", "https://ipinfo.io/json")):
        try:
            r = requests.get(url, proxies=px, timeout=20)
            out[name] = {"status": r.status_code, "body": r.text[:900]}
        except Exception as e:
            out[name] = {"exception": type(e).__name__}
    return out


def http_probes():
    from curl_cffi import requests as curl
    other = BARE if P.netloc.startswith("www.") else f"www.{BARE}"
    targets = [URL, f"{BASE}/", f"{BASE}/robots.txt", f"{BASE}/wp-json/", f"{BASE}/feed/",
               f"{P.scheme}://{other}{P.path}"]
    px = {"https": PROXY, "http": PROXY} if PROXY else None
    rows = []
    for client in ("requests", "curl_chrome"):
        for url in targets:
            row = {"client": client, "url": url}
            try:
                kw = dict(timeout=25, proxies=px, allow_redirects=False)
                r = requests.get(url, **kw) if client == "requests" else curl.get(url, impersonate="chrome", **kw)
                head = {k: r.headers[k][:250] for k in HEADERS if k in r.headers}
                if "set-cookie" in head:   # أسماء فقط: الأرتيفاكت قد يكون عامًا
                    head["set-cookie"] = re.sub(r"(?<==)[^;,]{12,}", "…", head["set-cookie"])
                row.update(status=r.status_code, headers=head, **page_facts(r.text))
                if url.endswith("robots.txt") and r.status_code == 200:
                    row["body"] = r.text[:1500]
            except Exception as e:
                row["exception"] = f"{type(e).__name__}: {e}"[:200]
            rows.append(row)
            time.sleep(2)
    return rows


def cdn_probe():
    """اختبار صور الفصول على نطاق tempmanhwa: بلا تحدٍّ؟ وهل الترقيم مفتوح؟ (لا يحفظ محتوى الصور)."""
    from curl_cffi import requests as curl
    img = os.environ.get("IMG_URL", "").strip()
    if not img:
        return {"skipped": "IMG_URL غير مضبوط"}
    img = img.split("#")[0].split("?")[0]
    if urlsplit(img).scheme not in ("http", "https") or not urlsplit(img).netloc:
        return {"skipped": "IMG_URL غير صالح"}
    ip = urlsplit(img)
    ibase = f"{ip.scheme}://{ip.netloc}"
    folder = img.rsplit("/", 1)[0]
    px = {"https": PROXY, "http": PROXY} if PROXY else None
    out = {"image_url": img, "folder": folder}

    def get(url, client="curl", referer=None, rng=True):
        h = {}
        if referer:
            h["Referer"] = referer
        if rng:
            h["Range"] = "bytes=0-31"
        kw = dict(timeout=25, proxies=px, allow_redirects=False, headers=h, stream=True)
        r = requests.get(url, **kw) if client == "requests" else curl.get(url, impersonate="chrome", **kw)
        head = {k: r.headers[k][:200] for k in HEADERS + ("content-length", "content-range", "access-control-allow-origin", "last-modified") if k in r.headers}
        head.pop("set-cookie", None)
        data = b""
        try:   # لا ننزّل الملف كاملًا حتى لو تجاهل الخادم Range
            for chunk in r.iter_content(chunk_size=32):
                data += chunk
                if len(data) >= 32:
                    break
        finally:
            r.close()
        data = data[:32]
        magic = data[:4].hex()
        kind = ("jpeg" if magic.startswith("ffd8") else "png" if magic.startswith("89504e47")
                else "webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else "html" if data.lstrip().startswith(b"<") else magic)
        return {"status": r.status_code, "kind": kind, "headers": head, "bytes_got": len(data)}

    # 1) الصورة المعطاة: عملاء وReferer مختلفة
    rows = []
    for client in ("requests", "curl"):
        for label, ref in (("none", None), ("site", BASE + "/"), ("chapter", URL), ("cdn_self", ibase + "/")):
            row = {"client": client, "referer": label}
            try:
                row.update(get(img, client, ref))
            except Exception as e:
                row["exception"] = f"{type(e).__name__}: {e}"[:200]
            rows.append(row)
            time.sleep(1)
    out["single"] = rows

    def is_image(row):   # 200 بصفحة HTML (تحدٍّ أو soft-404) ليست صورة
        return row.get("status") in (200, 206) and row.get("kind") in ("jpeg", "png", "webp")

    # 2) الترقيم: image-1..image-60 حتى 3 غيابات متتالية بعد أول نجاح
    seq, misses, errors, seen_ok = [], 0, 0, False
    name = img.rsplit("/", 1)[1]
    m = re.fullmatch(r"(.*?)(\d+)\.(\w+)", name)
    prefix, digits, ext = m.groups() if m else ("image-", "1", name.rsplit(".", 1)[-1])
    width = len(digits) if digits.startswith("0") else 0
    last = max(60, int(digits) + 20)
    out["stopped"] = "بلغ الحد الأقصى"
    for n in range(1, last + 1):
        row = {"n": n}
        try:
            res = get(f"{folder}/{prefix}{n:0{width}d}.{ext}")
            row.update({k: res[k] for k in ("status", "kind", "bytes_got")})
        except Exception as e:
            row["exception"] = type(e).__name__
        seq.append(row)
        if is_image(row):
            seen_ok, misses, errors = True, 0, 0
        elif row.get("status") in (404, 410):
            misses, errors = misses + 1, 0
        else:   # حظر أو خطأ شبكة: لا يدل على غياب الصورة
            errors += 1
        if errors >= 5:
            out["stopped"] = "5 أخطاء/حظر متتالية"
            break
        if misses >= (3 if seen_ok else max(10, int(digits))):
            out["stopped"] = "صور غير موجودة متتالية"
            break
        time.sleep(0.4)
    out["sequence"] = seq
    out["found"] = [r["n"] for r in seq if is_image(r)]

    # 3) ترقيم بصفر وصيغ أخرى للغائب الأول
    alts = []
    for name in ("image-0", "image-01", "image-001", "1", "01"):
        for e in (ext, "png", "webp"):
            u = f"{folder}/{name}.{e}"
            try:
                alts.append({"url": u.replace(ibase, ""), **{k: v for k, v in get(u).items() if k in ("status", "kind")}})
            except Exception as ex:
                alts.append({"url": u, "exception": type(ex).__name__})
            time.sleep(0.3)
    out["alt_names"] = [a for a in alts if is_image(a)] or "لا شيء"

    # 4) مسارات أعلى + صفحة الفصل على نفس النطاق
    parts = ip.path.split("/")          # ['', 'manga','arb1','data',manga,chap,file]
    probes = [ibase + "/", ibase + "/robots.txt", folder + "/", "/".join([ibase] + parts[1:5]) + "/",
              ibase + "/".join(parts[:3]) + "/"]
    if len(parts) > 5:
        probes.append(f"{ibase}/manga/{parts[4]}/")
    ups = []
    for u in dict.fromkeys(probes):
        row = {"url": u.replace(ibase, "") or "/"}
        try:
            r = curl.get(u, impersonate="chrome", timeout=25, proxies=px, allow_redirects=False)
            row.update(status=r.status_code, headers={k: r.headers[k][:200] for k in HEADERS
                                                      if k in r.headers and k != "set-cookie"}, **page_facts(r.text))
            if r.status_code == 200 and "text" in r.headers.get("content-type", ""):
                row["body"] = r.text[:800]
        except Exception as e:
            row["exception"] = f"{type(e).__name__}: {e}"[:200]
        ups.append(row)
        time.sleep(1)
    out["parents"] = ups
    return out


def public_api():
    """ما يقدمه الموقع علنًا دون تحدٍّ: فهرس REST فقط (أسماء المسارات) وأنماط روابط الصور في الرئيسية."""
    from curl_cffi import requests as curl
    px = {"https": PROXY, "http": PROXY} if PROXY else None
    get = lambda u: curl.get(u, impersonate="chrome", proxies=px, timeout=25)
    out = {}
    r = get(f"{BASE}/wp-json/")
    out["wp_json_status"] = r.status_code
    if r.status_code == 200:
        try:
            d = r.json()
            out["namespaces"], out["routes"] = d.get("namespaces"), sorted(d.get("routes", {}))[:300]
        except ValueError:
            out["wp_json_error"] = "الرد ليس JSON"
    r = get(f"{BASE}/")
    out["home_status"] = r.status_code
    out["home_images"] = re.findall(r'(?:data-src|src)="(https?://[^"]+\.(?:jpe?g|png|webp))"', r.text)[:8]
    return out


def environment():
    from importlib.metadata import version
    def cmd(*a):
        try:
            return subprocess.run(a, capture_output=True, text=True, timeout=20).stdout.strip()[:300]
        except Exception as e:
            return type(e).__name__
    pk = {}
    for n in ("seleniumbase", "curl_cffi", "playwright", "requests", "PyAutoGUI"):
        try:
            pk[n] = version(n)
        except Exception:
            pk[n] = None
    ctx = ssl.create_default_context()
    with socket.create_connection((P.hostname, 443), timeout=15) as raw, ctx.wrap_socket(raw, server_hostname=P.hostname) as t:
        cert = t.getpeercert()
        tls = {"version": t.version(), "cipher": t.cipher()[0], "cert_issuer": str(cert.get("issuer")),
               "cert_until": cert.get("notAfter")}
    return {"python": platform.python_version(), "os": platform.platform(), "packages": pk,
            "chrome": cmd("google-chrome", "--version"), "site_tls_from_runner": tls,
            "tz_env": os.environ.get("TZ"), "sb_env": {k: v for k, v in os.environ.items()
                                                      if k.startswith("SB_") and "PROXY" not in k}}


def extra_probes():
    """مسارات علنية إضافية + تنزيل صورة واحدة من الرئيسية (الترويسات والحالة فقط) + تكرار طلب الفصل."""
    from curl_cffi import requests as curl
    px = {"https": PROXY, "http": PROXY} if PROXY else None
    parts = [x for x in P.path.split("/") if x]
    manga = f"{BASE}/{'/'.join(parts[:-1])}/" if len(parts) > 1 else f"{BASE}/"
    slug = parts[-2] if len(parts) > 1 else ""
    urls = [("manga_page", manga), ("sitemap", f"{BASE}/sitemap_index.xml"),
            ("admin_ajax_get", f"{BASE}/wp-admin/admin-ajax.php"),
            ("search_api", f"{BASE}/wp-json/wp/v2/search?search={slug.replace('-', '+')}&per_page=5"),
            ("types_api", f"{BASE}/wp-json/wp/v2/types"),
            ("manga_api", f"{BASE}/wp-json/wp/v2/wp-manga?slug={slug}")]
    urls += [(f"chapter_repeat_{i}", URL) for i in (1, 2, 3)]
    for u in (REPORT.get("public_api", {}).get("home_images") or [])[:1]:
        urls.append(("home_image", u))
    rows = []
    for name, u in urls:
        row = {"name": name, "url": u}
        try:
            t0 = time.time()
            r = curl.get(u, impersonate="chrome", proxies=px, timeout=25, headers={"Referer": f"{BASE}/"})
            row.update(status=r.status_code, sec=round(time.time() - t0, 2), bytes=len(r.content),
                       headers={k: r.headers[k][:200] for k in HEADERS if k in r.headers and k != "set-cookie"})
            if "text" in r.headers.get("content-type", "") or "json" in r.headers.get("content-type", ""):
                row.update(page_facts(r.text))
                if r.status_code == 200 and "json" in r.headers.get("content-type", ""):
                    row["body"] = r.text[:800]
                if name == "manga_page" and r.status_code == 200:
                    row["chapter_links"] = re.findall(r'href="([^"]*/manga/[^"]+/\d+[^"]*)"', r.text)[:6]
        except Exception as e:
            row["exception"] = f"{type(e).__name__}: {e}"[:200]
        rows.append(row)
        time.sleep(2)
    return rows


def rest_probe():
    """هل تمر واجهة REST والصور دون تحدٍّ؟ حقائق خام فقط (حالات وأحجام وأنماط روابط، دون حفظ محتوى)."""
    from curl_cffi import requests as curl
    px = {"https": PROXY, "http": PROXY} if PROXY else None
    parts = [x for x in P.path.split("/") if x]
    slug = parts[-2] if len(parts) > 1 else ""
    chap = parts[-1] if parts else ""
    ref = {"Referer": f"{BASE}/"}
    get = lambda u, **kw: curl.get(u, impersonate="chrome", proxies=px, timeout=25, headers=ref, **kw)
    out = {"types": [], "queries": [], "images": []}
    r = get(f"{BASE}/wp-json/wp/v2/types")
    out["types_status"] = r.status_code
    bases = []
    if r.status_code == 200:
        for k, v in r.json().items():
            out["types"].append({"slug": k, "rest_base": v.get("rest_base"), "name": v.get("name")})
            if k not in ("attachment", "nav_menu_item", "wp_block", "wp_template", "wp_template_part",
                         "wp_navigation", "wp_font_family", "wp_font_face", "wp_global_styles"):
                bases.append(v.get("rest_base"))
    qs = []
    for b in [x for x in bases if x]:
        qs.append((b, "latest", f"{BASE}/wp-json/wp/v2/{b}?per_page=1&_fields=id,slug,link,type"))
        if slug:
            qs.append((b, "slug", f"{BASE}/wp-json/wp/v2/{b}?slug={slug}&_fields=id,slug,link,type"))
            qs.append((b, "slug-chap", f"{BASE}/wp-json/wp/v2/{b}?slug={slug}-{chap}&_fields=id,slug,link,type"))
            qs.append((b, "search", f"{BASE}/wp-json/wp/v2/{b}?search={slug.replace('-', '+')}&per_page=3&_fields=id,slug,link,type"))
    found_img = []
    for b, kind, u in qs[:40]:
        row = {"base": b, "kind": kind, "url": u}
        try:
            r = get(u)
            row.update(status=r.status_code, bytes=len(r.content), **page_facts(r.text) if r.status_code != 200 else {})
            if r.status_code == 200:
                d = r.json()
                row["items"] = len(d) if isinstance(d, list) else None
                row["sample"] = d[:2] if isinstance(d, list) else str(d)[:200]
        except Exception as e:
            row["exception"] = f"{type(e).__name__}: {e}"[:200]
        out["queries"].append(row)
        time.sleep(1)
    # أبسط حالة: أول عنصر حقيقي من كل نوع -> هل content.rendered فيه صور؟
    for b in [x for x in bases if x][:6]:
        u = f"{BASE}/wp-json/wp/v2/{b}?per_page=1&_fields=id,link,content"
        row = {"base": b}
        try:
            r = get(u)
            row["status"] = r.status_code
            if r.status_code == 200 and isinstance(r.json(), list) and r.json():
                html = (r.json()[0].get("content") or {}).get("rendered") or ""
                imgs = re.findall(r'(?:data-src|src)="(https?://[^"]+\.(?:jpe?g|png|webp|avif))"', html)
                row.update(content_len=len(html), img_count=len(imgs), img_samples=imgs[:3], link=r.json()[0].get("link"))
                found_img += imgs[:1]
        except Exception as e:
            row["exception"] = f"{type(e).__name__}: {e}"[:200]
        out.setdefault("content_check", []).append(row)
        time.sleep(1)
    # الصور: عيّنات من الرئيسية + ما وُجد في المحتوى؛ بمرجع وبدونه (ترويسات وحجم فقط)
    cand = list(dict.fromkeys((REPORT.get("public_api", {}).get("home_images") or [])[:6] + found_img))
    for u in cand[:8]:
        for with_ref in (True, False):
            row = {"url": u, "referer": with_ref}
            try:
                r = curl.get(u, impersonate="chrome", proxies=px, timeout=25, headers=ref if with_ref else {})
                row.update(status=r.status_code, bytes=len(r.content),
                           ctype=r.headers.get("content-type"), mitigated=r.headers.get("cf-mitigated"))
            except Exception as e:
                row["exception"] = f"{type(e).__name__}: {e}"[:200]
            out["images"].append(row)
            time.sleep(1)
    return out


# يلتقط رسائل Turnstile (أحداث وأكواد الخطأ) ويحفظها في sessionStorage فتبقى بعد إعادة التحميل
LISTEN_JS = """(() => { if (window.__tsl) return 1; window.__tsl = 1;
  addEventListener('message', e => { try { if (!String(e.origin).includes('challenges.cloudflare.com')) return;
    const d = typeof e.data === 'string' ? {raw: e.data} : (e.data || {}), o = {t: Date.now()};
    for (const k in d) { const v = d[k]; o[k] = typeof v === 'string' && v.length > 40 ? '<len ' + v.length + '>'
        : (v && typeof v === 'object') ? Object.keys(v).join(',').slice(0, 80) : v; }
    const a = JSON.parse(sessionStorage.getItem('__ts') || '[]'); a.push(o);
    sessionStorage.setItem('__ts', JSON.stringify(a.slice(-80))); } catch (x) {} }); return 1 })()"""

DEEP_JS = """(async () => { const r = {}; const t = async (k, f) => { try { r[k] = await f() } catch (e) { r[k] = 'ERR ' + e.message } };
  await t('uaHigh', () => navigator.userAgentData.getHighEntropyValues(['architecture','bitness','platformVersion','fullVersionList','model']));
  await t('notifications', async () => [Notification.permission, (await navigator.permissions.query({name:'notifications'})).state]);
  await t('mediaDevices', async () => (await navigator.mediaDevices.enumerateDevices()).map(d => d.kind));
  await t('voices', () => speechSynthesis.getVoices().length);
  await t('codecs', () => ({h264: document.createElement('video').canPlayType('video/mp4; codecs="avc1.42E01E"'),
     aac: document.createElement('audio').canPlayType('audio/mp4; codecs="mp4a.40.2"')}));
  await t('fonts', () => ['Arial','Helvetica','Times New Roman','Segoe UI','Ubuntu','DejaVu Sans','Noto Color Emoji']
     .filter(f => { const c = document.createElement('canvas').getContext('2d'); c.font = '72px monospace';
       const w = c.measureText('mmmmmlli').width; c.font = '72px "' + f + '", monospace'; return c.measureText('mmmmmlli').width !== w }));
  await t('connection', () => navigator.connection && [navigator.connection.effectiveType, navigator.connection.rtt]);
  await t('media', () => ['(pointer: fine)','(hover: hover)','(prefers-color-scheme: dark)'].map(q => [q, matchMedia(q).matches]));
  await t('webgpu', async () => navigator.gpu ? !!(await navigator.gpu.requestAdapter()) : null);
  await t('worker', () => new Promise(ok => { const w = new Worker(URL.createObjectURL(new Blob(
     ['postMessage([navigator.userAgent, navigator.webdriver, navigator.hardwareConcurrency, navigator.languages])'])));
     w.onmessage = e => ok(e.data); setTimeout(() => ok('timeout'), 3000) }));
  return JSON.stringify(r) })()"""


FINGERPRINT_JS = """(() => {
  const g = (() => { try { const c = document.createElement('canvas').getContext('webgl');
    const d = c.getExtension('WEBGL_debug_renderer_info');
    return [c.getParameter(d.UNMASKED_VENDOR_WEBGL), c.getParameter(d.UNMASKED_RENDERER_WEBGL)]; }
    catch (e) { return String(e); } })();
  return JSON.stringify({ua: navigator.userAgent, platform: navigator.platform, webdriver: navigator.webdriver,
    languages: navigator.languages, plugins: navigator.plugins.length, cores: navigator.hardwareConcurrency,
    memory: navigator.deviceMemory, webgl: g, chrome_obj: !!window.chrome,
    brands: navigator.userAgentData && navigator.userAgentData.brands,
    screen: [screen.width, screen.height, screen.colorDepth], inner: [innerWidth, innerHeight],
    outer: [outerWidth, outerHeight], dpr: devicePixelRatio, touch: navigator.maxTouchPoints,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone});
})()"""

PAGE_JS = """(() => JSON.stringify({
  title: document.title, iframes: [...document.querySelectorAll('iframe')].map(f => f.src.slice(0, 200)),
  turnstile_input: !!document.querySelector('[name="cf-turnstile-response"]'),
  opts: window._cf_chl_opt ? Object.fromEntries(Object.entries(window._cf_chl_opt).map(([k, v]) => [k, typeof v === 'function' ? 'fn' : String(v).slice(0, 40)])) : null,
  nav: performance.getEntriesByType('navigation').map(n => [n.responseStatus || 0, n.nextHopProtocol, Math.round(n.duration), n.type]),
  widgets: [...document.querySelectorAll('[id^="cf-chl-widget"], [name="cf-turnstile-response"]')].map(e => { const p = e.parentElement.getBoundingClientRect(); return [e.id, (e.value || '').length, Math.round(p.x), Math.round(p.y), Math.round(p.width), Math.round(p.height)] }),
  resources: performance.getEntriesByType('resource').map(r => [r.name.slice(0, 180), r.responseStatus || 0, Math.round(r.duration)]).slice(0, 60),
  text: (document.body ? document.body.innerText : '').slice(0, 600)}))()"""


CONTROL_PAGES = (   # (اسم، رابط، انتظار ث) — صفحات ضابطة خارج حماية الموقع المستهدف
    ("cf_compat", "https://debug.challenges.cloudflare.com/", 20),    # أداة Cloudflare الرسمية لفحص توافق المتصفح
    ("sannysoft", "https://bot.sannysoft.com/", 8),                   # اختبارات بصمة/أتمتة كلاسيكية
    ("deviceinfo_bot", "https://deviceandbrowserinfo.com/are_you_a_bot", 10),
)
_SANNY_JS = """JSON.stringify([...document.querySelectorAll('tr')].map(tr => ({k:(tr.cells[0]||{}).innerText||'',
  v:((tr.cells[1]||{}).innerText||'').slice(0,80), c:((tr.cells[1]||{}).className||'')})).filter(r => /fail/i.test(r.c)))"""


def env_controls():
    """تجارب ضابطة: أي إشارة بيئية تفشل هنا تفشل أمام Cloudflare أيضًا (بلا حماية الموقع المستهدف).
    + اختياري TS_CONTROL_URL: صفحة تحوي ودجت Turnstile بمفتاحك المجاني — نجاحها مع فشل الهدف = السبب قواعد الموقع/سمعة الشبكة
    لا بصمة المتصفح؛ فشلها = السبب بصمة البيئة."""
    from seleniumbase import SB
    import sb_fetch
    out = {}
    OUT.mkdir(parents=True, exist_ok=True)
    pages = list(CONTROL_PAGES)
    ctrl = os.environ.get("TS_CONTROL_URL", "").strip()
    if ctrl.startswith("https://"):
        pages.append(("own_turnstile", ctrl, 35))
    with SB(**sb_fetch._sb_kwargs(PROXY)) as sb:
        sb.activate_cdp_mode("about:blank")
        for name, url, wait in pages:
            try:
                sb.cdp.get(url)
                time.sleep(wait)
                if name == "own_turnstile":      # نقرة فأرة حقيقية بنفس أداة الإنتاج ثم انتظار
                    try:
                        out["own_turnstile_click"] = sb_fetch._click_turnstile_box(sb)
                    except Exception as e:
                        out["own_turnstile_click"] = f"{type(e).__name__}: {e}"[:160]
                    time.sleep(12)
                rec = {"url": url, "title": sb.cdp.get_title(),
                       "text": (sb.cdp.evaluate("document.body.innerText") or "")[:2500]}
                if name == "sannysoft":
                    v = sb.cdp.evaluate(_SANNY_JS)
                    rec["failed_rows"] = json.loads(v) if isinstance(v, str) else v
                out[name] = rec
                try:
                    sb.cdp.save_screenshot(str(OUT / f"control_{name}.png"))
                except Exception:
                    pass
            except Exception as e:
                out[name] = {"url": url, "exception": f"{type(e).__name__}: {e}"[:200]}
    return out


def browser():
    from seleniumbase import SB
    import sb_fetch
    out = REPORT["browser"] = {}
    OUT.mkdir(parents=True, exist_ok=True)
    with SB(**sb_fetch._sb_kwargs(PROXY)) as sb:
        sb.activate_cdp_mode("about:blank")

        def js(code):
            v = sb.cdp.evaluate(code)
            return json.loads(v) if isinstance(v, str) else v

        def shot(name):
            try:
                sb.cdp.save_screenshot(str(OUT / name))
            except Exception as e:
                out[f"{name}_error"] = type(e).__name__

        def cookies():   # بيانات وصفية فقط دون القيم
            res = []
            for c in sb.cdp.get_all_cookies():
                g = lambda k: getattr(c, k, None) if not isinstance(c, dict) else c.get(k)
                res.append({"name": g("name"), "domain": g("domain"), "expires": g("expires"),
                            "same_site": str(g("same_site")), "partition": str(g("partition_key"))[:80],
                            "value_len": len(g("value") or "")})
            return res

        def safe(name, fn):
            try:
                out[name] = fn()
            except Exception as e:
                out[name] = f"{type(e).__name__}: {e}"[:200]

        safe("fingerprint", lambda: js(FINGERPRINT_JS))
        safe("window_rect", lambda: sb.cdp.get_window_rect())
        try:   # بصمة TLS/HTTP2 للمتصفح نفسه
            sb.cdp.get("https://tls.browserleaks.com/json")
            time.sleep(4)
            out["tls"] = sb.cdp.evaluate("document.body.innerText")[:1500]
        except Exception as e:
            out["tls"] = type(e).__name__
        sb.cdp.get(URL)
        out["observe"] = []
        for sec in (3, 10, 25):     # مراقبة دون أي نقرة
            time.sleep(sec - (out["observe"][-1]["t"] if out["observe"] else 0))
            if sec == 3:
                safe("deep_fingerprint", lambda: json.loads(sb.cdp.loop.run_until_complete(
                    sb.cdp.page.evaluate(DEEP_JS, await_promise=True))))
                safe("html_head", lambda: re.sub(r"[A-Za-z0-9_\-.+/]{60,}", "…", sb.cdp.get_page_source())[:2500])
            out["observe"].append({"t": sec, **js(PAGE_JS), "cookies": [c["name"] for c in sb_fetch._cookies_dict(sb)]})
            safe(f"cookies_{sec}s", cookies)
            shot(f"observe_{sec}s.png")
        if os.environ.get("TRY_SOLVE") == "true":
            click = sb_fetch._click_turnstile_box

            def traced(s_):
                s_.cdp.evaluate(LISTEN_JS)
                note = click(s_)
                return note
            sb_fetch._click_turnstile_box = traced
            ok, html, waited = sb_fetch._wait_resolved(sb, 45.0)
            safe("turnstile_messages", lambda: js("sessionStorage.getItem('__ts') || '[]'"))
            safe("cookies_after", cookies)
            out["solve"] = {"ok": ok, "waited": waited, "timeline": list(sb_fetch._TIMELINE),
                            "clicks": list(sb_fetch._CLICK_LOG), **page_facts(html)}
            out["after_solve"] = {**js(PAGE_JS), "cookies": [c["name"] for c in sb_fetch._cookies_dict(sb)]}
            shot("after_solve.png")
    return out


if __name__ == "__main__":
    if not URL.startswith("https://"):
        sys.exit("TARGET_URL يجب أن يبدأ بـ https://")
    if MODE == "warp":
        def warp():
            global PROXY
            import diagnostics
            info = diagnostics._warp_setup_sync()
            if info.get("ok"):
                PROXY = "socks5://127.0.0.1:40000"
            return info
        section("warp_setup", warp)
        if not PROXY:
            sys.exit("WARP لم يعمل؛ التفاصيل في التقرير")
    if MODE == "phone":      # هاتفك كمخرج عبر Tailscale (يُهيّئه tailscale_proxy.sh في الـworkflow)
        PROXY = os.environ.get("PHONE_PROXY", "").strip() or None
        REPORT["phone_setup"] = {"status": os.environ.get("PHONE_STATUS", "")[:400]}
        if not PROXY:
            section("phone_setup", lambda: REPORT["phone_setup"])
            print("⚠️ وضع الهاتف غير مُعَدّ:", REPORT["phone_setup"]["status"])
            sys.exit(0)
    section("environment", environment)
    section("network", network)
    section("http_probes", http_probes)
    section("public_api", public_api)
    section("extra_probes", extra_probes)
    section("cdn_probe", cdn_probe)
    section("rest_probe", rest_probe)
    section("env_controls", env_controls)
    section("browser", browser)
    print("✅ انتهى التشخيص")
