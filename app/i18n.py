"""Built-in translation of insights into Bengali (bn) and Hindi (hi): no AI, no network.

The analysis engine writes its insights from a fixed set of sentence patterns. Each pattern below has a hand-written
Bengali and Hindi version. Figures, colour marks ({{good:...}}, {{bad:...}}), bold and names from the data (products,
regions, columns) are carried over unchanged; months, periods, comparison phrases and directions are translated.

A text is translated only when every sentence in it matches a pattern; otherwise it stays in English as a whole, so a
reader never sees half a sentence in each language. Text Claude wrote freely cannot be covered by patterns and is
handed to Claude when it is configured (see main.translate_texts).
"""
from __future__ import annotations

import re

LANGS = ("bn", "hi")

# ------------------------------------------------------------------ words
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
MONTH_BN = ["জানুয়ারি", "ফেব্রুয়ারি", "মার্চ", "এপ্রিল", "মে", "জুন", "জুলাই", "আগস্ট", "সেপ্টেম্বর", "অক্টোবর", "নভেম্বর", "ডিসেম্বর"]
MONTH_HI = ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"]
_MON_IDX = {m.lower(): i for i, m in enumerate(MONTHS)} | {m[:3].lower(): i for i, m in enumerate(MONTHS)} | {"sept": 8}
_MONTH_CTX = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December|"
                        r"Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\b(?=\s+\d{4}|\s*\)|\s*[–-]\s*\d)")

GRAIN = {  # base, Bengali locative ("in the month"), Bengali genitive, Hindi singular, Hindi plural before a postposition
          # ("महीनों में"), Hindi oblique singular, Hindi "previous", Hindi plain plural ("6 महीने")
    "day": ("দিন", "দিনে", "দিনের", "दिन", "दिनों", "दिन", "पिछले दिन", "दिन"),
    "week": ("সপ্তাহ", "সপ্তাহে", "সপ্তাহের", "सप्ताह", "सप्ताहों", "सप्ताह", "पिछले सप्ताह", "सप्ताह"),
    "month": ("মাস", "মাসে", "মাসের", "महीना", "महीनों", "महीने", "पिछले महीने", "महीने"),
    "quarter": ("ত্রৈমাসিক", "ত্রৈমাসিকে", "ত্রৈমাসিকের", "तिमाही", "तिमाहियों", "तिमाही", "पिछली तिमाही", "तिमाहियाँ"),
    "year": ("বছর", "বছরে", "বছরের", "साल", "सालों", "साल", "पिछले साल", "साल"),
}

# one-word choices inside patterns ({ab:above|below})
ENUM = {
    "above": ("উপরে", "ऊपर"), "below": ("নিচে", "नीचे"),
    "increase": ("বৃদ্ধির", "बढ़त"), "decrease": ("হ্রাসের", "गिरावट"),
    "rose the most": ("সবচেয়ে বেশি বেড়েছে", "सबसे ज़्यादा बढ़ा"), "fell the most": ("সবচেয়ে বেশি কমেছে", "सबसे ज़्यादा घटा"),
    "changed the least": ("সবচেয়ে কম বদলেছে", "सबसे कम बदला"), "fell the least": ("সবচেয়ে কম কমেছে", "सबसे कम घटा"),
    "steady": ("স্থির", "स्थिर"), "moderate": ("মাঝারি", "मध्यम"), "noisy, weak": ("অস্থির ও দুর্বল", "अस्थिर और कमज़ोर"),
    "upward": ("ঊর্ধ্বমুখী", "बढ़ता हुआ"), "downward": ("নিম্নমুখী", "घटता हुआ"),
    "accelerating": ("গতি বাড়ছে", "रफ़्तार बढ़ रही है"), "slowing": ("গতি কমছে", "रफ़्तार घट रही है"), "flat": ("স্থির", "स्थिर"),
    "current": ("বর্তমান", "मौजूदा"), "earlier": ("আগের", "पिछली"),
    "Spike": ("উল্লম্ফন", "उछाल"), "Drop": ("পতন", "गिरावट"),
    "positive": ("ধনাত্মক", "सकारात्मक"), "negative": ("ঋণাত্মক", "नकारात्मक"),
    "high": ("বেশি", "ऊँचा"), "low": ("কম", "नीचा"),
    "highest": ("সর্বোচ্চ", "सबसे ऊँचा"), "lowest": ("সর্বনিম্ন", "सबसे निचला"),
    "upward ": ("ঊর্ধ্বমুখী", "ऊपर की ओर"), "rising": ("বাড়ছে", "बढ़ रहा है"), "falling": ("কমছে", "घट रहा है"),
    "up": ("বেড়েছে", "बढ़ा"), "down": ("কমেছে", "घटा"),
    "a very strong": ("খুব শক্তিশালী", "बहुत मज़बूत"), "a strong": ("শক্তিশালী", "मज़बूत"), "a moderate": ("মাঝারি", "मध्यम"),
    "a weak": ("দুর্বল", "कमज़ोर"), "no meaningful": ("প্রায় নেই এমন", "न के बराबर"),
    "total": ("মোট", "कुल"), "average": ("গড়", "औसत"),
    "Top": ("শীর্ষ", "शीर्ष"), "Bottom": ("নিম্নতম", "सबसे नीचे के"),
    "large": ("বড়", "बड़े"), "small": ("ছোট", "छोटे"),
    "drove": ("বৃদ্ধির মূল চালক", "की बढ़त की मुख्य वजह"),
}

BOLD = {  # a whole bold phrase
    "trending up": ("ঊর্ধ্বমুখী", "बढ़त पर"), "trending down": ("নিম্নমুখী", "गिरावट पर"), "broadly flat": ("মোটামুটি স্থির", "लगभग स्थिर"),
    "right-skewed": ("ডান দিকে হেলানো", "दाईं ओर झुका हुआ"), "left-skewed": ("বাঁ দিকে হেলানো", "बाईं ओर झुका हुआ"),
    "a very strong": ("খুব শক্তিশালী", "बहुत मज़बूत"), "a strong": ("শক্তিশালী", "मज़बूत"), "a moderate": ("মাঝারি", "मध्यम"),
    "a weak": ("দুর্বল", "कमज़ोर"), "no meaningful": ("প্রায় নেই এমন", "न के बराबर"),
    "high": ("উচ্চ", "उच्च"), "good": ("ভালো", "अच्छी"), "moderate": ("মাঝারি", "मध्यम"), "low": ("কম", "कम"),
    "untested": ("অপরীক্ষিত", "अपरीक्षित"),
}

LABELS = {  # short UI and card labels, exact
    "Insights summary": ("ইনসাইটের সারাংশ", "इनसाइट का सारांश"),
    "Analysis details": ("বিশ্লেষণের বিস্তারিত", "विश्लेषण का विवरण"),
    "Ask a follow-up": ("পরের প্রশ্ন করুন", "आगे का सवाल पूछें"),
    "Ask about this metric": ("এই মেট্রিক নিয়ে প্রশ্ন করুন", "इस मीट्रिक के बारे में पूछें"),
    "Recommended actions": ("করণীয়", "सुझाए गए कदम"), "Risks to watch": ("যে ঝুঁকিতে নজর রাখবেন", "इन जोखिमों पर नज़र रखें"),
    "Ask next": ("এরপর জিজ্ঞাসা করুন", "आगे पूछें"), "Needs your attention": ("আপনার নজর দরকার", "आपके ध्यान की ज़रूरत"),
    "Decisions to take": ("যে সিদ্ধান্ত নিতে হবে", "लेने लायक फ़ैसले"), "What the data shows": ("ডেটা যা বলছে", "डेटा क्या दिखाता है"),
    "Evidence": ("প্রমাণ", "सबूत"), "Questions to ask next": ("এরপর যে প্রশ্ন করবেন", "आगे पूछने लायक सवाल"),
    "Forecasts": ("পূর্বাভাস", "पूर्वानुमान"), "Customer outlook": ("গ্রাহকদের সম্ভাবনা", "ग्राहकों का अनुमान"),
    "What-if simulator": ("কী-হলে-কী সিমুলেটর", "क्या-होगा-अगर सिम्युलेटर"), "Why it changed": ("কেন বদলাল", "यह क्यों बदला"),
    "Where money is lost": ("কোথায় টাকা হারাচ্ছে", "पैसा कहाँ डूब रहा है"),
    # insight card types
    "Period over period change": ("আগের সময়ের তুলনায় পরিবর্তন", "पिछली अवधि की तुलना में बदलाव"),
    "Top drivers": ("প্রধান চালক", "मुख्य कारण"), "Top detractors": ("প্রধান বাধা", "मुख्य रुकावटें"),
    "Unusual change": ("অস্বাভাবিক পরিবর্তন", "असामान्य बदलाव"), "Record high": ("রেকর্ড সর্বোচ্চ", "रिकॉर्ड ऊँचाई"),
    "Record low": ("রেকর্ড সর্বনিম্ন", "रिकॉर्ड निचला स्तर"), "Trend change": ("প্রবণতার মোড়", "रुझान में मोड़"),
    "Current trend": ("বর্তমান প্রবণতা", "मौजूदा रुझान"), "Top contributors": ("প্রধান অবদানকারী", "सबसे बड़े योगदानकर्ता"),
    "Concentrated contribution": ("একজায়গায় কেন্দ্রীভূত অবদান", "एक जगह केंद्रित योगदान"),
    "Biggest movers": ("সবচেয়ে বেশি ওঠানামা", "सबसे बड़े बदलाव"), "On pace for": ("যেদিকে এগোচ্ছে", "किस ओर बढ़ रहा है"),
    "Trend": ("প্রবণতা", "रुझान"), "Driver": ("চালক", "कारण"), "Detractor": ("বাধা", "रुकावट"), "Unusual": ("অস্বাভাবিক", "असामान्य"),
    "Forecast": ("পূর্বাভাস", "पूर्वानुमान"), "Concentration": ("কেন্দ্রীভবন", "केंद्रीकरण"), "Risk": ("ঝুঁকি", "जोखिम"),
    "Insight": ("ইনসাইট", "इनसाइट"),
    # KPI labels
    "Mean": ("গড়", "औसत"), "Median": ("মধ্যমা", "माध्यिका"), "Std dev": ("মানক বিচ্যুতি", "मानक विचलन"), "Range": ("পরিসর", "दायरा"),
    "Records": ("রেকর্ড", "रिकॉर्ड"), "Latest month": ("সর্বশেষ মাস", "पिछला महीना"), "Monthly average": ("মাসিক গড়", "मासिक औसत"),
    "Next month": ("আগামী মাস", "अगला महीना"), "Backtest accuracy": ("যাচাইয়ে নির্ভুলতা", "जाँच में सटीकता"),
    "Change over period": ("সময়কালে পরিবর্তন", "अवधि में बदलाव"), "Pearson r": ("পিয়ারসন r", "पियर्सन r"),
    "Spearman ρ": ("স্পিয়ারম্যান ρ", "स्पीयरमैन ρ"), "Points": ("বিন্দু", "बिंदु"), "Date range": ("তারিখের পরিসর", "तारीख़ का दायरा"),
    "Correlation strength (r)": ("সম্পর্কের জোর (r)", "संबंध की ताक़त (r)"),
    "Correlation shows that the two move together.": ("সহসম্পর্ক বলে দুটি একসঙ্গে ওঠানামা করে।", "सहसंबंध बताता है कि दोनों साथ-साथ चलते हैं।"),
    "It does not prove that one causes the other.": ("এতে প্রমাণ হয় না যে একটি অন্যটির কারণ।", "इससे यह साबित नहीं होता कि एक दूसरे की वजह है।"),
    "Forecasts assume past patterns continue.": ("পূর্বাভাস ধরে নেয় অতীতের ধরন চলতে থাকবে।", "पूर्वानुमान मानता है कि पुराने पैटर्न जारी रहेंगे।"),
    "Promotions, price changes or market shocks are not modelled.": ("প্রচার, দামের পরিবর্তন বা বাজারের ধাক্কা হিসাবে ধরা হয়নি।",
                                                                   "प्रमोशन, क़ीमतों में बदलाव या बाज़ार के झटके शामिल नहीं किए गए हैं।"),
    "Recurring events such as yearly sales peaks are kept.": ("বছরের বিক্রির চূড়ার মতো নিয়মিত ঘটনা রাখা হয়েছে।",
                                                            "सालाना बिक्री के चरम जैसे नियमित मौके शामिल रखे गए हैं।"),
    "No rows match those filters.": ("এই ফিল্টারে কোনো সারি মেলেনি।", "इन फ़िल्टरों से कोई पंक्ति नहीं मिली।"),
}

# phrases replaced anywhere in a sentence before the patterns are matched
PHRASES = [
    (r"\(about ([\d.]+) times\)", (r"(প্রায় \1 গুণ)", r"(लगभग \1 गुना)")),
    (r"\babout (\d+) in every (\d+)", (r"প্রতি \2-এ প্রায় \1", r"हर \2 में से लगभग \1")),
    (r"\balmost all of it\b", ("প্রায় সবটাই", "लगभग सारा")),
    (r"\ba very small part\b", ("খুব সামান্য অংশ", "बहुत छोटा हिस्सा")),
    (r" \(outlier-resistant slope; statistically significant\)",
     (" (ব্যতিক্রমী মানে অটল ঢাল; পরিসংখ্যানগতভাবে তাৎপর্যপূর্ণ)", " (असामान्य मानों से अप्रभावित ढलान; सांख्यिकीय रूप से महत्वपूर्ण)")),
    (r" \(outlier-resistant slope; not statistically significant — read it as a tendency\)",
     (" (ব্যতিক্রমী মানে অটল ঢাল; পরিসংখ্যানগতভাবে তাৎপর্যপূর্ণ নয় — একে ঝোঁক হিসেবে দেখুন)",
      " (असामान्य मानों से अप्रभावित ढलान; सांख्यिकीय रूप से महत्वपूर्ण नहीं — इसे केवल झुकाव समझें)")),
    (r", after taking out the seasonal pattern", (", মৌসুমি ধরন বাদ দিয়ে", ", मौसमी पैटर्न हटाकर")),
    (r" \(80% range from past forecast errors\)", (" (অতীতের পূর্বাভাস-ত্রুটি থেকে 80% পরিসর)", " (पिछली पूर्वानुमान ग़लतियों से 80% दायरा)")),
]


def _months(text: str, lang: str, any_context: bool = False) -> str:
    names = MONTH_BN if lang == "bn" else MONTH_HI
    if any_context:
        return re.sub(r"\b(" + "|".join(MONTHS) + r")\b", lambda m: names[_MON_IDX[m.group(1).lower()]], text)
    return _MONTH_CTX.sub(lambda m: names[_MON_IDX[m.group(1).lower()]], text)


def _li(lang: str) -> int:
    return 0 if lang == "bn" else 1


def _grain(word: str, lang: str, form: str = "") -> str:
    """'month' / 'months' in the form a pattern needs."""
    g = GRAIN.get(word.rstrip("s").lower())
    if not g:
        if word.lower() in ("period", "periods"):
            return "সময়কাল" if lang == "bn" else "अवधि"
        return word
    if lang == "bn":
        return {"loc": g[1], "gen": g[2]}.get(form, g[0])
    return {"pl": g[4], "obl": g[5], "prev": g[6], "npl": g[7]}.get(form, g[3])


def _measure(s: str, lang: str) -> str:
    """'Total sales' -> 'মোট sales' / 'कुल sales'; data names stay as they are."""
    bn = lang == "bn"
    m = re.fullmatch(r"(?i)number of records", s.strip())
    if m:
        return "রেকর্ডের সংখ্যা" if bn else "रिकॉर्ड की संख्या"
    m = re.fullmatch(r"(?i)(?:number|count) of (.+)", s.strip())
    if m:
        return f"{m.group(1)}-এর সংখ্যা" if bn else f"{m.group(1)} की संख्या"
    pre = {"total": ("মোট", "कुल"), "average": ("গড়", "औसत"), "avg": ("গড়", "औसत"), "median": ("মধ্যমা", "माध्यिका"),
           "max": ("সর্বোচ্চ", "अधिकतम"), "min": ("সর্বনিম্ন", "न्यूनतम"), "distinct": ("আলাদা", "अलग-अलग")}
    m = re.fullmatch(r"(?i)(total|average|avg|median|max|min|distinct) (.+)", s.strip())
    if m:
        return f"{pre[m.group(1).lower()][_li(lang)]} {m.group(2)}"
    return s


def _compare(s: str, lang: str, form: str = "") -> str:
    """Comparison periods: 'previous month (Oct 2025)', 'same period last year (Nov 2024)', 'Same dates, previous month'.
    Bengali form 'gen' is used before তুলনায় ("আগের মাসের"), 'loc' before ছিল ("আগের মাসে")."""
    bn = lang == "bn"
    t = s.strip()
    m = re.fullmatch(r"(?i)(?:the )?previous (day|week|month|quarter|year)(?: \((.+)\))?", t)
    if m:
        lab = f" ({m.group(2)})" if m.group(2) else ""
        if bn:
            return f"আগের {_grain(m.group(1), lang, form if form in ('gen', 'loc') else '')}{lab}"
        return f"{_grain(m.group(1), lang, 'prev')}{lab}"
    m = re.fullmatch(r"(?i)(?:the )?same period last year(?: \((.+)\))?", t)
    if m:
        lab = f" ({m.group(1)})" if m.group(1) else ""
        return (f"গত বছরের একই সময়{ {'gen': 'ের', 'loc': 'ে'}.get(form, '') }{lab}" if bn
                else f"पिछले साल की इसी अवधि{lab}")
    m = re.fullmatch(r"(?i)same dates, previous (day|week|month|quarter|year)", t)
    if m:
        return (f"আগের {_grain(m.group(1), lang, 'gen')} একই তারিখ{ {'gen': 'ের', 'loc': 'ে'}.get(form, '') }" if bn
                else f"{_grain(m.group(1), lang, 'prev')} की वही तारीख़ें")
    m = re.fullmatch(r"(?i)this (day|week|month|quarter|year)", t)
    if m:
        if bn:
            return f"এই {_grain(m.group(1), lang, form if form in ('gen', 'loc') else '')}"
        return f"इस {_grain(m.group(1), lang, 'obl')}"
    if bn and form == "gen" and t:
        return f"{t}-এর"
    if bn and form == "loc" and t:
        return f"{t}-এ"
    return s


def _period(s: str, lang: str) -> str:
    """'Nov 2025 to date (through 15 Nov)' and plain period labels."""
    m = re.fullmatch(r"(.+) to date \(through (\d{1,2}) (\w+)\)", s.strip())
    if m:
        i = _MON_IDX.get(m.group(3).lower())
        mon = (MONTH_BN if lang == "bn" else MONTH_HI)[i] if i is not None else m.group(3)
        return f"{m.group(1)} ({m.group(2)} {mon} পর্যন্ত)" if lang == "bn" else f"{m.group(1)} ({m.group(2)} {mon} तक)"
    return s


def _mark_inner(s: str, lang: str) -> str:
    """The figure-and-direction inside a colour mark: 'up 12.3%' -> '12.3% বেড়েছে'."""
    bn = lang == "bn"
    t = s.strip()
    m = re.fullmatch(r"(up|down|rose|fell) ([\d.,]+%)", t)
    if m:
        upw = m.group(1) in ("up", "rose")
        return f"{m.group(2)} {'বেড়েছে' if upw else 'কমেছে'}" if bn else f"{m.group(2)} {'बढ़ा' if upw else 'घटा'}"
    m = re.fullmatch(r"(up|down|rose|fell) ([\d.,]+) percentage points", t)
    if m:
        upw = m.group(1) in ("up", "rose")
        return (f"{m.group(2)} শতাংশ-বিন্দু {'বেড়েছে' if upw else 'কমেছে'}" if bn
                else f"{m.group(2)} प्रतिशत अंक {'बढ़ा' if upw else 'घटा'}")
    m = re.fullmatch(r"(rising|falling|up|down) about ([\d.,]+%|[\d.,]+ percentage points) a (day|week|month|quarter|year)", t)
    if m:
        upw = m.group(1) in ("rising", "up")
        amt = m.group(2).replace(" percentage points", " শতাংশ-বিন্দু" if bn else " प्रतिशत अंक")
        if bn:
            return f"প্রতি {_grain(m.group(3), lang, 'loc')} প্রায় {amt} করে {'বাড়ছে' if upw else 'কমছে'}"
        return f"हर {_grain(m.group(3), lang, 'obl')} लगभग {amt} {'बढ़ रहा है' if upw else 'घट रहा है'}"
    if t == "unchanged":
        return "অপরিবর্তিত" if bn else "अपरिवर्तित"
    m = re.fullmatch(r"([+\-−]?[\d.,]+[KMB]?) pts", t)
    if m:
        return f"{m.group(1)} {'পয়েন্ট' if bn else 'अंक'}"
    return t                                             # a plain figure: 690.2K, +199.7K, 53%


def _bold_inner(s: str, lang: str) -> str:
    t = s.strip()
    if t in BOLD:
        return BOLD[t][_li(lang)]
    if t in MONTHS:
        return (MONTH_BN if lang == "bn" else MONTH_HI)[MONTHS.index(t)]
    m = re.fullmatch(r"([\d.]+) times", t)
    if m:
        return f"{m.group(1)} {'গুণ' if lang == 'bn' else 'गुना'}"
    c = _compare(t, lang)
    if c != t:
        return c
    if _MARK_OR_BOLD.search(t):                           # e.g. **{{good:up 42.0%}}**
        return _MARK_OR_BOLD.sub(lambda m: _wrap(m, lang), t)
    return _months(t, lang)                              # a date such as 04 Sep 2023; names are kept


# ------------------------------------------------------------------ sentence patterns
# (English, Bengali, Hindi). {name} captures any text; {name:a|b} one of the listed words (translated with ENUM).
# In the translations, {name|form} asks for a grammatical form: grain words take loc/gen (Bengali) or pl/obl/prev (Hindi).
# Slot names decide how a captured value is translated: m* measure, g* grain, prev* comparison, mon* month name;
# anything else keeps its text (names, figures), with months next to a year translated.
T = [
    # ---- metric cards (period over period)
    ("{m} is {v} for {p}, {ch} ({d}) compared with the {prev}, which was {pv}",
     "{p}-এ {m} {v}, যা {prev|gen} তুলনায় {ch} ({d}); তখন ছিল {pv}",
     "{p} में {m} {v} रहा, जो {prev} की तुलना में {ch} ({d}); तब यह {pv} था"),
    ("{m} is {v} for {p}, {ch} from {pv} in the {prev}",
     "{p}-এ {m} {v}; {prev|loc} ছিল {pv}, অর্থাৎ {ch}",
     "{p} में {m} {v} रहा; {prev} में यह {pv} था, यानी {ch}"),
    ("{m} is {v} for {p}, the same as the {prev}",
     "{p}-এ {m} {v}, {prev|gen} সমান",
     "{p} में {m} {v} रहा, {prev} के बराबर"),
    ("That is about {x} the earlier level", "অর্থাৎ আগের তুলনায় প্রায় {x}", "यानी पहले के मुकाबले लगभग {x}"),
    ("That is less than half the earlier level", "অর্থাৎ আগের অর্ধেকেরও কম", "यानी पहले के आधे से भी कम"),
    ("That is half the earlier level", "অর্থাৎ আগের অর্ধেক", "यानी पहले का आधा"),
    ("Excluding a one-off day on {d} ({x} vs a normal day) in the {w:current|earlier} period, the underlying change is {ch}",
     "{w} সময়ের {d}-এর একটি ব্যতিক্রমী দিন (সাধারণ দিনের তুলনায় {x}) বাদ দিলে আসল পরিবর্তন {ch}",
     "{w} अवधि के {d} के एक असामान्य दिन (सामान्य दिन की तुलना में {x}) को छोड़ दें तो असल बदलाव {ch} है"),
    ("With {b} booked in the first {n} of {n2} days and a typical day for each remaining weekday, {p} should land around {v} "
     "(likely {lo} – {hi}), {ch} on the full previous {g}",
     "{n2} দিনের প্রথম {n} দিনে {b} হয়েছে; বাকি দিনগুলো স্বাভাবিক ধরলে {p} শেষ হবে প্রায় {v}-এ (সম্ভবত {lo} – {hi}), যা আগের পুরো {g|gen} তুলনায় {ch}",
     "{n2} में से पहले {n} दिनों में {b} दर्ज हुआ; बाकी दिन सामान्य मानें तो {p} लगभग {v} पर खत्म होगा (संभवतः {lo} – {hi}), जो पिछले पूरे {g|obl} की तुलना में {ch} है"),
    ("With {b} booked in the first {n} of {n2} days and a typical day for each remaining weekday, {p} should land around {v} "
     "(likely {lo} – {hi})",
     "{n2} দিনের প্রথম {n} দিনে {b} হয়েছে; বাকি দিনগুলো স্বাভাবিক ধরলে {p} শেষ হবে প্রায় {v}-এ (সম্ভবত {lo} – {hi})",
     "{n2} में से पहले {n} दिनों में {b} दर्ज हुआ; बाकी दिन सामान्य मानें तो {p} लगभग {v} पर खत्म होगा (संभवतः {lo} – {hi})"),
    ("{m} reached {v} in {p}, well {ab:above|below} the expected range of {lo} – {hi} based on the recent trend ({ch} on the expected {e})",
     "{p}-এ {m} পৌঁছেছে {v}-এ, যা সাম্প্রতিক প্রবণতা অনুযায়ী প্রত্যাশিত সীমা {lo} – {hi}-এর অনেক {ab} (প্রত্যাশিত {e}-এর তুলনায় {ch})",
     "{p} में {m} {v} तक पहुँचा, जो हाल के रुझान के आधार पर अपेक्षित सीमा {lo} – {hi} से काफ़ी {ab} है (अपेक्षित {e} की तुलना में {ch})"),
    ("{m} reached {v} in {p}, well {ab:above|below} the expected range of {lo} – {hi} based on the recent trend",
     "{p}-এ {m} পৌঁছেছে {v}-এ, যা সাম্প্রতিক প্রবণতা অনুযায়ী প্রত্যাশিত সীমা {lo} – {hi}-এর অনেক {ab}",
     "{p} में {m} {v} तक पहुँचा, जो हाल के रुझान के आधार पर अपेक्षित सीमा {lo} – {hi} से काफ़ी {ab} है"),
    ("{p} was the highest {g} on record for {m} at {v}, beating {p2} ({v2})",
     "{p} ছিল {m}-এর রেকর্ড সর্বোচ্চ {g}: {v}, যা {p2}-কে ({v2}) ছাড়িয়ে গেছে",
     "{p} {m} का अब तक का सबसे ऊँचा {g} रहा: {v}, जिसने {p2} ({v2}) को पीछे छोड़ा"),
    ("{p} was the lowest {g} on record for {m} at {v}, below {p2} ({v2})",
     "{p} ছিল {m}-এর রেকর্ড সর্বনিম্ন {g}: {v}, {p2}-এর ({v2}) চেয়েও কম",
     "{p} {m} का अब तक का सबसे निचला {g} रहा: {v}, {p2} ({v2}) से भी कम"),
    ("Over the last {n} {g} {m} has been {ch}, after {ch2} in the {n2} {g2} before",
     "গত {n} {g|loc} {m} {ch}; তার আগের {n2} {g2|loc} ছিল {ch2}",
     "पिछले {n} {g|pl} में {m} {ch}, जबकि उससे पहले के {n2} {g2|pl} में {ch2}"),
    ("Over the last {n} complete {g}, {m} has been {ch} on average",
     "গত {n}টি পূর্ণ {g|loc} {m} গড়ে {ch}",
     "पिछले {n} पूरे {g|pl} में {m} औसतन {ch}"),
    ("Over the last {n} complete {g}, {m} has been flat, with no clear direction",
     "গত {n}টি পূর্ণ {g|loc} {m} মোটামুটি স্থির, কোনো স্পষ্ট দিক নেই",
     "पिछले {n} पूरे {g|pl} में {m} लगभग स्थिर रहा, कोई साफ़ दिशा नहीं"),
    ("By {dim}, the {w:increase|decrease} of {d} came mostly from {names} — {lead} alone accounts for {s} of it",
     "{dim} অনুযায়ী, {d} {w} বেশিরভাগ এসেছে {names} থেকে — শুধু {lead}-ই এর {s}",
     "{dim} के हिसाब से, {d} की {w} ज़्यादातर {names} से आई — अकेले {lead} का हिस्सा {s} है"),
    ("By {dim}, the {w:increase|decrease} of {d} came mostly from {names}",
     "{dim} অনুযায়ী, {d} {w} বেশিরভাগ এসেছে {names} থেকে",
     "{dim} के हिसाब से, {d} की {w} ज़्यादातर {names} से आई"),
    ("Partly offset by {names}", "আংশিকভাবে পুষিয়ে দিয়েছে {names}", "{names} ने इसे आंशिक रूप से संतुलित किया"),
    ("The net change of {d} hides larger shifts by {dim}: {a} went up while {b} went down",
     "{d}-এর মোট পরিবর্তনের আড়ালে {dim} অনুযায়ী বড় ওঠানামা আছে: {a} বেড়েছে, আর {b} কমেছে",
     "{d} के कुल बदलाव के पीछे {dim} के हिसाब से बड़े उतार-चढ़ाव छिपे हैं: {a} बढ़े, जबकि {b} घटे"),
    ("By {dim}, {a} {w:rose the most|fell the most|changed the least|fell the least} ({x}) and {b} "
     "{w2:rose the most|fell the most|changed the least|fell the least} ({y}) compared with the {prev}",
     "{prev|gen} তুলনায়, {dim} অনুযায়ী {a} {w} ({x}) এবং {b} {w2} ({y})",
     "{prev} की तुलना में, {dim} के हिसाब से {a} {w} ({x}) और {b} {w2} ({y})"),
    ("In {p}, {a} contributes {s} of {m} by {dim} ({every}), followed by {rest}",
     "{p}-এ {dim} অনুযায়ী {m}-এর {s} আসে {a} থেকে ({every}); এরপর {rest}",
     "{p} में {dim} के हिसाब से {m} का {s} {a} से आता है ({every}); इसके बाद {rest}"),
    ("In {p}, {a} contributes {s} of {m} by {dim} ({every})",
     "{p}-এ {dim} অনুযায়ী {m}-এর {s} আসে {a} থেকে ({every})",
     "{p} में {dim} के हिसाब से {m} का {s} {a} से आता है ({every})"),
    ("{a} accounts for {s} of {m} in {p} ({every})",
     "{p}-এ {m}-এর {s} আসে {a} থেকে ({every})",
     "{p} में {m} का {s} {a} से आता है ({every})"),
    ("Any change there moves the whole metric — the other {n} {dim} values share the rest",
     "ওখানে যেকোনো পরিবর্তন পুরো মেট্রিককে নাড়িয়ে দেয় — বাকিটা ভাগ করে নেয় {dim}-এর অন্য {n}টি মান",
     "वहाँ का कोई भी बदलाव पूरे मीट्रिक को हिला देता है — बाकी हिस्सा {dim} के अन्य {n} मानों में बँटा है"),
    # ---- card titles
    ("{m} is {w:up|down} {x} vs {prev}", "{prev|gen} তুলনায় {m} {x} {w}", "{prev} की तुलना में {m} {x} {w}"),
    ("{m} is flat vs {prev}", "{prev|gen} তুলনায় {m} স্থির", "{prev} की तुलना में {m} स्थिर"),
    ("{m} is on pace for {v} this {g}", "এই {g|loc} {m} প্রায় {v}-এর পথে", "इस {g|obl} {m} लगभग {v} की ओर"),
    ("{p} was unusually {w:high|low}", "{p} অস্বাভাবিক {w} ছিল", "{p} असामान्य रूप से {w} रहा"),
    ("Record high in {p}", "{p}-এ রেকর্ড সর্বোচ্চ", "{p} में रिकॉर्ड ऊँचाई"),
    ("Record low in {p}", "{p}-এ রেকর্ড সর্বনিম্ন", "{p} में रिकॉर्ड निचला स्तर"),
    ("{m} has turned upward", "{m} ঊর্ধ্বমুখী হয়েছে", "{m} ऊपर की ओर मुड़ा"),
    ("{m} has turned downward", "{m} নিম্নমুখী হয়েছে", "{m} नीचे की ओर मुड़ा"),
    ("{m} is {w:rising|falling} over the last {n} {g}", "গত {n} {g|loc} {m} {w}", "पिछले {n} {g|pl} में {m} {w}"),
    ("{m} is flat over the last {n} {g}", "গত {n} {g|loc} {m} স্থির", "पिछले {n} {g|pl} में {m} स्थिर है"),
    ("{a} drove the drop in {m}", "{m}-এর পতনের মূল কারণ {a}", "{m} की गिरावट की मुख्य वजह {a}"),
    ("{a} drove {m}", "{m}-এর বৃদ্ধির মূল চালক {a}", "{m} की बढ़त की मुख्य वजह {a}"),
    ("Big offsetting moves by {dim}", "{dim} অনুযায়ী বড় পাল্টাপাল্টি ওঠানামা", "{dim} के हिसाब से बड़े उलटे-सीधे बदलाव"),
    ("{a} moved the most", "{a} সবচেয়ে বেশি বদলেছে", "{a} में सबसे ज़्यादा बदलाव"),
    ("{a} is the top contributor", "সবচেয়ে বড় অবদান {a}-এর", "सबसे बड़ा योगदान {a} का"),
    ("{m} depends heavily on {a}", "{m} অনেকটাই {a}-এর উপর নির্ভরশীল", "{m} काफ़ी हद तक {a} पर निर्भर है"),
    ("vs {prev}", "{prev|gen} তুলনায়", "{prev} की तुलना में"),
    ("· {t} · by {g}", "· {t} · {g} অনুযায়ী", "· {t} · {g} के हिसाब से"),
    # ---- trends
    ("{m} is {tr} over {n} {g}", "{n} {g} ধরে {m} {tr}", "{n} {g|pl} से {m} {tr} है"),
    ("{m} moved from {a} ({p1}) to {b} ({p2}): {ch}", "{m} {a} ({p1}) থেকে {b} ({p2})-এ পৌঁছেছে: {ch}",
     "{m} {a} ({p1}) से {b} ({p2}) तक पहुँचा: {ch}"),
    ("Peak {g}: {p1} at {v1}; lowest: {p2} at {v2}", "সর্বোচ্চ {g}: {p1}, {v1}; সর্বনিম্ন: {p2}, {v2}",
     "सबसे ऊँचा {g}: {p1}, {v1}; सबसे निचला: {p2}, {v2}"),
    ("Overall a {st:steady|moderate|noisy, weak} {dr:upward|downward} trend: {rest}",
     "সামগ্রিকভাবে একটি {st} {dr} প্রবণতা: {rest}", "कुल मिलाकर एक {st}, {dr} रुझान: {rest}"),
    ("A one-off day on {d} ({x} vs a normal day) is left out of the trend and momentum figures",
     "{d}-এর একটি ব্যতিক্রমী দিন (সাধারণ দিনের তুলনায় {x}) প্রবণতা ও গতির হিসাব থেকে বাদ রাখা হয়েছে",
     "{d} का एक असामान्य दिन (सामान्य दिन की तुलना में {x}) रुझान और रफ़्तार के आँकड़ों से बाहर रखा गया है"),
    ("Momentum: the last {n} {g} average {v}, {ch} on the {n2} before ({w:accelerating|slowing|flat})",
     "গতি: শেষ {n} {g|gen} গড় {v}, আগের {n2} {g|gen} তুলনায় {ch} ({w})",
     "रफ़्तार: पिछले {n} {g|pl} का औसत {v}, उससे पहले के {n2} की तुलना में {ch} ({w})"),
    ("Seasonality: {mon} is typically strongest ({x} above an average month); {mon2} is weakest",
     "মৌসুমি ধরন: সাধারণত {mon} সবচেয়ে ভালো যায় (গড় মাসের চেয়ে {x} বেশি); {mon2} সবচেয়ে দুর্বল",
     "मौसमी पैटर्न: आम तौर पर {mon} सबसे मज़बूत रहता है (औसत महीने से {x} ज़्यादा); {mon2} सबसे कमज़ोर"),
    ("Biggest jump: {p} ({ch} on the previous {g})", "সবচেয়ে বড় লাফ: {p} (আগের {g|gen} তুলনায় {ch})",
     "सबसे बड़ी छलांग: {p} ({g|prev} की तुलना में {ch})"),
    ("Note: {p} looks incomplete (data ends {d}…), so it is excluded from the change figures",
     "দ্রষ্টব্য: {p} অসম্পূর্ণ মনে হচ্ছে (ডেটা শেষ {d}…), তাই পরিবর্তনের হিসাবে ধরা হয়নি",
     "ध्यान दें: {p} अधूरा लगता है (डेटा {d} को खत्म…), इसलिए बदलाव के आँकड़ों में शामिल नहीं"),
    ("Fastest growing {dim}: {a} ({ch} start→end); slowest: {b} ({ch2})",
     "সবচেয়ে দ্রুত বেড়েছে এমন {dim}: {a} (শুরু→শেষ {ch}); সবচেয়ে ধীর: {b} ({ch2})",
     "सबसे तेज़ बढ़ने वाला {dim}: {a} (शुरू→अंत {ch}); सबसे धीमा: {b} ({ch2})"),
    ("Latest full {g} ({p}): {v}, {ch} vs the previous {g2}",
     "সর্বশেষ পূর্ণ {g} ({p}): {v}, আগের {g2|gen} তুলনায় {ch}",
     "आख़िरी पूरा {g} ({p}): {v}, {g2|prev} की तुलना में {ch}"),
    # ---- breakdowns and rankings
    ("{a} leads {dim} with {v}, which is {s} of the total", "{dim}-এ শীর্ষে {a}: {v}, যা মোটের {s}",
     "{dim} में {a} सबसे आगे है: {v}, जो कुल का {s} है"),
    ("{a} is {s} ahead of runner-up {b} ({v})", "{a} দ্বিতীয় স্থানের {b}-এর ({v}) চেয়ে {s} এগিয়ে",
     "{a} दूसरे स्थान पर रहे {b} ({v}) से {s} आगे है"),
    ("Lowest is {a} at {v} — the leader is {x}× bigger", "সবচেয়ে কম {a}: {v} — শীর্ষজন {x} গুণ বড়",
     "सबसे कम {a}: {v} — सबसे आगे वाला {x} गुना बड़ा है"),
    ("Lowest is {a} at {v}", "সবচেয়ে কম {a}: {v}", "सबसे कम {a}: {v}"),
    ("{a} has the {w:highest|lowest} {m} at {v}", "{a}-এর {m} {w}: {v}", "{a} का {m} {w} है: {v}"),
    ("{m} by {dim}: {a} leads", "{dim} অনুযায়ী {m}: শীর্ষে {a}", "{dim} के हिसाब से {m}: सबसे आगे {a}"),
    ("{w:Top|Bottom} {n} {dim} by {m}", "{m} অনুযায়ী {w} {n} {dim}", "{m} के हिसाब से {w} {n} {dim}"),
    ("Together they account for {s} of the total {v} across {n} {dim} values",
     "মিলিয়ে এরা {n}টি {dim} মানের মোট {v}-এর {s}", "कुल मिलाकर ये {n} {dim} मानों के कुल {v} का {s} हैं"),
    ("#1 {a} ({v1}) vs #{n} {b} ({v2})", "#1 {a} ({v1}) বনাম #{n} {b} ({v2})", "#1 {a} ({v1}) बनाम #{n} {b} ({v2})"),
    ("The average {dim} sits at {v}; {k} of these are {ab:above|below} it",
     "গড় {dim} {v}; এদের মধ্যে {k}টি এর {ab}", "औसत {dim} {v} है; इनमें से {k} इससे {ab} हैं"),
    ("{a} ranks #{r} of {n} {dim} values", "{n}টি {dim} মানের মধ্যে {a}-এর স্থান #{r}", "{n} {dim} मानों में {a} का स्थान #{r} है"),
    ("Biggest contributor by {dim}: {a} ({s})", "{dim} অনুযায়ী সবচেয়ে বড় অবদান: {a} ({s})", "{dim} के हिसाब से सबसे बड़ा योगदान: {a} ({s})"),
    ("Strongest combination: {a} × {b} ({v})", "সবচেয়ে শক্তিশালী জুটি: {a} × {b} ({v})", "सबसे मज़बूत जोड़ी: {a} × {b} ({v})"),
    ("No {x} was named, so I grouped by {dim}", "কোনো {x} বলা হয়নি, তাই {dim} অনুযায়ী ভাগ করেছি",
     "कोई {x} नहीं बताया गया, इसलिए {dim} के हिसाब से बाँटा"),
    ("That is {x} — the rest comes from other segments/periods", "অর্থাৎ {x} — বাকিটা অন্য অংশ/সময় থেকে",
     "यानी {x} — बाकी दूसरे हिस्सों/अवधियों से आता है"),
    # ---- comparisons
    ("{m}: {a} is {ch} vs {b} ({v1} vs {v2})", "{m}: {b}-এর তুলনায় {a} {ch} ({v1} বনাম {v2})",
     "{m}: {b} की तुलना में {a} {ch} ({v1} बनाम {v2})"),
    ("{a} beats {b} on {m} by {v} ({s} higher)", "{m}-এ {a} {b}-কে {v} ব্যবধানে ছাড়িয়ে গেছে ({s} বেশি)",
     "{m} में {a} ने {b} को {v} से पीछे छोड़ा ({s} ज़्यादा)"),
    ("{a} beats {b} on {m} by {v}", "{m}-এ {a} {b}-কে {v} ব্যবধানে ছাড়িয়ে গেছে", "{m} में {a} ने {b} को {v} से पीछे छोड़ा"),
    ("On {m}: {a} {v1} vs {b} {v2} ({ch})", "{m}-এ: {a} {v1} বনাম {b} {v2} ({ch})", "{m} पर: {a} {v1} बनाम {b} {v2} ({ch})"),
    ("{a} was ahead of {b} in {k} of {n} {g}", "{n}টি {g|gen} মধ্যে {k}টিতে {a} এগিয়ে ছিল {b}-এর চেয়ে",
     "{n} में से {k} {g|pl} में {a}, {b} से आगे रहा"),
    ("Compared {r1} with {r2} so both periods cover the same days",
     "{r1}-কে {r2}-এর সঙ্গে তুলনা করা হয়েছে, যাতে দুই সময়েই একই দিন থাকে",
     "{r1} की तुलना {r2} से की गई, ताकि दोनों अवधियों में एक जैसे दिन हों"),
    # ---- distributions, relationships, drivers
    ("Typical {m} is {v} (median); half of all records fall between {a} and {b}",
     "সাধারণ {m} {v} (মধ্যমা); অর্ধেক রেকর্ড {a} থেকে {b}-এর মধ্যে", "आम तौर पर {m} {v} है (माध्यिका); आधे रिकॉर्ड {a} और {b} के बीच हैं"),
    ("The distribution is {sk} (skew {x}): the mean ({a}) is pulled {ab:above|below} the median by a few {sz:large|small} values",
     "বণ্টনটি {sk} (skew {x}): কয়েকটি {sz} মানের কারণে গড় ({a}) মধ্যমার {ab} সরে গেছে",
     "वितरण {sk} है (skew {x}): कुछ {sz} मानों की वजह से औसत ({a}) माध्यिका से {ab} खिंच गया है"),
    ("The distribution is fairly symmetric (skew {x})", "বণ্টনটি মোটামুটি সুষম (skew {x})", "वितरण लगभग संतुलित है (skew {x})"),
    ("{n} outlier records ({s}) sit outside {a} – {b}", "{n}টি ব্যতিক্রমী রেকর্ড ({s}) {a} – {b}-এর বাইরে",
     "{n} असामान्य रिकॉर्ड ({s}) {a} – {b} के बाहर हैं"),
    ("The top 10% of records hold {s} of total {m}", "শীর্ষ 10% রেকর্ডে মোট {m}-এর {s}", "शीर्ष 10% रिकॉर्ड में कुल {m} का {s} है"),
    ("{s} of records have a negative {m}", "{s} রেকর্ডে {m} ঋণাত্মক", "{s} रिकॉर्ड में {m} ऋणात्मक है"),
    ("There is {st} {pn:positive|negative} relationship between {x} and {y} (r = {r})",
     "{x} ও {y}-এর মধ্যে {st} {pn} সম্পর্ক আছে (r = {r})", "{x} और {y} के बीच {st} {pn} संबंध है (r = {r})"),
    ("Each +1 in {x} goes with about {v} in {y} on average (linear fit; R² = {r})",
     "{x}-এ প্রতি +1-এর সঙ্গে গড়ে {y}-এ প্রায় {v} (রৈখিক ফিট; R² = {r})",
     "{x} में हर +1 के साथ {y} में औसतन लगभग {v} (रैखिक फ़िट; R² = {r})"),
    ("Rank correlation is {r}, so the link is more consistent than linear",
     "র‍্যাঙ্ক সহসম্পর্ক {r}, তাই যোগসূত্রটি সরলরৈখিকের চেয়েও বেশি ধারাবাহিক", "रैंक सहसंबंध {r} है, इसलिए यह संबंध सीधी रेखा से ज़्यादा लगातार है"),
    ("Rank correlation is {r}, so the link is driven by a few extreme points",
     "র‍্যাঙ্ক সহসম্পর্ক {r}, তাই যোগসূত্রটি কয়েকটি চরম মানের উপর নির্ভর করছে", "रैंक सहसंबंध {r} है, इसलिए यह संबंध कुछ चरम बिंदुओं पर टिका है"),
    ("Rows in the lowest quarter of {x} average {a} {y}; the highest quarter averages {b}",
     "{x}-এর সবচেয়ে নিচের চতুর্থাংশের সারিতে গড় {y} {a}; সবচেয়ে উপরের চতুর্থাংশে {b}",
     "{x} के सबसे निचले चौथाई हिस्से की पंक्तियों में औसत {y} {a} है; सबसे ऊपरी चौथाई में {b}"),
    ("{a} and {b} move together ({lk:a very strong|a strong|a moderate|a weak|no meaningful} link, r = {r})",
     "{a} ও {b} একসঙ্গে ওঠানামা করে ({lk} যোগসূত্র, r = {r})", "{a} और {b} साथ-साथ चलते हैं ({lk} संबंध, r = {r})"),
    ("{a} ↔ {b}: {lk:a very strong|a strong|a moderate|a weak|no meaningful} {pn:positive|negative} link (r = {r})",
     "{a} ↔ {b}: {lk} {pn} যোগসূত্র (r = {r})", "{a} ↔ {b}: {lk} {pn} संबंध (r = {r})"),
    ("Strongest relationship: {a} and {b} (r = {r})", "সবচেয়ে জোরালো সম্পর্ক: {a} ও {b} (r = {r})", "सबसे मज़बूत संबंध: {a} और {b} (r = {r})"),
    ("Top drivers of {t}: {list}", "{t}-এর প্রধান চালক: {list}", "{t} के मुख्य कारक: {list}"),
    ("{f} — {s} of the model's importance; {lk:a very strong|a strong|a moderate|a weak|no meaningful} {pn:positive|negative} link (r = {r})",
     "{f} — মডেলের গুরুত্বের {s}; {lk} {pn} যোগসূত্র (r = {r})", "{f} — मॉडल में {s} महत्व; {lk} {pn} संबंध (r = {r})"),
    ("{f} — {s} importance; average {t} ranges from {a} ({x}) to {b} ({y})",
     "{f} — গুরুত্ব {s}; গড় {t} {a} ({x}) থেকে {b} ({y}) পর্যন্ত", "{f} — महत्व {s}; औसत {t} {a} ({x}) से {b} ({y}) तक"),
    ("A random-forest model built on these fields explains about {s} of the variation in {t} (in-sample)",
     "এই ফিল্ডগুলো দিয়ে তৈরি একটি র‍্যান্ডম-ফরেস্ট মডেল {t}-এর ওঠানামার প্রায় {s} ব্যাখ্যা করে (নমুনার ভিতরে)",
     "इन फ़ील्ड से बना रैंडम-फ़ॉरेस्ट मॉडल {t} के उतार-चढ़ाव का लगभग {s} समझाता है (नमूने के भीतर)"),
    # ---- anomalies and forecasts
    ("Found {n} unusual {g} in {m}", "{m}-এ {n}টি অস্বাভাবিক {g} পাওয়া গেছে", "{m} में {n} असामान्य {g|pl} मिले"),
    ("{k:Spike|Drop} on {d}: {v} vs ~{e} expected ({ch})", "{d}-এ {k}: {v}, প্রত্যাশিত ছিল ~{e} ({ch})",
     "{d} को {k}: {v}, जबकि अपेक्षा ~{e} की थी ({ch})"),
    ("The biggest anomaly ({p}) was driven mostly by {dim} = {a}", "সবচেয়ে বড় অস্বাভাবিকতার ({p}) মূল কারণ {dim} = {a}",
     "सबसे बड़ी असामान्यता ({p}) मुख्य रूप से {dim} = {a} की वजह से थी"),
    ("Forecast: {v} {m} over the next {n} {g} ({ch} vs the same {n2} {g2} a year earlier)",
     "পূর্বাভাস: আগামী {n} {g|loc} {m} হবে {v} (এক বছর আগের একই {n2} {g2|gen} তুলনায় {ch})",
     "पूर्वानुमान: अगले {n} {g|pl} में {m} {v} (एक साल पहले के उन्हीं {n2} {g2|pl} की तुलना में {ch})"),
    ("Forecast: {v} {m} over the next {n} {g} ({ch} vs the previous {n2} {g2})",
     "পূর্বাভাস: আগামী {n} {g|loc} {m} হবে {v} (আগের {n2} {g2|gen} তুলনায় {ch})",
     "पूर्वानुमान: अगले {n} {g|pl} में {m} {v} (पिछले {n2} {g2|pl} की तुलना में {ch})"),
    (r"Next {g} ({p}): about {v}, likely between {a} and {b}{rest:(?: \(.*\))?}",
     "আগামী {g} ({p}): প্রায় {v}, সম্ভবত {a} থেকে {b}-এর মধ্যে{rest}", "अगला {g} ({p}): लगभग {v}, संभवतः {a} और {b} के बीच{rest}"),
    ("Highest forecast {g}: {p} ({v})", "সর্বোচ্চ পূর্বাভাসের {g}: {p} ({v})", "सबसे ऊँचे पूर्वानुमान वाला {g}: {p} ({v})"),
    ("Compared with the same {n} {g} a year earlier: {ch}", "এক বছর আগের একই {n} {g|gen} তুলনায়: {ch}",
     "एक साल पहले के उन्हीं {n} {g|pl} की तुलना में: {ch}"),
    ("A repeating seasonal pattern is built into the forecast; vs the previous {n} {g}: {ch}",
     "পূর্বাভাসে নিয়মিত মৌসুমি ধরন ধরা আছে; আগের {n} {g|gen} তুলনায়: {ch}",
     "पूर्वानुमान में दोहराया जाने वाला मौसमी पैटर्न शामिल है; पिछले {n} {g|pl} की तुलना में: {ch}"),
    ("Model chosen by backtest: {mname}", "পরীক্ষা করে বেছে নেওয়া মডেল: {mname}", "जाँच के आधार पर चुना गया मॉडल: {mname}"),
    ("Tested on the last {n} {g} it was off by {s} on average — {q} accuracy",
     "শেষ {n} {g|loc} যাচাই করে দেখা গেছে গড়ে {s} ভুল — নির্ভুলতা {q}",
     "पिछले {n} {g|pl} पर जाँचने पर यह औसतन {s} चूका — सटीकता {q}"),
    ("Also tested: {list}", "আরও যাচাই করা হয়েছে: {list}", "इनकी भी जाँच हुई: {list}"),
    ("Left out of the model: a one-off day on {d} ({x} vs a normal day) and {n} other one-off day",
     "মডেল থেকে বাদ: {d}-এর একটি ব্যতিক্রমী দিন (সাধারণ দিনের তুলনায় {x}) এবং আরও {n}টি এমন দিন",
     "मॉडल से बाहर: {d} का एक असामान्य दिन (सामान्य दिन की तुलना में {x}) और {n} ऐसा ही दिन"),
    ("Left out of the model: a one-off day on {d} ({x} vs a normal day) and {n} other one-off days",
     "মডেল থেকে বাদ: {d}-এর একটি ব্যতিক্রমী দিন (সাধারণ দিনের তুলনায় {x}) এবং আরও {n}টি এমন দিন",
     "मॉडल से बाहर: {d} का एक असामान्य दिन (सामान्य दिन की तुलना में {x}) और {n} ऐसे ही दिन"),
    ("Left out of the model: a one-off day on {d} ({x} vs a normal day)",
     "মডেল থেকে বাদ: {d}-এর একটি ব্যতিক্রমী দিন (সাধারণ দিনের তুলনায় {x})",
     "मॉडल से बाहर: {d} का एक असामान्य दिन (सामान्य दिन की तुलना में {x})"),
    ("{p} is in progress: {b} booked in the first {n} of {n2} days, on pace for about {v} (likely {rng})",
     "{p} চলছে: {n2} দিনের প্রথম {n} দিনে {b} হয়েছে, এগোচ্ছে প্রায় {v}-এর দিকে (সম্ভবত {rng})",
     "{p} जारी है: {n2} में से पहले {n} दिनों में {b} दर्ज हुआ, लगभग {v} की ओर बढ़ रहा है (संभवतः {rng})"),
    # ---- table overviews
    ("{t}: {n} records, total {m} {v}", "{t}: {n}টি রেকর্ড, মোট {m} {v}", "{t}: {n} रिकॉर्ड, कुल {m} {v}"),
    ("{t} has {n} rows and {k} columns", "{t}-এ {n}টি সারি ও {k}টি কলাম", "{t} में {n} पंक्तियाँ और {k} कॉलम हैं"),
    ("Measures (numbers I can add up): {list}", "পরিমাপ (যে সংখ্যা যোগ করা যায়): {list}", "माप (जिन संख्याओं को जोड़ा जा सकता है): {list}"),
    ("Dimensions (categories to group by): {list}", "মাত্রা (যে শ্রেণিতে ভাগ করা যায়): {list}", "आयाम (जिन श्रेणियों में बाँटा जा सकता है): {list}"),
    ("Date columns: {list}", "তারিখের কলাম: {list}", "तारीख़ वाले कॉलम: {list}"),
    ("Across {n} records the average {m} is {a} (median {b})", "{n}টি রেকর্ডে গড় {m} {a} (মধ্যমা {b})",
     "{n} रिकॉर्ड में औसत {m} {a} है (माध्यिका {b})"),
    # ---- chart captions
    (r"{a} went from {v1} in {p1} to {v2} in {p2}, {ch} overall{t:(?: \(.*?\))?}; the peak was {pk} in {p3}",
     "{a} {p1}-এ {v1} থেকে {p2}-এ {v2}-তে পৌঁছেছে, সব মিলিয়ে {ch}{t}; সর্বোচ্চ ছিল {p3}-এ {pk}",
     "{a} {p1} में {v1} से {p2} में {v2} तक पहुँचा, कुल मिलाकर {ch}{t}; सबसे ऊँचा स्तर {p3} में {pk} था"),
    (r"{a} went from {v1} in {p1} to {v2} in {p2}, {ch} overall{t:(?: \(.*?\))?}",
     "{a} {p1}-এ {v1} থেকে {p2}-এ {v2}-তে পৌঁছেছে, সব মিলিয়ে {ch}{t}",
     "{a} {p1} में {v1} से {p2} में {v2} तक पहुँचा, कुल मिलाकर {ch}{t}"),
    ("{a} {ch}, from {v1} in {p1} to {v2} in {p2}; the peak was {pk} in {p3}",
     "{a} {p1}-এর {v1} থেকে {p2}-এর {v2}: {ch}; সর্বোচ্চ ছিল {p3}-এ {pk}",
     "{a} {p1} के {v1} से {p2} के {v2} तक: {ch}; सबसे ऊँचा स्तर {p3} में {pk} था"),
    ("{a} {ch}, from {v1} in {p1} to {v2} in {p2}", "{a} {p1}-এর {v1} থেকে {p2}-এর {v2}: {ch}", "{a} {p1} के {v1} से {p2} के {v2} तक: {ch}"),
    ("{a} is highest at {v} ({s} of the {n} shown, {every}); {b} is lowest at {v2}, so {a2} is about {x} {b2}",
     "{a} সবচেয়ে বেশি: {v} (দেখানো {n}টির মধ্যে {s}, {every}); {b} সবচেয়ে কম: {v2}, অর্থাৎ {a2} প্রায় {b2}-এর {x}",
     "{a} सबसे ऊपर: {v} (दिखाए गए {n} में से {s}, {every}); {b} सबसे नीचे: {v2}, यानी {a2} लगभग {b2} का {x}"),
    ("{a} is highest at {v} ({s} of the {n} shown, {every}); {b} is lowest at {v2}",
     "{a} সবচেয়ে বেশি: {v} (দেখানো {n}টির মধ্যে {s}, {every}); {b} সবচেয়ে কম: {v2}",
     "{a} सबसे ऊपर: {v} (दिखाए गए {n} में से {s}, {every}); {b} सबसे नीचे: {v2}"),
    ("{a} is highest at {v}; {b} is lowest at {v2}, so {a2} is about {x} {b2}",
     "{a} সবচেয়ে বেশি: {v}; {b} সবচেয়ে কম: {v2}, অর্থাৎ {a2} প্রায় {b2}-এর {x}",
     "{a} सबसे ऊपर: {v}; {b} सबसे नीचे: {v2}, यानी {a2} लगभग {b2} का {x}"),
    ("{a} is highest at {v}; {b} is lowest at {v2}", "{a} সবচেয়ে বেশি: {v}; {b} সবচেয়ে কম: {v2}", "{a} सबसे ऊपर: {v}; {b} सबसे नीचे: {v2}"),
    # ---- chart titles and KPI labels
    ("{m}: actuals and {n}-{g} forecast", "{m}: প্রকৃত ও {n}-{g|gen} পূর্বাভাস", "{m}: वास्तविक और {n}-{g} का पूर्वानुमान"),
    ("{m} by {g:day|week|month|quarter|year|period} with anomalies", "{g} অনুযায়ী {m}, অস্বাভাবিকতা সহ",
     "{g} के हिसाब से {m}, असामान्यताओं के साथ"),
    ("{m} by {g:day|week|month|quarter|year|period} — top {n} {dim}", "{g} অনুযায়ী {m} — শীর্ষ {n} {dim}",
     "{g} के हिसाब से {m} — शीर्ष {n} {dim}"),
    ("{m:[^:;,.]+} by {x:[^:;,. ]+} and {y:[^:;,. ]+}", "{x} ও {y} অনুযায়ী {m}", "{x} और {y} के हिसाब से {m}"),
    ("{m:[^:;,.]+} by {x:[^:;,.]+}", "{x} অনুযায়ী {m}", "{x} के हिसाब से {m}"),
    ("{m} — {a} vs {b}", "{m} — {a} বনাম {b}", "{m} — {a} बनाम {b}"),
    ("Distribution of {m} (middle 99%)", "{m}-এর বণ্টন (মাঝের 99%)", "{m} का वितरण (बीच का 99%)"),
    ("What drives {t} (feature importance)", "{t}-কে কী চালায় (ফিচারের গুরুত্ব)", "{t} को क्या चलाता है (फ़ीचर का महत्व)"),
    ("{m} (all {dim})", "{m} (সব {dim})", "{m} (सभी {dim})"),
    ("Next {n} {g} ({w:total|average})", "আগামী {n} {g} ({w})", "अगले {n} {g|npl} ({w})"),
    ("This {g} (on pace)", "এই {g} (যে গতিতে চলছে)", "यह {g} (मौजूदा रफ़्तार से)"),
    ("{v} booked so far", "এখন পর্যন্ত {v}", "अब तक {v}"),
    ("tested on last {n} {g}", "শেষ {n} {g|loc} যাচাই", "पिछले {n} {g|pl} पर जाँचा"),
    ("Leader: {a}", "শীর্ষে: {a}", "सबसे आगे: {a}"),
    ("{s} share", "{s} অংশ", "{s} हिस्सा"),
    ("{s} of all data", "সব ডেটার {s}", "पूरे डेटा का {s}"),
    ("{s} of all", "সবের {s}", "कुल का {s}"),
    ("{dim} values", "{dim}-এর মান", "{dim} के मान"),
    ("{y:[^ ]+} vs {x:[^ ]+}", "{y} বনাম {x}", "{y} बनाम {x}"),
    ("{k} metrics moving the wrong way · latest period vs previous", "{k}টি মেট্রিক ভুল দিকে যাচ্ছে · সর্বশেষ সময় বনাম আগের",
     "{k} मीट्रिक ग़लत दिशा में जा रहे हैं · ताज़ा अवधि बनाम पिछली"),
    ("1 metric moving the wrong way · latest period vs previous", "1টি মেট্রিক ভুল দিকে যাচ্ছে · সর্বশেষ সময় বনাম আগের",
     "1 मीट्रिक ग़लत दिशा में जा रहा है · ताज़ा अवधि बनाम पिछली"),
    ("all big movers are positive · latest period vs previous", "সব বড় পরিবর্তনই ইতিবাচক · সর্বশেষ সময় বনাম আগের",
     "सभी बड़े बदलाव सकारात्मक हैं · ताज़ा अवधि बनाम पिछली"),
    ("Show {n} more insights", "আরও {n}টি ইনসাইট দেখুন", "{n} और इनसाइट देखें"),
    ("Show {n} more insight", "আরও {n}টি ইনসাইট দেখুন", "{n} और इनसाइट देखें"),
    ("Checked against your data: {n} statement with figures that didn't match was left out",
     "আপনার ডেটার সঙ্গে মিলিয়ে দেখা হয়েছে: সংখ্যা না মেলায় {n}টি বক্তব্য বাদ দেওয়া হয়েছে",
     "आपके डेटा से मिलाकर जाँचा गया: आँकड़े न मिलने पर {n} बात हटा दी गई"),
    ("Checked against your data: {n} statements with figures that didn't match were left out",
     "আপনার ডেটার সঙ্গে মিলিয়ে দেখা হয়েছে: সংখ্যা না মেলায় {n}টি বক্তব্য বাদ দেওয়া হয়েছে",
     "आपके डेटा से मिलाकर जाँचा गया: आँकड़े न मिलने पर {n} बातें हटा दी गईं"),
    # ---- last resort: a measure and its value ("Total sales: **14.69M**")
    ("{m:(?:Total|Average|Avg|Median|Number of|Count of|Max|Min|Distinct) [^:]+}: {v}", "{m}: {v}", "{m}: {v}"),
    (r"{m:(?:Total|Average|Avg|Median|Max|Min|Distinct) [\w &/%-]+}", "{m}", "{m}"),
    (r"{m:(?:Number|Count) of [\w &/%-]+}", "{m}", "{m}"),
]

_SLOT = re.compile(r"\{(\w+)(?::([^}]*))?\}")


def _compile(en: str):
    out, pos = [], 0
    for m in _SLOT.finditer(en):
        out.append(re.escape(en[pos:m.start()]))
        alts = m.group(2)
        if alts is None:
            out.append(f"(?P<{m.group(1)}>.+?)")
        elif any(c in alts for c in "()[]?+*\\"):
            out.append(f"(?P<{m.group(1)}>{alts})")                       # a raw pattern
        else:
            out.append(f"(?P<{m.group(1)}>" + "|".join(re.escape(a) for a in alts.split("|")) + ")")
        pos = m.end()
    out.append(re.escape(en[pos:]))
    enums = {m.group(1) for m in _SLOT.finditer(en) if m.group(2) and not any(c in m.group(2) for c in "()[]?+*\\")}
    return re.compile("^" + "".join(out) + "$"), enums


_COMPILED = [(_compile(en), bn, hi) for en, bn, hi in T]
_OUT_SLOT = re.compile(r"\{(\w+)(?:\|(\w+))?\}")


def _value(name: str, val: str, lang: str, form: str | None, enum: bool) -> str:
    if enum and val in ENUM:
        return ENUM[val][_li(lang)]
    if name.startswith("m") and not name.startswith("mon") and not name.startswith("mname"):
        val = _measure(val, lang)
    elif name.startswith("g"):
        return _grain(val, lang, form or "")
    elif name.startswith("prev"):
        val = _compare(val, lang, form or "")
    elif name.startswith("mon"):
        return _months(val, lang, True)
    elif name.startswith("p"):
        val = _period(val, lang)
    else:
        val = _compare(val, lang)
        val = re.sub(r"(\d) pts\b", r"\1 " + ("পয়েন্ট" if lang == "bn" else "अंक"), val)
    return val


# ------------------------------------------------------------------ marks and bold
_MARK_OR_BOLD = re.compile(r"\{\{(good|bad):(.+?)\}\}|\*\*(.+?)\*\*")
_HOLD = "{}"
_HOLD_RE = re.compile("(\\d+)")


def _wrap(m, lang: str) -> str:
    if m.group(1):
        return f"{{{{{m.group(1)}:{_mark_inner(m.group(2), lang)}}}}}"
    return f"**{_bold_inner(m.group(3), lang)}**"


def _sentence(s: str, lang: str) -> str | None:
    """One English sentence (placeholders for marks) in Bengali or Hindi, or None when no pattern fits."""
    end = ""
    body = s.strip()
    if body.endswith("."):
        body, end = body[:-1], "।"
    for pat, rep in PHRASES:
        body = re.sub(pat, rep[_li(lang)], body)
    if end and body + "." in LABELS:
        return LABELS[body + "."][_li(lang)]
    if body in LABELS:
        return LABELS[body][_li(lang)] + end
    for (rx, enums), bn, hi in _COMPILED:
        m = rx.match(body)
        if not m:
            continue
        vals = m.groupdict()
        tmpl = bn if lang == "bn" else hi
        out = _OUT_SLOT.sub(lambda x: _value(x.group(1), vals[x.group(1)] or "", lang, x.group(2), x.group(1) in enums), tmpl)
        return _months(out, lang) + end
    # a short label: a period ("Nov 2025"), a comparison ("previous month (Oct 2025)") or a name from the data ("Online")
    c = _compare(body, lang)
    if c != body:
        return _months(c, lang) + end
    if _PERIOD_LABEL.fullmatch(body):
        return _months(body, lang) + end
    if not end and _NAME.fullmatch(body):
        return body
    return None


_PERIOD_LABEL = re.compile(r"(?:\d{1,2} )?[A-Z][a-z]{2,8} \d{4}|\d{4}(?: Q[1-4])?")
_NAME = re.compile(r"[^\d.:;!?()]{1,40}")                 # up to a few words, no figures or punctuation: a name from the data


_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z#])")


def translate_one(text: str, lang: str) -> str | None:
    """The whole text in Bengali or Hindi, or None if any sentence has no built-in translation."""
    if lang not in LANGS:
        raise ValueError("Choose Bengali (bn) or Hindi (hi).")
    if not text or not text.strip():
        return text
    held: list[str] = []

    def hold(m):
        held.append(_wrap(m, lang))
        return _HOLD.format(len(held) - 1)
    skel = _MARK_OR_BOLD.sub(hold, text.strip())
    parts = []
    for sent in _SPLIT.split(skel):
        t = _sentence(sent, lang)
        if t is None:
            return None
        parts.append(t)
    out = " ".join(parts)
    return _HOLD_RE.sub(lambda m: held[int(m.group(1))], out)


def translate(texts: list[str], lang: str) -> tuple[list[str | None], int]:
    """Built-in translations, None where there is none; and how many were translated."""
    out = [translate_one(t, lang) for t in texts]
    return out, sum(1 for t in out if t is not None)
