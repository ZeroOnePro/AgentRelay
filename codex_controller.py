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
import subprocess
import shutil
import tempfile
import threading
import time
import uuid
import codex_runtime
import gpt_supervisor
import task_finalizer

AUTO_CONTINUATIONS = 2
CONTINUATION_GUIDANCE = {
    "context_exhausted": "Resume the existing task from the retained session and files. Verify the current scoped state, carry forward completed work, and finish only remaining requirements.",
    "repeated_failure": "The previous strategy repeated the same failure on unchanged inputs. Use the retained evidence to choose a materially different approach. Do not rerun the failed operation without a verified change to its inputs or prerequisites.",
}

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

    def policy(self,project,model_pin=None):
        s=self.s;cfg=s.agent_policy(project)
        if cfg.get("provider")!="ollama":
            raise ValueError("Codex backend requires local Ollama")
        policy=s.CONFIG.get("codex_backend",{})
        launcher=codex_runtime.launcher_path(policy)
        if launcher.is_relative_to(s.ROOT) or launcher.is_relative_to(s.STATE):raise ValueError("Launcher must be installed outside worker/project roots")
        if model_pin is not None:
            if model_pin.get("provider")!="ollama":raise ValueError("Local model pin required")
            if model_pin["model"]!=cfg["model"] and not s.CONFIG.get("model_agent",{}).get("auto_update",{}).get("native_rotation"):
                raise ValueError("Model pin changed")
            cfg=dict(cfg,model=model_pin["model"],model_digest=model_pin["model_digest"])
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

    def baseline(self,project,*,include_files=False):
        self.s.project_root(project)
        with tempfile.TemporaryDirectory(dir=self.root(),prefix=".baseline-") as d:
            w=Path(d)/"work";self.copy(project,w)
            if not include_files:
                return {"revision":self.revision(project),"source_sha256":tree_hash(w)}
            files = tree(w)
            return {"revision":self.revision(project),"source_sha256":gpt_supervisor.fingerprint(files),
                    "files":{path: info["sha256"] for path, info in files.items() if info["kind"] == "file"}}

    def readiness(self,project):
        try:
            p,c,d=self.policy(project)
            return {"ready":True,"model":c["model"],"model_digest":d,"launcher_pinned":True,"live_inference_tested":False}
        except (OSError,ValueError,KeyError) as exc:
            return {"ready":False,"reason":str(exc)[:300]}

    def start(self,project,order,timeout_seconds,execution=None,*,max_steps=None):
        s=self.s
        max_steps = s.AGENT_SLICE_STEPS if max_steps is None else max_steps
        s.agent_budget(max_steps,timeout_seconds)
        canonical=gpt_supervisor.work_order(**order)
        spec=canonical["spec"];paths=list(spec["write_paths"])
        s.agent_exact_write_paths(project,paths)
        if project.lower() in ("wsl-dev-harness","harness"):raise ValueError("No worker self modification")
        checks=[x["argv"] for x in spec["acceptance"]]
        for argv in checks:s.validate_job_request(project,argv,300,1,".")
        with s.LOCK,s.deployment_admission():
            policy,cfg,model_digest=self.policy(project)
            if paths and cfg.get("allow_source_writes") is not True:raise ValueError("Local source write opt-in required")
            if s.MODEL_UPDATING:raise ValueError("Local model maintenance running; retry later")
            if len(s.AGENT_THREADS)>=s.AGENT_LIMIT or any(s.agent_status(x)["project"]==project for x in s.AGENT_THREADS):raise ValueError("Agent concurrency limit")
            if any(s.workflow_get(x)["project"]==project for x in s.WORKFLOW_THREADS):raise ValueError("Project already has an executable worker")
            if self.revision(project)!=spec["revision"]:raise ValueError("Source revision changed")
            aid=uuid.uuid4().hex
            if execution is not None:
                task_id,aid=execution
                if not s.valid_job_id(task_id) or not s.valid_job_id(aid) or s.agent_path(aid).exists():raise ValueError("Invalid or already used execution reservation")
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
                   "max_steps":max_steps,"deadline":time.time()+timeout_seconds,
                   "timeout_seconds":timeout_seconds,"jobs":[],"history":[],
                   "write_paths":paths,"required_outputs":spec["required_outputs"],"created_at":time.time(),
                   "cancel_requested":False,"changes":{},"metrics":{},"model_pin":{"provider":"ollama","model":cfg["model"],"model_digest":model_digest}}
                if execution is not None:r["execution_task_id"]=task_id
                # Baseline stays in private controller state, outside worker mounts.
                (w.parent/"baseline.json").write_text(json.dumps(baseline,sort_keys=True))
                s.agent_save(r)
                t=threading.Thread(target=self.worker,args=(aid,),daemon=True,name="codex-"+aid[:8])
                s.AGENT_THREADS[aid]=t;t.start()
                return r
            except Exception:
                task_finalizer.finalize(self.root(),aid,terminal="failed",export_verified=False,active_references=[],recovery_required=False,dry_run=False)
                raise

    def scoped_state(self, work, paths):
        files = []
        for name in paths:
            path = Path(name)
            try:
                with self.s.broker_dir(work, path.parts[:-1]) as parent:
                    fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    with os.fdopen(fd, "rb") as src:
                        st = os.fstat(src.fileno())
                        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > self.s.MAX_FILE:
                            return None
                        data = src.read(self.s.MAX_FILE + 1)
                        if len(data) > self.s.MAX_FILE:
                            return None
                        files.append((name, hashlib.sha256(data).hexdigest()))
            except FileNotFoundError:
                files.append((name, "missing"))
            except OSError:
                return None
        return gpt_supervisor.fingerprint(files)

    def native_turn(self, record, work, session, prompt, budget, cancelled):
        def save_session(sid):
            if record.get("session_id") != sid:
                record["session_id"] = sid
                self.s.agent_persist(record)

        previous_progress = -1
        for attempt in range(AUTO_CONTINUATIONS + 1):
            policy, cfg, digest = self.policy(record["project"], record["model_pin"])
            if digest != record["model_pin"]["model_digest"]:
                raise ValueError("Model pin changed")
            result = codex_runtime.run(
                policy, cfg["model"], work, session, prompt, budget.deadline, cancelled,
                record.get("session_id"), not record["write_paths"], budget=budget, on_session=save_session,
            )
            record["runtime_result"] = result
            if result.get("session_id"):
                save_session(result["session_id"])
            self.save_progress(record, budget)
            reason = result["status"]
            if (not result.get("safe_retry") or not record.get("session_id")
                    or attempt == AUTO_CONTINUATIONS or cancelled() or budget.progress <= previous_progress):
                return result
            if budget.stop_reason(terminal=True):
                return result
            previous_progress = budget.progress
            checkpoint = {"session_id": record["session_id"], "reason": reason, "log": result["log"],
                          "candidate_scope_sha256": self.scoped_state(work, record["write_paths"]),
                          "steps_used": budget.steps, "progress_events": budget.progress}
            record["checkpoints"] = [*record.get("checkpoints", []), checkpoint][-12:]
            self.s.agent_persist(record)
            budget.repeated = False
            prompt = CONTINUATION_GUIDANCE[reason]

    def save_progress(self, record, budget):
        record["native_progress"] = budget.report()
        record["deadline"] = budget.deadline
        self.s.agent_persist(record)

    def worker(self,aid,guidance=""):
        s=self.s;r=s.agent_status(aid);folder=self.root()/aid;w=folder/"work";session=folder/"session"
        try:
            policy,cfg,digest=self.policy(r["project"],r["model_pin"])
            if r["model_pin"]["model"]!=cfg["model"] or r["model_pin"]["model_digest"]!=digest:
                raise ValueError("Model pin changed")
            prompt=gpt_supervisor.render(r["work_order"])
            if guidance:prompt+="\nGPT corrective instruction: "+guidance
            cancelled=lambda:s.agent_status(aid).get("cancel_requested",False)
            budget = codex_runtime.ProgressBudget(
                r["deadline"], r["timeout_seconds"], r["max_steps"], s.AGENT_MAX_SECONDS,
                s.AGENT_MAX_STEPS, s.AGENT_STALL_STEPS, lambda: self.scoped_state(w, r["write_paths"]), r["acceptance"],
            )
            result = self.native_turn(r, w, session, prompt, budget, cancelled)
            if result["status"]!="succeeded":
                if result["status"] in ("failed","timeout"):s.model_runtime_result(cfg,False)
                r.update(status="cancelled" if result["status"]=="cancelled" else "blocked",summary="Codex turn "+result["status"]);return
            _,_,after_model_digest=self.policy(r["project"],r["model_pin"])
            s.model_runtime_result(cfg,True)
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
            failed = r.get("failed_candidates", {})
            if h in failed:
                r.update(status="blocked", summary="Unchanged candidate already failed independent acceptance",
                         acceptance_job=failed[h])
                return
            for index, argv in enumerate(r["acceptance"], 1):
                reason = budget.stop_reason(acceptance=True)
                if cancelled() or reason:
                    raise InterruptedError("Acceptance interrupted: " + (reason or "cancelled"))
                job = s._codex_acceptance_job(
                    r["project"], argv, w, h, aid, min(300, max(1, int(budget.deadline - time.time()))),
                )
                r["jobs"].append(job["id"]);s.agent_persist(r)
                while s.get_job_status(job["id"])["status"] not in s.TERMINAL:
                    if cancelled() or budget.stop_reason(acceptance=True):
                        s.cancel_job(job["id"])
                    time.sleep(.2)
                state=s.get_job_status(job["id"])
                passed = state["status"] == "succeeded" and state.get("candidate_sha256") == h
                s.dashboard_acceptance(r, index, len(r["acceptance"]), passed, state)
                if not passed:
                    if state["status"] == "failed" and state.get("exit_code") and state.get("candidate_sha256") == h:
                        r["failed_candidates"] = failed | {h: job["id"]}
                    r.update(status="blocked",summary="Independent acceptance failed",acceptance_job=job["id"]);return
                evidence.append({"argv":argv,"candidate_sha256":h,"status":"succeeded","exit_code":state["exit_code"],"job_id":job["id"]})
                budget.advance()
                self.save_progress(r, budget)
            if cancelled() or time.time() >= budget.hard_deadline:
                raise InterruptedError("Acceptance interrupted")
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

    def resume(self,aid,guidance,timeout_seconds,*,max_steps=None):
        s=self.s
        max_steps = s.AGENT_SLICE_STEPS if max_steps is None else max_steps
        s.agent_budget(max_steps,timeout_seconds)
        if not isinstance(guidance,str) or not guidance.strip() or len(guidance)>8000:raise ValueError("Exact GPT corrective guidance required")
        with s.LOCK,s.deployment_admission():
            r=s.agent_status(aid)
            if r.get("backend")!="codex_oss" or r["status"] not in ("blocked","interrupted","review_pending") or not r.get("session_id"):
                raise ValueError("Resumable Codex session required")
            if len(s.AGENT_THREADS)>=s.AGENT_LIMIT or any(s.agent_status(x)["project"]==r["project"] for x in s.AGENT_THREADS):raise ValueError("Agent concurrency limit")
            if any(s.workflow_get(x)["project"]==r["project"] for x in s.WORKFLOW_THREADS):raise ValueError("Project already has an executable worker")
            if s.MODEL_UPDATING:raise ValueError("Model maintenance in progress")
            self.policy(r["project"],r["model_pin"])
            if r.get("review") is not None:raise ValueError("Interrupted source apply requires reconciliation")
            if r.get("resume_count",0)>=3:raise ValueError("Corrective resume limit; GPT must rescope")
            scope = self.scoped_state(self.root()/aid/"work", r["write_paths"])
            strategy = gpt_supervisor.fingerprint([scope, " ".join(guidance.casefold().split())])
            strategies = r.get("resume_strategies", [])
            if strategy in strategies:
                raise ValueError("Corrective strategy already attempted on unchanged scoped inputs")
            r.update(status="running", cancel_requested=False, deadline=time.time()+timeout_seconds,
                     timeout_seconds=timeout_seconds, max_steps=max_steps,
                     resume_count=r.get("resume_count",0)+1, resume_strategies=[*strategies, strategy])
            for key in ("test_evidence","candidate_sha256","acceptance_job","review","cleanup","finished_at",
                        "runtime_result","native_progress"):r.pop(key,None)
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

    def approve(self,aid,reviewed_sha256,review_notes,*,actor=None):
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
            if actor is not None:
                s.audit("codex_review_authorized", actor=actor, agent_id=aid, candidate_sha256=reviewed_sha256)
            r.update(status="applying",review=approval);s.agent_save(r)
            try:
                if changes:s.apply_changes(r["project"],changes)
                for p,c in r["changes"].items():
                    if s.read_file(r["project"],p)["sha256"]!=c["after"]:raise ValueError("Applied source mismatch")
                r.update(status="succeeded",summary=("Operator" if actor else "GPT")+" approved exact candidate and source applied",finished_at=time.time(),cleanup={"state":"cleanup_pending"});s.agent_save(r)
            except Exception:
                r.update(status="interrupted",summary="Source application requires reconciliation");s.agent_save(r);raise
            try:
                r["cleanup"]=task_finalizer.finalize(self.root(),aid,terminal="succeeded",export_verified=True,active_references=[],recovery_required=False,dry_run=False)
            except (OSError,ValueError,RuntimeError) as exc:r["cleanup"]={"state":"cleanup_pending","reason":str(exc)[:300]}
            s.agent_save(r)
            try:
                if actor is None:self.record_native_approval(r)
            except (OSError,ValueError,KeyError) as exc:s.audit("native_model_approval_record_failed",agent_id=aid,error=str(exc)[:120])
            return r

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

    # Native model maintenance reuses the existing scheduler, resource limits,
    # official manifest verification and single registry. The local launcher
    # permits only the configured model or managed 32K aliases.
    def rotation_idle(self):
        s=self.s
        with s.LOCK:
            return not (s.AGENT_THREADS or s.WORKFLOW_THREADS or
                any(j["status"] in ("queued","running") for j in s.JOBS.values()) or
                (s.STATE/"deployment-drain.json").exists())

    def verify_context(self,pin):
        s=self.s
        installed=s.model_installed().get(pin["name"])
        if not installed or installed["digest"]!=pin["digest"]:raise ValueError("Local model pin changed")
        info=s.model_api("/api/show",{"model":pin["name"]})
        if info.get("remote_model") or info.get("remote_host") or not {"completion","tools"}<=set(info.get("capabilities",[])):
            raise ValueError("Local tool-capable completion model required")
        if not re.search(r"(?m)^num_ctx\s+32768\s*$",info.get("parameters","")):
            raise ValueError("Managed 32K context required")
        return info

    def ollama_cli(self,args,timeout=600):
        exe=shutil.which("ollama",path="/usr/local/bin:/usr/bin:/bin")
        if not exe:raise ValueError("Local Ollama CLI missing")
        subprocess.run([exe,*args],env={"PATH":"/usr/local/bin:/usr/bin:/bin","HOME":"/tmp","LANG":"C.UTF-8","OLLAMA_HOST":"http://127.0.0.1:11434"},
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=timeout)

    def managed_alias(self,source,r,downloaded):
        s=self.s
        if not s.model_name_valid(source["name"]):raise ValueError("Invalid official model name")
        name=source["name"].split(":")[0]+":codex-ctx32k-"+source["digest"][:16]
        installed=s.model_installed()
        original=installed.get(source["name"])
        if not original or original["digest"]!=source["digest"]:raise ValueError("Source model changed")
        owned=r.setdefault("native_owned",{})
        if name not in installed:
            with tempfile.TemporaryDirectory(dir=self.root(),prefix=".model-file-") as d:
                mf=Path(d)/"Modelfile";mf.write_text("FROM "+source["name"]+"\nPARAMETER num_ctx 32768\n")
                self.ollama_cli(["create",name,"-f",str(mf)])
            installed=s.model_installed()
            if name not in installed:raise ValueError("Managed alias missing")
            owned[name]=installed[name]["digest"];s.model_registry_save(r)
        pin=dict(installed[name])
        info=self.verify_context(pin)
        origin=s.model_api("/api/show",{"model":source["name"]})
        def weights(x):
            return next((line for line in x.get("modelfile","").splitlines() if line.startswith("FROM ")),None)
        # Refuse to use an existing alias unless it matches the source weights.
        if not weights(info) or weights(info)!=weights(origin) or info.get("template")!=origin.get("template"):
            raise ValueError("Alias provenance mismatch")
        pin["source"]={"name":source["name"],"digest":source["digest"]}
        if downloaded:owned[source["name"]]=source["digest"]
        pin["managed_tags"]=[{"name":n,"digest":installed[n]["digest"]} for n in (name,source["name"]) if n in installed and owned.get(n)==installed[n]["digest"]]
        s.model_registry_save(r)
        return pin

    def native_benchmark(self,pin):
        s=self.s;self.verify_context(pin)
        policy=s.CONFIG.get("codex_backend",{})
        codex_runtime.launcher_path(policy)
        start=time.monotonic();passed=[];calls=0;resume_ok=False
        def run_case(source,prompt,check,resume=False):
            nonlocal calls
            if not self.rotation_idle():raise InterruptedError("Development work started")
            with tempfile.TemporaryDirectory(dir=self.root(),prefix=".native-model-bench-") as d:
                root=Path(d);w=root/"work";state=root/"session"
                w.mkdir(mode=0o700);state.mkdir(mode=0o700);p=w/"app.py";p.write_text(source)
                result=codex_runtime.run(policy,pin["name"],w,state,prompt,time.time()+600,lambda:not self.rotation_idle())
                calls+=1
                if not self.rotation_idle():raise InterruptedError("Development work started")
                if result.get("status")!="succeeded" or not p.is_file() or p.is_symlink() or p.stat().st_size>6000 or set(tree(w))!={"app.py"}:return False
                if not check(p.read_text()):return False
                if not resume:return True
                sid=result.get("session_id")
                if not sid:return False
                second=codex_runtime.run(policy,pin["name"],w,state,"Change app.py to exactly 'value = 3' followed by newline. Modify only this file and verify it.",time.time()+600,lambda:not self.rotation_idle(),resume=sid)
                calls+=1
                if not self.rotation_idle():raise InterruptedError("Development work started")
                return second.get("status")=="succeeded" and second.get("session_id")==sid and not p.is_symlink() and set(tree(w))=={"app.py"} and p.read_text()=="value = 3\n"
        resume_ok=run_case("value = 1\n","Change app.py to exactly 'value = 2' followed by newline. Use tools to edit and verify. Modify no other file.",lambda text:text=="value = 2\n",True)
        for name,goal,source,cases,expected in s.MODEL_BENCH_CASES:
            prompt=goal+" Edit only app.py using tools. Keep solve signature; no I/O, external packages, or extra files. Do not modify tests. Verify the implementation."
            if run_case(source,prompt,lambda text:s.model_bench_execute(text,cases,expected)):passed.append(name)
        return {"version":"native-v1","passed":passed,"total":len(s.MODEL_BENCH_CASES),"seconds":round(time.monotonic()-start,2),"calls":calls,"resume":resume_ok}

    @staticmethod
    def native_better(base,new):
        if base.get("version")!="native-v1" or new.get("version")!="native-v1" or not base.get("resume") or not new.get("resume"):return False
        b=set(base["passed"]);c=set(new["passed"])
        if new["total"]!=base["total"] or len(c)<new["total"]-1 or not b<=c or not b:return False
        if new["calls"]!=new["total"]+2 or base["calls"]!=base["total"]+2:return False
        if min(base["seconds"],new["seconds"])<=0:return False
        return new["seconds"]<=base["seconds"]*(1.5 if len(c)>len(b) else .8)

    def record_native_approval(self,record):
        s=self.s
        if s.MODEL_UPDATING or not s.CONFIG.get("model_agent",{}).get("auto_update",{}).get("native_rotation"):return
        registry=s.model_registry();active=registry.get("active") or {}
        if not registry.get("native_rotation") or not registry.get("previous"):return
        if record.get("model_pin",{}).get("model_digest")!=active.get("digest"):return
        ids=registry.setdefault("native_approved_ids",[])
        if record["id"] not in ids:
            ids.append(record["id"]);registry["native_approved_ids"]=ids[-128:];s.model_registry_save(registry)

    def retirement_references(self,names,digests):
        s=self.s
        folder=s.STATE/"agents"
        if folder.is_symlink():raise ValueError("Unsafe agent state")
        paths=list(folder.glob("*.json"))
        if len(paths)>128:raise ValueError("Agent retention limit")
        for p in paths:
            row=s.agent_status(p.stem)
            status=row.get("status")
            resumable=row.get("backend")=="codex_oss" and row.get("session_id") and status in ("blocked","interrupted","review_pending")
            if (status in ("running","applying") or resumable) and row.get("cleanup",{}).get("state")!="cleaned":
                pin=row.get("model_pin",{})
                if pin.get("model") in names or pin.get("model_digest") in digests:return True
        for row in s.model_api("/api/ps").get("models",[]):
            if row.get("name",row.get("model")) in names or str(row.get("digest","")).removeprefix("sha256:") in digests:return True
        return False

    def retire_previous(self,r,policy):
        s=self.s;previous=r.get("previous");active=r.get("active")
        if not previous:return True
        # Reconcile approvals from the durable controller records. This also
        # captures reviews that completed while model maintenance was active.
        ids=set(r.get("native_approved_ids",[]))
        for p in (s.STATE/"agents").glob("*.json"):
            row=s.agent_status(p.stem)
            if row.get("status")=="succeeded" and (row.get("review") or {}).get("decision")=="approve" and row.get("finished_at",0)>=r.get("promoted_at",0) and row.get("model_pin",{}).get("model_digest")==active["digest"]:
                ids.add(row["id"])
        r["native_approved_ids"]=sorted(ids)[-128:]
        if not policy.get("retire_previous") or time.time()-r.get("promoted_at",time.time())<7*86400 or len(set(r.get("native_approved_ids",[])))<3:
            return False
        if not self.rotation_idle():return False
        tags=previous.get("managed_tags",[])
        names={x["name"] for x in tags}|{previous["name"]}
        digests={x["digest"] for x in tags}|{previous["digest"]}
        protected={active["name"],(active.get("source") or {}).get("name")}
        if names&protected or self.retirement_references(names,digests):return False
        # Only explicitly owned exact tags are removed. An absent tag after
        # a crash is reconciled as already removed, never guessed or replaced.
        installed=s.model_installed()
        owned=r.get("native_owned",{})
        for pin in tags:
            name=pin["name"]
            if owned.get(name)!=pin["digest"] or (name in installed and installed[name]["digest"]!=pin["digest"]):
                raise ValueError("Model retirement ownership changed")
        r.update(rollback_armed=False,phase="retiring_previous");s.model_registry_save(r)
        removed=[]
        for pin in tags:
            if not self.rotation_idle() or self.retirement_references(names,digests):return False
            name=pin["name"]
            actual=s.model_installed().get(name)
            if actual:
                if actual["digest"]!=pin["digest"]:raise ValueError("Retirement pin changed")
                self.ollama_cli(["rm",name],timeout=120)
                if name in s.model_installed():raise ValueError("Retirement deletion not confirmed")
            removed.append(name)
        r.update(previous=None,rollback_armed=False,retired={"names":removed,"at":time.time()})
        for name in removed:owned.pop(name,None)
        s.model_registry_save(r);return True

    def rotate_models(self,r,policy,requested=None):
        s=self.s;cfg=s.CONFIG["model_agent"];installed=s.model_installed()
        if not r.get("native_rotation"):
            active=installed.get(cfg["model"])
            if not active or active["digest"]!=cfg.get("model_digest"):raise ValueError("Initial native model pin unavailable")
            active=dict(active);self.verify_context(active)
            owned={active["name"]:active["digest"]}
            source=policy.get("initial_source")
            if source and s.model_name_valid(source.get("name")) and installed.get(source["name"],{}).get("digest")==source.get("digest"):
                active["source"]=source;owned[source["name"]]=source["digest"]
            active["managed_tags"]=[{"name":n,"digest":d} for n,d in owned.items()]
            r.update(native_rotation=True,active=active,previous=None,native_owned=owned,native_approved_ids=[],rollback_armed=False)
            s.model_registry_save(r)
        active=r["active"];self.verify_context(active)
        if not self.retire_previous(r,policy):
            r.update(status="unchanged",reason="Previous model retained until recovery and stabilization gates pass");return
        if not self.rotation_idle():raise InterruptedError("Development work active")
        r["downloads"]=[x for x in r["downloads"] if time.time()-x<7*86400]
        evaluated=r["evaluated"]
        names=[requested] if requested else s.model_discover()
        active_source=(active.get("source") or active)["digest"]
        s.model_api("/api/generate",{"model":active["name"],"keep_alive":0,"stream":False})
        selected=None;eligible=[]
        for name in names:
            if not s.model_name_valid(name) or name==active["name"]:continue
            try:source=s.model_manifest(name)
            except (OSError,ValueError,KeyError,TypeError):continue
            key="native-v1:"+source["digest"]
            if source["digest"]==active_source or key in evaluated:continue
            if not s.model_resources(source["size"],policy):continue
            local=installed.get(name)
            if local and local["digest"]!=source["digest"]:continue
            if not local and len(r["downloads"])>=policy["max_downloads_per_week"]:continue
            eligible.append((source,key))
            if requested or not policy["prefer_gpu_resident"] or s.model_gpu_fit(source["size"],policy):break
        if eligible:selected=next((x for x in eligible if s.model_gpu_fit(x[0]["size"],policy)),eligible[0]) if policy["prefer_gpu_resident"] else eligible[0]
        if selected is None:r.update(status="unchanged",reason="No new eligible native candidate");return
        source,key=selected;downloaded=source["name"] not in installed
        r.update(candidate=source,phase="preflight_passed");s.model_registry_save(r)
        if downloaded:
            if not self.rotation_idle():raise InterruptedError("Development work active")
            r["downloads"].append(time.time());r["phase"]="downloading";s.model_registry_save(r)
            result=s.model_api("/api/pull",{"model":source["name"],"stream":False},timeout=1800)
            if result.get("status")!="success":raise ValueError("Candidate pull failed")
        candidate=self.managed_alias(source,r,downloaded);r["candidate"]=candidate
        r["phase"]="native_baseline_benchmark";s.model_registry_save(r)
        base=self.native_benchmark(active)
        if not base["resume"] or not base["passed"]:raise ValueError("Baseline native runtime not verified")
        evaluated["native-v1:"+active_source]={"name":active["name"],"benchmark":base}
        s.model_api("/api/generate",{"model":active["name"],"keep_alive":0,"stream":False})
        r["phase"]="native_candidate_benchmark";s.model_registry_save(r)
        try:bench=self.native_benchmark(candidate)
        finally:s.model_api("/api/generate",{"model":candidate["name"],"keep_alive":0,"stream":False})
        evaluated[key]={"name":candidate["name"],"benchmark":bench}
        while len(evaluated)>128:evaluated.pop(next(iter(evaluated)))
        if not self.native_better(base,bench):
            r.update(status="unchanged",reason="Native coding/resume improvement gate not met")
            self.discard_rejected(r,candidate)
            return
        if not policy["auto_promote"]:r.update(status="candidate_passed",reason="Auto-promote disabled");return
        with s.LOCK:
            if not self.rotation_idle():raise InterruptedError("Development work active")
            self.verify_context(candidate)
            r.update(active=candidate,previous=active,status="promoted",reason="Native Codex benchmark and session resume passed",promoted_at=time.time(),runtime_failures=0,rollback_armed=True,native_approved_ids=[])
            s.model_registry_save(r)

    def discard_rejected(self,r,pin):
        s=self.s
        tags=pin.get("managed_tags",[])
        protected={r["active"]["name"],(r["active"].get("source") or {}).get("name")}
        owned=r.get("native_owned",{})
        names={x["name"] for x in tags};digests={x["digest"] for x in tags}
        if names&protected or not self.rotation_idle() or self.retirement_references(names,digests):return
        for item in tags:
            name=item["name"];actual=s.model_installed().get(name)
            if owned.get(name)!=item["digest"] or (actual and actual["digest"]!=item["digest"]):return
        try:
            for item in tags:
                name=item["name"]
                if not self.rotation_idle() or self.retirement_references(names,digests):return
                if name in s.model_installed():
                    if s.model_installed()[name]["digest"]!=item["digest"]:raise ValueError("Rejected model pin changed")
                    self.ollama_cli(["rm",name],timeout=120)
                    if name in s.model_installed():raise ValueError("Rejected model still installed")
                owned.pop(name,None);s.model_registry_save(r)
        except (OSError,ValueError,subprocess.SubprocessError) as exc:
            r["native_cleanup_pending"]={"names":sorted(names),"reason":str(exc)[:160]}
