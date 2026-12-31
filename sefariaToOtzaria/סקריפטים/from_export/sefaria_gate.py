# -*- coding: utf-8 -*-
"""1497 — שער לעדכון ספריא: נבדק לפני שנכלל, ולא אחריו.

המקרה: כרך «משנת ארץ ישראל — כלים» נכנס בעדכון ספריא האחרון, אף שהסדרה
כולה סוננה כבר («משנת ארץ ישראל, מבוא» ברשימה השחורה). הרשימה השחורה
ב-`export.py` מתאימה בשם מדויק בלבד, וכרך חדש בסדרה שנפסלה חומק.

חמשת השלבים (בקשת הבעלים, 8.12.2026):
  1. מהותי: ספר חדש, או שינוי שאינו תיקון והגהה מקומיים.
  2. סינון הרשימה השחורה: שם מדויק · מחבר · סדרה · משפחת שם («קרוב לפסול»).
  3. חשודים בשאר: מחבר שאינו ברשימה הלבנה · מחבר מאוחר · תחום שאינו תורני
     · נושא רגיש · סימנים למחברת / למחקר אקדמי.
  4. רשימת התראה למתחזקי אוצריא (קצרה).
  5. אין הכללה עיוורת: ללא קובץ אישור מפורש — קוד היציאה 3, והרשימה
     «מותרים להכללה» ריקה מכל מה שלא אושר.

הכלי קורא בלבד: אינו נוגע בספרייה, ברשימות השחורות ובמסד.

    python -I pipeline/1497/1497_shaar_sefaria.py --old <ספרים/אוצריא הקודם>
        --new <new_books/אוצריא> --meta <books_metadata.json חדש>
        --lists <תיקיית from_export> --out <תיקיית פלט> [--approved approved.json]
"""
import argparse
import collections
import json
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
SIGNALS = os.path.join(HERE, 'sefaria_gate_signals.json')

LIST_FILES = {
    'black_books': 'רשימה שחורה ספרים.txt',
    'black_authors': 'רשימה שחורה מחברים.txt',
    'white_books': 'רשימה לבנה ספרים.txt',
    'white_authors': 'רשימה לבנה מחברים.txt',
}
SEP = re.compile(r'\s*(?:\s[-–—]\s|[,;:]|\sעל\s)\s*')


def norm(s):
    s = str(s or '').replace('_', ' ')
    for a, b in (('״', '"'), ('”', '"'), ('“', '"'),
                 ('׳', "'"), ('’', "'"), ('‘', "'")):
        s = s.replace(a, b)
    return re.sub(r'\s+', ' ', s).strip()


def root(title):
    """שורש המשפחה: מה שלפני המפריד הראשון; קצר מדי אינו שורש."""
    r = SEP.split(norm(title), maxsplit=1)[0].strip()
    return r if (len(r.split()) >= 2 or len(r) >= 8) else ''


def read_list(path):
    if not os.path.exists(path):
        return set()
    with open(path, encoding='utf-8') as f:
        return {norm(x) for x in f.read().split('\n') if norm(x)}


def load_lists(d):
    return {k: read_list(os.path.join(d, v)) for k, v in LIST_FILES.items()}


def scan(books_dir):
    """שם ספר ← (נתיב יחסי, נתיב מלא); קבצי «הערות על» נספחים לספר."""
    out = {}
    if not books_dir or not os.path.isdir(books_dir):
        return out
    for dp, _, fs in os.walk(books_dir):
        for fn in fs:
            if not fn.endswith('.txt') or fn.startswith('הערות על '):
                continue
            full = os.path.join(dp, fn)
            out[norm(fn[:-4])] = (os.path.relpath(full, books_dir), full)
    return out


def read_lines(p):
    with open(p, encoding='utf-8', errors='replace') as f:
        return f.read().split('\n')


def change_size(old_p, new_p):
    a, b = read_lines(old_p), read_lines(new_p)
    ca, cb = collections.Counter(a), collections.Counter(b)
    added = sum((cb - ca).values())
    removed = sum((ca - cb).values())
    return max(added, removed), len(a), len(b)


def is_material(changed, n_old, n_new, sig):
    if changed == 0:
        return False
    limit = max(sig['local_fix_min_lines'],
                int(max(n_old, 1) * sig['local_fix_fraction']))
    return changed > limit or abs(n_new - n_old) > limit


def load_meta(path):
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    return {norm(m.get('title')): m for m in data}


def years(m):
    ys = []
    for k in ('compDate', 'pubDate'):
        for y in (m.get(k) or []):
            try:
                ys.append(int(y))
            except (TypeError, ValueError):
                pass
    return ys


def series_of(m):
    return norm(m.get('heSeries') or m.get('series') or '')


def shelf(m):
    c = m.get('heCategories') or []
    return c[0] if c else ''


def family_refuted(m, L, entry_meta):
    """בדיקת המחבר והמדף: משפחת שם אינה משפחה אם המחבר או המדף שונים.
    א. יש מטא-דאטה לערך השחור: מחבר זר, או מדף ראשי שונה — נדחה.
    ב. אין לו (ערך שחור אינו מיוצא): מחבר שכולו ברשימה הלבנה — נדחה."""
    auths = {norm(a) for a in (m.get('heAuthors') or [])}
    if entry_meta:
        ea = {norm(a) for a in (entry_meta.get('heAuthors') or [])}
        if auths and ea and not (auths & ea):
            return True
        if shelf(m) and shelf(entry_meta) and shelf(m) != shelf(entry_meta):
            return True
        return False
    return bool(auths) and auths <= L['white_authors']


def classify_blacklist(title, m, L, black_series, black_roots, meta_all=None):
    """מחזיר (דרגה, סיבה): 'פסול' ודאי · 'קרוב לפסול' · None."""
    wl = title in L['white_books']
    if title in L['black_books']:
        return 'פסול', 'השם ברשימה השחורה'
    bad_auth = [a for a in (m.get('heAuthors') or [])
                if norm(a) in L['black_authors']]
    if bad_auth and not wl:
        return 'פסול', 'מחבר ברשימה השחורה: ' + '; '.join(bad_auth)
    s = series_of(m)
    if s and s in black_series and not wl:
        return 'פסול', 'סדרה שנפסלה: ' + s
    r = root(title)
    # משפחה רק כששניהם חלקים של חיבור גדול: «X, Y» פסול ו«X - Z» חדש.
    # ערך שחור עומד לעצמו («חכמת שלמה») אינו פוסל «חכמת שלמה על נדה».
    if r and r != norm(title) and r in black_roots and not wl:
        if family_refuted(m, L, (meta_all or {}).get(black_roots[r])):
            return None, ''
        return 'קרוב לפסול', 'משפחת שם של «%s» שנפסל' % black_roots[r]
    return None, ''


def has_word(w, text):
    """מילה שלמה בלבד: «מין» אינה «מינוי»."""
    return re.search('(?<![א-ת])' + re.escape(w) + '(?![א-ת])', text) is not None


def suspicion(title, path, m, L, sig):
    flags = []
    auths = [norm(a) for a in (m.get('heAuthors') or [])]
    unk = [a for a in auths if a not in L['white_authors']]
    if title not in L['white_books']:
        if unk:
            flags.append('מחבר שאינו ברשימה הלבנה: ' + '; '.join(unk))
        elif not auths:
            flags.append('ללא מחבר מזוהה')
    ys = years(m)
    if ys and max(ys) >= sig['modern_from_year']:
        flags.append('מחבר או דפוס מן העת החדשה (%d)' % max(ys))
    top = path.replace('\\', '/').split('/')[0]
    if top in sig['non_torah_folders']:
        flags.append('תחום שאינו תורני: ' + top)
    blob = ' '.join([title, path, str(m.get('heDesc') or ''),
                     ' '.join(m.get('heCategories') or [])])
    for k in sig['sensitive_words']:
        if has_word(k, blob):
            flags.append('נושא רגיש: ' + k)
    for k in sig['academic_words']:
        if has_word(k, blob):
            flags.append('סימן למחקר אקדמי: ' + k)
    en = ' ' + str(m.get('enDesc') or '').lower() + ' '
    if any(w in en for w in sig['female_en_markers']):
        flags.append('סימן בלבד: ייתכן שהמחבר אשה — לבדיקה')
    return flags


def run(old_dir, new_dir, meta_path, lists_dir, approved_path=None,
        old_meta_path=None):
    with open(SIGNALS, encoding='utf-8') as f:
        sig = json.load(f)
    L = load_lists(lists_dir)
    meta = load_meta(meta_path)
    old_meta = load_meta(old_meta_path)
    old, new = scan(old_dir), scan(new_dir)
    approved = set()
    if approved_path and os.path.exists(approved_path):
        with open(approved_path, encoding='utf-8') as f:
            approved = {norm(x) for x in json.load(f).get('מאושרים', [])}

    black_series, black_roots = set(), {}
    for t in L['black_books']:
        r = root(t)
        if r and r != t:
            black_roots.setdefault(r, t)
    for t in L['black_books']:
        for src in (meta, old_meta):
            if t in src and series_of(src[t]):
                black_series.add(series_of(src[t]))

    rows, local_fixes = [], 0
    for t, (rel, full) in sorted(new.items()):
        if t not in old:
            kind, changed = 'ספר חדש', None
        else:
            changed, n_old, n_new = change_size(old[t][1], full)
            if not is_material(changed, n_old, n_new, sig):
                local_fixes += 1 if changed else 0
                continue
            kind = 'שינוי מהותי (%d שורות)' % changed
        m = meta.get(t, {})
        tier, why = classify_blacklist(t, m, L, black_series, black_roots,
                                       dict(old_meta, **meta))
        flags = [] if tier == 'פסול' else suspicion(t, rel, m, L, sig)
        if tier == 'קרוב לפסול':
            status = 'מוחזק — קרוב לפסול'
        elif tier == 'פסול':
            status = 'מסונן — רשימה שחורה'
        elif t in approved:
            status = 'מאושר להכללה'
        elif flags:
            status = 'מוחזק — חשוד'
        else:
            status = 'מוחזק — ממתין לאישור'
        rows.append({'ספר': t, 'נתיב': rel,
                     'מחבר': '; '.join(m.get('heAuthors') or []) or '—',
                     'מדף': shelf(m) or rel.replace(chr(92), '/').split('/')[0], 'סוג': kind, 'סטטוס': status,
                     'סיבה': why, 'חשדות': flags})
    removed = sorted(t for t in old if t not in new)
    return {'שורות': rows, 'הוסרו': removed, 'תיקונים מקומיים': local_fixes,
            'מאושרים שלא נמצאו': sorted(approved - {r['ספר'] for r in rows})}


def outputs(rep, out):
    os.makedirs(out, exist_ok=True)
    rows = rep['שורות']
    by = collections.defaultdict(list)
    for r in rows:
        by[r['סטטוס']].append(r)
    allowed = [r['ספר'] for r in by.get('מאושר להכללה', [])]
    held = [r for r in rows if r['סטטוס'].startswith('מוחזק')]
    with open(os.path.join(out, 'report_1497.json'), 'w',
              encoding='utf-8') as f:
        json.dump(dict(rep, **{'מותרים להכללה': allowed}), f,
                  ensure_ascii=False, indent=1)
    md = ['<div dir="rtl">', '', '# שער עדכון ספריא — הדוח המלא', '',
          'תיקונים מקומיים שלא נמנו כמהותיים: %d · ספרים שהוסרו: %d'
          % (rep['תיקונים מקומיים'], len(rep['הוסרו'])), '',
          '| הסבר | סטטוס | מדף | מחבר | ספר |', '| ---: | ---: | ---: | ---: | ---: |']
    for r in rows:
        why = r['סיבה'] or '; '.join(r['חשדות']) or 'אין סימן — ממתין לאישור'
        md.append('| %s | %s | %s | %s | %s |'
                  % (why, r['סטטוס'], r['מדף'], r['מחבר'], r['ספר']))
    md += ['', '</div>']
    with open(os.path.join(out, 'שער_ספריא_דוח.md'), 'w',
              encoding='utf-8') as f:
        f.write('\n'.join(md))
    al = ['<div dir="rtl">', '', '# התראה למתחזקי אוצריא — עדכון ספריא', '']
    near = by.get('מוחזק — קרוב לפסול', [])
    if near:
        al.append('**קרובים לפסול (דחוף):**')
        al += ['- %s (%s · %s) — %s' % (r['ספר'], r['מחבר'], r['מדף'], r['סיבה'])
               for r in near]
        al.append('')
    sus = by.get('מוחזק — חשוד', [])
    if sus:
        al.append('**חשודים:**')
        al += ['- %s (%s · %s) — %s' % (r['ספר'], r['מחבר'], r['מדף'],
                                  '; '.join(r['חשדות'])) for r in sus]
        al.append('')
    wait = by.get('מוחזק — ממתין לאישור', [])
    if wait:
        al.append('**ללא סימן, וממתינים לאישור מפורש:** %d ספרים'
                  % len(wait))
        al += ['- ' + r['ספר'] for r in wait[:50]]
        al.append('')
    al.append('מסוננים ברשימה השחורה: %d. אין להכליל ספר מוחזק בלא אישורכם.'
              % len(by.get('מסונן — רשימה שחורה', [])))
    al += ['', '</div>']
    with open(os.path.join(out, 'התראה_למתחזקים.md'), 'w',
              encoding='utf-8') as f:
        f.write('\n'.join(al))
    prop = [r['ספר'] for r in near] + [r['ספר'] for r in
            by.get('מסונן — רשימה שחורה', []) if r['סיבה'] != 'השם ברשימה השחורה']
    with open(os.path.join(out, 'הצעה_להוספה_לרשימה_השחורה.txt'), 'w',
              encoding='utf-8') as f:
        f.write('\n'.join(prop))
    return held


def prune(rep, old_dir, new_dir):
    """מוציא מן הייצוא החדש כל ספר מוחזק או מסונן; ספר קיים חוזר לנוסחו הקודם.
    מוחק גם את «הערות על» ואת קובץ הקישורים שלו. מחזיר את מניין הספרים שהוצאו."""
    import shutil
    n = 0
    links = os.path.join(os.path.dirname(os.path.normpath(new_dir)), 'links')
    for r in rep['שורות']:
        if r['סטטוס'] == 'מאושר להכללה':
            continue
        dst = os.path.join(new_dir, r['נתיב'])
        src = os.path.join(old_dir, r['נתיב']) if old_dir else ''
        fn = os.path.basename(dst)
        notes = os.path.join(os.path.dirname(dst), 'הערות על ' + fn)
        for p in (dst, notes):
            if os.path.exists(p):
                os.remove(p)
        lk = os.path.join(links, fn[:-4] + '_links.json')
        if os.path.exists(lk):
            os.remove(lk)
        if src and os.path.exists(src):
            shutil.copy2(src, dst)
        n += 1
    return n


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--old', required=True)
    ap.add_argument('--new', required=True)
    ap.add_argument('--meta', required=True)
    ap.add_argument('--old-meta')
    ap.add_argument('--lists', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--approved')
    ap.add_argument('--prune', action='store_true',
                    help='להוציא מ--new כל ספר שלא אושר (בצינור בלבד)')
    a = ap.parse_args(argv)
    rep = run(a.old, a.new, a.meta, a.lists, a.approved, a.old_meta)
    held = outputs(rep, a.out)
    if a.prune:
        print('הוצאו מן הייצוא: %d' % prune(rep, a.old, a.new))
    print('מהותיים: %d · מוחזקים: %d · מסוננים: %d · תיקונים מקומיים: %d'
          % (len(rep['שורות']), len(held),
             sum(1 for r in rep['שורות'] if r['סטטוס'].startswith('מסונן')),
             rep['תיקונים מקומיים']))
    return 3 if held else 0


if __name__ == '__main__':
    sys.exit(main())
