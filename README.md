# WSL Dev Harness

**GPT Supervisor + Local Coding Worker + Isolated Development Runtime**

ChatGPT에서 개발 목표와 수용 조건을 전달하면 WSL의 로컬 코딩 모델이 소스 분석, 제한된 수정, 빌드, 테스트 및 실패 분석을 반복한다. GPT는 설계와 어려운 문제에 대한 판단, 최종 리뷰를 담당한다. MCP는 개발 환경에 연결되는 안정적인 인터페이스이며, 자체 모델 추론은 선택 사항이다.

> v0.11.11 소스 기준. 실제 배포 버전은 server_info로 확인한다. Codex와의 동등 성능, 로컬 모델 실기기 벤치마크 및 브라우저 상호작용 E2E는 아직 별도 검증 대상이다.

## 1. 시스템 구조

![WSL Dev Harness 시스템 아키텍처](docs/architecture.svg)

[Mermaid 원본](docs/architecture.mmd) · 원본 변경 후 `node docs/render-architecture.mjs`로 SVG를 갱신할 수 있다. `node docs/render-architecture.mjs --check`로 일치 여부를 검증한다.

| 계층 | 책임 |
| --- | --- |
| Supervisor (ChatGPT) | 요구사항, 설계, 근본 원인 가설, 허용 수정 경로, 독립 수용 테스트, 최종 리뷰 |
| Local Worker | Ollama의 검증된 활성 모델 또는 명시적으로 설정한 OpenAI API, 한 번에 하나의 모델 실행 |
| Agent Loop | 도구 결정, 소스 부분 읽기, 수정, 실행 결과 관찰, 실패 후 재시도, 영속화, 중단 |
| Runtime | Bubblewrap 격리, 프로젝트 스냅샷, 언어 감지, 병렬 작업, 의존성 준비 요청 |
| Stable MCP | 기존 도구를 유지하고 capability_catalog / invoke_capability로 신규 기능 제공 |
| Operator | 모델 설치, 프로젝트 허용, 네트워크 의존성 및 Docker 승인, 정확한 릴리스 배포 |

## 2. 요구 환경

- WSL 2 Ubuntu 또는 Linux, Python 3.11+, Git, bubblewrap.
- Ollama는 WSL 내부에서 loopback으로 실행하는 구성을 기본으로 한다. Ollama를 Windows에서 실행하는 구성은 본 릴리스의 고정 loopback 연결에서 별도로 검증하지 않았다.
- 권장 후보: Qwen3.6-35B-A3B coding, Q4_K_M. 공식 Ollama 패키지는 약 23GB이므로 16GB VRAM에서는 CPU/RAM 오프로딩이 필요하다. 32GB 시스템 RAM에서도 WSL 메모리 한도와 동시 빌드 부하에 따라 메모리 부족이 발생할 수 있다.
- 초기 context 8192, inference 동시 실행 1개, 빌드 동시 실행은 별도의 worker admission 정책으로 제한한다. 16K 이상은 실측 후 적용한다.
- 모델 후보 및 실행 속도는 [Ollama 모델 목록](https://ollama.com/library/qwen3.6/tags) 참고. 로컬 모델은 추가 모델 API 요금이 없지만 전력과 메모리 비용이 있다.

## 3. 최초 설치

```bash
sudo apt update
sudo apt install -y python3-venv git bubblewrap
git clone https://github.com/ZeroOnePro/WSL-Dev-Harness.git ~/workspace/WSL-Dev-Harness
cd ~/workspace/WSL-Dev-Harness
bash install.sh
python3 configure.py --workspace ~/workspace --project MyProject --worker-limit 6
```

기존 구성에서는 configure.py --replace를 사용하지 말고 현재 config.json을 보존한다. 기존 프로젝트는 운영자가 등록하고, 새로운 빈 프로젝트는 workspace.create로 생성할 수 있다.

공식 OpenAI Secure MCP Tunnel 설치와 인증은 [Setup](docs/SETUP.md)을 따른다. Tunnel 인증 키와 모델 추론 API 키는 서로 다른 자격 증명이다. 로컬 모델 모드에는 모델 API 키가 필요 없다.

```bash
~/.local/share/wsl-dev-harness/start-server.sh
# 별도 터미널
~/.local/share/wsl-dev-harness/start-tunnel.sh
```

ChatGPT에서 MCP 플러그인을 연결하고 server_info, list_projects, capability_catalog를 호출해 확인한다.

## 4. 로컬 모델 설치 및 활성화

WSL에서 [Ollama Linux 설치 안내](https://docs.ollama.com/linux)에 따라 설치한다. 공식 배포 명령을 실행하기 전에 출처와 스크립트를 검토한다.

```bash
nvidia-smi
ollama --version
ollama pull qwen3.6:35b-a3b-coding-mtp-q4_K_M
ollama list
```

모델 다운로드는 운영자가 로컬에서 수행한다. Ollama는 127.0.0.1:11434에만 바인딩하고 클라우드 기능을 비활성화한다. systemd로 Ollama가 실행 중이면 해당 서비스의 환경을 설정한다.

```bash
sudo systemctl edit ollama
```

```ini
[Service]
Environment="OLLAMA_HOST=127.0.0.1:11434"
Environment="OLLAMA_NO_CLOUD=1"
Environment="OLLAMA_NUM_PARALLEL=1"
```

```bash
sudo systemctl daemon-reload
sudo systemctl restart ollama
curl -fsS http://127.0.0.1:11434/api/tags
ollama ps
```

systemd가 없다면 기존 Ollama 인스턴스를 종료한 후 같은 환경 변수를 지정해 ollama serve를 실행한다. 외부 네트워크에 Ollama 포트를 공개하지 않는다.

### 프로젝트별 설정

~/.config/wsl-dev-harness/config.json의 기존 키는 그대로 유지하고 아래 model_agent 객체만 추가한다. projects에는 실제 등록된 프로젝트 중 소스 분석/전송 및 자동 수정을 승인한 프로젝트만 나열한다.

```json
{
  "model_agent": {
    "enabled": true,
    "provider": "ollama",
    "model": "qwen3.6:35b-a3b-coding-mtp-q4_K_M",
    "num_ctx": 8192,
    "num_gpu": -1,
    "num_thread": 4,
    "projects": ["MyProject"],
    "allow_source_writes": true,
    "auto_update": {
      "enabled": true,
      "auto_promote": true,
      "interval_hours": 24,
      "max_model_gb": 24,
      "reserve_disk_gb": 25,
      "max_downloads_per_week": 2,
      "store_path": "/usr/share/ollama"
    }
  }
}
```

위 JSON은 전체 설정 교체용 파일이 아니라 추가할 필드의 예시다. [config.example.json](config.example.json)의 초기값은 모델 및 소스 수정이 비활성화되어 있다. provider를 openai로 바꿀 수 있으나 그 경우 OPENAI_API_KEY를 로컬 서비스 환경에 별도로 설정해야 하며 소스 일부가 API로 전송되고 API 과금이 발생한다. 자동 클라우드 fallback은 없다.

Ollama의 `num_gpu: -1`은 가용 VRAM 기준 자동 레이어 배치이며, CPU/GPU 연산 사용률의 고정 비율이 아니다. `num_thread: 4`는 CPU 추론 스레드 수로서 기존 설정에 키가 없는 경우에도 최대 4를 기본값으로 사용한다. `model.runtime`에서 요청 옵션과 로드된 모델의 메모리 상주 비율을 확인한다. 추론 성능과 실제 CPU 사용률은 별도 실측이 필요하다. Flash Attention 및 KV cache 양자화는 Ollama 서비스의 별도 운영 설정이며 자동 변경하지 않는다.

자동 모델 관리는 명시적으로 활성화한 경우에만 실행된다. `store_path`는 실제 Ollama 모델 저장소가 위치한 파일시스템의 접근 가능한 디렉터리로 맞춘다. 설정 변경 후 승인된 배포/서비스 재시작으로 반영한다. server_info의 independent_model_agent는 설정 가능 여부이며 실제 모델 연결 성공 증거가 아니다. 아래 실제 Agent 작업을 실행해야 한다.

## 5. 개발 실행

ChatGPT의 Supervisor가 작업을 분해하고 독립적인 수용 테스트 및 필요한 수정 파일 경로를 지정한다. 기존 44개 MCP 도구 이름과 contract_version 1을 유지하며 신규 기능은 invoke_capability에 추가된다.

```json
{
  "name": "agent.start",
  "arguments": {
    "project": "MyProject",
    "goal": "Fix the off-by-one error in app.py. Preserve existing behavior.",
    "write_paths": ["app.py"],
    "acceptance": [["python3", "-m", "unittest", "-v"]],
    "max_steps": 24,
    "timeout_seconds": 900
  }
}
```

write_paths는 Supervisor가 승인한 정확한 상대 파일 경로다. 생략하면 읽기/실행만 가능하다. 기존 파일은 SHA256과 유일한 기존 텍스트가 일치하는 patch로만 수정하고, 새 파일만 file.write/NEW를 사용한다. 모델은 운영 소스를 직접 수정하므로 변경은 자동 격리 브랜치가 아니다. 기존 작업과 충돌하지 않도록 사전 diff를 검토하고 테스트 자체를 수정 허용 경로에 넣지 않는다. 원치 않는 변경을 방지하려면 전용 작업 브랜치를 사용한다.

| Capability | 용도 |
| --- | --- |
| agent.start | 개발 명세 및 수용 테스트로 모델 루프 시작 |
| agent.report | 상태, 변경 전후 SHA256, Job ID, 토큰 사용량, 최근 증거만 조회 |
| agent.status | 필요할 때만 상세 기록 조회 |
| agent.cancel | 실행 중단 및 소유한 sandbox job 취소 |
| agent.resume | 실패/중단 이후 Supervisor의 수정 지시를 전달해 새 작업 시작 |
| model.status | 모델 자동 탐색·벤치마크·활성/이전 모델·교체 상태 조회 |
| model.evaluate | 공식 로컬 모델 태그 하나를 즉시 비교 평가 (6시간당 1회, 기존 자동 승격 기준 적용) |
| model.rollback | 활성 작업이 없을 때 이전에 검증된 모델로 복귀 |
| runtime.prepare | 기술 스택 탐지 및 정확한 의존성/Docker 승인 요청 |
| workflow.start | 모델이 필요 없는 결정론적 명령 DAG |

성공은 로컬 모델이 finish를 반환하는 것만으로 성립하지 않는다. Supervisor가 지정한 acceptance 명령이 성공해야 succeeded로 표시된다. 실패한 수용 테스트는 최대 3회까지 관찰하고, 반복 동일 작업·예산 소진·명시적 차단이면 blocked 상태로 종료한다. ChatGPT는 agent.report를 확인해 필요한 소스와 diff만 조회하고 새 지시를 agent.resume으로 전달한다. GPT를 서버가 자동 호출하는 기능이나 채팅을 자동 재개하는 기능은 없다. 최종 리뷰 및 커밋은 별도 작업이다.

## 6. 토큰 최적화

- Ollama JSON Schema로 action/name/arguments/summary 응답 구조를 제한하고, 서버에서 정확한 도구명 및 인수 형식을 검증한다. 내부 소스 조회 도구는 file.read, 부분 수정은 patch이다.
- 반복되는 JSON Schema wrapper 대신 압축된 도구 시그니처를 프롬프트에 포함한다. 도구 목록의 직렬화 크기는 회귀 테스트로 검사한다.
- 전체 로그 대신 오류/실패/예외 중심의 요약과 원본 Job ID 보존.
- 제한된 최근 관찰, 변경 해시, 작업 목표 및 수용 조건으로 모델 컨텍스트 구성.
- 모델별 실제 input/output token 수, 요청 바이트, 모델 호출 시간 및 Ollama load/prefill/decode 시간을 기록; 컨텍스트 제한은 보수적인 바이트 추정이며 정밀 토크나이저가 아니다.
- Supervisor는 agent.report를 기본 사용하고 필요 시 원본 소스, 로그, diff를 조회한다.
- 독립적인 읽기 전용 subagent는 별도 컨텍스트에서 최대 2회 위임한다. 모델 실행은 직렬화한다.
- 프롬프트 캐시의 실제 hit ratio, 임베딩 기반 semantic search, 작업 유형별 모델 라우팅은 현재 구현되지 않았다.

## 7. 범용 런타임과 보안

- project_profile은 Python, JS, Rust, Go, JVM, CMake/Make 등 manifest를 탐지한다. 실행은 offline snapshot에서 한다.
- dependency.request는 exact lockfile hash를 바인딩하며 pip/npm 패키지 준비에는 운영자의 네트워크 승인이 필요하다. 승인된 번들은 dependency.run으로 offline 설치한다.
- Docker 빌드는 exact Dockerfile/context를 검토하고 로컬에서 별도로 승인한다. Docker socket은 sandbox에 노출하지 않는다.
- web.check는 격리된 loopback HTTP 및 선택적 Chromium DOM 검증이다. Playwright 등 실제 사용자 상호작용 E2E는 적절한 runtime/browser 의존성 준비와 명시적 테스트 명령이 필요하다.
- Agent는 프로젝트 범위, 정확한 쓰기 경로, 자기 Job ID, 제한된 capability로 제약된다. 배포, 임의 호스트 실행, 타 프로젝트, 자기 Harness 소스 수정은 Agent에서 허용하지 않는다.
- 파일명 기반 비밀 필터는 완전하지 않다. 비밀이 포함된 프로젝트는 허용하지 말고, 모델 설정 및 자격증명은 소스 저장소에 저장하지 않는다.
- 취소/시간 예산은 모델 HTTP 호출이 반환된 후 관찰될 수 있다. 서버 재시작 시 미완료 작업은 interrupted로 기록하고 임의 재실행하지 않는다.
- [Architecture](docs/ARCHITECTURE.md) · [Security](docs/SECURITY.md) · [AGENTS.md](AGENTS.md)

## 8. 테스트, 배포, 원격 검증

소스 검증:

```bash
cd ~/workspace/WSL-Dev-Harness
~/.local/share/wsl-dev-harness/.venv/bin/python -m unittest -v
python3 deployment-supervisor.py --plan
```

릴리스 파일 목록 및 해시를 직접 검토한다. 설치된 supervisor는 독립적인 로컬 운영자가 승인한 정확한 릴리스만 배포한다. 변경하지 않은 기존 사용자의 작업 파일도 diff를 확인한다.

```bash
# REVIEWED_SHA256을 검토한 실제 release id로 교체
python3 deployment-supervisor.py --approve-and-enqueue REVIEWED_SHA256
```

Supervisor가 설치되지 않았다면 [Setup](docs/SETUP.md)의 설치 절차를 따른다. 기존 설치에서 배포 실패 시 이전 릴리스 복구/프로브를 수행한다. ChatGPT에서 deployment.status를 조회하고 server_info가 0.11.0인지 확인한다. 기존 capability_catalog / invoke_capability의 MCP 도구 스키마가 유지되므로 신규 capability 이름은 catalog에서 재발견한다.

```bash
~/.local/share/wsl-dev-harness/.venv/bin/python smoke-mcp.py
~/.local/share/wsl-dev-harness/.venv/bin/python smoke-universal.py
```

검증 단계는 구분한다: 소스 단위/회귀 테스트 → 로컬 MCP protocol → 실제 배포 → ChatGPT 원격 호출 → 실제 Qwen 모델이 작은 프로젝트에서 수정/테스트/리뷰를 완료하는 실험. mock 모델 테스트 성공은 실제 모델 성능을 증명하지 않는다.

## 9. 자동 모델 탐색 및 안전한 교체 (v0.9.0)

`auto_update.enabled`와 `auto_update.auto_promote`를 모두 true로 설정하면 운영자가 허용한 정책에 따라 자동 교체한다. 기본 예제 설정은 둘 다 false로 두어 자동 네트워크 다운로드에 명시적인 동의를 요구한다. Qwen은 최초 기준 모델이며, 영구 고정 모델이 아니다.

- 공식 Ollama 라이브러리의 coding/agentic 검색 결과에서 새로운 로컬 모델 태그를 주기적으로 탐색한다. 서드파티 네임스페이스, 원격·클라우드·MLX 전용 태그는 제외한다.
- 레지스트리 manifest의 크기·SHA256, 실제 설치 digest, 남은 디스크와 가용 RAM/VRAM을 확인한다. 기본 정책은 모델 최대 24GB, 디스크 여유 25GB, 7일간 신규 다운로드 2회, 24시간 간격이다.
- 기존 모델과 후보를 동일한 컨텍스트 및 12개 코딩 회귀 문제에서 실측한다. 후보가 기존 모델이 성공한 모든 문제를 통과하고 11/12 이상이어야 한다. 추가 문제를 해결하면 최대 50% 느려지는 범위에서 승인하며, 정확도가 같다면 시간 또는 토큰 사용량이 20% 이상 감소하고 나머지 지표가 악화되지 않아야 한다.
- 모델 결과의 JSON patch 계약과 실제 실행 결과를 모두 검증한다. 생성 코드 실행은 프로젝트·자격증명·네트워크 없는 별도 Bubblewrap 샌드박스로 격리한다.
- `model.status`는 탐색 후보 수 및 제외 사유(같은 모델, manifest 오류, 자원 부족, 기존 태그 충돌, 다운로드 예산 등)를 보고한다.
- 기준을 통과한 모델만 영속 레지스트리에서 원자적으로 활성화한다. 새 Agent 시작 시 모델명과 digest를 고정하며 기존 작업을 강제로 교체하지 않는다. 유지보수 중에는 새 Agent 시작을 일시 제한한다.
- 검증 실패, 리소스 부족, 탐색 실패 또는 신규 후보 없음이면 현재 활성 모델을 유지한다. 승격한 모델에서 연속 3회 추론 오류가 발생하면 이전 digest가 일치하는 모델로 자동 복귀한다. 이전 모델은 자동 삭제하지 않는다.
- `model.status`와 `model.rollback`은 안정적인 MCP capability 계약을 사용한다. 직접 상태 파일을 수정하지 않는다. 자동 교체를 중지하려면 auto_update.enabled를 false로 설정하고 서비스를 재시작한다. 이후 구성에 명시된 기준 모델을 사용한다.

이 평가는 합성 코딩 테스트 기반의 최소 품질 게이트다. 실제 프로젝트에서의 종합 성능 또는 Codex 동등성을 보장하지 않는다. 공식 검색 페이지와 레지스트리 형식, Ollama API 변경 시 안전하게 기존 모델을 유지한다. 실제 인터넷·GPU·모델 다운로드 및 자동 교체는 배포 후 확인한다.

## 10. 성능 평가와 트러블슈팅

동일한 고정 이슈와 수정 허용 경로·수용 테스트로 모델별 성공률, 회귀, 실행 시간, 로컬 토큰, GPT 개입 횟수 및 리뷰에 필요한 입력량을 기록한다. Qwen3.6 35B가 RAM 부족 또는 과도한 지연을 보이면 context를 줄이고 동시 빌드를 제한한다. 더 작은 모델은 같은 acceptance suite를 통과할 때만 교체한다. 실패한 코드를 자동 반영했다고 성공 처리하지 않는다.

- Ollama 연결 실패: WSL 내부 curl /api/tags와 ollama ps 확인.
- GPU 오프로딩: nvidia-smi, ollama ps, free -h로 VRAM/RAM 측정.
- Dependency approval: 해당 요청 ID를 검토 후 python3 local-preflight.py --approve-dependency-request REQUEST_ID 실행.
- 원격 버전 불일치: 배포 상태/서비스 로그를 확인하고 필요하면 ChatGPT 도구 재발견.
- 권한/해시 불일치: supervisor write scope 및 현재 소스 SHA256을 다시 확인. 방어 코드를 추가하거나 검증을 생략하지 않는다.

### v0.9.0 실제 통합 실험 (2026-11-28)

RTX 5080 / WSL에서 Qwen3.6 35B를 실제 호출했다. 첫 단일 파일 작업과 두 파일 작업은 각각 잘못된 도구 이름과 JSON action envelope 때문에 중단되었고, Supervisor가 정확한 프로토콜을 지정하여 재개한 뒤 각각 7.27초와 14.97초에 수용 테스트를 통과했다. 두 파일 과제의 해결 코드는 Worker가 직접 작성했다. 실제 모델 탐색은 신규 적격 후보 없음으로 종료하여 Qwen을 유지했다. 전체 실험 ID 및 수치는 [EXPERIMENTS](docs/EXPERIMENTS.md)에 기록했다.

v0.9.1 소스는 이 실측 실패를 근거로 file.read 명칭 정리, 응답 JSON Schema 제약, 압축 도구 시그니처 및 추론 시간 계측을 추가했다. 소스 회귀 테스트와 실제 배포/모델 검증은 구분한다. 성능 진단은 모든 Agent 및 유지보수가 중지된 상태에서 로컬 WSL에서 `python3 model-diagnostics.py --benchmark`로 수행한다. 기본 `python3 model-diagnostics.py`는 로드 없이 설치 및 자원 상태만 조회한다. 자동 다운로드/모델 교체/설정 변경을 수행하지 않는 별도 진단 도구다.

### 즉시 모델 비교 (v0.9.2)

정기 탐색까지 기다리지 않고 `invoke_capability(name="model.evaluate", arguments={"candidate":"qwen3.8:27b-q4_K_M"})`로 후보 하나를 지정할 수 있다. 로컬 자동 모델 관리가 활성화되어 있고 Agent/빌드/배포가 유휴 상태여야 한다. 별도의 6시간 요청 제한, 기존 주간 다운로드 한도, 모델 용량 및 자원 검사, manifest digest 검증과 동일한 벤치마크 승격 조건을 모두 적용한다. 기존 모델을 강제로 변경하는 명령은 아니다. `model.status`로 진행 단계와 최종 판정을 조회한다. 후보 성능이 낮거나 검증 오류가 발생하면 기존 모델을 유지한다.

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

### Reconnectable host-operation execution

All projects can use the same capability contract; no project names or shell
commands are embedded in the broker. Before mutating a service, call
`host.operation.readiness(project, operations)` for the entire operation
checklist. A ready entry has a recipe fingerprint and an existing local
`once` approval. A missing or changed entry is not permission to execute.

Submit using `host.operation.submit(project, operation, request_key, expected_fingerprint)`.
A non-secret stable request key identifies one logical attempt and reconnects
to the same receipt even if a tool response was lost. It does not retry a
failed or interrupted mutation. Use `host.operation.history(project, operation, limit)`
and the existing status/log capabilities to retrieve evidence; use a new key
only for an explicitly intended, safe retry. Existing callers without a key
retain their previous submission behavior.

These changes do not grant new host permissions or allow running mutable
project code on the host. A local operator's existing authorization policy
still determines which actions can run without further input. An exit code
alone is not proof of deployment or successful data collection.
