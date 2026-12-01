#!/usr/bin/env python3
"""Markdown to DOCX fallback with native Word footnotes."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_NS = "http://www.w3.org/XML/1998/namespace"

FOOTNOTE_DEF = re.compile(r"^ {0,3}\[\^([^\]\s]+)\]:\s*(.*)$")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
INLINE = re.compile(r"(\*\*.+?\*\*|\*[^*\n]+?\*|`[^`\n]+?`|\[[^\]]+\]\([^\)]+\)|\[\^[^\]\s]+\])")


def q(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


def split_footnotes(text: str) -> tuple[str, dict[str, str]]:
    lines = text.splitlines()
    body: list[str] = []
    definitions: dict[str, str] = {}
    current: str | None = None
    in_footnotes = False
    for line in lines:
        if re.match(r"^#{1,6}\s*脚注\s*$", line):
            in_footnotes = True
            continue
        match = FOOTNOTE_DEF.match(line)
        if match:
            in_footnotes = True
            current = match.group(1)
            definitions[current] = match.group(2)
            continue
        if not in_footnotes:
            body.append(line)
            continue
        if current is not None and (line.startswith("    ") or not line.strip()):
            definitions[current] += "\n" + line[4:] if line.startswith("    ") else "\n"
        else:
            current = None
    return "\n".join(body).rstrip() + "\n", definitions


def add_inline(paragraph, text: str, notes: list[str], definitions: dict[str, str]) -> None:
    position = 0
    for match in INLINE.finditer(text):
        if match.start() > position:
            paragraph.add_run(text[position:match.start()])
        token = match.group(0)
        if token.startswith("[^"):
            label = token[2:-1]
            if label not in definitions:
                raise ValueError(f"脚注引用无定义：{label}")
            footnote_id = len(notes) + 1
            notes.append(definitions[label])
            run = paragraph.add_run()
            rpr = run._r.get_or_add_rPr()
            style = rpr.makeelement(q("rStyle"), {q("val"): "FootnoteReference"})
            rpr.append(style)
            reference = run._r.makeelement(q("footnoteReference"), {q("id"): str(footnote_id)})
            run._r.append(reference)
        elif token.startswith("**"):
            paragraph.add_run(token[2:-2]).bold = True
        elif token.startswith("*"):
            paragraph.add_run(token[1:-1]).italic = True
        elif token.startswith("`"):
            paragraph.add_run(token[1:-1])
        else:
            link = re.match(r"\[([^\]]+)\]\(([^\)]+)\)", token)
            paragraph.add_run((link.group(1) + " " + link.group(2)) if link else token)
        position = match.end()
    if position < len(text):
        paragraph.add_run(text[position:])


def clear_body(document) -> None:
    body = document._element.body
    for child in list(body):
        if child.tag != q("sectPr"):
            body.remove(child)


def add_table(document, rows: list[list[str]], definitions: dict[str, str], notes: list[str], styles: dict[str, object]) -> None:
    if not rows:
        return
    columns = max(len(row) for row in rows)
    table = document.add_table(rows=len(rows), cols=columns)
    table.style = styles.get("Table Grid", styles["Normal"])
    for row_index, row in enumerate(rows):
        for column_index in range(columns):
            cell = table.cell(row_index, column_index)
            text = row[column_index].strip() if column_index < len(row) else ""
            paragraph = cell.paragraphs[0]
            add_inline(paragraph, text, notes, definitions)


def render_markdown(document, body: str, definitions: dict[str, str], notes: list[str]) -> None:
    styles = {style.name: style for style in document.styles}
    lines = body.splitlines()
    paragraph_lines: list[str] = []
    quote_lines: list[str] = []
    section_style = "Normal"

    def flush_paragraph() -> None:
        nonlocal paragraph_lines
        if paragraph_lines:
            paragraph = document.add_paragraph(style=styles.get(section_style, styles["Normal"]))
            add_inline(paragraph, "".join(paragraph_lines), notes, definitions)
            paragraph_lines = []

    def flush_quote() -> None:
        nonlocal quote_lines
        if quote_lines:
            paragraph = document.add_paragraph(style=styles.get("QuoteBlock", styles["Normal"]))
            add_inline(paragraph, "".join(quote_lines), notes, definitions)
            quote_lines = []

    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            flush_quote()
            index += 1
            continue
        if stripped.startswith(">"):
            flush_paragraph()
            quote_lines.append(stripped[1:].lstrip() + " ")
            index += 1
            continue
        flush_quote()
        heading = HEADING.match(line)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            title = heading.group(2).strip()
            if level == 1:
                document.add_paragraph(title, style=styles.get("Title", styles["Normal"]))
                section_style = "Normal"
            elif title == "摘要":
                section_style = "Abstract"
            elif title in {"关键词", "关键字"}:
                section_style = "Keywords"
            else:
                style_name = f"Heading {min(level - 1, 3)}"
                paragraph = document.add_paragraph(title, style=styles.get(style_name, styles["Normal"]))
                section_style = "Normal"
            index += 1
            continue
        if stripped.startswith("|") and index + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{3,}", lines[index + 1]):
            flush_paragraph()
            table_rows: list[list[str]] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", cell or "") for cell in cells):
                    table_rows.append(cells)
                index += 1
            add_table(document, table_rows, definitions, notes, styles)
            continue
        if re.fullmatch(r"[-*_]{3,}", stripped):
            flush_paragraph()
            index += 1
            continue
        if stripped.startswith("- "):
            flush_paragraph()
            paragraph = document.add_paragraph(style=styles.get("List Bullet", styles["Normal"]))
            add_inline(paragraph, stripped[2:], notes, definitions)
            index += 1
            continue
        paragraph_lines.append(stripped + " ")
        index += 1
    flush_paragraph()
    flush_quote()


def inject_footnotes(docx_path: Path, notes: list[str]) -> None:
    root = ET.Element(q("footnotes"))
    for footnote_id, kind in ((-1, "separator"), (0, "continuationSeparator")):
        footnote = ET.SubElement(root, q("footnote"))
        footnote.set(q("type"), kind)
        footnote.set(q("id"), str(footnote_id))
        paragraph = ET.SubElement(footnote, q("p"))
        run = ET.SubElement(paragraph, q("r"))
        ET.SubElement(run, q(kind))
    for footnote_id, text in enumerate(notes, 1):
        footnote = ET.SubElement(root, q("footnote"))
        footnote.set(q("id"), str(footnote_id))
        paragraph = ET.SubElement(footnote, q("p"))
        ppr = ET.SubElement(paragraph, q("pPr"))
        pstyle = ET.SubElement(ppr, q("pStyle"))
        pstyle.set(q("val"), "FootnoteText")
        reference_run = ET.SubElement(paragraph, q("r"))
        reference_rpr = ET.SubElement(reference_run, q("rPr"))
        reference_style = ET.SubElement(reference_rpr, q("rStyle"))
        reference_style.set(q("val"), "FootnoteReference")
        ET.SubElement(reference_run, q("footnoteRef"))
        text_run = ET.SubElement(paragraph, q("r"))
        text_node = ET.SubElement(text_run, q("t"))
        text_node.set(f"{{{XML_NS}}}space", "preserve")
        text_node.text = " " + text
    ET.register_namespace("w", W_NS)
    footnotes_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)

    tmp = docx_path.with_suffix(".footnotes-tmp.docx")
    with zipfile.ZipFile(docx_path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename == "word/footnotes.xml":
                continue
            data = zin.read(item.filename)
            if item.filename == "word/_rels/document.xml.rels":
                rels = ET.fromstring(data)
                for relationship in list(rels):
                    if relationship.attrib.get("Type", "").endswith("/footnotes"):
                        rels.remove(relationship)
                if notes:
                    relationship = ET.SubElement(rels, f"{{{REL_NS}}}Relationship")
                    relationship.set("Id", "rIdFootnotesFallback")
                    relationship.set("Type", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes")
                    relationship.set("Target", "footnotes.xml")
                data = ET.tostring(rels, encoding="utf-8", xml_declaration=True)
            elif item.filename == "[Content_Types].xml":
                content_types = ET.fromstring(data)
                for override in list(content_types):
                    if override.attrib.get("PartName") == "/word/footnotes.xml":
                        content_types.remove(override)
                if notes:
                    override = ET.SubElement(content_types, f"{{{CT_NS}}}Override")
                    override.set("PartName", "/word/footnotes.xml")
                    override.set("ContentType", "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml")
                data = ET.tostring(content_types, encoding="utf-8", xml_declaration=True)
            zout.writestr(item, data)
        if notes:
            zout.writestr("word/footnotes.xml", footnotes_xml)
    tmp.replace(docx_path)


def export_with_python_docx(input_path: Path, output_path: Path, template: Path) -> int:
    try:
        from docx import Document
    except ImportError as exc:
        raise RuntimeError("python-docx 未安装；请安装 python-docx 或 Pandoc") from exc
    text = input_path.read_text(encoding="utf-8")
    body, definitions = split_footnotes(text)
    notes: list[str] = []
    document = Document(template)
    clear_body(document)
    document.core_properties.author = ""
    document.core_properties.last_modified_by = ""
    for property_name in ("title", "subject", "keywords", "comments", "category", "identifier", "language", "version"):
        setattr(document.core_properties, property_name, "")
    render_markdown(document, body, definitions, notes)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(output_path)
    inject_footnotes(output_path, notes)
    return len(notes)
