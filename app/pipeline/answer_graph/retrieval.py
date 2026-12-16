"""Case-scoped retrieval over verified document schemas, with exact result inventories."""
from functools import cached_property
import json
import math
from pathlib import Path
import re
import os

from langchain_core.embeddings import Embeddings
from langchain_core.tools import tool
from langchain_postgres import PGVectorStore, PGEngine
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import URL
import db, documents, embed, storage_contract
from multi_document import ref


class Encoder(Embeddings):
    def embed_query(self,text):
        return self.embed_documents([text])[0]

    def embed_documents(self,texts):
        vectors=embed.embed(texts)
        if any(len(v)!=db.DIM for v in vectors):
            raise ValueError('embedding dimension differs from configured storage')
        return vectors


SEMANTIC_DISTANCE=0.55
SEMANTIC_LIMIT=8


class Candidates(list):
    """Lexical matches and a bounded semantic shortlist, with omitted counts."""
    def __init__(self,rows,excluded,exact_recovered=0,pointer_slots=()):
        super().__init__(rows)
        self.excluded=excluded
        self.exact_recovered=exact_recovered
        self.pointer_slots=pointer_slots


def window(rows,cursor=0,limit=12):
    if not 0<=cursor<=len(rows) or not 1<=limit<=100:
        raise ValueError('invalid cursor or limit')
    part=rows[cursor:cursor+limit]
    end=cursor+len(part)
    result=dict(results=part,total=len(rows),returned=len(part),next_cursor=end if end<len(rows) else None)
    if isinstance(rows,Candidates):
        if rows.exact_recovered:result['exact_recovered']=rows.exact_recovered
        result['pointer_slots']=[s for s in rows.pointer_slots if cursor < s['rank'] <= end]
        result.update(excluded=rows.excluded,semantic_limit=SEMANTIC_LIMIT,max_distance=SEMANTIC_DISTANCE)
    return result


def prioritize_pointers(query, ranked, *, slots=None):
    """Reserve up to two first-window positions for relevant source passages.

    Stay inside the permission-filtered hybrid shortlist. Compare the query
    to text near the actual citation, not the generated document header.
    Full rankings and omitted counts remain available for pagination.
    """
    from .references import EXPLICIT, QUOTED_SECTION, SEE, masked
    def terms(text):
        return [word for word in re.findall(r'[^\W_]+',text.casefold())
                if len(word)>2 and word not in {'the','and','for','how','are','what','where',
                    'which','report','page','pages','this','that','from','with','does','its'}]
    question=terms(query)
    tokens=set(question)
    if len(tokens)<2 or len(ranked)<=4:return ranked
    pairs=set(zip(question,question[1:]))
    def relevance(row):
        if row['kind']!='text_section':return 0
        text=masked(row['text'])
        best=0
        for pattern in (EXPLICIT,QUOTED_SECTION,SEE):
            for m in pattern.finditer(text):
                window=terms(text[max(0,m.start()-185):m.end()+80])
                common=len(tokens.intersection(window))
                adjacent=len(pairs.intersection(zip(window,window[1:])))
                if common>=3 or adjacent:
                    best=max(best,common+2*adjacent)
        return best
    leaders=ranked[:4]
    candidates=sorted(((relevance(row),i) for i,row in enumerate(ranked[4:],4)),
                      key=lambda item:(-item[0],item[1]))
    chosen=[i for score,i in candidates[:2] if score]
    if slots is not None:
        slots.extend(dict(rank=rank,original_rank=i+1,source_id=ranked[i]['source_id'])
                     for rank,i in enumerate(chosen,5))
    return leaders+[ranked[i] for i in chosen]+[r for i,r in enumerate(ranked[4:],4) if i not in chosen]


def check_chunk_inventory(run, keys, doc):
    """Compare to the verification-time inventory, never to a second live query."""
    path=run/'receipts/c2_verify.json'
    receipt=json.loads(path.read_text()) if path.exists() else {}
    if path.exists():
        if not isinstance(receipt,dict) or receipt.get('status')!='ok':
            raise ValueError('Invalid verification receipt')
        identity=receipt.get('document') or {}
        if any(identity.get(k,doc[k])!=doc[k] for k in ('case_id','document_id')):
            raise ValueError('Foreign verification receipt')
        if any(receipt.get(k)!=len(keys) for k in ('chunks_expected','stored','indexed')):
            raise ValueError('Chunk inventory differs from verification count')
    expected=receipt.get('chunk_ids_sha256')
    if 'chunk_ids_sha256' not in receipt:
        # Legacy adoption verified its run files but wrote no ID digest.
        with (run/'stageC/chunks.jsonl').open() as stream:
            expected=storage_contract.chunk_id_digest(json.loads(line)['chunk_id'] for line in stream if line.strip())
    if len(set(keys))!=len(keys) or storage_contract.chunk_id_digest(keys)!=expected:
        raise ValueError('Chunk inventory differs from verified IDs')


def row_geometry(row, cell_ids, rows, blocked):
    """Recover an unpositioned row only from its complete scoped cell inventory."""
    import math
    if not cell_ids or row['source_id'] in blocked or row['kind'] != 'table_row':
        return None
    units=set(row.get('units') or ())
    boxes=[]
    tables=set()
    for key in cell_ids:
        cell=rows.get(key)
        if (key not in units or key in blocked or not cell or cell['kind']!='cell'
                or cell['document_id']!=row['document_id'] or cell['page']!=row['page']):
            return None
        box=cell.get('bbox')
        if (not isinstance(box,(list,tuple)) or len(box)!=4
                or not all(type(n) in (float,int) and math.isfinite(n) for n in box)
                or not (0<=box[0]<box[2] and 0<=box[1]<box[3])):
            return None
        boxes.append(box)
        tables.add(cell.get('table'))
    if len(tables)!=1 or None in tables or len(set(cell_ids))!=len(cell_ids):
        return None
    # A spread across different baselines cannot locate a single row.
    if max(box[1] for box in boxes)>=min(box[3] for box in boxes):
        return None
    top=min(box[1] for box in boxes)
    return [[row['page'],top,max(box[3] for box in boxes)-top,0,len(row['text'])]]


class Corpus:
    def __init__(self,conn,selection):
        if not selection or len({d['case_id'] for d in selection})!=1:
            raise ValueError('select one registered case')
        self.conn=conn
        self.docs={d['document_id']:documents.resolve(conn,d['case_id'],d['document_id']) for d in selection}
        self.rows={}
        self.blocked=set()
        self.pages={}
        self.labels={}
        self.stores={}
        self.range_summaries={}
        self.navigation_layout={}
        self.chunk_ids={}
        table_members={}
        for d,doc in self.docs.items():
            def records(table,fields):
                q=sql.SQL('SELECT {} FROM {}.{}').format(sql.SQL(fields),sql.Identifier(doc['schema_name']),sql.Identifier(table))
                return conn.execute(q).fetchall()
            inventory=records('pages','page,printed_page')
            self.labels[d]=dict(inventory)
            for p,label in inventory:self.pages[d,p]=[]
            self.range_summaries[d]=[]
            carrier=None
            def add(key,kind,page,**info):
                sid=ref(doc,key)
                if sid in self.rows: raise ValueError('source identity collision')
                row=dict(source_id=sid,document_id=d,file=doc['document_name'],kind=kind,page=page,
                         carrier_message=info.pop('carrier',carrier),
                         printed_page=self.labels[d].get(page),**info)
                self.rows[sid]=row
                for pg in row.get('pages') or ([page] if page else []):
                    self.pages.setdefault((d,pg),[]).append(sid)
            chunks=records('chunks','chunk_id,kind,page,text,metadata,embed_model,source_units,msg_key')
            check_chunk_inventory(Path(doc['run_path']),[r[0] for r in chunks],doc)
            self.chunk_ids[d]=frozenset(row[0] for row in chunks)
            for key,kind,p,text,meta,model,units,msg in chunks:
                if model!=embed.name(): raise ValueError('stored and query embedding models differ')
                meta=meta or {}
                if meta.get('case_id',doc['case_id'])!=doc['case_id'] or meta.get('document_id',d)!=d:
                    raise ValueError('Foreign chunk provenance')
                if d!='thread' and meta.get('carrier_message'):
                    if carrier and carrier!=meta['carrier_message']:raise ValueError('Conflicting attachment carriers')
                    carrier=meta['carrier_message']
                if meta.get('navigation_layout'):
                    self.navigation_layout[ref(doc,key)]=meta['navigation_layout']
                elif kind=='table_row' and isinstance(meta.get('cells'),list):
                    table_members[ref(doc,key)]=[ref(doc,cell) for cell in meta['cells']]
                self.range_summaries[d].extend(meta.get('range_summaries',[]))
                add(key,kind,p,text=text,pages=meta.get('pages'),units=[ref(doc,u) for u in units],
                    carrier=meta.get('carrier_message') or msg,archive_path=meta.get('archive_path'),
                    reference_index=(meta or {}).get('reference_index'),
                    message=ref(doc,msg) if msg else None,verification=(meta or {}).get('verification'))
                if str((meta or {}).get('verification')).startswith('UNRESOLVED'):
                    self.blocked.add(ref(doc,key))
            for key,mid,sent,sender,body,chrono in records('messages','msg_key,message_id,sent,sender,body,chrono'):
                add(key,'message',None,carrier=key,text=body,sender=sender,date=str(sent) if sent else None,
                    message_id=mid,chrono=chrono)
            cells={c['cell_id']:c for c in map(json.loads,(Path(doc['run_path'])/'stageC/cells_labeled.jsonl').read_text().splitlines())}
            for key,p,val,row,col,period,unit,status,table in records('cells','cell_id,page,value,row_label,col_header,period,unit,verification,table_id'):
                c=cells[key]
                if (c['page'],c['value'])!=(p,val):raise ValueError('cell file differs from database')
                if c.get('status')=='blank' or c.get('arithmetic_status')=='discrepancy' or str(status).startswith('UNRESOLVED'):
                    self.blocked.add(ref(doc,key))
                add(key,'cell',p,value=val,row=row,column=col,period=period,unit=unit,
                    numeric_context=c.get('numeric_context'),verification=status,table=ref(doc,table) if table else None,bbox=c.get('bbox_pt'),
                    text=' | '.join(str(v or '') for v in (row,col,period,unit,val)))

        # A row can repeat an excluded value verbatim. Route hits for that
        # row to its individually eligible cells, without sending row text.
        self.blocked.update(sid for sid,row in self.rows.items() if row['kind']=='table_row'
                            and self.blocked.intersection(row.get('units',())))

        for sid,members in table_members.items():
            geometry=row_geometry(self.rows[sid],members,self.rows,self.blocked)
            if geometry:
                self.navigation_layout[sid]=geometry

    def authorize(self,sid,document_id):
        """Recheck returned identities and purpose after ranking, before model use."""
        row=self.rows.get(sid)
        doc=self.docs.get(document_id)
        if (not doc or not row or row['source_id']!=sid or row['document_id']!=document_id
                or not sid.startswith(ref(doc,'')) or sid in self.blocked):
            raise ValueError('Evidence outside approved attachment scope.')
        purpose=getattr(self,'limits',{}).get(document_id)
        if purpose:
            from conversation.policy import matches_purpose
            label=' '.join(str(row.get(k) or '') for k in ('row','period','column'))
            if row['kind']!='cell' or not matches_purpose(purpose,label,cell=True):
                raise ValueError('Evidence outside approved purpose.')
        return row

    @cached_property
    def engine(self):
        params=conninfo_to_dict(db.DSN)
        url=URL.create('postgresql+psycopg',username=params.pop('user',None),password=params.pop('password',None),
                       database=params.pop('dbname',None),query=params)
        return PGEngine.from_connection_string(url)

    def close(self):
        if 'engine' in self.__dict__:self.engine._run_as_sync(self.engine.close())

    def complete_distances(self,doc,vector,hits,expected):
        """HNSW may return fewer than k rows even for k = the corpus size.

        Recover missing distances by primary key, without approximate ordering.
        Never accept a foreign, duplicate, null, or still-missing result.
        """
        distances={}
        def add(key,distance):
            if (key not in expected or key in distances or distance is None
                    or not math.isfinite(distance)):
                raise ValueError('Invalid vector inventory or distance')
            distances[key]=distance
        for item,distance in hits:add(item.id,distance)
        missing=expected-distances.keys()
        if missing:
            query=sql.SQL("""SELECT chunk_id, embedding OPERATOR(public.<=>) %s::public.vector
                             FROM {}.chunks WHERE chunk_id = ANY(%s)""").format(sql.Identifier(doc['schema_name']))
            for key,distance in self.conn.execute(query,(vector,sorted(missing))).fetchall():
                add(key,distance)
        if distances.keys()!=expected:
            raise ValueError(f'incomplete vector inventory: {len(distances)} of {len(expected)}')
        return distances.items(),len(missing)

    def search(self,query,document_id=None,page=None,kind=None):
        docs=[self.docs[document_id]] if document_id else self.docs.values()
        sem,lex=[],[]
        omitted=set()
        visible_targets={}
        recovered=0
        vector=Encoder().embed_query(query)
        words=re.findall(r'\w+',query)
        terms=' | '.join(words)
        # Do not reintroduce English stop words into every lexical shortlist.
        simple_terms=' | '.join(w for w in words if not w.isascii() or os.getenv('PIPELINE_SIMPLE_FTS')=='1')
        for doc in docs:
            d=doc['document_id']
            if d not in self.stores:
                self.stores[d]=PGVectorStore.create_sync(self.engine,Encoder(),'chunks',schema_name=doc['schema_name'],
                    content_column='text',id_column='chunk_id',metadata_columns=['kind','page'],metadata_json_column='metadata')
            rows=self.conn.execute(sql.SQL("""SELECT chunk_id,greatest(ts_rank_cd(tsv, to_tsquery('english',%s)),
                ts_rank_cd(to_tsvector('simple',coalesce(text,'')),to_tsquery('simple',%s)))
                FROM {}.chunks""").format(sql.Identifier(doc['schema_name'])),[terms,simple_terms or None]).fetchall()
            expected=getattr(self,'chunk_ids',{}).get(d)
            if expected is not None and (len(rows)!=len(expected) or {key for key,_ in rows}!=expected):
                raise ValueError('Chunk inventory changed since loading the document')
            if not rows:continue
            hits=self.stores[d].similarity_search_with_score_by_vector(vector,k=len(rows))
            # Distance alone admits boilerplate. Bound semantic-only expansion per
            # document and retain every lexical hit independently. Never rank hidden rows.
            eligible={}
            distances,count=self.complete_distances(doc,vector,hits,{key for key,_ in rows})
            recovered+=count
            for key,distance in distances:
                sid=ref(doc,key)
                row=self.rows[sid]
                if page is not None and sid not in self.pages.get((d,page),[]):continue
                targets=(row.get('units',[]) if kind=='cell' or sid in self.blocked else [row.get('message') or sid])
                visible=[target for target in targets if target in self.rows and target not in self.blocked
                         and (not kind or self.rows[target]['kind']==kind)]
                if visible:
                    eligible[sid]=distance
                    visible_targets[sid]=visible
            for i,(distance,sid) in enumerate(sorted((v,k) for k,v in eligible.items())):
                if i<SEMANTIC_LIMIT and distance<=SEMANTIC_DISTANCE:sem.append((distance,sid))
                else:omitted.add(sid)
            for key,rank in rows:
                if rank>0 and ref(doc,key) in eligible:lex.append((-rank,ref(doc,key)))
        score={}
        for ranked in (sem,lex):
            for rank,(_,sid) in enumerate(sorted(ranked)):
                for target in visible_targets[sid]:
                    score[target]=score.get(target,0)+1/(60+rank)
        omitted.difference_update(sid for _,sid in lex)
        ranked=[self.rows[s] for s in sorted(score,key=lambda s:(-score[s],s))]
        slots=[]
        ordered=prioritize_pointers(query,ranked,slots=slots)
        return Candidates(ordered,len(omitted),recovered,slots)


def build_tools(corpus,check,math):
    @tool
    def list_documents(cursor:int=0,limit:int=50)->dict:
        """List only authorized documents and the messages carrying or selecting each one."""
        links = {}
        for sid, row in corpus.rows.items():
            if sid in getattr(corpus, 'blocked', ()) or row['kind'] != 'message':
                continue
            for item in row.get('attachments', []):
                links.setdefault(item['document_id'], []).append(dict(source_id=sid,role=item['role']))
        return window([dict(document_id=key, name=doc.get('document_name'), messages=links.get(key, []),
                            pages=sum(1 for d,p in corpus.pages if d==key))
                       for key,doc in corpus.docs.items()],cursor,limit)

    @tool
    def search(query:str,document_id:str|None=None,page:int|None=None,kind:str|None=None,cursor:int=0,limit:int=12)->dict:
        """Search selected documents with PGVector and full-text rank fusion."""
        return window(corpus.search(query,document_id,page,kind),cursor,limit)

    @tool
    def read_range(document_id:str,page_from:int,page_to:int,cursor:int=0,limit:int=50)->dict:
        """Read compact physical-page summaries over an inclusive interval. The cursor counts pages."""
        if document_id not in corpus.docs or not 1<=page_from<=page_to or page_to-page_from>=len(corpus.pages):
            raise ValueError('Invalid page range')
        selected=window(list(range(page_from,page_to+1)),cursor,limit)
        pages=[]
        for page in selected['results']:
            sources=[]
            for sid in corpus.pages[document_id,page]:
                if sid in getattr(corpus,'blocked',()):continue
                row=corpus.rows[sid]
                if row['document_id']!=document_id:raise ValueError('Range crosses documents')
                if hasattr(corpus,'authorize'):corpus.authorize(sid,document_id)
                text=row['text']
                preview=(row.get('reference_index') or {}).get('preview',text[:220])
                if preview!=text[:220]:raise ValueError('Page summary differs from source')
                sources.append(dict(source_id=sid,document_id=document_id,file=row.get('file'),
                                    carrier_message=row.get('carrier_message'),preview=preview,
                                    omitted_characters=len(text)-len(preview)))
            pages.append(dict(page=page,sources=sources))
        from .references import range_digest
        return dict(selected,results=pages,document_id=document_id,file=corpus.docs[document_id].get('document_name'),
                    summaries=range_digest(corpus,document_id,set(selected['results'])))

    @tool
    def follow_reference(source_id:str,ref_id:str)->dict:
        """Resolve an actual printed pointer on an authorized source in its document."""
        from .references import Resolver,indexed_refs
        if source_id in getattr(corpus,'blocked',()):raise ValueError('Excluded source')
        row=corpus.rows[source_id]
        if hasattr(corpus,'authorize'):corpus.authorize(source_id,row['document_id'])
        item=next((r for r in indexed_refs(row,layout=getattr(corpus,'navigation_layout',{}).get(source_id)) if r['ref_id']==ref_id),None)
        if item is None:raise ValueError('Unknown source pointer')
        pages,reason=Resolver(corpus).pages(item,require_extent=True)
        return window([dict(item,pages=pages,reason=reason,document_id=row['document_id'],
                            file=row.get('file'),carrier_message=row.get('carrier_message'))])

    @tool
    def read_page(document_id:str,page:int,cursor:int=0,limit:int=50)->dict:
        """Read source records on one physical page."""
        return window([corpus.rows[k] for k in corpus.pages[document_id,page] if k not in getattr(corpus,"blocked",set())],cursor,limit)

    @tool
    def lookup_cells(row_contains:str,document_id:str|None=None,page:int|None=None,cursor:int=0,limit:int=40)->dict:
        """Return source cells matching a row label and optional document and page."""
        return window([x for x in corpus.rows.values() if x['kind']=='cell' and x['source_id'] not in getattr(corpus,'blocked',set())
            and (document_id is None or x['document_id']==document_id) and (page is None or x['page']==page)
            and row_contains.casefold() in (x['row'] or '').casefold()],cursor,limit)

    @tool
    def get_email_thread(cursor:int=0,limit:int=50)->dict:
        """Return selected messages in chronological order."""
        return window(sorted((x for x in corpus.rows.values() if x['kind']=='message' and x['source_id'] not in getattr(corpus,'blocked',set())),key=lambda x:x['chrono']),cursor,limit)

    @tool
    def read_note(document_id:str,target:str,cursor:int=0,limit:int=50)->dict:
        """Locate a note by its heading."""
        if re.fullmatch(r'\d+(?:\.\d+)*(?:\([a-z0-9]+\))*',target,re.I):
            from .references import Resolver
            pages,reason=Resolver(corpus).pages(
                dict(document=document_id,kind='note',target=target,from_source_id=None),require_extent=True)
            if any((document_id,p) not in corpus.pages for p in pages):
                reason='target page unavailable'
            # This tool is also a locator. Keep the located page visible
            # without presenting an unbounded range as a complete note.
            keys=dict.fromkeys(k for page in pages for k in corpus.pages.get((document_id,page),())
                               if k not in getattr(corpus,'blocked',set()))
            result=window([corpus.authorize(k,document_id) if hasattr(corpus,'authorize') else corpus.rows[k]
                           for k in keys],cursor,limit)
            return dict(result,reason=reason,extent_established=not reason)
        pattern=re.compile(r'(?im)^\s*(?:note\s+)?'+re.escape(target)+r'(?=\s|[.:)]|$)')
        return window([x for x in corpus.rows.values() if x['document_id']==document_id and x['source_id'] not in getattr(corpus,'blocked',set()) and pattern.search(x['text'])],cursor,limit)

    @tool
    def page_check(source_id:str)->dict:
        """Read the printed value and context from its marked image."""
        if source_id in getattr(corpus,'blocked',set()):raise ValueError('source excluded by file policy')
        return window([check(corpus.rows[source_id])])

    @tool
    def calculate(expression:str,inputs:dict[str,str])->dict:
        """Calculate using checked fact IDs only."""
        return window([math(expression,inputs)])
    return {t.name:t for t in (search,read_page,lookup_cells,get_email_thread,read_note,page_check,calculate,list_documents,read_range,follow_reference)}

