import ast, operator, re
from decimal import Decimal, ROUND_HALF_UP
from answer_precision import two_decimal_places
from financial_numbers import arithmetic_unit as unit_key, canonical_unit
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}

def evaluate(expression, vals, used, CALCS):
    """Run the same restricted calculator with already checked, scoped inputs."""
    if not vals or not used:raise ValueError("calculation needs a source operand")
    if (not isinstance(expression,str) or len(expression)>256 or
        not re.fullmatch(r'[A-Za-z0-9_.,+*/() \-]+',expression)):
        raise ValueError("invalid calculation syntax")
    tree = ast.parse(expression, mode="eval")
    for node in ast.walk(tree):
        if isinstance(node,ast.BinOp) and not any(isinstance(v,ast.Name) and v.id in vals for v in ast.walk(node)):
            raise ValueError('source-free arithmetic is not allowed')
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    for call in calls:
        if not (isinstance(call.func, ast.Name) and call.func.id == 'round' and len(call.args) == 2 and not call.keywords
                and isinstance(call.args[1], ast.Constant) and type(call.args[1].value) is int and 0 <= call.args[1].value <= 6):
            raise ValueError('only round(source expression, 0..6 decimal places) is allowed')
        if not any(isinstance(n, ast.Name) and n.id in vals for n in ast.walk(call.args[0])):
            raise ValueError('rounding requires a source expression')
    function_nodes = {id(c.func) for c in calls}
    used_names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and id(n) not in function_nodes}
    if used_names != set(vals): raise ValueError("every input must be used, and every variable must have a source")
    for parent in ast.walk(tree):
        for n in ast.iter_child_nodes(parent):
            if isinstance(parent, ast.Call) and n is parent.args[1]: continue
            if isinstance(n, ast.Constant) and not (isinstance(parent, ast.BinOp) and isinstance(parent.op, (ast.Mult, ast.Div))
                    and isinstance(n.value, (int, float)) and not isinstance(n.value, bool) and n.value in (100, 1000, 1000000, 1000000000)):
                raise ValueError("only explicit scaling factors in multiplication/division are allowed as constants")
    def ev(n):
        if isinstance(n, ast.Expression): return ev(n.body)
        if isinstance(n, ast.BinOp): return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp): return _OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Constant): return Decimal(str(n.value))
        if isinstance(n, ast.Name): return vals[n.id]
        if isinstance(n, ast.Call): return ev(n.args[0]).quantize(Decimal(1).scaleb(-n.args[1].value), rounding=ROUND_HALF_UP)
        raise ValueError("only + - * /, parentheses and source-bound round are allowed")
    def result_unit(n):
        if isinstance(n, ast.Expression): return result_unit(n.body)
        if isinstance(n, ast.Name): return canonical_unit(used[n.id]["unit"])
        if isinstance(n, ast.UnaryOp): return result_unit(n.operand)
        if isinstance(n, ast.Constant): return "scaling_factor"
        if isinstance(n, ast.Call): return result_unit(n.args[0])
        left, right = result_unit(n.left), result_unit(n.right)
        if isinstance(n.op, (ast.Add, ast.Sub)):
            if not str(left or "").strip() or not str(right or "").strip():
                raise ValueError("cannot add/subtract cells without explicit units")
            if unit_key(left) != unit_key(right): raise ValueError("cannot add/subtract cells with different units")
            if left == 'percent':
                if isinstance(n.op,ast.Add):
                    raise ValueError('adding percentages requires explicit authorization')
                return 'percentage points'
            return left
        if (isinstance(n.op, ast.Div) and str(left or "").strip() and str(right or "").strip()
                and unit_key(left) == unit_key(right)): return "ratio"
        if isinstance(n.op, ast.Mult) and ((left == "ratio" and isinstance(n.right, ast.Constant) and n.right.value == 100)
                                        or (right == "ratio" and isinstance(n.left, ast.Constant) and n.left.value == 100)): return "percent"
        if isinstance(n.op, ast.Div) and left == "scaling_factor":
            raise ValueError('cannot divide a scaling constant by a dimensional source')
        if right == "scaling_factor" or left == "scaling_factor":
            unit = left if right == "scaling_factor" else right
            factor_node = n.right if right == "scaling_factor" else n.left
            currency, scale, pct, other = unit_key(unit)
            scales = {"hundred": Decimal(100), "thousand": Decimal(1000), "million": Decimal(1000000), "billion": Decimal(1000000000), None: Decimal(1)}
            if currency and scale in scales:
                physical = scales[scale] / Decimal(str(factor_node.value)) if isinstance(n.op, ast.Mult) else scales[scale] * Decimal(str(factor_node.value))
                for label, factor in scales.items():
                    if factor == physical: return currency + (" " + label if label else "")
            raise ValueError('unsupported unit conversion; use an explicit supported currency scale')
        raise ValueError('unsupported unit arithmetic: division requires matching units; convert source scales explicitly first')
    output_unit = result_unit(tree)
    if output_unit == 'percent' and calls:
        raise ValueError('percentage calculations must keep full precision; use the unrounded expression and result_2dp for display')
    res = ev(tree)
    cid = f"calc{len(CALCS) + 1}"
    CALCS[cid] = {"calc_id": cid, "source_checked": True, "unit": output_unit, "expression": expression, "inputs": used, "result": str(res), "result_2dp": two_decimal_places(res), "rounding_mode": "ROUND_HALF_UP" if calls else None,
                  "display_decimal_places": 2 if output_unit == 'percent' else None, "display_rounding_mode": "ROUND_HALF_UP"}
    return CALCS[cid]

