"""Готовый документ без интерпретации пользовательской разметки."""
from html import escape
from io import BytesIO
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

pdfmetrics.registerFont(TTFont("PT", str(Path(__file__).with_name("PTSans.ttf"))))
INK, GREEN, MUTED = map(HexColor, ("#162f3d", "#106a59", "#546e76"))


def render_pdf(job, notes):
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, topMargin=82, bottomMargin=65,
                            leftMargin=48, rightMargin=48, title=job["title"], author="Конспекты лекций")

    def frame(c, d):
        c.saveState()
        c.setFont("PT", 11)
        c.setFillColor(GREEN)
        c.drawString(54, 790, "К О Н С П Е К Т     Л Е К Ц И И")
        c.setStrokeColor(HexColor("#cadad8"))
        c.line(54, 775, 541, 775)
        c.line(54, 56, 541, 56)
        c.setFillColor(MUTED)
        c.setFont("PT", 9)
        c.drawString(54, 38, "ID   " + job["id"])
        c.drawRightString(541, 38, str(d.page))
        c.restoreState()

    def paragraph(text, size, leading, color):
        style = ParagraphStyle("text", fontName="PT", fontSize=size, leading=leading,
                               textColor=color, allowOrphans=0, allowWidows=0)
        return Paragraph(escape(text), style)

    story = [paragraph(job["title"], 27, 33, INK), Spacer(1, 21)]
    for block in notes.splitlines():
        if block.strip():
            story.append(paragraph(block.strip(), 13, 19, INK))
            story.append(Spacer(1, 11))
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return out.getvalue()
