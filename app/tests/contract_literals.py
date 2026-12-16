"""Bounded static evaluation for the product-entrypoint audit. Never execute the scanned source."""
import ast
import re
import string

LIMIT = 16384


def literal(node, constants, depth=0):
    if depth>20:
        return None

    def read(value):
        return literal(value,constants,depth+1)

    def join(parts, separator=''):
        if (isinstance(separator,str) and len(parts)<=512 and all(isinstance(v,str) for v in parts)
                and sum(map(len,parts))+len(separator)*max(0,len(parts)-1)<=LIMIT):
            return separator.join(parts)

    try:
        if isinstance(node,ast.Constant):
            if isinstance(node.value,(str,bytes)) and len(node.value)<=LIMIT:return node.value
            if type(node.value) is int and 0<=node.value<=0x10ffff:return node.value
        if isinstance(node,ast.Name):return constants.get(node.id)
        if isinstance(node,(ast.Tuple,ast.List)) and len(node.elts)<=512:
            items=tuple(read(v) for v in node.elts)
            if all(isinstance(v,(str,bytes,int)) for v in items):return items
        if isinstance(node,ast.JoinedStr):return join([read(v) for v in node.values])
        if isinstance(node,ast.FormattedValue) and not node.format_spec:
            item=read(node.value)
            if isinstance(item,(str,int)) and node.conversion in (-1,115):return str(item)
        if isinstance(node,ast.BinOp):
            left,right=read(node.left),read(node.right)
            if isinstance(node.op,ast.Add):return join((left,right))
            if isinstance(node.op,ast.Mod) and isinstance(left,str) and not re.search(r'%(?![sdc%])',left):
                values=right if isinstance(right,tuple) else (right,)
                if all(isinstance(v,(str,int)) for v in values) and sum(len(str(v)) for v in values)+len(left)<=LIMIT:
                    return left % values
        if not isinstance(node,ast.Call) or node.keywords or len(node.args)>512:return None
        if isinstance(node.func,ast.Name):
            if node.func.id=='map' and len(node.args)==2 and isinstance(node.args[0],ast.Name) and node.args[0].id=='chr':
                codes=read(node.args[1])
                if isinstance(codes,tuple) and all(type(v) is int for v in codes):return tuple(map(chr,codes))
            if len(node.args)==1:
                arg=read(node.args[0])
                if node.func.id=='reversed' and isinstance(arg,tuple):return arg[::-1]
                if node.func.id=='chr' and type(arg) is int:return chr(arg)
                if node.func.id=='bytes' and isinstance(arg,tuple) and all(type(v) is int for v in arg):return bytes(arg)
        if not isinstance(node.func,ast.Attribute):return None
        base=read(node.func.value)
        args=[read(a) for a in node.args]
        name=node.func.attr
        if name=='decode' and isinstance(base,bytes) and (not args or args in (['utf8'],['ascii'],['utf-8'])):
            return base.decode(*args)
        if not isinstance(base,str):return None
        if name=='replace' and len(args)==2 and all(isinstance(v,str) for v in args):
            old,new=args
            if len(base)+base.count(old)*(len(new)-len(old))<=LIMIT:return base.replace(old,new)
        if name=='join' and len(args)==1 and isinstance(args[0],tuple):return join(args[0],base)
        if name=='format' and all(isinstance(v,(int,str)) for v in args):
            # Substitution only. Reject attribute/item lookups, conversion and format widths.
            parts=[]
            auto=0
            for part,key,spec,conversion in string.Formatter().parse(base):
                parts.append(part)
                if key is None:continue
                if spec or conversion or not re.fullmatch(r'[0-9]{0,3}',key):return None
                parts.append(str(args[int(key) if key else auto]))
                if not key:auto+=1
                if len(parts)>512:return None
            return join(parts)
    except (ValueError,TypeError,OverflowError,IndexError,UnicodeError):
        return None
    return None
