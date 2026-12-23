def _df_csv(d, p, cycle):
    "`d` as CSV, shortened by pandas' `max_rows`, `max_columns`, `max_colwidth` and `precision` display options"
    from pandas import RangeIndex, options
    o,idx,(rows,cols) = options.display,d.index,d.shape
    show_index = not isinstance(idx, RangeIndex) or idx.name is not None or idx.start != 0 or idx.step != 1
    def csv(d, header=True):
        if w := o.max_colwidth: d = d.map(lambda s: s[:w]+'…' if isinstance(s, str) and len(s) > w else s)
        return d.to_csv(index=show_index, header=header, na_rep='NaN', float_format=f'%.{o.precision+2}g')
    def ends(limit):
        last = limit//2
        return last or 1, last
    if o.max_columns and cols > o.max_columns:
        first,last = ends(o.max_columns)
        p.text(f'…{cols-first-last} columns elided after the first {first}…\n')
        d = d.iloc[:, [*range(first), *range(cols-last, cols)]]
    if o.max_rows and rows > o.max_rows:
        first,last = ends(min(o.min_rows or o.max_rows, o.max_rows))
        out = f'{csv(d.head(first))}…{rows-first-last} rows elided…\n'
        if last: out += csv(d.tail(last), False)
    else: out = csv(d)
    p.text(out.rstrip('\n'))
if (ip := get_ipython()):
    ip.ast_node_interactivity = 'all'
    ip.display_formatter.formatters['text/html'].for_type_by_name('pandas', 'DataFrame', lambda d: None)
    ip.display_formatter.formatters['text/plain'].for_type_by_name('pandas', 'DataFrame', _df_csv)
try:
    from fastcore.utils import *
    from fastcore.tools import init_journal
    init_journal()
    # chkstyle: off
    from pyskills import list_pyskills, doc, xdir, info_md
    from fastcore.editskill import *
    from aidialog.dlgskill import *
    from exhash.skill import *
    from rgapi.skill import *
    import pyskills.skill as pysk, fastcore.editskill as edsk, aidialog.dlgskill as dsk, exhash.skill as exh, rgapi.skill as rgsk
    # chkstyle: on
    print('Kernel imports are loaded, including rg/fd/ls from rgapi. Run any of these not in full in context (parallel separate calls):\ndoc(pysk)\ndoc(edsk)\ndoc(dsk)\ndoc(exh)\ndoc(rgsk)\nlist_pyskills()')
except ImportError as e: print(f'Incomplete kernel env ({e}); install fastcore, pyskills, aidialog, exhash, rgapi for full tools.')
