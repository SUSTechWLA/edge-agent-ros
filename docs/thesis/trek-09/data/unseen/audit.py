"""Independent graph and action audit. This file never imports a retriever or the trial driver."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import gzip
from pathlib import Path


def check(ok,why):
    if not ok:
        raise ValueError(why)


def lcs(a,b):
    # Dynamic programming over edge sequences rather than the primary scorer's LIS reduction.
    previous=[0]*(len(b)+1)
    for x in a:
        row=[0]
        for j,y in enumerate(b):
            row.append(max(previous[j+1],row[-1],previous[j]+int(x==y)))
        previous=row
    return previous[-1]


def parts(route,frags):
    best=[0]+[999]*len(route[1:])
    for j in range(1,len(route)):
        best[j]=min([best[i]+1 for i in range(j) if route[i:j+1] in frags]+[999])
    return best[-1]


def allpaths(train,start):
    frontier={start}
    arrived=set()
    while frontier:
        arrived.update(frontier)
        frontier={v for u in frontier for v in train.get(u,()) if v not in arrived}
    return arrived


def review(root):
    folder=root/'study01'
    archive=(folder/'episodes.json.gz').read_bytes()
    summary=json.loads((folder/'summary.json').read_bytes())
    check(sha256(archive).hexdigest()==summary['archive_sha256'],'checksum')
    records=json.loads(gzip.decompress(archive))['rows']
    main=summary['results']['strata']['primary']
    groups=Counter((q['scene'],q['fold'],tuple(q['expected'])) for q in records)
    check(len(groups)==1517 and set(groups.values())=={2},'paired samples')
    metrics=defaultdict(Counter)
    support=Counter()
    unvisited=Counter()
    lengths=Counter()
    fates=Counter()
    examples=defaultdict(list)
    for k in range(5):
        train=[p for _,f,p in groups if f!=k]
        unavailable={frozenset((p[0],p[-1])) for p in train}
        stops={p[-1] for p in train}
        existing={p[0] for p in train}
        segments=set()
        moves=defaultdict(set)
        for path in train:
            for i,a in enumerate(path[:-1]):
                moves[a].add(path[i+1])
                for j in range(i+1,len(path)):
                    segments.add(path[i:j+1])
        for obs in records:
            if obs['fold']!=k:continue
            route=tuple(obs['expected'])
            start,dest=route[0],route[-1]
            check(frozenset((start,dest)) not in unavailable,'held endpoints leaked')
            if len(route)<3 or route in segments or route[::-1] in segments:
                continue
            minimum=parts(route,segments)
            reach=allpaths(moves,start)
            support.update({'reachable':int(dest in reach),'all_edges':int(minimum<999),
                            'two_pieces':int(minimum<=2),'same_start':int(start in existing),
                            'demo_end':int(dest in stops and dest in reach)})
            if dest not in reach:
                unvisited['no_departure' if start not in moves else 'other_unreachable']+=1
            lengths[str(minimum) if minimum<999 else 'absent_edge']+=1
            expected=list(zip(route,route[1:]))
            for arm,action in obs['actions'].items():
                predicted=list(zip(action,action[1:]))
                check(not action or action[0]==start and len(set(action))==len(action)>=2,'start or loop')
                check(all(b in moves[a] for a,b in predicted),'direction')
                if arm in ('compose','reversed') and action:
                    check(parts(tuple(action),segments)<=2,'invalid splice')
                metrics[arm].update({'exact':int(action==obs['expected']),
                                     'endpoint':int(action[-1:]==[dest]),
                                     'first':int(expected[:1]==predicted[:1]),
                                     'steps':len(predicted),'empty':int(not action),
                                     'lcs':lcs(expected,predicted)})
            chosen=obs['actions']['compose']
            goal=obs['actions']['goal']
            check(chosen[-1:]==goal[-1:],'goal mismatch')
            actual=obs['expected']
            if chosen==actual and goal!=actual:
                case='retained_nonshortest' if len(chosen)>len(goal) else 'equal_hops_different_route'
            elif chosen!=actual and goal==actual:
                case='unnecessary_detour' if len(chosen)>len(goal) else 'wrong_tie'
            elif chosen==actual:
                case='both_exact'
            elif chosen[-1:]==[dest]:
                case='same_endpoint_both_diverge'
            elif not chosen:
                case='no_candidate'
            else:
                case='wrong_endpoint'
            fates[case]+=1
            if len(examples[case])<2:examples[case].append(obs['index'])
    for arm,counts in metrics.items():
        for k,value in counts.items():
            check(main['methods'][arm][k]==value,'metric: '+arm+'/'+k)
    for k,value in support.items():check(main['bounds'][k]==value,'bound '+k)
    check(sum(lengths.values())==main['n']==sum(fates.values()),'main denominator')
    return dict(archive_sha256=summary['archive_sha256'],primary=main['n'],minimum_segments=lengths,
                unreachable=unvisited,compose_vs_goal=fates,example_indices=examples,
                methods_audited=len(metrics))


if __name__=='__main__':
    root=Path(__file__).resolve().parent
    print(json.dumps(review(root),sort_keys=True,indent=2))
