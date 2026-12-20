"""Only synthetic program checks; these toy values never contribute to the human cohorts."""
import unittest
from itertools import product
from engine import Navigator,bfs,graph
from experiment import fold,possible,substrings,score
from audit import lcs,parts


class Routes(unittest.TestCase):
    def test_endpoint_folds_are_reversal_invariant(self):
        self.assertEqual(fold('s',(3,4,5)),fold('s',(5,4,3)))
        self.assertEqual(fold('s',(3,4,5)),fold('s',(3,7,6,5)))

    def test_direction_and_abstention(self):
        g=graph([(0,1,2),(3,1,4)])
        self.assertNotIn(3,bfs(g,0))
        self.assertEqual(bfs(g,4),{})
        m=Navigator([((0,1,2),'a b c d'),((3,1,4),'e f g h')])
        self.assertTrue(all(not q for q in m.predict(4,'f g').values()))

    def test_held_out_route_splice_and_known_only_shortcut(self):
        m=Navigator([((0,1,2),'follow the red curtain then turn left'),
                     ((3,1,4),'take the right turn past the blue door')])
        result=m.predict(0,'follow the red curtain past the blue door')
        self.assertEqual(result['compose'],(0,1,4))
        self.assertEqual(result['original'],(0,1,2))
        self.assertEqual(result['compose'][-1],result['goal'][-1])

    def test_minimum_fragments_crosscheck(self):
        pieces=substrings([(0,1,2),(3,1,4),(5,4,6)])
        for path,expected in [((0,1,2),1),((0,1,4),2),((0,1,4,6),3),((0,1,5),999)]:
            self.assertEqual(parts(path,pieces),expected)
            self.assertEqual(possible(path,pieces),expected<=2)

    def test_prefix_and_lcs_differ_after_rejoining(self):
        ref=(0,1,2,3)
        options=[(0,1,4,5,2,3),ref,(0,3),(0,2,3),()]
        for a,b in product(options[:-1],options):
            self.assertEqual(score(a,b)['lcs'],lcs(list(zip(a,a[1:])),list(zip(b,b[1:]))))
        self.assertEqual(score(ref,options[0])['prefix'],1)
        self.assertEqual(score(ref,options[0])['lcs'],2)
        self.assertEqual(score(ref,options[0])['exact'],0)
        self.assertEqual(score(ref,options[0])['endpoint'],1)


if __name__=='__main__':unittest.main()
