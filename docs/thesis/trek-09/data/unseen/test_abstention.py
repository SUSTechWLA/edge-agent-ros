"""Boundary tests, then a second reconstruction from the archived raw selections and routes."""
from collections import Counter
import gzip
import json
import math
from pathlib import Path
import unittest

from abstention import Retriever, select


class Guard(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(select(0,[],[],[],[])['selected'],[])
        with self.assertRaises(ValueError):
            select(1,[],[1,2],[],[])

    def test_deduplicated_terminals(self):
        engine=Retriever([((1,3),'red'),((1,2,3),'blue')])
        winner,count,scores=engine.rank(1,'red blue')
        self.assertEqual((winner,count,len(scores)),([1,3],1,1))
        result=select(count,scores,winner,winner,winner)
        self.assertIsNone(result['gap'])
        self.assertIn('three_route',result['selected'])
        self.assertNotIn('main',result['selected'])

    def test_zero_score(self):
        r=select(3,[0.,0.],[1,2],[1,2],[1,2])
        self.assertIsNone(r['gap'])
        self.assertNotIn('main',r['selected'])

    def test_cutoffs_and_distinct_endpoints(self):
        r=select(3,[10.,8.],[1,2],[1,3],[1,2])
        self.assertEqual(r['selected'],['always','gap20','pair_end','pair_route','main'])
        r=select(2,[10.,5.],[1,2],[1,2],[1,4,2])
        self.assertEqual(r['selected'],['always','gap20','gap50','local_end','pair_end','three_end'])

    def test_reconstruct_archive(self):
        root=Path(__file__).resolve().parent
        folder=root/'abstention01'
        rows=json.loads(gzip.decompress((root/'study01/episodes.json.gz').read_bytes()))['rows']
        decisions=json.loads(gzip.decompress((folder/'selection.json.gz').read_bytes()))
        published=json.loads((folder/'summary.json').read_bytes())['results']
        self.assertEqual((len(rows),len(decisions)),(3034,3034))
        # Define containment through direct string search with explicit node separators.
        def sequence(nodes):
            return '|'+ '|'.join(map(str,nodes))+'|'
        nets={k:'\n'.join(set(sequence(r['expected']) for r in rows if r['fold']!=k))
              for k in range(5)}
        primary=[]
        full=[]
        for r,d in zip(rows,decisions,strict=True):
            self.assertEqual(r['index'],d['index'])
            scored=d['top_two']
            self.assertTrue(all(x>=0 and math.isfinite(x) for x in scored))
            self.assertEqual(scored,sorted(scored,reverse=True))
            self.assertEqual(len(scored),min(2,d['candidates']))
            a=r['actions']
            b,c,l=a['bm25'],a['compose'],a['local']
            flags=set()
            if b:
                flags.add('always')
                if len(scored)==2 and scored[0]>0:
                    ratio=scored[1]/scored[0]
                    if ratio<=.8:flags.add('gap20')
                    if ratio<=.5:flags.add('gap50')
                if c and b[-1]==c[-1]:
                    flags.add('pair_end')
                    if b==c:
                        flags.add('pair_route')
                        if 'gap20' in flags:flags.add('main')
                if l and b[-1]==l[-1]:
                    flags.add('local_end')
                    if 'pair_end' in flags:flags.add('three_end')
                    if b==c==l:flags.add('three_route')
            self.assertEqual(sorted(flags),sorted(d['selected']))
            p=r['expected']
            truth=(flags,r['scene'],p==b,bool(b) and p[-1]==b[-1])
            full.append(truth)
            net=nets[r['fold']]
            if len(p)>2 and sequence(p) not in net and sequence(p[::-1]) not in net:
                primary.append(truth)
        self.assertEqual(len(primary),2234)
        for key,group in [('primary',primary),('all',full)]:
            for rule,stats in published[key].items():
                retained=[x for x in group if rule in x[0]]
                n=len(retained)
                failures=Counter((not x[2],not x[3]) for x in retained)
                wrong_goal=failures[True,True]
                wrong_route=wrong_goal+failures[True,False]
                self.assertEqual(failures[False,True],0)
                self.assertEqual(stats,dict(n=len(group),scenes=len(set(x[1] for x in retained)),
                        accepted=n,abstained=len(group)-n,coverage=n/len(group),
                        exact=n-wrong_route,endpoint=n-wrong_goal,
                        discarded_correct=sum(x[2] for x in group if rule not in x[0]),
                        wrong_route=wrong_route,wrong_endpoint=wrong_goal,
                        route_risk=wrong_route/n if n else None,endpoint_risk=wrong_goal/n if n else None))


if __name__=='__main__':unittest.main()
