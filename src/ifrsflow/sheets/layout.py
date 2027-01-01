from __future__ import annotations

from xlsxwriter.utility import xl_pixel_width

from ifrsflow.workbook import BORDER, GREY, NAVY, WHITE, YEAR, Book, pt_to_px


def sheet_title(book: Book, sheet: str, title: str, subtitle: str) -> None:
    book.put(sheet, 1, 1, title, bold=True, font_size=18, font_color=NAVY)
    book.ws[sheet].set_row(0, 30)
    book.put(sheet, 2, 1, subtitle, italic=True, font_size=9, font_color=GREY)
    book.ws[sheet].set_row(2, 8)


def header_row(book: Book, sheet: str, row: int, labels: list, numeric_from: int = 3) -> None:
    for i, label in enumerate(labels, start=1):
        book.put(sheet, row, i, label, bold=True, font_color=WHITE, bg_color=NAVY,
                 align="right" if i >= numeric_from else "left",
                 num_format=YEAR if isinstance(label, int) else "General")
    book.ws[sheet].set_row(row - 1, 22)


def row_lines(book: Book, sheet: str, first: int, last: int, ncols: int,
              height: int | None = 18) -> None:
    for r in range(first, last + 1):
        line = ({"bottom": 2, "bottom_color": NAVY} if r == last
                else {"bottom": 1, "bottom_color": BORDER})
        book.style(sheet, r, range(1, ncols + 1), **line)
        if height:
            book.ws[sheet].set_row(r - 1, height)


# Column width in pixels for the longest text. Excel can draw a column 14% narrower than asked,
# because the workbook's font is smaller than its default one.
def fitted_width(texts, minimum: float = 0) -> int:
    longest = max(xl_pixel_width(str(text)) for text in texts) * 10 / 11  # measured at 11 points
    return max(pt_to_px(minimum), round((longest + 18) / 0.86))


# The label columns fit their text, the figure columns after them have one width
def table_columns(book: Book, sheet: str, label_cols: int, ncols: int, width: int = 68) -> None:
    ws = book.ws[sheet]
    for c in range(1, label_cols + 1):
        labels = [cell[0] for (s, r, col), cell in book.cells.items()
                  if s == sheet and col == c and r > 3 and cell[0]]
        ws.set_column_pixels(c - 1, c - 1, fitted_width(labels, minimum=190))
    ws.set_column_pixels(label_cols, label_cols + ncols - 1, pt_to_px(width))
    ws.freeze_panes(4, label_cols)


# Text over the first `ncols` columns (`width` pixels), on as many lines as it needs
def across(book: Book, sheet: str, row: int, width: float, ncols: int, text: str,
           **style) -> None:
    size = style.get("font_size", 10)
    shown = str(book.result(text, sheet) if text.startswith("=") else text)
    bold = 1.06 if style.get("bold") else 1
    # 0.95, because words do not fill a line
    lines = int(xl_pixel_width(shown) * bold * size / 11 / (width * 0.95)) + 1
    if lines > 1:
        style |= {"text_wrap": True, "valign": "top"}
        book.ws[sheet].merge_range(row - 1, 0, row - 1, ncols - 1, "")
        book.ws[sheet].set_row(row - 1, lines * size * 1.35 + 2)
    book.put(sheet, row, 1, text, **style)


def is_number(value) -> bool:
    return isinstance(value, (int, float))
