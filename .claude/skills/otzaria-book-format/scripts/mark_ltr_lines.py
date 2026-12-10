"""סימון שורות שעיקרן לועזית (אנגלית) כשורות משמאל לימין.

אוצריא מציגה כל שורה כפסקה מימין לשמאל, מיושרת לימין. שורה באנגלית מוצגת אז
מיושרת לימין, והפיסוק שבקצותיה עובר לצד הלא נכון (סימן שאלה בסוף המשפט
מופיע בקצה הימני). התיקון: עטיפת השורה כולה בבלוק

    <div style="direction:ltr; text-align:left;">...</div>

נבדק ברינדור מול fwfh הנעול באוצריא (5f505eb). צריך את שתי התכונות. `direction:ltr`
לבדה מקבלת את היישור לימין כשהמשתמש כיבה את "יישור לשני הצדדים". וגם
`<span style="direction:ltr; display:inline-block">` אינו מספיק: התיבה נצמדת
לימין כשהשורה קצרה מרוחב התצוגה.

שורה נבחרת כשהתו החזק הראשון בטקסט הגלוי שלה לטיני, ויש בה יותר אותיות
לטיניות מעבריות (לפחות MIN_LATIN). שורה שמתחילה בעברית (`ג. R' Berkovits…`) או
כותרת `<hN>` אינה נעטפת, ומדווחת לבדיקה ידנית.

שימוש:
    python -X utf8 mark_ltr_lines.py scan  FILE_OR_DIR...
    python -X utf8 mark_ltr_lines.py apply FILE_OR_DIR...

`apply` אינו משנה מספרי שורות או סופי שורה (CRLF/LF), ואפשר להריץ אותו שוב:
שורה שכבר עטופה מדולגת. עטיפת span עם inline-block שמכסה את כל השורה
מוחלפת בעטיפת div.

בספר הערות נלווה (`הערות על X`) הסמן `<sup>N</sup>` שבתחילת השורה נשאר מחוץ
לעטיפה: `HearotCompanionMerge` ב־SeforimLibrary מזהה את ההערה לפיו. רק הגוף
נעטף, וכך הוא נכנס ל־`<i class="footnote">` (נבדק ברינדור).
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path

MIN_LATIN = 12
OPEN = '<div style="direction:ltr; text-align:left;">'
CLOSE = "</div>"

_TAG = re.compile(r"<[^>]*>")
_FOOTNOTE = re.compile(r'<i class="footnote">.*?</i>', re.S)
_LAT = re.compile(r"[A-Za-zÀ-ɏ]")
_HEB = re.compile(r"[א-ת]")
_STRONG = re.compile(r"[A-Za-zÀ-ɏא-ת؀-ۿ]")
_WRAPPED = re.compile(r"^\s*<(div|p)\b[^>]*direction:\s*ltr", re.I)
_HEADING = re.compile(r"^\s*<h\d", re.I)
# סמן ההערה שבתחילת שורה בספר הערות, כפי ש־HearotCompanionMerge מזהה אותו.
_NOTE_MARKER = re.compile(r"^\ufeff?(?:<small><sup>[^<]+</sup>|<sup(?:\s[^>]*)?>[^<]+</sup>)\s*")
_SPAN_WHOLE = re.compile(
    r'^<span style="\s*direction:\s*ltr;\s*display:\s*inline-block;?\s*">(.*)</span>$',
    re.S,
)


def visible(line: str) -> str:
    """הטקסט שהקורא רואה, בלי תוכן הערות השוליים."""
    return html.unescape(_TAG.sub("", _FOOTNOTE.sub("", line)))


def classify(line: str) -> str | None:
    """'wrap' — לעטוף; 'heading' / 'hebrew-first' — לבדיקה ידנית; None — לא לגעת."""
    if _WRAPPED.match(line):
        return None
    text = visible(line)
    if "<" in text or ">" in text:  # שארית של תג שבור (למשל <img שנחתך בין שורות)
        return "broken-tag"
    n_lat = len(_LAT.findall(text))
    if n_lat < MIN_LATIN or n_lat <= len(_HEB.findall(text)):
        return None
    if _HEADING.match(line):
        return "heading"
    first = _STRONG.search(text)
    if not (first and _LAT.match(first.group())):
        return "hebrew-first"
    return "wrap"


def wrap(line: str, notes_book: bool = False) -> str:
    prefix = ""
    if notes_book:
        m = _NOTE_MARKER.match(line)
        if m:
            prefix, line = line[: m.end()], line[m.end():]
    m = _SPAN_WHOLE.match(line)
    inner = m.group(1) if m and "</span>" not in m.group(1) else line
    return prefix + OPEN + inner + CLOSE


def iter_files(args):
    for a in args:
        p = Path(a)
        if p.is_dir():
            yield from sorted(p.rglob("*.txt"))
        else:
            yield p


def process(path: Path, apply: bool):
    raw = path.read_bytes().decode("utf-8")
    notes_book = path.name.startswith("הערות על ")
    parts = raw.splitlines(keepends=True)
    changed, review = [], []
    for i, part in enumerate(parts):
        if i == 0:  # שורת השם (h1)
            continue
        body = part.rstrip("\r\n")
        eol = part[len(body):]
        kind = classify(body)
        if kind == "wrap":
            changed.append(i + 1)
            if apply:
                parts[i] = wrap(body, notes_book) + eol
        elif kind:
            review.append((i + 1, kind, visible(body)[:90]))
    if apply and changed:
        path.write_bytes("".join(parts).encode("utf-8"))
    return changed, review


def main(argv):
    if len(argv) < 2 or argv[0] not in ("scan", "apply"):
        print(__doc__)
        return 2
    apply = argv[0] == "apply"
    total = 0
    for f in iter_files(argv[1:]):
        changed, review = process(f, apply)
        if not changed and not review:
            continue
        total += len(changed)
        verb = "wrapped" if apply else "to wrap"
        print(f"{f}: {len(changed)} {verb}"
              + (f" ({', '.join(map(str, changed[:15]))}{'…' if len(changed) > 15 else ''})" if changed else ""))
        for n, kind, text in review:
            print(f"    review line {n} [{kind}]: {text}")
    print(f"total {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
