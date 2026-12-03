if (ip := get_ipython()): ip.ast_node_interactivity = 'all'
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
except ModuleNotFoundError as e: print(f'Incomplete kernel env ({e.name} missing); install fastcore, pyskills, aidialog, exhash, rgapi for full tools.')
