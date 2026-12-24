#!/usr/bin/env python3
"""
قسم استخراج النص الإنجليزي (OCR) — فُصل من compress_chapters.py الأساسي
(كان سابقًا "المرحلة ١: تجربة OCR الإنجليزي"، الأسطر ~1755-2262 من النسخة
الأحادية v19) إلى ملف مستقل بطلب صريح لتنظيم الكود.

هذا الملف يُستورَد فقط من compress_chapters.py (استيراد مؤجَّل داخل main()
تحديدًا، لا على مستوى الملف — لتفادي استيراد دائري لأن هذا الملف نفسه
يستورد من compress_chapters عدة دوال/ثوابت مشتركة أدناه). لا يُشغَّل هذا
الملف مباشرةً بأي سيناريو إنتاجي.

الاعتماديات على compress_chapters.py (النواة المشتركة):
- get_profile, get_chapter_images, manga_slug_from_url — جلب الفصل بنفس
  منطق الإنتاج الفعلي (بروفايل الموقع كاملًا)، لا إعادة تنفيذ.
- fetch_image_bytes_http, fetch_image_bytes — تحميل بايتات الصورة الخام
  (HTTP مباشر / متصفح، حسب fetch_mode البروفايل).
- _commit_and_push_sync — دفع نتائج تجربة OCR لفرع الإخراج.
- OUTPUT_DIR, RUN_ID, GIT_COMMIT_DIR, GIT_BRANCH, IMG_FETCH_DELAY_MS,
  SITE_PROFILE — ثوابت بيئة/تشغيلة مشتركة.
- HTTP_CONCURRENCY — [جديد] نفس ثابت التوازي المستخدَم فعليًا بمسار
  الإنتاج الرئيسي (process_chapter بمسار HTTP)، يُعاد استخدامه هنا حرفيًا
  لتقييد عدد الفصول التي تُنزَّل صورها بالتوازي — راجع بند (1) أدناه.

[جديد — بند (1) من تحليل التسريع الفعلي] هذا الملف كان تسلسليًا بالكامل
سابقًا (فصل، ثم صفحاته، كلٌّ بانتظار الآخر). الآن: مسار HTTP يُشغِّل عدة
منتِجين (فصول، مقيَّدون بـHTTP_CONCURRENCY تمامًا كمسار الإنتاج) يُنزِّلون
الصور بالتوازي على حلقة asyncio، بينما مستهلك OCR واحد مشترك (يبقى على
خيط PaddleOCR المخصَّص الوحيد — لا تغيير على إصلاح أمان الخيوط) يسحب أي
صفحة جاهزة فور توفرها من أي فصل عبر asyncio.Queue. الفائدة: زمن الشبكة
لكل الفصول يتداخل مع زمن OCR (CPU) بدل أن يُضاف إليه تسلسليًا. مسار
المتصفح (غير HTTP) يبقى تسلسليًا بين الفصول (يطابق قيد مسار الإنتاج نفسه
بمعالجة الفصول بالمتصفح)، لكن يستخدم نفس تقنية منتِج/مستهلِك على مستوى
صفحات الفصل الواحد (تحميل الصفحة التالية يتداخل مع OCR الصفحة الحالية).
"""
import asyncio
import gc
import json
import os
import re
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.async_api import async_playwright

from compress_chapters import (
    CDN_BASE,
    GIT_BRANCH,
    GIT_COMMIT_DIR,
    HTTP_CONCURRENCY,
    IMG_FETCH_DELAY_MS,
    IMG_FORMAT,
    MAX_WIDTH,
    NORMALIZE_WIDTH,
    OUTPUT_DIR,
    QUALITY,
    RUN_ID,
    SITE_PROFILE,
    _commit_and_push_sync,
    _read_remote_manifest_sync,
    compress_image,
    _image_width_only,
    _reference_width,
    fetch_image_bytes,
    fetch_image_bytes_http,
    _ICON_MARK,
    get_chapter_images,
    get_profile,
    manga_slug_from_url,
    merge_manifest_dict,
)

# [إضافة] تجاوز يدوي اختياري لاسم المانهوا بتسمية أرشيف/أرتيفاكت هذه
# التشغيلة — يتفوّق دومًا على أي عنوان مُخمَّن تلقائيًا من HTML الصفحة.
MANGA_TITLE_OVERRIDE = os.environ.get("MANGA_TITLE_OVERRIDE", "").strip()

_FILENAME_FORBIDDEN_CHARS_RE = re.compile(r'[\\/:*?"<>|]')
_FILENAME_MAX_LEN = 120


async def _translate_chapter_if_enabled(
    chapter_result: dict, out_dir: Path, failed_translations: list[dict] | None = None
) -> list[Path]:
    """[جديد — ترجمة سياقية EN→AR] يستدعي وحدة translate_to_arabic.py
    (استيراد مؤجَّل lazy — بنفس نمط استيراد paddleocr هنا، كي لا تُثقل أي
    تشغيلة لا تفعّل الترجمة بزمن استيراد/فشل استيراد غير ضروري لو الحزمة
    google-genai غير مثبَّتة لسببٍ ما). فشل الاستيراد نفسه أو أي خطأ غير
    متوقَّع بالترجمة يُعامَل بنفس فلسفة عزل الأخطاء المتّبعة بباقي هذا الملف:
    تحذير واحد يُطبَع، الفصل يبقى ناجحًا بنصه الإنجليزي فقط، لا استثناء يصعد
    للمستدعي (فشل الترجمة لا يُسقط الفصل ولا التشغيلة كاملة أبدًا).

    [جديد — بعد بحث فعلي بخطأ 503 "high demand"، راجع تبريره الكامل
    بـtranslate_to_arabic.py] لو failed_translations مُمرَّرة (غير None) وفشلت
    الترجمة فعليًا (لا "معطّلة أصلًا") مع وجود جمل فعلية بالفصل، يُضاف الفصل
    لطابور إعادة المحاولة النهائي بنهاية كامل التشغيلة — عندها يكون قد مرّ
    عادةً دقائق فعلية (زمن معالجة بقية الفصول)، وهو بالضبط ما تحتاجه ذروة
    ازدحام مؤقَّتة موثَّقة رسميًا لتنقضي. الاستدعاء الثاني (بالطابور النهائي
    نفسه) يمرّر None كي لا يُعاد فصل فشل بعد إعادة المحاولة النهائية لطابور
    لا وجود له أصلًا حينها."""
    try:
        from translate_to_arabic import translate_chapter_to_arabic, translation_active
        # حقول التوثيق (page_layout/order_method) خاصة بملفات الإنجليزية فقط — تُحجَب عن وحدة الترجمة كي لا
        # يتغير شكل text_ar.json/text_ar.txt أبدًا (عارض المانهوا يعتمد على بنيتهما الحالية).
        _cr = {k: v for k, v in chapter_result.items() if k != "page_layout"}
        _cr["pages"] = [{k: v for k, v in pg.items() if k != "order_method"}
                        for pg in (chapter_result.get("pages") or [])]
        files = await translate_chapter_to_arabic(_cr, OUTPUT_DIR, out_dir)
        if not files and failed_translations is not None and translation_active():
            pages = chapter_result.get("pages") or []
            if any(p.get("sentences") for p in pages):
                failed_translations.append({"chapter_result": chapter_result, "out_dir": out_dir})
        return files
    except Exception as e:
        print(f"  ⚠️ [ترجمة] تعذّر تشغيل وحدة الترجمة لهذا الفصل: {e}")
        return []


def _sanitize_filename(name: str) -> str:
    """ينظّف سلسلة نصية لاستخدامها كاسم ملف/مسار آمن عبر أنظمة تشغيل
    مختلفة (Windows/macOS/Linux معًا — الأرشيف قد يُفتَح على أي منها):
    يستبدل \\ / : * ? " < > | بشرطة سفلية، يطوي المسافات المتكررة، ويحدّ
    الطول الكلي (~120 حرفًا) لتفادي مشاكل مسارات طويلة جدًا. يُرجع سلسلة
    فارغة فقط لو كانت المدخلة نفسها فارغة/كلها محارف محظورة — يُعالَج ذلك
    بـfallback عند نقطة الاستدعاء، لا هنا."""
    if not name:
        return ""
    cleaned = _FILENAME_FORBIDDEN_CHARS_RE.sub("_", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    if len(cleaned) > _FILENAME_MAX_LEN:
        cleaned = cleaned[:_FILENAME_MAX_LEN].strip(" ._")
    return cleaned


# ============================== المرحلة ١: تجربة OCR الإنجليزي ==============================
# [تجريبي — لا يزال يحتاج ضبط عتباته على فصل حقيقي] يعيد استخدام get_chapter_images
# (نفس منطق الجلب المستخدم بالإنتاج فعليًا، بروفايل الموقع كاملًا) بدل إعادة
# تنفيذه، ويعمل حصرًا على raw bytes الخام قبل أي ضغط. محرك OCR: PaddleOCR
# (lang="en") — اختير بعد بحث فعلي 2026 بديل EasyOCR/Tesseract: استهلاك
# ذاكرة أقل واستيقاظ بارد أسرع على CPU (مهم لأن كل تشغيلة Actions تبدأ من
# صفر)، وكاشف نص أعمّ (DBNet) أنسب لنص متفرق على صورة طويلة من كاشف
# Tesseract المصمَّم لمستند منتظم. الاستيراد داخل الدالة (lazy) كي لا تفشل
# التشغيلات العادية (ضغط/تشخيص) لو لم تُثبَّت المكتبة أصلًا.

_PADDLEOCR_ENGINE = None  # يُهيَّأ مرة واحدة فقط — تحميل النماذج ثقيل نسبيًا
_PADDLEOCR_MKLDNN_FALLBACK_DONE = False  # يمنع تكرار إعادة التهيئة أكثر من مرة

# [جديد — إصلاح جذري لعطل OCR المتناوب فصلًا-كاملًا، مؤكَّد ببحث خارجي فعلي:
# GitHub PaddlePaddle/PaddleOCR issue #16238 (يطابق حرفيًا "RuntimeError:
# std::exception" المرصود بلوجات هذا المشروع فعليًا) وتقارير مشابهة
# (#16362 / #16950 / #16196) ومناقشة #14567 (segfault فعلي مع
# ThreadPoolExecutor بأكثر من عامل خيط)] محرك الاستدلال الأصلي لـPaddle
# (predictor.run() بلغة C++) غير آمن عبر الخيوط: أول استدعاء predict() من
# خيط OS يبني/يهيّئ حالة داخلية مرتبطة بذلك الخيط تحديدًا، وأي استدعاء لاحق
# من خيط مختلف يفشل بـstd::exception. asyncio.to_thread (المستخدَم سابقًا
# بهذا الملف) يستخدم مجمَّع الخيوط الافتراضي لبايثون (عدة عمّال محتملين، لا
# ضمان أي خيط يُستخدَم لكل نداء) — وهذا يفسّر فعليًا التناوب "فصل ينجح
# بالكامل ثم الفصل التالي يفشل بالكامل من صفحته الأولى" المرصود بتشغيلة
# pickmeupgacha.com (79 فصل): لحظة وقوع أول predict() على خيط مختلف عن خيط
# التهيئة الأول، يفشل كل predict() لاحق يقع على ذلك الخيط بلا استثناء.
# الحل الموثَّق مجتمعيًا (مشروع rust-paddle-ocr المتخصص بأمان الخيوط لمحرك
# Paddle نفسه): تخصيص خيط واحد فقط يملك المحرك حصريًا طوال عمر البرنامج،
# وكل الطلبات تمر له عبر طابور/منفِّذ واحد — لا مجمَّع متعدد العمّال أبدًا.
# max_workers=1 هنا يضمن حرفيًا أن كل استدعاء OCR طوال التشغيلة الكاملة (كل
# الـ79 فصل) يقع فعليًا على نفس خيط OS الذي بُني عليه _PADDLEOCR_ENGINE أول
# مرة، بصرف النظر عن نشاط حلقة asyncio الأخرى (تحميل صور HTTP، النوم بين
# الصفحات...). يُبنى مرة واحدة على مستوى الوحدة (module-level) لا لكل فصل،
# كي يبقى نفس الخيط طوال التشغيلة كاملة، ويُغلَق صراحة بنهاية
# run_ocr_experiment_mode عبر _shutdown_ocr_thread().
_OCR_THREAD_EXECUTOR = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="paddleocr-single-thread"
)


async def _run_on_ocr_thread(func, *args):
    """يُشغِّل func (مزامَنة/blocking) حصرًا على خيط OCR المخصَّص الوحيد أعلاه،
    بدل asyncio.to_thread (مجمَّع افتراضي متعدد العمّال). يُستخدَم لكل نداء
    له علاقة بمحرك PaddleOCR (predict مباشرة أو إعادة بنائه) — أبدًا
    asyncio.to_thread مباشرة لأي من هذه العمليات، حفاظًا على ثبات الخيط."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_OCR_THREAD_EXECUTOR, func, *args)


def _shutdown_ocr_thread() -> None:
    """يُغلق منفِّذ خيط OCR المخصَّص بلطف بنهاية التشغيلة (تحرير الخيط ومحرك
    Paddle المحمَّل بذاكرته). لا يُستدعى بين الفصول — الاستمرارية على نفس
    الخيط طوال التشغيلة هي بيت القصيد من هذا الإصلاح."""
    _OCR_THREAD_EXECUTOR.shutdown(wait=True, cancel_futures=False)

# [تصحيح — PIR/oneDNN] النص الحرفي الذي يظهر في NotImplementedError عند خلل
# ConvertPirAttribute2RuntimeAttribute (issue #77340 على مستودع Paddle
# الرسمي). يُستخدَم كفحص نصي دقيق لا except عام، حتى لا نُخفي أخطاء أخرى
# فعلية تحت غطاء "fallback".
_PIR_ONEDNN_ERROR_MARKER = "ConvertPirAttribute2RuntimeAttribute"

# [جديد — طبقة أمان ثانية، تكمِّل الإصلاح الجذري بخيط OCR المخصَّص أعلاه
# (_OCR_THREAD_EXECUTOR)، لا تُغني عنه] رسائل تعطّل أصلي (native crash)
# معروفة موثَّقة فعليًا بمستودع PaddlePaddle/PaddleOCR الرسمي (issues
# #16238 / #16362 / #16950 / #16196) لأعطال متعددة الأسباب المحتملة داخل
# محرك C++ (تزامن خيطي، تراكم ذاكرة oneDNN...) — رسالتها **غير فارغة**
# خلافًا لاستثناء C++ الفارغ المُعالَج سابقًا، لذا لم تكن تُلتقَط إطلاقًا
# بالشرط القديم (`if str(e).strip(): raise`). يُطابَق هنا نص الرسالة حصرًا
# (لا Exception عام كامل) كي لا نُخفي أخطاء منطقية حقيقية أخرى (رابط صورة
# تالف، صيغة PNG غير صالحة...) تحت غطاء "fallback".
# [جديد — رُفِع من محاولة واحدة فقط بعد رصد فعلي بتشغيلة حقيقية: صفحتان
# متتاليتان (11 و12 من فصل 12 صفحة) فشلتا رغم إعادة البناء+محاولة واحدة،
# ما يعني أن محاولة واحدة لا تكفي دومًا (سواء لأن إعادة بناء المحرك
# يحتاج أكثر من مرة أحيانًا، أو لأن سببًا آخر غير عابر يتكرر). قابل
# للتعديل عبر متغير بيئة بنفس نمط بقية ثوابت الملف.
OCR_ENGINE_CRASH_MAX_RETRIES = int(os.environ.get("OCR_ENGINE_CRASH_MAX_RETRIES", "3"))
_NATIVE_ENGINE_CRASH_MARKERS = ("std::exception", "Unknown exception", "static Infer fail")

# [جديد — تحديد صريح لسعة كاش oneDNN] الافتراضي الداخلي لمحرك Paddle هو 10
# نواة (kernel) مخزَّنة بالذاكرة الأصلية (native memory، خارج نطاق GC
# بايثون). صفحات ويبتون هنا بارتفاع مختلف كليًا كل صفحة تقريبًا (شريط طويل
# متغيّر)، فكل شكل (shape) جديد يُجبر oneDNN على بناء/تخزين نواة إضافية —
# تتراكم عبر الفصل الواحد بلا سقف، وهو ما يفسّر تسريب ذاكرة موثَّق بمحرك
# Paddle عبر إصدارات متعددة (PaddlePaddle issues #7823 / #11639 / #25506)
# مستقلًا عن استهلاك الذاكرة الطبيعي للنموذج نفسه. قيمة صغيرة هنا تمنع
# التراكم غير المحدود مقابل كلفة زمنية بسيطة (إعادة بناء نواة أحيانًا)، بلا
# أي فقد بالدقة. قابلة للتجربة عبر متغير بيئة بنفس نمط بقية ثوابت OCR هنا.
OCR_MKLDNN_CACHE_CAPACITY = int(os.environ.get("OCR_MKLDNN_CACHE_CAPACITY", "2"))

# [جديد — بند (3) من خطة الإصلاح: إعادة بناء دورية للمحرك] حتى مع سعة كاش
# oneDNN محدودة (أعلاه) وتطبيع شكل الصورة (أدناه)، لا ضمان مطلق أن كل
# تراكم ذاكرة أصلية (native memory) داخل محرك Paddle قد رُصِد ومُعولِج —
# هذا وقائي دوري لا يعتمد على حدوث خطأ فعلي أولًا (بعكس احتياطيات PIR/
# std::exception أدناه، وهي رد فعل بعد وقوع الخلل). كل N صفحة ضمن الفصل
# الواحد يُعاد بناء المحرك من الصفر فيتحرر أي تراكم متبقٍ، بكلفة زمنية
# صغيرة (إعادة تحميل نموذج مرة كل N صفحة، لا كل صفحة).
# [تسريع] كل إعادة بناء تكلّف ثوانٍ؛ سجلّ فصل 148 صفحة أظهر RSS ثابتًا ~1.4-1.5GB (الحد 4000) فرُفعت من 15 إلى 40.
OCR_ENGINE_REBUILD_EVERY_N_PAGES = int(os.environ.get("OCR_ENGINE_REBUILD_EVERY_N_PAGES", "40"))

# [جديد — بند (3) من خطة إصلاح تناقض PIR/OOM: حد RSS أقصى صريح] لا اعتماد
# بعد الآن على "إعادة البناء الدورية" (أعلاه) كحل تراكم ذاكرة أصلية —
# ذاكرة RSS للعملية ذاتها لا تتراجع أبدًا مهما أُعيد بناء المحرك (نظام
# التشغيل وحده يستعيدها بإنهاء العملية فعليًا). يُفحَص بعد اكتمال كل فصل
# (نجاحًا أو فشلًا — راجع _ocr_http_consumer/run_ocr_experiment_mode)، لا
# بين الصفحات، لتفادي قطع فصل بمنتصفه. القيمة الافتراضية 4000MB مبنية على:
# رانر GitHub Actions القياسي يوفر 7GB إجمالاً؛ هامش الأمان (~3GB) يستوعب
# نمو RSS المتبقي داخل الفصل الجاري وقت الفحص (الفحص بعد اكتمال الفصل لا
# أثناءه) بالإضافة لطابور تنزيل الصور المتزامن (عدة منتِجين حتى
# HTTP_CONCURRENCY) وعمليات git الفرعية — هامش أضيق (مثلاً 6000) يخاطر بأن
# يسبق تجاوز الذاكرة الفعلي نقطة الفحص نفسها (OOM kill من نظام التشغيل بلا
# فرصة حفظ، وهو بالضبط ما يحاول هذا الحد تفاديه). عند التجاوز: العملية
# الحالية تتوقف عن قبول فصول جديدة، تُنهي ما تبقى بالطابور بأمان، تحفظ/تدفع
# كل شيء، ثم تخرج بكود 75 (راجع sys.exit بنهاية run_ocr_experiment_mode)
# ليعيد الـworkflow تشغيل عملية Python جديدة بالكامل لبقية الفصول عبر
# remaining_urls.txt — لا سقف صريح لعدد إعادات التشغيل هذه، فقط مهلة
# الـ240 دقيقة الكلية للتشغيلة (قرار صريح، راجع ملف الـworkflow).
OCR_MAX_RSS_MB = int(os.environ.get("OCR_MAX_RSS_MB", "4000"))

# [جديد — بند (2) من خطة الإصلاح: تطبيع شكل الصورة قبل predict()] صفحات
# ويبتون هنا بارتفاع مختلف كليًا كل صفحة تقريبًا (شريط طويل متغيّر من
# ~12700 إلى ~13500px بالعينة الفعلية المفحوصة) — حتى مع سعة كاش صغيرة
# (OCR_MKLDNN_CACHE_CAPACITY)، كل شكل جديد لا يزال يُجبر oneDNN على بناء
# نواة إضافية قبل أن يُطرَد شيء من الكاش أصلًا. الحل الجذري لا الجانبي:
# تقسيم أي صورة أطول من OCR_TILE_HEIGHT إلى بلاطات ثابتة الارتفاع تمامًا
# (حشو أبيض للبلاطة الأخيرة الأقصر فقط، لا تصغير/تكبير فعلي يفقد دقة
# النص)، وحشو العرض إلى OCR_TILE_WIDTH الثابت كذلك. الناتج: نفس الشكل
# تقريبًا (OCR_TILE_HEIGHT × OCR_TILE_WIDTH) لكل استدعاء predict() بصرف
# النظر عن أبعاد الصفحة الأصلية، فيقل تجدد نوى oneDNN جذريًا بدل الاعتماد
# فقط على سقف الكاش. تراكب رأسي صغير (OCR_TILE_OVERLAP) بين البلاطات
# المتتالية يمنع قص سطر نص تمامًا عند حد البلاطة، مع إزالة الصناديق شبه
# المكررة الناتجة عن هذا التراكب بعد الدمج (_dedupe_overlap_boxes أدناه).
# [ملاحظة معايرة] لم يُختبَر بعد على تشغيلة حقيقية داخل بيئة GitHub Actions
# الفعلية (لا شبكة/GPU متاحة هنا لتشغيل PaddleOCR فعليًا) — القيم
# الافتراضية معقولة هندسيًا لكن ينبغي تأكيدها على فصل حقيقي طويل قبل
# الاعتماد الكامل، تمامًا كتحذير jsquash السابق بمشروع منظّم النصوص.
OCR_TILE_HEIGHT = int(os.environ.get("OCR_TILE_HEIGHT", "3000"))
OCR_TILE_OVERLAP = int(os.environ.get("OCR_TILE_OVERLAP", "80"))
OCR_TILE_WIDTH = int(os.environ.get("OCR_TILE_WIDTH", "800"))
_OCR_WIDTH_WARNED = False  # يمنع تكرار تحذير العرض الأوسع من المتوقَّع لكل صفحة

# [جديد — بند (1)] الحد الأقصى لعدد الصفحات "الجاهزة لكن لم تُستهلَك بعد"
# المسموح تراكمها بطابور التحميل/OCR المشترك، لكل مسار (HTTP متعدد الفصول
# أو المتصفح أحادي الفصل). صفحات ويبتون خام قد تكون عدة ميغابايت لكل
# صفحة — بلا سقف، لو تجاوزت سرعة التنزيل سرعة OCR (متوقَّع، لأن OCR على
# خيط واحد فقط) قد تتراكم عشرات الصفحات بالذاكرة بلا داعٍ. القيمة
# الافتراضية مرتبطة بـHTTP_CONCURRENCY (ضعف عدد الفصول المتوازية تقريبًا،
# كهامش تخزين مؤقت معقول) بدل رقم ثابت اعتباطي.
OCR_DOWNLOAD_QUEUE_SIZE = int(
    os.environ.get("OCR_DOWNLOAD_QUEUE_SIZE", str(max(2, HTTP_CONCURRENCY * 2)))
)

# [جديد — بحث فعلي بتوثيق PaddleOCR الرسمي] عدد خيوط حساب CPU للمحرك
# (config.set_cpu_math_library_num_threads داخليًا) — كان غير مضبوط صراحةً
# سابقًا (يعتمد على افتراضي المكتبة الداخلي غير الموثَّق هنا رسميًا، بعض
# المصادر المجتمعية تذكر 10). قائمة تحسين CPU الرسمية بتوثيق PaddleOCR
# تنصّ صراحةً: "Set optimal threads: Match physical core count". يُطبَّق
# فقط لأن محرك الاستدلال الافتراضي هنا هو paddle_static (لم نحدد engine=
# صراحة) — التوثيق الرسمي يذكر أن cpu_threads لا يُطبَّق مع محركات بديلة
# (onnxruntime/transformers)، غير مستخدَمة هنا أصلًا.
# [مُصحَّح] القيمة الافتراضية كانت 2 بافتراض "مستودع خاص = نواتان" — افتراض
# غير صحيح لهذا المشروع تحديدًا: مستودع topcinema عام (public) فعليًا
# (مؤكَّد من المستخدم مباشرة)، وتوثيق GitHub الحالي (2026) ينص صراحةً أن
# المستودعات العامة تحصل على رانر Linux قياسي بـ4 أنوية (vCPU)، لا نواتين
# (النواتان محصورتان بالمستودعات الخاصة فقط). القيمة الافتراضية صارت 4
# لمطابقة العتاد الفعلي المتاح فعليًا لهذه التشغيلة، بلا أي تغيير بمنطق
# الاستدلال نفسه — قابلة للتراجع لـ2 عبر متغير البيئة نفسه لو أصبح
# المستودع خاصًا مستقبلًا.
OCR_CPU_THREADS = int(os.environ.get("OCR_CPU_THREADS", "4"))


# [جديد — مدخل ocr_detection_model بملف الـworkflow] اختيار نموذج الكشف
# (detection) بين server (افتراضي — يطابق السلوك السابق قبل هذه الميزة
# حرفيًا، بلا أي تغيير ضمني على تشغيلات لم تُعدَّل مدخلاتها صراحةً) وmobile
# (الأسرع على CPU حسب التقرير الفني الرسمي لـPaddleOCR 3.0: نسخة server
# مُحسَّنة لعتاد التسريع كـGPU، ونسخة mobile مُصمَّمة خصيصًا لبيئات CPU
# فقط — وهذا بالضبط رانر GitHub Actions هنا، لا GPU إطلاقًا). يُقرَأ مرة
# واحدة فقط عند استيراد الوحدة (ثابت طوال التشغيلة كاملة، تمامًا كثبات
# اختيار الموقع/الوضع لكل تشغيلة لا لكل فصل) — القيمة تصل عبر متغير بيئة
# OCR_DETECTION_MODEL الذي يضبطه ملف الـworkflow من مدخل القائمة المنسدلة
# نفسه، لا حاجة لتمريره عبر compress_chapters.py (نفس نمط قراءة
# OCR_CPU_THREADS مباشرة من os.environ أعلاه).
OCR_DETECTION_MODEL_NAME = (
    "PP-OCRv5_mobile_det"
    if os.environ.get("OCR_DETECTION_MODEL", "server") == "mobile"
    else "PP-OCRv5_server_det"
)


# [جديد — خيار «المصدر كوري» بوضع الإنتاج_الكامل، افتراضيًا معطَّل] يضبطه ملف
# الـworkflow (SOURCE_LANG=ko) فقط حين يُفعَّل المدخل source_korean مع mode=إنتاج_كامل؛
# أي قيمة أخرى = السلوك الإنجليزي السابق حرفيًا بلا أي فرق. عند "ko":
#  - محرك التعرّف: korean_PP-OCRv5_mobile_rec (موثَّق رسميًا: يدعم الكورية والإنجليزية والأرقام،
#    مُضاف بـPaddleOCR 3.1.0 فهو متاح بالإصدار المثبَّت 3.2.0 دون أي رفع إصدار). يُمرَّر صراحةً
#    بالاسم بدل lang="korean" لتفادي أي التباس باختيار نموذج الكشف (يبقى المختار بـocr_detection_model).
#  - فلترة المؤثرات الصوتية: قوائم الكلمات الإنجليزية لا تنطبق، فتُطبَّق قاعدة الحد الأدنى للحروف
#    فقط (OCR_SFX_MIN_LETTERS_KO، افتراضيًا 1 لأن المقطع الهنغولي الواحد كلمة حوار صالحة مثل «네»).
#  - يُوسَم الفصل بـ"source_lang":"ko" بملف text_en.json (للفصول الكورية فقط) كي تعرف الترجمة
#    (حتى بوضع إعادة_ترجمة لاحقًا) أن المصدر كوري. أسماء الملفات تبقى text_en.* للتوافق مع القارئ.
OCR_SOURCE_LANG = "ko" if os.environ.get("SOURCE_LANG", "en").strip().lower() == "ko" else "en"
OCR_KOREAN_REC_MODEL = "korean_PP-OCRv5_mobile_rec"
OCR_SFX_MIN_LETTERS_KO = int(os.environ.get("OCR_SFX_MIN_LETTERS_KO", "1"))


def _build_paddleocr_engine(enable_mkldnn: bool):
    from paddleocr import PaddleOCR
    # [تصحيح — PaddleOCR 3.x] show_log أُزيلت كليًا (كانت تُسبِّب
    # "Unknown argument: show_log" فعليًا)، وuse_angle_cls اسمها الجديد
    # use_textline_orientation. تُعطَّل هنا كل النماذج الفرعية غير
    # الضرورية لحالتنا (اتجاه المستند/فك التقوّس/اتجاه السطر) — الصور
    # نص ويبتون مستقيم قياسي، تسريع بلا فقد دقة متوقَّع.
    # [تصحيح — احتياطي PIR/oneDNN] enable_mkldnn=True هو الافتراضي الآمن
    # الآن (paddleocr==3.2.0 + paddlepaddle==3.1.1 مثبَّتان صراحة، يسبقان
    # خلل PIR/oneDNN تمامًا) ويحافظ على تسريع oneDNN الكامل. enable_mkldnn
    # لا يُعطَّل افتراضيًا أبدًا لأنه موثَّق (issue #17955) أنه يستهلك ~43GB
    # رام على إصدارات 3.x الحديثة — رانر GitHub Actions القياسي يملك 7GB
    # فقط، فتعطيله دومًا يعني استبدال خطأ فوري بخطأ OOM صامت أسوأ. يُعطَّل
    # فقط كخطوة احتياطية لمرة واحدة عند حدوث الخلل فعليًا (انظر أدناه).
    # [جديد] cpu_threads=OCR_CPU_THREADS — راجع تعليق الثابت أعلاه.
    # [مُعدَّل — بند (4)] gc.collect() هنا شبكة أمان إضافية (المستدعي هو من
    # يُسقِط مرجع المحرك القديم صراحةً قبل هذا النداء أصلًا — راجع
    # _reinit_paddleocr_engine أدناه) — يضمن تحرير أي كائن بايثون معلَّق
    # بدورة مرجعية (cyclic reference لا يُفرِج عنها العدّ المرجعي وحده) قبل
    # قياس rss_before، لا بعده.
    gc.collect()
    rss_before = _current_rss_mb()
    lang_kwargs = (
        {"text_recognition_model_name": OCR_KOREAN_REC_MODEL}
        if OCR_SOURCE_LANG == "ko" else {"lang": "en"}
    )
    engine = PaddleOCR(
        **lang_kwargs,
        text_detection_model_name=OCR_DETECTION_MODEL_NAME,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        enable_mkldnn=enable_mkldnn,
        mkldnn_cache_capacity=OCR_MKLDNN_CACHE_CAPACITY,
        cpu_threads=OCR_CPU_THREADS,
    )
    # [مُعدَّل — بند (4)] سجل تشخيصي عام لمراقبة نمو ذاكرة محرك OCR عبر
    # التشغيلة (كل بناء أول + كل إعادة بناء دورية بند 3) — لا يُستخدَم لأي
    # قرار توازي مستقبلي (فكرة تشغيل محركين بعمليتين منفصلتين استغلالًا
    # للنواة الثانية أُلغيت صراحةً ببند 3 لصالح عملية واحدة مستقرة + حد
    # RSS أقصى وإعادة تشغيل)؛ الرقم مفيد فقط لتتبّع بصمة الذاكرة الفعلية
    # هنا. القياس دقيق الآن (لا القديم والجديد معًا): rss_before أعلاه
    # يُقاس بعد إسقاط مرجع المحرك القديم صراحةً وgc.collect() (من المستدعي
    # ثم هنا)، لا أثناء بقائه حيًا كما كان سابقًا.
    rss_after = _current_rss_mb()
    if rss_before is not None and rss_after is not None:
        print(
            f"  📏 [قياس RSS — بناء محرك OCR] {rss_before:.0f}MB → {rss_after:.0f}MB "
            f"(Δ{rss_after - rss_before:+.0f}MB) | mkldnn={enable_mkldnn} "
            f"cpu_threads={OCR_CPU_THREADS} det_model={OCR_DETECTION_MODEL_NAME} "
            f"source_lang={OCR_SOURCE_LANG}"
        )
    return engine


def _get_paddleocr_engine():
    global _PADDLEOCR_ENGINE
    if _PADDLEOCR_ENGINE is None:
        _PADDLEOCR_ENGINE = _build_paddleocr_engine(enable_mkldnn=True)
    return _PADDLEOCR_ENGINE


def _reinit_paddleocr_engine(enable_mkldnn: bool):
    """[احتياطي عام — يُستدعى لكل حدوث، لا مرة واحدة فقط] يعيد بناء محرك
    PaddleOCR من الصفر بنفس إعداد mkldnn المُمرَّر. الفائدة هنا ليست
    الالتفاف حول خلل PIR المحدَّد (انظر الدالة المخصَّصة أدناه)، بل تحرير
    الذاكرة الأصلية (native memory) المتراكمة داخل المحرك نفسه — نوى oneDNN
    المخزَّنة تُفقَد كليًا عند بناء كائن PaddleOCR جديد. لا تُعطِّل mkldnn هنا
    دائمًا (بعكس الاحتياطي المخصَّص لخلل PIR) لأن التراكم أصلًا محدود الآن
    بـOCR_MKLDNN_CACHE_CAPACITY، فلا داعٍ للتضحية بتسريع oneDNN الكامل لمجرد
    إعادة بناء دورية.

    [مُعدَّل — بند (4): تصحيح توقيت قياس RSS] المرجع العمومي القديم يُسقَط
    صراحةً (= None) وgc.collect() **قبل** استدعاء _build_paddleocr_engine،
    لا بعده كما كان سابقًا. السلوك السابق (الاستبدال بعد اكتمال البناء
    الجديد بالكامل) كان يعني أن rss_before/rss_after داخل _build_
    paddleocr_engine تُقاسان بينما المحرك القديم لا يزال حيًا مُشارًا إليه
    طوال بناء الجديد — فتُقاس ذاكرة المحركين معًا لا الجديد وحده، وΔ
    المطبوعة كانت مضلِّلة لكل إعادة بناء (البناء الأول فقط كان سليمًا، إذ
    لا محرك قديم أصلًا حينها)."""
    global _PADDLEOCR_ENGINE
    _PADDLEOCR_ENGINE = None
    gc.collect()
    _PADDLEOCR_ENGINE = _build_paddleocr_engine(enable_mkldnn=enable_mkldnn)
    return _PADDLEOCR_ENGINE


def _reinit_paddleocr_engine_without_mkldnn():
    """[احتياطي — مرة واحدة فقط] يُستدعى حصرًا عند رصد نص الخلل
    ConvertPirAttribute2RuntimeAttribute تحديدًا. يعيد تهيئة المحرك
    بـenable_mkldnn=False ويسجّل تحذيرًا عربيًا واضحًا في اللوج كي يُلاحَظ
    لو تكرر (يعني أن التثبيت المثبَّت لم يعد يطابق الافتراض الموثَّق).

    [مُعدَّل — بند (4)] نفس تصحيح توقيت القياس بـ_reinit_paddleocr_engine —
    إسقاط صريح للمرجع القديم + gc.collect() قبل البناء الجديد لا بعده."""
    global _PADDLEOCR_ENGINE, _PADDLEOCR_MKLDNN_FALLBACK_DONE
    print(
        "⚠️ [OCR احتياطي] رُصد خلل PIR/oneDNN "
        f"({_PIR_ONEDNN_ERROR_MARKER}) رغم الإصدارات المثبَّتة المتوقَّعة — "
        "إعادة تهيئة محرك PaddleOCR بـenable_mkldnn=False (مرة واحدة). "
        "إن تكرر هذا التحذير بشكل متكرر، فالتثبيت الفعلي لم يعد يطابق "
        "paddleocr==3.2.0 / paddlepaddle==3.1.1 الموثَّقين كآمنين."
    )
    _PADDLEOCR_ENGINE = None
    gc.collect()
    _PADDLEOCR_ENGINE = _build_paddleocr_engine(enable_mkldnn=False)
    _PADDLEOCR_MKLDNN_FALLBACK_DONE = True
    return _PADDLEOCR_ENGINE


def _tile_image_fixed_shape(img: "Image.Image") -> list[tuple["Image.Image", int]]:
    """[بند 2] يُرجع قائمة (بلاطة PNG، y_offset الأصلي) بشكل ثابت تقريبًا
    (OCR_TILE_HEIGHT × عرض القماشة) لكل بلاطة. صورة أقصر من/تساوي
    OCR_TILE_HEIGHT تُحشى لبلاطة واحدة كاملة الارتفاع (تبقى الفائدة: شكل
    ثابت متطابق مع بقية الصفحات بدل ارتفاعها الفعلي المتفاوت). عرض أضيق من
    OCR_TILE_WIDTH يُحشى بأبيض يمينًا (لا تمديد محتوى فعلي)؛ عرض أوسع
    (نادر لموقع بعرض مصدر أكبر) يُترك بعرضه الفعلي كاملًا مع تحذير لمرة
    واحدة فقط — أفضل من فقد نص حقيقي بالقص."""
    global _OCR_WIDTH_WARNED
    width, height = img.size
    if width > OCR_TILE_WIDTH and not _OCR_WIDTH_WARNED:
        print(
            f"  ⚠️ [OCR تطبيع] عرض صفحة ({width}px) أكبر من OCR_TILE_WIDTH "
            f"({OCR_TILE_WIDTH}px) — لا حشو لهذه الحالة، الشكل سيبقى متغيرًا "
            "جزئيًا لهذا الموقع تحديدًا (فكرة: رفع OCR_TILE_WIDTH عبر متغير بيئة)"
        )
        _OCR_WIDTH_WARNED = True
    canvas_width = max(width, OCR_TILE_WIDTH)

    step = OCR_TILE_HEIGHT - OCR_TILE_OVERLAP
    if step <= 0:
        raise ValueError("OCR_TILE_OVERLAP يجب أن يكون أصغر من OCR_TILE_HEIGHT")

    tiles: list[tuple["Image.Image", int]] = []
    y = 0
    while True:
        tile = Image.new("RGB", (canvas_width, OCR_TILE_HEIGHT), (255, 255, 255))
        crop = img.crop((0, y, width, min(y + OCR_TILE_HEIGHT, height)))
        tile.paste(crop, (0, 0))
        tiles.append((tile, y))
        if y + OCR_TILE_HEIGHT >= height:
            break
        y += step
    return tiles


def _dedupe_overlap_boxes(items: list[dict]) -> list[dict]:
    """[بند 2] يُزيل الصناديق شبه المكررة الناتجة عن نص وقع بمنطقة التراكب
    بين بلاطتين متتاليتين (اكتُشف مرتين بنص متطابق تمامًا وإحداثيات y/x
    قريبة جدًا بعد تعويض y_offset). يُبقي على النسخة الأعلى ثقة (confidence)
    فقط. لا يُشغَّل إطلاقًا لو بلاطة واحدة فقط (لا تراكب ممكن أصلًا)."""
    items_sorted = sorted(items, key=lambda it: (_bbox_top(it["bbox"]), _bbox_left(it["bbox"])))
    kept: list[dict] = []
    for it in items_sorted:
        dup_idx = None
        for idx, k in enumerate(kept[-6:], start=max(0, len(kept) - 6)):
            same_text = it["text"].strip() == k["text"].strip()
            close_y = abs(_bbox_top(it["bbox"]) - _bbox_top(k["bbox"])) < 40
            close_x = abs(_bbox_left(it["bbox"]) - _bbox_left(k["bbox"])) < 40
            if same_text and close_y and close_x:
                dup_idx = idx
                break
        if dup_idx is None:
            kept.append(it)
        elif it["confidence"] > kept[dup_idx]["confidence"]:
            kept[dup_idx] = it
    return kept


def _predict_with_engine_fallback(tmp_paths: list[str], diag: dict | None = None):
    """[عُدِّلت — بند (4) من تحليل التسريع: تجميع بلاطات] كانت تُستدعى لكل
    بلاطة على حدة (tmp_path مفرد)؛ الآن tmp_paths قائمة مسارات كل بلاطات
    الصفحة الواحدة، تُمرَّر لـpredict() بنداء واحد فقط (توثيق PaddleOCR
    الرسمي يؤكد أن input يقبل قائمة مسارات، وتُرجَع نتيجة واحدة لكل عنصر
    بنفس الترتيب) — يقلل overhead عبور حدود Python↔C++ لكل صفحة من (عدد
    البلاطات) نداء إلى نداء واحد، خصوصًا مؤثِّر بالصفحات الطويلة (4-5
    بلاطات). باقي منطق الاحتياط (PIR/oneDNN، تعطّل أصلي عام، إعادة
    المحاولة) بلا تغيير جوهري، يُعاد تطبيقه على الدفعة كاملة عند الفشل
    (لا بلاطة مفردة) — مقبول لأن أي فشل من هذا النوع مرتبط أصلًا بحالة
    المحرك نفسه (خيط/ذاكرة) لا بمحتوى بلاطة بعينها. خط الدفاع الأول
    الفعلي يبقى تشغيل كل نداءات predict() حصرًا على خيط OS المخصَّص
    (_OCR_THREAD_EXECUTOR بأعلى الملف)."""
    global _PADDLEOCR_ENGINE
    engine = _get_paddleocr_engine()
    generic_attempts = 0
    diag_str = (
        f" | تشخيص: صفحة#{diag.get('page_index')} "
        f"({diag.get('page_width')}×{diag.get('page_height')}px) — "
        f"{diag.get('tile_count')} بلاطة بدفعة واحدة، شكل أول بلاطة "
        f"{diag.get('tile_shape')}"
        if diag else ""
    )
    while True:
        try:
            return engine.predict(tmp_paths)
        except NotImplementedError as e:
            if _PIR_ONEDNN_ERROR_MARKER not in str(e):
                raise
            # [بند 1 — إصلاح عاجل] لا نُعطِّل mkldnn تلقائيًا هنا بعد الآن.
            # تعطيله عند هذا الخلل تحديدًا كان "إصلاحًا" يستبدل خطأ فوري
            # بمشكلة أخطر وصامتة: استهلاك ~43GB رام موثَّق (issue #17955)
            # على رانر لا يملك سوى 7GB. الفشل الآمن هنا هو ترك الاستثناء
            # يصعد كما هو — يُسجَّل ويُعامَل كفشل عادي لهذه الصفحة فقط عبر
            # معالج الاستثناء العام بـ_ocr_handle_page (لا إيقاف للتشغيلة
            # كاملة). أي بديل آخر (مثلًا محرك استدلال مختلف) يحتاج تحققًا
            # مستقلًا فعليًا قبل اعتماده، لا افتراضًا سريعًا هنا.
            print(
                "🚨 [تحذير حرج — OCR] رُصد خلل PIR/oneDNN "
                f"({_PIR_ONEDNN_ERROR_MARKER}) رغم الإصدارات المثبَّتة "
                "المتوقَّعة (paddleocr==3.2.0 / paddlepaddle==3.1.1). لن "
                "يُعطَّل mkldnn تلقائيًا — ستفشل هذه الصفحة بأمان وتُسجَّل "
                f"كفشل عادي{diag_str}. إن تكرر هذا التحذير كثيرًا فالتثبيت "
                "الفعلي لم يعد يطابق الإصدارات الموثَّقة كآمنة، ويلزم فحصه "
                "فعليًا (لا افتراض)."
            )
            raise
        except Exception as e:
            msg = str(e).strip()
            is_known_native_crash = (not msg) or any(marker in msg for marker in _NATIVE_ENGINE_CRASH_MARKERS)
            if not is_known_native_crash or generic_attempts >= OCR_ENGINE_CRASH_MAX_RETRIES:
                if is_known_native_crash:
                    print(
                        f"  ❌ [OCR تشخيص فشل نهائي] استنفدت {generic_attempts} "
                        f"محاولة إعادة بناء لخطأ ({msg or 'رسالة فارغة'}){diag_str}"
                    )
                raise
            generic_attempts += 1
            print(
                f"  ⚠️ [OCR احتياطي] محاولة {generic_attempts}/{OCR_ENGINE_CRASH_MAX_RETRIES} — "
                f"استثناء محرك أصلي ({msg or 'رسالة فارغة'}){diag_str} — "
                "إعادة بناء محرك PaddleOCR ومحاولة دفعة هذه الصفحة مرة أخرى."
            )
            # [مُعدَّل — بند (4)، إصلاح إضافي مكتشَف أثناء تصحيح توقيت
            # القياس] المتغير المحلي engine هنا كان يُبقي مرجعًا حيًا
            # للمحرك القديم طوال استدعاء _reinit_paddleocr_engine بأكمله
            # (بايثون يُقيِّم الطرف الأيمن بالكامل — بما يشمل gc.collect()
            # الجديد داخل _build_paddleocr_engine — قبل إعادة ربط الاسم
            # المحلي engine بالنتيجة)، فيُبطل جزءًا من إصلاح التوقيت أعلاه
            # بهذا المسار تحديدًا: مسار إعادة البناء عند تعطّل فعلي
            # للمحرك، وهو المسار الأهم عمليًا (لا الدوري فقط بند 3). إسقاط
            # المرجع المحلي صراحةً هنا أيضًا قبل الاستدعاء يضمن أن
            # gc.collect() الداخلي يرى بالفعل صفر مراجع للمحرك القديم.
            del engine
            engine = _reinit_paddleocr_engine(
                enable_mkldnn=not _PADDLEOCR_MKLDNN_FALLBACK_DONE
            )
            continue


def _current_rss_mb() -> float | None:
    """[بند 5] RSS الحالية للعملية بالميغابايت — للتحقق التجريبي الفعلي من
    فرضية تراكم الذاكرة على تشغيلة حقيقية، لا تخمينًا. المسار الأساسي
    /proc/self/status (دقيق، لحظي، بلا أي اعتماد جديد — لينكس هو بيئة رانر
    GitHub Actions فعليًا هنا). احتياطي resource.getrusage لو تعذّر المسار
    الأول (تنبيه: ru_maxrss هو الذروة التراكمية لا القيمة اللحظية على أغلب
    الأنظمة، فلن ينخفض بين صفحة وأخرى — يُستخدم فقط كملاذ أخير، ويُفضَّل عدم
    الاعتماد عليه لقراءة "قبل/بعد" دقيقة)."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except Exception:
        pass
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    except Exception:
        return None


def ocr_extract_english_sync(raw_bytes: bytes, page_index: int | None = None) -> list[dict]:
    """يُشغَّل عبر _run_on_ocr_thread (خيط OCR المخصَّص). يُرجع صناديق نص خام
    بلا فرز/تجميع بعد: كل عنصر {bbox: [xmin,ymin,xmax,ymax], text: str,
    confidence: float}. [بند 2] الصورة تُقسَّم أولًا لبلاطات ثابتة الشكل
    (_tile_image_fixed_shape) بدل تمرير الصفحة كاملة بارتفاعها المتفاوت.
    [بند 4] كل بلاطات الصفحة تُكتَب كملفات مؤقتة أولًا، ثم تُمرَّر كقائمة
    مسارات واحدة لـpredict() بنداء واحد فقط (بدل نداء منفصل لكل بلاطة) —
    راجع توثيق _predict_with_engine_fallback. إحداثيات y لكل صندوق ناتج
    تُعوَّض بـy_offset البلاطة المطابقة (results[i] يقابل tiles[i] بنفس
    الترتيب) لتبقى الإحداثيات النهائية بمرجعية الصفحة الأصلية الكاملة كما
    كانت. page_index (اختياري، لأغراض التشخيص فقط) يُمرَّر لـ
    _predict_with_engine_fallback مع أبعاد الصفحة الفعلية — يظهر تلقائيًا
    برسائل الفشل بلا أي تغيير بمنطق الاستخراج نفسه."""
    img = Image.open(BytesIO(raw_bytes)).convert("RGB")
    page_width, page_height = img.size
    tiles = _tile_image_fixed_shape(img)
    tile_count = len(tiles)

    tmp_paths: list[str] = []
    try:
        for tile_img, _y_offset in tiles:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = tmp.name
            tile_img.save(tmp_path, format="PNG")
            tmp_paths.append(tmp_path)

        diag = {
            "page_index": page_index,
            "page_width": page_width,
            "page_height": page_height,
            "tile_count": tile_count,
            "tile_shape": f"{tiles[0][0].width}×{tiles[0][0].height}" if tiles else "-",
        }
        results = _predict_with_engine_fallback(tmp_paths, diag)
    finally:
        for p in tmp_paths:
            try:
                os.remove(p)
            except OSError:
                pass

    if not results:
        return []

    all_items: list[dict] = []
    for (tile_img, y_offset), res in zip(tiles, results):
        texts = res.get("rec_texts") or []
        scores = res.get("rec_scores") or []
        boxes = res.get("rec_boxes")
        if boxes is None:
            continue
        for text, score, box in zip(texts, scores, boxes):
            text = (text or "").strip()
            if not text:
                continue
            xmin, ymin, xmax, ymax = [float(v) for v in box]
            all_items.append({
                "bbox": [xmin, ymin + y_offset, xmax, ymax + y_offset],
                "text": text,
                "confidence": float(score),
            })

    return _dedupe_overlap_boxes(all_items) if len(tiles) > 1 else all_items


def _bbox_top(bbox) -> float:
    return bbox[1]

def _bbox_bottom(bbox) -> float:
    return bbox[3]

def _bbox_left(bbox) -> float:
    return bbox[0]

def _bbox_right(bbox) -> float:
    return bbox[2]


# [قابل للتعديل بعد تجربة على فصل حقيقي] عتبة تجميع الأسطر المتتالية رأسيًا
# ضمن نفس البند (تقريب هندسي لحدود الفقاعة — لا يوجد كاشف فقاعات فعلي هنا)
OCR_CLUSTER_GAP_RATIO = float(os.environ.get("OCR_CLUSTER_GAP_RATIO", "0.6"))
# [أُعيد تصميمه — إصلاح جذري، راجع group_ocr_lines_into_sentences] تسامح
# صغير (بكسل) حول التراكب الأفقي الفعلي بين صندوقين ليُعتبَرا بنفس
# الفقاعة/العمود. اسم *جديد* عمدًا لا مجرد إعادة تسمية لـ
# OCR_CLUSTER_X_TOLERANCE القديم: كانت 400px مسافة بين حافتين يساريين
# (~نصف عرض البلاطة OCR_TILE_WIDTH)، تتحقق شبه دائمًا بين أي فقاعتين
# متجاورتين فتُسبِّب دمج فقاعات مختلفة. المعيار الآن تراكب هندسي فعلي على
# محور x (انظر أدناه)، لا مسافة — والقيمتان غير قابلتين لإعادة الاستخدام
# كقيمة واحدة لبعضهما. لو كانت تشغيلة سابقة تضبط OCR_CLUSTER_X_TOLERANCE
# صراحة بالبيئة فلن يُعاد تطبيق نفس الخلل صامتًا؛ الضبط الآن يحتاج اسم
# المتغير الجديد بقيمة مناسبة (افتراضي 20px يكفي عمليًا لعدم دقة الصندوق).
OCR_CLUSTER_X_OVERLAP_TOLERANCE = int(os.environ.get("OCR_CLUSTER_X_OVERLAP_TOLERANCE", "20"))
# [مُعدَّل — بطلب صريح لاحق] بنود مُجمَّعة (بعد دمج الأسطر المتجاورة بنفس
# البند بواسطة group_ocr_lines_into_sentences) بأقل من هذا عدد أحرف أبجدية
# ضمن نص البند المُجمَّع كاملًا تُعتبَر مؤثر صوتي/رمز وتُستبعَد نهائيًا (نص
# وJSON معًا) — لا وسم [sfx?]. التصميم الأسبق (وسم بلا حذف، "حذف صامت =
# فقدان بيانات غير مقبول") استُبدِل عمدًا بقرار صريح من المستخدم. الفلترة
# تعمل بعد التجميع (على نص البند الكامل المُدمَج)، لا على كل صندوق خام
# منفرد قبل الدمج — بقرار صريح لاحق: فلترة الصندوق المنفرد قبل الدمج كانت
# تُخاطر بإسقاط كلمة قصيرة حقيقية قبل أن تُتاح لها فرصة الاندماج مع بقية
# جملتها. راجع _filter_sfx_sentences أدناه.
OCR_SFX_MIN_LETTERS = int(os.environ.get("OCR_SFX_MIN_LETTERS", "3"))


# [جديد] مستوى فلترة المؤثرات الصوتية (SFX) — OCR_SFX_FILTER (من مدخل sfx_filter بالـworkflow):
#   "off"      أساسي: الحذف القديم فقط (أقل من OCR_SFX_MIN_LETTERS حروف).
#   "balanced" (افتراضي): + كلمات محاكاة صوت واضحة (BOOM, THUD…)، + كلمة منفردة كبيرة الحجم خارج الفقاعة (الجمل متعددة الكلمات لا تُستبعَد بالحجم/الموضع)،
#              + كلمة مكرَّرة الحروف (GRRR, AAAH…) خارج الفقاعة أو كبيرة، + كلمات صوتية ملتبسة (CRACK, CLICK…) خارج الفقاعة.
#   "strict"   + أي كلمة منفردة أكبر من المعتاد بـ1.5× خارج الفقاعة، + كلمة واحدة بعلامة تعجب كبيرة الحروف خارج الفقاعة، + ضحك مكرَّر.
# "خارج الفقاعة" = البكسلات المحيطة بصندوق النص ليست بيضاء غالبًا (نص فوق الرسم/التَّظليل، بعكس الفقاعة البيضاء).
_raw_sfx = os.environ.get("OCR_SFX_FILTER", "balanced").strip().lower()
OCR_SFX_FILTER = ("off" if _raw_sfx in ("off", "أساسي_فقط", "اساسي_فقط") else
                  "strict" if _raw_sfx in ("strict", "صارم") else "balanced")
OCR_SFX_BUBBLE_WHITE_FRAC = float(os.environ.get("OCR_SFX_BUBBLE_WHITE_FRAC", "0.70"))
OCR_SFX_BIG_RATIO = float(os.environ.get("OCR_SFX_BIG_RATIO", "2.0"))
_SFX_STRONG = {
    "boom", "kaboom", "bang", "thud", "whoosh", "swoosh", "fwoosh", "swish", "slam", "clang", "clank", "thump",
    "splash", "splat", "rumble", "vroom", "zap", "zoom", "wham", "pow", "bam", "smack", "thwack", "whack",
    "crash", "crunch", "sizzle", "fwip", "swoop", "whirr", "whir", "screech", "creak", "squeak", "rustle",
    "dokidoki", "doki", "thwip", "kachak", "clack", "plop", "drip", "gulp", "slurp", "gurgle", "kaboom",
}
_SFX_WEAK = {"crack", "click", "snap", "knock", "buzz", "beep", "ding", "dong", "tick", "tock", "hiss", "pop",
             "stomp", "rattle", "bonk", "bump", "flash", "rip", "tear", "chop", "slash", "stab", "punch", "kick"}
_SFX_LAUGH = re.compile(r"^(?:ha|he|hi|ho|hu|ah|eh|oh|kya|fu|ku|mu)+h?$", re.I)
# كلمات ضحك صريحة فقط (بلا ah/oh/eh الحوارية الشائعة) — لبنود متعددة الكلمات المؤلَّفة كلها من مؤثرات ("Ha ha ha")
_SFX_LAUGH_STRICT = re.compile(r"^(?:ha|he|hi|ho|hu)+h?$", re.I)


def _sfx_token(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower())


def _squash(tok: str) -> str:
    """يطوي الحروف المكرَّرة: noooo → no، wwhat → what (للمطابقة مع كلمات الحوار)."""
    return re.sub(r"(.)\1+", r"\1", tok)


# كلمات حوار لا تُستبعَد أبدًا مهما كبرت أو خرجت عن الفقاعة أو قصرت (صراخ/رد/نداء)
_DIALOGUE_WORDS = {_squash(w) for w in (
    "no go ok okay hi hey yo me my we us he she it so oh yes yeah yep nope not now why who what when where how huh hmm "
    "stop wait run help die kill come back look out move fire damn shit please sorry thanks you your i im am is are was "
    "be do did done dont cant wont here there this that them him her his all die dead live never ever again enough "
    "really right good bad fine sure well mom mum dad father mother brother sister sir lord master king queen boss "
    "idiot fool bastard liar monster demon dragon one two three four five six seven eight nine ten attack defend shoot "
    "leave stay get let lets give take tell say see know mine ours impossible dammit shut up down off on in"
).split()}


def _sfx_like(tok: str) -> bool:
    """شكل صوتي: كلمة صوتية معروفة، حرف مكرَّر 3 مرات فأكثر، ضحك، أو بلا أي حرف علّة."""
    if not tok or _squash(tok) in _DIALOGUE_WORDS:
        return False
    return (tok in _SFX_STRONG or tok in _SFX_WEAK or bool(re.search(r"(.)\1{2,}", tok))
            or bool(len(tok) >= 2 and _SFX_LAUGH_STRICT.match(tok))
            or (len(tok) >= 3 and not re.search(r"[aeiouy]", tok)))


def _outside_bubble(gray, bbox, line_h: float) -> bool | None:
    """True إن كانت حلقة البكسلات حول صندوق النص غير بيضاء غالبًا (نص فوق الرسم)، False داخل فقاعة بيضاء،
    None إن تعذّر القياس."""
    import numpy as np
    try:
        H, W = gray.shape
        pad = int(max(4, 0.35 * line_h))
        x0, y0, x1, y1 = [int(v) for v in bbox]
        ex0, ey0, ex1, ey1 = max(x0 - pad, 0), max(y0 - pad, 0), min(x1 + pad, W), min(y1 + pad, H)
        if ex1 - ex0 < 4 or ey1 - ey0 < 4:
            return None
        ring = np.ones((ey1 - ey0, ex1 - ex0), dtype=bool)
        ring[max(y0 - ey0, 0):max(y1 - ey0, 0), max(x0 - ex0, 0):max(x1 - ex0, 0)] = False
        vals = gray[ey0:ey1, ex0:ex1][ring]
        if vals.size < 20:
            return None
        if float((vals >= 215).mean()) >= OCR_SFX_BUBBLE_WHITE_FRAC:
            return False
        # صندوق سرد/فقاعة سوداء مصمتة (نص أبيض) ليست "خارج الفقاعة"
        return not (np.median(vals) <= 40 and float((vals <= 55).mean()) >= 0.92)
    except Exception:
        return None


def _sfx_reason(s: dict, med_h: float, gray, page_w: float = 0.0) -> str | None:
    """سبب اعتبار البند مؤثرًا صوتيًا، أو None للنص الحواري."""
    text = s["text"]
    letters = sum(c.isalpha() for c in text)
    if OCR_SOURCE_LANG == "ko":
        # مصدر كوري: قاعدة الحد الأدنى للحروف فقط (str.isalpha تشمل الهنغول) — بلا قوائم/قواعد إنجليزية
        return "قصير" if letters < OCR_SFX_MIN_LETTERS_KO else None
    # كلمات بينها شرطة تُعدّ كلمة واحدة (KA-BOOM، W-WHAT)
    words = re.findall(r"[A-Za-z']+", re.sub(r"(?<=[A-Za-z])[-~–—]+(?=[A-Za-z])", "", text))
    toks = [t for t in (_sfx_token(w) for w in words) if t]
    spoken = any(_squash(t) in _DIALOGUE_WORDS for t in toks)
    if letters < OCR_SFX_MIN_LETTERS:
        return None if spoken else "قصير"
    if OCR_SFX_FILTER == "off" or not toks or spoken:
        return None
    # "ليست جملة": كلمة واحدة، أو 2–4 كلمات كلها صوتية الشكل أو تكرار لنفس الكلمة (DUN DUN)
    single = len(toks) == 1
    if not single:
        if len(toks) > 4 or not (all(_sfx_like(t) for t in toks) or len(set(toks)) == 1):
            return None
        if all(t in _SFX_STRONG or _SFX_LAUGH_STRICT.match(t) for t in toks):
            return "مؤثرات متكررة"
    tok = "".join(toks)
    h = s.get("_line_h") or 0
    big = (med_h > 0 and h >= OCR_SFX_BIG_RATIO * med_h) or (page_w > 0 and h >= 0.07 * page_w)
    huge = (med_h > 0 and h >= 1.5 * OCR_SFX_BIG_RATIO * med_h) or (page_w > 0 and h >= 0.11 * page_w)
    out = bool(_outside_bubble(gray, s["_bbox"], h)) if (gray is not None and "_bbox" in s) else False
    if single and tok in _SFX_STRONG:
        return "كلمة صوتية"
    if (out or big) and all(_sfx_like(t) for t in toks):
        return "شكل صوتي (كبير/خارج فقاعة)"
    if big and out:
        return "كبير خارج فقاعة"
    # ضخم جدًا فوق خلفية بيضاء (يشبه الفقاعة بالقياس): يُستبعَد ما لم تكن له علامة كلام
    if huge and not re.search(r"[.?,…]\s*[\"'”’)]*$", text):
        return "ضخم وليس جملة"
    if OCR_SFX_FILTER == "strict" and out:
        if med_h > 0 and h >= 1.5 * med_h:
            return "أكبر من المعتاد خارج فقاعة"
        if text.strip().endswith("!") and text.strip().upper() == text.strip() and len(tok) <= 10:
            return "تعجب منفرد خارج فقاعة"
    if OCR_SFX_FILTER == "strict" and big and _SFX_LAUGH.match(tok) and len(tok) >= 4:
        return "ضحك مكرَّر"
    return None


def _filter_sfx_sentences(sentences: list[dict], raw: bytes | None = None, med_h: float = 0.0) -> tuple[list[dict], int]:
    """[مُحسَّن] يستبعد المؤثرات الصوتية نهائيًا (نص وJSON معًا) — لا تصل للملف النهائي ولا لخطوة الترجمة.
    المعايير بحسب OCR_SFX_FILTER (راجع الشرح أعلاه). raw: بايتات الصفحة لقياس بياض محيط النص (فقاعة/رسم)؛
    med_h: وسيط ارتفاع أسطر الصفحة. يطبع عيّنة من المستبعَد بسببه لسهولة الضبط. يُزيل الحقول الداخلية (_bbox/_line_h)."""
    gray = None
    if raw and OCR_SFX_FILTER != "off" and OCR_SOURCE_LANG != "ko":
        try:
            import numpy as np
            gray = np.asarray(Image.open(BytesIO(raw)).convert("L"))
        except Exception:
            gray = None
    page_w = 0.0
    if raw:
        try:
            page_w = float(Image.open(BytesIO(raw)).width)
        except Exception:
            pass
    # مرجع حجم خط الحوار: الأسطر ذات 3 كلمات فأكثر فقط (المؤثرات الكبيرة لا ترفع المرجع)؛
    # وصفحة بلا حوار: وسيط الصفحة مقيَّدًا بنسبة من عرضها
    dialog_h = sorted(s["_line_h"] for s in sentences if s.get("_line_h") and len(s["text"].split()) >= 3)
    if dialog_h:
        med_h = dialog_h[len(dialog_h) // 2]
    elif page_w and med_h:
        med_h = min(med_h, 0.035 * page_w)
    kept: list[dict] = []
    dropped_samples: list[str] = []
    dropped = 0
    for s in sentences:
        why = _sfx_reason(s, med_h, gray, page_w)
        if why:
            dropped += 1
            if len(dropped_samples) < 6:
                dropped_samples.append(f"«{s['text'][:24]}» ({why})")
        else:
            kept.append({k: v for k, v in s.items() if not k.startswith("_")})
    if dropped_samples:
        print("    🔇 مستبعَد: " + " | ".join(dropped_samples))
    return kept, dropped


def group_ocr_lines_into_sentences(items: list[dict], rtl: bool = False) -> list[dict]:
    """[أُعيد تصميمه بالكامل — إصلاح جذري] يُجمِّع كل الصناديق المنتمية
    فعليًا لنفس الفقاعة/العمود كبند واحد، عبر Union-Find (مكوّنات متصلة)
    بدل مقارنة كل صندوق بـ"آخر صندوق أُضيف" فقط. كل زوج صناديق (i, j) —
    العدد بالصفحة الواحدة عشرات فقط، فـO(n²) غير مكلف إطلاقًا — يُفحَص
    بشرطين معًا (كلاهما لازم للدمج):
    - رأسي: الفجوة بين الأعلى والأسفل ≤ ارتفاع السطر (متوسط ارتفاعي
      الصندوقين) × OCR_CLUSTER_GAP_RATIO.
    - أفقي (مصدر الخلل الأصلي): تراكب هندسي فعلي على محور x بين الصندوقين
      — min(right) - max(left) — بتسامح صغير
      OCR_CLUSTER_X_OVERLAP_TOLERANCE لعدم دقة الصندوق، لا فرق مسافة بين
      حافتين يساريين كما بالإصدار السابق.
    أي زوج يحقق الشرطين يُوحَّد بنفس المجموعة (union)، بصرف النظر عن ترتيب
    ظهوره بالفرز الأولي — فالإصدار السابق كان عرضة لتشابك أسطر فقاعتين
    متجاورتين أفقيًا بنفس المستوى تقريبًا داخل الفرز، ثم يُلحِق سطرًا من
    فقاعة بمجموعة فقاعة تانية غلط لأنه يقارن بـ"آخر عنصر أُضيف" فقط لا
    بالفقاعة الحقيقية كاملةً.

    داخل كل مجموعة نهائية: فرز بـ(top, left) لإعادة بناء ترتيب الأسطر
    الصحيح. بين المجموعات: فرز بـ(أعلى top بالمجموعة، ثم left) لضمان ترتيب
    قراءة الصفحة ككل يبقى منطقيًا. كل بند ناتج:
    {text: str, confidence: float (أدنى ثقة ضمن البند)}.

    [ملاحظة صريحة عن حد الخوارزمية] تجميع قائم على تراكب/قرب مثل هذا يمكن
    نظريًا أن يُسلسِل (transitively) صندوقين غير مرتبطين فعليًا لو وُجد
    صندوق ثالث "جسر" بينهما جغرافيًا — نادر جدًا عمليًا، ولا يوجد حل أدق
    بلا كاشف فقاعات فعلي حقيقي (خارج نطاق هذا الإصلاح).
    [مُعدَّل] لا حقل sfx_suspect هنا — فلترة sfx تتم بعد هذه الدالة عبر
    _filter_sfx_sentences على نص البند المُجمَّع كاملًا (راجع _ocr_handle_page)."""
    n = len(items)
    if n == 0:
        return []

    # --- Union-Find (مكوّنات متصلة) بضغط مسار جزئي (path halving) ---
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry

    for i in range(n):
        bbox_i = items[i]["bbox"]
        top_i, bottom_i = _bbox_top(bbox_i), _bbox_bottom(bbox_i)
        left_i, right_i = _bbox_left(bbox_i), _bbox_right(bbox_i)
        height_i = (bottom_i - top_i) or 1
        for j in range(i + 1, n):
            bbox_j = items[j]["bbox"]
            top_j, bottom_j = _bbox_top(bbox_j), _bbox_bottom(bbox_j)
            left_j, right_j = _bbox_left(bbox_j), _bbox_right(bbox_j)
            height_j = (bottom_j - top_j) or 1

            # ارتفاع السطر المرجعي هنا متوسط ارتفاعي الصندوقين (لا ارتفاع
            # "آخر عنصر" فقط كالإصدار السابق) — تعميم متماثل ضروري لأن كل
            # زوج يُفحَص الآن بصرف النظر عن أيهما "أُضيف أولًا"
            line_h = (height_i + height_j) / 2
            # فجوة سالبة (تراكب رأسي، أي بنفس "الصف" تقريبًا) تحقق الشرط
            # دومًا — الفصل عندئذٍ على الفاحص الأفقي وحده (بالضبط حالة
            # فقاعتين متجاورتين أفقيًا بنفس المستوى اللي وصفها التحليل)
            vertical_gap = max(top_i, top_j) - min(bottom_i, bottom_j)
            close_vertically = vertical_gap <= line_h * OCR_CLUSTER_GAP_RATIO

            x_overlap = min(right_i, right_j) - max(left_i, left_j)
            close_horizontally = x_overlap >= -OCR_CLUSTER_X_OVERLAP_TOLERANCE

            # كلمة منفردة أكبر بكثير من سطر متعدد الكلمات = مؤثر مجاور لا جزء من الجملة
            big_i, small_i = (i, j) if height_i >= height_j else (j, i)
            sfx_next_to_text = (
                OCR_SFX_FILTER != "off" and OCR_SOURCE_LANG != "ko"
                and max(height_i, height_j) >= 2.2 * min(height_i, height_j)
                and len(items[big_i]["text"].split()) == 1 and len(items[small_i]["text"].split()) >= 2
                and _squash(_sfx_token(items[big_i]["text"])) not in _DIALOGUE_WORDS
            )

            if close_vertically and close_horizontally and not sfx_next_to_text:
                union(i, j)

    # تجميع الصناديق حسب جذرها النهائي = كل فقاعة/سطر متصل كمجموعة واحدة،
    # بصرف النظر عن ترتيب ظهورها بالفرز الأولي
    root_to_indices: dict[int, list[int]] = {}
    for idx in range(n):
        root_to_indices.setdefault(find(idx), []).append(idx)

    groups: list[list[dict]] = []
    for indices in root_to_indices.values():
        group_items = [items[idx] for idx in indices]
        group_items.sort(key=lambda it: (_bbox_top(it["bbox"]), _bbox_left(it["bbox"])))
        groups.append(group_items)

    # بين المجموعات: فرز بـ(أعلى top بالمجموعة، ثم left) — فقاعتان
    # متجاورتان بنفس المستوى تظهران متتاليتين من اليسار لليمين، بدل تشابك
    groups.sort(key=lambda g: (_bbox_top(g[0]["bbox"]), _bbox_left(g[0]["bbox"])))
    if rtl:
        groups = _reorder_groups_rows_rtl(groups)

    sentences = []
    for g in groups:
        text = " ".join(x["text"] for x in g)
        conf = min(x["confidence"] for x in g)
        hs = sorted(max(_bbox_bottom(x["bbox"]) - _bbox_top(x["bbox"]), 1.0) for x in g)
        sentences.append({
            "text": text, "confidence": round(conf, 3),
            # حقول داخلية لتصنيف المؤثرات الصوتية فقط — تُزال في _filter_sfx_sentences ولا تصل للناتج
            "_bbox": [min(_bbox_left(x["bbox"]) for x in g), min(_bbox_top(x["bbox"]) for x in g),
                      max(_bbox_right(x["bbox"]) for x in g), max(_bbox_bottom(x["bbox"]) for x in g)],
            "_line_h": hs[len(hs) // 2],
        })
    return sentences


# ───────────────────────── ترتيب القراءة للمانهوا المقسّمة إلى مربعات (panels) ─────────────────────────
# [جديد] الويبتون الطولي يُقرأ من الأعلى للأسفل (السلوك الافتراضي أعلاه). صفحات المانهوا المقصوصة لمربعات
# تحتاج ترتيب قراءة بالمربعات: صف المربعات من الأعلى للأسفل، وداخل الصف من اليسار لليمين (أو العكس للمانغا
# اليابانية)، وداخل المربع فقاعاته من الأعلى للأسفل. OCR_PAGE_LAYOUT (من مدخل page_layout بالـworkflow):
#   "webtoon" (افتراضي) | "paged_ltr" مربعات يسار←يمين | "paged_rtl" مربعات يمين←يسار.
_raw_layout = os.environ.get("OCR_PAGE_LAYOUT", "webtoon").strip().lower()
if "مربعات" in _raw_layout or _raw_layout.startswith("paged"):
    OCR_PAGE_LAYOUT = "paged_rtl" if ("يمين" in _raw_layout and "لليسار" in _raw_layout) or _raw_layout.endswith("rtl") else "paged_ltr"
else:
    OCR_PAGE_LAYOUT = "webtoon"
OCR_PANEL_ANALYSIS_WIDTH = int(os.environ.get("OCR_PANEL_ANALYSIS_WIDTH", "500"))   # عرض تصغير الصورة لكشف الفواصل
OCR_PANEL_MIN_GUTTER_PX = int(os.environ.get("OCR_PANEL_MIN_GUTTER_PX", "4"))        # أدنى سماكة فاصل (على الصورة المصغّرة)
OCR_PANEL_GUTTER_UNIFORM = float(os.environ.get("OCR_PANEL_GUTTER_UNIFORM", "0.92"))  # نسبة بكسلات الخلفية لاعتبار صف/عمود فاصلًا
_PANEL_FALLBACK_WARNED = False
# طريقة ترتيب آخر صفحة (للتوثيق بملفات الإخراج) — تُقرأ مباشرة بعد الاستدعاء المتزامن بلا await بينهما.
_LAST_ORDER_METHOD = ""


def _reorder_groups_rows_rtl(groups: list[list[dict]]) -> list[list[dict]]:
    """داخل المربع: فقاعات بنفس الصف تقريبًا تُرتَّب من اليمين لليسار (المانغا)."""
    rows: list[list[list[dict]]] = []
    for g in groups:   # groups مرتّبة مسبقًا بالأعلى
        top = _bbox_top(g[0]["bbox"])
        h = max(_bbox_bottom(g[0]["bbox"]) - top, 1)
        if rows and top <= _bbox_top(rows[-1][0][0]["bbox"]) + 0.6 * h:
            rows[-1].append(g)
        else:
            rows.append([g])
    out: list[list[dict]] = []
    for r in rows:
        out.extend(sorted(r, key=lambda g: -_bbox_left(g[0]["bbox"])))
    return out


def _split_runs(flags, min_len: int, thick_len: int):
    """يُعيد القطع [start,end) بين الفواصل (flags=True = صف/عمود فاصل). الفاصل الرفيع (min_len..thick_len) يُسقَط،
    أما الفاصل السميك (≥ thick_len) فيُبقى كقطعة مستقلة لأنه غالبًا مربع فاتح اللون لا فاصل حقيقي."""
    n = len(flags)
    gutters, i = [], 0
    while i < n:
        if flags[i]:
            j = i
            while j < n and flags[j]:
                j += 1
            if j - i >= min_len:
                gutters.append((i, j))
            i = j
        else:
            i += 1
    if not gutters:
        return None
    segs, prev = [], 0
    for a, b in gutters:
        if a > prev:
            segs.append((prev, a))
        if b - a >= thick_len:
            segs.append((a, b))
        prev = b
    if prev < n:
        segs.append((prev, n))
    return segs if len(segs) > 1 or (segs and segs[0] != (0, n)) else None


def _long_dark_run_flags(dark, axis: int, min_frac: float, max_thick: int):
    """صفوف (axis=1) أو أعمدة (axis=0) تحوي خطًّا داكنًا متصلًا بطول ≥ min_frac من الامتداد (حدّ مربع مرسوم).
    الأشرطة الداكنة السميكة (> max_thick) تُهمَل لأنها محتوى داكن (ليل/ظل) لا حدّ."""
    import numpy as np
    m = dark if axis == 1 else dark.T
    n_lines, length = m.shape
    need = max(8, int(min_frac * length))
    flags = np.zeros(n_lines, dtype=bool)
    for r in range(n_lines):
        row = m[r]
        if row.sum() < need:
            continue
        padded = np.concatenate(([0], row.astype(np.int8), [0]))
        d = np.diff(padded)
        starts, ends = np.where(d == 1)[0], np.where(d == -1)[0]
        # سدّ فجوات صغيرة (≤2px) بين مقاطع الخط الواحد
        best, cur_s, cur_e = 0, None, None
        for st, en in zip(starts, ends):
            if cur_e is not None and st - cur_e <= 2:
                cur_e = en
            else:
                if cur_s is not None:
                    best = max(best, cur_e - cur_s)
                cur_s, cur_e = st, en
        if cur_s is not None:
            best = max(best, cur_e - cur_s)
        flags[r] = best >= need
    # إسقاط الأشرطة السميكة
    out, i = flags.copy(), 0
    while i < n_lines:
        if flags[i]:
            j = i
            while j < n_lines and flags[j]:
                j += 1
            if j - i > max_thick:
                out[i:j] = False
            i = j
        else:
            i += 1
    return out


def _detect_panel_regions(raw: bytes, rtl: bool, mode: str = "gutter") -> tuple[list[tuple[int, int, int, int]], float]:
    """XY-cut على الصورة، بوضعين:
    - gutter: فواصل فارغة (صفوف/أعمدة بلون خلفية الصفحة) بين المربعات.
    - line: حدود مرسومة (خطوط داكنة طويلة) حين تتلاصق المربعات أو يملأ الرسم الصفحة بلا فواصل فارغة.
    القطع أفقي أولًا ثم رأسي؛ يُرجع المربعات بترتيب القراءة بإحداثيات الصورة الأصلية (مع معامل التكبير)."""
    import numpy as np
    img = Image.open(BytesIO(raw)).convert("L")
    w0, h0 = img.size
    scale = min(1.0, OCR_PANEL_ANALYSIS_WIDTH / float(w0))
    small = img.resize((max(1, int(w0 * scale)), max(1, int(h0 * scale))), Image.BILINEAR) if scale < 1.0 else img
    a = np.asarray(small, dtype=np.int16)
    H, W = a.shape
    if mode == "gutter":
        border = np.concatenate([a[:3, :].ravel(), a[-3:, :].ravel(), a[:, :3].ravel(), a[:, -3:].ravel()])
        bg = int(np.bincount((border // 8).astype(np.int64)).argmax()) * 8 + 4
        mask = np.abs(a - bg) <= 12
    else:
        mask = a <= 70
    out: list[tuple[int, int, int, int]] = []

    def split(sub, axis, x_len):
        if mode == "gutter":
            flags = list(sub.mean(axis=axis) >= OCR_PANEL_GUTTER_UNIFORM)
            return _split_runs(flags, OCR_PANEL_MIN_GUTTER_PX, max(30, int(0.10 * x_len)))
        flags = _long_dark_run_flags(sub, 1 if axis == 1 else 0, 0.60, max(10, int(0.015 * x_len)))
        # الخط نفسه يُسقَط، وما قبله وبعده قطعتان
        return _split_runs(list(flags), 1, 10 ** 9)

    def cut(x0, y0, x1, y1, depth):
        sub = mask[y0:y1, x0:x1]
        if depth < 8 and sub.size:
            rows = split(sub, 1, y1 - y0)
            if rows:
                for (r0, r1) in rows:
                    if r1 - r0 >= 12:
                        cut(x0, y0 + r0, x1, y0 + r1, depth + 1)
                return
            cols = split(sub, 0, x1 - x0)
            if cols:
                segs = [c for c in cols if c[1] - c[0] >= 12]
                if rtl:
                    segs.reverse()
                for (c0, c1) in segs:
                    cut(x0 + c0, y0, x0 + c1, y1, depth + 1)
                return
        out.append((x0, y0, x1, y1))

    cut(0, 0, W, H, 0)
    return out, (1.0 / scale)


def _xy_cut_items(items: list[dict], rtl: bool, min_gap_y: float, min_gap_x: float) -> list[list[dict]]:
    """XY-cut على صناديق النص نفسها (احتياط حين لا تُكتشَف فواصل بين المربعات بالصورة): يقطع بفجوات فارغة
    في إسقاط y ثم x، ويعيد مجموعات صناديق بترتيب القراءة."""
    def split(vals, gap):   # vals: [(lo, hi, idx)] → مجموعات متتالية
        vals = sorted(vals)
        groups, cur, cur_hi = [], [vals[0]], vals[0][1]
        for v in vals[1:]:
            if v[0] - cur_hi >= gap:
                groups.append(cur)
                cur, cur_hi = [v], v[1]
            else:
                cur.append(v)
                cur_hi = max(cur_hi, v[1])
        groups.append(cur)
        return groups

    def rec(idxs, depth):
        if len(idxs) <= 1 or depth > 8:
            return [idxs]
        ys = split([(_bbox_top(items[i]["bbox"]), _bbox_bottom(items[i]["bbox"]), i) for i in idxs], min_gap_y)
        if len(ys) > 1:
            return [g for grp in ys for g in rec([v[2] for v in grp], depth + 1)]
        xs = split([(_bbox_left(items[i]["bbox"]), _bbox_right(items[i]["bbox"]), i) for i in idxs], min_gap_x)
        if len(xs) > 1:
            if rtl:
                xs.reverse()
            return [g for grp in xs for g in rec([v[2] for v in grp], depth + 1)]
        return [idxs]

    return [[items[i] for i in grp] for grp in rec(list(range(len(items))), 0)]


def _assign_and_group(items: list[dict], regions, up: float, rtl: bool) -> list[dict]:
    buckets: list[list[dict]] = [[] for _ in regions]
    for it in items:
        cx = (_bbox_left(it["bbox"]) + _bbox_right(it["bbox"])) / 2 / up
        cy = (_bbox_top(it["bbox"]) + _bbox_bottom(it["bbox"])) / 2 / up
        best, best_d = 0, None
        for k, (x0, y0, x1, y1) in enumerate(regions):
            dx = max(x0 - cx, 0, cx - x1)
            dy = max(y0 - cy, 0, cy - y1)
            d = dx * dx + dy * dy
            if best_d is None or d < best_d:
                best, best_d = k, d
                if d == 0:
                    break
        buckets[best].append(it)
    sentences: list[dict] = []
    for b in buckets:
        if b:
            sentences.extend(group_ocr_lines_into_sentences(b, rtl=rtl))
    return sentences


def group_page_by_panels(items: list[dict], raw: bytes, rtl: bool) -> list[dict]:
    """بديل group_ocr_lines_into_sentences للمانهوا المقصوصة لمربعات. مراحل بالترتيب، وتتوقف عند أول مرحلة
    تُنتج ≥ 2 مربعات/مجموعات:
      1) فواصل فارغة بين المربعات (الحالة الشائعة).
      2) حدود مرسومة (خطوط داكنة طويلة) — للمربعات المتلاصقة أو الرسم الممتد بلا فواصل فارغة.
      3) XY-cut على صناديق النص نفسها بفجوات متكيّفة مع ارتفاع السطر (ليست نسبة ثابتة من الصفحة).
      4) صفحة واحدة: أسطر بالأعلى→الأسفل وداخل الصف يسار→يمين (أو العكس لـrtl).
    كل مجموعة تُجمَّع فقاعاتها على حدة فلا تندمج فقاعات مربعين مختلفين. أي فشل ← الرجوع للترتيب الطولي."""
    global _PANEL_FALLBACK_WARNED, _LAST_ORDER_METHOD
    if not items:
        _LAST_ORDER_METHOD = "empty"
        return []
    method = "single"
    try:
        sentences = None
        for mode in ("gutter", "line"):
            regions, up = _detect_panel_regions(raw, rtl, mode)
            if len(regions) >= 2:
                sentences, method = _assign_and_group(items, regions, up, rtl), f"{mode}:{len(regions)}"
                break
        if sentences is None:
            heights = sorted(max(_bbox_bottom(i["bbox"]) - _bbox_top(i["bbox"]), 1.0) for i in items)
            med_h = heights[len(heights) // 2]
            groups = _xy_cut_items(items, rtl, min_gap_y=max(12.0, 1.3 * med_h), min_gap_x=max(12.0, 1.5 * med_h))
            if len(groups) >= 2:
                sentences, method = [], f"boxes:{len(groups)}"
                for g in groups:
                    sentences.extend(group_ocr_lines_into_sentences(g, rtl=rtl))
            else:
                sentences = group_ocr_lines_into_sentences(items, rtl=rtl)
        print(f"    🧩 ترتيب المربعات: {method}")
        _LAST_ORDER_METHOD = method
        return sentences
    except Exception as e:
        if not _PANEL_FALLBACK_WARNED:
            _PANEL_FALLBACK_WARNED = True
            print(f"  ⚠️ تعذّر ترتيب المربعات ({type(e).__name__}: {e}) — الرجوع للترتيب الطولي")
        _LAST_ORDER_METHOD = "fallback-error"
        return group_ocr_lines_into_sentences(items)

def format_ocr_page_text(page_num: int, sentences: list[dict]) -> str:
    """نفس بنية ملف الترجمة النموذجي المرجعي: 'Page NNN' ثم 'NNN-M. <text>'.
    [مُعدَّل] لا وسم [sfx?] — بنود sfx مُستبعَدة بالكامل قبل وصول sentences
    هنا (راجع _filter_sfx_sentences، تُستدعى بعد التجميع مباشرة في
    _ocr_handle_page)، فالترقيم المتسلسل هنا تلقائيًا بلا فجوات."""
    lines = [f"Page {page_num:03d}"]
    idx = 0
    for s in sentences:
        idx += 1
        lines.append(f"{page_num:03d}-{idx}. {s['text']}")
    return "\n".join(lines)


def _renumber_pages_sequentially(page_json: list[dict]) -> tuple[list[dict], list[str]]:
    """[جديد — إصلاح تطابق ترقيم الصفحات مع قارئ التطبيق] يُعيد ترقيم
    page_json تسلسليًا (1..N) حسب ترتيب "page" الأصلي تصاعديًا، متجاهلاً أي
    فجوات ناتجة عن صفحات فشل تحميلها/معالجتها نهائيًا. هذا مطابق تمامًا
    لكيفية بناء manifest.json لمصفوفة "images" الفعلية (merge_manifest_dict
    بـcompress_chapters.py: sorted(image_paths)، ترتيب فقط لا أرقام أصلية،
    فأي صورة فشلت تختفي من المصفوفة بلا أي فجوة تبقى فيها) — القارئ يعرض
    الصورة رقم N بالمصفوفة كـ"الصفحة N" بصرف النظر عن رقمها الأصلي بالفصل.
    [معرّف الصورة الثابت] يُحفَظ الرقم التسلسلي الأصلي بحقل "image_id" (= رقم اسم ملف
    الصورة المضغوطة، مثل 020.webp) فيبقى ثابتًا رغم إعادة الترقيم، ويستعمله القارئ لربط
    الترجمة بصورتها مباشرةً لا بالترتيب. "page" يبقى الترقيم التسلسلي للعرض كما كان.
    قبل هذا الإصلاح: لو فشلت الصورة رقم 2 من أصل 5، page_json كان يحتفظ
    بالأرقام الأصلية 1,3,4,5 بينما القارئ يعرضها 1,2,3,4 — طلب ترجمة "الصفحة
    2" بالقارئ (=الصورة الأصلية 3) لا يجد تطابقًا لأن ملف الترجمة يُسمّيها
    "الصفحة 3". يُستدعى دومًا (لا فقط عند وجود فشل فعلي) كخطوة تطبيع أخيرة
    قبل إرجاع نتيجة أي فصل، بكل مسارات المعالجة الثلاث (browser/HTTP لوضع
    استخراج_نص، ومسار الإنتاج الكامل) — بلا فشل أصلًا يبقى الترقيم 1..N كما
    هو تمامًا (تطبيع بلا أثر فعلي، لا حاجة لفرع شرطي منفصل)."""
    page_json_sorted = sorted(page_json, key=lambda pj: pj["page"])
    renumbered = [
        {"page": new_num, "image_id": pj.get("image_id", pj["page"]), "sentences": pj["sentences"],
         **({"order_method": pj["order_method"]} if pj.get("order_method") else {})}
        for new_num, pj in enumerate(page_json_sorted, start=1)
    ]
    page_texts = [format_ocr_page_text(pj["page"], pj["sentences"]) for pj in renumbered]
    return renumbered, page_texts


async def _ocr_handle_page(
    label: str,
    page_num: int,
    raw: bytes | None,
    reason: str | None,
    total_pages,
    page_texts: list,
    page_json: list,
    pages_since_rebuild: int,
    saved_image_paths: list | None = None,
    chapter_dir: Path | None = None,
    size_stats: dict | None = None,
    defer_store: dict | None = None,
) -> int:
    """[جديد — بند (1)] معالجة OCR لصفحة واحدة جاهزة (raw bytes مُنزَّلة
    مسبقًا)، مُستخرَجة كدالة مشتركة يستدعيها كل من مسار HTTP متعدد الفصول
    (_ocr_http_consumer) ومسار المتصفح أحادي الفصل (ocr_process_chapter) —
    نفس منطق المعالجة والتشخيص واحد فقط، لا نسختان منفصلتان قد تنحرفان.
    يُستدعى دومًا بترتيب page_num الصحيح تصاعديًا (يضمنه كل من المنتِج
    الواحد لكل فصل ونظام FIFO للطابور)، فـpage_texts.append/page_json.append
    تبقيان بالترتيب الصحيح بلا حاجة لفرز لاحق. pages_since_rebuild يُمرَّر
    ذهابًا وإيابًا صراحةً (بدل متغير عمومي) — بمسار HTTP يُمرَّره المستدعي
    كعدّاد **عام لكل التشغيلة** (لا لكل فصل) لأن إعادة البناء الوقائي [بند
    3] مرتبطة بتراكم الذاكرة الأصلية لمحرك OCR نفسه (خيط واحد مشترك بين كل
    الفصول الآن)، لا بحدود فصل بعينه — تغيير مقصود عن السلوك الأصلي (كان
    يُصفَّر كل فصل جديد) أصبح غير متماسك بعد أن صار الاستهلاك متداخلًا بين
    عدة فصول.

    [جديد — وضع الإنتاج الكامل] saved_image_paths/chapter_dir اختياريان
    (افتراضيًا None): لو مُمرَّرَين، تُضغَط نفس raw (بعد محاولة OCR عليها،
    نجحت أو فشلت — فشل استخراج النص لا يعني فشل الصورة نفسها ولا العكس؛
    عزل تام) وتُحفَظ بنفس تسمية process_chapter الفعلية بالضبط
    ({page_num:03d}.{IMG_FORMAT})، فيُستخدَم جلب واحد للمسارين معًا بدل
    جلب مستقل لكل من OCR والضغط. المستدعيان الحاليان (_ocr_http_consumer
    وocr_process_chapter) لا يمرّران هذين الوسيطين إطلاقًا — سلوكهما
    الحالي بلا أي تغيير حرفيًا."""
    if not raw:
        print(f"  ⚠️ فشل تحميل {label} صفحة {page_num}: {reason}")
        return pages_since_rebuild

    rss_before = _current_rss_mb()
    need_compress = chapter_dir is not None and saved_image_paths is not None

    order_info: dict = {"m": ""}

    async def _do_ocr():
        items = await _run_on_ocr_thread(ocr_extract_english_sync, raw, page_num)
        if OCR_PAGE_LAYOUT == "webtoon":
            sentences = group_ocr_lines_into_sentences(items)
            order_info["m"] = "webtoon"
        else:
            sentences = group_page_by_panels(items, raw, rtl=(OCR_PAGE_LAYOUT == "paged_rtl"))
            order_info["m"] = _LAST_ORDER_METHOD
        # [مُعدَّل] استبعاد بنود sfx بعد التجميع (على نص البند المُدمَج
        # كاملًا) — لا قبل التجميع، كي لا تُسقَط كلمة قصيرة حقيقية قبل أن
        # تندمج مع بقية جملتها. راجع _filter_sfx_sentences.
        hs = sorted(max(_bbox_bottom(i["bbox"]) - _bbox_top(i["bbox"]), 1.0) for i in items) if items else []
        med_h = hs[len(hs) // 2] if hs else 0.0
        return await asyncio.to_thread(_filter_sfx_sentences, sentences, raw, med_h)

    # [جديد — أداء، وضع الإنتاج الكامل] OCR والضغط تحويلان مستقلّان تمامًا
    # على نفس raw — لا اعتماد لأحدهما على الآخر. قبل هذا التعديل كانا
    # يُنفَّذان بالتتابع (OCR ثم الضغط) على حلقة asyncio الحدثية نفسها،
    # وcompress_image لم تكن حتى مُفرَّغة لخيط منفصل (نداء متزامن مباشر
    # يُجمِّد الحلقة الحدثية بالكامل أثناء تنفيذه — بعكس OCR المُموضَع بشكل
    # صحيح أصلًا عبر _run_on_ocr_thread). asyncio.gather هنا يشغّلهما
    # بالتوازي الفعلي على خيطين مختلفين (OCR على ThreadPoolExecutor مخصَّص
    # بعامل واحد لسلامة محرك Paddle، الضغط على executor افتراضي عبر
    # asyncio.to_thread) بدل تسلسلهما — يقتصّ فعليًا من زمن كل صفحة بمسار
    # إنتاج_كامل تحديدًا (المسار الوحيد الذي يستدعي الاثنين معًا لكل صفحة؛
    # need_compress=False بباقي المسارات فتعمل تمامًا كما كانت، بلا gather
    # زائد). return_exceptions=True يحافظ على نفس عزل الأخطاء الأصلي (فشل
    # أحدهما لا يوقف الآخر ولا يصعد استثناءً للمستدعي).
    # [توحيد مقياس العرض] defer_store مُمرَّر ⇒ يُؤجَّل الضغط (تُحفظ raw على القرص المرحلي) حتى تُعرف عروض كل صفحات
    # الفصل فتُحشى الأضيق لعرض مرجعي مشترك — راجع _compress_deferred_pages. OCR لا يتأثر (يعمل على raw الأصلية).
    defer_compress = need_compress and defer_store is not None
    if defer_compress:
        try:
            ocr_result = await _do_ocr()
        except Exception as e:
            ocr_result = e
        compress_result = None
        try:
            spill_dir = defer_store["dir"]
            spill_dir.mkdir(parents=True, exist_ok=True)
            spill_path = spill_dir / f"{page_num:03d}.bin"
            spill_path.write_bytes(raw)
            defer_store["pages"][page_num] = spill_path
        except Exception as e:
            print(f"  ⚠️ فشل تأجيل ضغط {label} صفحة {page_num}: {e}")
    elif need_compress:
        ocr_result, compress_result = await asyncio.gather(
            _do_ocr(),
            asyncio.to_thread(compress_image, raw, MAX_WIDTH, QUALITY, IMG_FORMAT),
            return_exceptions=True,
        )
    else:
        try:
            ocr_result = await _do_ocr()
        except Exception as e:
            ocr_result = e
        compress_result = None

    if isinstance(ocr_result, Exception):
        rss_after = _current_rss_mb()
        rss_note = f" | RSS عند الفشل: {rss_after:.0f}MB" if rss_after is not None else ""
        print(f"  ⚠️ فشل OCR لـ{label} صفحة {page_num}: {ocr_result}{rss_note}")
    else:
        sentences, sfx_dropped = ocr_result
        page_texts.append(format_ocr_page_text(page_num, sentences))
        page_json.append({"page": page_num, "image_id": page_num, "sentences": sentences, "order_method": order_info["m"]})
        rss_after = _current_rss_mb()
        rss_note = (
            f" | RSS: {rss_before:.0f}→{rss_after:.0f}MB (Δ{rss_after - rss_before:+.0f})"
            if rss_before is not None and rss_after is not None else ""
        )
        print(f"  ✅ {label} صفحة {page_num}/{total_pages} — {len(sentences)} بند نص ({sfx_dropped} مُستبعَد [sfx]){rss_note}")

    if need_compress and not defer_compress:
        if isinstance(compress_result, Exception):
            print(f"  ⚠️ فشل ضغط {label} صفحة {page_num}: {compress_result}")
        else:
            try:
                chapter_dir.mkdir(parents=True, exist_ok=True)
                filename = f"{page_num:03d}.{IMG_FORMAT}"
                (chapter_dir / filename).write_bytes(compress_result)
                saved_image_paths.append(str((chapter_dir / filename).relative_to(OUTPUT_DIR)))
                if size_stats is not None:
                    size_stats[page_num] = (len(raw), len(compress_result))
                print(f"  🗜️ {label} ضغط صفحة {page_num}/{total_pages} ({len(compress_result)} بايت)")
            except Exception as e:
                print(f"  ⚠️ فشل حفظ الصورة المضغوطة لـ{label} صفحة {page_num}: {e}")

    # [بند 3] إعادة بناء وقائية دورية — تحرّر أي تراكم ذاكرة أصلية متبقٍ
    # بصرف النظر عن نجاح/فشل الصفحة الحالية، فتُحتسَب الصفحات الفاشلة أيضًا
    # ضمن العداد (نفس تكلفة الاستدعاء على المحرك).
    pages_since_rebuild += 1
    if pages_since_rebuild >= OCR_ENGINE_REBUILD_EVERY_N_PAGES:
        print(
            f"  🔄 [OCR وقائي] إعادة بناء محرك PaddleOCR بعد "
            f"{pages_since_rebuild} صفحة (تحرير ذاكرة أصلية دوري، بند 3)"
        )
        await _run_on_ocr_thread(
            _reinit_paddleocr_engine, not _PADDLEOCR_MKLDNN_FALLBACK_DONE
        )
        pages_since_rebuild = 0
    return pages_since_rebuild


async def _compress_deferred_pages(label: str, defer_store: dict, chapter_dir: Path,
                                   saved_image_paths: list, size_stats: dict, total_pages) -> None:
    """[توحيد مقياس العرض — وضع الإنتاج الكامل] بعد اكتمال تنزيل+OCR كل صفحات الفصل: تُقرأ عروض الأصول المؤجَّلة،
    يُحدَّد عرض مرجعي مشترك، ثم تُضغط كل صفحة مع حشو الأضيق بلون خلفيتها (نفس منطق وضع «إنتاج»). الأصول مخزَّنة على
    القرص لا الذاكرة، وتُقرأ عند دور ضغطها فقط. تُسجَّل أحجام قبل/بعد في size_stats."""
    pages = dict(defer_store["pages"])
    if not pages:
        return
    widths = {n: _image_width_only(pth.read_bytes()) for n, pth in pages.items()}
    ref_w = _reference_width(list(widths.values()))
    distinct = sorted(set(w for w in widths.values() if w > 0))
    if len(distinct) > 1:
        print(f"  📐 {label} عروض أصلية مختلفة بين الصفحات {distinct[:8]} — توحيد المقياس على عرض مرجعي {ref_w}px بحشو الهوامش")
    else:
        print(f"  📐 {label} عروض الصفحات متطابقة ({ref_w}px) — لا حاجة للتوحيد")
    sem = asyncio.Semaphore(max(1, min(8, os.cpu_count() or 2)))

    async def _one(n: int, pth: Path) -> None:
        async with sem:
            try:
                raw = pth.read_bytes()
                out = await asyncio.to_thread(compress_image, raw, MAX_WIDTH, QUALITY, IMG_FORMAT, ref_w)
                chapter_dir.mkdir(parents=True, exist_ok=True)
                filename = f"{n:03d}.{IMG_FORMAT}"
                (chapter_dir / filename).write_bytes(out)
                saved_image_paths.append(str((chapter_dir / filename).relative_to(OUTPUT_DIR)))
                size_stats[n] = (len(raw), len(out))
                print(f"  🗜️ {label} ضغط صفحة {n}/{total_pages} ({len(out)} بايت)")
            except Exception as e:
                print(f"  ⚠️ فشل ضغط {label} صفحة {n}: {e}")
            finally:
                try:
                    pth.unlink()
                except OSError:
                    pass

    await asyncio.gather(*[_one(n, pth) for n, pth in sorted(pages.items())])


async def ocr_process_chapter(browser, chapter_url: str, index: int, total: int, profile: dict) -> dict | None:
    """مرآة لـprocess_chapter لكن بدل compress_image+حفظ صورة: OCR على raw
    مباشرة (أبدًا على نسخة مضغوطة). يعيد استخدام get_chapter_images كاملة —
    نفس بروفايل الموقع ونفس منطق إعادة المحاولة المستخدم بالإنتاج الفعلي.
    [جديد — بند (1)، مسار المتصفح] يُستخدَم فقط عندما fetch_mode != "http"
    (المتصفح يبقى تسلسليًا بين الفصول — يطابق قيد process_chapter بمسار
    الإنتاج نفسه لهذا المسار، لا Semaphore/gather هناك أيضًا لمعالجة
    الفصول بالمتصفح). لكن **داخل** الفصل الواحد: منتِج يُنزِّل الصفحات
    بالتتابع (يحترم IMG_FETCH_DELAY_MS كما كان) بينما مستهلك مستقل (على
    خيط asyncio نفسه، لا خيط OS إضافي) يستهلك عبر asyncio.Queue — بينما
    المستهلك ينتظر predict() على خيط OCR المخصَّص، المنتِج يواصل تحميل
    الصفحة التالية على حلقة asyncio الرئيسية، فيتداخل زمن الشبكة مع زمن
    OCR بدل انتظار تسلسلي صرف."""
    print(f"[{index}/{total}] 🔤 تجربة OCR: {chapter_url} — بروفايل: {profile['label']}")

    context, image_urls, fail_reason, title = await get_chapter_images(browser, chapter_url, profile)

    if not image_urls:
        print(f"  ❌ {fail_reason or 'لم يُعثر على صور في هذا الفصل'}")
        return None

    manga_id, chapter_num = manga_slug_from_url(chapter_url)
    fetch_mode = profile.get("fetch_mode", "browser")

    async def download(img_url: str):
        if fetch_mode == "http":
            return await fetch_image_bytes_http(img_url, chapter_url)
        return await fetch_image_bytes(context, img_url, chapter_url)

    page_texts: list[str] = []
    page_json: list[dict] = []
    total_pages = len(image_urls)
    label = f"[{index}/{total}]"

    queue: asyncio.Queue = asyncio.Queue(maxsize=OCR_DOWNLOAD_QUEUE_SIZE)

    async def producer():
        for i, img_url in enumerate(image_urls, start=1):
            raw, reason = await download(img_url)
            await queue.put((i, raw, reason))
            await asyncio.sleep(IMG_FETCH_DELAY_MS / 1000)

    async def consumer():
        pages_since_rebuild = 0
        for _ in range(total_pages):
            i, raw, reason = await queue.get()
            pages_since_rebuild = await _ocr_handle_page(
                label, i, raw, reason, total_pages, page_texts, page_json, pages_since_rebuild,
            )

    producer_task = asyncio.create_task(producer())
    await consumer()
    # المستهلك استهلك بالضبط total_pages عنصر، فالمنتِج انتهى فعليًا هنا —
    # هذا await لا ينتظر عمليًا، فقط يُعيد رفع أي استثناء غير متوقَّع من
    # المنتِج (مثلًا تحميل صورة رمى استثناءً لم يُلتقَط داخل download نفسه)
    # بدل ابتلاعه صامتًا بمهمة خلفية منسية.
    await producer_task

    if context:
        await context.close()

    if not page_texts:
        return None

    page_json, page_texts = _renumber_pages_sequentially(page_json)

    return {
        "manga_id": manga_id,
        "chapter_num": chapter_num,
        "source_url": chapter_url,
        "chapter_slug": f"{manga_id}__ch-{chapter_num}",
        "manga_title": title,
        "page_layout": OCR_PAGE_LAYOUT,
        "text": "\n\n".join(page_texts),
        "pages": page_json,
    }


async def process_chapter_full_production(browser, chapter_url: str, index: int, total: int, profile: dict) -> dict | None:
    """[جديد — وضع الإنتاج الكامل] مطابقة لـocr_process_chapter تمامًا (نفس
    get_chapter_images، نفس منتِج/مستهلك متداخل)، مع فرق جوهري واحد: نفس
    raw المُستخدَمة بـOCR تُمرَّر أيضًا لـ_ocr_handle_page لتُضغَط وتُحفَظ
    (chapter_dir/saved_image_paths) — جلب واحد فقط لكل صورة يُغذّي المسارين
    معًا، بدل نداء get_chapter_images/fetch_image_bytes مرتين منفصلتين لكل
    فصل (مرة بمسار الإنتاج ومرة بمسار OCR) كما كان الحال قبل هذا الوضع.
    مسار المتصفح والـHTTP معًا مدعومان (download() أدناه تفرّع فعليًا بين
    الاثنين، مطابقةً تمامًا لنفس فرع process_chapter الأصلية) — راجع
    run_full_production_mode لتفاصيل الإصلاح الذي رفع القيد السابق على
    بروفايلات HTTP. صفحات فشل تحميلها بالمرور الأول تُعاد محاولتها مرة أخيرة واحدة بعد اكتمال البقية — راجع
    تفصيل الآلية وسبب إعادة ترتيب page_texts/page_json/saved_image_paths
    بعدها داخل الدالة."""
    print(f"[{index}/{total}] 🏭 إنتاج كامل (ضغط+OCR+ترجمة): {chapter_url} — بروفايل: {profile['label']}")

    context, image_urls, fail_reason, title = await get_chapter_images(browser, chapter_url, profile)

    if not image_urls:
        print(f"  ❌ {fail_reason or 'لم يُعثر على صور في هذا الفصل'}")
        return None

    manga_id, chapter_num = manga_slug_from_url(chapter_url)
    fetch_mode = profile.get("fetch_mode", "browser")
    chapter_dir = OUTPUT_DIR / manga_id / f"ch-{chapter_num}"

    async def download(img_url: str):
        if fetch_mode == "http":
            return await fetch_image_bytes_http(img_url, chapter_url)
        return await fetch_image_bytes(context, img_url, chapter_url)

    page_texts: list[str] = []
    page_json: list[dict] = []
    saved_image_paths: list[str] = []
    size_stats: dict[int, tuple[int, int]] = {}   # رقم الصفحة -> (حجم الأصل، حجم الناتج) بالبايت — لملخّص حجم الفصل
    defer_store: dict | None = (
        {"dir": Path(tempfile.mkdtemp(prefix=".fp-raw-")), "pages": {}} if NORMALIZE_WIDTH else None
    )
    total_pages = len(image_urls)
    label = f"[{index}/{total}]"

    queue: asyncio.Queue = asyncio.Queue(maxsize=OCR_DOWNLOAD_QUEUE_SIZE)
    # [جديد — إعادة محاولة الصور الفاشلة] بعكس النسخة السابقة (غياب صامت
    # نهائي لنص+صورة الصفحة معًا لأي فشل تحميل عابر) — نفس فلسفة
    # process_chapter الأصلية تمامًا (محاولة أخيرة واحدة بعد اكتمال كل
    # الصفحات الأخرى، لا تكرار لا نهائي)، مُكيَّفة هنا لإعادة تغذية OCR+
    # الضغط معًا عبر _ocr_handle_page نفسها بدل تكرار منطق حفظ منفصل.
    failed_indices: list[int] = []
    icon_skipped: list[int] = []

    async def producer():
        for i, img_url in enumerate(image_urls, start=1):
            raw, reason = await download(img_url)
            await queue.put((i, raw, reason))
            await asyncio.sleep(IMG_FETCH_DELAY_MS / 1000)

    async def consumer() -> int:
        pages_since_rebuild = 0
        for _ in range(total_pages):
            i, raw, reason = await queue.get()
            if not raw and reason and _ICON_MARK in reason:
                icon_skipped.append(i)   # أيقونة/شعار جانبي صغير — ليست صفحة، تُتخطّى بلا فشل ولا إعادة محاولة
                continue
            if not raw:
                failed_indices.append(i)
                print(f"  ⚠️ {label} صفحة {i}/{total_pages}: فشل التحميل ({reason}) — ستُعاد المحاولة لاحقًا")
                continue
            pages_since_rebuild = await _ocr_handle_page(
                label, i, raw, reason, total_pages, page_texts, page_json, pages_since_rebuild,
                saved_image_paths=saved_image_paths, chapter_dir=chapter_dir,
                size_stats=size_stats, defer_store=defer_store,
            )
        return pages_since_rebuild

    producer_task = asyncio.create_task(producer())
    pages_since_rebuild = await consumer()
    await producer_task
    if icon_skipped:
        print(f"  🧹 {label} تُخطّيت {len(icon_skipped)} صورة صغيرة (أيقونات/شعارات جانبية، ليست صفحات): {sorted(icon_skipped)}")

    if failed_indices:
        print(f"  🔁 {label} إعادة محاولة نهائية لـ {len(failed_indices)} صفحة فشل تحميلها...")
        still_failed: list[int] = []
        for i in failed_indices:
            img_url = image_urls[i - 1]
            raw, reason = await download(img_url)
            if raw:
                pages_since_rebuild = await _ocr_handle_page(
                    f"{label} (إعادة محاولة)", i, raw, reason, total_pages, page_texts, page_json,
                    pages_since_rebuild, saved_image_paths=saved_image_paths, chapter_dir=chapter_dir,
                    size_stats=size_stats, defer_store=defer_store,
                )
            else:
                print(f"  ❌ {label} صفحة {i}/{total_pages}: تعذّر تحميلها نهائيًا حتى بعد إعادة المحاولة: {reason}")
                still_failed.append(i)
            await asyncio.sleep(IMG_FETCH_DELAY_MS / 1000)
        if still_failed:
            print(f"  ❌ {label} {len(still_failed)} صفحة غابت نهائيًا (نص+صورة معًا): {still_failed}")

        # [حرج] المحاولات الناجحة أعلاه أُضيفت بنهاية page_texts/page_json
        # (ترتيب اكتمال الاستدعاء، لا ترتيب رقم الصفحة) — بعكس المسار
        # الطبيعي بالطابور الذي يضمن الترتيب الصحيح ضمنيًا. saved_image_paths
        # تُرتَّب أبجديًا — كافٍ هنا لأن اسم الملف مبطَّن بأصفار لثلاث خانات
        # ({page_num:03d}) بنفس مجلد الفصل لكل الصفحات، فالترتيب الأبجدي
        # يطابق الرقمي تمامًا — ترتيبها يُحدِّد فعليًا ترتيب قراءة الصفحات
        # المعروض لاحقًا بـmanifest.json (راجع merge_manifest_dict)، فليس
        # تجميليًا فقط. [مُعاد الترتيب أدناه — لم يعد الفرز/إعادة البناء
        # يحدثان هنا تحديدًا: نُقلا لخطوة _renumber_pages_sequentially
        # الموحَّدة أسفل الدالة، تُطبَّق دومًا بصرف النظر عن وجود فشل من
        # عدمه — راجع تبريرها الكامل بترويستها.]
        saved_image_paths.sort()

    if context:
        await context.close()

    if defer_store is not None:
        try:
            await _compress_deferred_pages(label, defer_store, chapter_dir, saved_image_paths, size_stats, total_pages)
            saved_image_paths.sort()
        finally:
            try:
                for leftover in defer_store["dir"].glob("*"):
                    leftover.unlink()
                defer_store["dir"].rmdir()
            except OSError:
                pass

    if not saved_image_paths and not page_texts:
        return None

    page_json, page_texts = _renumber_pages_sequentially(page_json)

    # حجم الفصل قبل/بعد الضغط — يقرؤه merge_manifest_dict (originalBytes/compressedBytes) ويعرضه التطبيق، كوضع «إنتاج»
    original_bytes = sum(o for o, _c in size_stats.values())
    compressed_bytes = sum(c for _o, c in size_stats.values())
    if original_bytes:
        saving = 100 * (1 - compressed_bytes / original_bytes)
        print(f"  📦 {label} حجم الفصل: {original_bytes/1048576:.2f}م.ب ← {compressed_bytes/1048576:.2f}م.ب (توفير {saving:.0f}%)")

    return {
        "original_bytes": original_bytes,
        "compressed_bytes": compressed_bytes,
        "manga_id": manga_id,
        "chapter_num": chapter_num,
        "source_url": chapter_url,
        "chapter_slug": f"{manga_id}__ch-{chapter_num}",
        "manga_title": title,
        "page_layout": OCR_PAGE_LAYOUT,
        **({"source_lang": "ko"} if OCR_SOURCE_LANG == "ko" else {}),
        "text": "\n\n".join(page_texts),
        "pages": page_json,
        "image_paths": saved_image_paths,
    }


async def _ocr_http_chapter_producer(
    sem: asyncio.Semaphore, queue: asyncio.Queue, index: int, url: str, total: int, profile: dict,
    stop_event: asyncio.Event,
) -> None:
    """[جديد — بند (1)، مسار HTTP] منتِج واحد لكل فصل، مقيَّد بـHTTP_CONCURRENCY
    عبر sem (نفس نمط process_chapter بمسار الإنتاج الرئيسي — راجع
    asyncio.Semaphore(HTTP_CONCURRENCY) هناك). يجلب قائمة صور الفصل أولًا،
    ثم يُنزِّل صفحاته بالتتابع (يحترم IMG_FETCH_DELAY_MS كسابقًا) ويدفع كل
    صفحة جاهزة فورًا لطابور OCR المشترك بدل انتظار استهلاكها — عدة منتِجين
    (حتى HTTP_CONCURRENCY فصل) يعملون بالتوازي فعليًا على حلقة asyncio
    الواحدة. get_chapter_images بمسار HTTP لا تُرجع context أبدًا (مؤكَّد من
    كود compress_chapters.py — يُعيد None صراحة لهذا المسار)، فلا حاجة
    لإغلاقه هنا خلافًا لمسار المتصفح.

    [جديد — بند (3)] stop_event يُضبَط من المستهلك عند تجاوز OCR_MAX_RSS_MB.
    لا إلغاء لأي منتِج بدأ التنزيل فعلًا (يكمل فصله الجاري بأمان كسابقًا)؛
    الفحص هنا فقط يمنع منتِجًا لم يبدأ بعد (لا يزال ينتظر sem أو بدأ للتو)
    من بدء تنزيل فصل *جديد* بعد نقطة التوقف — رسالة SKIPPED تُعلم المستهلك
    بأن هذا الفصل لم يُعالَج إطلاقًا فيُضاف لقائمة remaining_urls.txt، لا
    لقائمة الفصول الفاشلة (ERROR) التي لا تُعاد تلقائيًا."""
    async with sem:
        if stop_event.is_set():
            await queue.put(("SKIPPED", index, None, None))
            return
        try:
            _context, image_urls, fail_reason, title = await get_chapter_images(None, url, profile)
        except Exception as e:
            print(f"[{index}/{total}] ❌ خطأ غير متوقع أثناء جلب صور الفصل: {e}")
            await queue.put(("ERROR", index, None, None))
            return

        if not image_urls:
            print(f"[{index}/{total}] ❌ {fail_reason or 'لم يُعثر على صور في هذا الفصل'}")
            await queue.put(("ERROR", index, None, None))
            return

        manga_id, chapter_num = manga_slug_from_url(url)
        print(f"[{index}/{total}] 🔤 تجربة OCR: {url} — بروفايل: {profile['label']} ({len(image_urls)} صفحة)")

        for i, img_url in enumerate(image_urls, start=1):
            raw, reason = await fetch_image_bytes_http(img_url, url)
            await queue.put(("PAGE", index, i, (raw, reason)))
            await asyncio.sleep(IMG_FETCH_DELAY_MS / 1000)

        await queue.put(("DONE", index, len(image_urls), {
            "manga_id": manga_id,
            "chapter_num": chapter_num,
            "source_url": url,
            "chapter_slug": f"{manga_id}__ch-{chapter_num}",
            "manga_title": title,
            "page_layout": OCR_PAGE_LAYOUT,
        }))


async def _ocr_http_consumer(
    queue: asyncio.Queue, total_chapters: int, chapter_urls: list[str],
    ocr_dir: "Path", stop_event: asyncio.Event, failed_translations: list[dict],
) -> tuple[list["Path"], list[str], int, list[dict]]:
    """[جديد — بند (1)، مسار HTTP] المستهلك الوحيد المشترك بين كل الفصول —
    يسحب أي عنصر جاهز فور توفره بصرف النظر عن الفصل الذي جاء منه، ويُشغِّل
    OCR حصرًا على خيط PaddleOCR المخصَّص (_run_on_ocr_thread، بلا تغيير على
    إصلاح أمان الخيوط). بينما هذا الاستدعاء ينتظر predict() على الخيط
    المخصَّص، منتِجو الفصول الأخرى (حتى HTTP_CONCURRENCY بالتوازي) يواصلون
    التحميل على حلقة asyncio الرئيسية — زمن الشبكة الكلي لكل الفصول يتداخل
    مع زمن OCR بدل أن يُضاف إليه تسلسليًا. ترتيب صفحات كل فصل على حدة
    مضمون رغم التداخل بين الفصول: كل منتِج فصل يدفع صفحاته للطابور المشترك
    بترتيب تصاعدي، وطابور FIFO يحافظ على الترتيب النسبي لعناصر أي مصدر
    واحد حتى مع تداخل مصادر أخرى بينها. ينتهي بالضبط عندما يصل
    DONE/ERROR/SKIPPED من كل فصل — وبما أن كل منتِج يدفع واحدة من هذه
    الإشارات الثلاث دومًا كإشارة ختامية وحيدة، وصولها لآخر فصل متبقٍ يعني
    حتمًا انتهاء كل مصادره فعليًا قبلها.

    [جديد — بند (3)] كتابة/دفع Git يحدثان هنا فورًا عند اكتمال كل فصل (لا
    تجميع بالنهاية كسابقًا) — شرط لازم لضمان "حفظ ما أُنجز" فعليًا لو
    تعطّلت العملية بكود 75 (تجاوز RSS) أو حتى بانقطاع غير متوقَّع. بعد كل
    اكتمال (نجاحًا DONE أو فشلًا ERROR — كلاهما "انتهاء محاولة" يُحتسَب
    لفحص RSS، بعكس SKIPPED التي لم تُعالَج إطلاقًا) تُفحَص RSS الحالية،
    ولو تجاوزت OCR_MAX_RSS_MB يُضبَط stop_event (يمنع المنتِجين من بدء
    فصول جديدة — راجع _ocr_http_chapter_producer) بلا إلغاء أي فصل جارٍ
    فعلًا. يُعيد (files_written, skipped_urls, success_count, succeeded_meta)
    — succeeded_meta قائمة {index, manga_id, chapter_num, manga_title} لكل
    فصل نجح، بترتيب اكتمال حر (لا ترتيب دخول القائمة الأصلية، لأن مسار
    HTTP متوازٍ)، لكن كل عنصر معه index الأصلي بقائمة chapter_urls —
    يُستخدَم لاحقًا بـrun_ocr_experiment_mode لتحديد "أول مانهوا" بالترتيب
    الصحيح عند تسمية أرشيف zip، لا بترتيب انتهاء المعالجة. لا حاجة لقائمة
    نتائج كاملة بالذاكرة بعد الآن، كل نتيجة نجحت كُتبت/دُفعت فورًا."""
    chapters: dict[int, dict] = {}
    remaining_producers = total_chapters
    pages_since_rebuild = 0  # عدّاد عام للتشغيلة كاملة — راجع تعليق _ocr_handle_page
    files_written: list[Path] = []
    skipped_urls: list[str] = []
    success_count = 0
    succeeded_meta: list[dict] = []

    def acc(idx: int) -> dict:
        return chapters.setdefault(idx, {
            "page_texts": [], "page_json": [], "meta": None, "total_pages": None, "n_done": 0,
        })

    async def finalize_and_push(idx: int, chapter_result: dict | None) -> None:
        nonlocal success_count
        if chapter_result is not None:
            out_dir = ocr_dir / chapter_result["chapter_slug"]
            out_dir.mkdir(parents=True, exist_ok=True)
            txt_path = out_dir / "text_en.txt"
            json_path = out_dir / "text_en.json"
            txt_path.write_text(chapter_result["text"], encoding="utf-8")
            json_path.write_text(
                json.dumps(chapter_result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            files_written.extend([txt_path, json_path])
            # [جديد — ترجمة] نداء واحد لكامل الفصل (راجع تبرير هذا القرار
            # بترويسة translate_to_arabic.py)، قبل الدفع كي تُدفَع ملفات
            # text_ar.* بنفس commit فصل الـOCR الإنجليزي — allowed_paths
            # الحالي (["ocr_experiment"]) يغطيها بلا أي تعديل إضافي.
            files_written.extend(await _translate_chapter_if_enabled(chapter_result, out_dir, failed_translations))
            success_count += 1
            succeeded_meta.append({
                "index": idx,
                "manga_id": chapter_result["manga_id"],
                "chapter_num": chapter_result["chapter_num"],
                "manga_title": chapter_result.get("manga_title", ""),
            })
            if GIT_COMMIT_DIR:
                ok, msg = await asyncio.to_thread(
                    _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
                    f"OCR: {chapter_result['manga_id']} - الفصل {chapter_result['chapter_num']}",
                    ["ocr_experiment"],
                )
                print(f"  {'✅' if ok else '⚠️'} دفع فصل OCR: {msg}")
        # [بند 3] فحص RSS بعد كل محاولة فصل تكتمل فعليًا (نجاحًا أو فشلًا)
        if not stop_event.is_set():
            rss = _current_rss_mb()
            if rss is not None and rss >= OCR_MAX_RSS_MB:
                stop_event.set()
                print(
                    f"🚨 [بند 3] RSS الحالية ({rss:.0f}MB) تجاوزت OCR_MAX_RSS_MB "
                    f"({OCR_MAX_RSS_MB}MB) — إيقاف قبول فصول جديدة، إنهاء الفصول "
                    "الجارية حاليًا بأمان، ثم خروج بكود 75 لإعادة تشغيل عملية "
                    "Python جديدة على بقية الفصول المتبقية"
                )

    def maybe_finalize(idx: int) -> dict | None:
        c = chapters.get(idx)
        if c is None or c["meta"] is None or c["total_pages"] is None:
            return None
        if c["n_done"] < c["total_pages"]:
            return None
        result = None
        if c["page_texts"]:
            page_json, page_texts = _renumber_pages_sequentially(c["page_json"])
            result = {**c["meta"], "text": "\n\n".join(page_texts), "pages": page_json}
        del chapters[idx]
        return result

    while remaining_producers > 0:
        kind, index, a, b = await queue.get()
        if kind == "SKIPPED":
            remaining_producers -= 1
            skipped_urls.append(chapter_urls[index - 1])
            continue
        if kind == "ERROR":
            remaining_producers -= 1
            await finalize_and_push(index, None)
            continue
        if kind == "DONE":
            c = acc(index)
            c["total_pages"] = a
            c["meta"] = b
            remaining_producers -= 1
            result = maybe_finalize(index)
            await finalize_and_push(index, result)
            continue
        # kind == "PAGE"
        c = acc(index)
        page_num = a
        raw, reason = b
        label = f"فصل#{index}"
        pages_since_rebuild = await _ocr_handle_page(
            label, page_num, raw, reason, c["total_pages"] or "?",
            c["page_texts"], c["page_json"], pages_since_rebuild,
        )
        c["n_done"] += 1
        result = maybe_finalize(index)
        if result is not None:
            await finalize_and_push(index, result)

    return files_written, skipped_urls, success_count, succeeded_meta


def _translation_relpath(out_dir: Path) -> str | None:
    """مسار text_ar.json نسبةً لـOUTPUT_DIR إن وُجد فعليًا، وإلا None."""
    path = out_dir / "text_ar.json"
    return path.relative_to(OUTPUT_DIR).as_posix() if path.is_file() else None


async def _link_translation_in_manifest(chapter_result: dict, out_dir: Path) -> None:
    """للترجمات المتأخرة/المعادة: يضيف رابطها لفصلها الموجود بـmanifest.json ويدفعهما معًا."""
    rel = _translation_relpath(out_dir)
    if not rel:
        return
    try:
        manifest = None
        if GIT_COMMIT_DIR:
            manifest = await asyncio.to_thread(_read_remote_manifest_sync, GIT_COMMIT_DIR, GIT_BRANCH)
        manifest_path = OUTPUT_DIR / "manifest.json"
        if manifest is None and manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entry = (manifest or {}).get("manga", {}).get(chapter_result["manga_id"], {})
        url = f"{CDN_BASE}/{rel}" if CDN_BASE else rel
        num = str(chapter_result["chapter_num"])
        matches = [c for c in entry.get("chapters", []) if str(c.get("num")) == num]
        if matches:
            for c in matches:
                c["translation"] = url
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        if GIT_COMMIT_DIR:
            paths = ["ocr_experiment"] + (["manifest.json"] if matches else [])
            ok, msg = await asyncio.to_thread(
                _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
                f"ربط ترجمة: {chapter_result['manga_id']} - الفصل {num}", paths,
            )
            print(f"  {'✅' if ok else '⚠️'} دفع الترجمة ({num}): {msg}")
    except Exception as e:
        print(f"  ⚠️ تعذّر ربط ترجمة الفصل {chapter_result.get('chapter_num')} بـmanifest.json: {e}")


async def _final_retry_translations(pending: list[dict]) -> tuple[list[dict], list["Path"]]:
    """[مُستخرَجة كدالة مشتركة] نفس آلية إعادة المحاولة الهجينة بالضبط (فشل
    سريع داخل _call_gemini_with_retry بـtranslate_to_arabic.py، ثم انتظار
    GEMINI_FINAL_RETRY_DELAY_SEC، ثم محاولة أخيرة واحدة لكل فصل) — تُستخدَم
    بمسارين: نهاية تشغيلة OCR عادية (run_ocr_experiment_mode أدناه) ووضع
    إعادة الترجمة المستقل (run_retranslate_mode). راجع التبرير الكامل
    (503 "high demand" مؤقَّت بطرف Gemini) بترويسة translate_to_arabic.py.

    pending: قائمة {"chapter_result": dict, "out_dir": Path} — نفس شكل
    failed_translations بالضبط. يُعيد (still_failed, files_written):
    still_failed بنفس الشكل للعناصر التي فشلت حتى بعد هذه المحاولة الأخيرة،
    files_written مسارات text_ar.json/.txt لكل ما نجح هنا فعليًا."""
    if not pending:
        return [], []
    delay = int(os.environ.get("GEMINI_FINAL_RETRY_DELAY_SEC", "45"))
    print(
        f"🔁 [ترجمة] {len(pending)} فصل فشلت ترجمته (غالبًا ازدحام مؤقَّت بطرف "
        "Gemini نفسه — لا خطأ بهذا المشروع ولا بمفتاحك) — انتظار "
        f"{delay}ث ثم محاولة أخيرة واحدة لكل فصل"
    )
    await asyncio.sleep(delay)
    still_failed: list[dict] = []
    files_written: list[Path] = []
    for item in pending:
        cr, od = item["chapter_result"], item["out_dir"]
        # failed_translations=None هنا عمدًا: لا طابور "ثالث" — لو فشلت هذه
        # المحاولة الأخيرة أيضًا، الفصل يُسجَّل مباشرة لدى المستدعي كفشل
        # نهائي، لا حلقة إعادة محاولة تتكرر إلى ما لا نهاية.
        retried_files = await _translate_chapter_if_enabled(cr, od, None)
        if retried_files:
            files_written.extend(retried_files)
            await _link_translation_in_manifest(cr, od)
        else:
            still_failed.append(item)
    if not still_failed:
        print("  ✅ [ترجمة] نجحت المحاولة الأخيرة لكل الفصول التي فشلت")
    return still_failed, files_written


async def run_ocr_experiment_mode(chapter_urls: list[str]) -> None:
    """[مُعدَّلة — بند (3)] الفرق الجوهري عن سابقًا: الكتابة/الدفع لكل فصل
    تحدث فورًا عند اكتماله (داخل _ocr_http_consumer لمسار HTTP، أو مباشرة
    بحلقة مسار المتصفح أدناه) بدل تجميع كل النتائج بالذاكرة والكتابة/الدفع
    مرة واحدة بالنهاية — شرط لازم لضمان عدم فقدان أي فصل أُنجز فعلًا لو
    توقفت هذه العملية (تجاوز RSS أو انقطاع غير متوقَّع). عند تجاوز
    OCR_MAX_RSS_MB: تتوقف هذه الدالة عن بدء فصول جديدة، تُنهي ما تبقى
    بأمان، تكتب remaining_urls.txt بالفصول التي لم تُعالَج إطلاقًا، وتخرج
    بكود 75 (لا استثناء يُرفَع — sys.exit صريح) ليعيد الـworkflow تشغيل
    عملية Python جديدة بهذه القائمة تحديدًا (بلا سقف صريح لعدد الإعادات،
    فقط مهلة الـ240 دقيقة الكلية للتشغيلة — قرار صريح بملف الـworkflow)."""
    print("🔤 المرحلة ١: تجربة استخراج النص الإنجليزي (OCR) — لن يُضغط أو يُحفَظ أي صورة، النتيجة نص+JSON فقط")
    profile = get_profile()
    print(f"⚙️ بروفايل الموقع: {profile['label']} ({SITE_PROFILE})")
    print(f"⚙️ نموذج الكشف (detection): {OCR_DETECTION_MODEL_NAME}")
    print(f"⚙️ [بند 3] حد RSS الأقصى: {OCR_MAX_RSS_MB}MB — يُفحَص بعد اكتمال كل فصل")
    fetch_mode = profile.get("fetch_mode", "browser")

    ocr_dir = OUTPUT_DIR / "ocr_experiment"
    ocr_dir.mkdir(parents=True, exist_ok=True)

    total = len(chapter_urls)
    files_written: list[Path] = []
    skipped_urls: list[str] = []
    success_count = 0
    # [إضافة] {index, manga_id, chapter_num, manga_title} لكل فصل نجح، بترتيب
    # اكتمال حر لكن كل عنصر معه index الأصلي بقائمة chapter_urls — يُستخدَم
    # أدناه لتسمية أرشيف zip بعنوان "أول مانهوا" الصحيح (حسب ترتيب الدخول
    # لا ترتيب انتهاء المعالجة، مهم خصوصًا بمسار HTTP المتوازي).
    succeeded_meta: list[dict] = []
    # [جديد — ترجمة] فصول نجح OCR بها لكن فشلت ترجمتها العربية فعليًا (503
    # "high demand" غالبًا — راجع تبرير كامل بترويسة translate_to_arabic.py
    # وبـ_translate_chapter_if_enabled أعلاه) رغم كون الترجمة مفعّلة وسليمة
    # الإعداد؛ تُعاد محاولتها مرة أخيرة بعد اكتمال كل الفصول الأخرى أدناه.
    failed_translations: list[dict] = []

    try:
        if fetch_mode == "http":
            # [بند 1] منتِجون متعددون (فصول، مقيَّدون بـHTTP_CONCURRENCY —
            # نفس نمط مسار الإنتاج الرئيسي) + مستهلك OCR واحد مشترك، عوضًا
            # عن التسلسل الكامل السابق (فصل، ثم التالي، بلا أي تزامن).
            print("🚀 بروفايل HTTP مباشر — لن يُطلَق متصفح Chromium لهذه التشغيلة")
            print(
                f"⚙️ [بند 1] تحميل حتى {HTTP_CONCURRENCY} فصل بالتوازي، "
                f"مستهلك OCR واحد مشترك (سعة طابور: {OCR_DOWNLOAD_QUEUE_SIZE})"
            )
            stop_event = asyncio.Event()
            queue: asyncio.Queue = asyncio.Queue(maxsize=OCR_DOWNLOAD_QUEUE_SIZE)
            sem = asyncio.Semaphore(HTTP_CONCURRENCY)
            producer_tasks = [
                asyncio.create_task(
                    _ocr_http_chapter_producer(sem, queue, i, url, total, profile, stop_event)
                )
                for i, url in enumerate(chapter_urls, start=1)
            ]
            consumer_task = asyncio.create_task(
                _ocr_http_consumer(queue, total, chapter_urls, ocr_dir, stop_event, failed_translations)
            )
            await asyncio.gather(*producer_tasks)
            files_written, skipped_urls, success_count, succeeded_meta = await consumer_task
        else:
            # [بند 3] مسار المتصفح تسلسلي أصلًا (فصل بعد آخر، بلا تزامن) —
            # لا "فصول جارية" أخرى لإنهائها عند التوقف، فقط الفصول التالية
            # بالقائمة التي لم تبدأ بعد (chapter_urls[i:]) تُعتبَر متبقية.
            async with async_playwright() as p:
                browser = await p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
                for i, url in enumerate(chapter_urls, start=1):
                    try:
                        r = await ocr_process_chapter(browser, url, i, total, profile)
                    except Exception as e:
                        print(f"[{i}/{total}] ❌ خطأ غير متوقع أثناء تجربة OCR: {e}")
                        r = None
                    if r:
                        out_dir = ocr_dir / r["chapter_slug"]
                        out_dir.mkdir(parents=True, exist_ok=True)
                        txt_path = out_dir / "text_en.txt"
                        json_path = out_dir / "text_en.json"
                        txt_path.write_text(r["text"], encoding="utf-8")
                        json_path.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
                        files_written += [txt_path, json_path]
                        # [جديد — ترجمة] راجع نفس الملاحظة بـ_ocr_http_consumer أعلاه
                        files_written += await _translate_chapter_if_enabled(r, out_dir, failed_translations)
                        success_count += 1
                        succeeded_meta.append({
                            "index": i,
                            "manga_id": r["manga_id"],
                            "chapter_num": r["chapter_num"],
                            "manga_title": r.get("manga_title", ""),
                        })
                        if GIT_COMMIT_DIR:
                            ok, msg = await asyncio.to_thread(
                                _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
                                f"OCR: {r['manga_id']} - الفصل {r['chapter_num']}", ["ocr_experiment"],
                            )
                            print(f"  {'✅' if ok else '⚠️'} دفع فصل OCR: {msg}")
                    rss = _current_rss_mb()
                    if rss is not None and rss >= OCR_MAX_RSS_MB:
                        print(
                            f"🚨 [بند 3] RSS الحالية ({rss:.0f}MB) تجاوزت "
                            f"OCR_MAX_RSS_MB ({OCR_MAX_RSS_MB}MB) بعد الفصل "
                            f"{i}/{total} — إيقاف عن بدء فصول جديدة (مسار "
                            "المتصفح تسلسلي، لا فصول جارية أخرى لإنهائها)"
                        )
                        skipped_urls = chapter_urls[i:]
                        break
                await browser.close()
    finally:
        # [جديد] إغلاق خيط OCR المخصَّص فور انتهاء آخر استخدام فعلي له —
        # كل معالجة الفصول (وبالتالي كل نداءات predict) انتهت هنا، وما
        # تبقى (zip/دفع git احتياطي/remaining_urls) لا علاقة له بمحرك OCR.
        # finally يضمن الإغلاق حتى لو استُثنِي خطأ غير متوقَّع.
        _shutdown_ocr_thread()

    # [جديد — ترجمة، بعد بحث فعلي بخطأ 503 "high demand" — راجع التبرير
    # الكامل بترويسة translate_to_arabic.py] فصول فشلت ترجمتها العربية
    # فعليًا أثناء التشغيلة (لا "معطّلة أصلًا") تُعاد لمحاولة أخيرة هنا، بعد
    # اكتمال كل الفصول الأخرى تمامًا — بحلول هذه اللحظة عادةً تكون قد مرّت
    # دقائق فعلية (زمن معالجة بقية الفصول)، وهذا بالضبط ما تحتاجه "ذروة
    # الطلب المؤقتة" الموثَّقة رسميًا بتوثيق Gemini لتنقضي (خلافًا لإعادة
    # محاولة فورية خلال ثوانٍ قليلة داخل translate_to_arabic.py نفسها، غير
    # كافية غالبًا لنفس النافذة الزمنية كما رُصد فعليًا بتشغيلة حقيقية).
    # مهلة إضافية صريحة قبل البدء (GEMINI_FINAL_RETRY_DELAY_SEC) تحديدًا
    # لتشغيلات قصيرة جدًا (فصل أو فصلين) لا يمر بها وقت كافٍ طبيعيًا بين أول
    # فشل واكتمال التشغيلة. هذا القسم يقع عمدًا *قبل* بناء أرشيف zip أدناه
    # كي تُضَمَّن أي ترجمة نجحت هنا فعليًا بأرشيف هذه التشغيلة.
    # القيمة الافتراضية هنا (بلا فصول فشلت أصلًا) تُستخدَم لاحقًا بملخص
    # النهاية — تُستبدَل فقط لو failed_translations غير فارغة أدناه.
    still_failed_translations, retry_files = await _final_retry_translations(failed_translations)
    files_written.extend(retry_files)
    if still_failed_translations:
        fail_lines = [
            f"{it['chapter_result']['manga_id']} - الفصل {it['chapter_result']['chapter_num']} "
            f"— {it['chapter_result'].get('source_url', '')}"
            for it in still_failed_translations
        ]
        fail_path = ocr_dir / "failed_translations.txt"
        fail_path.write_text("\n".join(fail_lines) + "\n", encoding="utf-8")
        files_written.append(fail_path)
        print(
            f"  ❌ [ترجمة] {len(still_failed_translations)} فصل بقي بلا "
            f"ترجمة عربية حتى بعد المحاولة الأخيرة — راجع {fail_path.name} "
            "(النص الإنجليزي محفوظ سليمًا لكل هذه الفصول بلا أي تأثير — يمكن "
            "إعادة ترجمتها لاحقًا بوضع «إعادة_ترجمة» بلا إعادة OCR إطلاقًا)"
        )
        if GIT_COMMIT_DIR:
            ok, msg = await asyncio.to_thread(
                _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
                f"ترجمة: {len(still_failed_translations)} فصل بلا ترجمة حتى بعد إعادة المحاولة النهائية",
                ["ocr_experiment"],
            )
            print(f"  {'✅' if ok else '⚠️'} دفع قائمة الفصول بلا ترجمة: {msg}")

    # [إضافة — تسمية وصفية لأرشيف zip] بدل الاسم الثابت run-<RUN_ID> فقط،
    # نبني اسمًا يحمل اسم المانهوا وأرقام الفصول لو توفّرت بيانات كافية:
    # manga_title_override (المدخل اليدوي بالـworkflow) يتفوّق دومًا لو
    # مُعطًى، وإلا عنوان أول فصل حسب index الأصلي بقائمة chapter_urls (لا
    # ترتيب اكتمال المعالجة الحر بمسار HTTP المتوازي) — راجع succeeded_meta
    # أعلاه. أرقام الفصول = كل chapter_num الفريدة من الفصول الناجحة، مرتبة
    # رقميًا حيثما أمكن (فصول برقم غير عددي بحت تُدفَع لنهاية الترتيب بدل
    # كسر الفرز — راجع ملاحظة manga_slug_from_url بـcompress_chapters.py).
    # أي فشل بأي خطوة هنا (لا عنوان مُتاح، فشل تنظيف الاسم...) → fallback
    # تلقائي فوري للتسمية القديمة run-<RUN_ID> — صفر مخاطرة على استمرار
    # التشغيلة نفسها.
    descriptive_zip_stem = None
    try:
        if succeeded_meta:
            zip_title = MANGA_TITLE_OVERRIDE or (
                min(succeeded_meta, key=lambda m: m["index"]).get("manga_title") or ""
            )
            if zip_title:
                def _chapter_sort_key(n: str):
                    try:
                        return (0, float(n))
                    except (TypeError, ValueError):
                        return (1, n)

                chapter_nums = sorted({m["chapter_num"] for m in succeeded_meta}, key=_chapter_sort_key)
                candidate = _sanitize_filename(f"{zip_title} - ch {','.join(chapter_nums)}")
                if candidate:
                    descriptive_zip_stem = candidate
    except Exception as e:
        print(f"⚠️ تعذّر بناء اسم وصفي لأرشيف zip — الرجوع للتسمية الافتراضية run-{RUN_ID}: {e}")
        descriptive_zip_stem = None

    # [إصلاح — التقاط ملف zip خطأ عبر تشغيلات متعددة] مجلد ocr_experiment/runs/
    # يتراكم عبر التشغيلات (لا حذف لأي zip قديم — الـworktree يسحب فرع output
    # الموجود فعليًا بكامل تاريخه في كل تشغيلة). خطوة الـworkflow "تحديد اسم
    # أرشيف zip الفعلي" تكتشف اسم هذا الملف من القرص لأنه لا يمكن معرفته
    # مسبقًا باليml (اسم وصفي متغيّر) — وكانت تعتمد على `ls .../*.zip | head
    # -n1` (ترتيب أبجدي، لا زمني) فقد تلتقط zip تشغيلة سابقة مختلفة تمامًا
    # مع تراكم أكثر من ملف. الحل: RUN_ID الحالي يُضاف الآن دومًا كلاحقة ثابتة
    # لاسم الملف (حتى مع الاسم الوصفي) — فيبقى الاسم مقروءًا للبشر (العنوان +
    # أرقام الفصول بادئة، لا لاحقة) بينما يضمن RUN_ID أن نمط بحث اليml
    # (المُحدَّث بنفس التعديل ليطابق `*__run-<RUN_ID>.zip` أو `run-<RUN_ID>.zip`
    # حصرًا) يلتقط ملف هذه التشغيلة بالضبط دومًا، بصرف النظر عن عدد الأرشيفات
    # القديمة المتراكمة بنفس المجلد. لا تغيير على منطق التسمية الوصفية نفسه
    # فوق هذا السطر — فقط إضافة اللاحقة قبل البناء النهائي.
    zip_stem = f"{descriptive_zip_stem}__run-{RUN_ID}" if descriptive_zip_stem else f"run-{RUN_ID}"
    if descriptive_zip_stem:
        print(f"🏷️ اسم أرشيف zip الوصفي: {zip_stem}.zip")
    run_zip_relpath = f"ocr_experiment/runs/{zip_stem}.zip"
    run_zip_path = OUTPUT_DIR / run_zip_relpath
    run_zip_path.parent.mkdir(parents=True, exist_ok=True)
    zip_ok, zipped_count = True, 0
    try:
        with zipfile.ZipFile(run_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for fp in files_written:
                if fp.is_file():
                    zf.write(fp, arcname=fp.relative_to(ocr_dir))
                    zipped_count += 1
    except Exception as e:
        zip_ok = False
        print(f"⚠️ تعذّر إنشاء zip تجربة OCR: {e}")

    if zip_ok:
        print(f"🗜️ أُنشئ أرشيف zip خاص بهذه التشغيلة فقط ({zipped_count} ملف): {run_zip_relpath}")

    if GIT_COMMIT_DIR:
        # [بند 3] دفع احتياطي شامل — كل فصل نجح دُفع فورًا فعلًا (أعلاه)،
        # هذا يغطي فقط ملف zip هذه التشغيلة (يُبنى بعد اكتمال الحلقة، لا
        # يمكن دفعه فوريًا كالفصول) وأي ملف آخر لم يُدفَع لسبب ما.
        ok, msg = await asyncio.to_thread(
            _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
            f"تجربة OCR — دفع احتياطي نهائي ({success_count} فصل)", ["ocr_experiment"],
        )
        print(f"{'✅' if ok else '⚠️'} دفع احتياطي نهائي لتجربة OCR: {msg}")

    # [جديد — بند 3] الفصول التي لم تُعالَج إطلاقًا (تجاوز RSS) تُكتب هنا
    # ليقرأها استدعاء compress_chapters.py التالي (عبر متغير CHAPTER_URLS
    # الذي يضبطه الـworkflow) — هذا هو نفسه ما يحل "أي الفصول أُنجزت" بلا
    # حاجة لآلية skip منفصلة (بعكس SKIP_EXISTING_CHAPTERS بالمسار الرئيسي):
    # القائمة المتبقية هنا مبنية أصلًا من الفصول التي لم تُعالَج، لا التي
    # عولجت وفشلت (تلك تبقى بقائمة الفشل العادية، لا تُعاد تلقائيًا).
    if skipped_urls:
        remaining_path = ocr_dir / "remaining_urls.txt"
        remaining_path.write_text("\n".join(skipped_urls) + "\n", encoding="utf-8")
        if GIT_COMMIT_DIR:
            ok, msg = await asyncio.to_thread(
                _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
                f"OCR: حفظ {len(skipped_urls)} رابط متبقٍ بعد تجاوز RSS", ["ocr_experiment"],
            )
            print(f"{'✅' if ok else '⚠️'} دفع قائمة الفصول المتبقية: {msg}")

    print("\n" + "=" * 50)
    print(f"✅ اكتملت تجربة OCR لـ {success_count}/{total} فصل بهذه العملية")
    attempted = total - len(skipped_urls)
    if success_count < attempted:
        print(f"  ❌ فشل: {attempted - success_count} فصل (راجع الرسائل أعلاه)")
    if skipped_urls:
        print(f"  ⏸️ لم يُعالَج (متبقٍ لعملية تالية): {len(skipped_urls)} فصل")
    print(f"📁 النتائج محليًا في: {ocr_dir}")
    try:
        from translate_to_arabic import translation_active
        print(f"🌐 الترجمة العربية: {'مفعّلة' if translation_active() else 'معطّلة'} (راجع كل فصل أعلاه لتفاصيل النجاح/الفشل الفردي)")
        if still_failed_translations:
            print(f"  ⚠️ {len(still_failed_translations)} فصل بلا ترجمة عربية حتى بعد المحاولة الأخيرة — راجع ocr_experiment/failed_translations.txt")
    except Exception:
        pass
    if zip_ok:
        print(f"🔗 أرشيف zip خاص بهذه التشغيلة فقط (نص+JSON لكل فصل): {OUTPUT_DIR}/{run_zip_relpath}")
    print("⚠️ تذكير: هذه تجربة — بنود sfx مُستبعَدة نهائيًا من الناتج (لا وسم للمراجعة)، تحقق من عتبة OCR_SFX_MIN_LETTERS والتجميع قبل اعتماد الناتج نهائيًا")
    print("=" * 50)

    if skipped_urls:
        print(
            f"⏸️ [بند 3] توقفت هذه العملية بعد تجاوز OCR_MAX_RSS_MB "
            f"({OCR_MAX_RSS_MB}MB) — {len(skipped_urls)} فصل متبقٍ محفوظ في "
            "ocr_experiment/remaining_urls.txt"
        )
        print("🔁 يُتوقَّع من خطوة \"تشغيل الضغط\" بملف الـworkflow إعادة تشغيل عملية Python جديدة بهذه القائمة تلقائيًا")
        sys.exit(75)


async def _run_full_production_chapters(
    browser, chapter_urls: list[str], total: int, profile: dict, ocr_dir: Path,
    files_written: list[Path], failed_translations: list[dict],
) -> tuple[int, list[dict], list[str]]:
    """[جديد — استُخرِجت من run_full_production_mode لإصلاح دعم بروفايلات
    HTTP] جسم حلقة معالجة الفصول الفعلي، مطابق تمامًا سواء browser كائن
    Playwright حقيقي (بروفايلات المتصفح) أو None (بروفايلات HTTP مثل
    azorafly). هذا آمن تمامًا فعليًا — لا تخمين: get_chapter_images
    (بـcompress_chapters.py) لا يلمس browser إطلاقًا عندما
    profile["fetch_mode"]=="http" (يستخدم fetch_via_http_simple_sync عبر
    thread منفصل فقط)، وprocess_chapter_full_production نفسها لا تستخدم
    browser بأي موضع آخر سوى تمريره لـget_chapter_images — فكان الحظر
    الصريح السابق ("❌ وضع الإنتاج الكامل لا يدعم بروفايل HTTP") قيدًا زائدًا
    لا ضرورة فنية حقيقية خلفه، لا عائقًا بنيويًا فعليًا. استُخرِجت هذه الحلقة
    لدالة مستقلة تحديدًا كي لا يتكرر جسمها بفرعي "بمتصفح/بلا متصفح" داخل
    run_full_production_mode."""
    success_count = 0
    succeeded_meta: list[dict] = []
    skipped_urls: list[str] = []
    push_lock = asyncio.Lock()
    fin_tasks: list = []

    async def _finalize(r: dict) -> None:
        """[تسريع] كتابة ملفات النص + الترجمة + الدفع تعمل بالخلفية بينما يبدأ OCR الفصل التالي
        (الترجمة نداء شبكة لا تستهلك CPU). الدفع متسلسل بقفل واحد."""
        try:
            out_dir = ocr_dir / r["chapter_slug"]
            out_dir.mkdir(parents=True, exist_ok=True)
            txt_path = out_dir / "text_en.txt"
            json_path = out_dir / "text_en.json"
            txt_path.write_text(r["text"], encoding="utf-8")
            json_path.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
            files_written.extend([txt_path, json_path])
            files_written.extend(await _translate_chapter_if_enabled(r, out_dir, failed_translations))
            rel = _translation_relpath(out_dir)
            if rel:
                r["translation_path"] = rel
            if GIT_COMMIT_DIR:
                async with push_lock:
                    remote = await asyncio.to_thread(_read_remote_manifest_sync, GIT_COMMIT_DIR, GIT_BRANCH)
                    merged = merge_manifest_dict(remote or {}, [r])
                    (OUTPUT_DIR / "manifest.json").write_text(
                        json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    allowed = ["manifest.json", f"{r['manga_id']}/ch-{r['chapter_num']}", "ocr_experiment"]
                    ok, msg = await asyncio.to_thread(
                        _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
                        f"إنتاج كامل: {r['manga_id']} - الفصل {r['chapter_num']}", allowed,
                    )
                    print(f"  {'✅' if ok else '⚠️'} دفع فصل (صور+OCR+ترجمة): {msg}")
        except Exception as e:
            print(f"  ⚠️ خطأ أثناء ترجمة/دفع الفصل {r.get('chapter_num')} (يُتابَع، والدفع الاحتياطي سيلتقط ما كُتب): {e}")

    for i, url in enumerate(chapter_urls, start=1):
        try:
            r = await process_chapter_full_production(browser, url, i, total, profile)
        except Exception as e:
            print(f"[{i}/{total}] ❌ خطأ غير متوقع أثناء الإنتاج الكامل: {e}")
            r = None
        if r:
            fin_tasks.append(asyncio.create_task(_finalize(r)))
            success_count += 1
            succeeded_meta.append({
                "index": i,
                "manga_id": r["manga_id"],
                "chapter_num": r["chapter_num"],
                "manga_title": r.get("manga_title", ""),
            })

        rss = _current_rss_mb()
        if rss is not None and rss >= OCR_MAX_RSS_MB:
            print(
                f"🚨 [بند 3] RSS الحالية ({rss:.0f}MB) تجاوزت "
                f"OCR_MAX_RSS_MB ({OCR_MAX_RSS_MB}MB) بعد الفصل "
                f"{i}/{total} — إيقاف عن بدء فصول جديدة"
            )
            skipped_urls = chapter_urls[i:]
            break
    if fin_tasks:
        await asyncio.gather(*fin_tasks)
    return success_count, succeeded_meta, skipped_urls


async def run_full_production_mode(chapter_urls: list[str]) -> None:
    """[جديد — وضع الإنتاج الكامل] لكل فصل، بالتتابع: ضغط+OCR (جلب واحد
    يُغذّي الاثنين معًا، عبر process_chapter_full_production) ← ترجمة عربية
    فورية ← دفع الصور المضغوطة + ملفات OCR/الترجمة معًا بنفس commit واحد —
    قرار صريح مؤكَّد: تراكمي آمن عند الانقطاع، بدل تجميع كل الفصول أولًا.
    OCR والترجمة إلزاميان دومًا بهذا الوضع (TRANSLATE_TO_ARABIC تُفرَض true
    هنا بصرف النظر عن قيمة المدخل بالـworkflow — قرار مؤكَّد أيضًا)، بشرط
    توفّر GEMINI_API_KEY فعليًا (خلاف ذلك: نفس تحذير translation_active
    المعتاد، الفصل يُحفَظ بنصه الإنجليزي فقط دون سقوط التشغيلة).

    [مُصلَح فعليًا] بروفايلات HTTP (azorafly) مدعومة الآن بهذا الوضع — القيد
    السابق ("مسار المتصفح حصرًا") كان زائدًا لا ضروريًا فنيًا: get_chapter_images
    لا تلمس browser إطلاقًا لبروفايل HTTP، وprocess_chapter_full_production
    لا تستخدمه بأي موضع آخر. الفرق الوحيد الفعلي: بروفايل HTTP لا يُشغِّل
    Chromium إطلاقًا (راجع الفرع الشرطي بجسم الدالة أدناه)، بلا أي حاجة
    لتوسيع بنية _ocr_http_* الخاصة بالتحميل المتوازي — هذا الوضع أصلًا
    تسلسلي بحت (فصل واحد بمرة) بصرف النظر عن نوع البروفايل، فلا تنازل عن
    أي ميزة تزامن كانت موجودة أصلًا.

    [مُصلَح] الصفحات التي فشل تحميلها ضمن نفس الفصل تُعاد محاولتها مرة
    أخيرة واحدة بعد اكتمال كل الصفحات الأخرى (راجع process_chapter_full_production
    — نفس فلسفة process_chapter الأصلية بالضبط)، تُغذّي عندها OCR+الضغط
    معًا لتلك الصفحة. صفحة لا تزال فاشلة حتى بعد هذه المحاولة الأخيرة فقط
    هي ما تغيب فعليًا (نصًا وصورة معًا) من نتيجة الفصل."""
    print("🏭 وضع الإنتاج الكامل: ضغط + OCR + ترجمة لكل فصل، جلب واحد فقط لكل صورة، دفع تراكمي لكل فصل")
    os.environ["TRANSLATE_TO_ARABIC"] = "true"

    profile = get_profile()
    print(f"⚙️ بروفايل الموقع: {profile['label']} ({SITE_PROFILE})")
    print(f"⚙️ [بند 3] حد RSS الأقصى: {OCR_MAX_RSS_MB}MB — يُفحَص بعد اكتمال كل فصل")
    if OCR_SOURCE_LANG == "ko":
        print(f"🇰🇷 المصدر كوري: OCR بنموذج {OCR_KOREAN_REC_MODEL}، فلترة SFX بالحد الأدنى للحروف ({OCR_SFX_MIN_LETTERS_KO}) فقط، والترجمة كوري→عربي")
    fetch_mode = profile.get("fetch_mode", "browser")

    # [مُصلَح — كان يرفض بروفايلات HTTP كليًا برسالة "❌ غير مدعوم" ويُنهي
    # التشغيلة فورًا (sys.exit(1)). بعد فحص فعلي: القيد كان زائدًا لا
    # ضروريًا — راجع تبرير كامل بترويسة _run_full_production_chapters أعلاه.
    # الفرق الوحيد الفعلي هنا: بروفايل HTTP لا يحتاج Chromium إطلاقًا، فلا
    # يُشغَّل async_playwright من الأساس (توفير وقت/موارد حقيقي لا تجميلي).]
    if fetch_mode == "http":
        print(f"🌐 بروفايل HTTP ({profile['label']}) بهذا الوضع — بلا متصفح Chromium إطلاقًا (لا حاجة له لهذا النوع من البروفايلات)")

    ocr_dir = OUTPUT_DIR / "ocr_experiment"
    ocr_dir.mkdir(parents=True, exist_ok=True)

    total = len(chapter_urls)
    files_written: list[Path] = []
    failed_translations: list[dict] = []

    try:
        if fetch_mode == "http":
            success_count, succeeded_meta, skipped_urls = await _run_full_production_chapters(
                None, chapter_urls, total, profile, ocr_dir, files_written, failed_translations
            )
        else:
            async with async_playwright() as p:
                browser = await p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
                success_count, succeeded_meta, skipped_urls = await _run_full_production_chapters(
                    browser, chapter_urls, total, profile, ocr_dir, files_written, failed_translations
                )
                await browser.close()
    finally:
        _shutdown_ocr_thread()

    still_failed_translations, retry_files = await _final_retry_translations(failed_translations)
    files_written.extend(retry_files)
    if still_failed_translations:
        fail_lines = [
            f"{it['chapter_result']['manga_id']} - الفصل {it['chapter_result']['chapter_num']} "
            f"— {it['chapter_result'].get('source_url', '')}"
            for it in still_failed_translations
        ]
        fail_path = ocr_dir / "failed_translations.txt"
        fail_path.write_text("\n".join(fail_lines) + "\n", encoding="utf-8")
        files_written.append(fail_path)
        print(f"  ❌ [ترجمة] {len(still_failed_translations)} فصل بقي بلا ترجمة عربية — راجع {fail_path.name}")

    if skipped_urls:
        remaining_path = ocr_dir / "remaining_urls.txt"
        remaining_path.write_text("\n".join(skipped_urls) + "\n", encoding="utf-8")

    # [نفس منطق التسمية الوصفية المتَّبع بـrun_ocr_experiment_mode حرفيًا —
    # راجع تعليقه هناك للتبرير الكامل] يُبنى مرة واحدة، يُستخدَم لاسم أرشيف
    # OCR/الترجمة (بادئة "ocr-"). [قرار — إزالة تكرار] لا أرشيف zip منفصل
    # للصور المضغوطة هنا: الصور مخدومة أصلًا فرديًا عبر manifest.json+CDN
    # بنفس آلية وضع «إنتاج» العادي تمامًا؛ أرشيف صور إضافي كان يعني قراءة
    # كل صورة من القرص مجددًا وإعادة ضغطها بzip (وقت CPU إضافي حقيقي لكل
    # تشغيلة) ومضاعفة حجم بايتات الصور المخزَّنة بفرع git، بلا فائدة توزيع
    # حقيقية (بعكس أرشيف OCR/الترجمة الذي لا آلية توزيع أخرى له إطلاقًا).
    descriptive_zip_stem = None
    try:
        if succeeded_meta:
            zip_title = MANGA_TITLE_OVERRIDE or (
                min(succeeded_meta, key=lambda m: m["index"]).get("manga_title") or ""
            )
            if zip_title:
                def _chapter_sort_key(n: str):
                    try:
                        return (0, float(n))
                    except (TypeError, ValueError):
                        return (1, n)

                chapter_nums = sorted({m["chapter_num"] for m in succeeded_meta}, key=_chapter_sort_key)
                candidate = _sanitize_filename(f"{zip_title} - ch {','.join(chapter_nums)}")
                if candidate:
                    descriptive_zip_stem = candidate
    except Exception as e:
        print(f"⚠️ تعذّر بناء اسم وصفي لأرشيفات zip — الرجوع للتسمية الافتراضية run-{RUN_ID}: {e}")
        descriptive_zip_stem = None

    stem_suffix = f"{descriptive_zip_stem}__run-{RUN_ID}" if descriptive_zip_stem else f"run-{RUN_ID}"
    if descriptive_zip_stem:
        print(f"🏷️ اسم أرشيف zip الوصفي: {stem_suffix}")

    # [جديد — أرشيف OCR+الترجمة الخاص بهذه التشغيلة حصرًا]
    ocr_zip_relpath = f"ocr_experiment/runs/ocr-{stem_suffix}.zip"
    ocr_zip_path = OUTPUT_DIR / ocr_zip_relpath
    ocr_zip_path.parent.mkdir(parents=True, exist_ok=True)
    ocr_zip_ok, ocr_zipped_count = True, 0
    try:
        with zipfile.ZipFile(ocr_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for fp in files_written:
                if fp.is_file():
                    zf.write(fp, arcname=fp.relative_to(ocr_dir))
                    ocr_zipped_count += 1
    except Exception as e:
        ocr_zip_ok = False
        print(f"⚠️ تعذّر إنشاء أرشيف zip لـOCR/الترجمة: {e}")
    if ocr_zip_ok:
        print(f"🗜️ أُنشئ أرشيف OCR+الترجمة الخاص بهذه التشغيلة ({ocr_zipped_count} ملف): {ocr_zip_relpath}")

    if GIT_COMMIT_DIR:
        ok, msg = await asyncio.to_thread(
            _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
            f"إنتاج كامل — دفع احتياطي نهائي ({success_count} فصل)",
            ["manifest.json", "ocr_experiment"],
        )
        print(f"{'✅' if ok else '⚠️'} دفع احتياطي نهائي: {msg}")

    print("\n" + "=" * 50)
    print(f"✅ اكتمل الإنتاج الكامل لـ {success_count}/{total} فصل بهذه العملية")
    if skipped_urls:
        print(f"  ⏸️ لم يُعالَج (متبقٍ لعملية تالية): {len(skipped_urls)} فصل — راجع ocr_experiment/remaining_urls.txt")
    print("🔗 الصور مخدومة عبر manifest.json (نفس آلية وضع «إنتاج» تمامًا)")
    if ocr_zip_ok:
        print(f"🔗 أرشيف OCR+الترجمة: {OUTPUT_DIR}/{ocr_zip_relpath}")
    print("=" * 50)

    if skipped_urls:
        sys.exit(75)


async def run_retranslate_mode(chapter_urls: list[str]) -> None:
    """[جديد — وضع إعادة الترجمة فقط] لا تحميل صور ولا OCR إطلاقًا — يقرأ
    ocr_experiment/<chapter_slug>/text_en.json المحفوظ مسبقًا بفرع output
    (chapter_result كامل بنفس الشكل الذي يحتاجه translate_chapter_to_arabic
    تمامًا — راجع finalize_and_push أعلاه حيث كُتب أصلًا) ويعيد ترجمته فقط.
    مخصَّص لفصول فشلت ترجمتها العربية رغم نجاح OCR (503 "high demand" مؤقَّت
    من Gemini غالبًا)، بلا أي حاجة لإعادة تحميل الصور أو تشغيل PaddleOCR من
    جديد فقط لأجل الترجمة.

    CHAPTER_URLS فارغة (chapter_urls == []) = اكتشاف تلقائي من
    ocr_experiment/failed_translations.txt (نفس الصيغة التي يكتبها
    run_ocr_experiment_mode بالضبط: "{manga_id} - الفصل {chapter_num} —
    {source_url}" — يُستخرَج الرابط بمطابقة آخر توكن يبدأ بـhttp). روابط
    محدَّدة يدويًا = تُترجَم وتُستبدَل ترجمتها بالكامل حتى لو نجحت سابقًا
    (قرار صريح من المستخدم — text_ar.json/.txt يُكتَبان دومًا بلا شرط وجود
    مسبق، راجع نهاية translate_chapter_to_arabic).

    بعد الانتهاء: failed_translations.txt يُعاد بناؤه من الصفر بما تبقّى
    فاشلًا فعليًا فقط (أو يُحذَف كليًا لو نجح الجميع) — لا تراكم قائمة قديمة
    غير دقيقة. فصول بلا text_en.json إطلاقًا (لم تمرّ بـOCR من قبل) تُستبعَد
    من هذا الملف تحديدًا (ليست "فشل ترجمة"، بل تحتاج تشغيلة OCR أولًا)."""
    print("🌐 وضع إعادة الترجمة فقط — بلا تحميل صور أو OCR، قراءة text_en.json الموجود مسبقًا فقط")
    ocr_dir = OUTPUT_DIR / "ocr_experiment"
    ocr_dir.mkdir(parents=True, exist_ok=True)
    fail_path = ocr_dir / "failed_translations.txt"

    url_re = re.compile(r"(https?://\S+)\s*$")

    if chapter_urls:
        urls = chapter_urls
        print(f"📋 {len(urls)} رابط محدَّد يدويًا بالمدخلات — ستُستبدَل ترجمته بالكامل حتى لو نجحت سابقًا")
    else:
        if not fail_path.exists():
            print(f"⚠️ CHAPTER_URLS فارغة ولا يوجد {fail_path.name} بفرع output — لا شيء لإعادة ترجمته، إنهاء بلا خطأ")
            return
        urls = []
        for line in fail_path.read_text(encoding="utf-8").splitlines():
            m = url_re.search(line.strip())
            if m:
                urls.append(m.group(1))
        if not urls:
            print(f"⚠️ {fail_path.name} موجود لكن بلا أي رابط قابل للاستخراج بصيغته الحالية — تحقّق منه يدويًا")
            return
        print(f"📋 اكتُشف {len(urls)} رابط تلقائيًا من {fail_path.name}")

    from translate_to_arabic import translation_active
    if not translation_active():
        print("❌ الترجمة معطّلة (TRANSLATE_TO_ARABIC=false أو GEMINI_API_KEY غير مضبوط بأسرار المستودع) — لا فائدة من المتابعة، إنهاء")
        return

    total = len(urls)
    pending: list[dict] = []  # فشلت المحاولة الأولى — تدخل طابور إعادة المحاولة الأخيرة المشترك
    skipped_no_ocr: list[str] = []
    succeeded = 0
    files_written: list[Path] = []
    # [جديد — رابط خاص بهذه التشغيلة] بنفس شكل succeeded_meta بمسار OCR
    # تمامًا (راجع _ocr_http_consumer أعلاه) — {index, manga_id, chapter_num,
    # manga_title} لكل فصل تُرجم بنجاح فعليًا بهذه التشغيلة تحديدًا (فوريًا
    # أو عبر المحاولة الأخيرة أدناه)، تُستخدَم لبناء اسم/محتوى zip وصفي.
    succeeded_meta: list[dict] = []

    for i, url in enumerate(urls, start=1):
        manga_id, chapter_num = manga_slug_from_url(url)
        chapter_slug = f"{manga_id}__ch-{chapter_num}"
        json_path = ocr_dir / chapter_slug / "text_en.json"
        if not json_path.exists():
            print(f"[{i}/{total}] ⚠️ {chapter_slug}: لا يوجد text_en.json بفرع output (لم يمرّ بـOCR من قبل إطلاقًا) — تخطّي")
            skipped_no_ocr.append(url)
            continue
        try:
            chapter_result = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[{i}/{total}] ⚠️ {chapter_slug}: تعذّرت قراءة text_en.json ({e}) — تخطّي")
            skipped_no_ocr.append(url)
            continue

        out_dir = json_path.parent
        print(f"[{i}/{total}] 🌐 إعادة ترجمة: {chapter_slug}")
        files = await _translate_chapter_if_enabled(chapter_result, out_dir, None)
        if files:
            succeeded += 1
            files_written.extend(files)
            succeeded_meta.append({
                "index": i, "manga_id": manga_id, "chapter_num": chapter_num,
                "manga_title": chapter_result.get("manga_title"),
            })
            await _link_translation_in_manifest(chapter_result, out_dir)
        else:
            pending.append({"chapter_result": chapter_result, "out_dir": out_dir, "index": i})

    still_failed, retry_files = await _final_retry_translations(pending)
    files_written.extend(retry_files)
    succeeded += len(pending) - len(still_failed)
    still_failed_ids = {id(it) for it in still_failed}
    for it in pending:
        if id(it) not in still_failed_ids:
            cr = it["chapter_result"]
            succeeded_meta.append({
                "index": it["index"], "manga_id": cr["manga_id"], "chapter_num": cr["chapter_num"],
                "manga_title": cr.get("manga_title"),
            })

    # [قرار المستخدم — استبدال كامل] إعادة بناء failed_translations.txt من
    # الصفر بما بقي فاشلًا فعليًا الآن فقط (سواء أتى من الملف القديم أو
    # رابط يدوي جديد فشل) — لا دمج مع محتوى قديم. skipped_no_ocr مُستبعَدة
    # عمدًا (راجع الشرح بترويسة هذه الدالة).
    fail_file_changed = False
    if still_failed:
        fail_lines = [
            f"{it['chapter_result']['manga_id']} - الفصل {it['chapter_result']['chapter_num']} "
            f"— {it['chapter_result'].get('source_url', '')}"
            for it in still_failed
        ]
        fail_path.write_text("\n".join(fail_lines) + "\n", encoding="utf-8")
        fail_file_changed = True
        print(f"  ❌ {len(still_failed)} فصل بقي بلا ترجمة حتى بعد المحاولة الأخيرة — {fail_path.name} أُعيد بناؤه بهذه القائمة فقط")
    elif fail_path.exists():
        fail_path.unlink()
        fail_file_changed = True
        print(f"  🗑️ {fail_path.name} حُذف — كل الفصول المستهدَفة بهذه التشغيلة تُرجمت بنجاح")

    if GIT_COMMIT_DIR and fail_file_changed:
        ok, msg = await asyncio.to_thread(
            _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
            "إعادة ترجمة: تحديث failed_translations.txt", ["ocr_experiment"],
        )
        print(f"  {'✅' if ok else '⚠️'} دفع تحديث القائمة: {msg}")

    # [جديد — رابط خاص بهذه التشغيلة، بنفس نمط zip وضع تجربة OCR حرفيًا]
    # بدل الاكتفاء بملف failed_translations.txt المشترك بين كل التشغيلات
    # (لا يمثّل "نتائج هذه التشغيلة" وحدها)، يُبنى هنا أرشيف zip مستقل يحوي
    # فقط text_ar.json/.txt للفصول التي تُرجمت فعليًا بهذه التشغيلة تحديدًا
    # (+ failed_translations.txt الحالي إن وُجد، للمرجعية). بادئة "retranslate-"
    # تميّزه بصريًا داخل نفس مجلد ocr_experiment/runs/ عن أرشيفات وضع تجربة
    # OCR، وRUN_ID كلاحقة ثابتة (نفس منطق OCR تمامًا) يمنع أي تصادم اسم عبر
    # تشغيلات متعددة متراكمة بنفس المجلد بصرف النظر عن الاسم الوصفي.
    descriptive_zip_stem = None
    try:
        if succeeded_meta:
            zip_title = MANGA_TITLE_OVERRIDE or (
                min(succeeded_meta, key=lambda m: m["index"]).get("manga_title") or ""
            )
            if zip_title:
                def _chapter_sort_key(n: str):
                    try:
                        return (0, float(n))
                    except (TypeError, ValueError):
                        return (1, n)

                chapter_nums = sorted({m["chapter_num"] for m in succeeded_meta}, key=_chapter_sort_key)
                candidate = _sanitize_filename(f"{zip_title} - ch {','.join(chapter_nums)}")
                if candidate:
                    descriptive_zip_stem = candidate
    except Exception as e:
        print(f"⚠️ تعذّر بناء اسم وصفي لأرشيف zip — الرجوع للتسمية الافتراضية retranslate-run-{RUN_ID}: {e}")
        descriptive_zip_stem = None

    zip_stem = f"retranslate-{descriptive_zip_stem}__run-{RUN_ID}" if descriptive_zip_stem else f"retranslate-run-{RUN_ID}"
    if descriptive_zip_stem:
        print(f"🏷️ اسم أرشيف zip الوصفي: {zip_stem}.zip")
    run_zip_relpath = f"ocr_experiment/runs/{zip_stem}.zip"
    run_zip_path = OUTPUT_DIR / run_zip_relpath
    run_zip_path.parent.mkdir(parents=True, exist_ok=True)
    zip_files = list(files_written)
    if fail_path.exists() and fail_path not in zip_files:
        zip_files.append(fail_path)
    zip_ok, zipped_count = True, 0
    if zip_files:
        try:
            with zipfile.ZipFile(run_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for fp in zip_files:
                    if fp.is_file():
                        zf.write(fp, arcname=fp.relative_to(ocr_dir))
                        zipped_count += 1
        except Exception as e:
            zip_ok = False
            print(f"⚠️ تعذّر إنشاء zip إعادة الترجمة: {e}")
    else:
        zip_ok = False  # لا ملفات إطلاقًا (كل الروابط تخطّت/فشلت) — لا فائدة من zip فارغ

    if zip_ok:
        print(f"🗜️ أُنشئ أرشيف zip خاص بهذه التشغيلة فقط ({zipped_count} ملف): {run_zip_relpath}")
        if GIT_COMMIT_DIR:
            ok, msg = await asyncio.to_thread(
                _commit_and_push_sync, GIT_COMMIT_DIR, GIT_BRANCH,
                f"إعادة ترجمة: أرشيف تشغيلة {RUN_ID}", ["ocr_experiment"],
            )
            print(f"  {'✅' if ok else '⚠️'} دفع أرشيف التشغيلة: {msg}")

    print("\n" + "=" * 50)
    summary = f"✅ انتهى وضع إعادة الترجمة: {succeeded}/{total} فصل تُرجم بنجاح"
    if still_failed:
        summary += f"، {len(still_failed)} ما زال فاشلًا"
    if skipped_no_ocr:
        summary += f"، {len(skipped_no_ocr)} تخطّي (بلا text_en.json مسبق)"
    print(summary)
    if zip_ok:
        print(f"🔗 أرشيف zip خاص بهذه التشغيلة فقط: {OUTPUT_DIR}/{run_zip_relpath}")
    print(f"📁 النتائج محليًا في: {ocr_dir}")
    print("=" * 50)
