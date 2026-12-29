from test_live_evaluation_findings import _api,_days
from test_live_findings import classify_bug
from test_reader_statements import answer
def test_reply(new_case):
 c,ctx=new_case()
 classify_bug(ctx)
 d,p,a=_days()
 assert 'data_coverage' in _api(ctx,date=a,portfolio="BNPL")
 text="The dashboard is wrong because it shows zero transactions for BNPL."
 assert text not in answer(c,text)
