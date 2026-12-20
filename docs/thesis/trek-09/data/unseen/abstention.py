"""Post-hoc abstention audit. The selection function receives no reference or query ID."""
from collections import Counter,defaultdict
from argparse import ArgumentParser
import gzip
import json
import random

from engine import BM25,bfs,graph,words
from experiment import ROOT,LOCK,digest,inputs,encode,fold,audit,identity,require

LOCK2=ROOT/'abstention-lock.json'
OUT=ROOT/'abstention01'
ARCHIVE=ROOT/'study01/episodes.json.gz'
RULES=('always','gap20','gap50','local_end','pair_end','pair_route','three_end','three_route','main')


def stamp():
    return dict(base=identity(),archive=digest(ARCHIVE.read_bytes()),
                source={p:digest((ROOT/p).read_bytes().replace(b'\r\n',b'\n')) for p in
                        ('abstention-protocol.md','abstention.py')})


class Retriever:
    """Reconstruct only the original retrieval scores. Deduplicate terminals before assessing margin."""
    def __init__(self,demos):
        train=sorted(demos,key=lambda p:p[0])
        docs=[words(t) for _,t in train]
        self.ends=[p[-1] for p,_ in train]
        self.adj=graph(p for p,_ in train)
        self.whole=BM25(docs)
        self.last=BM25([t[2*len(t)//3:] for t in docs])

    def rank(self,position,text):
        routes=bfs(self.adj,position)
        allowed=[i for i,v in enumerate(self.ends) if v in routes]
        tokens=words(text)
        left=self.whole.scores(tokens,allowed)
        right=self.last.scores(tokens[2*len(tokens)//3:],allowed)
        grouped={}
        best_route=()
        maximum=-1.
        for i in allowed:
            k=self.ends[i]
            score=(left[i]+right[i])/2
            grouped[k]=max(grouped.get(k,-1),score)
            if score>maximum:
                best_route=routes[k]
                maximum=score
        scores=sorted(grouped.values(),reverse=True)
        return list(best_route),len(scores),scores[:2]


def select(terminal_count,scores,route,local,compose):
    require(len(scores)==min(terminal_count,2),'candidate count')
    require((terminal_count>0)==bool(route),'candidate availability')
    gap=(scores[0]-scores[1])/scores[0] if terminal_count>1 and scores[0]>0 else None
    end=bool(route) and route[-1:]==compose[-1:]
    complete=bool(route) and route==compose
    local_end=bool(route) and route[-1:]==local[-1:]
    wide=gap is not None and gap>=.20
    votes=(bool(route),wide,gap is not None and gap>=.50,local_end,end,complete,
           local_end and end,complete and route==local,wide and complete)
    return dict(candidates=terminal_count,top_two=scores,gap=gap,
                selected=[key for key,v in zip(RULES,votes) if v])


def predict(rows):
    corpus=inputs()
    decisions=[]
    for k in range(5):
        train=[(p,t) for s,p,t,_ in corpus if fold(s,p)!=k]
        queries=[(p[0],text) for s,p,_,tests in corpus if fold(s,p)==k for text in tests]
        model=Retriever(train)
        for start,text in queries:
            trip,count,scores=model.rank(start,text)
            saved=rows[len(decisions)]['actions']
            require(trip==saved['bm25'],'BM25 winner differs')
            flags=select(count,scores,trip,saved['local'],saved['compose'])
            decisions.append(dict(index=len(decisions)+1,**flags))
    require(len(decisions)==3034,'coverage')
    return decisions


def totals(group,key):
    # Only the archived primary BM25 proposal can be retained as a suggestion.
    accepted=[r for r,d in group if key in d['selected']]
    n=len(accepted)
    correct=sum(r['scores']['bm25']['exact'] for r in accepted)
    terminal=sum(r['scores']['bm25']['endpoint'] for r in accepted)
    overall=sum(r['scores']['bm25']['exact'] for r,d in group)
    return dict(n=len(group),accepted=n,abstained=len(group)-n,coverage=n/len(group),
                scenes=len(set(r['scene'] for r in accepted)),exact=correct,endpoint=terminal,
                discarded_correct=overall-correct,wrong_route=n-correct,wrong_endpoint=n-terminal,
                route_risk=(n-correct)/n if n else None,endpoint_risk=(n-terminal)/n if n else None)


def intervals(group,key):
    scene=defaultdict(list)
    for pair in group:scene[pair[0]['scene']].append(pair)
    labels=['n','accepted','wrong_route','wrong_endpoint']
    rows=[tuple(stats[k] for k in labels) for stats in [totals(g,key) for g in scene.values()]]
    rng=random.Random(1779)
    cover,risk,goal=[],[],[]
    for _ in range(10000):
        draw=[rng.choice(rows) for _ in rows]
        n,accepted,wrong_route,wrong_endpoint=map(sum,zip(*draw))
        cover.append(accepted/n)
        if accepted:
            risk.append(wrong_route/accepted)
            goal.append(wrong_endpoint/accepted)

    def quantiles(values):
        if not values:return None
        values.sort()
        return [values[max(0,(len(values)*i+999)//1000-1)] for i in (25,975)]

    return dict(coverage=quantiles(cover),route_risk=quantiles(risk),
                endpoint_risk=quantiles(goal),empty_draws=10000-len(goal))


def calculate(doc,decisions):
    require(len(decisions)==len(doc['rows'])==3034,'cohort')
    for saved,d in zip(doc['rows'],decisions):
        a=saved['actions']
        recalculated=select(d['candidates'],d['top_two'],a['bm25'],a['local'],a['compose'])
        require(d==dict(index=saved['index'],**recalculated),'selection mismatch')
    # Only after every decision is fixed, reconstruct the reference-based scores.
    checked=audit(doc)
    pairs=list(zip(checked,decisions))
    main=[x for x in pairs if x[0]['primary']]
    require(len(main)==2234,'denominator')
    return dict(primary={k:totals(main,k) for k in RULES},all={k:totals(pairs,k) for k in RULES},
                primary_intervals={k:intervals(main,k) for k in RULES},
                primary_candidate_histogram={str(k):v for k,v in Counter(x['candidates'] for _,x in main).items()})


def main():
    cmd=ArgumentParser(description=__doc__)
    cmd.add_argument('mode',choices=['run','review','verify'])
    opt=cmd.parse_args()
    require(stamp()==json.loads(LOCK2.read_bytes()) and identity()==json.loads(LOCK.read_bytes()),'source')
    doc=json.loads(gzip.decompress(ARCHIVE.read_bytes()))
    path=OUT/'selection.json.gz'
    summary=OUT/'summary.json'
    if opt.mode=='run':
        OUT.mkdir(exist_ok=False)
        flags=predict(doc['rows'])
        path.write_bytes(gzip.compress(encode(flags),mtime=0))
        counts=calculate(doc,flags)
        summary.write_text(json.dumps(dict(archive_sha256=digest(path.read_bytes()),results=counts),
                                      sort_keys=True,indent=2)+'\n',encoding='utf8')
    else:
        posted=json.loads(summary.read_bytes())
        require(digest(path.read_bytes())==posted['archive_sha256'],'archive')
        flags=json.loads(gzip.decompress(path.read_bytes()))
        if opt.mode=='verify':
            require(predict(doc['rows'])==flags,'rerun')
        counts=calculate(doc,flags)
        require(counts==posted['results'],'summary')
    for k,v in counts['primary'].items():
        print(k,'accepted',v['accepted'],'wrong_route',v['wrong_route'],'wrong_endpoint',v['wrong_endpoint'],
              'retained',v['exact'],'discarded',v['discarded_correct'])


if __name__=='__main__':main()
