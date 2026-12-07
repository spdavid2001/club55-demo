"""Epson Server Direct Print (ePOS-Print XML v2.00) protocol helpers."""

from __future__ import annotations

from dataclasses import dataclass
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape


def build_print_request_xml(
    *,
    job_id: str,
    width: int,
    height: int,
    raster_b64: str,
    devid: str = "local_printer",
    timeout_ms: int = 30000,
) -> str:
    """Build an Epson Server Direct Print XML response with a 1-bit raster image."""
    safe_job_id = escape(job_id)
    safe_devid = escape(devid)
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<PrintRequestInfo Version="2.00">'
        "<ePOSPrint>"
        "<Parameter>"
        f"<devid>{safe_devid}</devid>"
        f"<timeout>{int(timeout_ms)}</timeout>"
        f"<printjobid>{safe_job_id}</printjobid>"
        "</Parameter>"
        "<PrintData>"
        '<epos-print xmlns="http://www.epson-pos.com/schemas/2011/03/epos-print">'
        f'<image width="{int(width)}" height="{int(height)}" color="color_1" mode="mono">{raster_b64}</image>'
        '<feed line="3"/>'
        '<cut type="feed"/>'
        "</epos-print>"
        "</PrintData>"
        "</ePOSPrint>"
        "</PrintRequestInfo>"
    )


@dataclass(frozen=True)
class EpsonPrintResult:
    job_id: str | None
    success: bool
    code: str
    status: str


def parse_set_response_xml(response_file_xml: str) -> EpsonPrintResult:
    """Parse Epson Server Direct Print SetResponse ResponseFile XML."""
    job_id: str | None = None
    success = False
    code = ""
    status = ""
    try:
        root = ET.fromstring(response_file_xml.strip())
        for elem in root.iter():
            tag = elem.tag.split("}")[-1].lower()
            if tag == "printjobid" and elem.text:
                job_id = elem.text.strip()
            elif tag == "response":
                success = elem.attrib.get("success", "").lower() == "true"
                code = elem.attrib.get("code", "")
                status = elem.attrib.get("status", "")
    except ET.ParseError:
        code = "XML_PARSE_ERROR"
    return EpsonPrintResult(job_id=job_id, success=success, code=code, status=status)
