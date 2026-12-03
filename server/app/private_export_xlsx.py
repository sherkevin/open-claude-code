"""Workbook layout adapted from lingxi-export-report/scripts/write_xlsx.py.
Reviewed source SHA-256 1eaa1bc8ecae2219bca80b9dcf17594cc2f2818eb0de377faea9b5b06beea87d.
"""

from xml.sax.saxutils import escape
import re
from shutil import copyfileobj
from zipfile import ZIP_DEFLATED, ZipFile
from io import BytesIO
from .artifacts import _column_name, _safe_cell, xlsx_bytes


IDENTIFIER = re.compile(r"编码|编号|单号|号码|批号|批次|代码|邮编|电话|手机|身份证")


def row_xml(index, values, headers, fields):
    style = 1 if index == 1 else 3 if str(values[0]).strip() in ("合计", "总计", "小计") else 2
    cells = []
    for column, (value, header, field) in enumerate(zip(values, headers, fields), 1):
        text, cell_type = _safe_cell(value)
        is_identifier = IDENTIFIER.search(header) or re.search(r"(?:^|_)(?:id|code|no|number)$", field, re.I)
        if index == 1 or isinstance(value, str) or is_identifier:
            cell_type = "inlineStr"
            if isinstance(value, str):
                text = value
            elif value is not None and is_identifier:
                text = str(value)
        reference = f"{_column_name(column)}{index}"
        body = (
            f"<v>{text}</v>" if cell_type == "n" else f'<is><t xml:space="preserve">{escape(text)}</t></is>'
        )
        cells.append(f'<c r="{reference}" s="{style}" t="{cell_type}">{body}</c>')
    height = ' ht="26" customHeight="1"' if index == 1 else ""
    return f'<row r="{index}"{height}>' + "".join(cells) + "</row>"


def write_workbook(path, rows_file, pages):
    template = xlsx_bytes([{"name": pages.request["title"], "columns": [], "rows": []}])
    last = f"{_column_name(len(pages.selected))}{pages.count+1}"
    columns = "".join(
        f'<col min="{n}" max="{n}" width="{width}" customWidth="1"/>'
        for n, width in enumerate(pages.widths, 1)
    )
    opening = (
        f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:{last}"/>'
        '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        f'</sheetView></sheetViews><sheetFormatPr defaultRowHeight="22"/><cols>{columns}</cols><sheetData>'
    )
    with ZipFile(BytesIO(template)) as source, ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for member in source.infolist():
            if member.filename == "xl/worksheets/sheet1.xml":
                continue
            raw = source.read(member)
            if member.filename == "[Content_Types].xml":
                raw = raw.replace(
                    b"</Types>",
                    b'<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>',
                )
            if member.filename == "xl/_rels/workbook.xml.rels":
                raw = raw.replace(
                    b"</Relationships>",
                    b'<Relationship Id="styles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
                )
            archive.writestr(member, raw)
        archive.writestr("xl/styles.xml", NATIVE_STYLES.encode())
        with archive.open("xl/worksheets/sheet1.xml", "w") as sheet:
            sheet.write(opening.encode())
            rows_file.seek(0)
            copyfileobj(rows_file, sheet, 1024 * 128)
            sheet.write(f'</sheetData><autoFilter ref="A1:{last}"/></worksheet>'.encode())


NATIVE_STYLES = '<?xml version="1.0" encoding="UTF-8"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="2"><font><sz val="11"/><name val="Microsoft YaHei"/></font><font><b/><sz val="11"/><name val="Microsoft YaHei"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFEAF2FF"/><bgColor indexed="64"/></patternFill></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
