"""The otzaria://inline-link hrefs inside a book's text must open the place they name.

Such a link carries a 1-based line number of another book (index=) next to a readable
reference (ref=).  Nothing renumbers it when a line is added to or removed from that book:
c8a5e99c7 deleted one line of «שמירת שבת כהלכתה - א», updated its _links.json, and left all
19,296 links of the «מפתחות» one line late.

Every link is compared with the line it opens: the chapter heading above the line, and the
סעיף that starts it or the note marker inside it.

When this fails after a line was added or removed, shift index= of every link past that line
in the same commit.  A new book with inline links: add it to LINKING_BOOKS, and add the book
and its target to the sparse checkout of .github/workflows/python-tests.yml.
"""

import re
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
FOLDER = ROOT / "MoreBooks/ספרים/אוצריא/הלכה/מחברי זמננו"
TARGET = FOLDER / "שמירת שבת כהלכתה - א.txt"
LINKING_BOOKS = {FOLDER / "שמירת שבת כהלכתה - מפתחות.txt": TARGET}

SCHEME = "otzaria://inline-link"
LINK = re.compile(re.escape(SCHEME) + r'\?path=([^&"]+)&index=(\d+)&ref=([^"&]+)"')
CHAPTER = re.compile(r"<h[2-4]>.*?פרק ([א-ת]+)")
TAG = re.compile(r"<[^>]+>")


def read_lines(path):
    return path.read_text(encoding="utf-8").split("\n")


def chapters(lines):
    """(is the line in the introduction, its chapter) for every line."""
    found, intro, chapter = [], False, None
    for line in lines:
        if line.startswith("<h2"):
            intro, chapter = "מבוא" in line, None
        heading = CHAPTER.match(line)
        if heading:
            chapter = heading[1]
        found.append((intro, chapter))
    return found


def find_problems(book_lines, target_name, target_lines):
    """(number of links, list of links that do not open the place they name)."""
    where = chapters(target_lines)
    count, problems = 0, []
    for number, line in enumerate(book_lines, 1):
        links = LINK.findall(line)
        count += len(links)
        if len(links) != line.count(SCHEME):
            problems.append(f"line {number}: malformed inline link")
        for path, index, ref in links:
            path, index, ref = unquote(path), int(index), unquote(ref)
            reason = check(path, index, ref, target_name, target_lines, where)
            if reason:
                problems.append(f"line {number}: «{ref}» index={index}: {reason}")
    return count, problems


def check(path, index, ref, target_name, target_lines, where):
    if path != target_name:
        return f"unexpected target {path}"
    if not 1 <= index <= len(target_lines):
        return "no such line"
    chapter = re.search(r"פרק ([א-ת]+)", ref)
    note = re.search(r"הערה ([א-ת]+\**)", ref)
    # סעיפים יא-יד opens the first of them; stars («סעיף מ*», «הערה נד**») are part of the number.
    paragraph = re.search(r"סעי(?:ף|פים) ([א-ת]+\**)", ref)
    if not chapter or not (note or paragraph):
        return "unreadable reference"
    if where[index - 1] != ("מבוא" in ref, chapter[1]):
        return "another chapter"
    text = TAG.sub("", target_lines[index - 1]).strip()
    if note:
        return None if f"({note[1]})" in text else "the note marker is not in the line"
    number = paragraph[1]
    starts = (f"{number}.", f"{number.rstrip('*')}.")
    return None if text.startswith(starts) else "the line does not start this סעיף"


class InlineBookLinksTest(unittest.TestCase):
    def test_every_link_opens_the_place_it_names(self):
        for book, target in LINKING_BOOKS.items():
            with self.subTest(book=book.name):
                count, problems = find_problems(
                    read_lines(book), target.name, read_lines(target)
                )
                self.assertGreater(count, 0)
                self.assertFalse(
                    problems,
                    f"{len(problems)} of {count} links are wrong, first ones:\n"
                    + "\n".join(problems[:10]),
                )

    def test_a_line_added_or_removed_in_the_target_is_noticed(self):
        for book, target in LINKING_BOOKS.items():
            lines = read_lines(target)
            for name, moved in (
                ("removed", lines[:2] + lines[3:]),
                ("added", lines[:2] + [""] + lines[2:]),
            ):
                with self.subTest(book=book.name, line=name):
                    count, problems = find_problems(read_lines(book), target.name, moved)
                    self.assertGreater(len(problems), count * 0.9)


if __name__ == "__main__":
    unittest.main()
