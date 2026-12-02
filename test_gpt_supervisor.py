import unittest
import gpt_supervisor as g

class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.order=g.work_order(goal="Fix exact bug",revision="a"*40,source_sha256="b"*64,write_paths={"src.py":"c"*64},steps=["Change only function f"],interfaces=["Keep signature"],prohibited=["Do not edit tests"],edge_cases=["Empty input"],acceptance=[{"argv":["python3","-m","unittest"],"expected":"All tests pass"}],required_outputs=["src.py"],escalation=["Stop on unexpected dependencies"],evidence=["Observed failure"])
        self.kw=dict(candidate_sha256="d"*64,current_sha256="d"*64,reviewed_sha256="d"*64,changes={"src.py":{"before":"c"*64,"after":"e"*64}},test_evidence=[{"argv":["python3","-m","unittest"],"candidate_sha256":"d"*64,"status":"succeeded","exit_code":0,"job_id":"f"*32}],decision="approve",review_notes="Reviewed exact diff and edge cases")
    def test_valid(self):
        self.assertEqual(g.review_candidate(self.order,**self.kw)["decision"],"approve")
    def test_stale(self):
        self.kw["current_sha256"]="1"*64
        with self.assertRaises(ValueError):g.review_candidate(self.order,**self.kw)
    def test_outside_scope(self):
        self.kw["changes"]["tests.py"]={"before":"c"*64,"after":"e"*64}
        with self.assertRaises(ValueError):g.review_candidate(self.order,**self.kw)
    def test_wrong_test(self):
        self.kw["test_evidence"][0]["argv"]=["true"]
        with self.assertRaises(ValueError):g.review_candidate(self.order,**self.kw)
    def test_missing_output(self):
        self.kw["changes"]={}
        with self.assertRaises(ValueError):g.review_candidate(self.order,**self.kw)
    def test_failed_test(self):
        self.kw["test_evidence"][0]["exit_code"]=1
        with self.assertRaises(ValueError):g.review_candidate(self.order,**self.kw)
    def test_order_mutation(self):
        self.order["spec"]["steps"]=["Different"]
        with self.assertRaises(ValueError):g.render(self.order)
    def test_instruction(self):
        self.assertIn("Do not reinterpret",g.render(self.order))
    def test_paths(self):
        for p in ("../outside","/absolute","a/../b",".git/config","a//b"):
            with self.assertRaises(ValueError):g.path(p)
if __name__=="__main__":unittest.main()
