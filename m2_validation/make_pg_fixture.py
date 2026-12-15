"""Build a synthetic-only SQLite database using the actual application adapters."""
import sys
from pathlib import Path
from engine import connect,init,ingest,evaluate
from demo import make_fixture
from sec_adapter import init_sec,collect as collect_sec
from price_adapter import init_prices,collect as collect_price
from macro_adapter import init_macro,collect as collect_macro
from gmail_adapter import init_gmail,import_batch
sys.path.insert(0,str(Path(__file__).parent/'tests'))
from test_sec_adapter import Fake,U,TestSEC
from test_price_adapter import Feed,A,B,START,END,STAMP as PSTAMP
from test_macro_adapter import loaders,CLOCK
from test_gmail_adapter import bundle,STAMP as GSTAMP

def make(path):
    if Path(path).exists():raise ValueError('Use a new fixture database path')
    db=connect(path)
    try:
        for f in (init,init_sec,init_prices,init_macro,init_gmail):f(db)
        records,cfg=make_fixture();assert ingest(db,records,'FIXTURE',expected=len(records))['status']=='COMPLETE';evaluate(db,cfg)
        t=TestSEC();t.i=0
        assert collect_sec(db,U,'2026-10-01',Fake(),mode='FIXTURE',clock=t.clock)['status']=='COMPLETE'
        assert collect_price(db,[A,B],START,END,mode='FIXTURE',client=Feed(),clock=lambda:PSTAMP)['status']=='COMPLETE'
        assert collect_macro(db,loaders(),clock=CLOCK)['status']=='COMPLETE'
        assert import_batch(db,bundle(),'FIXTURE',clock=lambda:GSTAMP)['status']=='COMPLETE'
        assert db.execute('pragma foreign_key_check').fetchall()==[]
    finally:db.close()
if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',required=True);a=p.parse_args();make(a.db)
