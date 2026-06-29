"""
Export scraped business data to Excel (.xlsx), CSV, or JSON.
"""

import csv
import io
import json
from pathlib import Path
from datetime import datetime

try:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False


EXPORT_COLUMNS = [
    ("name", "Name"),
    ("phone", "Phone"),
    ("website", "Website"),
    ("email", "Email"),
    ("whatsapp", "WhatsApp"),
    ("address", "Address"),
    ("category", "Category"),
    ("rating", "Rating"),
    ("review_count", "Reviews"),
    ("opening_hours", "Opening Hours"),
    ("plus_code", "Plus Code"),
    ("latitude", "Latitude"),
    ("longitude", "Longitude"),
]


def _format_value(col_key: str, value) -> str:
    """Format a cell value for export."""
    if value is None:
        return ""
    if col_key == "opening_hours" and isinstance(value, str):
        # Clean up opening hours string
        return value.replace(",", "; ")
    return str(value)


def _build_rows(businesses: list[dict]) -> list[dict]:
    """Convert business dicts to export-ready rows."""
    rows = []
    for b in businesses:
        row = {col_key: _format_value(col_key, b.get(col_key)) for col_key, _ in EXPORT_COLUMNS}
        rows.append(row)
    return rows


class Exporter:
    """Export business data to various formats."""

    def __init__(self, output_dir: Path | str = None):
        if output_dir is None:
            self.output_dir = Path(__file__).parent / "exports"
        else:
            self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def _filename(self, job_id: str, ext: str) -> Path:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        return self.output_dir / f"export_{job_id}_{ts}.{ext}"

    def to_excel(self, businesses: list[dict], job_id: str) -> Path:
        """Export to formatted Excel file. Returns the file path."""
        if not HAS_OPENPYXL:
            raise ImportError("openpyxl is required for Excel export. Run: pip install openpyxl")

        wb = Workbook()
        ws = wb.active
        ws.title = "Businesses"

        # Header styling
        header_font = Font(name="Arial", bold=True, color="FFFFFF", size=11)
        header_fill = PatternFill(start_color="2563EB", end_color="2563EB", fill_type="solid")
        header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
        thin_border = Border(
            left=Side(style="thin"),
            right=Side(style="thin"),
            top=Side(style="thin"),
            bottom=Side(style="thin"),
        )

        # Write headers
        for col_idx, (_, header_name) in enumerate(EXPORT_COLUMNS, 1):
            cell = ws.cell(row=1, column=col_idx, value=header_name)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
            cell.border = thin_border

        # Write data rows
        rows = _build_rows(businesses)
        for row_idx, row_data in enumerate(rows, 2):
            for col_idx, (col_key, _) in enumerate(EXPORT_COLUMNS, 1):
                cell = ws.cell(row=row_idx, column=col_idx, value=row_data[col_key])
                cell.border = thin_border
                cell.alignment = Alignment(vertical="center")

        # Auto-fit column widths
        for col_idx in range(1, len(EXPORT_COLUMNS) + 1):
            max_len = 0
            for row in ws.iter_rows(min_col=col_idx, max_col=col_idx, values_only=True):
                for cell_val in row:
                    if cell_val:
                        max_len = max(max_len, len(str(cell_val)))
            ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 4, 60)

        # Freeze header
        ws.freeze_panes = "A2"

        # Auto-filter
        ws.auto_filter.ref = f"A1:{get_column_letter(len(EXPORT_COLUMNS))}{len(rows) + 1}"

        filepath = self._filename(job_id, "xlsx")
        wb.save(str(filepath))
        return filepath

    def to_csv(self, businesses: list[dict], job_id: str) -> Path:
        """Export to CSV file. Returns the file path."""
        rows = _build_rows(businesses)
        filepath = self._filename(job_id, "csv")

        with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[col_key for col_key, _ in EXPORT_COLUMNS],
                extrasaction="ignore",
            )
            # Write header with display names
            writer.writerow({col_key: name for col_key, name in EXPORT_COLUMNS})
            writer.writerows(rows)

        return filepath

    def to_json(self, businesses: list[dict], job_id: str) -> Path:
        """Export to JSON file. Returns the file path."""
        filepath = self._filename(job_id, "json")
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(businesses, f, ensure_ascii=False, indent=2, default=str)
        return filepath

    def to_csv_bytes(self, businesses: list[dict]) -> io.BytesIO:
        """Export to CSV as in-memory bytes for download."""
        rows = _build_rows(businesses)
        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=[col_key for col_key, _ in EXPORT_COLUMNS],
            extrasaction="ignore",
        )
        writer.writerow({col_key: name for col_key, name in EXPORT_COLUMNS})
        writer.writerows(rows)

        bio = io.BytesIO()
        bio.write(buf.getvalue().encode("utf-8-sig"))
        bio.seek(0)
        return bio

    def to_excel_bytes(self, businesses: list[dict]) -> io.BytesIO:
        """Export to Excel as in-memory bytes for download."""
        if not HAS_OPENPYXL:
            raise ImportError("openpyxl is required for Excel export.")

        wb = Workbook()
        ws = wb.active
        ws.title = "Businesses"

        # Header styling
        header_font = Font(name="Arial", bold=True, color="FFFFFF", size=11)
        header_fill = PatternFill(start_color="2563EB", end_color="2563EB", fill_type="solid")

        for col_idx, (_, header_name) in enumerate(EXPORT_COLUMNS, 1):
            cell = ws.cell(row=1, column=col_idx, value=header_name)
            cell.font = header_font
            cell.fill = header_fill

        rows = _build_rows(businesses)
        for row_idx, row_data in enumerate(rows, 2):
            for col_idx, (col_key, _) in enumerate(EXPORT_COLUMNS, 1):
                ws.cell(row=row_idx, column=col_idx, value=row_data[col_key])

        # Auto-fit widths
        for col_idx in range(1, len(EXPORT_COLUMNS) + 1):
            max_len = max(
                (len(str(ws.cell(row=r, column=col_idx).value or "")) for r in range(1, len(rows) + 2)),
                default=10
            )
            ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 4, 60)

        ws.freeze_panes = "A2"

        bio = io.BytesIO()
        wb.save(bio)
        bio.seek(0)
        return bio
