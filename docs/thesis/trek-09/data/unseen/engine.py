"""Only demonstration tuples (route, text) enter construction. No query metadata."""
from collections import Counter, defaultdict, deque
from math import log,sqrt
import re
from route_index import RouteIndex

METHODS = ("original", "original_goal", "popular", "bm25", "local", "compose", "goal", "reversed")


def words(text):
    return re.findall("[a-z]+", text.lower())


def graph(paths):
    edges = defaultdict(set)
    for path in paths:
        for a,b in zip(path,path[1:]):
            edges[a].add(b)
    return edges


def bfs(edges, start):
    visits = {start:(start,)}
    todo = deque([start])
    while todo:
        v = todo.popleft()
        for t in sorted(edges.get(v,())):
            if t not in visits:
                visits[t] = visits[v]+(t,)
                todo.append(t)
    del visits[start]
    return visits


class BM25:
    def __init__(self, documents):
        counts = [Counter(doc) for doc in documents]
        df = Counter()
        for c in counts:
            df.update(c.keys())
        length = sum(map(len, documents))/len(documents)
        idf = {word:log(1+(len(documents)-d+.5)/(d+.5)) for word,d in df.items()}
        self.idx = defaultdict(list)
        for i,c in enumerate(counts):
            scale = 1.2*(.25+.75*len(documents[i])/length)
            for word,n in c.items():
                self.idx[word].append((i, idf[word]*n*2.2/(n+scale)))

    def scores(self, tokens, allowed):
        out = dict.fromkeys(allowed,0.)
        for word in dict.fromkeys(tokens):
            for i,value in self.idx.get(word,()):
                if i in out:
                    out[i] += value
        return out


class Fragments:
    """Posting lists are grouped by the beginning of each observed contiguous subroute."""
    def __init__(self, training):
        df = Counter()
        for _,tokens in training:
            df.update(set(tokens))
        self.idf = {w:1+log((len(training)+1)/(n+1)) for w,n in df.items()}
        self.paths = defaultdict(list)
        self.terms = defaultdict(lambda:defaultdict(list))
        for path,tokens in training:
            size = len(path)-1
            for i,start in enumerate(path[:-1]):
                for j in range(i+1,len(path)):
                    frag = path[i:j+1]
                    samples = tokens[len(tokens)*i//size:len(tokens)*j//size]
                    ident = len(self.paths[start])
                    self.paths[start].append(frag)
                    for term,x in self.vector(samples):
                        self.terms[start][term].append((ident,x))

    def vector(self,tokens):
        factors = [(w,(1+log(c))*self.idf[w]) for w,c in Counter(tokens).items() if w in self.idf]
        norm = sqrt(sum(x*x for _,x in factors))
        return [(w,x/norm) for w,x in factors]

    def ranked(self,start,query):
        routes = self.paths.get(start,())
        scores = [0.]*len(routes)
        lookup = self.terms.get(start,{})
        for word,q in query:
            for i,x in lookup.get(word,()):
                scores[i] += q*x
        return sorted(zip(scores,routes),key=lambda t:-t[0])

    def compose(self,start,tokens):
        if start not in self.paths:
            return ()
        best,chosen = self.ranked(start,self.vector(tokens))[0]
        for offset in (len(tokens)//3,len(tokens)//2,2*len(tokens)//3):
            left = self.ranked(start,self.vector(tokens[:offset]))
            right = self.vector(tokens[offset:])
            tails = {}
            for x,first in left:
                if (x+1.)/2+1e-12 < best:
                    break
                mid=first[-1]
                if mid not in tails:
                    tails[mid]=self.ranked(mid,right)
                for y,second in tails[mid]:
                    score=(x+y)/2
                    if score<=best:
                        break
                    if not any(v in first for v in second[1:]):
                        best,chosen=score,first+second[1:]
                        break
        return chosen


class Navigator:
    def __init__(self, demonstrations):
        demonstrations=sorted(demonstrations,key=lambda r:r[0])
        self.memory=RouteIndex(demonstrations)
        train=[(path,words(text)) for path,text in demonstrations]
        self.edges=graph(p for p,_ in train)
        self.begin={p[0] for p,_ in train}
        self.ends=[p[-1] for p,_ in train]
        self.pop=Counter(self.ends)
        self.book=BM25([t for _,t in train])
        self.tail=BM25([t[2*len(t)//3:] for _,t in train])
        self.spots=[]
        windows=[]
        for path,t in train:
            for i,point in enumerate(path):
                k=len(path)-1
                self.spots.append(point)
                # A point's description is approximated by the preceding and following edge windows.
                windows.append(t[len(t)*max(0,i-1)//k:len(t)*min(k,i+1)//k])
        self.local=BM25(windows)
        self.fragments=Fragments(train)

    def predict(self,start,text):
        result=dict.fromkeys(METHODS,())
        if start in self.begin:
            answers=self.memory.propose(start,text)
            result.update(original=answers["ordered"],original_goal=answers["goal"])
        reachable=bfs(self.edges,start)
        if not reachable:
            return result
        doc=[i for i,t in enumerate(self.ends) if t in reachable]
        tokens=words(text)
        tail=tokens[2*len(tokens)//3:]
        if doc:
            top=min((self.ends[i] for i in doc),key=lambda t:(-self.pop[t],len(reachable[t]),t))
            result["popular"]=reachable[top]
            score=self.book.scores(tokens,doc)
            last=self.tail.scores(tail,doc)
            hit=max(doc,key=lambda i:score[i]+last[i])
            result["bm25"]=reachable[self.ends[hit]]
        points=[i for i,t in enumerate(self.spots) if t in reachable]
        local=self.local.scores(tail,points)
        result["local"]=reachable[self.spots[max(points,key=local.get)]]
        route=self.fragments.compose(start,tokens)
        result.update(compose=route,goal=reachable[route[-1]],
                      reversed=self.fragments.compose(start,tokens[::-1]))
        return result
