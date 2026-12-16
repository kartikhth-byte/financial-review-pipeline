"""LangChain loaders preserve MIME identities, original bytes and native cell geometry."""
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document


class EmailLoader(BaseLoader):
    def __init__(self,path):
        self.path=path

    def lazy_load(self):
        import email_thread
        self.envelope=email_thread.parse_email(self.path.read_bytes())
        for message in self.envelope['messages']:
            yield Document(page_content=message.get('body') or '',
                           metadata=dict({k:v for k,v in message.items() if k!='body'},document_id='thread',filename=self.path.name))


class RenderLoader(BaseLoader):
    """Render only a previously admitted PDF. Never share a PDFium page between threads."""
    def __init__(self,path,folder):
        self.path,self.folder=path,folder

    def lazy_load(self):
        import pypdfium2 as pdfium
        doc=pdfium.PdfDocument(str(self.path))
        try:
            for i in range(len(doc)):
                page=None
                try:
                    page=doc[i]
                    w,h=page.get_size()
                    layer=page.get_textpage()
                    try:text=layer.get_text_range()
                    finally:layer.close()
                    image=page.render(scale=300/72).to_pil().convert('RGB')
                    path=self.folder/f'p{i+1:03d}_asrendered.png'
                    image.save(path)
                    ink=sum(v<230 for v in image.convert('L').resize((200,260)).getdata())/(200*260)
                    yield Document(page_content=text,metadata=dict(page=i+1,width_pt=round(w,1),height_pt=round(h,1),
                        px=f'{image.width}x{image.height}',ink_fraction=round(ink,4),path=str(path)))
                except Exception as error:
                    yield Document(page_content='',metadata=dict(page=i+1,status='render_failed',
                                   error=f'{type(error).__name__}: {error}'))
                finally:
                    if page is not None:page.close()
        finally:doc.close()


class NativeLoader(BaseLoader):
    def __init__(self,path,kind,filename,builder):
        self.path,self.kind,self.filename,self.builder=path,kind,filename,builder

    def lazy_load(self):
        import o1_office as native
        handler={'xlsx':native.read_xlsx,'docx':native.read_docx,'pptx':native.read_pptx,
                 'text':lambda path,b:native.read_text(path,b,self.filename)}[self.kind]
        handler(self.path,self.builder)
        for chunk in self.builder.chunks:
            yield Document(page_content=chunk['text'],metadata={k:v for k,v in chunk.items() if k!='text'})

