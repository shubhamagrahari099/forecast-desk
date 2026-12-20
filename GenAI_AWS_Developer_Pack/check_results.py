"""Offline acceptance check. Run python check_results.py A1 output.csv"""
import csv, sys
from pathlib import Path
from collections import defaultdict
from decimal import Decimal

def main():
    if len(sys.argv)!=3 or sys.argv[1] not in ('A1','A2'):
        raise SystemExit('Usage: python check_results.py A1|A2 output.csv')
    src=defaultdict(list)
    with (Path(__file__).parent/'data'/'demand.csv').open() as f:
        for r in csv.DictReader(f):
            src[r['series_id']].append((r['date'],int(r['units'])))
    seen=set()
    with open(sys.argv[2],encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            k=r['series_id']
            if k in seen or k not in src: raise SystemExit('Duplicate or unknown series: '+k)
            seen.add(k)
            fail=sys.argv[1]=='A2' and k=='S0005'
            if r['status']!=('failed' if fail else 'success'): raise SystemExit('Wrong status: '+k)
            if fail:
                if r['forecast'].strip(): raise SystemExit('Failed series must have blank forecast')
            else:
                expected=sum(n for _,n in sorted(src[k])[-7:])/Decimal(7)
                val=Decimal(r['forecast'])
                if not val.is_finite() or abs(val-expected)>Decimal('0.005'): raise SystemExit('Wrong forecast: '+k)
    if seen!=set(src): raise SystemExit('Missing series: '+str(len(set(src)-seen)))
    print('PASS:',sys.argv[1],len(seen),'unique terminal rows. Check retry and concurrency evidence separately.')
if __name__=='__main__': main()
