#!/usr/bin/env python3
"""
جلب صفحات الفصول من المواقع المحمية بتحدٍّ Cloudflare عبر SeleniumBase UC+CDP
(متصفح Chrome حقيقي بواجهة تحت Xvfb) — الاستراتيجية الفائزة فعليًا بتشخيص
starzmanga.com (تشغيلة 37178175830: حُلَّ التحدي خلال ~17ث، 12 صورة، cf_clearance).
يُستخدَم من compress_chapters.py كمسار fetch_mode="seleniumbase".

الاستخدام:
    results = fetch_pages_via_seleniumbase(urls)           # متصفح واحد لكل الروابط
    results[url] -> {"ok","html","images","cookies","user_agent","error","waited_sec"}
    sess = build_requests_session(results[url])            # لتحميل الصور بنفس الكوكيز/UA
"""
import atexit
import base64
import hashlib
import os
import random
import tempfile
import sys
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse, unquote

import requests

import json
import re

from compress_chapters import (ENABLE_INCREMENTAL_PUSH, GIT_BRANCH, GIT_COMMIT_DIR, OUTPUT_DIR, RUN_ID,
                               WIDGET_CONTEXT_PATTERN, _classify_challenge_html,  # noqa: F401 (يُعاد تصديره لمستوردين آخرين)
                               _commit_and_push_sync,
                               _looks_like_challenge_html, extract_images_from_html)

DEFAULT_WAIT_SEC = 45.0
# [فشل سريع — تشخيص run-50970233131] تحدٍّ لا يُحَل آليًا (Turnstile لا يظهر أصلًا) كان يستهلك 3 محاولات × 45ث
# داخل الجلسة ثم محاولة خارجية ثانية (≈5 دقائق/فصل). الآن: محاولتان لا غير ثم فشل حتمي، وبعد SB_UNSOLVABLE_LIMIT
# فصلًا فاشلًا بنفس النمط على المضيف نفسه تُتخطّى باقي فصوله فورًا بلا إطلاق متصفح.
SB_CHALLENGE_MAX_ATTEMPTS = max(1, int(os.environ.get("SB_CHALLENGE_MAX_ATTEMPTS", "2") or 2))
SB_UNSOLVABLE_LIMIT = max(1, int(os.environ.get("SB_UNSOLVABLE_LIMIT", "2") or 2))
_UNSOLVABLE_COUNT: dict[str, int] = {}
# [تسريع] عدد الفصول قبل إعادة تشغيل المتصفح الدائم (تفادي تسرّب الذاكرة)، وتوازي تنزيل صور الفصل داخل الصفحة.
SB_RECYCLE_EVERY = max(1, int(os.environ.get("SB_RECYCLE_EVERY", "40") or 40))   # كان 20: كل إعادة تشغيل تكلّف 15-35ث (سجل #569)
SB_IMG_CONCURRENCY = max(1, min(12, int(os.environ.get("SB_IMG_CONCURRENCY", "8") or 8)))


def _first_ok(sb, getters, default=None):
    for g in getters:
        try:
            obj = sb
            for part in g.split("."):
                obj = getattr(obj, part)
            v = obj()
            if v is not None:
                return v
        except Exception:
            continue
    return default



_DOM_IMAGES_JS = """(() => {
  const out = [];
  document.querySelectorAll('img').forEach(e => {
    const src = [e.currentSrc, e.getAttribute('data-src'), e.getAttribute('data-lazy-src'),
                 e.getAttribute('data-original'), e.getAttribute('src')]
                .find(x => x && !x.startsWith('data:')) || '';
    let ctx = '', n = e, d = 0;
    while (n && d < 5) { ctx += ' ' + (n.className && n.className.toString ? n.className.toString() : '') + ' ' + (n.id || ''); n = n.parentElement; d++; }
    const r = e.getBoundingClientRect();
    out.push({src: src, w: e.naturalWidth || 0, h: e.naturalHeight || 0,
              aw: parseInt(e.getAttribute('width') || '0') || 0, ah: parseInt(e.getAttribute('height') || '0') || 0,
              rw: Math.round(r.width), rh: Math.round(r.height), ctx: ctx.trim().slice(0, 200)});
  });
  return JSON.stringify(out);
})()"""

_SCROLL_STEP_JS = "(() => { window.scrollBy(0, Math.round(window.innerHeight * 0.85)); return JSON.stringify([window.scrollY + window.innerHeight, document.documentElement.scrollHeight]); })()"

# [إضافة — comix.to] حاويات القراءة الفعلية عبر القوالب المختلفة: Madara/WP-Manga القديمة
# (.reading-content/.read-container/#readerarea/.chapter-content) وcomix.to (Tailwind: class
# "rpage-main" على الحاوية و"rpage-page__img" على كل <img> — راجع تقرير comix-to-9398، dom_images_report).
# نقطة توسعة واحدة بدل تكرار القائمة بأربعة مواضع — موقع جديد مستقبلًا = سطر واحد هنا.
READING_CONTAINER_MARKERS = ("reading-content", "read-container", "readerarea", "chapter-content", "rpage-main")
_READING_IMG_SEL = ", ".join(f"#{m} img" if m == "readerarea" else f".{m} img" for m in READING_CONTAINER_MARKERS)
_READING_RC_SEL = ", ".join(f"#{m}" if m == "readerarea" else f".{m}" for m in READING_CONTAINER_MARKERS)


_READING_HTML_RE = re.compile(
    r"""(?:class|id)\s*=\s*["'][^"']*\b(?:""" + "|".join(READING_CONTAINER_MARKERS) + r""")\b""", re.I)


# ---------- سلوك بشري: توقيت عشوائي وحركة فأرة منحنية ----------
SB_HUMAN = os.environ.get("SB_HUMAN", "true").strip().lower() == "true"
SB_PAGE_DELAY = max(0.0, float(os.environ.get("SB_PAGE_DELAY", "1") or 1))   # متوسط الفاصل بين الفصول
_MOUSE = {"pos": None, "fails": 0}
_REFUSED_HOSTS: dict[str, int] = {}   # فشل متتالٍ لكل موقع؛ يُصفَّر بالنجاح
SB_PARALLEL = max(1, min(3, int(os.environ.get("SB_PARALLEL", "2") or 2)))   # متصفحات متوازية (كل فصل يبقى متسلسلًا داخل متصفحه)
PUSH_BATCH = max(1, int(os.environ.get("PUSH_BATCH", "4") or 4))             # فصول لكل دفعة git (1 = دفع كل فصل كالسابق)
PUSH_MAX_AGE = max(10.0, float(os.environ.get("PUSH_MAX_AGE", "120") or 120))  # أقصى تأخير للدفع بالثواني
SB_HOST_GIVEUP = max(1, int(os.environ.get("SB_HOST_GIVEUP", "3") or 3))  # فشل متتالٍ قبل تخطي الموقع


def _jitter(sec: float, spread: float = 0.35) -> float:
    return sec * random.uniform(1 - spread, 1 + spread) if SB_HUMAN else sec


def _pause(sec: float, spread: float = 0.35) -> None:
    time.sleep(_jitter(sec, spread))


def _bezier(a, c, b, t):
    return tuple((1 - t) ** 2 * p + 2 * (1 - t) * t * q + t ** 2 * r for p, q, r in zip(a, c, b))


def _human_mouse(sb, target=None) -> None:
    """تحريك الفأرة الحقيقية بمسار منحنٍ نحو هدف (أو نقطة عشوائية داخل النافذة).
    أي فشل لا يؤثر على الجلب، وتُعطَّل الحركة بعد فشلين."""
    if not SB_HUMAN or _MOUSE["fails"] >= 2:
        return
    try:
        w = sb.cdp.get_window_rect()
        def rand_point():
            return (w["x"] + w["width"] * random.uniform(0.15, 0.85),
                    w["y"] + w["height"] * random.uniform(0.25, 0.8))
        start, end = _MOUSE["pos"] or rand_point(), target or rand_point()
        ctrl = ((start[0] + end[0]) / 2 + random.uniform(-120, 120),
                (start[1] + end[1]) / 2 + random.uniform(-90, 90))
        steps = random.randint(3, 5)
        for i in range(1, steps + 1):
            x, y = _bezier(start, ctrl, end, i / steps)
            sb.cdp.gui_hover_x_y(max(1, x), max(1, y), timeframe=random.uniform(0.05, 0.14))
        _MOUSE["pos"] = end
    except Exception as e:
        _MOUSE["fails"] += 1
        print(f"  ⚠️ [SB] تعذرت حركة الفأرة: {type(e).__name__}")


def _cdp_only(sb, method: str, default=None, tries: int = 3, delay: float = 0.12):
    """نفس سبب _sb_eval أدناه: cdp.<method>() فقط، بلا تراجع لواجهة Selenium الكلاسيكية، تفاديًا
    لتسريب Runtime.enable أثناء وجود تحدٍّ نشط على الصفحة."""
    for i in range(tries):
        try:
            v = getattr(sb.cdp, method)()
            if v is not None:
                return v
        except Exception:
            pass
        if i < tries - 1:
            time.sleep(delay)
    return default


def _sb_eval(sb, js: str, tries: int = 3, delay: float = 0.12):
    """cdp.evaluate فقط. لا نتراجع إلى execute_script الكلاسيكي: ذلك يُفعِّل Runtime domain عبر
    chromedriver، وهو ما يكشف جلسة CDP "غير القابلة للاكتشاف" لـ Cloudflare فيُعاد ضبط Turnstile صامتًا
    فور النقر. فشل عابر في cdp.evaluate (مثلًا: الهدف لم يستقر بعد) يُعاد تجربته بنفس الواجهة فقط،
    لا بالتراجع لواجهة أخرى تحرق بصمة الجلسة."""
    for i in range(tries):
        try:
            v = sb.cdp.evaluate(js)
            if v is not None:
                return v
        except Exception:
            pass
        if i < tries - 1:
            time.sleep(delay)
    return None


_FAST_READING_JS = ("""(() => {
  const sel = '""" + _READING_IMG_SEL + """';
  const rc = document.querySelector('""" + _READING_RC_SEL + """');
  let node = rc, dd = 0;
  while (node && node.children.length === 1 && dd < 3) { node = node.children[0]; dd++; }
  const exp = (node && rc.matches('.rpage-main')) ? node.children.length : 0;
  const out = [];
  document.querySelectorAll(sel).forEach(e => {
    const src = e.getAttribute('data-src') || e.getAttribute('data-lazy-src') ||
                e.getAttribute('data-original') || e.currentSrc || e.getAttribute('src') || '';
    let ctx = '', n = e, d = 0;
    while (n && d < 5) { ctx += ' ' + (n.className && n.className.toString ? n.className.toString() : '') + ' ' + (n.id || ''); n = n.parentElement; d++; }
    out.push({src: src.trim(), ctx: ctx.toLowerCase().slice(0, 200)});
  });
  return JSON.stringify({exp: exp, imgs: out});
})()""")

# [إصلاح — فصول طويلة (130 صورة)] قارئ comix.to يُركِّب وسوم <img> للصفحات القريبة من الشاشة فقط ويترك
# الباقي عناصر فارغة؛ المسار السريع كان يرى 3 وسوم مستقرة فيعتمدها. الآن يُقارَن عددها بعدد عناصر الحاوية
# (exp) ولا يُعتمَد المسار السريع إلا إن تساوَيا؛ وإلا يُستخدم التمرير التراكمي الكامل أدناه.
# [إصلاح — سبب الفشل الفعلي] قارئ comix.to (long-strip) يمرّر حاوية داخلية لا النافذة؛ window.scrollBy لا
# يحرّك شيئًا فيبدو "نهاية الصفحة" فورًا (جمع الروابط 1.3ث) ولا تُحمَّل صور الصفحات 4..130. نبحث عن أقرب
# عنصر قابل للتمرير (overflow-y auto/scroll وارتفاع محتواه أكبر) من الحاوية صعودًا ثم نزولًا، وإلا النافذة.
_SCROLLER_JS = """
  const __rc = document.querySelector('""" + _READING_RC_SEL + """');
  const __isScr = (e) => { const s = getComputedStyle(e);
    return /(auto|scroll|overlay)/.test(s.overflowY) && e.scrollHeight > e.clientHeight + 20; };
  let __sc = null, __el = __rc;
  while (__el && __el !== document.body && __el !== document.documentElement) {
    if (__isScr(__el)) { __sc = __el; break; } __el = __el.parentElement; }
  if (!__sc && __rc) { for (const c of __rc.querySelectorAll('*')) { if (__isScr(c)) { __sc = c; break; } } }
  const __win = !__sc;
  if (__win) __sc = document.scrollingElement || document.documentElement;
"""

_SCROLL_STEP_READING_JS = ("""(() => {""" + _SCROLLER_JS + """
  const dy = Math.round((__win ? window.innerHeight : __sc.clientHeight) * 1.2);
  if (__win) window.scrollBy(0, dy); else __sc.scrollTop = __sc.scrollTop + dy;
  return 1;
})()""")

_SCROLL_TOP_READING_JS = ("""(() => {""" + _SCROLLER_JS + """
  if (__win) window.scrollTo(0, 0); else __sc.scrollTop = 0;
  return JSON.stringify({win: __win, tag: __sc.tagName, cls: String(__sc.className || '').slice(0, 80),
    ch: __sc.clientHeight, sh: __sc.scrollHeight});
})()""")

_COLLECT_READING_JS = ("""(() => {""" + _SCROLLER_JS + """
  const sel = '""" + _READING_IMG_SEL + """';
  const rc = document.querySelector('""" + _READING_RC_SEL + """');
  let node = rc, dd = 0;
  while (node && node.children.length === 1 && dd < 3) { node = node.children[0]; dd++; }
  const kids = node ? Array.from(node.children) : [];
  const out = [];
  document.querySelectorAll(sel).forEach(e => {
    const src = e.getAttribute('data-src') || e.getAttribute('data-lazy-src') ||
                e.getAttribute('data-original') || e.currentSrc || e.getAttribute('src') || '';
    let ctx = '', n = e, d = 0;
    while (n && d < 5) { ctx += ' ' + (n.className && n.className.toString ? n.className.toString() : '') + ' ' + (n.id || ''); n = n.parentElement; d++; }
    let ci = -1, a = e;
    while (a && a.parentElement !== node) a = a.parentElement;
    if (a && node) ci = kids.indexOf(a);
    out.push({src: src.trim(), ci: ci, nw: e.naturalWidth || 0, ctx: ctx.toLowerCase().slice(0, 200)});
  });
  return JSON.stringify({imgs: out, exp: (rc && rc.matches('.rpage-main')) ? kids.length : 0,
    y: __win ? window.scrollY + window.innerHeight : __sc.scrollTop + __sc.clientHeight,
    h: __win ? document.documentElement.scrollHeight : __sc.scrollHeight});
})()""")

_COLLECT_AND_SCROLL_JS = _COLLECT_READING_JS[:-len("})()")] .replace("return JSON.stringify({imgs: out", "const __res = JSON.stringify({imgs: out") + """;
  const __dy = Math.round((__win ? window.innerHeight : __sc.clientHeight) * 1.2);
  if (__win) window.scrollBy(0, __dy); else __sc.scrollTop = __sc.scrollTop + __dy;
  return __res;
})()"""

def _scroll_to_child_js(ci: int) -> str:
    return ("(() => {" + _SCROLLER_JS + """
  let node = __rc, dd = 0;
  while (node && node.children.length === 1 && dd < 3) { node = node.children[0]; dd++; }
  const k = node && node.children[""" + str(int(ci)) + """];
  if (k) k.scrollIntoView({block: 'center'});
  return 1;
})()""")


SB_REPAIR_MAX_SEC = float(os.environ.get("SB_REPAIR_MAX_SEC", "60") or 60)
SB_SCROLL_STEP_SLEEP = float(os.environ.get("SB_SCROLL_STEP_SLEEP", "0.12") or 0.12)
SB_SCROLL_MAX_SEC = float(os.environ.get("SB_SCROLL_MAX_SEC", "180") or 180)


def _fast_reading_urls(sb, base_url: str) -> list[str] | None:
    """[تسريع] روابط صور القراءة مباشرة من سمات data-src/src بلا تمرير ولا انتظار تحميل الصور.
    None = غير جاهز/غير موثوق (عنصر بلا رابط حقيقي، أو روابط مكررة تدل على placeholder) ← المسار البطيء."""
    from urllib.parse import urljoin
    raw = _sb_eval(sb, _FAST_READING_JS)
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else {}
        data, exp = parsed.get("imgs") or [], int(parsed.get("exp") or 0)
    except Exception:
        return None
    urls, seen = [], set()
    for d in data:
        if WIDGET_CONTEXT_PATTERN.search(d.get("ctx") or ""):
            continue
        src = d.get("src") or ""
        if not src or src.startswith("data:"):
            return None
        u = urljoin(base_url, src)
        if _is_thumbnail_url(u) or u in seen:
            return None
        seen.add(u)
        urls.append(u)
    if urls and exp > len(urls):
        return None     # عناصر صفحات أكثر من الوسوم المُركَّبة ← تحميل كسول/تقطيع: مسار التمرير التراكمي
    return urls or None


def _parse_collect(raw):
    try:
        return json.loads(raw) if isinstance(raw, str) else {}
    except Exception:
        return {}


def _collect_reading_by_scroll(sb, base_url: str, max_sec: float | None = None) -> list[str]:
    """[إصلاح] تمرير تدريجي يجمع روابط صور القراءة تراكميًا، مرتَّبة بموضع عنصر الصفحة داخل الحاوية (ci).
    - يُحدَّث رابط الصفحة إن تغيّر لاحقًا (القارئ يضع أولًا رابطًا مصغَّرًا/بديلًا ثم الأصلي): الأفضل = الأكبر
      عرضًا طبيعيًا (nw)، فلا يبقى مصغَّر 128px بدل الصفحة الحقيقية (سبب فشل 14 صفحة بتشغيلة 148 صفحة).
    - بعد التمرير: مسار إصلاح يعيد كل صفحة ضعيفة (nw<300) إلى الشاشة وينتظر استبدال رابطها.
    - نداء تقييم واحد لكل خطوة (جمع+تمرير معًا) لتقليل زمن الاتصال."""
    from urllib.parse import urljoin
    max_sec = max_sec or SB_SCROLL_MAX_SEC
    best: dict[int, tuple[str, int]] = {}        # ci -> (url, nw)
    loose: dict[str, int] = {}                    # روابط بلا ci معروف: url -> seq
    seq = stable = exp = 0
    t0 = time.monotonic()
    info = _sb_eval(sb, _SCROLL_TOP_READING_JS)
    print(f"  📜 [SB] حاوية التمرير: {info}")
    time.sleep(0.2)

    def absorb(data: dict) -> bool:
        nonlocal seq
        grew = False
        for d in data.get("imgs") or []:
            if WIDGET_CONTEXT_PATTERN.search(d.get("ctx") or ""):
                continue
            src = d.get("src") or ""
            if not src or src.startswith("data:"):
                continue
            u = urljoin(base_url, src)
            if _is_thumbnail_url(u):
                continue
            ci, nw = int(d.get("ci", -1)), int(d.get("nw") or 0)
            if ci >= 0:
                old = best.get(ci)
                if old is None or (u != old[0] and nw >= old[1]):
                    grew = grew or old is None or u != old[0]
                    best[ci] = (u, nw)
            elif u not in loose:
                loose[u] = seq
                seq += 1
                grew = True
        return grew

    while time.monotonic() - t0 < max_sec:
        data = _parse_collect(_sb_eval(sb, _COLLECT_AND_SCROLL_JS))
        grew = absorb(data)
        exp = max(exp, int(data.get("exp") or 0))
        at_end = float(data.get("y") or 0) >= float(data.get("h") or 1) - 5
        found_n = len(best) + len(loose)
        stable = 0 if (grew or not at_end) else stable + 1
        need = 2 if (exp and found_n >= exp) else (8 if exp else 3)
        if at_end and stable >= need:
            break
        _pause(SB_SCROLL_STEP_SLEEP, 0.5)

    # مسار الإصلاح: صفحات ما زالت بلا صورة حقيقية (nw<300) أو مفقودة تمامًا ← إعادتها للشاشة وانتظار الاستبدال
    weak = [c for c in range(exp) if c not in best or best[c][1] < 300] if exp else []
    if weak:
        fixed = 0
        t_rep = time.monotonic()
        for c in weak:
            if time.monotonic() - t_rep > SB_REPAIR_MAX_SEC:
                print(f"  ⚠️ [SB] انتهت مهلة الإصلاح ({SB_REPAIR_MAX_SEC:.0f}ث) — تبقّى صفحات ضعيفة")
                break
            _sb_eval(sb, _scroll_to_child_js(c))
            for _ in range(5):
                time.sleep(0.2)
                absorb(_parse_collect(_sb_eval(sb, _COLLECT_READING_JS)))
                cur = best.get(c)
                if cur and cur[1] >= 300:
                    fixed += 1
                    break
        print(f"  🔧 [SB] إصلاح الصفحات الضعيفة: {len(weak)} صفحة، تحسّنت {fixed}")

    n_total = len(best) + len(loose)
    if exp and n_total < exp * 0.9:
        print(f"  ⚠️ [SB] جُمعت {n_total} صورة من ~{exp} عنصر صفحة بالحاوية — قد يكون الفصل ناقصًا (أو الحاوية تضم عناصر غير صور)")
    if loose and best:
        # خليط معروف/مجهول الموضع: نُبقي ترتيب الظهور للمجهول بعد المعروف (حالة نادرة)
        pass
    urls = [best[c][0] for c in sorted(best)] + [u for u, _ in sorted(loose.items(), key=lambda kv: kv[1])]
    return urls


def collect_dom_images_sb(sb, base_url: str, max_rounds: int = 60) -> tuple[list[str], list[dict]]:
    """صور المحتوى الفعلية من DOM المُنفَّذ (بعد تمرير تدريجي لتحفيز lazy-load) بمعيار الحجم:
    صور الفصل كبيرة (>=300px عرضًا وطولًا)، بخلاف الشعارات والمصغّرات (75x106...) والودجات.
    يُعيد (روابط مرتّبة بترتيب DOM، كل معلومات <img> للتقرير)."""
    # مسار سريع: كل وسوم الفصل موجودة بروابطها الحقيقية أصلًا (Madara/lazy-load) ← لا حاجة لتمرير بطيء.
    # يُتحقَّق بقفزة واحدة لآخر الصفحة: لو ثبتت القائمة نفسها نعتمدها، وإلا نرجع للتمرير التدريجي الكامل.
    fast1 = _fast_reading_urls(sb, base_url)
    if fast1:
        _sb_eval(sb, "(() => { window.scrollTo(0, document.documentElement.scrollHeight); return 1; })()")
        time.sleep(0.2)
        if _fast_reading_urls(sb, base_url) == fast1:
            print(f"  ⚡ [SB] مسار سريع: {len(fast1)} صورة بلا تمرير")
            return fast1, []

    has_rc = _sb_eval(sb, "(() => !!document.querySelector('.rpage-main'))()")   # التراكمي لـcomix.to فقط
    if has_rc is True or has_rc == "true":
        got = _collect_reading_by_scroll(sb, base_url)
        if got:
            print(f"  📜 [SB] تمرير تراكمي: {len(got)} صورة")
            return got, []
    from urllib.parse import urljoin
    last_count, stable, last_bottom = -1, 0, -1
    for _ in range(max_rounds):
        raw = _sb_eval(sb, _SCROLL_STEP_JS)
        try:
            bottom, total = json.loads(raw) if isinstance(raw, str) else (0, 1)
        except Exception:
            bottom, total = 0, 1
        time.sleep(0.5)
        infos = _dom_infos(sb)
        loaded = sum(1 for i in infos if i["w"] >= 300 and i["h"] >= 300)
        at_end = bottom >= total - 5
        if loaded == last_count and at_end:
            stable += 1
            if stable >= 2:
                break
        else:
            stable = 0
        last_count = loaded
        if at_end and bottom == last_bottom and stable == 0 and loaded == 0:
            break
        last_bottom = bottom
    infos = _dom_infos(sb)
    # قوالب Madara/WP-Manga (مثل starzmanga): صور الفصل داخل .reading-content حصرًا — تُفضَّل
    # بلا اعتماد على الحجم وحده (قد تكون الصورة شريطًا طويلًا جدًا أو كسولة التحميل).
    reading = [i for i in infos if any(m in (i.get("ctx") or "") for m in READING_CONTAINER_MARKERS)
               and i.get("src") and not i["src"].startswith("data:")]
    if reading:
        infos_for_pick = reading
    else:
        infos_for_pick = infos
    keep, seen = [], set()
    for tier in ((300, 300), (200, 200)):
        for i in infos_for_pick:
            u = urljoin(base_url, i["src"]) if i["src"] and not i["src"].startswith("data:") else None
            if not u or u in seen:
                continue
            w, h = i["w"] or i["rw"] or i["aw"], i["h"] or i["rh"] or i["ah"]
            if w < tier[0] or h < tier[1]:
                continue
            if WIDGET_CONTEXT_PATTERN.search(i["ctx"] or ""):
                continue
            seen.add(u)
            keep.append(u)
        if keep:
            break
    return keep, infos


def _dom_infos(sb) -> list[dict]:
    raw = _sb_eval(sb, _DOM_IMAGES_JS)
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except Exception:
        data = []
    return [d for d in data if isinstance(d, dict)]


def _cookies_dict(sb) -> list:
    raw = _first_ok(sb, ["cdp.get_all_cookies", "get_cookies"], None) or []
    out = []
    for c in raw:
        try:
            if isinstance(c, dict):
                out.append({"name": c.get("name"), "value": c.get("value"),
                            "domain": c.get("domain"), "path": c.get("path", "/")})
            else:
                out.append({"name": getattr(c, "name", None), "value": getattr(c, "value", None),
                            "domain": getattr(c, "domain", None), "path": getattr(c, "path", "/")})
        except Exception:
            continue
    return [c for c in out if c["name"]]


# ---------- تنزيل الصور من داخل جلسة المتصفح نفسها (إصلاح 403 لصور CDN الفرعي) ----------
# صور starzmanga تُخدَّم من نطاق فرعي (smanhwa.starzmanga.com) يرفض طلبات خارج المتصفح (403 HTML)
# حتى مع إعادة الكوكيز؛ التنزيل من داخل Chrome الذي اجتاز التحدّي يحمل بصمة TLS والكوكيز والـReferer كما هي.

# [إضافة — comix.to] خادم صور comix.to (lov.*.site) يرفض 403 أي طلب يحمل Referer (راجع تقرير comix-to-9398 →
# bypass_lab.image_cdn_probe: no_referer نجاح، referer_only/referer_cookies_ua فشل 403). fetch() داخل المتصفح
# يرسل Referer تلقائيًا؛ no_referer=True يضيف referrerPolicy:'no-referrer'. الافتراضي False = سلوك starzmanga كما هو.
def _fetch_opts(no_referer: bool) -> str:
    return "credentials: 'include', cache: 'no-store'" + (", referrerPolicy: 'no-referrer'" if no_referer else "")


def _fetch_img_js(url: str, no_referer: bool = False) -> str:
    return """(() => {
  window.__sbr = null;
  fetch(%s, {%s})
    .then(r => { if (!r.ok) throw new Error('status=' + r.status);
                 const ct = r.headers.get('content-type') || '';
                 return r.blob().then(b => ({b: b, ct: ct})); })
    .then(x => new Promise((res, rej) => { const fr = new FileReader();
        fr.onload = () => res({ct: x.ct, d: String(fr.result).split(',')[1] || ''});
        fr.onerror = () => rej(new Error('filereader')); fr.readAsDataURL(x.b); }))
    .then(x => { window.__sbr = JSON.stringify({ok: 1, ct: x.ct, d: x.d}); })
    .catch(e => { window.__sbr = JSON.stringify({ok: 0, e: String(e)}); });
  return 'started';
})()""" % (json.dumps(url), _fetch_opts(no_referer))


_POLL_IMG_JS = "(() => window.__sbr === null || window.__sbr === undefined ? '' : window.__sbr)()"


def _in_page_fetch(sb, url: str, timeout: float = 40.0, no_referer: bool = False) -> tuple[bytes | None, str]:
    """fetch() داخل الصفحة الحالية ثم استقصاء النتيجة (لا يعتمد على دعم await بواجهة التقييم)."""
    _sb_eval(sb, _fetch_img_js(url, no_referer))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.25)
        raw = _sb_eval(sb, _POLL_IMG_JS)
        if not raw or not isinstance(raw, str):
            continue
        try:
            data = json.loads(raw)
        except Exception:
            return None, "نتيجة fetch غير مقروءة"
        if not data.get("ok"):
            return None, str(data.get("e") or "فشل fetch")[:120]
        ct = (data.get("ct") or "").lower()
        if ct and not ct.startswith("image/"):
            return None, f"content-type غير صورة: {ct}"
        try:
            raw_bytes = base64.b64decode(data.get("d") or "")
        except Exception:
            return None, "base64 تالف"
        if len(raw_bytes) < 500:
            return None, f"جسم صغير جدًا ({len(raw_bytes)} بايت)"
        return raw_bytes, ""
    return None, "انتهت مهلة fetch"


_FETCH_MANY_JS_TPL = r"""((urls, conc) => {
  window.__sbm = {}; window.__sbn = 0; window.__sbtot = urls.length;
  let idx = 0;
  const one = async (u) => {
    try {
      const r = await fetch(u, {__OPTS__});
      if (!r.ok) throw new Error('status=' + r.status);
      const ct = r.headers.get('content-type') || '';
      const b = await r.blob();
      const d = await new Promise((res, rej) => { const fr = new FileReader();
        fr.onload = () => res(String(fr.result).split(',')[1] || ''); fr.onerror = () => rej(new Error('filereader'));
        fr.readAsDataURL(b); });
      window.__sbm[u] = JSON.stringify({ok: 1, ct: ct, d: d});
    } catch (e) { window.__sbm[u] = JSON.stringify({ok: 0, e: String(e)}); }
    window.__sbn++;
  };
  const worker = async () => { while (idx < urls.length) { const u = urls[idx++]; await one(u); } };
  for (let i = 0; i < conc; i++) worker();
  return 'started';
})"""


def _fetch_many_js(no_referer: bool = False) -> str:
    return _FETCH_MANY_JS_TPL.replace("__OPTS__", _fetch_opts(no_referer))


def _in_page_fetch_many(sb, urls: list[str], conc: int = SB_IMG_CONCURRENCY,
                        timeout: float = 90.0, no_referer: bool = False) -> dict[str, bytes]:
    """تنزيل متوازٍ (conc صور معًا) من داخل صفحة الفصل. يُعيد ما نجح فقط — الباقي يُعاد بالمسار المتسلسل."""
    out: dict[str, bytes] = {}
    if not urls:
        return out
    _sb_eval(sb, _fetch_many_js(no_referer) + "(" + json.dumps(urls) + "," + str(conc) + ")")
    deadline = time.monotonic() + timeout
    t_start, bad = time.monotonic(), 0
    while time.monotonic() < deadline:
        time.sleep(0.15)
        raw = _sb_eval(sb, "(() => JSON.stringify([window.__sbn || 0, window.__sbtot || 0]))()")
        try:
            n, tot = json.loads(raw) if isinstance(raw, str) else (0, 0)
        except Exception:
            n, tot = 0, 0
        if tot and n >= tot:
            break
        # الحالة اللحظية فُقدت (تنقّل/فشل بدء): لا جدوى من انتظار المهلة كاملة (90ث)
        bad = bad + 1 if not tot else 0
        if bad >= 20 and time.monotonic() - t_start > 3:
            break
    for u in urls:
        raw = _sb_eval(sb, "(() => (window.__sbm && window.__sbm[" + json.dumps(u) + "]) || '')()")
        if not raw or not isinstance(raw, str):
            continue
        try:
            data = json.loads(raw)
            if not data.get("ok"):
                continue
            ct = (data.get("ct") or "").lower()
            if ct and not ct.startswith("image/"):
                continue
            b = base64.b64decode(data.get("d") or "")
        except Exception:
            continue
        if len(b) >= 500:
            out[u] = b
    _sb_eval(sb, "(() => { try { delete window.__sbm; delete window.__sbn; delete window.__sbtot; } catch (e) {} return 1; })()")
    return out


SB_HTTP_DOWNLOAD = os.environ.get("SB_HTTP_DOWNLOAD", "true").strip().lower() == "true"


def _probe_http_download(urls: list[str], cookies: list, ua: str | None, referer: str,
                         no_referer: bool = False) -> bool:
    """[تسريع جذري] هل يمكن تنزيل الصور خارج المتصفح (curl_cffi بانتحال Chrome + كوكيز التحدّي)؟
    يُفحَص أول/وسط/آخر صورة؛ نجاحها كلها ← يتحرر المتصفح فورًا للفصل التالي وتُنزَّل الصور بالتوازي
    من بايثون. أي إخفاق ← الرجوع للتنزيل بالمتصفح (السلوك المضمون السابق)."""
    try:
        from curl_cffi import requests as cr
    except Exception:
        return False
    if not urls:
        return False
    sample = list(dict.fromkeys([urls[0], urls[len(urls) // 2], urls[-1]]))
    for u in sample:
        try:
            host = (urlparse(u).hostname or "").lower()
            pairs = []
            for c in cookies or []:
                d = (c.get("domain") or "").lstrip(".").lower()
                if c.get("name") and (not d or host == d or host.endswith("." + d)):
                    pairs.append(f"{c['name']}={c['value']}")
            # [تسريع — comix.to] CDN الصور نطاق مختلف عن نطاق الصفحة فلا كوكيز تطابقه أصلًا، وهو يقبل
            # الطلب بلا Referer وبلا كوكيز (تقرير image_cdn_probe) ← كان الفحص يفشل هنا دومًا فيُنزَّل
            # بالمتصفح (~9ث). الآن بوضع no_referer يُسمح بلا كوكيز؛ فشل الفحص الفعلي يرجع للمتصفح كالسابق.
            if not pairs and not no_referer:
                return False
            hdrs = {"Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
            if ua:      # ترويسة UA فارغة كانت تُلغي بصمة impersonate وتُسقط الفحص دومًا
                hdrs["User-Agent"] = ua
            if pairs:
                hdrs["Cookie"] = "; ".join(pairs)
            if not no_referer:      # comix.to: أي Referer ← 403 (تُحذَف الترويسة كليًا)
                hdrs["Referer"] = referer
            r = cr.get(u, headers=hdrs, timeout=12, impersonate="chrome")
            if not r.ok or not (r.headers.get("content-type", "").startswith("image/")) or len(r.content) < 500:
                return False
        except Exception:
            return False
    return True


def download_images_in_browser(sb, image_urls: list[str], page_url: str,
                               no_referer: bool = False) -> tuple[dict, dict]:
    """يُنزِّل كل الصور من داخل المتصفح. الطبقة 1: fetch من صفحة الفصل (Referer صحيح تلقائيًا).
    الطبقة 2 (إن منع CORS): فتح رابط الصورة كصفحة أعلى مستوى ثم fetch بنفس الأصل.
    يُعيد (url -> bytes, url -> سبب الفشل)."""
    got: dict[str, bytes] = {}
    errs: dict[str, str] = {}
    page_host = urlparse(page_url).netloc
    cur_host = page_host            # الأصل الذي تقف عليه الصفحة الآن
    uniq = list(dict.fromkeys(image_urls))
    try:
        got.update(_in_page_fetch_many(sb, uniq, no_referer=no_referer))
    except Exception:
        pass                        # أي خلل بالتوازي ← يكمل المسار المتسلسل أدناه كما كان
    # [تسريع] فشل التوازي كليًا لصور من نطاق مختلف (CORS) ← ننتقل مرة واحدة لنطاق الصور ونعيد التوازي
    # بنفس الأصل، بدل مسار متسلسل ينتقل ويستنزف ثانية انتظار لكل صورة.
    missing = [u for u in uniq if u not in got]
    if missing and urlparse(missing[0]).netloc != cur_host:
        try:
            try:
                sb.cdp.get(missing[0])
            except Exception:
                sb.activate_cdp_mode(missing[0])
            cur_host = urlparse(missing[0]).netloc
            time.sleep(0.3)
            same = [u for u in missing if urlparse(u).netloc == cur_host]
            got.update(_in_page_fetch_many(sb, same, no_referer=no_referer))
        except Exception:
            pass
    for u in uniq:
        if u in got:
            continue
        host = urlparse(u).netloc
        data, err = None, ""
        try:
            data, err = _in_page_fetch(sb, u, no_referer=no_referer)   # طبقة 1 (قد تُمنع بـCORS إن اختلف الأصل)
            if data is None and host != cur_host:
                # الطبقة 2: التنقل إلى نطاق الصورة نفسه ثم fetch بنفس الأصل
                try:
                    sb.cdp.get(u)
                except Exception:
                    try:
                        sb.activate_cdp_mode(u)
                    except Exception:
                        pass
                time.sleep(0.4)
                cur_host = host
                data, err2 = _in_page_fetch(sb, u, no_referer=no_referer)
                err = err2 or err
        except Exception as e:
            err = f"{type(e).__name__}: {e}"[:120]
        if data:
            got[u] = data
        else:
            errs[u] = err or "سبب غير معروف"
    return got, errs


def _norm_path(u: str) -> str:
    p = urlparse(u or "")
    return (p.netloc.lower().removeprefix("www.") + unquote(p.path).rstrip("/")).lower()


def _landed_on_requested(requested: str, current: str | None) -> bool:
    """هل المتصفح استقر فعلًا على صفحة الفصل المطلوبة (لا صفحة المانهوا/الرئيسية/404 بعد تحويل)؟
    نقارن host+path بعد إزالة الشرطة الأخيرة؛ ونسمح بامتداد المسار (مثل /ch-1/ ← /ch-1/page/2)."""
    if not current:
        return True   # تعذّر قراءة الرابط الحالي: لا نحكم بالفشل
    req, cur = _norm_path(requested), _norm_path(current)
    return (cur == req or cur.startswith(req + "/")
            or cur == req + "_1" or cur.startswith(req + "_1/"))


def _resolve_suffixed_chapter_url(sb, url: str, wait_sec: float) -> str | None:
    """بعض المواقع تنشر الفصل بلاحقة _1 (مثل /96/ ← /96_1/). نبني هذا الاحتمال الوحيد فقط
    (بدون أي زيارة إضافية)؛ والمستدعي يفتحه ويتحقق من وجود صور القراءة."""
    p = urlparse(url)
    path = p.path
    if not path.rstrip("/") or path.rstrip("/").endswith("_1"):
        return None
    new_path = path.rstrip("/") + "_1" + ("/" if path.endswith("/") else "")
    return p._replace(path=new_path).geturl()


def _is_thumbnail_url(u: str) -> bool:
    """مصغّرات ووردبريس (…-75x106.jpg) وشعارات الموقع: ليست صور فصل أبدًا."""
    return bool(re.search(r"-\d{2,4}x\d{2,4}\.(?:jpe?g|png|webp|gif)(?:\?|$)", u, re.I)) \
        or "/wp-content/uploads/starzmanga" in u.lower()


_READING_PROBE_JS = ("""(() => {
  const sel = '""" + _READING_IMG_SEL + """';
  let n = 0;
  document.querySelectorAll(sel).forEach(e => {
    const src = [e.currentSrc, e.getAttribute('data-src'), e.getAttribute('data-lazy-src'),
                 e.getAttribute('data-original'), e.getAttribute('src')]
                .find(x => x && !x.startsWith('data:')) || '';
    if (src && !src.startsWith('data:') && !/-\\d{2,4}x\\d{2,4}\\.(jpe?g|png|webp|gif)/i.test(src)) n++;
  });
  if (n === 0) window.scrollBy(0, Math.round(window.innerHeight * 0.6));
  return JSON.stringify({n: n, imgs: document.images.length, title: document.title.slice(0, 80),
    url: location.href, rc: !!document.querySelector('""" + _READING_RC_SEL + """'),
    ready: document.readyState});
})()""")


def _wait_reading_images(sb, timeout: float = 25.0, absent_grace: float | None = None) -> tuple[int, dict]:
    """ينتظر ظهور صور حاوية القراءة الفعلية في DOM (قد تُحقَن بالجافاسكربت متأخرة بعد حل التحدي).
    absent_grace: لو اكتمل تحميل الصفحة ولا حاوية قراءة إطلاقًا طوال هذه المدة ← خروج مبكر (فشل سريع).
    يُعيد (العدد، آخر تشخيص)."""
    deadline = time.monotonic() + timeout
    diag: dict = {}
    absent_since = None
    while True:
        raw = _sb_eval(sb, _READING_PROBE_JS)
        try:
            diag = json.loads(raw) if isinstance(raw, str) else {}
        except Exception:
            diag = {}
        if diag.get("n", 0) > 0:
            return int(diag["n"]), diag
        now = time.monotonic()
        if absent_grace and diag.get("ready") == "complete" and not diag.get("rc"):
            absent_since = absent_since or now
            if now - absent_since >= absent_grace:
                return 0, diag
        else:
            absent_since = None
        if now >= deadline:
            return 0, diag
        time.sleep(0.15)


# ---------- تشخيص الفشل: صور + HTML + تقرير لكل فصل لم ينجح، في zip واحد للتشغيلة ----------
SB_FAIL_CAPTURE = os.environ.get("SB_FAIL_CAPTURE", "true").strip().lower() == "true"
_DIAG_FILES: list[str] = []      # مسار الـzip نسبةً لـOUTPUT_DIR (يُدفَع عند الخروج)
_DIAG_STAGE: Path | None = None  # مجلد مؤقت خارج المستودع تُجمَع فيه الملفات قبل ضغطها


def _clicked_box() -> bool:
    return any("نقر فأرة" in n for n in _CLICK_LOG)


def _runner_ip_info() -> dict:
    try:
        d = requests.get("https://ipinfo.io/json", timeout=6).json()
        return {k: d.get(k) for k in ("ip", "org", "country")}
    except Exception:
        return {}


def _capture_failure(sb, url: str, res: dict) -> None:
    """لا يرمي استثناءً أبدًا: التشخيص لا يجوز أن يُفسد مسار الفشل الأصلي."""
    global _DIAG_STAGE
    if not SB_FAIL_CAPTURE:
        return
    try:
        p = urlparse(url)
        name = re.sub(r"[^A-Za-z0-9]+", "-", f"{p.hostname}{p.path}").strip("-")[-60:]
        name += "-" + hashlib.md5(url.encode()).hexdigest()[:6]
        rel_zip = f"diagnostics/sb-failures/run-{RUN_ID}.zip"
        zip_path = (OUTPUT_DIR / rel_zip).resolve()
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        if _DIAG_STAGE is None:
            _DIAG_STAGE = Path(tempfile.mkdtemp(prefix="sb-diag-"))
        out = _DIAG_STAGE

        title = str(_first_ok(sb, ["cdp.get_title", "get_title"], "") or "")
        html = str(_first_ok(sb, ["cdp.get_page_source", "get_page_source"], "") or res.get("html") or "")
        text = str(_sb_eval(sb, "(() => (document.body ? document.body.innerText : '').slice(0, 1500))()") or "")

        shot, shot_err = out / f"{name}.png", []
        for take in (lambda: sb.cdp.save_screenshot(shot.name, folder=str(out)),
                     lambda: sb.save_screenshot(shot.name, folder=str(out))):
            try:
                take()
            except Exception as e:
                shot_err.append(f"{type(e).__name__}: {e}"[:200])
            if shot.is_file() and shot.stat().st_size > 0:
                break
        has_shot = shot.is_file() and shot.stat().st_size > 0

        report = {
            "url": url,
            "final_url": _first_ok(sb, ["cdp.get_current_url", "get_current_url"], None),
            "error": res.get("error"),
            "title": title,
            "ray_id_at_click": _LAST.get("ray_at_click") or None,
            "ray_id_final": _ray(html) or None,
            "turnstile_in_html": "challenges.cloudflare.com" in html or "cf-turnstile" in html,
            "waited_sec": res.get("waited_sec"),
            "user_agent": _first_ok(sb, ["cdp.get_user_agent"], None),
            "cookie_names": sorted({c["name"] for c in _cookies_dict(sb)}),   # الأسماء فقط، لا القيم
            "runner_network": _runner_ip_info(),   # شبكة الخادم نفسه لا البروكسي
            "browser_proxy": os.environ.get("SB_PROXY", "").strip().split("@")[-1] or None,   # دون بيانات الدخول
            "warp_status": os.environ.get("WARP_STATUS") or "step_not_run",
            "visible_text": text,
            "solve_attempts": list(_CLICK_LOG),
            "timeline": list(_TIMELINE),
            "screenshot": shot.name if has_shot else None,
            "screenshot_errors": shot_err,
        }
        if _CLICK_SHOT.is_file():
            (out / f"{name}-after-click.png").write_bytes(_CLICK_SHOT.read_bytes())
        if html:
            (out / f"{name}.html").write_text(html[:500_000], encoding="utf-8", errors="replace")
        (out / f"{name}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        # يُعاد بناء الـzip من المجلد كاملًا، فيضم كل الفصول الفاشلة حتى الآن ويبقى سليمًا عند الإيقاف
        tmp_zip = zip_path.with_suffix(".zip.tmp")
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(out.iterdir()):
                z.write(f, f.name)
        os.replace(tmp_zip, zip_path)
        if rel_zip not in _DIAG_FILES:
            _DIAG_FILES.append(rel_zip)

        print(f"  [SB] error={res.get('error')!r} waited={report['waited_sec']} ray_at_click={report['ray_id_at_click']} ray_final={report['ray_id_final']}")
        print(f"     العنوان: {title!r} | الشبكة: {report['runner_network'].get('org')}")
        print(f"     نص الصفحة: {' '.join(text.split())[:300]}")
        print(f"     📦 التقرير: {zip_path}" + ("" if has_shot else f" (تعذّرت الصورة: {shot_err})"))
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(f"\n### ❌ {url}\n- `{res.get('error')}`\n")
                repo = os.environ.get("GITHUB_REPOSITORY")
                if repo and GIT_COMMIT_DIR:
                    try:
                        rel = zip_path.relative_to(Path(GIT_COMMIT_DIR).resolve()).as_posix()
                        fh.write(f"- [تنزيل التقرير (zip)](https://github.com/{repo}/raw/{GIT_BRANCH}/{rel})\n")
                    except ValueError:
                        pass
    except Exception as e:
        print(f"  ⚠️ [SB] تعذّر توثيق الفشل: {type(e).__name__}: {e}")


def _push_failure_diagnostics() -> None:
    """دفع ملفات التشخيص عند الخروج: يغطي كل الأوضاع (إنتاج/OCR/كامل) بعد انتهاء دفعاتها."""
    if not (_DIAG_FILES and ENABLE_INCREMENTAL_PUSH and GIT_COMMIT_DIR):
        return
    try:
        ok, msg = _commit_and_push_sync(GIT_COMMIT_DIR, GIT_BRANCH,
                                        f"تشخيص فشل SeleniumBase - {RUN_ID}", list(_DIAG_FILES))
        print(f"{'✅' if ok else '⚠️'} دفع التشخيص: {msg}")
    except Exception as e:
        print(f"⚠️ تعذّر دفع التشخيص: {type(e).__name__}: {e}")


atexit.register(_push_failure_diagnostics)


# ---------- نقر Turnstile مباشرة بالفأرة (صفحة التحدي الكاملة) ----------
# الإطار نفسه داخل shadow root مغلق؛ لكن حقل cf-turnstile-response وحاويته في DOM العادي، فنحدد الصندوق منهما.
_MARK_TURNSTILE_JS = """(() => {
  document.querySelectorAll('[data-sbcf]').forEach(e => e.removeAttribute('data-sbcf'));
  let n = document.querySelector('input[name="cf-turnstile-response"], [id^="cf-chl-widget"]');
  for (let i = 0; n && i < 5; i++, n = n.parentElement) {
    const r = n.getBoundingClientRect();
    if (r.width >= 250 && r.height >= 50 && r.height <= 110) {
      n.setAttribute('data-sbcf', '1');
      return JSON.stringify([Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]);
    }
  }
  return '';
})()"""
_CLICK_LOG: list[str] = []      # محاولات الحل للفصل الحالي (تُضاف لتقرير الفشل)
_CLICK_SHOT = Path(tempfile.gettempdir()) / f"sb-after-click-{os.getpid()}.png"


def _click_turnstile_box(sb) -> str:
    box = _sb_eval(sb, _MARK_TURNSTILE_JS)
    if not box:
        return "لم يُعثر على صندوق Turnstile في DOM"
    sb.cdp.bring_active_window_to_front()
    r = sb.cdp.get_gui_element_rect('[data-sbcf="1"]', timeout=2)      # إحداثيات الشاشة
    x = r["x"] + 22 + (random.uniform(-4, 4) if SB_HUMAN else 0)   # المربع أقصى يسار الودجت
    y = r["y"] + r["height"] / 2 + (random.uniform(-3, 3) if SB_HUMAN else 0)
    _human_mouse(sb, (x, y))
    _pause(0.25)
    sb.cdp.gui_click_x_y(x, y, timeframe=_jitter(0.27))
    _pause(2.5, 0.2)
    try:
        sb.cdp.save_screenshot(_CLICK_SHOT.name, folder=str(_CLICK_SHOT.parent))
    except Exception:
        pass
    return f"نقر فأرة على الشاشة ({x:.0f},{y:.0f}) — الصندوق بالصفحة {box}"


_RAY_RE = re.compile(r"Ray ID:\s*(?:<code>)?\s*([0-9a-f]{16})")
SB_AFTER_WAIT = max(20.0, float(os.environ.get("SB_AFTER_WAIT", "90") or 90))   # مهلة بعد كل نقرة/إعادة تحميل
SB_BOX_SETTLE = max(2.0, float(os.environ.get("SB_BOX_SETTLE", "6") or 6))       # ثبات المربع الجديد قبل نقره
SB_MAX_CLICKS = max(1, int(os.environ.get("SB_MAX_CLICKS", "3") or 3))
SB_QUIET_AFTER_CLICK = max(0.0, float(os.environ.get("SB_QUIET_AFTER_CLICK", "10") or 10))
SB_POLL_SEC = max(0.25, float(os.environ.get("SB_POLL_SEC", "1.5") or 1.5))
SB_PASSIVE_WAIT = max(0.0, float(os.environ.get("SB_PASSIVE_WAIT", "25") or 25))   # مراقبة صامتة قبل أي نقر (كما نجح التشخيص)
SB_PASSIVE_POLL = max(1.0, float(os.environ.get("SB_PASSIVE_POLL", "2.5") or 2.5))  # فاصل الفحص الخفيف أثناء الصمت
SB_WARMUP = os.environ.get("SB_WARMUP", "true").strip().lower() == "true"          # about:blank ثم cdp.get بدل فتح الرابط مباشرة
SB_FRESH_RETRIES = max(0, int(os.environ.get("SB_FRESH_RETRIES", "2") or 2))      # متصفح جديد كليًا عند رفض/تعليق التحدي
SB_FRESH_COOLDOWN = max(0.0, float(os.environ.get("SB_FRESH_COOLDOWN", "12") or 12))
SB_RELOAD_ON_CLEARANCE = os.environ.get("SB_RELOAD_ON_CLEARANCE", "false").strip().lower() == "true"
_TIMELINE: list[dict] = []
_LAST = {"rejected": False}   # Cloudflare بدّل التحدي بآخر جديد بعد النقر


def _ray(html: str) -> str:
    m = _RAY_RE.search(html or "")
    return m.group(1) if m else ""


def _has_clearance(sb) -> bool:
    try:
        return any(c["name"] == "cf_clearance" for c in _cookies_dict(sb))
    except Exception:
        return False


def _note_state(t: float, event: str, title: str, ray: str, clearance=None) -> None:
    """خط زمني خام يُضاف لتقرير الفشل."""
    _TIMELINE.append({"t": round(t, 1), "event": event, "title": title, "ray": ray, "cf_clearance": clearance})


def _wait_resolved(sb, wait_sec: float) -> tuple[bool, str, float]:
    t0 = time.monotonic()
    deadline = t0 + wait_sec
    next_solve = t0 + max(_jitter(6.0, 0.2), SB_PASSIVE_WAIT)
    solves, html, last_state = 0, "", None
    ray0, seen_ray, box_at, reloaded = "", "", None, False
    _LAST["rejected"], _LAST["ray_at_click"] = False, ""
    _TIMELINE.clear()
    _note_state(0.0, "start", "", "", _has_clearance(sb))
    while True:
        title = _cdp_only(sb, "get_title", "") or ""
        # مرحلة صمت: التشخيص الناجح لم ينقر ولم يستطلع المصدر؛ التحدي الصامت يمر وحده في ثوانٍ.
        # الاستطلاع المتكرر + النقر المبكر هما ما يُفشله. نفحص العنوان فقط ولا ننقر قبل انقضاء المهلة.
        if SB_PASSIVE_WAIT and not ray0 and time.monotonic() - t0 < SB_PASSIVE_WAIT \
                and (not title or "just a moment" in title.lower()):
            if time.monotonic() >= deadline:
                return False, "", round(time.monotonic() - t0, 2)
            time.sleep(_jitter(SB_PASSIVE_POLL, 0.15))
            continue
        html = _cdp_only(sb, "get_page_source", "") or ""
        # وجود حاوية القراءة دليل قاطع: عبارة مثل "just a moment" في تعليقات القرّاء كانت تُحسب تحديًا
        if html and "just a moment" not in title.lower() \
                and (_READING_HTML_RE.search(html) or not _looks_like_challenge_html(html)):
            return True, html, round(time.monotonic() - t0, 2)
        now = time.monotonic()
        ray = _ray(html)
        if (title, ray) != last_state:
            last_state = (title, ray)
            _note_state(now - t0, "state", title, ray)
        if now >= deadline:
            return False, html, round(now - t0, 2)
        # Ray جديد بعد النقر: ننتظر حتى تُفتح الصفحة أو يظهر مربع جديد (ثم ننقره)
        if ray0 and ray and ray != ray0:
            if ray != seen_ray:
                seen_ray, box_at = ray, None
                _note_state(now - t0, "new_ray", title, ray, _has_clearance(sb))
            if not reloaded and SB_RELOAD_ON_CLEARANCE and _has_clearance(sb):
                reloaded = True
                _pause(3.0, 0.2)
                try:
                    sb.cdp.get(sb.cdp.get_current_url())
                    _note_state(time.monotonic() - t0, "reload", title, ray, True)
                    deadline = max(deadline, time.monotonic() + SB_AFTER_WAIT)
                    _pause(SB_QUIET_AFTER_CLICK, 0.1)
                    continue
                except Exception as e:
                    _CLICK_LOG.append(f"reload: {type(e).__name__}: {e}"[:200])
            if _sb_eval(sb, _MARK_TURNSTILE_JS):
                if box_at is None:       # مهلة استقرار: قد يختفي المربع ويُحَل وحده
                    box_at = now + SB_BOX_SETTLE
                    _note_state(now - t0, "new_box", title, ray)
                elif now >= box_at:
                    if solves >= SB_MAX_CLICKS:
                        _LAST["rejected"] = True
                        return False, html, round(now - t0, 2)
                    ray0, next_solve = "", now          # انقر المربع الجديد الآن
            else:
                box_at = None
        if not ray0 and now >= next_solve and solves < SB_MAX_CLICKS:   # لا نقرة ثانية على التحدي نفسه
            clicked, had_clearance = True, _has_clearance(sb)   # قبل النقر
            try:                                    # فأرة حقيقية لا أحداث CDP
                note = _click_turnstile_box(sb)
                if note.startswith("لم يُعثر"):
                    _human_mouse(sb)
                    sb.cdp.gui_click_captcha()
                    note = "gui_click_captcha (فأرة حقيقية)"
            except Exception as e:
                clicked = False                     # لم تحدث نقرة: نعيد المحاولة لاحقًا
                note = f"{type(e).__name__}: {e}"[:200]
            solves += int(clicked)
            ray0 = _LAST["ray_at_click"] = ray if clicked else ""
            _CLICK_LOG.append(f"{solves}: {note}")
            print(f"  🖱️ [SB] محاولة الحل: {note}")
            next_solve = time.monotonic() + _jitter(3.0, 0.2)
            if clicked:
                deadline = max(deadline, time.monotonic() + SB_AFTER_WAIT)
            if clicked:     # صمت تام بعد النقر: لا أوامر CDP أثناء تقييم Cloudflare
                _note_state(time.monotonic() - t0, "click", title, ray, had_clearance)
                _pause(SB_QUIET_AFTER_CLICK, 0.1)
                continue
        time.sleep(_jitter(SB_POLL_SEC, 0.2))


def _fetch_one(sb, url: str, *, activated: bool, wait_sec: float, retries: int,
               download_images: bool, no_referer: bool = False) -> tuple[dict, bool]:
    """يجلب فصلًا واحدًا عبر متصفح مفتوح أصلًا. يُعيد (النتيجة، هل فُعِّل وضع CDP).
    res["fatal"]: فشل حتمي (لا حاوية قراءة/تحويل لصفحة أخرى) ← لا فائدة من إعادة المحاولة.
    res["restart"]: المتصفح نفسه مشتبه به (تحدٍّ لم يُحَل/انهيار) ← يُعاد تشغيله."""
    res = {"ok": False, "html": "", "images": [], "cookies": [], "user_agent": None,
           "error": None, "waited_sec": None}
    page_url = url
    _CLICK_LOG.clear()
    _CLICK_SHOT.unlink(missing_ok=True)
    _t0 = time.monotonic()
    host = urlparse(url).netloc
    if _REFUSED_HOSTS.get(host, 0) >= SB_HOST_GIVEUP:
        res["error"] = f"تُخطّي: {host} (عداد الفشل {_REFUSED_HOSTS[host]}/{SB_HOST_GIVEUP})"
        res["fatal"] = True
        return res, activated
    for attempt in range(1, retries + 2):
        try:
            if not activated:
                if SB_WARMUP:                       # نفس مسار التشخيص الناجح: about:blank ثم تنقّل CDP
                    try:
                        sb.activate_cdp_mode("about:blank")
                        _pause(1.5, 0.3)
                        sb.cdp.get(url)
                    except Exception:
                        sb.activate_cdp_mode(url)
                else:
                    sb.activate_cdp_mode(url)
                activated = True
            else:
                try:
                    sb.cdp.get(url)
                except Exception:
                    sb.activate_cdp_mode(url)
            cur0 = _first_ok(sb, ["cdp.get_current_url", "get_current_url"], None)
            if cur0 and urlparse(cur0).netloc == urlparse(url).netloc \
                    and not _landed_on_requested(url, cur0) and "challenge" not in cur0:
                time.sleep(2)
                try:
                    sb.cdp.get(url)
                except Exception:
                    pass
            ok, html, waited = _wait_resolved(sb, wait_sec)
            res["waited_sec"] = waited
            if not ok:
                res["restart"] = True
                res["fatal"] = True      # إعادة التحميل تبدأ التحدي من جديد
                if _LAST["rejected"]:    # رفض/حلقة تحدٍّ: الجلسة محروقة، لكن متصفحًا جديدًا قد يمر (قرار كلاودفلير احتمالي)
                    _REFUSED_HOSTS[host] = _REFUSED_HOSTS.get(host, 0) + 1
                    res["error"] = "تغيّر Ray ID بعد النقر وبقيت صفحة التحدي"
                else:
                    _REFUSED_HOSTS[host] = _REFUSED_HOSTS.get(host, 0) + 1
                    res["error"] = f"لم يُحَل التحدي خلال {wait_sec:.0f}ث"
                break
            res["ok"], res["html"] = True, html
            _REFUSED_HOSTS.pop(host, None)
            if waited > 2.5:                 # حركة الفأرة لها معنى بعد تحدٍّ فعلي فقط؛ الصفحة المُخلَّصة لا تحتاجها
                _pause(0.6, 0.5)
                _human_mouse(sb)
            cur_url = _first_ok(sb, ["cdp.get_current_url", "get_current_url"], None)
            res["final_url"] = cur_url
            if not _landed_on_requested(url, cur_url):
                res["ok"], res["fatal"] = False, True
                res["error"] = f"أُعيد التوجيه إلى صفحة أخرى: {cur_url}"
                break
            n_read, diag = _wait_reading_images(sb, 25.0, absent_grace=8.0)
            if n_read == 0 and not diag.get("rc"):
                # رابط الفصل الفعلي قد يحمل اللاحقة _1 (/96/ ← /96_1/) — نجربها مرة واحدة
                real = _resolve_suffixed_chapter_url(sb, url, wait_sec)
                if real:
                    print(f"  🔗 [SB] رابط الفصل الفعلي بلاحقة: {real}")
                    try:
                        sb.cdp.get(real)
                    except Exception:
                        sb.activate_cdp_mode(real)
                    ok3, html3, _w3 = _wait_resolved(sb, wait_sec)
                    if ok3:
                        html = html3
                    n_read, diag = _wait_reading_images(sb, 25.0, absent_grace=8.0)
                    if n_read > 0:
                        page_url = real
                        res["final_url"] = real
                    elif not diag.get("rc"):
                        res["ok"], res["fatal"] = False, True
                        res["error"] = "الرابط الأصلي ورابط _1 بلا حاوية قراءة — تخطّي الفصل"
                        print(f"  ⏭️ [SB] فشل {url} و{real} — الانتقال للفصل التالي")
                        break
            if n_read == 0:
                print(f"  ⚠️ [SB] حاوية القراءة فارغة — إعادة تحميل الصفحة. تشخيص: {diag}")
                try:
                    sb.cdp.get(page_url)
                except Exception:
                    sb.activate_cdp_mode(page_url)
                ok2, html2, _w = _wait_resolved(sb, wait_sec)
                if ok2:
                    html = html2
                n_read, diag = _wait_reading_images(sb, 25.0, absent_grace=8.0)
            if n_read == 0:
                res["ok"] = False
                res["error"] = f"لم تظهر صور الفصل في DOM (حاوية القراءة فارغة/غائبة) — تشخيص: {diag}"
                if not diag.get("rc"):
                    res["fatal"] = True
                    break
                _pause(3)
                continue
            _t1 = time.monotonic()
            dom_urls, infos = collect_dom_images_sb(sb, page_url)
            _t2 = time.monotonic()
            if dom_urls:
                res["images"] = dom_urls
            else:
                fb = [u for u in extract_images_from_html(html, page_url) if not _is_thumbnail_url(u)]
                res["images"] = fb
            res["dom_image_info"] = infos[:60]
            try:
                html = _first_ok(sb, ["cdp.get_page_source", "get_page_source"], html) or html
                res["html"] = html
            except Exception:
                pass
            res["cookies"] = _cookies_dict(sb)
            res["user_agent"] = _first_ok(sb, ["cdp.get_user_agent"], None)
            if not res["user_agent"]:
                try:
                    res["user_agent"] = sb.cdp.evaluate("navigator.userAgent")
                except Exception:
                    pass
            if res["images"] and download_images and SB_HTTP_DOWNLOAD \
                    and _probe_http_download(res["images"], res["cookies"], res["user_agent"], page_url,
                                          no_referer=no_referer):
                print(f"  🚀 [SB] التنزيل خارج المتصفح (curl_cffi) — المتصفح حرّ للفصل التالي ({len(res['images'])} صورة)"
                      f" | فتح+حل+انتظار {_t1-_t0:.1f}ث | جمع الروابط {_t2-_t1:.1f}ث")
                res["image_bytes"], res["image_errors"] = {}, {}
            elif res["images"] and download_images:
                try:
                    _t3 = time.monotonic()
                    got, errs = download_images_in_browser(sb, res["images"], page_url, no_referer=no_referer)
                    print(f"  ⏱️ [SB] فتح+حل+انتظار {_t1-_t0:.1f}ث | جمع الروابط {_t2-_t1:.1f}ث | تنزيل {time.monotonic()-_t3:.1f}ث")
                    res["image_bytes"], res["image_errors"] = got, errs
                    print(f"  🌐 [SB] تنزيل بالمتصفح: {len(got)}/{len(res['images'])} صورة"
                          + (f" — أول سبب فشل: {next(iter(errs.values()))}" if errs else ""))
                    more = _cookies_dict(sb)
                    seen = {(c["name"], c.get("domain")) for c in res["cookies"]}
                    res["cookies"] += [c for c in more if (c["name"], c.get("domain")) not in seen]
                except Exception as e:
                    res["image_errors"] = {"*": f"{type(e).__name__}: {e}"[:200]}
            if res["images"]:
                res["error"] = None
                break
            res["ok"], res["error"] = False, "صفحة بلا صور بعد حل التحدي"
        except Exception as e:
            res["ok"] = False
            res["error"] = f"{type(e).__name__}: {e}"[:300]
            res["restart"] = True      # استثناء غير متوقع ← المتصفح مشتبه به
        if attempt <= retries:
            _pause(3 * attempt)
    if res.get("ok") and not res.get("images"):
        res["ok"] = False
    if res.get("ok"):
        res.pop("restart", None)
    else:
        _capture_failure(sb, url, res)      # قبل أن يُعاد تشغيل المتصفح وتضيع الصفحة
    return res, activated


def _egress_tz(proxy: str | None) -> str | None:
    """المنطقة الزمنية الحقيقية لعنوان الخروج (مباشر أو عبر البروكسي) من ipinfo. None عند أي فشل.
    [من run4] المنطقة New_York كانت تخالف عنوانًا في شيكاغو/تكساس — تناقض IP↔TZ إشارة بوت معروفة."""
    import subprocess
    cmd = ["curl", "-s", "-m", "8"]
    if proxy:
        px = proxy if "://" in proxy else "http://" + proxy
        cmd += ["-x", px.replace("socks5://", "socks5h://", 1)]
    try:
        out = subprocess.run(cmd + ["https://ipinfo.io/json"], capture_output=True, text=True, timeout=12).stdout
        tz = (json.loads(out).get("timezone") or "").strip()
        return tz if re.fullmatch(r"[A-Za-z_]+/[A-Za-z_+\-0-9/]+", tz) else None
    except Exception:
        return None


def _sb_kwargs(proxy: str | None) -> dict:
    kw = {"uc": True, "test": True, "locale": "en", "xvfb": True}
    # من التشخيص: WebGL معدوم على خادم بلا GPU، والمنطقة الزمنية UTC تخالف موقع عنوان الخروج
    if os.environ.get("SB_SOFT_WEBGL", "true").strip().lower() == "true":
        kw["chromium_arg"] = "--use-gl=angle,--use-angle=swiftshader,--enable-unsafe-swiftshader,--ignore-gpu-blocklist"
    proxy = proxy or os.environ.get("SB_PROXY", "").strip() or None   # user:pass@host:port
    tz = os.environ.get("SB_TZ", "auto").strip()      # auto = من عنوان الخروج؛ قيمة صريحة تتغلّب؛ فارغ = بلا ضبط
    if tz == "auto":
        tz = _egress_tz(proxy) or "America/New_York"
        print(f"  🕒 [SB] المنطقة الزمنية من عنوان الخروج: {tz}")
    if tz:
        os.environ["TZ"] = tz          # يرثها Chrome عند إطلاقه
    if proxy:
        kw["proxy"] = proxy
    return kw


def fetch_pages_via_seleniumbase(urls: list[str], *, wait_sec: float = DEFAULT_WAIT_SEC,
                                 proxy: str | None = None, retries: int = 2,
                                 download_images: bool = False, no_referer: bool = False) -> dict:
    """متصفح واحد لكل الروابط تسلسليًا (cf_clearance تبقى صالحة فيُحَل التحدي مرة واحدة غالبًا)."""
    from seleniumbase import SB
    results: dict = {}
    _REFUSED_HOSTS.clear()
    with SB(**_sb_kwargs(proxy)) as sb:
        activated = False
        for i, url in enumerate(urls):
            if i:
                _pause(SB_PAGE_DELAY, 0.6)
            res, activated = _fetch_one(sb, url, activated=activated, wait_sec=wait_sec,
                                        retries=retries, download_images=download_images,
                                        no_referer=no_referer)
            results[url] = res
    return results


class _SBSingle:
    """متصفح SeleniumBase دائم عبر فصول التشغيلة كلها (يُحَل التحدي مرة واحدة بدل كل فصل).
    كل العمليات تُنفَّذ على خيط واحد مخصَّص (واجهة CDP المتزامنة لا تُستعمل من خيوط متعددة).
    يُعاد تشغيل المتصفح تلقائيًا: كل SB_RECYCLE_EVERY فصل، أو بعد فشل يُشتبه فيه المتصفح نفسه."""

    def __init__(self, proxy: str | None = None, recycle_every: int = SB_RECYCLE_EVERY):
        self._proxy, self._recycle = proxy, recycle_every
        self._ex = None
        self._cm = self._sb = None
        self._activated, self._count = False, 0

    def _run(self, fn, *a, **k):
        if self._ex is None:
            from concurrent.futures import ThreadPoolExecutor
            self._ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sb-session")
        return self._ex.submit(fn, *a, **k).result()

    def _start(self):
        from seleniumbase import SB
        self._cm = SB(**_sb_kwargs(self._proxy))
        self._sb = self._cm.__enter__()
        self._activated, self._count = False, 0

    def _stop(self):
        cm, self._cm, self._sb = self._cm, None, None
        if cm is not None:
            try:
                cm.__exit__(None, None, None)
            except Exception:
                pass

    def _job(self, url, wait_sec, retries, download_images, no_referer=False):
        if self._sb is not None and self._count >= self._recycle:
            self._stop()
        if self._sb is None:
            self._start()
        elif self._count:
            _pause(SB_PAGE_DELAY, 0.6)
        res, self._activated = _fetch_one(self._sb, url, activated=self._activated, wait_sec=wait_sec,
                                          retries=retries, download_images=download_images,
                                          no_referer=no_referer)
        self._count += 1
        if res.get("restart") and not res.get("ok"):
            self._stop()
        return res

    def fetch(self, url: str, *, wait_sec: float = DEFAULT_WAIT_SEC, retries: int = 2,
              download_images: bool = False, no_referer: bool = False) -> dict:
        host = (urlparse(url).hostname or "").lower().removeprefix("www.")
        if _UNSOLVABLE_COUNT.get(host, 0) >= SB_UNSOLVABLE_LIMIT:
            return {"ok": False, "fatal": True, "html": "", "images": [], "cookies": [], "user_agent": None,
                    "waited_sec": 0,
                    "error": f"تخطٍّ فوري: {host} فشل تحدّيه {SB_UNSOLVABLE_LIMIT} فصولًا متتالية بهذه التشغيلة"}
        res = self._run(self._job, url, wait_sec, retries, download_images, no_referer)
        for k in range(1, SB_FRESH_RETRIES + 1):
            if res.get("ok") or not res.get("restart"):
                break
            print(f"  🔄 [SB] تحدٍّ غير محلول — متصفح جديد بملف نظيف ({k}/{SB_FRESH_RETRIES}) بعد تبريد {SB_FRESH_COOLDOWN:.0f}ث")
            time.sleep(_jitter(SB_FRESH_COOLDOWN, 0.3))
            _REFUSED_HOSTS.pop(host, None)
            res = self._run(self._job, url, wait_sec, retries, download_images, no_referer)
        if res.get("ok"):
            _UNSOLVABLE_COUNT.pop(host, None)
        elif "لم يُحَل التحدي" in (res.get("error") or ""):
            _UNSOLVABLE_COUNT[host] = _UNSOLVABLE_COUNT.get(host, 0) + 1
        return res

    def fetch_bytes(self, urls: list[str], no_referer: bool = False) -> dict:
        """احتياطي: تنزيل صور بعينها من داخل المتصفح الحالي (لما فشل تنزيلها خارجه)."""
        if self._sb is None:
            return {}
        return self._run(lambda: _in_page_fetch_many(self._sb, list(urls), conc=4, timeout=60.0,
                                                           no_referer=no_referer))

    def close(self):
        if self._ex is None:
            return
        try:
            self._run(self._stop)
        except RuntimeError:
            self._stop()      # عند إغلاق المفسّر (atexit/sys.exit) لا يقبل المجمّع مهامًا — إغلاق مباشر
        finally:
            self._ex.shutdown(wait=False)
            self._ex = None



class SBSession:
    """مجمّع متصفحات: SB_PARALLEL جلسة مستقلة. كل جلسة تعمل على خيطها وتُعاد تدويرها وحدها.
    الجلسة الأولى تعمل منفردة حتى أول نتيجة (لا حلّان متزامنان للتحدي من نفس العنوان)، ثم تنضم البقية."""

    def __init__(self, proxy: str | None = None, recycle_every: int = SB_RECYCLE_EVERY):
        import queue
        self._all = [_SBSingle(proxy, recycle_every) for _ in range(SB_PARALLEL)]
        self._pool = queue.Queue()
        for s_ in self._all:
            self._pool.put(s_)
        self._tl = threading.local()
        self._warm = threading.Event()
        self._first = threading.Lock()
        self._first_taken = False

    def fetch(self, url: str, **kw) -> dict:
        with self._first:
            leader = not self._first_taken
            self._first_taken = True
        if not leader and not self._warm.is_set():
            self._warm.wait(150)          # انتظار نتيجة أول فصل قبل فتح متصفح ثانٍ
        s_ = self._pool.get()
        self._tl.last = s_
        try:
            return s_.fetch(url, **kw)
        finally:
            self._pool.put(s_)
            if leader:
                self._warm.set()

    def fetch_bytes(self, urls: list[str], no_referer: bool = False) -> dict:
        s_ = getattr(self._tl, "last", None) or self._all[0]
        return s_.fetch_bytes(urls, no_referer=no_referer)

    def close(self):
        for s_ in self._all:
            try:
                s_.close()
            except Exception:
                pass

def build_requests_session(page_result: dict) -> requests.Session:
    """جلسة requests بنفس كوكيز/UA المتصفح (لتحميل الصور لو CDN الصور خلف التحدي أيضًا)."""
    s = requests.Session()
    if page_result.get("user_agent"):
        s.headers["User-Agent"] = page_result["user_agent"]
    for c in page_result.get("cookies") or []:
        s.cookies.set(c["name"], c["value"], domain=c.get("domain") or "", path=c.get("path") or "/")
    return s


# ───────── تجميع دفعات git (سجل #569: دفع منفصل لكل فصل ≈ 58 عملية fetch/commit/push متسلسلة) ─────────
# الدفع النهائي ("دفع نهائي …") وتشخيص الفشل لا يُؤجَّلان أبدًا؛ والفصول المؤجَّلة تبقى في manifest المحلي
# وتُدفَع مع أول دفعة تالية أو الدفع النهائي أو الدفع الاحتياطي بالـworkflow.
import compress_chapters as _cc

_PUSH = {"pending": 0, "t": time.monotonic(), "remote": None}
_orig_push = _cc._commit_and_push_sync
_orig_read_remote = _cc._read_remote_manifest_sync


def _will_defer() -> bool:
    return (PUSH_BATCH > 1 and _PUSH["pending"] + 1 < PUSH_BATCH
            and time.monotonic() - _PUSH["t"] < PUSH_MAX_AGE)


def _batched_push(commit_dir, branch, message, allowed_paths, max_attempts=5):
    if PUSH_BATCH <= 1 or not str(message).startswith("إضافة"):
        res = _orig_push(commit_dir, branch, message, allowed_paths, max_attempts)
        if res[0]:
            _PUSH.update(pending=0, t=time.monotonic())
        return res
    if _will_defer():
        _PUSH["pending"] += 1
        return True, f"تأجيل الدفع ({_PUSH['pending']}/{PUSH_BATCH - 1} بالدفعة)"
    res = _orig_push(commit_dir, branch, message, allowed_paths, max_attempts)
    if res[0]:
        _PUSH.update(pending=0, t=time.monotonic())
    return res


def _cached_read_remote(commit_dir, branch):
    if _will_defer() and _PUSH["remote"] is not None:
        return _PUSH["remote"]            # لا fetch عند التأجيل
    r = _orig_read_remote(commit_dir, branch)
    if r is not None:
        _PUSH["remote"] = r
    return r


# عند التشغيل كسكربت (python compress_chapters.py) تكون وحدة التنفيذ الفعلية هي __main__ لا نسخة مستورَدة ثانية
for _mod in {id(m): m for m in (_cc, sys.modules.get("__main__")) if m is not None and hasattr(m, "_commit_and_push_sync")}.values():
    _mod._commit_and_push_sync = _batched_push
    _mod._read_remote_manifest_sync = _cached_read_remote
