import json, re, copy, sys
from pathlib import Path
gold=json.load(open('../gold_draft.json')); F={f['fact_id']:f for f in gold['facts']}
PAGES=[7,11,49,109,129,143,144,247,254]
def tables_for(page):
    groups={}
    for f in gold['facts']:
        if f['page']!=page or f['kind']!='table_cell': continue
        m=re.match(r"(P\d+(?:-[A-Z]+)?)-R(\d+)-(C\d+|AMT|NOTE)$",f['fact_id'])
        if not m: continue
        pre,r,c=m.groups(); groups.setdefault(pre,{}).setdefault(r,{})[c]=f['raw']
    out=[]
    for pre,rows in groups.items():
        if pre=='P49':
            cols=[{"col_id":"AMT","header_path":[F['P49-HDR-C3']['raw']]},{"col_id":"NOTE","header_path":[F['P49-HDR-C4']['raw']]}]
            rl=lambda r:F[f'P49-R{int(r)}-TYPE']['raw']
        else:
            cids=sorted({c for v in rows.values() for c in v},key=lambda x:int(x[1:]))
            cols=[{"col_id":c,"header_path":re.sub(r" \[superscript \d+\]","",F[f'{pre}-HDR-{c}']['raw']).split(' > ')} for c in cids]
            rl=lambda r:(F.get(f'{pre}-R{r}-LABEL') or F.get(f'{pre}-R{int(r)}-LABEL'))['raw']
        out.append({"title":pre,"columns":cols,"rows":[{"row_id":r,"label":rl(r)} for r in sorted(rows,key=int)],
                    "cells":[{"row_id":r,"col_id":c,"raw":v} for r,cs in rows.items() for c,v in cs.items()]})
    return out
def page_json(page):
    blocks=[]; figs=[]
    for f in gold['facts']:
        if f['page']!=page: continue
        if f['kind'] in ('footnote','heading','paragraph','text','legend','chart_label','caption','page_furniture','table_text','row_label','table_header') and f['fact_id']!='P11-EMPTY':
            blocks.append({"id":f['fact_id'],"type":"paragraph","bbox":[0,0,0,0],"text":f['raw'].replace(' > ',' ')})
        if f['kind'] in ('chart_datapoint','infographic_datapoint'):
            lab=re.sub(r"^Figure 2 \| | \|.*$","",f['label']).split(" (")[0] if f['kind']=='chart_datapoint' else f['label']
            figs.append({"label":lab,"raw_value":f['raw']})
    if page==11: blocks=[{"id":"b1","type":"footer","bbox":[0,0,0,0],"text":"10"}]
    return {"page_orientation_seen":"upright","blocks":blocks,"tables":tables_for(page),"figures":[{"title":"x","datapoints":figs}] if figs else [],"uncertain":[]}
base=Path('test/raw'); 
for m in ('perfect','corrupt'): (base/m).mkdir(parents=True,exist_ok=True)
for p in PAGES:
    d=page_json(p); json.dump(d,open(base/'perfect'/f'p{p:03d}.json','w'),ensure_ascii=False)
    c=copy.deepcopy(d)
    if p==144:
        t=c['tables'][0]
        for x in t['cells']:
            if x['row_id']=='15' and x['col_id']=='C1': x['raw']='28,873'   # PLANT 1: Group value put in Core column (C1 shows C2's)
            if x['row_id']=='15' and x['col_id']=='C2': x['raw']='20,714'   #           and vice versa -> 2 wrong_column
            if x['row_id']=='17' and x['col_id']=='C2': x['raw']='7,147'    # PLANT 2: brackets dropped -> sign_error
            if x['row_id']=='13' and x['col_id']=='C4': x['raw']='3,438'    # PLANT 3: digit transposition -> wrong_value
    if p==11: c['blocks'].append({"id":"b2","type":"paragraph","bbox":[0,0,0,0],"text":"HM Treasury Annual Report"})  # PLANT 4: invented text
    if p==129: c['blocks']=[b for b in c['blocks'] if b['id']!='P129-B05-FULL']   # PLANT 5: dropped bullet
    if p==7:
        for fg in c['figures'][0]['datapoints']:
            if fg['label'].startswith('GDP growth'): fg['raw_value']='2.4%'   # PLANT 6: wrong pairing (CPI value under GDP)
    json.dump(c,open(base/'corrupt'/f'p{p:03d}.json','w'),ensure_ascii=False)
json.dump(page_json(109),open(base/'perfect'/'p109_raw.json','w')); json.dump(page_json(109),open(base/'corrupt'/'p109_raw.json','w'))
# html variant: paddle-like JSON with HTML tables
(base/'html').mkdir(exist_ok=True)
for p in PAGES:
    d=page_json(p); bl=[]
    for b in d['blocks']: bl.append({"block_label":"text","block_content":b['text'],"block_bbox":[0,0,0,0]})
    for t in d['tables']:
        depth=max(len(c['header_path']) for c in t['columns'])
        hdr=''
        for lvl in range(depth):
            hdr+='<tr><td></td>'+''.join(f"<td>{(c['header_path']+['']*depth)[lvl] if lvl<len(c['header_path']) else ''}</td>" for c in t['columns'])+'</tr>'
        cell={(x['row_id'],x['col_id']):x['raw'] for x in t['cells']}
        body=''.join('<tr><td>'+r['label']+'</td>'+''.join(f"<td>{cell.get((r['row_id'],c['col_id']),'')}</td>" for c in t['columns'])+'</tr>' for r in t['rows'])
        bl.append({"block_label":"table","block_content":f"<table>{hdr}{body}</table>","block_bbox":[0,0,0,0]})
    for fg in d['figures']:
        for dp in fg['datapoints']: bl.append({"block_label":"text","block_content":f"{dp['label']} {dp['raw_value']}"})
    json.dump({"parsing_res_list":bl},open(base/'html'/f'p{p:03d}.json','w'),ensure_ascii=False)
print('ok')
