#!/usr/bin/env python3
"""
يقرأ قائمة روابط فصول (سطر لكل رابط) من متغيرات البيئة، يستخرج روابط الصور،
يحمّلها، يضغطها فعليًا بمكتبة Pillow، ويحفظها في مجلد الإخراج مع ملف
manifest.json يصف كل مانهوا وفصولها وروابط صورها النهائية.

============================== بروفايلات المواقع ==============================
- azorafly    → HTTP مباشر بدون متصفح إطلاقًا (معالجة متزامنة محدودة).
- mangatuk    → متصفح حقيقي، لقطة واحدة بدون تمرير، بدون فلترة ودجات.
- mangatime   → متصفح حقيقي + تمرير تراكمي إجباري + فلترة ودجات.
- olympustaff → متصفح حقيقي (يجتاز Cloudflare تلقائيًا)، بدون تمرير، مع فلترة
                ودجات.
- procomic    → HTTP مباشر. لا توجد وسوم <img> فعلية بالـHTML الخام إطلاقًا؛
                الصور تصل فقط عبر آخر ملاذ نصي عام (JSON/script مُضمَّن).
                تُطبَّق تصفية allowlist صارمة بنمط '/pN/' بمسار الرابط
                لاستبعاد صورة OG/SEO المصغّرة ونسخة CDN المكررة لصفحة1، مع
                فرز الصفحات برقمها الفعلي بدل ترتيب ظهورها بالنص الخام.
- auto        → السلوك العام الآمن الافتراضي.
================================================================================

============================== وضع التشخيص (DIAGNOSTIC_MODE) — موسّع ==========
يفحص كل رابط مُدخَل بخمس مراحل مستقلة (لا يُنزّل/يضغط أي فصل فعليًا):

  ① فحص HTTP خام — نفس أسلوب azorafly، لمعرفة هل الصور موجودة بالـHTML الثابت.

  ② فحص متصفح كامل — منحنى نمو عدد الصور بثلاث لحظات، مطابقة المحددات
     الحالية، فلترة الودجات، توزيع النطاقات، لقطة شاشة مرجعية.

  ③ فحص حماية السرقة (hotlink) على صورة عينة — مباشر بلا جلسة مقابل عبر
     جلسة المتصفح.

  ④ [جديد] ملف تعريف الحماية الكامل — يجمع من كل ما سبق:
     - تصنيف اسم مزوّد الحماية تحديدًا (Cloudflare/PerimeterX/DataDome/
       Imperva/Akamai/hCaptcha/reCAPTCHA/Sucuri/جدار مانع إعلانات) بمطابقة
       توقيعات نصية معروفة على HTML الثابت وعنوان/جسم صفحة المتصفح معًا.
     - رصد طلبات الشبكة الفعلية أثناء تحميل الصفحة بالمتصفح مقابل نطاقات
       معروفة لكل مزوّد — دليل مباشر أدق من مطابقة النص وحدها.
     - جدار مانع الإعلانات (إن وُجد): قياس فعلي (لا تخمين) لعدد الثواني
       حتى يصبح زر التجاوز قابلًا للضغط، ثم ضغطه وإعادة قياس عدد الصور
       بعده للتأكد من ظهور المحتوى الحقيقي.
     - اختبار إعادة استخدام الكوكيز: بعد أي تحدٍّ يحلّه المتصفح، تُجرَّب
       نفس الكوكيز بطلب HTTP عادي بدون متصفح — يجاوب: هل حل التحدي مرة
       واحدة بالمتصفح ثم HTTP سريع لكل الفصول التالية استراتيجية ممكنة؟
     - ترويسات موسّعة: retry-after, x-sucuri-id, x-datadome, x-iinfo
       (Incapsula), cf-cache-status, cf-mitigated.

  ⑤ [جديد] فحص تحديد المعدل (Rate Limiting) — عدة طلبات HTTP سريعة متتالية
     لنفس الرابط، رصد 429/403 أو ترويسة Retry-After — يفيد تحديد
     HTTP_CONCURRENCY الآمن لهذا الموقع تحديدًا بدل التخمين.

نتيجة كل هذا: بيانات خام تفصيلية فقط (لا توصية آلية مُركَّبة — لا يوجد بالكود
أي دالة تُركِّب قرار fetch_mode/do_scroll/do_widget_filter النهائي من هذه
الحقول؛ القرار يُتَّخذ يدويًا بقراءة التقرير، تحديدًا: هل static_probe يفشل
بثبات؟ هل images_at_t0 يساوي images_after_wait (لا حاجة تمرير)؟ هل
widget_excluded_count > 0 بثبات (يلزم فلتر ودجات)؟)، مع ملف JSON تفصيلي +
لقطة شاشة لكل رابط في output/diagnostics، مرفوعة كأرتيفاكت GitHub Actions
مستقل، ومدفوعة لفرع output. كما يُبنى أرشيف zip خاص بهذه التشغيلة فقط
(output/diagnostics/runs/run-<RUN_ID>.zip، راجع قسم الإضافات أدناه) برابط
raw.githubusercontent.com مباشر — يعمل تنزيله بلا تسجيل دخول، بما يشمل
أندرويد حيث تنزيل أرتيفاكت GitHub Actions غير موثوق دومًا.
================================================================================

ملاحظات تصميم عامة أخرى (تراكمت من التشخيص الفعلي عبر المحادثة):

1) لا يعتمد أي مسار متصفح على "networkidle" لاعتبار الصفحة جاهزة.
2) الحكم بنجاح/فشل تحميل صفحة يعتمد على وجود صور مستخرجة فعليًا، لا حدث goto.
3) الصورة يُتحقق من عرضها وطولها معًا قبل الضغط (حد WebP الصارم 16383 بكسل).
4) manifest.json يُدمَج مع أحدث نسخة بعيدة، ويشمل كل نتائج التشغيلة المتراكمة
   حتى هذه اللحظة (لا الفصل الحالي وحده) لتفادي فقدان صامت لفصول سابقة.
5) استراتيجية إعادة محاولة الدفع: fetch + reset مختلط، بدل git rebase الهش.
6) الدفع التدريجي محمي بقفل asyncio.Lock واحد مشترك حتى مع HTTP بالتوازي.
7) كل فصل معزول بـtry/except في حلقة المعالجة الرئيسية.
8) لكل تشغيلة manifest مستقل خاص بها: output/runs/run-<RUN_ID>.json — لا
   يُدمَج مع الأرشيف الرئيسي ولا يؤثر عليه، والصور نفسها مشتركة بلا نسخ.
9) المطابقة بمنطق الدمج على sourceUrl/num الفعلي لا chNum المشتق (يتصادم
   لأي فصل رقمه غير عددي بحت).
10) رابط مكرر بالمدخلات يُستبعد (مهم خصوصًا مع HTTP_CONCURRENCY لمنع تعارض
    كتابة ملفات فعلي على نفس مجلد الفصل من نسختين متزامنتين).

================================== إصلاحات ====================================
[تصحيح حرج ١] عمليات git (add/read remote manifest) كانت تستخدم المسار
  الحرفي الثابت "output" بدل احترام OUTPUT_DIR القابل للتخصيص عبر متغير
  بيئة. أي تشغيلة بـOUTPUT_DIR مختلف كانت تفقد نتائجها بصمت (git لا يجد
  تغييرات لأنه يراقب مجلدًا فارغًا). الآن تُستخدم OUTPUT_DIR فعليًا،
  ومسار الدفع نسبي لمجلد GIT_COMMIT_DIR (يُتحقق من أن OUTPUT_DIR فرع من
  GIT_COMMIT_DIR وإلا يُبلَّغ الخطأ بوضوح بدل فشل صامت).
[تصحيح حرج ٢] استخراج الصور من <noscript> (بمساري HTTP والمتصفح) كان يثق
  بأول كتلة noscript تحوي أي <img> دون تحقق، فقد يخطف بكسل تتبع/تحليلات لا
  علاقة له بالمحتوى ويُسقط الاستخراج الحقيقي بصمت. الآن يُشترط عدد أدنى من
  الصور (MIN_NOSCRIPT_IMAGES) قبل اعتماد نتيجة noscript كمصدر نهائي، وإلا
  يُتابَع للطرق الأخرى (data-src / src عادي).
[تصحيح حرج ٣] عمليات git الفرعية (fetch/show/add/commit/push) لم تكن
  محمية من استثناءات غير متوقعة (git غير مثبت، GIT_COMMIT_DIR ليس
  مستودعًا، صلاحيات...) فتوقف السكربت كاملًا بدل معالجة الخطأ بلطف. الآن
  _run_git تُغلَّف بـtry/except وتُرجع نتيجة فاشلة واضحة بدل رمي استثناء.
[إضافة موقع جديد — procomic] تشخيص فعلي (JSON مرفق من المستخدم على رابط
  فصل حقيقي) كشف أن procomic.net لا يملك وسوم <img> فعلية بالـHTML الخام
  إطلاقًا (noscript/data-src/plain-src كلها صفر) — الصور تصل فقط عبر آخر
  ملاذ نصي عام بـextract_images_from_html (مسح regex على النص الخام يلتقط
  روابط JSON مُضمَّن مسبقًا، نمط شائع بتطبيقات SSR كـNext.js). كذلك فحص
  المتصفح الكامل غير موثوق هنا (191 صورة بعد التمرير، 0 منها طابق أي محدد
  محتوى معروف، وغالبيتها أيقونات واجهة procomic.net نفسه + صورة إعلان من
  s3.pubfuture.com). الاستخراج النصي العام رغم نجاحه يُرجع مزيجًا يحتاج
  تصفية: صورة OG/SEO مصغّرة واحدة (لا علاقة لها بصفحات الفصل)، ونسخة
  معاينة مكررة لصفحة1 على cdn3.procomic.net (نفس اسم الملف الأساسي، لكن
  بمسار بلا مجلد صفحة 'pN'، بعكس كل صور المحتوى الحقيقية التي تمر حصرًا
  عبر app.procomic.net/chapters/{manga}/{chapter}/pN/...). أُضيفت آلية
  allowlist عامة قابلة لإعادة الاستخدام لأي بروفايل مستقبلي مشابه
  (http_content_pattern) بدل حل مخصص صلب لـprocomic وحده — راجع
  _apply_http_content_filter و_page_number_from_url أدناه.
[تصحيح حرج ٤] عند تعارض دفع (push غير fast-forward بسبب تشغيلة GitHub
  Actions أخرى منفصلة دفعت بينما هذه التشغيلة كانت تعالج)، منطق إعادة
  المحاولة كان يعمل: fetch ثم "git reset origin/<branch>" (ينقل الفهرس
  ليطابق البعيد الجديد بلا لمس القرص إطلاقًا) ثم "git add <مجلد الإخراج
  كامل>". المشكلة: لو التشغيلة الأخرى الناجحة أضافت ملفات (runs/run-
  <معرّف آخر>.json، أو صور فصل مانهوا مختلف) غير موجودة على قرص هذه
  التشغيلة (كل تشغيلة worktree مستقل من الصفر)، فإن "git add" (يشمل رصد
  الحذف ضمنيًا منذ git 2.0) كان يعتبرها "محذوفة" من القرص ويُدرج حذفها
  بالـcommit التالي — فيُدفَع هذا الحذف فعليًا، ماحيًا بصمت نتيجة تشغيلة
  أخرى ناجحة تمامًا (لوحظ فعليًا: ملف runs/run-<id>.json لتشغيلة نجحت
  ودفعت بنجاح حسب سجلّها الخاص، اختفى لاحقًا من الفرع البعيد). محاولة
  الإصلاح الأولى قيّدت "git add" بعد reset فقط (عبر git diff --name-only
  المُلتقَط بعد أول commit)، لكنها تركت أول "git add" بكل استدعاء (قبل أي
  تعارض) بلا تقييد.
[تصحيح حرج ٥] اكتُشف أن تصحيح ٤ غير مكتمل: بعد أول تعارض يُحلّ بنجاح ضمن
  نفس التشغيلة (فصل رقم 1 مثلًا)، يصبح HEAD المحلي يطابق origin عند لحظة
  الـreset — وهو يتضمن بالفهرس ملفات تشغيلات أخرى (runs/run-<آخر>.json…)
  غائبة فعليًا عن قرص هذا الـworktree. عند اكتمال الفصل التالي (استدعاء
  جديد لـ_commit_and_push_sync عبر push_now)، أول "git add <مجلد الإخراج
  كامل>" بذلك الاستدعاء (غير المحمي بمنطق ٤، لأنه قبل أي reset في هذا
  الاستدعاء تحديدًا) يقارن القرص بهذا الفهرس "الملوَّث"، يعتبر تلك الملفات
  محذوفة، ويدفع حذفها — أحيانًا من أول محاولة push دون حتى المرور بمسار
  إعادة المحاولة، أي بصمت أشد. الإصلاح الجذري: التخلي كليًا عن أي
  "git add <مجلد>" (بأي موضع، أول إضافة أو بعد reset) واستبداله بقائمة
  مسارات صريحة (whitelist) تُبنى من بيانات التشغيلة نفسها لا من فحص فرق
  git التفاعلي: manifest.json + runs/run-<RUN_ID>.json + مجلد كل فصل
  كُتب فعليًا ضمن `results` حتى هذه اللحظة (وفي وضع التشخيص: مجلد
  diagnostics بكامله فقط). _commit_and_push_sync أصبحت تتطلب allowed_paths
  (نسبية لـOUTPUT_DIR) صراحةً من كل مستدعٍ، وتُستخدم نفس القائمة في كل
  عمليات git add بلا استثناء — أول إضافة وإعادة المحاولة بعد reset على حد
  سواء — فلا تُلمَس إطلاقًا أي مسارات لم تكتبها هذه التشغيلة، بصرف النظر
  عن حالة الفهرس بعد أي عدد من عمليات reset.
  (خطوة "دفع احتياطي نهائي" بملف الـworkflow لا تزال تستخدم "git add
  output" غير المقيّد بالكامل — إصلاحها بند منفصل لاحق).
[إضافة — أرشيف zip لتقارير التشخيص خاص بكل تشغيلة] output/diagnostics/
  يتراكم عبر التشغيلات (worktree يسحب فرع output الحالي بتاريخه كاملًا قبل
  التشغيل)، فلا هو ولا artifact الأكشن يمثلان فعليًا "هذه التشغيلة فقط" —
  فقط summary.json كان مضبوطًا هكذا. أُضيف output/diagnostics/runs/run-
  <RUN_ID>.zip (نفس نمط RUN_MANIFEST_RELPATH للفصول) يجمع حصرًا: summary.json
  + تقرير كل رابط بهذه التشغيلة + لقطتَي شاشته (الفحص الأول والثاني)، عبر
  حقل diagnostic_run_files المُسجَّل داخل كل report (لا بإعادة تخمين slug
  المبني جزئيًا على hash() العشوائي البذرة لكل عملية بايثون). الهدف رابط
  raw.githubusercontent.com مباشر بلا تسجيل دخول يُنزَّل بموثوقية على
  أندرويد، بعكس تنزيل أرتيفاكت GitHub Actions المعتمد على واجهة/جلسة الموقع
  (يبقى الأخير متاحًا كنسخة احتياطية، لم يُحذف).
[فصل بنيوي — تقسيم الملف لثلاثة] كان هذا الملف يحوي أيضًا قسم استخراج
  النص (OCR) وقسم التشخيص الموسّع كاملَين. فُصلا الآن لملفين شقيقين مستقلين
  (نفس مجلد هذا الملف تحديدًا — الـworkflow يشغّل "python compress_
  chapters.py" مباشرة بلا مسار حزمة، فالاستيراد البسيط يتطلب ذلك):
    - ocr_extraction.py  → قسم استخراج النص الإنجليزي (PaddleOCR) بالكامل.
    - diagnostics.py     → قسم التشخيص الموسّع بالكامل، ومعه 5 دوال كانت هنا
      (تاريخ التشخيص + معلومات الشبكة/TLS) لأنها لا تُستخدَم إلا منه.
  هذا الملف (compress_chapters.py) بقي هو النواة المشتركة + نقطة الدخول
  main() فقط. الاستيراد من الملفين الجديدين مؤجَّل (lazy) داخل main() نفسها
  لتفادي استيراد دائري — راجع التعليق عند نقطتَي DIAGNOSTIC_MODE/
  OCR_EXPERIMENT_MODE بالأسفل. فصل بنيوي بحت — لا تغيير سلوك.
================================================================================
"""
import asyncio
import shutil
import tempfile
import threading
import html as html_lib
import json
import os
import random
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse, urljoin, urlencode

import requests
import requests.adapters  # استيراد صريح — كان يعمل سابقًا فقط بأثر جانبي غير موثّق
from PIL import Image
from io import BytesIO
from playwright.async_api import async_playwright
from playwright_stealth import Stealth

# [تحسين احترافي — إخفاء بصمة المتصفح] كان يوجد سطر واحد يدوي فقط يعطّل
# navigator.webdriver، وهو غير كافٍ أمام كشف 2026 (WebGL/plugins/UA-CH
# ...). playwright-stealth (نشط الصيانة، إصدار 2.x بواجهة apply_stealth_async
# لكل context) يعالج مجموعة أوسع من إشارات الكشف دفعة واحدة. يُنشأ كائن
# واحد مشترك لتفادي إعادة بناء حمولة JS في كل فصل — راجع open_and_collect.
_STEALTH = Stealth()

# [تحسين احترافي — صيغة الإخراج] AVIF اختياري عبر IMG_FORMAT (افتراضيًا
# webp للحفاظ على التوافق والسرعة). يتطلب pillow-avif-plugin مثبّتًا
# ومستوردًا قبل أي img.save(..., format="AVIF") وإلا يفشل الحفظ بصمت
# برسالة "unknown file extension". الاستيراد هنا مشروط كي لا يفشل السكربت
# كاملًا لو IMG_FORMAT=webp والمكتبة غير مثبتة أصلًا بتلك التشغيلة.
IMG_FORMAT = os.environ.get("IMG_FORMAT", "webp").strip().lower()
if IMG_FORMAT not in ("webp", "avif"):
    print(f"⚠️ IMG_FORMAT غير معروف '{IMG_FORMAT}' — الرجوع لـwebp")
    IMG_FORMAT = "webp"
if IMG_FORMAT == "avif":
    try:
        import pillow_avif  # noqa: F401  — يسجّل مشفّر/فاكّ AVIF لدى Pillow بأثر جانبي
    except ImportError:
        print("⚠️ IMG_FORMAT=avif لكن pillow-avif-plugin غير مثبّت — الرجوع لـwebp")
        IMG_FORMAT = "webp"

def _clamp_int(raw_value: str, default: int, lo: int, hi: int, name: str) -> int:
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        print(f"⚠️ قيمة غير صالحة لـ{name}='{raw_value}' — استخدام الافتراضي {default}")
        return default
    if value < lo or value > hi:
        clamped = max(lo, min(hi, value))
        print(f"⚠️ {name}={value} خارج النطاق المسموح [{lo}, {hi}] — تم ضبطه إلى {clamped}")
        return clamped
    return value


QUALITY = _clamp_int(os.environ.get("IMG_QUALITY", "25"), 25, 1, 100, "IMG_QUALITY")
MAX_WIDTH = _clamp_int(os.environ.get("IMG_MAX_WIDTH", "700"), 700, 50, 10000, "IMG_MAX_WIDTH")
# [توحيد مقياس صفحات الفصل] صفحات الفصل الواحد قد تأتي بعروض أصلية مختلفة؛ التطبيق يعرض كل صورة بعرض
# الحاوية الكامل، فتتمدّد الأضيق وتبدو لوحة/إطار واحد ممتد بين صورتين متتاليتين بمقياس مختلف (إحداهما "مائلة").
# عند التفعيل (الافتراضي) تُحشى الصور الأضيق بهوامش بلون خلفيتها لتصل لعرض مرجعي مشترك قبل الضغط،
# فيبقى المقياس الأصلي كما عُرض في الموقع. IMG_NORMALIZE_WIDTH=0 للرجوع للسلوك السابق.
NORMALIZE_WIDTH = os.environ.get("IMG_NORMALIZE_WIDTH", "1").strip().lower() not in ("0", "false", "no", "off")
# [جودة تكيّفية حسب نوع الصفحة] صفحات شبه فارغة/ألوان مسطحة بلا تدرجات ولا خطوط كثيفة تتحمّل جودة أقل بلا فرق
# مرئي، فتُخفَّض جودتها قليلًا؛ أما الصفحات الكثيفة (نص/خطوط دقيقة) أو ذات التدرجات (خطر banding) فتبقى على
# الجودة المحدَّدة بلا أي رفع — فلا يكبر حجم أي صفحة عن السلوك السابق أبدًا. IMG_ADAPTIVE_QUALITY=0 للتعطيل.
ADAPTIVE_QUALITY = os.environ.get("IMG_ADAPTIVE_QUALITY", "1").strip().lower() not in ("0", "false", "no", "off")
ADAPTIVE_FLAT_DROP = _clamp_int(os.environ.get("IMG_ADAPTIVE_FLAT_DROP", "8"), 8, 0, 30, "IMG_ADAPTIVE_FLAT_DROP")
OUTLIER_WIDTH_RATIO = 1.5  # صورة أعرض من 1.5× الوسيط (شعار/بانر) تُصغَّر للعرض المرجعي بدل أن تُصغِّر بقية الصفحات
CHAPTER_URLS_RAW = os.environ.get("CHAPTER_URLS", "")
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "output"))
CDN_BASE = os.environ.get("CDN_BASE", "")

NAV_TIMEOUT_MS = int(os.environ.get("NAV_TIMEOUT_MS", "30000"))
CONTENT_WAIT_MS = int(os.environ.get("CONTENT_WAIT_MS", "20000"))
CONTENT_POLL_MS = int(os.environ.get("CONTENT_POLL_MS", "800"))
RETRY_PER_CHAPTER = int(os.environ.get("RETRY_PER_CHAPTER", "2"))

SCROLL_MAX_STEPS = int(os.environ.get("SCROLL_MAX_STEPS", "400"))
SCROLL_STEP_WAIT_MS = int(os.environ.get("SCROLL_STEP_WAIT_MS", "350"))
SCROLL_MAX_TOTAL_SEC = int(os.environ.get("SCROLL_MAX_TOTAL_SEC", "90"))

STRICT_DOMAIN_FILTER = os.environ.get("STRICT_DOMAIN_FILTER", "0") == "1"

ENABLE_INCREMENTAL_PUSH = os.environ.get("ENABLE_INCREMENTAL_PUSH", "true").strip().lower() == "true"
GIT_COMMIT_DIR = os.environ.get("GIT_COMMIT_DIR", "").strip() or None
GIT_BRANCH = os.environ.get("GIT_BRANCH", "output").strip() or "output"

RUN_ID = os.environ.get("RUN_ID", "").strip() or f"local-{int(time.time())}"
RUN_MANIFEST_RELPATH = f"runs/run-{RUN_ID}.json"

IMG_FETCH_RETRIES = int(os.environ.get("IMG_FETCH_RETRIES", "3"))
IMG_FETCH_DELAY_MS = int(os.environ.get("IMG_FETCH_DELAY_MS", "120"))

HTTP_CONCURRENCY = _clamp_int(os.environ.get("HTTP_CONCURRENCY", "3"), 3, 1, 10, "HTTP_CONCURRENCY")

SKIP_EXISTING_CHAPTERS = os.environ.get("SKIP_EXISTING_CHAPTERS", "true").strip().lower() == "true"

DIAGNOSTIC_MODE = os.environ.get("DIAGNOSTIC_MODE", "false").strip().lower() == "true"

# [جديد — تجربة OCR] وضع منفصل تمامًا عن DIAGNOSTIC_MODE: يستخدم بروفايل
# الموقع الفعلي (SITE_PROFILE) ونفس منطق الجلب الحقيقي (get_chapter_images)
# بدل تجاهله، لكن بدل الضغط/الحفظ يُشغِّل OCR إنجليزي فقط على كل صورة خام
# ويكتب نصًا+JSON مرتبَين بدل صور. لا يلمس manifest.json ولا مجلدات الفصول
# العادية إطلاقًا — يكتب حصرًا ضمن output/ocr_experiment/.
OCR_EXPERIMENT_MODE = os.environ.get("OCR_EXPERIMENT_MODE", "false").strip().lower() == "true"

# [جديد — إعادة ترجمة فقط] وضع رابع مستقل تمامًا: لا تحميل صور ولا OCR
# إطلاقًا — يقرأ text_en.json المحفوظ مسبقًا بفرع output (كتبه OCR_EXPERIMENT_MODE
# بتشغيلة سابقة) ويعيد ترجمته فقط عبر Gemini. مخصَّص لحالة فشل الترجمة رغم
# نجاح OCR (503 مؤقّت من Gemini غالبًا)، دون الحاجة لإعادة إنتاج OCR بالكامل
# (تحميل صور + PaddleOCR) فقط لأجل الترجمة. CHAPTER_URLS فارغة بهذا الوضع
# تحديدًا ليست خطأً — تعني اكتشافًا تلقائيًا من failed_translations.txt
# (راجع الاستثناء الصريح بـmain() أدناه وrun_retranslate_mode بـocr_extraction.py).
RETRANSLATE_ONLY_MODE = os.environ.get("RETRANSLATE_ONLY_MODE", "false").strip().lower() == "true"

# [جديد — وضع الإنتاج الكامل] وضع خامس: يدمج إنتاج (ضغط+حفظ+دفع) مع
# استخراج_نص+الترجمة لكل فصل بنفس العملية — جلب واحد فقط لكل صورة يُغذّي
# الضغط وOCR معًا (بدل جلبين منفصلين بتشغيلتين مستقلتين كما تفرضه بقية
# الأوضاع). راجع process_chapter_full_production/run_full_production_mode
# بـocr_extraction.py للتفاصيل الكاملة والقيود المعروفة (مسار المتصفح فقط
# بهذا الإصدار الأول).
FULL_PRODUCTION_MODE = os.environ.get("FULL_PRODUCTION_MODE", "false").strip().lower() == "true"

WEBP_HARD_LIMIT = 16000

# [تسريع] method=6 أبطأ مستوى ترميز WebP بفارق حجم ضئيل (~1-3%) عن 4 بنفس الجودة البصرية؛ 4 أسرع بعدة أضعاف.
WEBP_METHOD = _clamp_int(os.environ.get("IMG_WEBP_METHOD", "4"), 4, 0, 6, "IMG_WEBP_METHOD")
# [تسريع] ضغط صور الفصل بالتوازي (ترميز Pillow يحرّر GIL) بدل صورة تلو الأخرى.
# [تسريع] عدد صور الفصل المُنزَّلة معًا (مسار HTTP/curl_cffi فقط؛ يوازن السرعة وتفادي حظر CDN)
# [تسريع] عدد فصول مسار المتصفح (olympustaff/mangatuk/mangatime/auto) المعالَجة معًا؛ 1 = تسلسلي كما كان
BROWSER_CHAPTER_CONCURRENCY = _clamp_int(os.environ.get("BROWSER_CHAPTER_CONCURRENCY", "2"), 2, 1, 4, "BROWSER_CHAPTER_CONCURRENCY")
IMG_DL_CONCURRENCY = _clamp_int(os.environ.get("IMG_DL_CONCURRENCY", "6"), 6, 1, 12, "IMG_DL_CONCURRENCY")
COMPRESS_WORKERS = _clamp_int(os.environ.get("COMPRESS_WORKERS", str(os.cpu_count() or 2)), os.cpu_count() or 2, 1, 8, "COMPRESS_WORKERS")

# [إصلاح منطقي ج] حد أدنى لأبعاد الصورة (طول/عرض) كي تُعتبر صفحة مانهوا
# حقيقية لا صورة بديلة/حظر صغيرة — راجع _validate_image_bytes.
MIN_IMAGE_DIMENSION = _clamp_int(
    os.environ.get("MIN_IMAGE_DIMENSION", "150"), 150, 10, 2000, "MIN_IMAGE_DIMENSION"
)

# [تصحيح حرج ١] الحد الأدنى لعدد صور noscript قبل اعتمادها كمصدر نهائي —
# يمنع خطف بكسل تتبع/تحليلات وحيد داخل <noscript> لا علاقة له بالمحتوى.
MIN_NOSCRIPT_IMAGES = 2

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

_HTTP_SESSION = requests.Session()
_HTTP_ADAPTER = requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=20, max_retries=0)
_HTTP_SESSION.mount("http://", _HTTP_ADAPTER)
_HTTP_SESSION.mount("https://", _HTTP_ADAPTER)


class _NoCookiePolicy(__import__("http.cookiejar", fromlist=["DefaultCookiePolicy"]).DefaultCookiePolicy):
    """يمنع _HTTP_SESSION المشتركة من تخزين أي كوكيز واردة إطلاقًا. بدون هذا،
    كل استجابة (بما فيها فحص إعادة استخدام الكوكيز بوضع التشخيص) كانت تُراكم
    كوكيزها داخل جلسة الاتصال المشتركة — تلوّث حالة غير مقصود بين طلبات غير
    مرتبطة، ونمو غير محدود عبر تشغيلة طويلة تضم مئات الفصول. البروفايلات التي
    تستخدم fetch_mode='http' (أزورافلاي) لا تحتاج كوكيز أصلًا، فتعطيلها هنا
    آمن تمامًا ويُبقي الفائدة الحقيقية من الجلسة المشتركة (تجميع اتصالات)."""

    def set_ok(self, cookie, request):
        return False


_HTTP_SESSION.cookies.set_policy(_NoCookiePolicy())

IGNORE_PATTERN = re.compile(
    r"logo|icon|avatar|sprite|placeholder|loading\.gif|banner-ad|"
    r"emote|reaction|\.svg(\?|$)",
    re.I,
)

WIDGET_CONTEXT_PATTERN = re.compile(
    r"related|similar|recommend|suggest|you-may|you_may|might-like|"
    r"widget|sidebar|comment|carousel|swiper|sponsor|advert|banner-ad|"
    r"next-chap|prev-chap|also-read|readers-also|trending|popular-manga",
    re.I,
)

CONTENT_SELECTORS = [
    ".reading-content img",
    ".page-break img",
    ".text-left img",
    "#readerarea img",
    ".chapter-content img",
]

# عنوان مميز يكفي وحده كمؤشر قوي (Cloudflare يضع عنوانًا مختلفًا بوضوح)
CHALLENGE_TITLE_MARKERS = [
    "just a moment", "attention required", "access denied", "ddos protection by",
]
# عبارات جسم عامة — تحتاج عبارتين معًا لتفادي إيجابيات كاذبة على مواقع لا
# علاقة لها بـCloudflare (شفناها فعليًا مع جدار مانع إعلانات على dilar.tube)
CHALLENGE_BODY_MARKERS = [
    "checking your browser", "cf-browser-verification", "verifying you are human",
    "enable javascript and cookies",
]

# [تصحيح حرج جديد] الاكتشاف: "Attention Required! | Cloudflare" عنوان
# مشترك بين حالتين مختلفتين جذريًا — WAF/IP block (حظر نهائي، الانتظار لا
# يحلّه أبدًا) و Managed/JS Challenge (قابل للحل فعليًا بمتصفح). الاعتماد
# على CHALLENGE_TITLE_MARKERS وحدها (كما كان) لا يميّز بينهما — وهذا بالضبط
# ما حدث مع mangatek.com: انتظار 20 ثانية + إعادة تحميل على صفحة حظر نهائي
# لا يمكن حلّها بأي انتظار. عبارات الجسم أدناه أدق من العنوان المشترك.
FINAL_BLOCK_BODY_MARKERS = [
    "sorry, you have been blocked", "you have been blocked",
    "your ip address has been blocked", "access denied",
]
SOLVABLE_CHALLENGE_BODY_MARKERS = [
    "just a moment", "checking your browser", "cf-browser-verification",
    "verifying you are human", "enable javascript and cookies", "ddos protection by",
]

# [إضافة — بند 5] نطاقات ASN مراكز بيانات سحابية شائعة — لو الـrunner يعمل
# منها وصادف حظرًا نهائيًا، الأرجح أن قاعدة WAF بالموقع تحظر النطاق كاملًا
# (نمط موثَّق فعليًا، راجع تعليق _runner_network_info_sync)، لا مشكلة كود.
DATACENTER_ASN_MARKERS = [
    "microsoft", "azure", "amazon", "aws", "google", "gcp", "digitalocean",
    "oracle cloud", "linode", "akamai connected cloud", "ovh", "hetzner",
    "github", "cloudflare",
]

# نص رابط/زر "تجاوز جدار مانع الإعلانات"
ADBLOCK_WALL_TEXT_PATTERN = re.compile(
    r"continue anyway|proceed anyway|متابعة على أي حال|المتابعة على أي حال|تجاوز والمتابعة",
    re.I,
)

# ============================== توقيعات مزوّدي الحماية المعروفة ==============================
# كل توقيع: (اسم المزوّد المعروض بالتقرير، عبارات نصية تُطابَق على HTML/عنوان/جسم)
KNOWN_PROTECTION_SIGNATURES = [
    ("Cloudflare", ["just a moment", "checking your browser", "cf-browser-verification",
                     "attention required! | cloudflare", "ddos protection by cloudflare"]),
    ("Cloudflare Turnstile", ["cf-turnstile", "challenges.cloudflare.com/turnstile"]),
    ("PerimeterX / HUMAN Security", ["pardon our interruption", "px-captcha", "perimeterx", "_px3", "_pxhd"]),
    ("DataDome", ["datadome", "geo.captcha-delivery.com", "dd_cookie_test"]),
    ("Imperva / Incapsula", ["incapsula incident id", "_incapsula_resource", "incident id"]),
    ("Akamai Bot Manager", ["akamai bot manager", "_abck", "ak_bmsc"]),
    ("hCaptcha", ["hcaptcha.com", "h-captcha"]),
    ("Google reCAPTCHA", ["recaptcha.net", "g-recaptcha"]),
    ("Sucuri Firewall", ["sucuri website firewall", "access denied - sucuri"]),
    ("جدار مانع إعلانات (Adblock Wall)", ["continue anyway", "متابعة على أي حال",
                                            "disable your ad blocker", "adblock detected",
                                            "please disable adblock"]),
]

# نطاقات/مسارات شبكية معروفة لمزوّدي حماية — تُفحص على كل طلب شبكة فعلي أثناء
# تحميل الصفحة بالمتصفح (دليل مباشر أدق من مطابقة النص وحدها)
PROTECTION_VENDOR_NETWORK_PATTERNS = {
    # [تصحيح] كان هذا النمط يطابق أيضًا مسارات JSD (JavaScript Detections)
    # مثل /cdn-cgi/challenge-platform/h/b/jsd/oneshot/... — توثيق Cloudflare
    # الرسمي يؤكد أن JSD سكربت تليمتري غير مرئي يعمل على كل صفحة HTML بمواقع
    # Cloudflare بصرف النظر عن وجود تحدٍّ فعلي، فلا يدل على حماية/حظر حقيقي.
    # فُصل هنا إلى نمط منفصل عن التحدي التفاعلي الحقيقي كي لا يُنسَب لحماية
    # فعلية بالخطأ (راجع "Cloudflare Challenge (تفاعلي)" أدناه لهذا الغرض).
    "Cloudflare JSD (تليمتري عادي، غير دال على حظر)": ["/cdn-cgi/challenge-platform/h/b/jsd/"],
    "Cloudflare Challenge (تفاعلي)": ["challenges.cloudflare.com", "/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page"],
    "PerimeterX / HUMAN": ["px-cloud.net", "perimeterx.net", "client.px-cloud.net"],
    "DataDome": ["datadome.co", "geo.captcha-delivery.com"],
    "Imperva / Incapsula": ["incapsula.com", "imperva.com"],
    "Akamai Bot Manager": ["akamaized.net"],
    "hCaptcha": ["hcaptcha.com"],
    "Google reCAPTCHA": ["google.com/recaptcha", "recaptcha.net"],
}

COLLECT_IMAGES_JS = """(els, selectors) => els.map(e => {
    const u = e.getAttribute('data-src') || e.getAttribute('data-lazy-src')
        || e.getAttribute('data-original') || e.currentSrc || e.src;
    let anc = e, depth = 0, ctx = '';
    while (anc && depth < 5) {
        ctx += ' ' + (anc.className && anc.className.toString ? anc.className.toString() : '')
             + ' ' + (anc.id || '');
        anc = anc.parentElement;
        depth++;
    }
    const matched = [];
    for (const sel of selectors) {
        try { if (e.matches(sel)) matched.push(sel); } catch (err) {}
    }
    return {url: u, ctx: ctx.toLowerCase(), matched};
}).filter(x => x.url)"""


def _suggest_selectors_from_unmatched(items: list[dict]) -> list[str]:
    """[شبه مجاني] COLLECT_IMAGES_JS يجمع ctx (كلاسات/id لخمس مستويات آباء)
    لكل صورة أصلًا، لكن يُستخدم فقط لفلترة الودجات — الصور unmatched يُحفَظ
    عددها فقط بلا تفاصيل. هنا نجمّع أكثر أسماء كلاسات/id تكرارًا ضمن ctx
    الصور التي لم تطابق أي محدد من CONTENT_SELECTORS، ونستبعد التوكنات
    العامة (ودجات/إعلانات معروفة مسبقًا بـWIDGET_CONTEXT_PATTERN، وتوكنات
    شائعة جدًا وغير دالة مثل img/lazy) — اقتراح محدد CSS جاهز للصق داخل
    CONTENT_SELECTORS، بصفر آلية جديدة (إعادة استخدام ctx المُجمَّع أصلًا)."""
    GENERIC_TOKENS = {
        "img", "image", "lazy", "loaded", "loading", "src", "wp", "content",
        "post", "entry", "container", "wrap", "wrapper", "item", "list",
        "attachment", "size", "full", "aligncenter", "alignnone",
    }
    token_counts: Counter = Counter()
    for it in items:
        if it.get("matched"):
            continue
        ctx = it.get("ctx", "")
        if WIDGET_CONTEXT_PATTERN.search(ctx):
            continue
        for token in re.findall(r"[a-z][a-z0-9_-]{2,}", ctx):
            if token in GENERIC_TOKENS or token.isdigit():
                continue
            token_counts[token] += 1
    suggested = [f".{tok}" for tok, cnt in token_counts.most_common(8) if cnt >= 2]
    return suggested


def classify_protection_signatures(text: str) -> list[str]:
    """يطابق نصًا (HTML خام، أو عنوان+جسم صفحة متصفح) مقابل توقيعات مزوّدي
    الحماية المعروفة، ويرجّع أسماء كل من طابق (قد يكون أكثر من واحد)."""
    low = text.lower()
    return [name for name, sigs in KNOWN_PROTECTION_SIGNATURES if any(s in low for s in sigs)]


# ============================== بروفايلات المواقع ==============================
SITE_PROFILE = os.environ.get("SITE_PROFILE", "auto").strip().lower()

# [جديد — بروكسي أرشيف الإنترنت (Wayback Machine)، مجاني بالكامل بلا مفتاح]
# راجع تبرير الفكرة الكاملة بترويسة _wayback_fetch_html وبروفايل
# 'use_wayback_proxy' بالأسفل.
#
# [تصحيح حرج — الترقية لـSPN2 الرسمية الموثَّقة] النسخة الأولى (GET بلا
# مصادقة على /save/<url> ثم تخمين أعمى عبر إعادة فحص /wayback/available)
# فشلت فعليًا (templikey.like-manga.net) بلا أي سبب معروف — لأن تلك
# الواجهة غير الموثَّقة رسميًا لا تُرجع job_id ولا حالة حقيقية، فحلقة
# الفحص لا تُفرّق بين "لم تُؤرشَف بعد" و"فشلت نهائيًا ولن تنجح أبدًا".
# بحث فعلي بتوثيق SPN2 الرسمي (Internet Archive) كشف أن أحد رموز الفشل
# الموثَّقة تحديدًا هو 'error:blocked' (HTTP 999) = "الموقع الهدف يحجب
# زاحف أرشيف الإنترنت نفسه" — سيناريو حقيقي شائع لمواقع خلف Cloudflare
# Bot Fight Mode/Managed Rules، وفي هذه الحالة لا فائدة من أي إعادة
# محاولة إطلاقًا. الآن نستخدم واجهة SPN2 الرسمية الموثَّقة بمصادقة
# S3-style key (مجانية بالكامل، حساب archive.org + archive.org/account/
# s3.php، دقيقتان): POST /save يرجع job_id فوريًا، ثم POST /save/status
# بنفس job_id يرجع حالة حقيقية (success/pending/error) مع status_ext
# دقيق يُطبَع بوضوح بالسجل. بلا المفتاحين يُرفَض البروفايل فورًا برسالة
# واضحة.
#
# [تصحيح حرج ثانٍ — مهلة الانتظار كانت قصيرة جدًا واقعيًا] تشغيلة فعلية
# لاحقة (run 35709584059) أثبتت أن job_id يُستلَم بنجاح (المصادقة تعمل)،
# لكن الحالة بقيت 'pending' طوال نافذة الفحص الكاملة (12×5=60ث) بلا نجاح
# ولا خطأ صريح. بحث فعلي بتوثيق ومنتديات Internet Archive كشف أن هذا
# سلوك حقيقي معروف بخدمة SPN2 المجانية، لا عطل بكودنا: طابور انتظار
# SPN2 يتذبذب من ثوانٍ إلى عشرات الدقائق تحت الضغط (رسائل تاريخية موثَّقة
# فعليًا من طاقم Internet Archive نفسه مثل "capture will start in ~X
# minutes because our service is currently overloaded"، وأمثلة موثَّقة
# لطابور 600+ دقيقة). والأهم: منشور رسمي من مدير Wayback Machine بتاريخ
# 2026-09-15 (قبل أسبوع واحد من هذه التشغيلة) يؤكد أن الخدمة "تتعرض حاليًا
# لموجات حركة آلية عالية الحجم" وأن Internet Archive وضعت إجراءات حماية
# قد "تحجب أشخاصًا/عملاء حقيقيين بالخطأ أحيانًا" — أي أن تأخر الطابور
# الحالي (سبتمبر 2026) أعلى من المعتاد تاريخيًا، وهذا خارج سيطرة كودنا
# بالكامل. رفعنا المهلة الافتراضية لتعكس هذا الواقع الموثَّق (30×10=5
# دقائق كاملة، مع طباعة كل محاولة فحص بالسجل لمتابعة التقدّم الفعلي بدل
# انتظار صامت)، مع الإقرار الصريح أن حتى هذه المهلة غير مضمونة تحت الضغط
# الحالي — لا يوجد رقم "صحيح" مضمون لخدمة عامة مجانية متذبذبة الحِمل،
# فقط توازن معقول بين احتمال نجاح أعلى وزمن تشغيلة CI معقول.
WAYBACK_ACCESS_KEY = os.environ.get("WAYBACK_ACCESS_KEY", "").strip()
WAYBACK_SECRET_KEY = os.environ.get("WAYBACK_SECRET_KEY", "").strip()
WAYBACK_POLL_ATTEMPTS = int(os.environ.get("WAYBACK_POLL_ATTEMPTS", "30"))
WAYBACK_POLL_INTERVAL_SEC = float(os.environ.get("WAYBACK_POLL_INTERVAL_SEC", "10"))


def _wayback_raw_snapshot_url(snapshot_url: str) -> str:
    """يحوّل رابط نسخة أرشيف الإنترنت العادي (يُعيد كتابة الروابط الداخلية
    ويُضمّن شريط أدوات أرشيف الإنترنت أعلى الصفحة) إلى صيغته "الخام" غير
    المُعدَّلة (معدِّل 'id_' الموثَّق رسميًا)، بإدراجه مباشرة بعد جزء
    الطابع الزمني بمسار الرابط (/web/<timestamp>id_/<original_url>). هذا
    يضمن أن extract_images_from_html يستخرج روابط الصور الأصلية كما هي
    بدل نسخة مُعاد كتابتها عبر أرشيف الإنترنت نفسه."""
    return re.sub(r"(/web/\d+)(/)", r"\1id_\2", snapshot_url, count=1)


def _wayback_available_snapshot(url: str) -> str | None:
    """فحص فوري بلا مصادقة عبر availability API الرسمي لأرشيف الإنترنت:
    هل توجد أصلًا نسخة مؤرشَفة لهذا الرابط (من أي مصدر، لا شرط عبر SPN2)؟
    يُستخدَم كمسار مختصر يوفّر استدعاء SPN2 بالكامل لو النسخة موجودة
    سلفًا. يرجع رابط النسخة (بصيغته الخام غير المُعدَّلة) إن وُجدت، أو None."""
    try:
        resp = _HTTP_SESSION.get(
            "https://archive.org/wayback/available",
            params={"url": url}, timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        snap = data.get("archived_snapshots", {}).get("closest", {})
        if snap.get("available") and snap.get("url"):
            return _wayback_raw_snapshot_url(snap["url"])
    except Exception:
        pass
    return None


def _spn2_submit_capture(url: str) -> tuple[str | None, str]:
    """[SPN2 رسمية موثَّقة] يُرسل طلب التقاط عبر واجهة Save Page Now 2
    الرسمية بمصادقة S3-style key (WAYBACK_ACCESS_KEY/WAYBACK_SECRET_KEY —
    مجانية بالكامل من archive.org/account/s3.php). خلافًا للواجهة القديمة
    غير الموثَّقة (/save/<url> البسيطة)، هذه تُرجع job_id فوريًا نُتابعه
    بدالة حالة حقيقية (_spn2_job_status) بدل تخمين أعمى عبر إعادة فحص
    التوفر. skip_first_archive=1 يتجاوز فحص "هل أُرشِفت من قبل" الداخلي
    (نتحقق منه نحن أصلًا بـ_wayback_available_snapshot قبل الوصول هنا،
    فلا داعي لازدواجية تُبطئ الاستجابة)."""
    try:
        resp = _HTTP_SESSION.post(
            "https://web.archive.org/save",
            headers={
                "Authorization": f"LOW {WAYBACK_ACCESS_KEY}:{WAYBACK_SECRET_KEY}",
                "Accept": "application/json",
            },
            data={"url": url, "skip_first_archive": "1"},
            timeout=30,
        )
        data = resp.json()
    except Exception as e:
        return None, f"فشل إرسال طلب الالتقاط لـSPN2: {e}"
    job_id = data.get("job_id")
    if not job_id:
        # رفض فوري بلا job_id — الرسالة/status_ext المرفقة هي السبب الحقيقي
        # (مثل error:too-many-daily-captures أو error:unauthorized لمفتاح خاطئ)
        return None, f"رفض SPN2 طلب الالتقاط فورًا: {data.get('message') or data}"
    return job_id, ""


def _spn2_job_status(job_id: str) -> dict:
    """يستعلم عن حالة job_id حقيقية عبر /save/status — يرجع القاموس الخام
    (status: pending/success/error، status_ext عند الخطأ، original_url،
    timestamp عند النجاح...). أي استثناء شبكة يُعامَل كـ'pending' مؤقت
    (لا نُسقِط الحلقة لخطأ عابر واحد)."""
    try:
        resp = _HTTP_SESSION.post(
            "https://web.archive.org/save/status",
            headers={
                "Authorization": f"LOW {WAYBACK_ACCESS_KEY}:{WAYBACK_SECRET_KEY}",
                "Accept": "application/json",
            },
            data={"job_id": job_id},
            timeout=15,
        )
        return resp.json()
    except Exception:
        return {"status": "pending"}


def _wayback_fetch_html(chapter_url: str) -> tuple[str | None, str]:
    """[الحل الحالي لمواقع محجوبة بـCloudflare من GitHub Actions، like-
    manga.net تحديدًا] الفكرة: بدل محاولة جعل طلبنا نحن "يبدو بشريًا"،
    نطلب من جهة ثالثة تثق بها Cloudflare أصلًا (زاحف أرشيف الإنترنت
    الرسمي، عبر واجهة SPN2 الموثَّقة بمصادقة) أن تجلب الصفحة نيابةً عنا
    وتؤرشفها علنًا، ثم نقرأ نحن النسخة العامة المؤرشَفة لاحقًا — لا علاقة
    لطلبنا نحن بأي حجب إطلاقًا بهذه المرحلة. صور الفصل نفسها (عادة على
    CDN فرعي منفصل غير محمي) تبقى تُستخرَج من نفس HTML
    وتُحمَّل مباشرة كسابقاتها، بلا أي بروكسي إضافي.

    الخطوات: (1) فحص فوري هل توجد نسخة مؤرشَفة أصلًا (أي مصدر، لا شرط
    SPN2 — يوفّر استدعاء التقاط كامل لو موجودة سلفًا). (2) إن لم توجد:
    تقديم طلب التقاط SPN2 رسمي موثَّق → job_id، ثم متابعة حالته الحقيقية
    بحلقة (WAYBACK_POLL_ATTEMPTS × WAYBACK_POLL_INTERVAL_SEC) حتى success/
    error صريحين — لا تخمين. (3) عند النجاح: بناء رابط النسخة الخام من
    original_url/timestamp المُرجَعين فعليًا بالاستجابة وجلب HTML منه.

    [تصحيح حرج] الفشل الآن ليس رسالة عامة مبهمة — status_ext الحقيقي
    (الموثَّق رسميًا بـSPN2، كـerror:blocked = 'الموقع يحجب زاحف أرشيف
    الإنترنت نفسه'، أو error:no-captures = 'غير قابل للوصول من خدمتنا')
    يُرجَع كما هو بنص رسالة الخطأ — يُميّز بوضوح بين عطل عابر يستحق إعادة
    محاولة لاحقًا، وحجب جوهري نهائي لا فائدة من أي إعادة محاولة معه
    إطلاقًا مهما طالت المهلة."""
    if not WAYBACK_ACCESS_KEY or not WAYBACK_SECRET_KEY:
        return None, "البروفايل يتطلب WAYBACK_ACCESS_KEY و WAYBACK_SECRET_KEY لكنهما غير مضبوطين بأسرار المستودع"

    snapshot_url = _wayback_available_snapshot(chapter_url)

    if not snapshot_url:
        job_id, submit_err = _spn2_submit_capture(chapter_url)
        if submit_err:
            return None, f"[SPN2] {submit_err}"

        final_status = None
        for attempt in range(1, WAYBACK_POLL_ATTEMPTS + 1):
            time.sleep(WAYBACK_POLL_INTERVAL_SEC)
            status_data = _spn2_job_status(job_id)
            status = status_data.get("status")
            elapsed = attempt * WAYBACK_POLL_INTERVAL_SEC
            print(f"    ⏳ [SPN2] فحص {attempt}/{WAYBACK_POLL_ATTEMPTS} (~{elapsed:.0f}ث): status={status}")
            if status == "success":
                final_status = status_data
                break
            if status == "error":
                status_ext = status_data.get("status_ext", "error:unknown")
                message = status_data.get("message", "")
                return None, f"[SPN2] فشلت الأرشفة نهائيًا — {status_ext}: {message}"
            # status == "pending" أو أي قيمة أخرى → نُتابع الانتظار (طابور
            # SPN2 قد يمتد لدقائق تحت الضغط — راجع التعليق أعلى الثوابت)

        if final_status is None:
            return None, (
                f"[SPN2] لم تكتمل الأرشفة خلال مهلة الانتظار "
                f"({WAYBACK_POLL_ATTEMPTS}×{WAYBACK_POLL_INTERVAL_SEC:.0f}ث ≈ "
                f"{WAYBACK_POLL_ATTEMPTS * WAYBACK_POLL_INTERVAL_SEC / 60:.1f} دقيقة) — الحالة بقيت pending. "
                "هذا سلوك معروف لخدمة SPN2 المجانية تحت الضغط (طابور انتظار متذبذب، "
                "قد يمتد لعشرات الدقائق أحيانًا) وليس عطلًا بالكود — زد WAYBACK_POLL_ATTEMPTS/"
                "WAYBACK_POLL_INTERVAL_SEC لو تكرر هذا، أو أعد المحاولة لاحقًا"
            )

        timestamp = final_status.get("timestamp")
        original_url = final_status.get("original_url", chapter_url)
        if not timestamp:
            return None, f"[SPN2] نجحت الأرشفة لكن الاستجابة لم تتضمن timestamp: {final_status}"
        snapshot_url = f"https://web.archive.org/web/{timestamp}id_/{original_url}"

    try:
        resp = _HTTP_SESSION.get(snapshot_url, headers={"User-Agent": UA}, timeout=25)
        resp.raise_for_status()
    except Exception as e:
        return None, f"فشل جلب النسخة المؤرشَفة نفسها بعد توفّرها: {e}"
    return resp.text, ""


PROFILES = {
    "azorafly": {"label": "أزورافلاي", "fetch_mode": "http"},
    # [تصحيح حرج] كان do_scroll=False يفوّت غالبية صفحات كل فصل بصمت —
    # الصفحة lazy-load بالتمرير فعليًا (images_at_t0=2 مقابل حتى 15 بعد
    # التمرير، تأكّد بأربعة روابط تشخيص منفصلة). do_widget_filter=True
    # مفعّل الآن أيضًا بناءً على نفس بيانات التشخيص (استبعاد فعلي لصور
    # ودجات > 0)، دون اعتماد suggested_selectors التوليدية (راجع البند 6).
    "mangatuk": {"label": "مانجا توك", "fetch_mode": "browser", "do_scroll": True, "do_widget_filter": True},
    # [تخصيص مبني على بيانات تشخيص فعلية — run-32838569470.zip، فصلان،
    # تكرار مزدوج لكل فصل = 4 تمريرات مستقلة] selector_match_counts كانت
    # صفر/5 لكل CONTENT_SELECTORS العامة بكل الأربع تمريرات (نتيجة ثابتة لا
    # عشوائية) — الموقع Tailwind-based بلا كلاسات دلالية. suggested_selectors
    # (توليد تلقائي من ctx الصور غير المطابقة) رجّعت أساسًا توكنات Tailwind
    # عامة جدًا (.w-full/.relative/.flex/.h-auto/.block ستطابق عناصر تنقّل/
    # أزرار بكل الصفحة)، باستثناء توكنين أقل عمومية بوضوح: bg-surface-1
    # (توكن تصميم مخصص، غير افتراضي بـTailwind) وduration-300 (انتقال محدد
    # غير شائع الاستخدام على كل عنصر). أُضيفا كـextra_selectors — يُجرَّبان
    # بعد الخمسة العامة (extract_image_urls يتطلب ≥3 تطابقات قبل الثقة بأي
    # محدد، ثم يسقط تلقائيًا لمسار all_urls الحالي عند الفشل) فلا مخاطرة
    # تراجع: إما تحسين دقة حقيقي أو نفس السلوك الحالي تمامًا بلا تغيير.
    # content_wait_ms خُفِّض من الافتراضي العام 20000 إلى 8000 — القياس
    # الفعلي لـwait_for_images_elapsed_sec كان 2.41–4.83ث وبكل الأربع
    # تمريرات (لا تذبذب يُذكر)، فسقف 20ث الافتراضي زيادة غير مبرَّرة لهذا
    # الموقع تحديدًا؛ 8000 يبقي هامش أمان ~2× فوق أبطأ قياس فعلي بلا التأثير
    # على المسار الطبيعي (الذي أصلًا يخرج مبكرًا عند استقرار العدد، لا ينتظر
    # السقف الكامل) — يفيد فقط بتقليل أسوأ سيناريو انتظار عند عطل مؤقت بالموقع.
    "mangatime": {
        "label": "مانجا تايم", "fetch_mode": "browser", "do_scroll": True,
        "do_widget_filter": True,
        "extra_selectors": [".bg-surface-1 img", ".duration-300 img"],
        "content_wait_ms": 8000,
    },
    "olympustaff": {"label": "أولمبوس ستاف", "fetch_mode": "browser", "do_scroll": False, "do_widget_filter": True},
    "procomic": {
        "label": "برو كوميك",
        "fetch_mode": "http",
        # [إضافة موقع جديد] procomic لا يملك وسوم <img> فعلية بالـHTML
        # الخام (يعتمد على استخراج regex عام على نص/JSON مُضمَّن مسبقًا).
        # صور المحتوى الحقيقية تمر حصرًا عبر app.procomic.net/chapters/
        # {manga}/{chapter}/pN/... — هذا النمط allowlist صارم يستبعد تلقائيًا
        # صورة OG/SEO المصغّرة الوحيدة، ونسخة المعاينة المكررة لصفحة1 على
        # cdn3.procomic.net (بلا مجلد pN بمسارها). راجع _apply_http_content_filter.
        "http_content_pattern": r"app\.procomic\.net/chapters/.+?/p\d+/",
    },
    # [إضافة — مبنية على تشخيص فعلي run-37178175830] starzmanga.com محمي بتحدٍّ Cloudflare
    # مُدار (cf-mitigated: challenge): HTTP الخام وcurl_cffi وPlaywright وpatchright وCamoufox
    # كلها فشلت، والناجح الوحيد SeleniumBase UC+CDP (Chrome حقيقي بواجهة تحت Xvfb، ~17ث).
    # fetch_mode="http" عمدًا: باقي الأنبوب (تحميل الصور، منع إطلاق Chromium، وضعا OCR/الإنتاج
    # الكامل) يتعامل مع الصور عبر HTTP؛ فقط جلب صفحة الفصل يمر عبر SeleniumBase (sb_page_fetch)،
    # ثم تُعاد استخدام كوكي cf_clearance + User-Agent الحقيقيين لباقي الفصول وللصور.
    "starzmanga": {
        "label": "ستارز مانجا (SeleniumBase UC+CDP)",
        "fetch_mode": "http",
        "sb_page_fetch": True,
        # [إضافة — تشخيص run-50970233131، starzmanga.org] التحدي التفاعلي على النطاق الجذري لا يُحَل
        # بأي متصفح آلي (6 استراتيجيات × مباشر/WARP فشلت كلها)، بينما www.starzmanga.org رجع 200 بلا
        # cf-mitigated (host_exposure.unchallenged_hosts). نجرّب القناة الجانبية بـHTTP أولًا (ثوانٍ، بلا
        # متصفح) ثم نسقط إلى SeleniumBase كما كان فقط إن فشلت.
        "side_channel_hosts": ["www."],
    },
    # [إضافة — مبنية على تشخيص فعلي bypass-winners.json run_id=38689044342،
    # 2026-10-15] comix.to محمي بتحدٍّ Cloudflare مُدار مثل starzmanga: الناجح
    # الوحيد SeleniumBase UC+CDP. بخلاف starzmanga، image_cdn_verdict هنا
    # "blocked_even_with_clearance" (cf_clearance من صفحة القارئ لا يكفي
    # لتنزيل CDN الصور مباشرة بـ_HTTP_SESSION العادية) — لذا SB_BROWSER_IMAGE_DOWNLOAD
    # (التنزيل عبر نفس جلسة SeleniumBase، لا عبر الكوكي المعاد استخدامه)
    # ضروري هنا تحديدًا، لا اختياريًا كما قد يكفي بمواقع أخرى بهذا البروفايل.
    "comix_to": {
        "label": "كوميكس تو (SeleniumBase UC+CDP)",
        "fetch_mode": "http",
        "sb_page_fetch": True,
        # [إصلاح] CDN الصور (lov.*.site) يرفض 403 أي طلب بترويسة Referer ويقبله بدونها
        # (bypass_lab.image_cdn_probe بتقرير comix-to-9398) ← تُحذَف الترويسة بكل مسارات التنزيل.
        "no_referer": True,
    },
    # [إضافة] MangaDex عبر API الرسمي (api.mangadex.org): لا متصفح ولا تحدّي. الصور من
    # /at-home/server/{chapterId} بالجودة الأصلية (data) ليستفيد منها OCR، ثم يضغطها الأنبوب كالعادة.
    # mangadex_quality="data-saver" للنسخة المضغوطة الأخف. اسم المانهوا/رقم الفصل من API لا من الرابط.
    "mangadex": {
        "label": "ماندكس (API رسمي)",
        "fetch_mode": "http",
        "mangadex_api": True,
        "mangadex_quality": "data",
    },
    "auto": {"label": "تلقائي (عام)", "fetch_mode": "browser", "do_scroll": True, "do_widget_filter": True},
    # [بروكسي أرشيف الإنترنت عبر SPN2 الرسمية الموثَّقة، مجاني بالكامل
    # لكن يتطلب مفتاحي S3-style (WAYBACK_ACCESS_KEY/WAYBACK_SECRET_KEY من
    # archive.org/account/s3.php)] بروفايل مخصَّص لـlike-manga.net المحجوب
    # بـCloudflare من GitHub Actions — راجع تبرير الفكرة الكاملة بترويسة
    # _wayback_fetch_html. use_wayback_proxy يُطبَّق على جلب صفحة القارئ
    # فقط (تحتاج تجاوز Cloudflare)؛ صور الفصل تُستخرَج من نفس HTML
    # المؤرشَف وتُجلَب مباشرة بلا بروكسي (CDN فرعي منفصل غير محمي أصلًا).
    "like_manga_wayback_test": {
        "label": "مانجا لايك (تجربة Wayback Machine proxy)",
        "fetch_mode": "http",
        "use_wayback_proxy": True,
    },
}


def get_profile() -> dict:
    profile = PROFILES.get(SITE_PROFILE)
    if profile is None:
        print(f"⚠️ بروفايل غير معروف '{SITE_PROFILE}' — الرجوع للبروفايل العام (auto)")
        profile = PROFILES["auto"]
    return profile


def slugify(text: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9\u0600-\u06FF]+", "-", text).strip("-").lower()
    return text or "chapter"


_MANGADEX_API = "https://api.mangadex.org"
_MANGADEX_UA = "manhwa-compressor/1.0 (GitHub Actions)"
_MANGADEX_CHAPTER_RE = re.compile(r"mangadex\.org/(?:chapter|title/[0-9a-f-]{36}/[^/]+/chapter)/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
_MANGADEX_META_CACHE: dict[str, dict | None] = {}
_MANGADEX_LOCK = threading.Lock()
_MANGADEX_LAST_CALL = [0.0]


def _mangadex_chapter_id(url: str) -> str | None:
    m = _MANGADEX_CHAPTER_RE.search(url or "")
    return m.group(1).lower() if m else None


def _mangadex_get_json(path: str, params: dict | None = None, attempts: int = 4) -> dict:
    """GET على API ماندكس مع مباعدة بين الطلبات وتعامل مع 429/5xx (Retry-After إن وُجد)."""
    last_err = "سبب غير معروف"
    for attempt in range(1, attempts + 1):
        with _MANGADEX_LOCK:   # مباعدة ≥0.3ث بين طلبات API (تحترم حدود المعدل)
            wait = 0.3 - (time.monotonic() - _MANGADEX_LAST_CALL[0])
            if wait > 0:
                time.sleep(wait)
            _MANGADEX_LAST_CALL[0] = time.monotonic()
        try:
            resp = _HTTP_SESSION.get(f"{_MANGADEX_API}{path}", params=params,
                                     headers={"User-Agent": _MANGADEX_UA, "Accept": "application/json"}, timeout=20)
            if resp.status_code == 429 or resp.status_code >= 500:
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.replace(".", "", 1).isdigit() else 2.0 * attempt
                last_err = f"status={resp.status_code}"
                time.sleep(min(delay, 30))
                continue
            if resp.status_code == 404:
                raise RuntimeError("الفصل غير موجود/محذوف (404)")
            resp.raise_for_status()
            return resp.json()
        except RuntimeError:
            raise
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            time.sleep(1.0 * attempt)
    raise RuntimeError(f"فشل طلب API ماندكس {path}: {last_err}")


def _mangadex_meta(chapter_id: str) -> dict | None:
    """بيانات الفصل من API (مخزَّنة مؤقتًا): اسم المانهوا، رقم الفصل، رابط خارجي، عدد الصفحات."""
    with _MANGADEX_LOCK:
        if chapter_id in _MANGADEX_META_CACHE:
            return _MANGADEX_META_CACHE[chapter_id]
    meta = None
    try:
        data = _mangadex_get_json(f"/chapter/{chapter_id}", {"includes[]": "manga"})["data"]
        attrs = data.get("attributes") or {}
        title = ""
        manga_uuid = ""
        for rel in data.get("relationships") or []:
            if rel.get("type") == "manga":
                manga_uuid = rel.get("id", "")
                t = (rel.get("attributes") or {}).get("title") or {}
                title = t.get("en") or next(iter(t.values()), "") if t else ""
        meta = {"title": title, "manga_id": manga_uuid, "chapter": attrs.get("chapter"),
                "volume": attrs.get("volume"), "external": attrs.get("externalUrl"),
                "pages": attrs.get("pages"), "lang": attrs.get("translatedLanguage")}
    except Exception as e:
        print(f"  ⚠️ تعذّر جلب بيانات فصل ماندكس {chapter_id}: {e}")
    with _MANGADEX_LOCK:
        _MANGADEX_META_CACHE[chapter_id] = meta
    return meta


def _fetch_mangadex_sync(chapter_url: str, profile: dict) -> tuple[list[str], str, str]:
    """(روابط الصور، سبب الفشل، اسم المانهوا) عبر /at-home/server — يُستدعى قبل التنزيل مباشرة
    لأن baseUrl صالح 15 دقيقة فقط (بعدها 403)."""
    cid = _mangadex_chapter_id(chapter_url)
    if not cid:
        return [], f"{_NO_RETRY_MARK} رابط ماندكس غير معروف الصيغة (المتوقع mangadex.org/chapter/<uuid>)", ""
    meta = _mangadex_meta(cid) or {}
    title = meta.get("title", "")
    if meta.get("external"):
        return [], f"{_NO_RETRY_MARK} فصل خارجي (يُقرأ على موقع الناشر: {meta['external']}) — لا صور على ماندكس", title
    try:
        info = _mangadex_get_json(f"/at-home/server/{cid}")
    except Exception as e:
        return [], str(e), title
    base, chap = info.get("baseUrl"), info.get("chapter") or {}
    quality = profile.get("mangadex_quality", "data")
    key = "dataSaver" if quality == "data-saver" else "data"
    files = chap.get(key) or []
    if not base or not chap.get("hash") or not files:
        return [], f"{_NO_RETRY_MARK} استجابة at-home بلا صور (hash/{key} فارغة)", title
    return [f"{base}/{quality}/{chap['hash']}/{fn}" for fn in files], "", title


def manga_slug_from_url(url: str) -> tuple[str, str]:
    # ماندكس: الرابط UUID + رقم صفحة قارئ، فاسم المانهوا ورقم الفصل يأتيان من API لا من المسار.
    _mdx_id = _mangadex_chapter_id(url)
    if _mdx_id:
        _meta = _mangadex_meta(_mdx_id)
        if _meta:
            _slug = slugify(_meta.get("title") or "") if _meta.get("title") else ""
            _slug = _slug if _slug and _slug != "chapter" else (_meta.get("manga_id") or _mdx_id)[:8]
            _num = str(_meta.get("chapter") or "").strip()
            if not re.fullmatch(r"\d+(?:\.\d+)?", _num):
                _num = "0"   # one-shot أو رقم غير قياسي
            return f"mangadex.org__{_slug}", _num
    u = urlparse(url)
    parts = [p for p in u.path.split("/") if p]
    chapter_num = None
    chapter_part_index = None
    # [جديد — لاحقة بجانب رقم الفصل] آخر مقطع يبدأ برقم تتبعه لاحقة (/44-نهاية-الموسم-الأول/،
    # /45-end-of-season/) يُقبل ويؤخذ رقمه الأول — يُفحص أولًا لأن (\d+)$ كانت ستلتقط رقمًا
    # خاطئًا من آخر اللاحقة (…-season-1 ← "1") أو تفشل صامتة ("0"). المقاطع المنتهية برقم فقط
    # (chapter-12، 12) لا تتأثر إطلاقًا لأنها لا تطابق هذا النمط (يشترط حرف غير رقمي بعد الرقم).
    # [إصلاح — comix.to] آخر مقطع بصيغة "<معرّف رقمي>-chapter-<N>" (11477110-chapter-73):
    # الفحص التالي (رقم في بداية المقطع تتبعه لاحقة) كان يلتقط المعرّف الرقمي 11477110
    # رقمًا للفصل بدل 73 (رُصد على روابط comix.to بتقارير التشخيص). هذا الفحص يسبقه
    # ويطابق فقط "أرقام + [-_] + chapter(s) + [-_] + رقم" — صيغة يعطي فيها الفحص التالي
    # رقمًا خاطئًا (المعرّف) أصلًا، فلا تأثير على أي موقع يعمل صحيحًا الآن.
    if parts:
        m = re.match(r"^\d+[-_]chapters?[-_](\d+(?:\.\d+)?)(?:[-_](\d{1,2})(?![\d]))?(?:[-_][^/]*)?$", parts[-1], re.I)
        if m:
            chapter_num = m.group(1) if (m.group(2) is None or "." in m.group(1)) else f"{m.group(1)}.{m.group(2)}"
            chapter_part_index = len(parts) - 1
    # [فصول عشرية] مقطع "12-5" أو "12_5" وحده = الفصل 12.5 (جزء عشري من رقمين كحد أقصى)
    if parts and chapter_num is None:
        m = re.fullmatch(r"(\d+)[-_](\d{1,2})", parts[-1])
        if m:
            chapter_num = f"{m.group(1)}.{m.group(2)}"
            chapter_part_index = len(parts) - 1
    if parts and chapter_num is None:
        m = re.match(r"^(\d+(?:\.\d+)?)[-_%\u0080-\U0010ffff][^/]*$", parts[-1])
        if m and not re.fullmatch(r"\d+(?:\.\d+)?", parts[-1]):
            chapter_num = m.group(1)
            chapter_part_index = len(parts) - 1
    # [إصلاح — اسم المانهوا داخل مقطع الفصل] مواقع تضع الرابط كمقطع واحد "<اسم-المانهوا>-chapter-<N>"
    # (arenascan.com/i-ll-save-this-damned-family-chapter-1/): الفحص التالي يلتقط الرقم ويستبعد المقطع كاملًا
    # فكان الاسم يسقط إلى اسم النطاق ("arenascan com"). نحفظ هنا ما قبل علامة الفصل كاسم احتياطي، يُستعمل
    # فقط لو لم يوجد أي مقطع آخر يصلح اسمًا — فلا يتغيّر سلوك أي موقع يعمل بشكل صحيح الآن.
    name_in_chapter_part = None
    if chapter_num is None:
        for i in range(len(parts) - 1, -1, -1):
            m = re.search(r"(\d+)$", parts[i])
            if m:
                chapter_num = m.group(1)
                chapter_part_index = i
                # [فصول عشرية] "...chapter-12-5" / "...ch12.5" / "...-12_5" ← 12.5 (علامة فصل + رقم + جزء من رقمين كحد أقصى)
                md = re.search(r"(?:chapters?|ch|episode|ep)[-_]?(\d+)[-_.](\d{1,2})$", parts[i], re.I)
                if md:
                    chapter_num = f"{md.group(1)}.{md.group(2)}"
                mm = re.match(r"^(.+?)[-_](?:chapters?|ch|episode|ep)[-_]?\d+(?:[-_.]\d+)?$", parts[i], re.I)
                if mm and re.search(r"[^\W\d_]", mm.group(1)):
                    name_in_chapter_part = mm.group(1).strip("-_")
                break

    # [جديد — إصلاح: رقم فصل يُقرأ "0" خطأً لمواقع الـslug-الواحد] الفحص
    # أعلاه (\d+)$ يطابق فقط رقمًا في *نهاية* جزء المسار — يفشل صامتًا
    # لمواقع تضع الرابط كاملًا كجزء مسار واحد ورقم الفصل بمنتصفه، مثل
    # onlinesololevelingmanga.com: "/read-solo-leveling-manga-chapter-1-online/"
    # (لا ينتهي الجزء برقم؛ "1" تتبعها "-online"). رُصد فعليًا بلوج حقيقي
    # (رقم الفصل خرج "0" لفصل عنوانه الفعلي رقم 1). احتياطي فقط — يعمل حصرًا
    # لو فشل الفحص الأول، فلا يغيّر سلوك أي موقع يعمل بشكل صحيح الآن (كل
    # المواقع متعددة أجزاء المسار الحالية: mangatuk/mangatime/olympustaff/
    # procomic/azorafly تستمر بالفحص الأول كما هو تمامًا). يبحث عن
    # "chapter"/"ch" (مفرد أو جمع) متبوعة برقم (عشري اختياري لفصول كـ10.5)
    # داخل أي جزء، مع شرطة/underscore اختياريين قبل الكلمة وبعد الرقم مباشرة.
    # خلافًا للفحص الأول (يستبعد جزء الفصل كاملًا من اسم المانهوا لاحقًا،
    # لأنه غالبًا جزء مسار مستقل هو رقم الفصل فقط) — هنا الجزء المطابق هو
    # الرابط بأكمله عادة (يحوي أيضًا اسم المانهوا)، فيُبقى الجزء بعد حذف
    # علامة الفصل ورقمها منه فقط (fallback_span)، لا استبعاده كاملًا.
    fallback_part_index = None
    fallback_span = None
    if chapter_num is None:
        for i, p in enumerate(parts):
            m = re.search(r"[-_]?chapters?[-_]?(\d+(?:\.\d+)?)(?:[-_](\d{1,2}))?(?=[-_]|$)", p, re.I)
            if m:
                chapter_num = m.group(1) if (m.group(2) is None or "." in m.group(1)) else f"{m.group(1)}.{m.group(2)}"
                fallback_part_index = i
                fallback_span = m.span()
                break

    STRUCTURE_WORDS = {"chapter", "chapters", "manga", "series", "read", "manhwa", "ch"}
    manga_parts = []
    for i, p in enumerate(parts):
        if i == chapter_part_index:
            continue
        if i == fallback_part_index:
            start, end = fallback_span
            residual = re.sub(r"[-_]{2,}", "-", p[:start] + p[end:]).strip("-_")
            if residual:
                manga_parts.append(residual)
            continue
        if re.fullmatch(r"\d+", p):
            continue
        if p.lower() in STRUCTURE_WORDS:
            continue
        manga_parts.append(p)
    manga_name = manga_parts[-1] if manga_parts else (name_in_chapter_part or u.hostname)
    return f"{u.hostname}__{slugify(manga_name)}", (chapter_num or "0")


def dedupe(urls: list[str]) -> list[str]:
    seen, out = set(), []
    for u in urls:
        if u not in seen and not IGNORE_PATTERN.search(u):
            seen.add(u)
            out.append(u)
    return out


# ---------------------------- مسار HTTP المباشر (azorafly / procomic) ----------------------------

def extract_images_from_html(html: str, base_url: str) -> list[str]:
    noscript_blocks = re.findall(r"<noscript>(.*?)</noscript>", html, re.I | re.S)
    found = []
    for block in noscript_blocks:
        for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', block):
            found.append(urljoin(base_url, m.group(1)))
    found = dedupe(found)
    # [تصحيح حرج ٢] لا نثق بـnoscript إلا إذا حوى عددًا كافيًا من الصور،
    # وإلا فهو على الأرجح بكسل تتبع/تحليلات معزول لا علاقة له بمحتوى الفصل.
    if len(found) >= MIN_NOSCRIPT_IMAGES:
        return found

    data_src_found = []
    for tag_match in re.finditer(r"<img\b[^>]*>", html, re.I):
        tag = tag_match.group(0)
        u = None
        for attr in ("data-src", "data-lazy-src", "data-original"):
            m = re.search(rf'{attr}=["\']([^"\']+)["\']', tag, re.I)
            if m:
                u = m.group(1)
                break
        if not u:
            m = re.search(r'\bsrc=["\']([^"\']+)["\']', tag, re.I)
            if m:
                u = m.group(1)
        if u and not u.startswith("data:"):
            data_src_found.append(urljoin(base_url, u))
    data_src_found = dedupe(data_src_found)
    if data_src_found:
        return data_src_found

    # آخر ملاذ: صور noscript حتى لو كانت أقل من الحد الأدنى، خير من لا شيء
    if found:
        return found

    plain_found = [urljoin(base_url, m.group(0)) for m in
                    re.finditer(r'https?://[^\s"\'<>\\]+?\.(?:jpg|jpeg|png|webp|avif)', html)]
    return dedupe(plain_found)


# [إضافة — استخراج عنوان المانهوا التلقائي] يُستخدَم حصرًا بتسمية أرشيف
# zip الناتج (تجربة OCR) — لا يمس الاستخراج/الضغط الفعلي لأي صورة. تخمين
# أفضل جهد فقط (بعض المواقع تضع اسم الموقع فقط بـog:title)، لذا يبقى
# manga_title_override اليدوي بالـworkflow الخيار الأدق دومًا لو التخمين
# غير مُرضٍ.
_TITLE_CHAPTER_CUT_RE = re.compile(r"\s*(?:chapter|ch\.?|الفصل)\s*\d+.*$", re.I)
_TITLE_SITE_SUFFIX_RE = re.compile(r"\s*[-–—|:]\s*[^-–—|:]*$")


def _clean_manga_title(raw: str) -> str:
    """ينظّف عنوان صفحة/وسم HTML خام إلى اسم مانهوا مرجّح: يقصّ أول ذكر
    لكلمة 'Chapter'/'الفصل' ورقم يليها وكل ما بعده (رقم الفصل نفسه ليس
    جزءًا من اسم المانهوا)؛ إن لم توجد كلمة فصل إطلاقًا، يقصّ بدل ذلك أي
    لاحقة اسم موقع شائعة مفصولة بشرطة/خط عمودي/نقطتين (' - SiteName',
    ' | SiteName'). يُرجع سلسلة فارغة لو لم يتبقَّ شيء ذو معنى."""
    if not raw:
        return ""
    text = html_lib.unescape(raw).strip()
    text = re.sub(r"\s+", " ", text)
    m = _TITLE_CHAPTER_CUT_RE.search(text)
    if m:
        text = text[: m.start()].strip()
    else:
        text = _TITLE_SITE_SUFFIX_RE.sub("", text).strip()
    return text.strip(" -–—|:")


def extract_manga_title_from_html(html: str) -> str:
    """يستخرج اسم المانهوا المرجّح من HTML خام لصفحة فصل، بالترتيب: meta
    og:title → <title> → أول <h1>. أفضل تخمين تلقائي فقط، لا دقة مضمونة —
    راجع manga_title_override بالـworkflow للتصحيح اليدوي."""
    m = re.search(
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        html, re.I,
    )
    if not m:
        # بعض المواقع تعكس ترتيب property/content بالوسم
        m = re.search(
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']',
            html, re.I,
        )
    if m:
        cleaned = _clean_manga_title(m.group(1))
        if cleaned:
            return cleaned

    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if m:
        cleaned = _clean_manga_title(m.group(1))
        if cleaned:
            return cleaned

    m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.I | re.S)
    if m:
        inner = re.sub(r"<[^>]+>", " ", m.group(1))  # قد يحوي وسوم فرعية (span...)
        cleaned = _clean_manga_title(inner)
        if cleaned:
            return cleaned

    return ""


def _classify_protection_category(text: str) -> str:
    """[تصحيح حرج جديد] يميّز 'final_block' (حظر WAF/IP نهائي — الانتظار
    لا يفيد) عن 'solvable_challenge' (تحدٍّ متصفح قابل للحل) عن 'none'.
    الترتيب مقصود: عبارات الحظر النهائي أولًا (أدق دليل)، ثم عبارات التحدي
    القابل للحل، ثم رجوع للسلوك القديم (عبارتان معًا)، وأخيرًا لو تطابق
    عنوان مبهم قديم (مثل "attention required") بلا أي دليل جسم يحسم
    الاتجاه، يُصنَّف حظرًا نهائيًا كافتراضي أسلم (هذا ما رُصد فعليًا على
    mangatek.com: نفس العنوان المشترك، لكن الحالة الفعلية حظر لا تحدٍّ)."""
    if any(m in text for m in FINAL_BLOCK_BODY_MARKERS):
        return "final_block"
    if any(m in text for m in SOLVABLE_CHALLENGE_BODY_MARKERS):
        return "solvable_challenge"
    if sum(1 for m in CHALLENGE_BODY_MARKERS if m in text) >= 2:
        return "solvable_challenge"
    if any(m in text for m in CHALLENGE_TITLE_MARKERS):
        return "final_block"
    return "none"


def _classify_challenge_html(html: str) -> str:
    return _classify_protection_category(html.lower())


def _looks_like_challenge_html(html: str) -> bool:
    """[توافق خلفي] غلاف بولياني — أي كود قديم يحتاج بولياني فقط."""
    return _classify_challenge_html(html) != "none"


def _page_number_from_url(url: str) -> float:
    """يستخرج رقم صفحة الفصل من الرابط لو وُجد نمط '/pN/' الشائع (مثل
    procomic: /chapters/{manga}/{chapter}/p3/...). يُستخدَم فقط لإعادة ترتيب
    قائمة صور مستخرَجة عبر مسار fallback نصي عام لا يضمن ترتيب الصفحات
    الفعلي (يعتمد ترتيب ظهورها بالنص الخام/JSON المُضمَّن فقط). الروابط
    التي لا تطابق النمط تُدفَع لنهاية القائمة (inf) بدل كسر الفرز.
    """
    m = re.search(r"/p(\d+)/", url)
    return float(m.group(1)) if m else float("inf")


def _apply_http_content_filter(urls: list[str], profile: dict) -> list[str]:
    """[إضافة procomic] بعض المواقع تُخرِج عبر مسار HTTP المباشر صور محتوى
    حقيقية مختلطة بصور زائدة لا علاقة لها بصفحات الفصل (صورة OG/SEO مصغّرة،
    نسخة معاينة مكررة على نطاق CDN آخر...). 'http_content_pattern' الاختياري
    بالبروفايل يسمح بتحديد نمط تضمين (allowlist) صارم بدل استبعاد كل حالة
    زائدة بمنطق عام قد يخطئ على مواقع أخرى. إن لم يُطابق أي رابط النمط
    (تغيّر بنية الموقع مثلًا) نرجع للقائمة الأصلية كاملة بدل إرجاع فصل فارغ
    بصمت — فشل واضح بالخطوة التالية أفضل من فقدان صامت.
    """
    pattern = profile.get("http_content_pattern")
    if not pattern:
        return urls
    filtered = [u for u in urls if re.search(pattern, u)]
    if not filtered:
        print("  ⚠️ لم يُطابق أي رابط نمط المحتوى المتوقع لهذا البروفايل — استخدام القائمة الكاملة دون تصفية")
        return urls
    excluded = len(urls) - len(filtered)
    if excluded:
        print(f"  🧹 [procomic] استُبعدت {excluded} صورة زائدة (SEO/معاينة مكررة) بواسطة allowlist المحتوى")
    filtered.sort(key=_page_number_from_url)
    return filtered


# ---------- جلسة SeleniumBase المُعاد استخدامها (cf_clearance + UA) ----------
_SB_LOCK = threading.Lock()
_SB_CLEARANCE_LOCK = threading.Lock()
_SB_IMAGE_CACHE: dict[str, bytes] = {}   # url -> بايتات نزّلها المتصفح نفسه (تُستهلك مرة واحدة)
ALLOW_PARTIAL_CHAPTERS = os.environ.get("ALLOW_PARTIAL_CHAPTERS", "true").strip().lower() == "true"
SB_BROWSER_IMAGE_DOWNLOAD = os.environ.get("SB_BROWSER_IMAGE_DOWNLOAD", "true").strip().lower() == "true"
_SB_CLEARANCE: dict[str, dict] = {}   # host -> {"cookie_header": str, "ua": str}


def _host_matches_cookie_domain(host: str, domain: str | None) -> bool:
    d = (domain or "").lstrip(".").lower()
    host = host.lower()
    return not d or host == d or host.endswith("." + d)


def _store_sb_clearance(page_url: str, cookies: list, ua: str | None) -> None:
    host = (urlparse(page_url).hostname or "").lower()
    if not host or not cookies:
        return
    with _SB_CLEARANCE_LOCK:
        _SB_CLEARANCE[host.removeprefix("www.")] = {"cookies": cookies, "ua": ua or UA}


def _find_sb_clearance(host: str) -> dict | None:
    """[إصلاح جذري — run #280] البحث عن جلسة التحدّي بمطابقة النطاق نفسه ثم كل نطاق أب.
    الصور تُخدَّم من نطاق فرعي (smanhwa.starzmanga.com) بينما حُفظت الكوكيز باسم صفحة
    الفصل (starzmanga.com): البحث بالمطابقة التامة كان يُرجع {} فتُطلَب الصور بلا
    cf_clearance وبـUA مختلف عن المتصفح → 403 لكل الصور."""
    host = host.lower().removeprefix("www.")
    parts = host.split(".")
    with _SB_CLEARANCE_LOCK:
        for i in range(len(parts) - 1):   # لا نطابق TLD منفردًا
            entry = _SB_CLEARANCE.get(".".join(parts[i:]))
            if entry:
                return entry
    return None


def _sb_headers_for(url: str) -> dict:
    """ترويسات Cookie/User-Agent للطلبات اللاحقة (صفحات/صور) لنفس النطاق (أو نطاقه الفرعي)
    الذي حُلَّ تحدّيه."""
    host = (urlparse(url).hostname or "").lower()
    entry = _find_sb_clearance(host)
    if not entry:
        return {}
    pairs = [f"{c['name']}={c['value']}" for c in entry["cookies"]
             if c.get("name") and _host_matches_cookie_domain(host, c.get("domain"))]
    headers = {"User-Agent": entry["ua"]}
    if pairs:
        headers["Cookie"] = "; ".join(pairs)
    return headers


_NO_REFERER_HOSTS: set[str] = set()   # نطاقات صور ترفض Referer (تُملأ وقت الجلب)
_SB_SESSION = None
_NO_RETRY_MARK = "[لا إعادة محاولة]"
# صورة صغيرة (أيقونة/شعار جانبي 128x128…) ليست صفحة فصل: تُتخطّى بصمت بلا إعادة محاولة ولا تُحسب فشلًا.
_ICON_MARK = "[أيقونة صغيرة]"


def _get_sb_session():
    global _SB_SESSION
    if _SB_SESSION is None:
        from sb_fetch import SBSession   # استيراد مؤجَّل (تفادي الدوران)
        _SB_SESSION = SBSession()
    return _SB_SESSION


def _close_sb_session() -> None:
    global _SB_SESSION
    sess, _SB_SESSION = _SB_SESSION, None
    if sess is not None:
        try:
            sess.close()
        except Exception:
            pass


import atexit as _atexit
_atexit.register(_close_sb_session)


def _fetch_images_via_sb_sync(chapter_url: str, no_referer: bool = False) -> tuple[list[str], str, str]:
    """جلب صفحة الفصل عبر جلسة SeleniumBase دائمة (متصفح واحد لكل التشغيلة، تسلسليًا) واستخراج صور
    المحتوى من DOM المُنفَّذ بعد التمرير — HTML الخام لا يكفي لأن صفحة القارئ تضم شعارات ومصغّرات
    وودجات. تُحفظ كوكيز cf_clearance/UA لطلبات الصور."""
    with _SB_LOCK:
        try:
            sess = _get_sb_session()
        except ImportError as e:
            return [], f"sb_fetch/seleniumbase غير متاح: {e}", ""
        try:
            res = sess.fetch(chapter_url, download_images=SB_BROWSER_IMAGE_DOWNLOAD,
                             no_referer=no_referer) or {}
        except Exception as e:
            _close_sb_session()   # جلسة مشتبه بها ← تبدأ نظيفة بالمحاولة التالية
            return [], f"فشل تشغيل SeleniumBase: {type(e).__name__}: {e}", ""
    if not res.get("ok"):
        mark = (_NO_RETRY_MARK + " ") if res.get("fatal") else ""
        return [], f"{mark}SeleniumBase لم يتجاوز التحدي: {res.get('error')}", ""
    _store_sb_clearance(chapter_url, res.get("cookies") or [], res.get("user_agent"))
    urls = res.get("images") or []
    if not urls:
        return [], "لم تُستخرَج صور محتوى من DOM بعد حل التحدي", ""
    for u, b in (res.get("image_bytes") or {}).items():
        _SB_IMAGE_CACHE[u] = b
    if no_referer and SB_PREFETCH_IMAGES and urls:
        _prefetch_images_sync(urls, chapter_url, no_referer=True)
    if no_referer:
        # [إصلاح الإنتاج_الكامل] مسارات أخرى (ocr_extraction) تستدعي التنزيل بلا تمرير no_referer فكانت تُرسل
        # Referer فيرفض CDN بـ403. نسجّل نطاقات الصور هنا ليُطبَّق no_referer عليها تلقائيًا بأي مستدعٍ.
        for u in urls:
            h = (urlparse(u).hostname or "").lower()
            if h:
                _NO_REFERER_HOSTS.add(h)
    return urls, "", extract_manga_title_from_html(res.get("html") or "")


SB_PREFETCH_IMAGES = os.environ.get("SB_PREFETCH_IMAGES", "true").strip().lower() == "true"
SB_PREFETCH_CONCURRENCY = max(1, min(12, int(os.environ.get("SB_PREFETCH_CONCURRENCY", "6") or 6)))


def _prefetch_images_sync(urls: list[str], referer: str, no_referer: bool = False) -> int:
    """[إصلاح — فصول طويلة] تنزيل كل بايتات الصور فور جمع الروابط وتخزينها بـ_SB_IMAGE_CACHE: وضع الإنتاج
    الكامل يعالج الصفحات تسلسليًا (OCR) فكانت الصور المتأخرة تُجلَب بعد دقائق من جمع الروابط (فصل 148
    صفحة: 14 صفحة رجعت 128x128 = بديل/انتهاء صلاحية/تقييد من CDN). التنزيل المبكر يُنهي هذه الفجوة.
    ما فشل (أو رجع صورة بديلة) لا يُخزَّن فيعاد بمساره العادي بإعادة المحاولات."""
    from concurrent.futures import ThreadPoolExecutor
    todo = [u for u in dict.fromkeys(urls) if u not in _SB_IMAGE_CACHE]
    if not todo:
        return 0

    def one(u: str) -> bool:
        b, _why = fetch_image_bytes_http_sync(u, referer, no_referer)
        if b:
            _SB_IMAGE_CACHE[u] = b
            return True
        return False

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=SB_PREFETCH_CONCURRENCY) as ex:
        ok = sum(1 for r in ex.map(one, todo) if r)
    print(f"  ⬇️ [تنزيل مبكر] {ok}/{len(todo)} صورة خلال {time.monotonic() - t0:.1f}ث")
    return ok


_SIDE_CHANNEL_DEAD: set[str] = set()      # مضيفات جُرِّبت وفشلت بهذه التشغيلة (قاطع دائرة: لا تكرار)
_SIDE_CHANNEL_LOCK = threading.Lock()
_READING_MARKERS = ("reading-content", "read-container", "readerarea", "chapter-content")
_NON_CONTENT_IMG_RE = re.compile(
    r"(logo|favicon|avatar|banner|emoji|sprite|/themes?/|/plugins/|gravatar|placeholder|loading\.|-\d{2,3}x\d{2,3}\.)",
    re.I)


def _side_channel_urls(chapter_url: str, prefixes: list[str]) -> list[str]:
    """نفس مسار الفصل على مضيفات بديلة (www.) غير مشمولة بقاعدة التحدّي. تُستبعد المطابقة لنفس المضيف."""
    p = urlparse(chapter_url)
    host = (p.hostname or "").lower()
    base = host.removeprefix("www.")
    out = []
    for pref in prefixes:
        alt = (pref + base) if pref else base
        if alt != host:
            out.append(p._replace(netloc=alt + (f":{p.port}" if p.port else "")).geturl())
    return out


def _extract_reading_images(html: str, page_url: str) -> list[str]:
    """صور حاوية القراءة فقط من HTML الثابت (قوالب Madara) — بلا شعارات/مصغّرات. [] إن لا حاوية."""
    low = html.lower()
    idxs = [i for i in (low.find(m) for m in _READING_MARKERS) if i >= 0]
    if not idxs:
        return []
    urls = extract_images_from_html(html[min(idxs):], page_url)
    return [u for u in urls if not _NON_CONTENT_IMG_RE.search(urlparse(u).path)]


def _side_channel_get(url: str):
    hdrs = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,ar;q=0.8",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
    if _cffi_requests is not None:   # بصمة TLS لـChrome — أقوى من requests العادي أمام Cloudflare
        try:
            return _cffi_requests.get(url, headers=hdrs, timeout=25, impersonate="chrome",
                                      allow_redirects=True)
        except Exception:
            pass
    return _HTTP_SESSION.get(url, headers=hdrs, timeout=25, allow_redirects=True)


def _fetch_via_side_channel_sync(chapter_url: str, profile: dict) -> tuple[list[str], str, str]:
    """[قناة جانبية بلا متصفح] يجرّب مضيفات بديلة (profile['side_channel_hosts'] كبوادئ مثل 'www.').
    يُرجع (urls, "", title) عند النجاح، وإلا ([], سبب, "") ليسقط المستدعي إلى SeleniumBase."""
    reasons = []
    for alt in _side_channel_urls(chapter_url, list(profile.get("side_channel_hosts") or [])):
        alt_host = (urlparse(alt).hostname or "").lower()
        with _SIDE_CHANNEL_LOCK:
            if alt_host in _SIDE_CHANNEL_DEAD:
                reasons.append(f"{alt_host}: مُعطَّل بهذه التشغيلة")
                continue
        try:
            resp = _side_channel_get(alt)
        except Exception as e:
            reasons.append(f"{alt_host}: {type(e).__name__}")
            continue
        final_host = (urlparse(str(getattr(resp, "url", alt))).hostname or "").lower()
        cfm = resp.headers.get("cf-mitigated")
        html = resp.text or ""
        if resp.status_code != 200 or cfm or _looks_like_challenge_html(html):
            why = f"{alt_host}: status={resp.status_code}" + (f" cf-mitigated={cfm}" if cfm else "")
            reasons.append(why)
            with _SIDE_CHANNEL_LOCK:
                _SIDE_CHANNEL_DEAD.add(alt_host)   # محمي أيضًا ← لا نكرر بباقي الفصول
            continue
        urls = _extract_reading_images(html, alt)
        if not urls:
            reasons.append(f"{alt_host}: 200 لكن بلا صور حاوية قراءة (final={final_host})")
            continue   # لا نعطّل المضيف: قد يكون الفصل نفسه فارغًا لا المضيف محميًا
        urls = _apply_http_content_filter(urls, profile)
        if not urls:
            reasons.append(f"{alt_host}: كل الصور سقطت بمرشّح المحتوى")
            continue
        print(f"  🛰️ [قناة جانبية] {alt_host}: {len(urls)} صورة بلا متصفح")
        return urls, "", extract_manga_title_from_html(html)
    return [], "القناة الجانبية فشلت — " + "؛ ".join(reasons or ["لا مضيفات بديلة"]), ""


def fetch_via_http_simple_sync(chapter_url: str, profile: dict | None = None) -> tuple[list[str], str, str]:
    use_wayback_proxy = bool(profile and profile.get("use_wayback_proxy"))

    if profile and profile.get("mangadex_api"):
        return _fetch_mangadex_sync(chapter_url, profile)
    if profile and profile.get("sb_page_fetch"):
        if profile.get("side_channel_hosts"):
            urls, why, title = _fetch_via_side_channel_sync(chapter_url, profile)
            if urls:
                return urls, "", title
            print(f"  ↩️ {why} — السقوط إلى SeleniumBase")
        return _fetch_images_via_sb_sync(chapter_url, no_referer=bool(profile.get("no_referer")))
    if use_wayback_proxy:
        # لا مفتاح ولا تسجيل — راجع _wayback_fetch_html. مسار مختلف كليًا
        # عن باقي الفروع (لا "resp" واحد بمعنى الطلب المباشر، بل تسلسل
        # فحص/أرشفة/جلب كامل)، فيُعالَج بدالة مستقلة تُرجع HTML أو رسالة
        # خطأ جاهزة مباشرة.
        html, wayback_err = _wayback_fetch_html(chapter_url)
        if wayback_err:
            return [], wayback_err, ""
    else:
        try:
            headers = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,ar;q=0.8"}
            resp = _HTTP_SESSION.get(chapter_url, headers=headers, timeout=20)
            resp.raise_for_status()
        except Exception as e:
            return [], f"فشل الطلب المباشر: {e}", ""
        html = resp.text

    if _looks_like_challenge_html(html):
        return [], "صفحة تحقق/حماية ظهرت حتى بطلب مباشر — هذا البروفايل غير مناسب لهذا الرابط تحديدًا", ""
    urls = extract_images_from_html(html, chapter_url)
    if not urls:
        return [], "لم يُعثر على صور في HTML الثابت", ""
    if profile:
        urls = _apply_http_content_filter(urls, profile)
    # [إضافة] نفس html المجلوب أصلًا لاستخراج الصور — بلا أي طلب شبكة إضافي.
    title = extract_manga_title_from_html(html)
    return urls, "", title


def _validate_image_bytes(raw_bytes: bytes) -> tuple[bool, str]:
    """[إصلاح منطقي ج] معيار ">= 500 بايت + content-type يبدأ بـimage/" وحده
    ضعيف جدًا: أنظمة حماية كثيرة ترجع 200 مع صورة صغيرة "محظور"/placeholder
    بدل رفض صريح، وتعبر هذي الصورة البديلة سقف 500 بايت بسهولة. هنا نفتح
    البايتات فعليًا بـPIL (نفس آلية compress_image) ونتحقق من أبعاد معقولة
    لصفحة مانهوا حقيقية قبل اعتبارها نجاح — تُستخدم بمسار HTTP والمتصفح معًا،
    وبالتشخيص والإنتاج معًا (نفس الدالتين تُستخدَمان بـprocess_chapter)."""
    try:
        probe = Image.open(BytesIO(raw_bytes))
        probe.verify()
    except Exception as e:
        return False, f"ليست صورة صالحة (فشل فك PIL): {e}"
    try:
        img = Image.open(BytesIO(raw_bytes))
        w, h = img.size
    except Exception as e:
        return False, f"تعذّرت قراءة أبعاد الصورة بعد التحقق: {e}"
    if w < MIN_IMAGE_DIMENSION or h < MIN_IMAGE_DIMENSION:
        return False, f"أبعاد صغيرة جدًا لصفحة مانهوا حقيقية ({w}x{h}) — يُرجَّح صورة بديلة/حظر لا محتوى فعلي"
    return True, ""


try:
    from curl_cffi import requests as _cffi_requests   # اختياري: بصمة TLS مطابقة لـChrome
except Exception:
    _cffi_requests = None


def _http_get_image(img_url: str, headers: dict, force_cffi: bool = False):
    """نداء GET واحد: للنطاقات ذات جلسة تحدٍّ (cf_clearance) أو بروفايل no_referer نستخدم curl_cffi
    بانتحال Chrome إن توفّر (بصمة TLS لا الـUA وحده)، وإلا requests العادي."""
    if (headers.get("Cookie") or force_cffi) and _cffi_requests is not None:
        try:
            return _cffi_requests.get(img_url, headers=headers, timeout=20, impersonate="chrome")
        except Exception:
            pass   # رجوع صامت لـrequests العادي
    return _HTTP_SESSION.get(img_url, headers=headers, timeout=20)


def _describe_http_failure(resp, sent_headers: dict) -> str:
    """سبب فشل مفصَّل: يميّز تحدّي Cloudflare عن منع hotlink عن غياب الكوكي المُرسَل."""
    ctype = resp.headers.get("content-type", "")
    extra = []
    cfm = resp.headers.get("cf-mitigated")
    if cfm:
        extra.append(f"cf-mitigated={cfm}")
    srv = resp.headers.get("server")
    if srv:
        extra.append(f"server={srv}")
    extra.append("cookie=مُرسَل" if sent_headers.get("Cookie") else "cookie=غير مُرسَل")
    try:
        m = re.search(r"<title[^>]*>(.*?)</title>", resp.text[:3000], re.I | re.S)
        if m:
            extra.append(f"title={m.group(1).strip()[:50]!r}")
    except Exception:
        pass
    return f"status={resp.status_code} content-type={ctype!r} [{', '.join(extra)}]"


def fetch_image_bytes_http_sync(img_url: str, referer: str,
                                no_referer: bool = False) -> tuple[bytes | None, str | None]:
    last_reason = "سبب غير معروف"
    if (urlparse(img_url).hostname or "").lower() in _NO_REFERER_HOSTS:
        no_referer = True
    cached = _SB_IMAGE_CACHE.pop(img_url, None)
    if cached:
        valid, why = _validate_image_bytes(cached)
        if valid:
            return cached, None
        if "أبعاد صغيرة" in why:
            return None, f"{_ICON_MARK} {why}"
        last_reason = f"نسخة المتصفح مرفوضة: {why}"
    for attempt in range(1, IMG_FETCH_RETRIES + 1):
        try:
            headers = {"User-Agent": UA, **_sb_headers_for(img_url)}
            if not no_referer:
                headers["Referer"] = referer
            if headers.get("Cookie") or no_referer:
                # ترويسات متصفح حقيقي لطلب صورة (تُضاف لنطاقات التحدّي وبروفايلات no_referer)
                headers.setdefault("Accept", "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8")
                headers.setdefault("Accept-Language", "en-US,en;q=0.9")
                headers.setdefault("Sec-Fetch-Dest", "image")
                headers.setdefault("Sec-Fetch-Mode", "no-cors")
                headers.setdefault("Sec-Fetch-Site", "cross-site" if no_referer else "same-site")
            resp = _http_get_image(img_url, headers, force_cffi=no_referer)
            ctype = resp.headers.get("content-type", "")
            if resp.ok and (ctype.startswith("image/") or ctype == ""):
                if resp.content and len(resp.content) >= 500:
                    valid, why = _validate_image_bytes(resp.content)
                    if valid:
                        return resp.content, None
                    if "أبعاد صغيرة" in why:
                        return None, f"{_ICON_MARK} {why}"   # أيقونة جانبية: لا إعادة محاولة ولا احتياطي متصفح
                    last_reason = why
                else:
                    last_reason = f"جسم الاستجابة فارغ/صغير جدًا ({len(resp.content)} بايت)"
            else:
                last_reason = _describe_http_failure(resp, headers)
        except Exception as e:
            last_reason = f"استثناء: {e}"
        if attempt < IMG_FETCH_RETRIES:
            time.sleep(0.6 * attempt)
    # [احتياطي] جلسة SeleniumBase حيّة ← محاولة أخيرة من داخل المتصفح (يحمل بصمته وكوكيزه كاملة)
    if _SB_SESSION is not None:
        try:
            with _SB_LOCK:
                got = _SB_SESSION.fetch_bytes([img_url], no_referer=no_referer) or {}
            b = got.get(img_url)
            if b:
                valid, why = _validate_image_bytes(b)
                if valid:
                    return b, None
                last_reason = f"{last_reason} | المتصفح: {why}"
        except Exception as e:
            last_reason = f"{last_reason} | فشل احتياطي المتصفح: {e}"
    return None, last_reason


async def fetch_image_bytes_http(img_url: str, referer: str, no_referer: bool = False):
    return await asyncio.to_thread(fetch_image_bytes_http_sync, img_url, referer, no_referer)


# ---------------------------- مسار المتصفح (mangatuk / mangatime / olympustaff / auto) ----------------------------

async def classify_challenge_page(page) -> str:
    """[تصحيح حرج جديد] يرجع 'final_block' / 'solvable_challenge' / 'none'
    بدل بولياني وحيد — يُستخدَم بمسار الإنتاج والتشخيص لتفادي انتظار
    5+CONTENT_WAIT_MS ثانية كاملة على صفحة حظر نهائي لا يحلّها الانتظار
    أبدًا (راجع _classify_protection_category وتعليقه أعلى الملف)."""
    try:
        title = (await page.title() or "").lower()
    except Exception:
        title = ""
    try:
        body_text = ""
        if await page.query_selector("body"):
            body_text = (await page.inner_text("body"))[:800].lower()
    except Exception:
        body_text = ""
    category = _classify_protection_category(f"{title} {body_text}")
    if category != "none":
        return category
    # [تحسين احترافي] كان مسار الإنتاج يستخدم مجموعة ماركرز عامة فقط
    # (Cloudflare أساسًا)، بينما classify_protection_signatures (يغطي
    # PerimeterX/DataDome/Imperva/Akamai/hCaptcha/reCAPTCHA/Sucuri/جدار
    # إعلانات) كان مفعّلًا بوضع التشخيص حصرًا. إعادة استخدامه هنا (بلا أي
    # آلية جديدة) يوسّع الكشف الإنتاجي بصفر تكلفة إضافية حقيقية. مزوّدون
    # عامون غير مصنَّفين نهاية/تحدٍّ صراحةً → يُعامَلون كتحدٍّ قابل للمحاولة
    # (السلوك السابق قبل هذا التصحيح، أسلم من إسقاطهم كحظر نهائي بلا دليل).
    vendors = classify_protection_signatures(f"{title} {body_text}")
    if vendors:
        print(f"  🛡️ مزوّد حماية مكتشَف: {', '.join(vendors)}")
        return "solvable_challenge"
    return "none"


async def looks_like_challenge_page(page) -> bool:
    """[توافق خلفي] غلاف بولياني فوق classify_challenge_page."""
    return await classify_challenge_page(page) != "none"


# نمط إطار Turnstile — يغطي كلا الشكلين المعروفين: الودجت المُضمَّن بنموذج
# عادي (src يحوي /turnstile/) وصفحة التحدي الكاملة (src يحوي challenges.
# cloudflare.com مباشرة، كحال starzmanga.com الذي رُصد فعليًا بالتشخيص).
TURNSTILE_IFRAME_SELECTOR = 'iframe[src*="challenges.cloudflare.com"], iframe[src*="/turnstile/"]'


# [إضافة — احتياطي تشخيصي فقط] عند غياب iframe مطابق تمامًا (حالة
# starzmanga.com الفعلية: الودجت "Verifying..." + شعار Cloudflare يظهر
# داخل body مباشرة، لا داخل iframe منفصل بصفحة "Just a moment..." هذه
# تحديدًا)، نبحث عن حاوٍ مرئي يحتمل أنه صندوق الودجت نفسه بدل الاستسلام.
# محددات عامة مقصودة (لا نص إنجليزي/عربي محدد لتفادي هشاشة الترجمة):
WIDGET_CONTAINER_FALLBACK_SELECTORS = (
    '[class*="turnstile"]', '[id*="turnstile"]',
    '[class*="challenge"]', '[id*="challenge"]',
    '[class*="cf-"]',
)


async def _find_widget_container_fallback(page):
    """[إضافة — احتياطي فقط، غير مستخدَم بالمسار الإنتاجي افتراضيًا]
    يبحث عن أول عنصر مرئي (bounding_box فعلي) يطابق أحد المحددات العامة
    أعلاه، خارج أي iframe (داخل body الصفحة الرئيسية مباشرة). لا يفترض
    أنه الودجت الصحيح بالضرورة — مجرد أفضل تخمين متاح حين يغيب iframe
    الفعلي، ويُسجَّل صراحة كـ"fallback" بنتيجة النقر ليُميَّز عن نقرة
    iframe حقيقية عند المراجعة."""
    for sel in WIDGET_CONTAINER_FALLBACK_SELECTORS:
        try:
            el = await page.query_selector(sel)
            if not el:
                continue
            box = await el.bounding_box()
            if box and box["width"] >= 5 and box["height"] >= 5:
                return el, box
        except Exception:
            continue
    return None, None


async def attempt_click_turnstile_checkbox(
    page, iframe_timeout_ms: int = 8000, try_widget_fallback: bool = False
) -> dict:
    """[إضافة — حل Turnstile بالنقر المجاني، بلا أي خدمة خارجية مدفوعة]
    محاولة أفضل جهد فقط — النجاح غير مضمون إطلاقًا، خصوصًا من IP مركز
    بيانات (GitHub Actions runner راجع runner_network_info بالتقارير: مثلًا
    AS8075 Microsoft/Azure) — راجع نقاش المحادثة: الاختبارات الفعلية
    المنشورة عام 2026 تُظهر Playwright عادي + stealth على IP مركز بيانات
    ينجح بنسبة منخفضة جدًا مقابل Turnstile التفاعلي تحديدًا (بعكس التحدي
    الصامت البسيط الذي كان يُحل بالانتظار وحده، راجع olympustaff سابقًا).

    Cloudflare لا يوثّق بنية DOM الداخلية لإطار Turnstile رسميًا (وقد
    تتغيّر بلا إشعار)، فالنقر هنا بإحداثيات فأرة محسوبة من bounding_box
    الإطار نفسه (لا محددات CSS داخلية هشة، ولا إحداثيات ثابتة مفترضة
    لحجم نافذة معيّن) — مربع النقر التفاعلي بمعظم تنسيقات Turnstile
    الحالية قرب الحافة اليسرى للإطار، لا منتصف عرضه (باقي الإطار نص
    "Verify you are human" فقط بلا تفاعل).

    iframe_timeout_ms: مهلة البحث عن iframe (افتراضيًا 8000 كسلوك الإنتاج
    الأصلي بلا تغيير — يُخفَّض بوضع التشخيص الممتد لأن الانتظار الصافي
    الطويل يسبقه أصلًا فلا حاجة لمهلة طويلة إضافية هنا).
    try_widget_fallback: افتراضيًا False (سلوك الإنتاج الحالي بلا أي
    تغيير) — يُفعَّل فقط بوضع التشخيص الممتد. لو True ولم يُعثر على
    iframe، يُجرَّب _find_widget_container_fallback كبديل.

    يُعيد قاموسًا تشخيصيًا خامًا فقط (iframe_found/clicked/error/
    click_method) — لا حكمًا نهائيًا على نجاح الحل؛ المستدعي يُعيد
    classify_challenge_page بعد الانتظار وإعادة التحميل ليقرر فعليًا هل
    انحل التحدي."""
    result = {"iframe_found": False, "clicked": False, "error": None, "click_method": "none"}
    box = None
    try:
        iframe_el = await page.wait_for_selector(
            TURNSTILE_IFRAME_SELECTOR, timeout=iframe_timeout_ms, state="attached"
        )
        result["iframe_found"] = True
        box = await iframe_el.bounding_box()
        if not box or box["width"] < 5 or box["height"] < 5:
            result["error"] = "إطار Turnstile موجود لكن بلا أبعاد مرئية (bounding_box فارغ/مخفي)"
            box = None
        else:
            result["click_method"] = "iframe"
    except Exception as e:
        result["error"] = f"لم يُعثر على إطار Turnstile خلال {iframe_timeout_ms}ms: {e}"

    if box is None and try_widget_fallback:
        _, fallback_box = await _find_widget_container_fallback(page)
        if fallback_box:
            box = fallback_box
            result["click_method"] = "widget_container_fallback"
            result["error"] = None
        elif not result["iframe_found"]:
            result["error"] = (result["error"] or "") + " — لا حاوٍ احتياطي مرئي أيضًا"

    if box is None:
        return result

    try:
        click_x = box["x"] + 30
        click_y = box["y"] + box["height"] / 2
        # [نمط سلوكي] نقرة فورية عند ظهور الإطار مباشرة إشارة آلية شائعة
        # بأنظمة الحماية السلوكية — تأخير عشوائي + حركة فأرة تقريبية قبل
        # النقرة الفعلية بدل قفزة مباشرة لإحداثي واحد.
        await page.wait_for_timeout(random.randint(700, 1900))
        try:
            await page.mouse.move(max(click_x - 15, 0), max(click_y - 8, 0), steps=6)
            await page.wait_for_timeout(random.randint(80, 220))
        except Exception:
            pass
        await page.mouse.click(click_x, click_y)
        result["clicked"] = True
    except Exception as e:
        result["error"] = f"فشل النقر: {e}"
    return result


# [إضافة — تشخيص ممتد فقط، لا يُستخدَم بالمسار الإنتاجي open_and_collect]
# ينفّذ بالضبط التسلسل المتفق عليه: انتظار صافٍ (بلا نقر/reload) حتى
# EXTENDED_WAIT_MAX_SEC، فقط لو لم ينحل التحدي خلاله تبدأ 3 محاولات نقر
# بفاصل 5 ثوانٍ بين كل محاولة، ثم reload أخير + فحص نهائي.
EXTENDED_WAIT_MAX_SEC = 60
EXTENDED_WAIT_POLL_SEC = 2
EXTENDED_CLICK_ATTEMPTS = 3
EXTENDED_CLICK_GAP_SEC = 5


async def probe_challenge_with_extended_wait(page) -> dict:
    """[إضافة — تشخيص ممتد] يُستدعى فقط من browser_probe التشخيصي حين
    protection_category == 'solvable_challenge'. لا يلمس open_and_collect
    الإنتاجي إطلاقًا.

    المرحلة أ — انتظار صافٍ: استطلاع classify_challenge_page كل
    EXTENDED_WAIT_POLL_SEC حتى EXTENDED_WAIT_MAX_SEC، بلا أي نقر أو
    reload — يختبر رقميًا هل يكفي الصبر وحده (فرضية المستخدم) بمعزل تام
    عن فرضية حظر سمعة IP عند الحافة.

    المرحلة ب — 3 نقرات فقط لو لم ينحل التحدي خلال كامل مهلة الانتظار
    الصافي: كل محاولة تجرب iframe الحقيقي أولًا (مهلة قصيرة 3 ثوانٍ، لأن
    الانتظار الصافي الطويل غطّى الاحتمال الأكبر لظهوره) ثم fallback صندوق
    الودجت المرئي (raise عند غيابه أيضًا). فاصل 5 ثوانٍ بين كل محاولة
    ونظيرتها (لا قبل الأولى)."""
    probe = {
        "pure_wait": {
            "max_wait_sec": EXTENDED_WAIT_MAX_SEC, "poll_interval_sec": EXTENDED_WAIT_POLL_SEC,
            "resolved_during_pure_wait": False, "elapsed_until_resolved_sec": None,
            "final_category_after_wait": None,
        },
        "click_attempts": [],
        "final_after_reload": {
            "attempted": False, "category": None, "resolved": None, "error": None,
        },
    }

    # --- المرحلة أ: انتظار صافٍ فقط ---
    _wait_start = time.monotonic()
    elapsed = 0.0
    category = await classify_challenge_page(page)
    while elapsed < EXTENDED_WAIT_MAX_SEC:
        if category != "solvable_challenge":
            probe["pure_wait"]["resolved_during_pure_wait"] = True
            probe["pure_wait"]["elapsed_until_resolved_sec"] = round(elapsed, 1)
            break
        await page.wait_for_timeout(int(EXTENDED_WAIT_POLL_SEC * 1000))
        elapsed = time.monotonic() - _wait_start
        category = await classify_challenge_page(page)
    probe["pure_wait"]["final_category_after_wait"] = category

    if category != "solvable_challenge":
        # انحل بالانتظار الصافي وحده — فرضية المستخدم صحيحة هنا، لا داعي
        # لأي نقر إطلاقًا.
        return probe

    # --- المرحلة ب: 3 نقرات، فاصل 5 ثوانٍ بين كل واحدة، بعد الانتظار فقط ---
    for i in range(EXTENDED_CLICK_ATTEMPTS):
        if i > 0:
            await page.wait_for_timeout(int(EXTENDED_CLICK_GAP_SEC * 1000))
        click_result = await attempt_click_turnstile_checkbox(
            page, iframe_timeout_ms=3000, try_widget_fallback=True
        )
        click_result["attempt_number"] = i + 1
        probe["click_attempts"].append(click_result)
        # لو انحل التحدي فورًا بعد نقرة، لا داعي لمتابعة النقرات الباقية
        current = await classify_challenge_page(page)
        if current != "solvable_challenge":
            break

    # --- reload أخير + فحص نهائي (يطابق منطق الإنتاج الحالي بعد النقر) ---
    probe["final_after_reload"]["attempted"] = True
    try:
        await page.reload(wait_until="load", timeout=NAV_TIMEOUT_MS)
        final_category = await classify_challenge_page(page)
        probe["final_after_reload"]["category"] = final_category
        probe["final_after_reload"]["resolved"] = final_category == "none"
    except Exception as e:
        probe["final_after_reload"]["error"] = f"فشلت إعادة التحميل الأخيرة: {e}"
        probe["final_after_reload"]["resolved"] = False

    return probe


async def count_real_images(page) -> int:
    try:
        return await page.eval_on_selector_all(
            "img",
            """els => els.filter(e => {
                const u = e.getAttribute('data-src') || e.getAttribute('data-lazy-src')
                    || e.getAttribute('data-original') || e.currentSrc || e.src || '';
                return u.length > 10 && !u.startsWith('data:');
            }).length"""
        )
    except Exception:
        return 0


async def wait_for_real_images(page, max_wait_ms: int, poll_ms: int) -> int:
    elapsed = 0
    last_count = -1
    stable_rounds = 0
    while elapsed < max_wait_ms:
        count = await count_real_images(page)
        if count > 0 and count == last_count:
            stable_rounds += 1
            if stable_rounds >= 2:
                return count
        else:
            stable_rounds = 0
        last_count = count
        await page.wait_for_timeout(poll_ms)
        elapsed += poll_ms
    return max(last_count, 0)


async def dismiss_adblock_wall_timed(page, max_wait_ms: int = 45000) -> dict:
    """نسخة تشخيصية من كاشف/متجاوِز جدار مانع الإعلانات: تقيس فعليًا (لا
    تخمين) كم ثانية استغرق الزر ليصبح مرئيًا وغير معطّل، بدل انتظار مدة
    ثابتة. تُستخدَم بوضع التشخيص فقط لقياس القيمة الحقيقية لكل موقع."""
    result = {"detected": False, "became_ready_after_sec": None, "clicked": False,
              "button_snippet": None, "timed_out": False}
    try:
        locator = page.get_by_text(ADBLOCK_WALL_TEXT_PATTERN)
        if await locator.count() == 0:
            return result
        result["detected"] = True
        target = locator.first
        try:
            result["button_snippet"] = (await target.evaluate("el => el.outerHTML"))[:300]
        except Exception:
            pass

        start = time.monotonic()
        elapsed_ms, poll_ms, ready = 0, 1000, False
        while elapsed_ms < max_wait_ms:
            try:
                if await target.is_visible() and await target.is_enabled():
                    ready = True
                    break
            except Exception:
                pass
            await page.wait_for_timeout(poll_ms)
            elapsed_ms += poll_ms
        result["became_ready_after_sec"] = round(time.monotonic() - start, 1)
        result["timed_out"] = not ready

        try:
            await target.click(timeout=3000)
            result["clicked"] = True
        except Exception:
            try:
                await target.evaluate("el => el.click()")
                result["clicked"] = True
            except Exception:
                result["clicked"] = False
        await page.wait_for_timeout(1200)
    except Exception as e:
        result["error"] = str(e)
    return result


async def collect_images_while_scrolling(page, content_selectors: list[str], scroll_meta: dict | None = None) -> list[dict]:
    # [إضافة — البند 4] scroll_meta اختياري: لو مُرِّر dict، يُملأ في مكانه
    # بعدد جولات التمرير الفعلية وسبب التوقف — كي يميّز التشخيص "توقف مبكر
    # لاستقرار محتوى" عن "وصول السقف الزمني" عن "تذبذب حماية حقيقي محتمل"
    # (راجع consistency_diffs بين تشغيلتين، البند 3 بتوصية التشخيص). بلا
    # تغيير أي سلوك أو توقيع بالمسار الإنتاجي (extract_image_urls لا يمرره).
    if scroll_meta is not None:
        scroll_meta.update({
            "rounds_completed": 0, "stop_reason": "max_steps_reached",
            "content_stable_rounds_required": 4,
        })
    seen: dict[str, dict] = {}

    def merge(items):
        for it in items:
            u = it.get("url")
            if not u:
                continue
            if u not in seen:
                seen[u] = {"ctx": it.get("ctx", ""), "matched": set(it.get("matched", []))}
            else:
                seen[u]["matched"].update(it.get("matched", []))

    def content_matched_count() -> int:
        return sum(1 for v in seen.values() if v["matched"])

    try:
        await page.evaluate("window.scrollTo(0, 0)")
    except Exception:
        pass
    await page.wait_for_timeout(300)

    start = time.monotonic()
    stable_rounds = 0
    content_stable_rounds = 0
    last_content_count = -1
    CONTENT_STABLE_ROUNDS_REQUIRED = 4
    round_num = 0
    for _ in range(SCROLL_MAX_STEPS):
        round_num += 1
        if scroll_meta is not None:
            scroll_meta["rounds_completed"] = round_num
        if time.monotonic() - start > SCROLL_MAX_TOTAL_SEC:
            print(f"  ⏱️ توقف التمرير عند السقف الزمني ({SCROLL_MAX_TOTAL_SEC}ث) — استخدام ما جُمع حتى الآن")
            if scroll_meta is not None:
                scroll_meta["stop_reason"] = "time_limit"
            break
        try:
            items = await page.eval_on_selector_all("img", COLLECT_IMAGES_JS, content_selectors)
        except Exception:
            items = []
        before = len(seen)
        merge(items)
        grew = len(seen) > before

        cur_content = content_matched_count()
        if cur_content > 0 and cur_content == last_content_count:
            content_stable_rounds += 1
        else:
            content_stable_rounds = 0
        last_content_count = cur_content

        try:
            reached_bottom = await page.evaluate(
                "(window.innerHeight + window.scrollY) >= (document.body.scrollHeight - 50)"
            )
        except Exception:
            reached_bottom = True

        if reached_bottom and not grew:
            stable_rounds += 1
            if stable_rounds >= 2:
                if scroll_meta is not None:
                    scroll_meta["stop_reason"] = "stable_no_growth_at_bottom"
                break
        else:
            stable_rounds = 0

        if content_stable_rounds >= CONTENT_STABLE_ROUNDS_REQUIRED:
            print(f"  ⏱️ استقرت صور محتوى القراءة الفعلية ({cur_content}) — إيقاف التمرير مبكرًا")
            if scroll_meta is not None:
                scroll_meta["stop_reason"] = "content_stable_early_stop"
            break

        if not reached_bottom:
            try:
                # [تحسين احترافي] كسر ثابت التمرير (0.85 دومًا) بنسبة عشوائية
                # ضمن مدى معقول — الأنماط الثابتة تمامًا مؤشر كشف سلوكي
                # شائع لدى أنظمة الحماية المتقدمة (DataDome/PerimeterX)،
                # بصرف النظر عن نجاح تمويه navigator.webdriver.
                fraction = random.uniform(0.6, 0.95)
                await page.evaluate(f"window.scrollBy(0, Math.round(window.innerHeight * {fraction}))")
            except Exception:
                pass
        # نفس المنطق: تأخير مُهتزّ بدل SCROLL_STEP_WAIT_MS الثابت حرفيًا.
        jitter_ms = int(SCROLL_STEP_WAIT_MS * random.uniform(0.75, 1.4))
        await page.wait_for_timeout(jitter_ms)

    for pos_expr in ["document.body.scrollHeight", "0"]:
        try:
            await page.evaluate(f"window.scrollTo(0, {pos_expr})")
        except Exception:
            pass
        await page.wait_for_timeout(400)
        try:
            items = await page.eval_on_selector_all("img", COLLECT_IMAGES_JS, content_selectors)
            merge(items)
        except Exception:
            pass

    return [{"url": u, "ctx": v["ctx"], "matched": v["matched"]} for u, v in seen.items()]


async def snapshot_images(page, content_selectors: list[str]) -> list[dict]:
    try:
        items = await page.eval_on_selector_all("img", COLLECT_IMAGES_JS, content_selectors)
    except Exception:
        items = []
    return [{"url": it["url"], "ctx": it.get("ctx", ""), "matched": set(it.get("matched", []))}
            for it in items if it.get("url")]


def _filter_widget_context(items: list[dict]) -> list[dict]:
    kept, excluded_widget = [], 0
    for item in items:
        if WIDGET_CONTEXT_PATTERN.search(item.get("ctx", "")):
            excluded_widget += 1
            continue
        kept.append(item)
    if excluded_widget:
        print(f"  🧹 استُبعدت {excluded_widget} صورة بسبب سياق ودجت (مقترح/مشابه/إعلان...)")
    return kept


def _apply_domain_filter(urls: list[str]) -> list[str]:
    if not STRICT_DOMAIN_FILTER or len(urls) < 4:
        return urls
    domains = [urlparse(u).hostname for u in urls]
    majority_domain, _ = Counter(domains).most_common(1)[0]
    before = len(urls)
    urls = [u for u in urls if urlparse(u).hostname == majority_domain]
    if len(urls) != before:
        print(f"  🌐 استُبعدت {before - len(urls)} صورة من نطاق مختلف عن {majority_domain}")
    return urls


async def extract_image_urls(page, base_url: str, do_scroll: bool, do_widget_filter: bool, selectors: list[str] | None = None) -> list[str]:
    # [إضافة — المرحلة ج] selectors اختياري (extra_selectors من بروفايل
    # الموقع، مدموجة مسبقًا بواسطة المستدعي) — الافتراض CONTENT_SELECTORS
    # العامة كما كان دومًا، بلا تغيير سلوك لأي بروفايل موجود لا يحدد الحقل.
    selectors = selectors or CONTENT_SELECTORS
    try:
        items = await (collect_images_while_scrolling(page, selectors) if do_scroll
                       else snapshot_images(page, selectors))
    except Exception:
        items = []

    filtered = _filter_widget_context(items) if do_widget_filter else items

    if filtered:
        for selector in selectors:
            matched_urls = dedupe([
                urljoin(base_url, item["url"])
                for item in filtered
                if selector in item["matched"]
            ])
            if len(matched_urls) >= 3:
                return _apply_domain_filter(matched_urls)

        all_urls = dedupe([urljoin(base_url, item["url"]) for item in filtered])
        if all_urls:
            return _apply_domain_filter(all_urls)

    # [تصحيح حرج ٢] نفس منطق الحد الأدنى: لا نثق بـnoscript بمتصفح إلا إذا
    # حوى عددًا كافيًا من الصور، وإلا نتابع لآخر ملاذ (مسح HTML الخام للصفحة).
    noscript_imgs = await page.eval_on_selector_all("noscript", "els => els.map(e => e.innerHTML)")
    found = []
    for html in noscript_imgs:
        for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', html):
            found.append(urljoin(base_url, m.group(1)))
    found = dedupe(found)
    if len(found) >= MIN_NOSCRIPT_IMAGES:
        return found

    html = await page.content()
    plain_found = [urljoin(base_url, m.group(0)) for m in
                    re.finditer(r'https?://[^\s"\'<>\\]+?\.(?:jpg|jpeg|png|webp|avif)', html)]
    plain_found = dedupe(plain_found)
    if plain_found:
        return plain_found

    # آخر ملاذ: صور noscript حتى لو أقل من الحد الأدنى، خير من لا شيء
    return found


async def fetch_image_bytes(context, img_url: str, referer: str):
    last_reason = "سبب غير معروف"
    for attempt in range(1, IMG_FETCH_RETRIES + 1):
        try:
            resp = await context.request.get(
                img_url, headers={"Referer": referer, "User-Agent": UA}, timeout=20000,
            )
            ctype = resp.headers.get("content-type", "")
            if resp.ok and (ctype.startswith("image/") or ctype == ""):
                body = await resp.body()
                if body and len(body) >= 500:
                    valid, why = await asyncio.to_thread(_validate_image_bytes, body)
                    if valid:
                        return body, None
                    last_reason = why
                else:
                    last_reason = f"جسم الاستجابة فارغ/صغير جدًا ({len(body) if body else 0} بايت)"
            else:
                last_reason = f"status={resp.status} content-type={ctype!r}"
        except Exception as e:
            last_reason = f"استثناء: {e}"
        if attempt < IMG_FETCH_RETRIES:
            await asyncio.sleep(0.6 * attempt)
    return None, last_reason


async def open_and_collect(browser, chapter_url: str, attempt: int, profile: dict):
    context = await browser.new_context(
        user_agent=UA, viewport={"width": 1280, "height": 1000}, locale="en-US",
        extra_http_headers={"Accept-Language": "en-US,en;q=0.9,ar;q=0.8"},
    )
    # [تحسين احترافي] استبدال الترقيع اليدوي الوحيد (navigator.webdriver
    # فقط) بحمولة stealth كاملة (WebGL/plugins/chrome.runtime/UA-CH...) —
    # راجع تعريف _STEALTH أعلى الملف لسبب الاختيار.
    # [إضافة — المرحلة ج] do_stealth اختياري بالبروفايل (افتراضه True كسلوك
    # الإنتاج الحالي بلا تغيير) — يُعطَّل فقط لو التشخيص أثبت رقميًا لهذا
    # الموقع تحديدًا أن stealth لا يغيّر شيئًا (راجع stealth_comparison).
    if profile.get("do_stealth", True):
        await _STEALTH.apply_stealth_async(context)
    page = await context.new_page()

    navigated = False
    wait_strategy = "domcontentloaded" if attempt == 1 else "load"
    try:
        await page.goto(chapter_url, wait_until=wait_strategy, timeout=NAV_TIMEOUT_MS)
        navigated = True
    except Exception as e:
        print(f"  ⚠️ تعذّر تحميل الصفحة ({wait_strategy}): {e}")

    # [تصحيح حرج جديد — Fail-fast] يتتبّع صراحة هل استقرت الحالة على حظر
    # نهائي (سواء من أول فحص، أو بعد إعادة تحميل تحدٍّ قابل للحل) — يُستخدَم
    # أدناه لتخطي CONTENT_WAIT_MS كاملة أيضًا، لا فقط انتظار الـ5 ثوانٍ.
    final_block_confirmed = False
    if navigated:
        category = await classify_challenge_page(page)
        if category == "final_block":
            # حظر WAF/IP نهائي: لا فائدة إطلاقًا من انتظار 5 ثوانٍ + إعادة
            # تحميل + CONTENT_WAIT_MS كاملة (كانت تُهدَر بالكامل على
            # mangatek.com رغم استحالة الحل بالانتظار).
            print("  🚫 حظر نهائي (WAF/IP block) مكتشَف — تخطي الانتظار وإعادة التحميل، لا يمكن حله بالانتظار")
            final_block_confirmed = True
        elif category == "solvable_challenge":
            print("  🛡️ تحدٍّ متصفح قابل للحل (Cloudflare أو ما شابه) — محاولة نقر مربع Turnstile (حل مجاني، غير مضمون)...")
            click_result = await attempt_click_turnstile_checkbox(page)
            if click_result["clicked"]:
                print("  🖱️ نُقر مربع Turnstile — انتظار معالجة الخادم للنقرة قبل إعادة التحميل...")
            elif click_result["iframe_found"]:
                print(f"  ⚠️ إطار Turnstile موجود لكن تعذّر تحديد مربع نقر صالح: {click_result['error']}")
            else:
                print(f"  ℹ️ لا إطار Turnstile تفاعلي ظاهر (غالبًا فحص صامت يُحل بالانتظار وحده): {click_result['error']}")
            await page.wait_for_timeout(5000)
            try:
                await page.reload(wait_until="load", timeout=NAV_TIMEOUT_MS)
                # [إصلاح منطقي أ] لا نفترض أن الreload حلّ التحدي — نعيد الفحص
                # فعليًا بعده مباشرة (أغلب تحديات Cloudflare JS تنحل تلقائيًا
                # خلال الانتظار، لكن ليس كلها).
                still = await classify_challenge_page(page)
                if still == "none":
                    print("  ✅ التحدي انحل بعد إعادة التحميل")
                elif still == "final_block":
                    print("  🚫 اتضح بعد إعادة التحميل أنها صفحة حظر نهائي — لا فائدة من محاولات إضافية")
                    final_block_confirmed = True
                else:
                    print("  ⚠️ التحدي ما زال ظاهرًا بعد إعادة التحميل")
            except Exception as e:
                print(f"  ⚠️ فشلت إعادة التحميل بعد صفحة التحقق: {e}")

    # [إضافة — المرحلة ج] content_wait_ms اختياري بالبروفايل (افتراضه
    # CONTENT_WAIT_MS العام كما كان دومًا) — يسمح بمهلة انتظار مبنية على
    # منحنى استقرار فعلي مقاس لهذا الموقع تحديدًا بدل 20 ثانية ثابتة للجميع.
    # [تصحيح حرج جديد — Fail-fast] لو تأكّد حظر نهائي أعلاه، لا معنى
    # لاستطلاع CONTENT_WAIT_MS كاملة أيضًا — لن تظهر أي صورة محتوى حقيقية
    # على صفحة حظر نهائي مهما طال الانتظار.
    if final_block_confirmed:
        found_count = 0
        print("  🖼️ صور حقيقية مكتشفة عند أعلى الصفحة (تشخيصي): 0 (تخطي الانتظار — حظر نهائي مؤكَّد)")
    else:
        content_wait_ms = profile.get("content_wait_ms", CONTENT_WAIT_MS)
        found_count = await wait_for_real_images(page, content_wait_ms, CONTENT_POLL_MS)
        print(f"  🖼️ صور حقيقية مكتشفة عند أعلى الصفحة (تشخيصي): {found_count}")

    t0 = time.monotonic()
    do_scroll = profile.get("do_scroll", True)
    do_widget_filter = profile.get("do_widget_filter", True)
    # [إضافة — المرحلة ج] extra_selectors اختياري بالبروفايل — تُدمَج مع
    # CONTENT_SELECTORS العامة (بلا تكرار) بدل استبدالها، فلا تُفقَد صور
    # تُطابق محددات المحتوى المعروفة أصلًا.
    extra_selectors = [s for s in profile.get("extra_selectors", []) if s not in CONTENT_SELECTORS]
    selectors = CONTENT_SELECTORS + extra_selectors if extra_selectors else CONTENT_SELECTORS
    image_urls = await extract_image_urls(page, chapter_url, do_scroll, do_widget_filter, selectors)
    print(f"  ⏱️ زمن الاستخراج: {time.monotonic() - t0:.1f}ث")

    # [إضافة — استخراج العنوان] يجب أن يحدث هنا، قبل page.close() مباشرة —
    # لا فرصة لقراءة محتوى الصفحة من بعده. مقيَّد بـimage_urls غير فارغة
    # عمدًا: لو الصفحة صفحة تحدٍّ/حظر (لا صور محتوى فعلية)، عنوانها غالبًا
    # نصّ التحدي نفسه ("Just a moment...") لا اسم المانهوا — لا فائدة من
    # التقاطه، وأفضل ترك title فارغًا يُعالَج لاحقًا (fallback بالتسمية).
    title = ""
    if image_urls:
        try:
            page_html = await page.content()
            title = extract_manga_title_from_html(page_html)
        except Exception as e:
            print(f"  ⚠️ تعذّر استخراج عنوان المانهوا من الصفحة: {e}")

    await page.close()

    if not image_urls:
        await context.close()
        reason = "لم يتم تحميل الصفحة أصلًا (انتهت المهلة)" if not navigated else "اكتمل تحميل الصفحة لكن لم يُعثر على صور"
        return None, [], reason, ""
    if not navigated:
        print("  ℹ️ ملاحظة: حدث goto لم يُطلَق (انتهت مهلته) لكن المحتوى الحقيقي كان قد اكتمل فعليًا — نُكمل به")
    print(f"  📊 إجمالي الصور: {len(image_urls)}")
    return context, image_urls, "", title


# ---------------------------- منطق مشترك (يعمل مهما كان المسار) ----------------------------

def _image_width_only(raw_bytes: bytes) -> int:
    """عرض الصورة من الترويسة فقط (بلا فك ترميز كامل)؛ 0 عند الفشل."""
    try:
        with Image.open(BytesIO(raw_bytes)) as im:
            return int(im.width)
    except Exception:
        return 0


def _reference_width(widths: list[int]) -> int:
    """العرض المرجعي المشترك للفصل: أكبر عرض غير شاذ (≤ 1.5× الوسيط)؛ 0 إن لم يُعرف."""
    ws = sorted(w for w in widths if w > 0)
    if not ws:
        return 0
    median = ws[len(ws) // 2]
    normal = [w for w in ws if w <= median * OUTLIER_WIDTH_RATIO]
    return max(normal) if normal else median


def _image_size_only(raw_bytes: bytes) -> tuple[int, int]:
    """(العرض، الطول) من الترويسة فقط؛ (0, 0) عند الفشل."""
    try:
        with Image.open(BytesIO(raw_bytes)) as im:
            return int(im.width), int(im.height)
    except Exception:
        return 0, 0


def _chapter_target_width(sizes: list[tuple[int, int]], max_width: int) -> int:
    """عرض نهائي واحد لكل صفحات الفصل: العرض الأكثر تكرارًا (أو الوسيط عند عدم التكرار)،
    محدودًا بـMAX_WIDTH، ومخفَّضًا فقط بالقدر الذي يُبقي أطول صفحة تحت حد WebP."""
    ws = [w for w, _h in sizes if w > 0]
    if not ws:
        return 0
    (top_w, top_n), = Counter(ws).most_common(1)
    ref = top_w if (top_n > 1 or len(ws) == 1) else sorted(ws)[len(ws) // 2]
    target = min(ref, max_width)
    for w, h in sizes:
        if w > 0 and h * target / w > WEBP_HARD_LIMIT:
            target = max(50, int(WEBP_HARD_LIMIT * w / h))
    return target


def _edge_background_color(img: Image.Image):
    """لون خلفية الصفحة من حوافها (الأكثر تكرارًا بين عينات الحواف) لحشو الهوامش بلون مطابق (أبيض غالبًا)."""
    w, h = img.size
    pts = [(0, 0), (w - 1, 0), (0, h // 2), (w - 1, h // 2), (0, h - 1), (w - 1, h - 1)]
    cols = [img.getpixel(pt) for pt in pts]
    return Counter(cols).most_common(1)[0][0]


def _normalize_to_width(img: Image.Image, ref_w: int) -> Image.Image:
    if ref_w <= 0 or img.width == ref_w:
        return img
    if img.width > ref_w:  # شاذة العرض: تُصغَّر لتطابق العرض المرجعي
        new_h = max(1, round(img.height * ref_w / img.width))
        return img.resize((ref_w, new_h), Image.LANCZOS)
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    canvas = Image.new(img.mode, (ref_w, img.height), _edge_background_color(img))
    canvas.paste(img, ((ref_w - img.width) // 2, 0))  # توسيط كما يعرضها الموقع الأصلي
    return canvas


def _page_profile(img: Image.Image) -> tuple[float, int]:
    """(كثافة الحواف، عدد المستويات الرمادية الشائعة) من نسخة رمادية مصغّرة 256px عرضًا — قياس رخيص (أجزاء من الثانية).
    كثرة المستويات الشائعة مع غياب الحواف = تدرجات لونية ناعمة (خطر banding)، وقلتها = ألوان مسطحة."""
    from PIL import ImageChops
    g = img.convert("L")
    tw = 256
    th = max(2, round(g.height * tw / max(1, g.width)))
    g = g.resize((tw, th), Image.BILINEAR)
    w, h = g.size
    dx = ImageChops.difference(g.crop((0, 0, w - 1, h - 1)), g.crop((1, 0, w, h - 1)))
    dy = ImageChops.difference(g.crop((0, 0, w - 1, h - 1)), g.crop((0, 1, w - 1, h)))
    hist = ImageChops.lighter(dx, dy).histogram()
    total = max(1, sum(hist))
    gh = g.histogram()
    gtotal = max(1, sum(gh))
    levels = sum(1 for c in gh if c >= 0.002 * gtotal)
    return sum(hist[24:]) / total, levels


def _adaptive_quality(img: Image.Image, quality: int) -> int:
    """يخفّض الجودة قليلًا للصفحات المسطحة/شبه الفارغة فقط؛ لا يرفعها لأي صفحة أبدًا (لا زيادة حجم)."""
    if not ADAPTIVE_QUALITY or ADAPTIVE_FLAT_DROP <= 0:
        return quality
    try:
        edge, levels = _page_profile(img)
    except Exception:
        return quality
    if edge < 0.03 and levels <= 14:  # شبه فارغة/مسطحة: لا خطوط كثيفة ولا تدرجات
        return max(10, quality - ADAPTIVE_FLAT_DROP)
    return quality


def compress_image(raw_bytes: bytes, max_width: int, quality: int, img_format: str = "webp",
                   ref_width: int = 0) -> bytes:
    img = Image.open(BytesIO(raw_bytes))

    if img.mode == "P":
        img = img.convert("RGBA") if "transparency" in img.info else img.convert("RGB")
    elif img.mode == "CMYK":
        img = img.convert("RGB")
    elif img.mode == "LA":
        img = img.convert("RGBA")

    if ref_width:
        # عرض موحّد للفصل: كل صفحة تُمدَّد/تُصغَّر لنفس العرض تمامًا (كما يعرضها التطبيق)،
        # بلا حشو ولا سقوف فردية → اتساق المقياس بين الصفحات المتجاورة.
        if img.width != ref_width:
            new_h = max(1, round(img.height * ref_width / img.width))
            img = img.resize((ref_width, new_h), Image.LANCZOS)
    else:
        scale = 1.0
        if img.width > max_width:
            scale = min(scale, max_width / img.width)
        if img.width * scale > WEBP_HARD_LIMIT:
            scale = min(scale, WEBP_HARD_LIMIT / img.width)
        if img.height * scale > WEBP_HARD_LIMIT:
            scale = min(scale, WEBP_HARD_LIMIT / img.height)
        if scale < 1.0:
            img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS)

    quality = _adaptive_quality(img, quality)

    out = BytesIO()
    if img_format == "avif":
        # [تحسين احترافي] AVIF أصغر حجمًا بشكل ملموس من WEBP لصفحات ملونة/
        # متدرجة (الأنسب لغالب صفحات المانهوا) لكن ترميزه أبطأ بعشرات
        # المرات — مقبول هنا لأن الضغط يحدث مرة واحدة عند التشغيل، لا وقت
        # عرض فعلي. img.mode بعد التحويلات أعلاه دومًا RGB/RGBA، متوافق مع
        # مشفّر libavif.
        img.save(out, format="AVIF", quality=quality)
    else:
        img.save(out, format="WEBP", quality=quality, method=WEBP_METHOD)
    return out.getvalue()


def build_run_manifest(results: list) -> dict:
    return merge_manifest_dict({}, results)


# [تصحيح حرج ٣] _run_git الآن لا يرمي استثناءً أبدًا: أي فشل (git غير
# مثبت، مسار غير موجود، صلاحيات...) يُحوَّل لـCompletedProcess وهمي بكود
# رجوع غير صفري ورسالة خطأ واضحة بدل إيقاف السكربت بالكامل.
def _run_git(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True)
    except Exception as e:
        return subprocess.CompletedProcess(
            args=["git"] + args, returncode=1, stdout="", stderr=f"تعذّر تشغيل git: {e}"
        )


# [تصحيح حرج ١] مسار output النسبي داخل مستودع git يجب أن يعكس OUTPUT_DIR
# الفعلي، لا اسمًا ثابتًا. نحسبه مرة واحدة ونتحقق أنه فرع فعلي من
# GIT_COMMIT_DIR، وإلا نُبلِّغ بوضوح بدل فشل صامت لاحقًا.
def _compute_git_relative_output_dir(commit_dir: str) -> str | None:
    try:
        commit_root = Path(commit_dir).resolve()
        output_abs = OUTPUT_DIR.resolve()
        rel = output_abs.relative_to(commit_root)
        return str(rel).replace(os.sep, "/")
    except Exception:
        print(
            f"⚠️ OUTPUT_DIR ({OUTPUT_DIR}) ليس فرعًا من GIT_COMMIT_DIR ({commit_dir}) — "
            "لن تعمل عمليات git (add/read remote manifest) بشكل صحيح على هذا المسار"
        )
        return None


def _read_remote_manifest_sync(commit_dir: str, branch: str) -> dict | None:
    git_rel_output = _compute_git_relative_output_dir(commit_dir)
    if git_rel_output is None:
        return None
    fetch = _run_git(["fetch", "origin", branch], commit_dir)
    if fetch.returncode != 0:
        print(f"  ⚠️ فشل git fetch: {fetch.stderr.strip()[:200]}")
        return None
    show = _run_git(["show", f"origin/{branch}:{git_rel_output}/manifest.json"], commit_dir)
    if show.returncode != 0:
        return None
    try:
        return json.loads(show.stdout)
    except Exception:
        return None


def _page_num_from_path(p: str) -> int:
    """[تصحيح ترتيب] يستخرج رقم الصفحة الحقيقي من اسم الملف (مثل
    ".../020.webp" ← 20) لفرز image_paths به قبل كتابة manifest.json — بلا
    هذا الفرز، أي صورة نجحت بإعادة المحاولة النهائية بـprocess_chapter تبقى
    مُضافة بنهاية القائمة بدل موضعها الصحيح (راجع saved_paths هناك: الحلقة
    الأولى ثم حلقة إعادة المحاولة تُلحِقان بنفس القائمة تتابعيًا، لا حسب i).
    مسارات لا تُطابِق الصيغة (غير متوقَّع) تُدفَع للنهاية بدل رفع استثناء."""
    m = re.search(r"(\d+)\.\w+$", p)
    return int(m.group(1)) if m else 10**9


def merge_manifest_dict(base: dict, results: list) -> dict:
    manifest = {"manga": {k: {**v, "chapters": list(v.get("chapters", []))}
                           for k, v in (base or {}).get("manga", {}).items()}}
    for r in results:
        mid = r["manga_id"]
        entry = manifest["manga"].setdefault(mid, {"name": mid.split("__", 1)[-1].replace("-", " "), "chapters": []})
        chNum = float(r["chapter_num"]) if re.match(r"^\d+(\.\d+)?$", r["chapter_num"]) else 0
        sorted_paths = sorted(r["image_paths"], key=_page_num_from_path)
        images_cdn = [f"{CDN_BASE}/{p}" for p in sorted_paths] if CDN_BASE else sorted_paths
        new_chapter = {
            "label": f"الفصل {r['chapter_num']}", "num": r["chapter_num"], "chNum": chNum,
            "sourceUrl": r["source_url"], "images": images_cdn,
        }
        # حجم الفصل قبل/بعد الضغط (بايت) — يقرؤه تطبيق العرض عند الاستيراد. يُحذف الحقل لو غير معروف
        # (فصل قديم/مسار بلا قياس) فلا تُعرَض أرقام صفرية مضلِّلة.
        if r.get("original_bytes"):
            new_chapter["originalBytes"] = int(r["original_bytes"])
            new_chapter["compressedBytes"] = int(r.get("compressed_bytes") or 0)
        # رابط الترجمة العربية المرافقة للفصل (يقرؤه القارئ عند الاستيراد)
        if r.get("translation_path"):
            tp = r["translation_path"]
            new_chapter["translation"] = f"{CDN_BASE}/{tp}" if CDN_BASE else tp
        else:
            # إعادة ضغط نفس الفصل بلا ترجمة جديدة لا تُسقط رابط ترجمته السابق
            for old in entry["chapters"]:
                same_num = old.get("num") == r["chapter_num"] or (old.get("num") is None and old.get("chNum") == chNum)
                if same_num and old.get("translation") and old.get("sourceUrl") == r["source_url"]:
                    new_chapter["translation"] = old["translation"]
        replaced = False
        for idx, ch in enumerate(entry["chapters"]):
            existing_num = ch.get("num")
            if existing_num is not None:
                if existing_num == r["chapter_num"]:
                    entry["chapters"][idx] = new_chapter
                    replaced = True
                    break
            else:
                if ch.get("chNum") == chNum:
                    entry["chapters"][idx] = new_chapter
                    replaced = True
                    break
        if not replaced:
            entry["chapters"].append(new_chapter)

    for mid in manifest["manga"]:
        manifest["manga"][mid]["chapters"].sort(key=lambda c: (c["chNum"], str(c.get("num", ""))))
    return manifest


# [تسريع تجهيز فرع الإخراج] الـworktree يُجهَّز الآن بـpartial clone + sparse-checkout (راجع خطوة الـworkflow):
# معظم ملفات الفرع غير موجودة على القرص عمدًا (علامة skip-worktree). بدون "--sparse" يرفض git add بصمت
# إضافة أي ملف جديد/معاد كتابته خارج تعريف sparse (فصل جديد لا يُدفَع). العلامة بلا أثر في مستودع عادي.
def _commit_and_push_sync(
    commit_dir: str, branch: str, message: str, allowed_paths: list[str], max_attempts: int = 5
) -> tuple[bool, str]:
    """
    [تصحيح حرج ٥] allowed_paths إلزامية الآن: قائمة مسارات نسبية لـ
    OUTPUT_DIR (مثل "manifest.json"، "runs/run-123.json"،
    "manga-id/ch-5") تحدد صراحةً ما هذه التشغيلة مخوّلة إضافته/دفعه.
    تُستخدم نفس القائمة حرفيًا في كل استدعاء git add بهذه الدالة — أول
    إضافة وأي إضافة لاحقة بعد reset — ولا يوجد أي "git add <مجلد>" شامل
    في أي موضع. هذا يمنع جذريًا حذف ملفات تشغيلات أخرى محتملة الوجود
    بالفهرس بعد reset (راجع تصحيح ٤ و٥ بترويسة الملف لتفاصيل السيناريو).
    """
    # [تصحيح حرج ١] نستخدم مسار OUTPUT_DIR الفعلي المحسوب نسبيًا لمستودع
    # git، بدل الاسم الحرفي الثابت "output" الذي كان يتجاهل تخصيص
    # OUTPUT_DIR بالكامل ويسبب فقدان نتائج صامتًا.
    git_rel_output = _compute_git_relative_output_dir(commit_dir)
    if git_rel_output is None:
        return False, f"OUTPUT_DIR ({OUTPUT_DIR}) ليس داخل GIT_COMMIT_DIR ({commit_dir}) — تعذّر تحديد مسار الدفع"

    if not allowed_paths:
        return True, "لا توجد مسارات مصرّح بها لهذه التشغيلة (لا شيء لإضافته)"

    # إزالة أي تكرار مع الحفاظ على الترتيب — تكرار مسار بنفس git add غير
    # ضار فعليًا، لكن الأنظف تفاديه.
    add_paths = list(dict.fromkeys(f"{git_rel_output}/{p}" for p in allowed_paths))

    add = _run_git(["add", "--sparse", "--"] + add_paths, commit_dir)
    if add.returncode != 0:
        return False, f"git add فشل: {add.stderr.strip()[:200]}"
    diff = _run_git(["diff", "--cached", "--quiet"], commit_dir)
    if diff.returncode == 0:
        return True, "لا تغييرات جديدة (تخطي الدفع)"
    commit = _run_git(["commit", "-m", message], commit_dir)
    if commit.returncode != 0:
        return False, f"git commit فشل: {commit.stderr.strip()[:200]}"

    for attempt in range(1, max_attempts + 1):
        push = _run_git(["push", "origin", f"HEAD:{branch}"], commit_dir)
        if push.returncode == 0:
            return True, "تم الدفع"
        # "git reset origin/<branch>" (مختلط) ينقل الفهرس ليطابق أحدث
        # نسخة بعيدة، بلا لمس قرص هذه التشغيلة إطلاقًا. لو الفهرس الجديد
        # يحوي ملفات تشغيلات أخرى غير موجودة على هذا القرص، فإن تقييد
        # الإضافة على add_paths حصرًا (بدل أي "git add <مجلد>") يضمن عدم
        # اعتبارها "محذوفة" ودفع حذفها بالخطأ.
        _run_git(["fetch", "origin", branch], commit_dir)
        _run_git(["reset", f"origin/{branch}"], commit_dir)
        _run_git(["add", "--sparse", "--"] + add_paths, commit_dir)
        diff2 = _run_git(["diff", "--cached", "--quiet"], commit_dir)
        if diff2.returncode == 0:
            return True, "أصبحت التغييرات مطابقة لأحدث نسخة على البعيد أصلًا"
        _run_git(["commit", "-m", message], commit_dir)
        time.sleep(attempt * 2)
    return False, "فشل الدفع بعد عدة محاولات (سيُعالجه الدفع الاحتياطي النهائي بالـ workflow إن وُجد)"


async def push_now(message: str, allowed_paths: list[str]) -> None:
    if not ENABLE_INCREMENTAL_PUSH or not GIT_COMMIT_DIR:
        return
    ok, msg = await asyncio.to_thread(_commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH, message, allowed_paths)
    print(f"  {'✅' if ok else '⚠️'} دفع: {msg}")
    return ok


def _atomic_write_text(path: Path, text: str) -> None:
    """كتابة ذرّية (ملف مؤقت ثم استبدال): إيقاف التشغيلة في منتصف الكتابة لا يترك JSON مقطوعًا."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _owned_chapter_paths(results: list) -> list[str]:
    """
    [تصحيح حرج ٥] يبني قائمة المسارات (نسبية لـOUTPUT_DIR) التي هذه
    التشغيلة كتبتها فعليًا حتى هذه اللحظة: manifest.json + ملف manifest
    الخاص بهذه التشغيلة + مجلد كل فصل مضغوط ضمن results. يُستخدم كـ
    allowed_paths في كل استدعاء دفع بالمسار العادي (غير التشخيصي)، بدل
    الاعتماد على فحص فرق git التفاعلي بعد كل commit.

    [تصحيح] RUN_MANIFEST_RELPATH يُكتَب فعليًا على القرص فقط داخل
    handle_result عند نجاح فصل واحد على الأقل (results غير فارغة) — راجع
    شرط "if result is None: return" هناك. تضمينه هنا بلا شرط كان يُدرجه
    بـallowed_paths حتى مع results=[] (كل الفصول فشلت)، فـ"git add" على
    مسار لم يُكتَب على القرص ولا موجود بالفهرس أصلًا (لا حذف، بل غياب تام
    من البداية) يفشل بخطأ pathspec — رُصد فعليًا بتشغيلة فشلت 1/1 فصل. لا
    خطر بإضافته فقط لما يوجد فعليًا: manifest.json يُدفَع فقط لو تغيّر أصلًا
    (git يتجاهل مسارًا غير معدَّل بصمت)، فلا حاجة لنفس الشرط عليه.
    """
    paths = ["manifest.json"]
    if results:
        paths.append(RUN_MANIFEST_RELPATH)
    for r in results:
        paths.append(f"{r['manga_id']}/ch-{r['chapter_num']}")
    return list(dict.fromkeys(paths))


async def get_chapter_images(browser, chapter_url: str, profile: dict):
    """يُرجع دومًا 4-tuple: (context, image_urls, fail_reason, title) —
    title تخمين أفضل جهد لاسم المانهوا (قد تكون فارغة)، بمسارَي HTTP
    والمتصفح معًا."""
    fetch_mode = profile.get("fetch_mode", "browser")
    if fetch_mode == "http":
        fail_reason = ""
        for attempt in range(1, RETRY_PER_CHAPTER + 1):
            if attempt > 1:
                delay = 1.5 * attempt
                print(f"  🔁 إعادة محاولة طلب مباشر #{attempt} (بعد {delay:.1f}ث)")
                await asyncio.sleep(delay)
            image_urls, fail_reason, title = await asyncio.to_thread(fetch_via_http_simple_sync, chapter_url, profile)
            if image_urls:
                return None, image_urls, "", title
            if _NO_RETRY_MARK in (fail_reason or ""):
                break   # فشل حتمي (لا حاوية قراءة/تحويل) — إعادة المحاولة تهدر الوقت فقط
        return None, [], fail_reason, ""

    context, image_urls, fail_reason, title = None, [], "", ""
    for attempt in range(1, RETRY_PER_CHAPTER + 1):
        if attempt > 1:
            print(f"  🔁 إعادة محاولة #{attempt}")
        context, image_urls, fail_reason, title = await open_and_collect(browser, chapter_url, attempt, profile)
        if image_urls:
            break
    return context, image_urls, fail_reason, title


async def process_chapter(browser, chapter_url: str, index: int, total: int, profile: dict):
    print(f"[{index}/{total}] فتح: {chapter_url} — بروفايل: {profile['label']}")

    # title (اسم المانهوا المُخمَّن) غير مطلوب بمسار الضغط العادي — يُتجاهل
    # هنا عمدًا (يُستخدَم فقط بتسمية أرشيف zip بوضع تجربة OCR).
    context, image_urls, fail_reason, _title = await get_chapter_images(browser, chapter_url, profile)

    if not image_urls:
        print(f"  ❌ {fail_reason or 'لم يُعثر على صور في هذا الفصل'}")
        return None

    manga_id, chapter_num = manga_slug_from_url(chapter_url)
    # [سلامة الدفع] الكتابة في مجلد مرحلي خارج OUTPUT_DIR (فلا يلتقطه أي git add)، ثم نقل للمجلد
    # النهائي بعد اكتمال كل الصور فقط. أي توقّف/إلغاء منتصف الفصل لا يترك فصلًا ناقصًا يُدفَع.
    final_dir = OUTPUT_DIR / manga_id / f"ch-{chapter_num}"
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    staging_root = Path(tempfile.mkdtemp(prefix=".staging-", dir=str(OUTPUT_DIR.parent)))
    chapter_dir = staging_root / f"ch-{chapter_num}"
    chapter_dir.mkdir(parents=True, exist_ok=True)

    fetch_mode = profile.get("fetch_mode", "browser")

    async def download(img_url: str):
        if fetch_mode == "http":
            return await fetch_image_bytes_http(img_url, chapter_url, bool(profile.get("no_referer")))
        return await fetch_image_bytes(context, img_url, chapter_url)

    saved_paths = []
    failed_indices = []
    size_original: dict[int, int] = {}    # فهرس الصورة -> حجم الأصل بالبايت (قبل الضغط)
    size_compressed: dict[int, int] = {}  # فهرس الصورة -> حجم الناتج بالبايت (بعد الضغط)
    icon_skipped: list[int] = []          # أيقونات/صور صغيرة تُتخطّى (ليست صفحات فصل)
    compress_sem = asyncio.Semaphore(COMPRESS_WORKERS)

    raw_store: dict[int, tuple[Path, str]] = {}  # عند NORMALIZE_WIDTH: تُحفظ الأصول على القرص المرحلي (لا الذاكرة) لحين معرفة عروض كل الفصل
    ref_width_holder = {"w": 0}
    raw_spill_dir = staging_root / "raw"

    def _spill_raw(i: int, raw: bytes, img_url: str) -> None:
        raw_spill_dir.mkdir(parents=True, exist_ok=True)
        pth = raw_spill_dir / f"{i:03d}.bin"
        pth.write_bytes(raw)
        raw_store[i] = (pth, img_url)

    async def _compress_save(i: int, raw: bytes, img_url: str) -> None:
        if NORMALIZE_WIDTH and not ref_width_holder.get("done"):
            _spill_raw(i, raw, img_url)  # يُضغط لاحقًا بعد اكتمال التنزيل وحساب العرض المرجعي
            return
        async with compress_sem:
            try:
                compressed = await asyncio.to_thread(compress_image, raw, MAX_WIDTH, QUALITY, IMG_FORMAT, ref_width_holder["w"])
                filename = f"{i:03d}.{IMG_FORMAT}"
                (chapter_dir / filename).write_bytes(compressed)
                saved_paths.append(f"{manga_id}/ch-{chapter_num}/{filename}")
                size_original[i], size_compressed[i] = len(raw), len(compressed)
                print(f"  ✅ {i}/{len(image_urls)} — {len(raw)//1024}ك.ب ← {len(compressed)//1024}ك.ب")
            except Exception as e:
                print(f"  ⚠️ فشلت صورة {i} أثناء الضغط: {e} — الرابط: {img_url}")

    # [تسريع] تنزيل متوازٍ لمسار HTTP (الصور خارج المتصفح) + ضغط فور وصول كل صورة؛ بقية المسارات تبقى تسلسلية.
    dl_conc = IMG_DL_CONCURRENCY   # كل المسارات (HTTP والمتصفح)؛ =1 للرجوع للتنزيل التسلسلي
    dl_sem = asyncio.Semaphore(dl_conc)

    async def _one(i: int, img_url: str) -> None:
        async with dl_sem:
            raw, reason = await download(img_url)
            if dl_conc == 1 and not profile.get("sb_page_fetch"):
                await asyncio.sleep(IMG_FETCH_DELAY_MS / 1000)
        if not raw and reason and _ICON_MARK in reason:
            icon_skipped.append(i)
            return
        if not raw:
            print(f"  ⚠️ فشلت صورة {i}: {reason} — الرابط: {img_url}")
            failed_indices.append(i)
            return
        await _compress_save(i, raw, img_url)

    await asyncio.gather(*[_one(i, u) for i, u in enumerate(image_urls, start=1)])
    saved_paths.sort()

    if failed_indices:
        print(f"  🔁 إعادة محاولة نهائية لـ {len(failed_indices)} صورة فشلت...")
        still_failed = []
        for i in failed_indices:
            img_url = image_urls[i - 1]
            raw, reason = await download(img_url)
            if raw and NORMALIZE_WIDTH:
                _spill_raw(i, raw, img_url)  # يُضغط لاحقًا ضمن مرحلة التوحيد
                await asyncio.sleep(IMG_FETCH_DELAY_MS / 1000)
                continue
            if raw:
                try:
                    compressed = await asyncio.to_thread(compress_image, raw, MAX_WIDTH, QUALITY, IMG_FORMAT)
                    filename = f"{i:03d}.{IMG_FORMAT}"
                    (chapter_dir / filename).write_bytes(compressed)
                    saved_paths.append(f"{manga_id}/ch-{chapter_num}/{filename}")
                    size_original[i], size_compressed[i] = len(raw), len(compressed)
                    print(f"  ✅ (إعادة محاولة) {i}/{len(image_urls)} — {len(raw)//1024}ك.ب ← {len(compressed)//1024}ك.ب")
                except Exception as e:
                    print(f"  ⚠️ فشلت صورة {i} أثناء الضغط بعد إعادة المحاولة: {e} — الرابط: {img_url}")
                    still_failed.append(i)
            else:
                print(f"  ⚠️ فشلت صورة {i} نهائيًا: {reason} — الرابط: {img_url}")
                still_failed.append(i)
            await asyncio.sleep(IMG_FETCH_DELAY_MS / 1000)
        if still_failed:
            print(f"  ❌ تعذّر تحميل {len(still_failed)} صورة نهائيًا: {still_failed}")

    if NORMALIZE_WIDTH and raw_store:
        sizes = {i: _image_size_only(pth.read_bytes()) for i, (pth, _u) in raw_store.items()}
        ref_w = _chapter_target_width(list(sizes.values()), MAX_WIDTH)
        ref_width_holder["w"] = ref_w
        ref_width_holder["done"] = True
        distinct = sorted(set(w for w, _h in sizes.values() if w > 0))
        if len(distinct) > 1:
            print(f"  📐 عروض أصلية مختلفة {distinct[:8]} — توحيد كل الصفحات على {ref_w}px بإعادة القياس")
            _groups: dict[int, list[int]] = {}
            for _i, (_w, _h) in sorted(sizes.items()):
                _groups.setdefault(_w, []).append(_i)
            for _w, _idx in sorted(_groups.items()):
                print(f"     • عرض {_w}px: {len(_idx)} صفحة — أرقامها: {_idx[:40]}{' …' if len(_idx) > 40 else ''}")
        else:
            print(f"  📐 عروض الصفحات متطابقة — العرض النهائي {ref_w}px")
        pending = dict(raw_store)
        raw_store.clear()
        async def _compress_spilled(i: int, pth: Path, u: str) -> None:
            await _compress_save(i, pth.read_bytes(), u)  # القراءة عند الدور فقط — فلا تُحمَّل كل الأصول معًا
            try:
                pth.unlink()
            except OSError:
                pass
        await asyncio.gather(*[_compress_spilled(i, pth, u) for i, (pth, u) in pending.items()])
        saved_paths.sort()

    if context:
        await context.close()

    if icon_skipped:
        print(f"  🧹 تُخطّيت {len(icon_skipped)} صورة صغيرة (أيقونات/شعارات جانبية، ليست صفحات): {sorted(icon_skipped)}")
    expected_count = len(image_urls) - len(icon_skipped)
    if not saved_paths or (len(saved_paths) != expected_count and not ALLOW_PARTIAL_CHAPTERS):
        shutil.rmtree(staging_root, ignore_errors=True)
        if saved_paths:
            print(f"  🚫 فصل ناقص ({len(saved_paths)}/{expected_count} صورة) — لن يُدفَع ولن يُسجَّل؛ "
                  f"سيُعاد في التشغيلة القادمة (ALLOW_PARTIAL_CHAPTERS=true لقبول الناقص)")
        return None

    try:
        final_dir.parent.mkdir(parents=True, exist_ok=True)
        if final_dir.exists():
            shutil.rmtree(final_dir)
        shutil.move(str(chapter_dir), str(final_dir))
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)

    original_bytes, compressed_bytes = sum(size_original.values()), sum(size_compressed.values())
    if original_bytes:
        saving = 100 * (1 - compressed_bytes / original_bytes)
        print(f"  📦 حجم الفصل: {original_bytes/1048576:.2f}م.ب ← {compressed_bytes/1048576:.2f}م.ب (توفير {saving:.0f}%)")
    return {"manga_id": manga_id, "chapter_num": chapter_num, "source_url": chapter_url, "image_paths": saved_paths,
            "original_bytes": original_bytes, "compressed_bytes": compressed_bytes}


async def main():
    raw_urls = [u for u in re.split(r'[\s,،؛;]+', CHAPTER_URLS_RAW.strip()) if u.startswith('http')]

    seen, chapter_urls, dup_count = set(), [], 0
    for u in raw_urls:
        if u in seen:
            dup_count += 1
            continue
        seen.add(u)
        chapter_urls.append(u)

    print(f"📋 تم استخراج {len(chapter_urls)} رابط صالح من المدخلات" + (f" (استُبعد {dup_count} مكرر)" if dup_count else "") + ":")
    for u in chapter_urls:
        print(f"   - {u}")
    if not chapter_urls:
        # [جديد — إعادة ترجمة فقط] الاستثناء الوحيد: حقل فارغ هنا يعني
        # "اكتشف تلقائيًا من failed_translations.txt"، لا خطأ إدخال —
        # راجع تبرير كامل عند تعريف RETRANSLATE_ONLY_MODE أعلاه.
        if RETRANSLATE_ONLY_MODE:
            print("📋 CHAPTER_URLS فارغة بوضع إعادة الترجمة — سيُكتشَف تلقائيًا من failed_translations.txt")
        else:
            print("لا توجد روابط فصول في المدخلات (CHAPTER_URLS فارغة)")
            sys.exit(1)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    if RETRANSLATE_ONLY_MODE:
        # [استيراد مؤجَّل] نفس سبب DIAGNOSTIC_MODE/OCR_EXPERIMENT_MODE أدناه
        # تمامًا — راجع التعليق هناك.
        from ocr_extraction import run_retranslate_mode
        await run_retranslate_mode(chapter_urls)
        return

    if DIAGNOSTIC_MODE:
        # [استيراد مؤجَّل عمدًا] diagnostics.py يستورد من هذا الملف (compress_
        # chapters) عدة دوال/ثوابت مشتركة عند تحميله — لو كان هذا الاستيراد
        # على مستوى الملف (أعلى compress_chapters.py) لحدث استيراد دائري
        # (كل ملف يحاول تحميل الآخر أثناء تحميله هو). بتأجيله لحظة الاستدعاء
        # الفعلي هنا، تكون وحدة compress_chapters قد اكتملت تهيئتها بالكامل
        # في sys.modules أولًا، فيعمل "from compress_chapters import ..." من
        # داخل diagnostics.py بلا أي مشكلة.
        from diagnostics import run_diagnostic_mode
        await run_diagnostic_mode(chapter_urls)
        return

    if OCR_EXPERIMENT_MODE:
        # [استيراد مؤجَّل] نفس سبب diagnostics أعلاه تمامًا — راجع التعليق هناك.
        from ocr_extraction import run_ocr_experiment_mode
        await run_ocr_experiment_mode(chapter_urls)
        return

    if FULL_PRODUCTION_MODE:
        # [استيراد مؤجَّل] نفس سبب الأوضاع أعلاه تمامًا.
        from ocr_extraction import run_full_production_mode
        await run_full_production_mode(chapter_urls)
        return

    profile = get_profile()
    print(f"⚙️ بروفايل الموقع: {profile['label']} ({SITE_PROFILE})")

    fetch_mode = profile.get("fetch_mode", "browser")

    print(f"⚙️ الدفع التدريجي: {'مفعّل' if ENABLE_INCREMENTAL_PUSH and GIT_COMMIT_DIR else 'مُعطَّل (دفعة واحدة بالنهاية)'}")
    print(f"⚙️ فلترة النطاق الصارمة: {'مفعّلة' if STRICT_DOMAIN_FILTER else 'مُعطَّلة'}")
    if fetch_mode == "http":
        print(f"⚙️ التوازي (HTTP فقط): {HTTP_CONCURRENCY} فصل بالتوازي")

    existing_keys: set[tuple[str, str]] = set()
    if GIT_COMMIT_DIR and SKIP_EXISTING_CHAPTERS:
        remote_manifest = await asyncio.to_thread(_read_remote_manifest_sync, GIT_COMMIT_DIR, GIT_BRANCH)
        if remote_manifest:
            for mid, entry in remote_manifest.get("manga", {}).items():
                for ch in entry.get("chapters", []):
                    num = ch.get("num")
                    if num is not None and ch.get("images"):
                        existing_keys.add((mid, num))
        if existing_keys:
            print(f"⚙️ تخطي الفصول الموجودة مسبقًا: مفعّل ({len(existing_keys)} فصل محفوظ حاليًا على فرع {GIT_BRANCH})")

    to_process: list[tuple[int, str]] = []
    skipped_urls: list[str] = []
    for i, url in enumerate(chapter_urls, start=1):
        if existing_keys:
            mid, cnum = manga_slug_from_url(url)
            if (mid, cnum) in existing_keys:
                skipped_urls.append(url)
                continue
        to_process.append((i, url))

    if skipped_urls:
        print(f"⏭️ تخطي {len(skipped_urls)} فصل موجود مسبقًا:")
        for u in skipped_urls:
            print(f"   - {u}")

    results: list = []
    failed_urls: list[str] = []
    git_lock = asyncio.Lock()

    pushed_upto = 0   # عدد النتائج المشمولة بآخر دفع ناجح (الدفعة الواحدة تغطي كل ما اكتمل قبلها)

    async def handle_result(url, result):
        try:
            await _handle_result_inner(url, result)
        except Exception as e:
            # خطأ كتابة/دفع لا يجوز أن يُسقط بقية الفصول؛ الفصل يبقى في results ويلتقطه الدفع النهائي
            print(f"  ⚠️ خطأ أثناء تسجيل/دفع نتيجة الفصل (يُتابَع، والدفع النهائي سيعيد المحاولة): {type(e).__name__}: {e}")

    async def _handle_result_inner(url, result):
        nonlocal pushed_upto
        if result is None:
            failed_urls.append(url)
            return
        results.append(result)
        _atomic_write_text(OUTPUT_DIR / RUN_MANIFEST_RELPATH,
                           json.dumps(build_run_manifest(results), ensure_ascii=False, indent=2))
        # [حماية عند الإيقاف] الفصل المكتمل يُسجَّل فورًا بـmanifest.json المحلي (دمج فوق ما على القرص)
        # قبل انتظار قفل git — فلو أُوقفت التشغيلة/أُلغيت قبل دوره بالدفع، يلتقطه "الدفع الاحتياطي
        # النهائي" بالـworkflow كاملًا (صور + فهرس) بدل صور يتيمة بلا إدراج بالفهرس.
        local_manifest = OUTPUT_DIR / "manifest.json"
        try:
            base = json.loads(local_manifest.read_text(encoding="utf-8")) if local_manifest.exists() else {}
        except Exception:
            base = {}
        _atomic_write_text(local_manifest,
                           json.dumps(merge_manifest_dict(base, [result]), ensure_ascii=False, indent=2))
        if ENABLE_INCREMENTAL_PUSH and GIT_COMMIT_DIR:
            async with git_lock:
                if len(results) <= pushed_upto:
                    return   # دفعة سابقة غطّت هذا الفصل أصلًا — لا جلب/دفع مكرر
                snap = list(results)
                remote = await asyncio.to_thread(_read_remote_manifest_sync, GIT_COMMIT_DIR, GIT_BRANCH)
                merged = merge_manifest_dict(remote or {}, snap)
                _atomic_write_text(OUTPUT_DIR / "manifest.json",
                                   json.dumps(merged, ensure_ascii=False, indent=2))
                ok = await push_now(
                    f"إضافة {result['manga_id']} - الفصل {result['chapter_num']}"
                    + (f" (+{len(snap) - pushed_upto - 1} فصل)" if len(snap) - pushed_upto > 1 else ""),
                    _owned_chapter_paths(snap),
                )
                if ok:
                    pushed_upto = len(snap)
                if len(results) > len(snap):
                    # فصول اكتملت أثناء هذا الدفع: تُعاد إلى manifest المحلي (لم تُدفَع بعد) كي لا تضيع إن أُوقفت التشغيلة
                    _atomic_write_text(OUTPUT_DIR / "manifest.json", json.dumps(
                        merge_manifest_dict(merged, results[len(snap):]), ensure_ascii=False, indent=2))

    async def run_chapter_safe(browser, url, index, total, profile):
        try:
            return await process_chapter(browser, url, index, total, profile)
        except Exception as e:
            print(f"[{index}/{total}] ❌ خطأ غير متوقع أثناء معالجة الفصل: {e}")
            return None

    total = len(chapter_urls)
    if fetch_mode == "http":
        print("🚀 بروفايل HTTP مباشر — لن يُطلَق متصفح Chromium لهذه التشغيلة")
        sem = asyncio.Semaphore(HTTP_CONCURRENCY)

        async def bounded(index, url):
            async with sem:
                r = await run_chapter_safe(None, url, index, total, profile)
                await handle_result(url, r)

        await asyncio.gather(*[bounded(i, url) for i, url in to_process])
    else:
        async with async_playwright() as p:
            browser = await p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
            # [تسريع] فصلان معًا افتراضيًا (سياقان مستقلان): يُفتح الفصل التالي بينما يُنزَّل/يُضغط السابق.
            bsem = asyncio.Semaphore(BROWSER_CHAPTER_CONCURRENCY)

            async def bounded_browser(i, url):
                async with bsem:
                    r = await run_chapter_safe(browser, url, i, total, profile)
                    await handle_result(url, r)

            await asyncio.gather(*[bounded_browser(i, url) for i, url in to_process])
            await browser.close()

    await asyncio.to_thread(_close_sb_session)

    # [إصلاح — استعادة كتلة مفقودة] هذا الدفع النهائي شبكة أمان: يغطي حالة
    # تعطيل الدفع التدريجي (دفعة واحدة بالنهاية) أو أي فصل لم يُدفَع لسبب
    # ما أثناء المعالجة. نفس allowed_paths المبني من results (لا "git add
    # <مجلد>" شامل إطلاقًا) — راجع _owned_chapter_paths وتصحيح ٥ بترويسة
    # الملف لسبب هذا التقييد تحديدًا.
    if GIT_COMMIT_DIR:
        try:
            ok, msg = await asyncio.to_thread(
                _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
                f"دفع نهائي - {len(results)} فصل", _owned_chapter_paths(results),
            )
            print(f"{'✅' if ok else '⚠️'} الدفع النهائي: {msg}")
        except Exception as e:
            print(f"⚠️ الدفع النهائي: استثناء {type(e).__name__}: {e} — سيتولاه الدفع الاحتياطي بالـworkflow")

    print("\n" + "=" * 50)
    print("📊 ملخص التشغيلة")
    print(f"  ✅ نجح: {len(results)} فصل")
    if skipped_urls:
        print(f"  ⏭️ تم تخطيه (موجود مسبقًا): {len(skipped_urls)} فصل")
    if failed_urls:
        print(f"  ❌ فشل: {len(failed_urls)} فصل")
        for u in failed_urls:
            print(f"     - {u}")
    print(f"manifest.json جاهز في {OUTPUT_DIR}/manifest.json")
    print(f"🔗 manifest خاص بهذه التشغيلة فقط: {OUTPUT_DIR}/{RUN_MANIFEST_RELPATH}")
    print("=" * 50)

    if failed_urls and len(results) == 0 and len(skipped_urls) == 0:
        print("🚫 فشلت كل الفصول — التحقق من صحة الروابط/البروفايل المختار مطلوب")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
