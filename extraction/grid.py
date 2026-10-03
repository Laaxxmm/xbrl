"""
Workbook access for extraction — each sheet read ONCE.

openpyxl's read-only cells re-stream the sheet XML on every ws.cell(r, c)
lookup, so the extractors' column scans were O(rows²) per sheet (a real
client's /notes ran 22+ minutes, generate 5 minutes). open_book() reads a
sheet in one streaming pass into an in-memory grid of its non-empty cells
the first time it is touched, and caches the whole book per file version
(path + mtime + size), so the upload/sheets/process/notes/generate requests
share one read. Same interface the extractors already use: wb.worksheets,
wb.sheetnames, wb[title], ws.title / max_row / max_column / cell(r, c) with
.value and .number_format.
"""

import os
import threading

import openpyxl


class _Cell:
    __slots__ = ("value", "number_format")

    def __init__(self, value=None, number_format="General"):
        self.value, self.number_format = value, number_format


_EMPTY = _Cell()


class Sheet:
    def __init__(self, book, title):
        self._book, self.title, self._grid, self._dims = book, title, None, (0, 0)

    def _load(self):
        if self._grid is None:
            grid = self._book._read(self.title)
            self._dims = (max((r for r, _ in grid), default=0),
                          max((c for _, c in grid), default=0))
            self._grid = grid
        return self._grid

    @property
    def max_row(self):
        self._load()
        return self._dims[0]

    @property
    def max_column(self):
        self._load()
        return self._dims[1]

    def cell(self, row, column):
        return self._load().get((row, column), _EMPTY)


class Book:
    def __init__(self, path):
        self._path, self._uncached = path, {}
        self._wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        self._lock = threading.Lock()
        self.sheetnames = list(self._wb.sheetnames)
        self.worksheets = [Sheet(self, t) for t in self.sheetnames]
        self._by_title = {s.title: s for s in self.worksheets}

    def __getitem__(self, title):
        return self._by_title[title]

    def _read(self, title) -> dict:
        grid = {}
        with self._lock:                      # one shared zip handle
            for row in self._wb[title].iter_rows():
                for c in row:
                    if c.value is not None and getattr(c, "row", None):
                        grid[(c.row, c.column)] = _Cell(c.value, c.number_format)
        return grid

    def uncached_formulas(self, title) -> set:
        """(row, col) of formula cells with NO saved result — workbooks
        written by tools that don't calculate (some exports, scripts). Read
        with data_only they look empty, so their figures would vanish."""
        if title not in self._uncached:
            grid = self[title]._load()
            wb = openpyxl.load_workbook(self._path, read_only=True, data_only=False)
            try:
                self._uncached[title] = {
                    (c.row, c.column) for row in wb[title].iter_rows() for c in row
                    if isinstance(c.value, str) and c.value.startswith("=")
                    and getattr(c, "row", None) and (c.row, c.column) not in grid}
            finally:
                wb.close()
        return self._uncached[title]

    def close(self):
        """No-op: the book stays cached for the next request on this file."""


_BOOKS, _BOOKS_LOCK, _KEEP = {}, threading.Lock(), 4


def open_book(path: str) -> Book:
    st = os.stat(path)
    key = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    with _BOOKS_LOCK:
        book = _BOOKS.get(key)
        if book is None:
            book = _BOOKS[key] = Book(path)
            while len(_BOOKS) > _KEEP:            # oldest first (insertion order)
                _BOOKS.pop(next(iter(_BOOKS)))
        return book
