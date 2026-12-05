# AgentRelay

AgentRelay lets ChatGPT and Claude Chat operate the same private WSL development workspace through MCP. Chat makes the development decisions and the local service runs project-scoped commands, edits and verification without a model CLI or LLM API.

- [Architecture](ARCHITECTURE.md), [permissions](PERMISSIONS.md) and [security](SECURITY.md)
- [Tool reference](MCP_TOOLS.md) and [install, update and rollback](MIGRATION.md)
- [Verification and benchmark](BENCHMARK.md)

The reference below applies to the existing WSL Dev Harness compatibility service and its automation.

# WSL Dev Harness

**GPT Supervisor + Upstream Codex OSS + Local Ollama Inference**

이 소스의 릴리스: **v0.11.29**. 현재 운영 버전은 `server_info`로 확인한다. 기존 자체 모델 실행 루프는 제거했다. GPT가 요구사항·설계·정확한 작업 지시·독립 테스트·후보 검토를 담당하고, 로컬 Codex가 격리된 작업 공간에서 구현한다. 모델 추론은 WSL loopback Ollama만 사용하며 클라우드 추론 fallback은 없다.

[Architecture](docs/ARCHITECTURE.md) · [Setup](docs/SETUP.md) · [Security](docs/SECURITY.md) · [Codex migration and validation](docs/CODEX_MIGRATION.md) · [Experiments](docs/EXPERIMENTS.md) · [AGENTS.md](AGENTS.md)

## 1. 시스템 구조

![WSL Dev Harness 시스템 아키텍처](docs/architecture.svg)

[Mermaid 원본](docs/architecture.mmd) · `node docs/render-architecture.mjs --check`로 생성 SVG의 일치 여부를 확인한다.

| 계층 | 책임 |
| --- | --- |
| GPT Supervisor | 설계·근본 원인 분석·정확한 작업 범위·독립 acceptance·후보 해시 승인 |
| Native Codex OSS | upstream CLI 0.173.0, 소스/셸 도구, 세션과 컨텍스트 관리, 수정 지시 재개 |
| Local inference | Ollama의 정확한 digest로 고정된 32K 모델, 제한된 inference relay |
| Harness controller | 격리 스냅샷, 독립 후보 테스트, stale review 차단, 승인 후 반영 및 정리 |
| Stable MCP | 기존 44개 도구, contract_version 1, capability_catalog / invoke_capability |
| Operator | 최초 설치·허용 프로젝트·정확한 launcher 및 배포 권한; 이후 허용된 반복 작업은 위임 |

## 2. 환경 및 설치

WSL 2 Ubuntu/Linux, Python 3.11+, Git, bubblewrap, socat, curl, 검증된 native Codex ELF와 loopback Ollama가 필요하다. [config.example.json](config.example.json)은 기본적으로 모델 및 자동 배포에 필요한 로컬 승인을 비활성화한다. 기존 운영 config·tunnel 자격 증명은 보존한다.

```bash
sudo apt update
sudo apt install -y python3-venv git bubblewrap socat curl
git clone https://github.com/ZeroOnePro/WSL-Dev-Harness.git
cd WSL-Dev-Harness
bash install.sh
python3 configure.py --workspace ~/workspace --project MyProject --worker-limit 6
```

신규 설치 절차이며 이미 운영 중인 서버에서 반복할 필요는 없다. 최신 소스는 깨끗한 검토용 checkout에서 확인한다. Secure MCP Tunnel 연결과 local runtime 초기 설정은 [Setup](docs/SETUP.md), 정확한 native 바이너리와 launcher pin 및 32K 모델 구성은 [Codex migration](docs/CODEX_MIGRATION.md)을 따른다. OpenAI inference API key는 필요 없다. 기존 로컬 operator 권한을 우회하지 않는다.

## 3. 개발 실행

`server_info`, `capability_catalog`, `codex.readiness`로 실제 버전과 프로젝트 설정을 조회한 뒤, `codex.baseline`으로 정확한 Git revision과 source_sha256을 얻는다.

작업 지시에는 goal, revision, source_sha256, write_paths(각 경로의 SHA256 또는 NEW), steps, interfaces, prohibited, edge_cases, acceptance(각 argv 및 expected), required_outputs, escalation, evidence를 모두 포함한다. acceptance는 GPT가 독립적으로 정의하며 worker가 변경하지 않는다. 실행 중 live source는 수정하지 않는다.

| Capability | 사용법 |
| --- | --- |
| codex.start | project, order, timeout_seconds |
| agent.start / supervisor.submit | 정확한 codex_order를 전달하는 호환 진입점 |
| task.execute | runner=agent와 codex_order를 지정하여 영속 실행; idempotency_key 사용 |
| agent.status / agent.report | 후보·세션·상태·증거 조회 |
| codex.candidate_file | 실제 변경 파일의 텍스트와 해시 조회 |
| agent.resume | 동일 native session에 GPT 수정 지시 전달; 기존 후보 승인 무효화 |
| codex.approve | agent_id, reviewed_sha256, review_notes로 정확한 후보 승인 |
| agent.cancel / codex.cleanup | 실제 실행 취소, task-owned 작업 공간 정리 |
| workflow.start | 모델이 필요 없는 결정론적 명령 DAG |
| model.status / model.runtime | 활성 모델·교체 및 리소스 상태 |
| deployment.auto_status / deployment.activity | 배포 상태와 실제 admission 차단 확인 |

`review_pending` / `REVIEW_PENDING`은 독립 테스트를 통과했지만 GPT 승인이 필요한 정상 상태다. `CORRECTION_PENDING`에서는 동일 native 세션에 구체적 수정 지시를 전달한다. GPT가 실제 파일과 로그를 검토하고 정확한 후보를 승인해야 소스에 반영된다. 승인 후 작업 공간은 자동 정리되며 실패·취소 시 진단·재개 증거를 보존한다. 예전 자체 엔진의 실패 기록은 조회 및 검증 가능하지만 그대로 재실행할 수 없다. ChatGPT 세션을 서버가 직접 호출하지는 않는다.

## 4. 모델 자동 관리

현재 기준 모델은 Qwen3.6 35B-A3B coding의 32K alias다. Native Codex의 context window 32768, auto-compaction 24576 설정을 사용한다. 실제 설치 모델은 `model.status`의 active pin을 기준으로 한다.

로컬 opt-in으로 enabled, auto_promote, native_rotation, retire_previous를 활성화하면 기본 24시간마다 공식 Ollama catalog에서 후보를 찾고, 최대 24GB, 디스크 여유 25GB, 주간 다운로드 최대 2회와 자원 제한을 적용한다. 12개 독립 코딩 문제 및 동일 세션 재개 시험을 통과해야 하며 기존 성공 사례의 회귀는 허용하지 않는다. 최소 11/12 통과, 동률이면 처리시간 20% 이상 단축, 정확도가 개선되면 최대 50%의 시간 증가까지 허용한다.

승격은 레지스트리의 정확한 digest 변경이며 서비스 재시작이나 작업 중 모델 교체가 아니다. 연속 추론 실패 3회 시 이전 모델로 롤백할 수 있다. 7일 안정화, 신규 모델 GPT 승인 3건, 실행/재개/상주 참조 없음 조건을 충족한 경우에만 소유권이 확인된 이전 태그를 제거한다. 우수한 후보가 없으면 유지한다. 실제 새 모델의 승격과 삭제는 아직 실환경에서 발생하지 않았다.

## 5. 범용 실행 및 배포

일반 빌드·테스트는 offline snapshot과 명시적인 argv/pipeline을 사용한다. pip/npm/Gradle/브라우저 런타임은 승인된 프로젝트별 준비 정책과 정확한 해시를 사용한다. Windows/iOS/Git/Docker host broker는 GPT가 승인된 범위에서 별도로 호출한다. 로컬 Codex worker에는 host shell, live checkout, credentials, broker 권한, 임의 네트워크를 노출하지 않는다.

Trusted-main 자동 배포는 로컬에서 한 번 검토 및 활성화하며, 이후 고정된 main의 정확한 descendant release를 확인하고 idle drain 후 배포한다. 검증 실패 시 이전 릴리스와 감사 증거를 보존한다. pinned 배포 권한 자체를 변경할 때는 별도 로컬 검토가 필요하다. `deployment.auto_status`의 deployment.status 및 `server_info`로 실제 성공을 판단한다.

## 6. 검증 및 한계

| 항목 | v0.11.28 확인 결과 |
| --- | --- |
| repository 회귀 테스트 | 220/220 |
| 설치 runtime 테스트 | 105/105 |
| 운영 배포 | succeeded, exit 0 |
| Native CLI 실제 코드 수정/세션 재개 | 통과 |
| 독립 테스트·GPT 후보 승인·stale 승인 거부 | 통과 |
| durable task.execute 및 2개 acceptance | 통과 (v0.11.27) |
| 취소·정리·원본 해시 복구 | 통과 |
| Native-only agent.start 배포 후 읽기 전용 검증 | 통과 |
| 신규 모델 실제 승격/삭제, 강제 context compaction stress | 미검증 |

Codex 데스크톱/클라우드/IDE/SDK 전체 동등성을 주장하지 않는다. 이전 실행 엔진의 소스는 운영 경로에서 제거했으며 과거 릴리스는 롤백 증거로 보존한다. 상세 검증은 [Codex migration](docs/CODEX_MIGRATION.md) 및 [Experiments](docs/EXPERIMENTS.md) 참조.

## 이전 릴리스 이력 (참고용)

아래는 이전 릴리스에서 제공하던 기능과 당시 운영 절차의 기록이다. 자체 Agent의 JSON action/patch/step budget, OpenAI inference provider 및 이전 모델 benchmark에 관한 설명은 현행 사용법이 아니다. 현행 API는 위의 v0.11.28 안내를 따른다.

## v0.10.0 Supervisor–Worker 운영

`supervisor.route`는 목표, 변경 범위, 명시적 위험 분류로 local / hybrid / supervisor 경로를 추천한다. 규칙 기반의 보수적 판단이며 모델의 능력을 완전히 예측하지는 않는다. `supervisor.submit`은 local일 때만 Agent를 시작한다. GPT가 직접 해결할 때는 기존 제한된 MCP 파일·빌드 도구를 사용한다.

| Capability | 용도 |
|---|---|
| supervisor.route / supervisor.submit | 난이도 분류 및 조건부 로컬 실행 |
| supervisor.inbox | 미해결 중단 작업 조회 |
| supervisor.handoff | 목표, 수정 해시, 관련 소스, 로그, 모델 지표 패키징 |
| supervisor.verify | 원래 수용 테스트 재실행 |
| supervisor.resolve | 원래 수용 테스트 성공과 GPT 검토 기록 |
| context.search | 식별자·텍스트 기반 코드 검색 및 선택적 로컬 임베딩 재순위 |
| context.memory | 이전 작업 결과 및 증거 조회 |
| model.runtime | Ollama 적재 모델·VRAM 및 NVIDIA GPU 사용률 |
| web.e2e | 격리된 앱에 대한 Playwright click/fill/assert |

중단 작업은 지속적 Agent 기록에 남는다. GPT는 inbox/handoff를 호출해 인수하고, 직접 수정 후 verify/resolve 또는 agent.resume을 사용할 수 있다. ChatGPT 세션으로의 자동 콜백은 제공하지 않는다. 로컬 임베딩 검색은 별도로 설치하고 설정한 embedding_model이 필요하며 전수 벡터 인덱스가 아닌 제한된 lexical 후보 재순위다. Subagent 배치는 읽기 전용이며 단일 모델 자원을 고려해 순차 실행한다. 브라우저 E2E에는 샌드박스에서 접근 가능한 Playwright와 Chromium이 필요하고, 브라우저 격리를 해제하지 않는다. 실제 환경 검증과 소스 회귀 테스트를 구분한다.

모델 벤치마크 v3는 기존 8문제에 이벤트 상태, 거래 중복 제거, 페이지 병합, 중첩 트랜잭션 4문제를 추가한다. 이는 프로젝트 도메인에서 추출한 합성 문제이며 실제 FIFA16·BudgeBook 전체 개발 성능을 대변하지 않는다.

## v0.11.0 Agent Reliability 통합 릴리스

- `agent.start` / `supervisor.submit`의 선택적 `required_outputs`는 쓰기 허용 범위 안의 필수 산출물을 정의한다. 파일이 실제로 없으면 완료 선언을 거부한다. 기존 독립 수용 테스트는 그대로 적용한다.
- 잘못된 JSON/스키마/출력 제한 응답은 실행하지 않고 고정된 오류 유형으로 최대 세 번 교정한다. 프로토콜 오류를 모델 서비스 장애로 간주해 자동 롤백하지 않는다. 실패 후 승인 파일 해시가 그대로인 반복 완료 시도는 차단한다. 오류 종류와 횟수는 report/handoff에서 조회한다.
- `context.pack`은 현재 코드 검색 결과와 과거 작업 증거를 제한된 분량으로 묶는다. 임베딩 재순위는 기존 로컬 설치 및 명시적 설정이 필요하다. 검색은 제한된 후보에 대한 재순위이며 전체 저장소 벡터 인덱스가 아니다.
- 읽기 전용 Subagent 결과를 영속 Agent 기록에 보존한다. 단일 GPU에서 순차 추론하며 독립 빌드/테스트 병렬 실행은 workflow DAG를 사용한다. 여러 모델의 GPU 동시 추론을 약속하지 않는다.
- `supervisor.metrics`는 실제 로컬 토큰, 실행 시간, 모델 호출, Supervisor 재개 및 해결 건수를 집계한다. ChatGPT 과금 토큰은 노출되지 않으므로 정확한 절감률은 null이다.
- 모델 탐색은 기본적으로 모델 파일 크기 13GB 이하 후보를 우선한다(완전 GPU 적재 보장 아님). 기존 12개 수용 기준은 낮추지 않고 실제 벤치마크 GPU 적재 비율과 decode 속도를 기록한다. 6시간 명시적 비교 제한과 다운로드 한도를 유지한다.
- `web.runtime_check`로 격리 환경의 브라우저 선행 조건을 확인한다. `web.e2e`는 실제 브라우저가 준비된 경우에만 검증 가능하다.

실제 운영 버전과 소스 릴리스를 구분한다. 이 릴리스의 NutriPilot 동일 과제 재실행, 임베딩 검색 및 브라우저 실검증, 다음 후보 평가, 원격 Git 반영은 배포·로컬 런타임 준비 후 별도로 확인한다. 별도 API 비용 없는 GPT 자동 콜백은 제공하지 않는다.

## v0.11.0 Windows / Git Remote Broker

기존 오프라인 Sandbox는 변경하지 않는다. GPT Supervisor 전용 capability로 Windows Desktop/Downloads의 등록된 폴더에서 파일 조회·해시 검사·소형 텍스트 읽기·새 파일 작성·IPA/ZIP 등 산출물 가져오기와 내보내기를 지원한다. 덮어쓰기·이동·삭제는 정확한 SHA256과 로컬 대화형 승인이 필요하다. GitHub는 등록된 기존 origin에 대한 branch head 조회 및 cache-only fetch를 지원한다. Pull은 승인된 exact commit을 clean worktree에 fast-forward-only로 반영하고, Push는 승인된 local branch/commit을 non-force 방식으로 반영하며 원격 ref를 확인한다. 충돌 해결 소스는 GPT가 수정하고 지정된 파일만 승인 후 stage한다. 기존 Clone CLI는 별도로 유지한다. 임의 Windows 프로그램 실행, 범용 host shell, 강제 push, 자동 merge/rebase는 제공하지 않는다. 등록되지 않은 경로와 저장소는 거부하고 Local Worker에는 Broker capability를 노출하지 않는다. 설정/사용 명령은 [SETUP](docs/SETUP.md)을 참고한다. 실환경 Windows/인증 테스트는 등록·배포 후 필요하다.

## v0.11.1 Host input bridge

`job.run_with_host_inputs` passes explicitly selected Windows files directly into an offline job as `/inputs/<label>`. Unlike `host.import`, it does not rely on project snapshot inclusion. Each file is hash checked while copied into job-private read-only staging, with up to eight files / 4 GiB total; the staging copies are removed after execution. No Windows folder mount, no worker access, no project source change. Use for large IPA/ZIP files and their sidecars. Select inputs again for each new job. See SETUP for the contract.

## v0.11.2 Trusted-main automatic deployment

After one explicit local opt-in, the independent deployment timer checks the exact GitHub repository ZeroOnePro/WSL-Dev-Harness main every 60 seconds, fetches immutable commit blobs, stages the verified manifest, waits for active work, runs preflight and regression tests, deploys and checks readiness. Pinned supervisor, installer, startup and dependency files require renewed local review. Failed releases are not automatically replayed. See SETUP. The feature is disabled until local activation; trusting main means trusting its writers to deploy runtime code.


### v0.11.3 — locally authorized iOS diagnostics and Gradle cache refresh

The stable capability interface adds device.ios.status, device.ios.syslog,
device.ios.crashes, gradle.cache.status, and gradle.cache.request. These do not
grant USB access, host shell, or external network to sandbox jobs or agents.

**iOS prerequisites (local operator):** Windows USB connection must be visible
to WSL (for example via locally approved usbipd-win attachment), with the
distro libimobiledevice tools and usbmuxd installed and the iPhone unlocked and
paired/trusted. Verify locally with `idevice_id -l`. Pairing and USB attachment
are not initiated by MCP. Register the exact local UDID and executable process
name for the project using the release's local-preflight.py:

```bash
python3 local-preflight.py --register-ios-device PROJECT UDID PROCESS
python3 local-preflight.py --revoke-ios-device PROJECT
```

MCP status returns only visibility/pairing state; syslog returns bounded
1–15 second process-filtered samples, not an indefinite stream. Crash retrieval
requires a tool supporting --filter and uses --keep; reports are limited to the
registered process. App logs and crash reports can themselves contain private
data: opt in only for your own test device and app. No other device operations,
app installation or interaction are provided. A successful mock regression
test does not prove a physical device is available.

**Gradle:** prepare/refresh the dependencies for the trusted project locally
using its compatible Gradle version and a dedicated Gradle user home; this
executes project build logic and is a local operator decision. The cache
request binds the exact project/runtime identities and expires in 24 hours.
After inspecting the request ID, stop Gradle writers and approve importing the
absolute modules-2 directory:

```bash
python3 local-preflight.py --approve-gradle-cache REQUEST_ID /absolute/gradle-home/caches/modules-2
```

Only regular cache files are copied into a bounded staging directory; lock
files and gc.properties are omitted. The previous cache is atomically exchanged
and retained in a hidden staging directory for local recovery. Existing bind
mounts retain the prior cache; new jobs see the new cache. No server restart is
needed. Cache import does not itself download dependencies, prove their
authenticity, or prove offline build success; use trusted caches, Gradle
dependency verification and an actual offline build. The operator must review
disk usage and remove obsolete backups only after jobs are idle. No network
access is added to ordinary jobs.

### FIFA Apple-session provider (v0.11.7)

Local operator only: `local-preflight.py --prepare-fifa-apple-provider` builds the pinned Cider revision with exact source patches disabling automatic certificate revocation, fixing the existing team, and enabling device registration for sign-only export. Rust/CMake/C++ and USB installer tools must be installed locally. Third-party dependencies require local trust; the upstream repository does not provide a lockfile at this revision. The build resolves a lockfile and prints its SHA. `--enable-fifa-apple-install` performs interactive login/2FA in an isolated private home and approves only the existing FIFA app and paired device. No Apple credential is accepted by MCP. The signer exports a signed IPA; the broker checks bundle ID, profile team, target device and expiry before USB upgrade. No uninstall, automatic revocation or automatic retry. `device.ios.install.refresh` uses the most recent successful exact source and requests renewal within 24 hours of expiry (or explicit force); it is an on-demand capability, not a timer. `--fifa-install-progress` reports persisted stage and real installer percentages. Physical Apple authentication, provider build, and on-device upgrade require local validation.

**v0.11.8:** the Cider setup rewrites three inaccessible PlumeImpactor dependency URLs to public upstream repositories, retaining the exact original commit objects and validating the pinned manifests. Cargo uses Git CLI fetching. No Apple authentication is attempted during compilation. Full Rust build remains a local-network verification step.

**v0.11.9:** interactive FIFA provider approvals read the controlling terminal, accept only the exact keyword (including complete terminal bracketed-paste wrappers), and allow three attempts. Cargo target outputs remain in a private local cache across failed approvals; source revision and dependency pins are still rechecked on every build, and the executable hash is rechecked after approval.


### v0.11.10 — verified runtime reuse and recovery

- Browser runtime detection recognizes Chromium already staged in an approved `PLAYWRIGHT_BROWSERS_PATH` runtime. `web.runtime_check` separately reports Python and Java Playwright prerequisites. `web.e2e` uses Python Playwright if installed; otherwise it can reuse one coherent, locally approved Java Playwright Gradle cache, including Gson and OpenTest4J. No download, arbitrary host mount, or disabled Chromium sandbox. Both adapters restrict navigation to the isolated loopback origin and block service workers.
- Agent observation compaction preserves the leading file identity and SHA256 as well as the tail; the guarded patch policy is unchanged.
- `workflow.retry(workflow_id)` explicitly starts a fresh sandbox DAG from a failed/interrupted workflow's original validated plan and records its parent. All steps rerun in fresh snapshots. No automatic replay on restart.
- For FIFA16, prefer the installed Windows **Sideloadly** workflow instead of Cider Apple authentication. `device.ios.sideloadly.prepare(project, path, expected_sha256)` checks only an exact exported FIFA IPA under the approved Desktop/HarnessOutputs root, including its SHA256 and IPA structure, and reports the approved USB device state. It does not install, sign, access Apple credentials, or automate the GUI. Use the existing account and bundle identity in Sideloadly and enable its vendor-managed automatic refresh for the installed app. A new IPA still requires a Sideloadly installation and independent device evidence. Existing explicitly locally authorized signing capabilities retain their prior behavior.
- Acceptance: 140 repository regression tests passed in the exact staged source. The exact candidate E2E runner passed fill, value assertion, click, text assertion and visibility assertion against a synthetic loopback fixture using BudgeBook's existing Java Playwright/Chromium runtime. No financial data or real provider session was used. Actual host reboot, aggregate cgroup quotas and an automatic ChatGPT session callback remain outside the verified scope.


### v0.11.11 — bounded resource policy and recovery evidence

- `resource.status` reports local cgroup v2 controller/user-manager prerequisites and opt-in state. Configure `job_resources` in the local config only after reviewing capacity: `{"enabled":true,"cpu_percent_per_weight":100,"memory_mib_per_weight":1536,"tasks_per_weight":256}`. Defaults are disabled, admission behavior unchanged. When enabled, fixed systemd user scopes apply aggregate CPU, memory and task limits to the bubblewrap command and descendants. The trusted launcher checks the actual cgroup controller values before starting bubblewrap, without shell interpretation or unbounded fallback. RuntimeMaxSec bounds scope lifetime, and the runner requests cleanup of its exact generated scope. This does not limit snapshot staging, model inference, or host brokers. Local activation and real kernel enforcement require acceptance on the target machine; a positive prerequisite probe is not proof of enforcement.
- `git.remote.drift(project,branch,expected_commit,paths)` compares up to 100 explicitly selected regular UTF-8 files against the exact cached remote Git tree, reports identical/different/local-only/remote-only/unverified status, and never modifies the source checkout or index. Dirty working trees still require reviewed local reconciliation before a fast-forward pull.
- `supervisor.pending(limit)` provides a bounded cross-project escalation index. It does not automatically call ChatGPT or grant new authority; a connected supervisor may consume the index and use the existing handoff/resume/verify operations.
- Restart reconciliation records a completed workflow as succeeded if all persisted step evidence is successful, instead of marking it interrupted. Incomplete or ambiguous submissions remain interrupted and are never silently replayed.
- `device.ios.sideloadly.installed(project)` reads only the registered FIFA app identity, version/build, and signing identity match from the paired device. It does not install or prove that an exact source IPA or a particular signer was used. Sideloadly's documented new-IPA update procedure remains an external user operation.
- Acceptance: 147 regression tests passed, including scope configuration, kernel-check gate, exact scope cleanup, real synthetic Git blob comparison, completed-workflow reconciliation, cross-project escalation and external app identity evidence. Real enabled cgroup execution, host reboot, exact binary attestation, and a ChatGPT automatic callback are not asserted.


### v0.11.12 — wireless FIFA diagnostics and Sideloadly handoff

Use `device.ios.sideloadly.prepare(project="fifa16",path=...,expected_sha256=...,transport="wifi")` to verify the exact IPA without USB enumeration; this is an external Sideloadly handoff, not a claim of automatic installation. Initially enable Wi-Fi sync in Windows iTunes while paired over USB, keep the same Apple account and bundle identity, and choose the Wi-Fi device in Sideloadly. Use `device.ios.lan.status` to check the exact locally registered device over network, and `device.ios.documents(...,transport="lan")` or `device.ios.syslog(...,transport="lan")` for bounded read-only network collection. No USB fallback, no app binary modifications, no generic IP scanning or pairing-record export. WSL network device discovery and pairing must actually work (Bonjour/mDNS and local host pairing); Windows Wi-Fi installation and LAN diagnostics readiness are independent. Official Sideloadly documentation: https://sideloadly.io/faq.html .

### Model agent execution budgets (v0.11.18)

- Direct `agent.start`, `agent.resume` and `supervisor.submit` default to 240 model decisions and 7,200 seconds. Explicit agent budgets (including `task.execute` with runner `agent`) accept up to 1,000 decisions and 86,400 seconds. Persistent task defaults remain unchanged for existing idempotency keys. Workflow/job timeouts and resource admission remain separate.
- The same task/agent ID, pinned model, original acceptance, exact write scope, changed hashes, job IDs and cumulative budget survive 60-decision checkpoints within a running process. Delegate model calls count toward the same budget. Checkpoint progress is available in `agent.report`; limits are reported by `server_info`.
- Repeated identical operations (including alternating reads and omitted versus zero offsets) are redirected and eventually escalated. Source-write tasks without new source progress for 120 steps are escalated; revisiting a previous file hash is not new progress.
- Bounded journal compaction preserves recent observations, progress and older evidence hashes without growing past the state cap. The prompt includes recent inspected-page metadata and reduces observation bytes under measured context pressure. No automatic increase of the locally configured model context or concurrency.
- Write permissions require canonical exact file paths with existing parents, never directory wildcards. Supervisor-reviewed `agent.resume` can explicitly correct an invalid write scope while preserving the original goal and acceptance. Process restarts mark active attempts interrupted; unconfirmed operations are not automatically replayed. Restart recovery still requires reviewed resume. No change to host approval, network, deployment or isolation boundaries.

### Agent recovery (v0.11.21)

Repeated source-page requests advance to the first uncovered page only after
revalidating the current file hash. Bounded recovery replans retain source
evidence and the original budget; stalled or invalid tasks still escalate.
Explicit implementation requests without exact write paths are routed to
supervisor scoping rather than wasting local-model calls. No new permissions,
provider access, or automatic GPT invocation are granted.

### Project runtime parity (v0.11.23)

Manifest-bound npm preparation automatically uses the locally registered project's Node/npm runtime, matching the sandbox. No project code, lifecycle scripts, inherited project environment, or new network permissions are introduced. Failures include fixed diagnostic codes without raw exception messages. Existing ready revision 3 bundles remain valid.

### Dependency preparation (v0.11.20)
Older npm bundles are repaired automatically only for previously approved exact manifest hashes. New npm bundles explicitly cache platform-native tarballs, verify SHA512 and test a clean offline installation. To opt in to future changed manifests for a configured project and directory, run locally:
```bash
cd ~/.local/share/wsl-dev-harness
.venv/bin/python server.py --enable-auto-dependencies BudgeBook npm frontend
```
Revoke with `--disable-auto-dependencies` and the same arguments. pip retains hash-pinned wheelhouse verification; Gradle retains its separate reviewed cache flow. No arbitrary host commands or package lifecycle scripts are enabled. Failed automatic requests remain inspectable and can be retried by explicit local approval. Use dependency.request, dependency.status and dependency.run for offline preparation and execution.

Dependency preparation runs from the deployed server.py runtime, not a separate checkout-only helper. Revision 3 supersedes failed revision 2 automatic requests.

### Dependency retry (v0.11.22)
Identical failed or interrupted requests create a new request ID with retry lineage; active and ready requests remain deduplicated. Three failures per exact manifest and current bundle revision require local review. Automatic preparation still requires a configured local scope or an older ready npm bundle with identical manifest hashes. No failed record is deleted.


## Private binary attachment inbox (0.11.30)

The existing authenticated MCP connection exposes five typed capabilities through
`invoke_capability`; no extra listener, host shell, credential, or tool-catalog
refresh is needed.

| Capability | Arguments |
|---|---|
| `file.upload.begin` | project, filename, size (bytes), sha256 (lowercase hex) |
| `file.upload.chunk` | project, upload_id, offset (decoded byte offset), data_base64 |
| `file.upload.status` | project, upload_id |
| `file.upload.complete` | project, upload_id |
| `file.upload.abort` | project, upload_id (incomplete sessions only) |

A client that can read the original file bytes hashes them, reserves a session,
sends up to 192 KiB of decoded data per chunk in order, and verifies the complete
receipt. A lost chunk response can be retried at the same offset with identical
data; status gives the committed offset. Each file is limited to 32 MiB, the
inbox to 256 MiB reserved bytes and 64 sessions across projects. Incomplete
sessions older than 24 hours are reclaimed at the next reservation. Completed
files remain until removed locally. Filenames must be ASCII safe basenames with
a permitted data-file extension. The inbox is under
`$DEV_HARNESS_STATE/attachments/<project>/<upload_id>/file-<filename>`
(default state: `~/.local/state/wsl-dev-harness`). Directories are private,
files mode 0600, and completion checks length and SHA-256 before publishing.
Files are not placed in source trees, Git commits, or sandbox snapshots, and
the receiver never interprets or executes the uploaded data. Application-specific
import requires a separately scoped consumer. The sender must supply actual
bytes: an opaque attachment ID or file path from a different machine is not
sufficient. This receiver does not add a ChatGPT-side attachment-byte exporter.
