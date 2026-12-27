#!/usr/bin/env python3
"""تشخيص حماية موقع: يجمع بيانات خام فقط في diag_out/ (دون استنتاجات ودون تنزيل محتوى)."""
import json, os, re, socket, sys, time, traceback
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
  opts: window._cf_chl_opt ? Object.fromEntries(['cType','cZone','cRay','cvId','cH'].map(k => [k, String(window._cf_chl_opt[k]||'').slice(0,80)])) : null,
  resources: performance.getEntriesByType('resource').map(r => [r.name.slice(0, 180), r.responseStatus || 0, Math.round(r.duration)]).slice(0, 60),
  text: (document.body ? document.body.innerText : '').slice(0, 600)}))()"""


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

        out["fingerprint"] = js(FINGERPRINT_JS)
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
            out["observe"].append({"t": sec, **js(PAGE_JS), "cookies": [c["name"] for c in sb_fetch._cookies_dict(sb)]})
            shot(f"observe_{sec}s.png")
        if os.environ.get("TRY_SOLVE") == "true":
            ok, html, waited = sb_fetch._wait_resolved(sb, 45.0)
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
    section("network", network)
    section("http_probes", http_probes)
    section("browser", browser)
    print("✅ انتهى التشخيص")
