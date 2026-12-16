"""Create five synthetic emails locally, without a model or real customer documents."""
import io,zipfile,json,hashlib
from pathlib import Path
from email.message import EmailMessage
import email.policy
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib import colors
from reportlab.platypus import Table,TableStyle
from docx import Document
from openpyxl import Workbook
f=Path(__file__).resolve().parent/'practice'
f.mkdir(mode=0o700,exist_ok=False)
def report(title,n,whole=False):
 b=io.BytesIO()
 c=Canvas(b,pagesize=(595,842),invariant=True)
 for i in range(1,n+1):
  c.setFillColorRGB(.06,.21,.33); c.setFont('Helvetica-Bold',17); c.drawString(54,765,title)
  heading='Harbour maintenance schedule' if i==1 else 'Tidal equipment cost' if i==66 else 'Maintenance record for berth '+str(i)
  c.setFont('Helvetica-Bold',14); c.drawString(54,704,heading)
  txt=['The harbour trustees review equipment expenditure at the close of each fiscal year.',
       'These results cover operations of the named harbour only. The board reconciles',
       'asset costs to signed work orders. Payments are recorded on completion of work.']
  if n>2:
   if i==1: txt+=['For the maintenance schedule, see pages 3-64.']
   elif i==3: txt+=['For the replacement cost of the tidal equipment, see page 66.']
   elif i==66: txt+=['The replacement cost for tidal equipment was EUR 74,620.']
   else: txt+=['Inspection of berth %d was completed. No replacement costs are reported here.'%i]
  else:
   txt+=['The harbour collected EUR 18,320 in mooring fees in 2025.' if title.startswith('Elm') else 'The harbour collected EUR 92,137 in mooring fees in 2025.']
  if whole:txt=[line.replace('18,320','18320') for line in txt]
  c.setFont('Helvetica',11)
  for j,line in enumerate(txt): c.drawString(54,664-18*j,line)
  if i==1:
   c.setFont('Helvetica-Bold',12);c.drawString(54,529,'Operating income by year (EUR)')
   cells=[['Revenue category','2025','2024'],['Mooring fees','18,320' if title.startswith('Elm') else '92,137','15,260'],['Pilotage','4,660','3,400']]
   if whole:cells=[[v.replace(',','') for v in row] for row in cells]
   a=Table(cells,colWidths=(220,110,110),rowHeights=30)
   a.setStyle(TableStyle([('FONTNAME',(0,0),(-1,0),'Helvetica-Bold'),('GRID',(0,0),(-1,-1),.7,colors.grey),('ALIGN',(1,0),(-1,-1),'RIGHT'),('VALIGN',(0,0),(-1,-1),'MIDDLE')]))
   a.wrapOn(c,460,200);a.drawOn(c,54,417)
  c.setFont('Helvetica',10);c.drawCentredString(298,42,str(i));c.showPage()
 c.save()
 return b.getvalue()
def packed(entries):
 b=io.BytesIO()
 with zipfile.ZipFile(b,'w',zipfile.ZIP_DEFLATED) as z:
  for k,v in entries.items():z.writestr(k,v)
 return b.getvalue()
def mail(name,body,files=(),html=False):
 e=EmailMessage(policy=email.policy.SMTP); e['Subject']='Harbour accounts | '+name;e['From']='Marin <marin@example.test>';e['To']='Jo <jo@example.test>';e['Date']='Wed, 16 Dec 2026 16:45:10 +0000';e['Message-ID']='<'+name+'@example.test>'
 e.set_content(body,subtype='html' if html else 'plain')
 for filename,data in files:e.add_attachment(data,maintype='application',subtype=filename.split('.')[-1],filename=filename)
 (f/(name+'.eml')).write_bytes(e.as_bytes())
elm=report('Elm Harbour | Accounts 2025',1);tide=report('South Basin | Annual review 2025',66)
(f/'elm.pdf').write_bytes(elm);(f/'south.pdf').write_bytes(tide)
mail('harbour','Please use the attached Elm Harbour annual accounts. What were the mooring fees in 2025?', [('elm.pdf',elm)])
mail('no_files','<html><body><p>Dear Jo,</p><p>The board has moved its meeting to 8 July 2027. No documents are attached.</p><p>Regards, Marin</p></body></html>',html=True)
w=Workbook();w.active.title='Port logistics';w.active.append(['Zone','Containers']);w.active.append(['Ferry quay',371]);b=io.BytesIO();w.save(b)
d=Document();d.add_heading('Quay reconciliation',0);d.add_paragraph('The loading supervisor confirmed the count after the evening shift.');t=io.BytesIO();d.save(t)
mail('nested','Please review the manifest and supporting note in this archive.',[('quay.zip',packed({'log.zip':packed({'manifest.xlsx':b.getvalue()}),'checks.docx':t.getvalue()}))])
mail('two_reports','Read both attachments. Starting from the South Basin maintenance schedule, find the replacement cost for tidal equipment. Keep the two harbours separate.',[('south.pdf',tide),('elm.pdf',elm)])
mail('whole_euros','The figures are in whole euros. What is the total of mooring fees and pilotage for 2025?', [('whole.pdf',report('Elm Harbour | Whole euros',1,True))])
(f/'expected.json').write_text(json.dumps({'whole_euros':'EUR 18320 and EUR 4660, sum EUR 22980.','harbour':'Elm 2025 mooring fees EUR 18,320 p1. Pilotage EUR 4,660. Comma convention may need clarification for arithmetic.','no_files':'HTML, 0 files, 8 July 2027','nested':'one nested manifest 371 Ferry quay, one note about the evening shift','two_reports':'South 1 -> 3-64 -> 66, EUR 74,620. South p1 EUR 92,137 vs Elm p1 EUR 18,320.'},indent=2))
for p in sorted(f.glob('*.eml')):print(p.name,'email-'+hashlib.sha256(p.read_bytes()).hexdigest()[:24])
