"""Prepare-step lists: SourcesBooks.csv and the raw Dicta list.txt.

Run from the repository root (update-library.yml, prepare_only).  Both files are
committed, so both are deterministic -- independent of the filesystem's
directory order -- and written only when their content really changes.
"""

import csv
import io
from pathlib import Path

mapping = {
    "Ben-YehudaToOtzaria": "Ben-Yehuda",
    "DictaToOtzaria": "Dicta",
    "OnYourWayToOtzaria": "OnYourWay",
    "OraytaToOtzaria": "Orayta",
    # "SefariaToOtzaria": "sefaria",
    "MoreBooks": "MoreBooks",
    "KSK": "KSK",
    "tashmaToOtzaria": "Tashma",
    "wikiJewishBooksToOtzaria": "wiki_jewish_books",
    "ToratEmetToOtzaria": "ToratEmet",
    "wikisourceToOtzaria": "wikiSource",
    "pninimToOtzaria": "Pninim",
    "yam-HaHachmaToOtzaria": "yam-HaHachma",
    "National-LibraryToOtzaria": "National-Library",
    "BeitAharonVeYisraelToOtzaria": "Beit-Aharon-VeYisrael",
    "hameshivToOtzaria": "Hameshiv",
}

folders = (
    "Ben-YehudaToOtzaria/ספרים/אוצריא",
    "DictaToOtzaria/ערוך/ספרים/אוצריא",
    "OnYourWayToOtzaria/ספרים/אוצריא",
    "OraytaToOtzaria/ספרים/אוצריא",
    "tashmaToOtzaria/ספרים/אוצריא",
    # "extraBooks/SefariaToOtzria/sefaria_export/ספרים/אוצריא",
    # "extraBooks/SefariaToOtzria/sefaria_api/ספרים/אוצריא",
    "MoreBooks/ספרים/אוצריא",
    "KSK/ספרים/אוצריא",
    "wikiJewishBooksToOtzaria/ספרים/אוצריא",
    "ToratEmetToOtzaria/ספרים/אוצריא",
    "wikisourceToOtzaria/ספרים/אוצריא",
    "pninimToOtzaria/ספרים/אוצריא",
    "yam-HaHachmaToOtzaria/ספרים/אוצריא",
    "National-LibraryToOtzaria/ספרים/אוצריא",
    "BeitAharonVeYisraelToOtzaria/ספרים/אוצריא",
    "hameshivToOtzaria/ספרים/אוצריא",
)

target_folder = Path("אוצריא")
SOURCES_BOOKS_PATH = Path("MoreBooks/ספרים/אוצריא") / "אודות התוכנה" / "SourcesBooks.csv"
SOURCES_BOOKS_HEADER = ["שם הקובץ", "נתיב הקובץ", "תיקיית המקור", "מספר שורות"]
DICTA_FOLDER = Path("DictaToOtzaria/לא ערוך/ספרים/אוצריא")
DICTA_LIST_PATH = Path("DictaToOtzaria/לא ערוך/list.txt")
LINE_COUNT_CHUNK = 1024 * 1024


def path_order(relative: Path) -> bytes:
    """The explicit order of both lists: the UTF-8 bytes of the POSIX path."""
    return relative.as_posix().encode("utf-8")


def count_lines(path: Path) -> int:
    """``len(path.read_text(encoding="utf-8").split("\\n"))`` without the whole file in memory.

    The same text-mode read: strict UTF-8, and universal newlines turn CRLF and
    a lone CR into LF -- also a CR that ends one chunk before the LF that
    starts the next.  An empty file counts 1; a final newline adds an empty
    last line.
    """
    count = 1
    with path.open("r", encoding="utf-8") as handle:
        while chunk := handle.read(LINE_COUNT_CHUNK):
            count += chunk.count("\n")
    return count


def get_files_list(folder_path: Path, target_folder_path: Path) -> list[list[str]]:
    """One SourcesBooks row per ``.txt`` below ``folder_path``, in path order."""
    source_key = folder_path.parts[0]
    original_folder = mapping.get(source_key, source_key)
    rows = []
    for root, _, files in folder_path.walk():
        for file in files:
            if not file.lower().endswith(".txt"):
                continue
            file_path = root / file
            rel_file_path = file_path.relative_to(folder_path)
            target_file_path = target_folder_path / rel_file_path
            row = [file, str(target_file_path), original_folder, str(count_lines(file_path))]
            rows.append((path_order(rel_file_path), row))
    rows.sort(key=lambda item: item[0])
    return [row for _, row in rows]


def sources_books_rows() -> list[list[str]]:
    """The header, then each folder in ``folders`` order, each sorted by path.

    A book present in two folders keeps a row per folder, as before.
    """
    rows = [list(SOURCES_BOOKS_HEADER)]
    for folder in folders:
        rows.extend(get_files_list(Path(folder), target_folder))
    return rows


def same_rows(old_rows: list[list[str]], new_rows: list[list[str]]) -> bool:
    """True when every row of each list is in the other; order and repeats are ignored.

    Exactly the former two-way ``row in list`` check, in O(N).  A reordered
    file is not an update, and -- as before -- neither is a file whose rows
    differ only in how often one repeats.
    """
    return set(map(tuple, old_rows)) == set(map(tuple, new_rows))


def csv_bytes(rows: list[list[str]]) -> bytes:
    """What ``csv.writer`` wrote to the file on Linux: CRLF rows, UTF-8."""
    buffer = io.StringIO(newline="")
    csv.writer(buffer).writerows(rows)
    return buffer.getvalue().encode("utf-8")


def write_if_changed(path: Path, data: bytes) -> bool:
    """Write ``data`` only when the file does not already hold exactly it."""
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    path.write_bytes(data)
    return True


def update_sources_books(path: Path = SOURCES_BOOKS_PATH) -> bool:
    new_rows = sources_books_rows()
    if path.exists():
        with path.open("r", encoding="utf-8", newline="") as old_csv_file:
            if same_rows(list(csv.reader(old_csv_file)), new_rows):
                return False
    return write_if_changed(path, csv_bytes(new_rows))


def dicta_list_bytes(folder: Path = DICTA_FOLDER) -> bytes:
    names = []
    for root, _, files in folder.walk():
        for file in files:
            if file.lower().endswith(".txt"):
                names.append((root / file).relative_to(folder))
    names.sort(key=path_order)
    return "\n".join(str(name) for name in names).encode("utf-8")


def update_dicta_list(path: Path = DICTA_LIST_PATH, folder: Path = DICTA_FOLDER) -> bool:
    return write_if_changed(path, dicta_list_bytes(folder))


def main() -> int:
    update_sources_books()
    update_dicta_list()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
