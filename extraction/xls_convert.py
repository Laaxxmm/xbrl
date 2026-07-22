"""
Legacy .xls → .xlsx conversion (upload normalizer, tier 1).

Old CS workbooks arrive as binary .xls, which openpyxl cannot read. Convert
once at upload with xlrd (values only — xlrd returns the stored/cached cell
values, so formula results survive), then the whole pipeline runs unchanged
on the .xlsx. Deterministic: no value is altered, only re-encoded.
"""

import xlrd
from openpyxl import Workbook


def convert_xls_to_xlsx(src_path: str, dst_path: str) -> int:
    """Convert a legacy .xls to .xlsx. Returns number of sheets written.
    Raises on an unreadable/corrupt source (caller fails closed)."""
    book = xlrd.open_workbook(src_path, formatting_info=False)
    out = Workbook()
    out.remove(out.active)
    for ws in book.sheets():
        dst = out.create_sheet(title=ws.name[:31] or "Sheet")
        for r in range(ws.nrows):
            for c in range(ws.ncols):
                cell = ws.cell(r, c)
                if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    continue
                v = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    v = xlrd.xldate.xldate_as_datetime(v, book.datemode)
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                elif cell.ctype == xlrd.XL_CELL_ERROR:
                    continue                      # error cells carry no figure
                dst.cell(row=r + 1, column=c + 1, value=v)
    out.save(dst_path)
    return len(book.sheets())
