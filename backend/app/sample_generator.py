import io
from typing import List, Tuple

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle, PageBreak


def _build_pdf(story_fn) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
    )
    styles = getSampleStyleSheet()
    story = story_fn(styles)
    doc.build(story)
    return buf.getvalue()


def generate_sample_nh44_pdfs() -> List[Tuple[str, str, str, bytes]]:
    """Generate 5 real NHAI DPR PDFs with intentional discrepancies so PyMuPDF + pdfplumber extract genuine evidence."""

    # 1. Main DPR Report
    def dpr_story(st):
        return [
            Paragraph("<b>NH-44 FOUR-LANING PROJECT — DETAILED PROJECT REPORT (VOLUME I · REV R1)</b>", st["Heading2"]),
            Paragraph("Project Package III: Km 0+000 to Km 45+200 | Applicable Standard: IRC:SP:84-2019 & MoRTH 5th Rev", st["Normal"]),
            Spacer(1, 8),
            Paragraph("<b>CHAPTER 4: HYDROLOGY & CROSS-DRAINAGE DESIGN</b>", st["Heading3"]),
            Paragraph("Based on 50-year return period flood discharge (Q = 48.6 m3/s) computed under IRC:SP:13, adequate waterway ventway is proposed at the seasonal nallah crossing.", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Sl. 14 | Structure ID: BC-14 | Ch. 14+200 km | Type: RCC Box Culvert | Proposed Span: 2 x 4.0 m x 3.0 m | Skew: 0 deg", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Wing walls, flexible apron, and scour protection shall conform to MoRTH Section 2500.", st["Normal"]),
            PageBreak(),
            Paragraph("<b>CHAPTER 6: GRADE SEPARATORS & VEHICULAR UNDERPASSES</b>", st["Heading3"]),
            Paragraph("All VUPs along the NH-44 corridor are designed in accordance with IRC:SP:84-2019 Clause 2.10 for uninterrupted cross traffic.", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Structure VUP-02 at Ch. 36+100 (Village Junction): Clear Span 20.0 m | Vertical Clearance: 5.50 m", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Service roads of 7.0 m width with covered drains are provided on both approaches.", st["Normal"]),
        ]

    # 2. Schedule B
    def sched_b_story(st):
        return [
            Paragraph("<b>SCHEDULE-B: DEVELOPMENT OF THE PROJECT HIGHWAY (REV R1)</b>", st["Heading2"]),
            Paragraph("Annex-I — Culvert Reconstruction & Widening Schedule (4-Lane Formation Width 24.0 m)", st["Normal"]),
            Spacer(1, 8),
            Paragraph("The EPC Contractor shall construct all new box culverts listed below to full 4-lane formation width.", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Sl. 14 | Ch. 14+200 | BC-14 | Box Culvert (New) | Span Arrangement: 2 x 3.0 m x 3.0 m | Formation Width: 24.0 m", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Any modification in ventway required at site shall be subject to Authority Engineer approval.", st["Normal"]),
        ]

    # 3. GAD & TCS Drawings
    def drawing_story(st):
        return [
            Paragraph("<b>ENGINEERING DRAWINGS — TYPICAL CROSS SECTION (SHEET TCS-02)</b>", st["Heading2"]),
            Paragraph("4-Lane Divided Rural National Highway (Open Country, Km 18+000 to Km 26+500)", st["Normal"]),
            Spacer(1, 8),
            Paragraph("Carriageway: 2 x 7.00 m | Raised Median: 4.50 m | Earthen Shoulder: 2.00 m each side", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Sheet TCS-02 | Paved Shoulder Width (LHS & RHS): 1250 mm | Camber: 2.5% | ROW: 45.0 m", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Note: All cross-sectional dimensions are shown in millimetres unless specified otherwise.", st["Normal"]),
            PageBreak(),
            Paragraph("<b>GENERAL ARRANGEMENT DRAWING — MINOR BRIDGE MNB-04 (SHEET GAD-14)</b>", st["Heading2"]),
            Paragraph("Location: Ch. 29+650 | Span Arrangement: 3 x 15.0 m | Skew: 12 deg | Deck Width: 2 x 12.0 m", st["Normal"]),
            Spacer(1, 8),
            Paragraph("ABSTRACT OF QUANTITIES (SUPERSTRUCTURE) — MNB-04: M35 Concrete = 1,185.0 cum | Fe500D Steel = 166.5 MT", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Checked by: Structural Design Lead | Approved for DPR Rev R1.", st["Normal"]),
            PageBreak(),
            Paragraph("<b>SECTION A-A — VEHICULAR UNDERPASS VUP-02 (SCANNED SHEET · 185 DPI)</b>", st["Heading2"]),
            Paragraph("Location: Ch. 36+100 | FRL: 248.650 m | Bottom of Girder: 247.150 m | Cross-Road FRL: 241.950 m", st["Normal"]),
            Spacer(1, 8),
            Paragraph("VUP-02 Elevation Callout | Clear Headroom: 5.20 m (Scanned Sheet 185 DPI)", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Note: Low-DPI raster scan flagged for Stage 5 confidence verification.", st["Normal"]),
        ]

    # 4. Bill of Quantities (BOQ)
    def boq_story(st):
        data = [
            ["Item", "Description of Work", "Unit", "Qty", "Rate (INR)", "Amount (INR)"],
            ["2.01", "Clearing and Grubbing Road Land (Heavy Jungle)", "Ha", "84.5", "58,400", "49,34,800"],
            ["3.04", "Embankment Construction with Approved Borrow Earth", "Cum", "4,25,000", "310", "13,17,50,000"],
            ["4.08", "Dense Bituminous Macadam (DBM) Grading II VG-30", "Cum", "18,450", "7,850", "15,48,32,500"],
            ["4.12", "Prime Coat over WMM (SS-1 Emulsion)", "Sqm", "3,12,000", "38.50", "1,20,12,000"],
            ["6.04", "RCC M35 Superstructure Deck & Girders (MNB-04)", "Cum", "1,420", "10,450", "1,48,39,000"],
            ["7.09", "Thermoplastic Road Marking (2.5 mm thick)", "Sqm", "14,800", "620", "91,76,000"],
            ["8.03", "Road Marking with Hot Applied Thermoplastic Paint", "Sqm", "14,800", "620", "91,76,000"],
            ["9.02", "W-Beam Metal Crash Barrier (MoRTH Cl. 811)", "Rm", "16,400", "3,450", "5,65,80,000"],
        ]
        tbl = Table(data, colWidths=[16 * mm, 76 * mm, 14 * mm, 20 * mm, 22 * mm, 28 * mm])
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ("ALIGN", (3, 1), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        return [
            Paragraph("<b>BILL OF QUANTITIES & COST ABSTRACT — NH-44 PACKAGE III (REV R1)</b>", st["Heading2"]),
            Paragraph("Currency: Indian Rupees (INR) | Standard Specification: MoRTH 5th Revision", st["Normal"]),
            Spacer(1, 10),
            tbl,
        ]

    # 5. Schedule C (References missing Schedule B Annex-IV)
    def sched_c_story(st):
        return [
            Paragraph("<b>SCHEDULE-C: PROJECT FACILITIES — NH-44 PACKAGE III</b>", st["Heading2"]),
            Paragraph("Clause 2.1 — Toll Plaza & Way-Side Amenities", st["Normal"]),
            Spacer(1, 8),
            Paragraph("Toll Plaza TP-01 at Ch. 41+800 | Configuration: 5 + 5 = 10 FASTag Lanes | Extra ROW: 90 m x 400 m.", st["Normal"]),
            Spacer(1, 6),
            Paragraph("Refer Schedule B Annex-IV for Toll Plaza pavement crust, canopy, and lane geometry scope.", st["Normal"]),
        ]

    return [
        ("DPR", "v1.2", "Main_DPR_Report_Vol1_R1.pdf", _build_pdf(dpr_story)),
        ("SCHEDULE", "v1.1", "Schedule_B_Scope_of_Project_R1.pdf", _build_pdf(sched_b_story)),
        ("DRAWING", "v1.0", "GAD_Drawings_Culverts_Bridges.pdf", _build_pdf(drawing_story)),
        ("BOQ", "v1.2", "Bill_of_Quantities_Cost_Est_R1.pdf", _build_pdf(boq_story)),
        ("SCHEDULE", "v1.0", "Schedule_C_Project_Facilities.pdf", _build_pdf(sched_c_story)),
    ]
