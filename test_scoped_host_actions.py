import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from scoped_host_actions import validate, load_parameters

CATALOG={"notice_sweep":{"max_dialogs":{"kind":"int","min":1,"max":20},
                         "strategy":{"kind":"enum","values":["close","notice_ack","back"]},
                         "allow_back":{"kind":"bool"}}}
GRANT={"version":1,"project":"planeat-choice","actions":{"notice_sweep":{
    "max_dialogs":{"min":1,"max":12},"strategy":["close","notice_ack"],"allow_back":[False]}}}
REQUEST={"version":1,"project":"planeat-choice","action":"notice_sweep","parameters":{
    "max_dialogs":8,"strategy":"notice_ack","allow_back":False}}

class ScopeTest(unittest.TestCase):
    def test_valid_changes_do_not_require_new_grant(self):
        self.assertEqual(validate(GRANT,REQUEST,CATALOG),("notice_sweep",REQUEST["parameters"]))
        r=copy.deepcopy(REQUEST);r["parameters"]["max_dialogs"]=12
        self.assertEqual(validate(GRANT,r,CATALOG)[1]["max_dialogs"],12)

    def test_reject_unauthorized_actions_and_fields(self):
        for key,value in (("action","shell"),("project","BudgeBook"),("version",True)):
            r=copy.deepcopy(REQUEST);r[key]=value
            with self.assertRaises(ValueError):validate(GRANT,r,CATALOG)
        for key,value in (("max_dialogs",13),("max_dialogs",True),("max_dialogs","8"),
                          ("strategy","back"),("strategy","sh -c anything"),("allow_back",True),
                          ("command","echo test"),("path","/tmp/test")):
            r=copy.deepcopy(REQUEST);r["parameters"][key]=value
            with self.assertRaises(ValueError):validate(GRANT,r,CATALOG)

    def test_grant_cannot_expand_trusted_schema(self):
        g=copy.deepcopy(GRANT);g["actions"]["notice_sweep"]["max_dialogs"]["max"]=999
        with self.assertRaises(ValueError):validate(g,REQUEST,CATALOG)

    def test_local_grant_and_request_are_separate(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            trust=root/"trust";trust.mkdir()
            project=root/"planeat-choice";project.mkdir()
            grant=trust/"grant.json";grant.write_text(json.dumps(GRANT));grant.chmod(0o600)
            request=project/"action.json";request.write_text(json.dumps(REQUEST))
            self.assertEqual(load_parameters(trust,"grant.json",project,"action.json",CATALOG)[0],"notice_sweep")
            grant.chmod(0o644)
            with self.assertRaises(ValueError):load_parameters(trust,"grant.json",project,"action.json",CATALOG)
            grant.chmod(0o600)
            request.unlink();request.symlink_to(grant)
            with self.assertRaises(OSError):load_parameters(trust,"grant.json",project,"action.json",CATALOG)
            request.unlink()
            request.write_text('{"version":1,"version":1}')
            with self.assertRaises(ValueError):load_parameters(trust,"grant.json",project,"action.json",CATALOG)
            with self.assertRaises(ValueError):load_parameters(trust,"grant.json",project,"../trust/grant.json",CATALOG)

    def test_reject_hardlink_and_oversize(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);trust=root/"trust";trust.mkdir();project=root/"planeat-choice";project.mkdir()
            g=trust/"grant.json";g.write_text(json.dumps(GRANT));g.chmod(0o600)
            r=project/"action.json";r.write_text(" "*17000)
            with self.assertRaises(ValueError):load_parameters(trust,"grant.json",project,"action.json",CATALOG)
            r.unlink();os.link(g,r)
            with self.assertRaises(ValueError):load_parameters(trust,"grant.json",project,"action.json",CATALOG)
