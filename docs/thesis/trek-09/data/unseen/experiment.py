"""Offline five-fold routing experiment. Invoke with the signed project Python launcher."""
import argparse
from collections import Counter,defaultdict
from hashlib import sha256
import gzip
import json
from pathlib import Path
import random

from engine import METHODS,Navigator

ROOT=Path(__file__).resolve().parent
INPUT='6019223c1192a837fe8192eeab48c69249fe8bb0d2649db783a084c9448dca00'
LOCK=ROOT/'lock.json'
DATA=ROOT/'rxr.jsonl.gz'


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def digest(data):
    return sha256(data).hexdigest()


def identity():
    names=['protocol.md','route_index.py','experiment.py','engine.py']
    return dict(input=INPUT,base="2d6646a",source={
        f:digest((ROOT/f).read_bytes().replace(b'\r\n',b'\n')) for f in names})


def fold(scene,path):
    return int(digest(encode([scene,*sorted([path[0],path[-1]])])),16)%5


def inputs():
    require(digest(DATA.read_bytes())==INPUT,"source changed")
    groups=defaultdict(list)
    with gzip.open(DATA,'rt',encoding='utf8') as stream:
        for line in stream:
            record=json.loads(line)
            if record["language"].startswith("en-"):
                require(record['split']=='val_unseen','wrong split')
                groups[record['path_id']].append(record)
    instructors,participants,paths=set(),set(),set()
    seen,queries=set(),set()
    points,scenes={},{}
    episodes=[]
    for group in groups.values():
        us,=[x for x in group if x['language']=='en-US']
        ind=[x for x in group if x['language']=='en-IN']
        require(len(ind)==2 and len(group)==3,"unpaired")
        require(all(x['scan']==us['scan'] and x['path']==us['path'] for x in ind),"reference")
        instructors.add(us['annotator_id'])
        participants.update(x['annotator_id'] for x in ind)
        seen.add(" ".join(us["instruction"].lower().split()))
        queries.update(" ".join(x['instruction'].lower().split()) for x in ind)
        scene=digest(us['scan'].encode())[:12]
        scenes[scene]=us['scan']
        path=[]
        for point in us['path']:
            node=int(digest(encode([scene,point]))[:12],16)
            require(points.setdefault(node,(scene,point))==(scene,point),"alias collision")
            path.append(node)
        path=tuple(path)
        require(path not in paths and len(path)>=2 and len(path)==len(set(path)),"duplicate or loop")
        paths.add(path)
        episodes.append((scene,path,us['instruction'],[x['instruction'] for x in ind]))
    require(not instructors & participants and not seen & queries,"cross-source overlap")
    require((len(instructors),len(participants),len(paths),len(scenes))==(40,90,1517,11),"cohorts")
    return sorted(episodes)


def run():
    source=inputs()
    rows=[]
    for k in range(5):
        training=[(p,txt) for scene,p,txt,_ in source if fold(scene,p)!=k]
        held=[(s,p,t) for s,p,_,tests in source if fold(s,p)==k for t in tests]
        model=Navigator(training)
        for scene,ref,query in held:
            proposed=model.predict(ref[0],query)
            rows.append(dict(index=len(rows)+1,scene=scene,fold=k,expected=list(ref),
                             actions={key:list(value) for key,value in proposed.items()}))
        print('fold',k,'available',len(training),'queries',len(held),flush=True)
        del model
    return dict(protocol=identity(),rows=rows)


def substrings(paths):
    return {p[i:j] for p in paths for i in range(len(p)-1) for j in range(i+2,len(p)+1)}


def shortest(start,network):
    # Audit uses a separate layer-by-layer BFS, with deterministic lexical tie breaking.
    done={start:(start,)}
    layer=[start]
    while layer:
        new=[]
        for here in layer:
            for dest in sorted(network.get(here,())):
                if dest not in done:
                    done[dest]=done[here]+(dest,)
                    new.append(dest)
        layer=new
    return done


def possible(p,pieces):
    return p in pieces or any(p[:i+1] in pieces and p[i:] in pieces for i in range(1,len(p)-1))


def score(ref,path):
    m=len(ref)-1
    prefix=0
    for a,b in zip(ref[1:],path[1:]):
        if a!=b: break
        prefix+=1
    # Since routes are simple, edge LCS equals LIS of common reference-edge indices.
    from bisect import bisect_left
    indexes={edge:i for i,edge in enumerate(zip(ref,ref[1:]))}
    tails=[]
    for edge in zip(path,path[1:]):
        if edge not in indexes:
            continue
        pos=indexes[edge]
        i=bisect_left(tails,pos)
        if i<len(tails):tails[i]=pos
        else:tails.append(pos)
    return dict(empty=int(not path),endpoint=int(bool(path) and ref[-1]==path[-1]),exact=int(path==ref),
                first=int(prefix>0),prefix=prefix,lcs=len(tails),steps=max(0,len(path)-1),
                normalized_lcs=len(tails)/max(m,len(path)-1))


def audit(doc):
    require(doc['protocol']==identity()==json.loads(LOCK.read_bytes()),'frozen input')
    rows=doc['rows']
    require(len(rows)==3034 and all(r["index"]==i for i,r in enumerate(rows,1)),'cohort')
    require(len(set(r["scene"] for r in rows))==11,'scene count')
    counts=Counter((r["fold"],r["scene"],tuple(r["expected"])) for r in rows)
    require(len(counts)==1517 and set(counts.values())=={2},'paired routes')
    require(all(k==fold(s,path) for k,s,path in counts),'fold leak')
    node_scenes={}
    for k,s,path in counts:
        require(len(set(path))==len(path)>=2 and all(node_scenes.setdefault(v,s)==s for v in path),'path IDs')
    scored=[]
    for k in range(5):
        train={p for n,_,p in counts if n!=k}
        pieces=substrings(train)
        ends={p[-1] for p in train}
        pairs={tuple(sorted((p[0],p[-1]))) for p in train}
        starts={p[0] for p in train}
        edges=defaultdict(set)
        for route in train:
            for u,v in zip(route,route[1:]):
                edges[u].add(v)
        cache={}
        for row in rows:
            if row['fold']!=k:continue
            p=tuple(row['expected'])
            start,target=p[0],p[-1]
            require(tuple(sorted((start,target))) not in pairs,'seen start/end')
            if start not in cache:cache[start]=shortest(start,edges)
            bfs=cache[start]
            exact_edges=all(v in edges[u] for u,v in zip(p,p[1:]))
            flags=dict(reachable=target in bfs,demo_end=target in ends and target in bfs,
                       all_edges=exact_edges,shortest_exact=bfs.get(target)==p,
                       one_piece=p in pieces,two_pieces=possible(p,pieces),same_start=start in starts)
            require(not flags['two_pieces'] or exact_edges,'coverage')
            methods=row['actions']
            require(set(methods)==set(METHODS),'arms')
            scores={}
            for name,path in methods.items():
                q=tuple(path)
                if q:
                    require(len(q)==len(set(q))>=2 and q[0]==start and
                            all(v in edges[u] for u,v in zip(q,q[1:])),'illegal edge')
                    if name=='original':require(q in train,'original unobserved')
                    elif name in ('compose','reversed'):require(possible(q,pieces),'unobserved segment')
                    else: require(q==bfs.get(q[-1]),'not shortest')
                    if name in ('bm25','popular','original_goal'):
                        require(q[-1] in ends,'not donor goal')
                scores[name]=score(p,q)
            for a,b in [('original','original_goal'),('compose','goal')]:
                require(methods[a][-1:]==methods[b][-1:],'endpoint mismatch')
            require(not scores['original']['endpoint'],'donor endpoint leak')
            primary=len(p)>2 and p not in pieces and p[::-1] not in pieces
            scored.append(dict(index=row['index'],scene=row['scene'],fold=k,steps=len(p)-1,flags=flags,
                               scores=scores,primary=primary))
    return scored


def tally(group):
    if not group:return dict(n=0)
    rows=dict(n=len(group),scenes=len(set(t['scene'] for t in group)),reference_edges=sum(t['steps'] for t in group))
    rows['bounds']={k:sum(int(r['flags'][k]) for r in group) for k in group[0]['flags']}
    rows['methods']={}
    for name in METHODS:
        rows['methods'][name]={key:sum(r['scores'][name][key] for r in group)
                              for key in group[0]['scores'][name]}
        rows['methods'][name]['normalized_lcs']/=len(group)
    return rows


def difference(group,a,b,key):
    scores=Counter()
    units=defaultdict(list)
    for row in group:
        x,y=row['scores'][a][key],row['scores'][b][key]
        scores[str(x)+str(y)]+=1
        units[row['scene']].append(x-y)
    totals=[(len(x),sum(x)) for x in units.values()]
    rng=random.Random(1779)
    sample=[]
    for _ in range(10000):
        batch=[rng.choice(totals) for _ in totals]
        sample.append(sum(x[1] for x in batch)/sum(x[0] for x in batch))
    sample.sort()
    return dict(counts={i:scores[i] for i in ('10','01','11','00')},
                delta=(scores['10']-scores['01'])/len(group),interval=[sample[249],sample[9749]])


def summarize(doc):
    scored=audit(doc)
    main=[r for r in scored if r['primary']]
    groups=dict(all=scored,primary=main,excluded=[r for r in scored if not r['primary']],
                single=[r for r in scored if r['steps']==1],
                long=[r for r in main if r['steps']>=10])
    for flag in ('reachable','demo_end','all_edges','two_pieces'):
        groups[flag]=[r for r in main if r['flags'][flag]]
    contrast={}
    for alternative in ('goal','bm25','local','reversed','popular'):
        for key in ('exact','endpoint'):
            contrast[alternative+'_'+key]=difference(main,'compose',alternative,key)
    return dict(doc_sha256=digest(encode(doc)),strata={k:tally(v) for k,v in groups.items()},
                primary_contrasts=contrast,
                primary_scenes={s:tally([r for r in main if r['scene']==s]) for s in sorted(set(r['scene'] for r in scored))},
                folds={str(i):tally([r for r in scored if r['fold']==i]) for i in range(5)})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['run','review','verify'])
    parser.add_argument('--out',type=Path,default=ROOT/'study01')
    args=parser.parse_args()
    require(identity()==json.loads(LOCK.read_bytes()),'source mismatch')
    folder=args.out
    if args.mode=='run':
        folder.mkdir(exist_ok=False)
        doc=run()
        raw=gzip.compress(encode(doc),mtime=0)
        (folder/'episodes.json.gz').write_bytes(raw)
        results=summarize(doc)
        (folder/'summary.json').write_text(json.dumps(dict(archive_sha256=digest(raw),results=results),
                        sort_keys=True,indent=2)+'\n',encoding='utf8')
    else:
        report=json.loads((folder/'summary.json').read_bytes())
        raw=(folder/'episodes.json.gz').read_bytes()
        require(digest(raw)==report['archive_sha256'],'archive checksum')
        doc=json.loads(gzip.decompress(raw))
        results=summarize(doc)
        require(results==report['results'],'changed summary')
        if args.mode=='verify':
            require(run()==doc,'rerun differs')
    print('primary',results['strata']['primary'])
    print('OK',results['doc_sha256'])


if __name__=='__main__':
    main()
