# my_agent/referrals/pdf_service.py

import calendar
from io import BytesIO
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
)
from reportlab.lib import colors


def generate_referral_statement_pdf(
    teacher_name: str,
    referral_code: str,
    phone: str | None,
    year: int,
    month: int,
    paying_referrals: int,
    amount_owed_kes: int,
) -> bytes:
    """
    Builds a one-page referral payout statement PDF for a single teacher,
    covering one month. Returns raw PDF bytes — caller decides whether to
    save to disk, email as attachment, or return via an API response.
    """
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        topMargin=25 * mm,
        bottomMargin=25 * mm,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "StatementTitle", parent=styles["Title"], fontSize=18, spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        "StatementSubtitle", parent=styles["Normal"],
        fontSize=10, textColor=colors.HexColor("#555555"), spaceAfter=20,
    )
    label_style = ParagraphStyle(
        "Label", parent=styles["Normal"], fontSize=10,
        textColor=colors.HexColor("#555555"),
    )

    month_name = calendar.month_name[month]

    story = []

    story.append(Paragraph("MwalimuMkononi", title_style))
    story.append(Paragraph("Teacher Referral Payout Statement", subtitle_style))

    info_table = Table(
        [
            ["Teacher", teacher_name],
            ["Referral code", referral_code],
            ["Phone", phone or "—"],
            ["Statement period", f"{month_name} {year}"],
        ],
        colWidths=[45 * mm, 100 * mm],
    )
    info_table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#555555")),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, colors.HexColor("#e0e0e0")),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 24))

    story.append(Paragraph("Summary", styles["Heading2"]))
    story.append(Spacer(1, 8))

    summary_table = Table(
        [
            ["Paying students referred this month", str(paying_referrals)],
            ["Rate per paying student", "KES 100"],
            ["Total amount owed", f"KES {amount_owed_kes:,}"],
        ],
        colWidths=[110 * mm, 45 * mm],
    )
    summary_table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("LINEBELOW", (0, 0), (-1, -2), 0.5, colors.HexColor("#e0e0e0")),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("LINEABOVE", (0, -1), (-1, -1), 1, colors.black),
        ("TOPPADDING", (0, -1), (-1, -1), 12),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 30))

    story.append(Paragraph(
        "This statement reflects only students who completed a paid "
        "subscription within the stated month. Students who did not pay "
        "during this period are not counted, even if referred in a "
        "previous month.",
        label_style,
    ))

    doc.build(story)
    buffer.seek(0)
    return buffer.read()