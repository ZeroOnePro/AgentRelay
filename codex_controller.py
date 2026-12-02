"""MCP integration for GPT-authored work orders and native Codex CLI.

Controller owns snapshots, source hashes, independent acceptance, approval
and cleanup. Worker sees no MCP authority or original checkout.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
import uuid
import codex_runtime
import gpt_supervisor
import task_finalizer

def tree(root):
    root=Path(root)
    if root.is_symlink() or not root.is_dir():raise ValueError("Missing candidate workspace")
    out={};total=0
    for base,dirs,files in os.walk(root,followlinks=False):
        for name in sorted(dirs+files):
            p=Path(base)/name;relative=p.relative_to(root).as_posix()
            st=p.lstat();mode=stat.S_IMODE(st.st_mode)
            if stat.S_ISDIR(st.st_mode):
                out[relative]={"kind":"dir","mode":mode}
            elif stat.S_ISREG(st.st_mode) and st.st_nlink==1:
                total+=st.st_size
                if total>2_000_000_000:raise ValueError("Candidate size limit")
                with p.open("rb") as f:h=hashlib.file_digest(f,"sha256").hexdigest()
                out[relative]={"kind":"file","mode":mode,"sha256":h}
            else:raise ValueError("Unsafe candidate entry: "+relative)
            if len(out)>60000:raise ValueError("Candidate entry limit")
    return out

def tree_hash(root):
    return gpt_supervisor.fingerprint(tree(root))

def diff(before,after,scope):
    changes={}
    for p in sorted(set(before)|set(after)):
        a,b=before.get(p),after.get(p)
        if a==b:continue
        if p not in scope or not b or b["kind"]!="file" or (a and (a["kind"]!="file" or a["mode"]!=b["mode"])):
            raise ValueError("Out-of-scope or unsupported candidate change: "+p)
        old=a["sha256"] if a else "NEW"
        if old!=scope[p]:raise ValueError("Source precondition mismatch: "+p)
        changes[p]={"before":old,"after":b["sha256"]}
    return changes

class Controller:
    def __init__(self,server):
        self.s=server

    def root(self):
        r=self.s.STATE/"codex-tasks"
        r.mkdir(mode=0o700,parents=True,exist_ok=True)
        if r.is_symlink() or r.resolve()!=r or r.stat().st_mode&0o077:
            raise ValueError("Unsafe Codex task root")
        return r

    def policy(self,project):
        s=self.s;cfg=s.agent_policy(project)
        if cfg.get("provider")!="ollama":
            raise ValueError("Codex backend requires local Ollama")
        policy=s.CONFIG.get("codex_backend",{})
        launcher=codex_runtime.launcher_path(policy)
        if launcher.is_relative_to(s.ROOT) or launcher.is_relative_to(s.STATE):raise ValueError("Launcher must be installed outside worker/project roots")
        codex_runtime.local_model(cfg["model"])
        installed=s.model_installed().get(cfg["model"])
        if not installed or (cfg.get("model_digest") and cfg["model_digest"]!=installed["digest"]):
            raise ValueError("Pinned local Qwen model unavailable")
        return policy,cfg,installed["digest"]

    def copy(self,project,dest):
        s=self.s
        s.snapshot(s.project_root(project),dest,s.PROJECT_CONFIG.get(project,{}).get("snapshot_exclude",[]),reviewed_sources=s.reviewed_project_sources(project))

    def revision(self,project):
        r=self.s.git_inspect(project,"head")
        h=r["output"].strip()
        if r["exit_code"]!=0 or not re.fullmatch(r"[a-f0-9]{40,64}",h):raise ValueError("Exact Git revision unavailable")
        return h

    def baseline(self,project):
        self.s.project_root(project)
        with tempfile.TemporaryDirectory(dir=self.root(),prefix=".baseline-") as d:
            w=Path(d)/"work";self.copy(project,w)
            return {"revision":self.revision(project),"source_sha256":tree_hash(w)}

    def readiness(self,project):
        try:
            p,c,d=self.policy(project)
            return {"ready":True,"model":c["model"],"model_digest":d,"launcher_pinned":True,"live_inference_tested":False}
        except (OSError,ValueError,KeyError) as exc:
            return {"ready":False,"reason":str(exc)[:300]}

    def start(self,project,order,timeout_seconds):
        s=self.s
        s.agent_budget(1,timeout_seconds)
        canonical=gpt_supervisor.work_order(**order)
        spec=canonical["spec"];paths=list(spec["write_paths"])
        s.agent_exact_write_paths(project,paths)
        if project.lower() in ("wsl-dev-harness","harness"):raise ValueError("No worker self modification")
        checks=[x["argv"] for x in spec["acceptance"]]
        for argv in checks:s.validate_job_request(project,argv,300,1,".")
        with s.LOCK,s.deployment_admission():
            policy,cfg,model_digest=self.policy(project)
            if paths and cfg.get("allow_source_writes") is not True:raise ValueError("Local source write opt-in required")
            if s.MODEL_UPDATING or len(s.AGENT_THREADS)>=s.AGENT_LIMIT:raise ValueError("Agent concurrency limit")
            if self.revision(project)!=spec["revision"]:raise ValueError("Source revision changed")
            aid=uuid.uuid4().hex
            w,session=task_finalizer.create(self.root(),aid,lambda dest:self.copy(project,dest))
            try:
                baseline=tree(w)
                if gpt_supervisor.fingerprint(baseline)!=spec["source_sha256"]:raise ValueError("Source baseline changed")
                for path,expected in spec["write_paths"].items():
                    actual=baseline.get(path)
                    if (actual and actual.get("sha256")!=expected) or (not actual and expected!="NEW"):
                        raise ValueError("Write scope hash changed: "+path)
                r={"id":aid,"project":project,"goal":spec["goal"],"acceptance":checks,"status":"running",
                   "backend":"codex_oss","work_order":canonical,"source_sha256":spec["source_sha256"],
                   "max_steps":1,"deadline":time.time()+timeout_seconds,"jobs":[],"history":[],
                   "write_paths":paths,"required_outputs":spec["required_outputs"],"created_at":time.time(),
                   "cancel_requested":False,"changes":{},"metrics":{},"model_pin":{"provider":"ollama","model":cfg["model"],"model_digest":model_digest}}
                # Baseline stays in private controller state, outside worker mounts.
                (w.parent/"baseline.json").write_text(json.dumps(baseline,sort_keys=True))
                s.agent_save(r)
                t=threading.Thread(target=self.worker,args=(aid,),daemon=True,name="codex-"+aid[:8])
                s.AGENT_THREADS[aid]=t;t.start()
                return r
            except Exception:
                task_finalizer.finalize(self.root(),aid,terminal="failed",export_verified=False,active_references=[],recovery_required=False,dry_run=False)
                raise

    def worker(self,aid,guidance=""):
        s=self.s;r=s.agent_status(aid);folder=self.root()/aid;w=folder/"work";session=folder/"session"
        try:
            policy,cfg,digest=self.policy(r["project"])
            if r["model_pin"]["model"]!=cfg["model"] or r["model_pin"]["model_digest"]!=digest:
                raise ValueError("Model pin changed")
            prompt=gpt_supervisor.render(r["work_order"])
            if guidance:prompt+="\nGPT corrective instruction: "+guidance
            cancelled=lambda:s.agent_status(aid).get("cancel_requested",False)
            result=codex_runtime.run(policy,cfg["model"],w,session,prompt,r["deadline"],cancelled,r.get("session_id"),not r["write_paths"])
            r["runtime_result"]=result
            if result.get("session_id"):r["session_id"]=result["session_id"]
            if result["status"]!="succeeded":
                r.update(status="cancelled" if result["status"]=="cancelled" else "blocked",summary="Codex turn "+result["status"]);return
            _,_,after_model_digest=self.policy(r["project"])
            if after_model_digest!=r["model_pin"]["model_digest"]:raise ValueError("Model changed during execution")
            before=json.loads((folder/"baseline.json").read_text());after=tree(w)
            changes=diff(before,after,r["work_order"]["spec"]["write_paths"])
            for p in changes:
                data=(w/p).read_bytes()
                if len(data)>s.MAX_FILE or b"\0" in data:raise ValueError("Only bounded text source changes may be reviewed")
                data.decode("utf-8")
            if not set(r["required_outputs"])<=set(changes):raise ValueError("Required changes missing")
            h=gpt_supervisor.fingerprint(after)
            r.update(changes=changes,candidate_sha256=h)
            s.agent_persist(r)
            evidence=[]
            for argv in r["acceptance"]:
                if cancelled() or time.time()>=r["deadline"]:raise InterruptedError("Acceptance interrupted")
                job=s._codex_acceptance_job(r["project"],argv,w,h,aid,min(300,max(1,int(r["deadline"]-time.time()))))
                r["jobs"].append(job["id"]);s.agent_persist(r)
                while s.get_job_status(job["id"])["status"] not in s.TERMINAL:
                    if cancelled() or time.time()>=r["deadline"]:s.cancel_job(job["id"])
                    time.sleep(.2)
                state=s.get_job_status(job["id"])
                if state["status"]!="succeeded" or state.get("candidate_sha256")!=h:
                    r.update(status="blocked",summary="Independent acceptance failed",acceptance_job=job["id"]);return
                evidence.append({"argv":argv,"candidate_sha256":h,"status":"succeeded","exit_code":state["exit_code"],"job_id":job["id"]})
            r.update(status="review_pending",summary="Independent acceptance passed; GPT review required",test_evidence=evidence,acceptance_job=evidence[-1]["job_id"])
        except Exception as exc:
            r.update(status="blocked",summary="Codex controller: "+str(exc)[:400])
        finally:
            with s.LOCK:
                if s.agent_status(aid).get("cancel_requested"):r["status"]="cancelled"
                r["finished_at"]=time.time();s.agent_persist(r);s.AGENT_THREADS.pop(aid,None)
                # Failed work retained for GPT corrective review; cancelled work
                # is retained until an explicit no-recovery decision.
                r["cleanup"]={"state":"retained","reason":"review or recovery required"};s.agent_save(r)

    def resume(self,aid,guidance,timeout_seconds):
        s=self.s;s.agent_budget(1,timeout_seconds)
        if not isinstance(guidance,str) or not guidance.strip() or len(guidance)>8000:raise ValueError("Exact GPT corrective guidance required")
        with s.LOCK,s.deployment_admission():
            r=s.agent_status(aid)
            if r.get("backend")!="codex_oss" or r["status"] not in ("blocked","interrupted","review_pending") or not r.get("session_id"):
                raise ValueError("Resumable Codex session required")
            if len(s.AGENT_THREADS)>=s.AGENT_LIMIT:raise ValueError("Agent concurrency limit")
            self.policy(r["project"])
            if r.get("review") is not None:raise ValueError("Interrupted source apply requires reconciliation")
            if r.get("resume_count",0)>=3:raise ValueError("Corrective resume limit; GPT must rescope")
            r.update(status="running",cancel_requested=False,deadline=time.time()+timeout_seconds,resume_count=r.get("resume_count",0)+1)
            for key in ("test_evidence","candidate_sha256","acceptance_job","review","cleanup","finished_at"):r.pop(key,None)
            s.agent_save(r)
            t=threading.Thread(target=self.worker,args=(aid,guidance),daemon=True,name="codex-"+aid[:8])
            s.AGENT_THREADS[aid]=t;t.start();return r

    def candidate_file(self,aid,path):
        s=self.s;r=s.agent_status(aid)
        if r.get("backend")!="codex_oss" or r["status"]!="review_pending" or path not in r["changes"]:
            raise ValueError("Reviewed candidate change required")
        w=self.root()/aid/"work"
        p=w/path
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(w):raise ValueError("Unsafe candidate file")
        data=p.read_bytes()
        if hashlib.sha256(data).hexdigest()!=r["changes"][path]["after"]:raise ValueError("Candidate file changed")
        return {"path":path,"sha256":r["changes"][path]["after"],"text":data.decode("utf-8")}

    def approve(self,aid,reviewed_sha256,review_notes):
        s=self.s
        with s.LOCK,s.deployment_admission():
            r=s.agent_status(aid)
            if r.get("backend")!="codex_oss" or r["status"]!="review_pending":raise ValueError("Candidate is not awaiting GPT review")
            w=self.root()/aid/"work";h=tree_hash(w)
            # Derive evidence from persisted jobs rather than worker assertions.
            ev=[]
            for record in r["test_evidence"]:
                j=s.get_job_status(record["job_id"])
                if j.get("candidate_owner")!=aid or j.get("project")!=r["project"] or j.get("candidate_sha256")!=h or j.get("status")!="succeeded":
                    raise ValueError("Independent acceptance job mismatch")
                ev.append(record|{"exit_code":j["exit_code"]})
            approval=gpt_supervisor.review_candidate(r["work_order"],candidate_sha256=r["candidate_sha256"],changes=r["changes"],test_evidence=ev,current_sha256=h,reviewed_sha256=reviewed_sha256,decision="approve",review_notes=review_notes)
            now=self.baseline(r["project"])
            spec=r["work_order"]["spec"]
            if now!={"revision":spec["revision"],"source_sha256":spec["source_sha256"]}:raise ValueError("Live source drift; new work order required")
            changes=[]
            for p,c in r["changes"].items():
                data=(w/p).read_bytes()
                if hashlib.sha256(data).hexdigest()!=c["after"]:raise ValueError("Candidate changed")
                changes.append({"path":p,"expected_sha256":c["before"],"text":data.decode("utf-8")})
            # Persist intent before applying; interruption must be reconciled,
            # never automatically replayed or represented as success.
            r.update(status="applying",review=approval);s.agent_save(r)
            try:
                if changes:s.apply_changes(r["project"],changes)
                for p,c in r["changes"].items():
                    if s.read_file(r["project"],p)["sha256"]!=c["after"]:raise ValueError("Applied source mismatch")
                r.update(status="succeeded",summary="GPT approved exact candidate and source applied",finished_at=time.time(),cleanup={"state":"cleanup_pending"});s.agent_save(r)
            except Exception:
                r.update(status="interrupted",summary="Source application requires reconciliation");s.agent_save(r);raise
            try:
                r["cleanup"]=task_finalizer.finalize(self.root(),aid,terminal="succeeded",export_verified=True,active_references=[],recovery_required=False,dry_run=False)
            except (OSError,ValueError,RuntimeError) as exc:r["cleanup"]={"state":"cleanup_pending","reason":str(exc)[:300]}
            s.agent_save(r);return r

    def cleanup(self,aid,discard_recovery=False):
        s=self.s
        with s.LOCK:
            r=s.agent_status(aid)
            if r.get("backend")!="codex_oss":raise ValueError("Not a Codex task")
            if r["status"] not in ("succeeded","cancelled","blocked","interrupted"):raise ValueError("Task not eligible")
            refs=[j for j in r["jobs"] if s.get_job_status(j)["status"] not in s.TERMINAL]
            if aid in s.AGENT_THREADS:refs.append(aid)
            # An interrupted source apply must be reconciled manually rather
            # than discard its evidence, even with discard_recovery.
            recovery=r["status"]!="succeeded" and (not discard_recovery or r.get("review") is not None)
            result=task_finalizer.finalize(self.root(),aid,
                terminal="succeeded" if r["status"]=="succeeded" else "cancelled",
                export_verified=r["status"]=="succeeded",active_references=refs,
                recovery_required=recovery,dry_run=False)
            r["cleanup"]=result;s.agent_save(r);return result

    def cancel(self,aid):
        s=self.s
        with s.LOCK:
            r=s.agent_status(aid)
            if r.get("backend")!="codex_oss":raise ValueError("Not a Codex task")
            if r["status"]=="running":
                r["cancel_requested"]=True;s.agent_save(r)
                for jid in r["jobs"]:
                    if s.get_job_status(jid)["status"] not in s.TERMINAL:s.cancel_job(jid)
            elif r["status"] in ("review_pending","blocked","interrupted") and not r.get("review"):
                r.update(status="cancelled",finished_at=time.time(),cancel_requested=True)
                s.agent_save(r)
            return r
