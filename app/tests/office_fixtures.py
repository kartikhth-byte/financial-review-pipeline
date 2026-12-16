"""Small, real Office files built with the same libraries the reader uses (no network, deterministic content)."""
import io


def xlsx_bytes(title='Departmental budget'):
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Budget'
    ws['A1'] = title
    ws.merge_cells('B2:C2'); ws['B2'] = 'Year ended 31 March'
    ws['B3'] = '2025'; ws['C3'] = '2024'
    rows = [('Staff costs', 125000, 118500), ('Travel', 4200.5, 3900), ('Consultancy', 0, 12000)]
    for i, (label, a, b) in enumerate(rows, 4):
        ws.cell(i, 1, label); ws.cell(i, 2, a).number_format = '#,##0'; ws.cell(i, 3, b).number_format = '#,##0'
    ws['A7'] = 'Total'; ws['B7'] = '=SUM(B4:B6)'
    ws['A8'] = 'Overspend rate'; ws['B8'] = 0.035; ws['B8'].number_format = '0.0%'
    ws['A10'] = 'Figures are unaudited.'
    h = wb.create_sheet('Hidden workings'); h['A1'] = 'Reserve'; h['B1'] = 7777; h.sheet_state = 'hidden'
    out = io.BytesIO(); wb.save(out); return out.getvalue()


def docx_bytes():
    import docx
    d = docx.Document()
    d.sections[0].header.paragraphs[0].text = 'Confidential draft'
    d.sections[0].footer.paragraphs[0].text = 'Prepared by the finance team'
    d.add_heading('Board paper: pension scheme', level=1)
    d.add_paragraph('The scheme deficit fell during the year because of higher gilt yields.')
    d.add_paragraph('The table below shows the movement in the liability.')
    t = d.add_table(rows=3, cols=3)
    for r, row in enumerate([('', '2025 £m', '2024 £m'), ('Opening liability', '412.6', '455.1'), ('Closing liability', '398.2', '412.6')]):
        for c, v in enumerate(row): t.cell(r, c).text = v
    d.add_heading('Recommendation', level=2)
    d.add_paragraph('The board is asked to note the position, set out in note 6 to the accounts.')
    out = io.BytesIO(); d.save(out); return out.getvalue()


def pptx_bytes():
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[5]); s.shapes.title.text = 'Quarterly revenue'
    data = CategoryChartData(); data.categories = ['Q1', 'Q2', 'Q3']; data.add_series('Revenue £k', (310, 295, 342))
    s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.5), Inches(6), Inches(4), data)
    s.notes_slide.notes_text_frame.text = 'Q3 includes the one-off licence sale.'
    s2 = prs.slides.add_slide(prs.slide_layouts[5]); s2.shapes.title.text = 'Headcount'
    t = s2.shapes.add_table(3, 2, Inches(1), Inches(1.5), Inches(4), Inches(1.5)).table
    for r, row in enumerate([('Team', 'FTE'), ('Finance', '14'), ('Audit', '6')]):
        for c, v in enumerate(row): t.cell(r, c).text = v
    out = io.BytesIO(); prs.save(out); return out.getvalue()
