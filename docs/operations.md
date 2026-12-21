# Ubuntu 24.04 VM 두 대로 이전하기

배포 대상은 새 x86-64 Ubuntu 24.04 LTS VM 두 대다. 웹 VM은 PostgreSQL 16과 웹·채점 API를 실행하고
채점 VM은 Isolate와 워커 한 개를 실행한다. 두 역할을 동일 운영 VM에 설치하지 않는다.
기존 AWS VM의 체크아웃과 디스크는 복구용으로 유지한다. 그 서버에서 이 버전을 pull하지 않는다.

## 1. 접속 경로와 데이터 준비

- 같은 VPC에 두 VM을 만들고 웹 VM의 사설 IPv4를 고정한다. 예시 주소는 웹 10.10.0.10, 채점 10.10.0.11이다.
- 웹 VM의 9443/tcp는 채점 VM에서만 접근하도록 허용한다. VPC 기본 내부 전체 허용 규칙도 함께 점검한다.
  5432와 8000은 외부에 개방하지 않는다. 공개 웹은 도메인 설정 시점에 80과 443만 허용한다.
- 채점 VM은 관리용 SSH를 제외한 수신 포트를 열 필요가 없다. 두 VM 모두 설치 시 패키지 저장소와
  GitHub에 접속할 수 있어야 한다. 서비스 계정에는 불필요한 클라우드 권한을 부여하지 않는다.
- 기존 관리자 화면에서 내려받은 전체 ZIP을 웹 VM에 비공개로 전송한다. 기존 VM의 명령줄 백업 폴더와
  형식이 다르다. 이전 .env, 공개 저장소의 예제 문제, DB 덤프 폴더를 ZIP 대신 사용하지 않는다.
  최종 백업 이후 원본에 새 제출이 들어갔다면 먼저 쓰기를 멈추고 최신 ZIP을 다시 확보한다.

두 VM에서 같은 버전을 받는다. 첫 VM에서 출력된 Git 커밋을 두 번째 VM에서도 확인한다.

```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/32250957/Online-Judge.git
cd Online-Judge
git rev-parse HEAD
```

## 2. 웹 VM 설치와 기존 관리자 ZIP 복원

아래 예시의 사설 IP, 도메인, ZIP 경로를 실제 값으로 바꾼다. 도메인이 아직 없다면 설치 명령의 마지막
도메인 인자를 빼고 시작할 수 있다. 이 경우 공개 프록시는 설정되지 않는다.

```bash
sudo bash deploy/install.sh web 10.10.0.10 oj.example.org
sudo oj import "$HOME/online_judge_backup.zip"
sudo oj check
sudo oj start
curl -fsS http://127.0.0.1:8000/login >/dev/null
```

- 설치 스크립트는 ojweb OS 계정과 로컬 DB 역할, ojdb, Python 가상환경, systemd 서비스,
  임의 세션 키 및 사설 API 인증서를 준비한다. 웹과 API는 가져오기가 끝난 후에 시작한다.
- 데이터는 /var/lib/oj/web 아래에 저장하며 기존 사용자와 관리자 로그인 정보를 유지한다.
  사용자·문제·제출 또는 운영 파일이 이미 있으면 가져오기를 거절한다. 한 번 성공했다면 반복하지 않는다.
  오류가 발생하면 출력과 데이터를 확인하고 원본을 보관한다. 복원 후 점검 실패가 자동 롤백을 뜻하지는 않는다.
- 설치 시 등록한 도메인으로 DNS를 전환하고 공개 TLS 인증서를 설치한다. 예를 들어 Certbot을 쓴다면
  `sudo apt-get install -y python3-certbot-nginx` 후 `sudo certbot --nginx -d oj.example.org --redirect`를 실행한다.
  인증서 발급 전에 도메인의 DNS 및 80/443 접근 경로를 확인한다. 기본 쿠키는 HTTPS 전용이다.
  공개 인증서와 내부 API 인증서를 구분한다. 로그인은 공개 TLS 설정 이후에 시험한다.

## 3. 채점 VM 등록

웹 VM에서 다음 명령으로 등록 파일 한 개만 꺼낸다. 파일에는 사설 API 주소, 인증서와 작업용 토큰이 있다.
개인 키, 세션 키, DB 주소, 전체 백업은 채점 VM에 보내지 않는다. 등록 파일의 내용을 터미널이나 채팅에
출력하지 않는다. 전송에는 인증된 SSH 파일 전송 등을 이용한다.

```bash
sudo install -m 600 -o "$(id -un)" /etc/oj/worker-join.json "$HOME/worker-join.json"
```

채점 VM으로 파일을 옮긴 후 해당 VM의 저장소 루트에서 실행한다.

```bash
chmod 600 "$HOME/worker-join.json"
sudo bash deploy/install.sh judge "$HOME/worker-join.json"
sudo oj start
sudo oj status
sudo journalctl -u oj-judge -n 30 --no-pager
```

- 등록 후 두 VM의 홈과 중간 전송 위치에 남은 등록 파일 사본을 제거한다. 원본은 웹 VM의 /etc/oj에만 보관한다.
- 설치 스크립트는 고정한 IOI Isolate 버전을 빌드하고 샌드박스 UID/GID 60000~60099를 예약한다.
  다른 계정에 쓰이지 않는 전용 VM이 필요하다. 박스 저장 공간은 384 MiB tmpfs로 제한한다.
- 웹에서 관리자 → 채점 워커의 최근 응답, 기존 문제 수와 공개 여부, 이미지·해설, 기존 제출을 확인한다.
  네 언어로 정답과 오답을 제출하고 재채점, 채점 서버 중지 중 대기와 재시작 후 처리를 확인한다.
  판정과 자료를 대조한 후에만 이전 서버 정리를 검토한다.

## 4. 관리

| 명령 | 용도 |
| --- | --- |
| sudo oj status | 현재 VM 서비스 상태 |
| sudo oj start | 부팅 시 자동 시작 등록과 기동 |
| sudo oj stop | 현재 VM 서비스 중지. 다음 부팅 시 자동 시작 설정은 유지 |
| sudo oj restart | 현재 VM 서비스 재시작 |
| sudo oj logs | 웹 또는 워커 로그. 내부 API는 sudo journalctl -u oj-api |
| sudo oj check | 웹 VM에서 DB 구조, 문제 파일과 연결 상태 점검 |
| sudo oj backup | 웹 VM에서 웹·API를 잠시 중지하고 DB 및 운영 파일 백업 후 원래 실행 중이던 서비스 재시작 |
| sudo oj verify /var/lib/oj/web/backups/폴더명 | 체크섬과 파일 목록 확인 |

백업은 큐가 비었을 때 진행한다. /var/lib/oj/web/backups 아래에 database.dump, problems, uploads,
manifest.json이 생성된다. 공개 저장소에 올리지 말고 암호화한 외부 저장소에도 보관한다.
/etc/oj 설정은 별도로 안전하게 백업한다. 새 덤프를 복원하는 연습은 별도 빈 PostgreSQL 16 DB에서
`pg_restore --exit-on-error --no-owner -d 복구용DB database.dump`로 진행하고 같은 시점의 두 폴더를
대조한다. 이 폴더는 관리자 ZIP 가져오기 명령의 입력이 아니다. 이전 버전의 SSH 백업은 원본
`.env`를 포함하므로 관리자 ZIP과 마찬가지로 비공개로 보관한다.

서비스 업데이트 시에는 제출을 일시 중지하고 큐가 빈 것을 확인한다. 채점 VM에서 먼저
`sudo oj stop`, 웹 VM에서 `sudo oj backup`과 `sudo oj stop`을 실행한다. 두 체크아웃을 같은 검증된
버전으로 갱신한 후 기존 설치 명령을 같은 인자로 다시 실행한다. 채점 VM은 웹 VM에서 보관한
등록 파일을 다시 받아 사용한다. 기존 DB의 관리자 ZIP 가져오기는 생략한다. 웹을 먼저 시작한 후
워커를 시작하고 판정을 확인한다. 업데이트 실패 시 두 서버의 프로그램 버전을 함께 되돌린다.
DB 변경을 동반한 경우에는 별도 복구 환경에서 백업과 호환성을 확인한다.

사설 TLS 인증서는 설치일로부터 365일 동안 유효하다. `sudo openssl x509 -enddate -noout -in /etc/oj/api.crt`로
확인하고 만료 전 또는 사설 IP 변경 시 재발급한다. 두 서버를 멈추고 /etc/oj를 비공개 백업한 뒤
웹의 api.env, api.crt, api.key, worker-join.json을 별도 보호 디렉터리로 옮긴다. 웹 설치를 다시 실행하고
새 등록 파일로 워커를 다시 등록한다. 인증서 검증을 끄지 않는다.

## 5. 운영 중인 웹 VM에 백업과 워커 표시 패치 적용

서버 분리 버전(1fd1a6c 또는 c525e3f)에서 이 패치로 올릴 때만 사용하는 절차다.
현재 설치된 웹과 API가 정상이고 큐가 비었을 때, 새 제출과 파일 수정이 없는 시간에 진행한다.
웹 VM에서 검증한 이 패치의 커밋을 체크아웃한 다음 저장소 루트에서 실행한다.

```bash
sudo bash deploy/update-web-ops.sh --enable-daily
```

이 명령은 기존 코드와 유닛을 /root/oj-ops-rollback-* 아래에 보관하고 변경된 파일만 교체한다.
웹 프로세스만 한 번 재시작한다. 로그인 페이지가 응답하지 않으면 이전 코드로 복귀한다.
PostgreSQL, API, 채점 워커, HTTPS 설정과 사용자 데이터는 재설치하지 않는다.
기존 관리자 ZIP 가져오기를 반복하지 않는다. 두 역할의 설정이 모두 남은 VM에서는 중단한다.
웹 적용 후 첫 백업이 실패하면 새 코드가 유지되며 타이머를 새로 켜지 않는다.
예약 없이 웹만 갱신하려면 --enable-daily를 생략한다.

### 자동 백업

일반 설치는 타이머를 등록만 한다. 다음 명령으로 첫 백업을 확인한 뒤 예약할 수 있다.

```bash
sudo systemctl start oj-auto-backup.service &&
sudo systemctl enable --now oj-auto-backup.timer
sudo systemctl list-timers --all oj-auto-backup.timer
sudo journalctl -u oj-auto-backup.service -n 30 --no-pager
```

- 매일 한국 시각 04시에 실행한다. 꺼져 있는 동안 누락된 일정은 부팅 후 실행할 수 있다.
  실패하면 5분 간격으로 재시도하며 1시간에 최대 세 번 시작한다.
  예약 중지는 `sudo systemctl disable --now oj-auto-backup.timer`로 한다.
- 자동 작업은 웹과 API를 정지하지 않는다. DB 덤프 전후와 복사본의 파일 목록 및 SHA-256을
  대조한다. 변경을 발견하면 실패로 처리하고 미완성 폴더를 정리한다. DB와 파일 시스템을 묶는
  원자적 스냅샷은 아니므로 대규모 문제 수정과 이전 시에는 기존 `sudo oj backup`을 사용한다.
- /var/lib/oj/web/backups/automatic 아래 검증된 자동 백업 7개를 유지한다. 수동 백업,
  관리자 ZIP, 비표준 디렉터리 및 검증에 실패한 사본은 만료 대상에서 제외한다.
  `sudo oj verify /var/lib/oj/web/backups/automatic/폴더명`으로 확인하고 4절처럼 별도 DB에 복원한다.
- 백업 성공 후 제출과 연결되지 않은 7일 초과 heartbeat만 정리한다. 관리자 ZIP에는 heartbeat를
  담지 않으며 과거 ZIP을 가져올 때도 이 이벤트만 건너뛴다. 채점 결과와 감사 기록은 유지한다.
- 선택 설정 파일 /etc/oj/backup.env는 root 소유, 권한 600으로 관리한다.
  OJ_BACKUP_KEEP는 1 이상, OJ_HEARTBEAT_DAYS는 0 이상이며 0이면 로그 정리를 끈다.
  설정 파일은 systemd 서비스에서 읽는다. 수동으로 같은 설정을 적용하려면
  `sudo systemctl start oj-auto-backup.service`를 사용한다.
- 첫 백업 후 웹 VM과 채점 VM 양쪽의 홈에 남아 있는 worker-join.json 전송 사본만 정리한다.
  /etc/oj/worker-join.json 원본은 보관한다. 외부 보관본의 복원 검증 전에는 이전 원본을 삭제하지 않는다.

### 선택 사항 — 비공개 Google Cloud Storage 사본

로컬 백업은 VM 디스크 손실에 대비할 수 없다. 외부 업로드는 기본적으로 꺼져 있다.
비공개 전용 버킷을 만들고 공개 액세스를 차단한다. 버킷 수명 주기와 비용은 별도로 설정한다.
웹 VM에만 전용 서비스 계정과 적절한 API 범위(예: cloud-platform)를 설정하고 해당 버킷에서만
roles/storage.objectCreator를 부여한다. 기존에 서비스 계정 없이 생성한 VM은 이 작업이 필요하다.
복구 시에는 별도의 읽기 권한을 사용한다. 개인 키 파일은 저장소나 VM에 복사하지 않는다.

```bash
sudo /opt/oj/venv/bin/pip install 'google-cloud-storage>=3,<4' google-crc32c
sudoedit /etc/oj/backup.env
sudo chmod 600 /etc/oj/backup.env
sudo systemctl start oj-auto-backup.service
sudo journalctl -u oj-auto-backup.service -n 30 --no-pager
```

설정 파일에 OJ_BACKUP_BUCKET=버킷이름 한 줄을 넣는다. gs:// 접두사는 생략한다.
웹 VM의 기본 인증으로 oj/폴더명.tar를 새 객체로만 업로드한다. 덤프, 문제, 업로드, manifest만
포함한다. /etc/oj 설정은 별도로 보호한다. 전송 오류 시 로컬 백업을 남기고 기존 사본과 로그의
정리를 생략한다. 실패가 계속되면 디스크 사용량과 권한을 점검한다. 저장소에서 내려받은 tar는
비어 있는 전용 폴더에 일반 사용자로 풀고 manifest 검증 후 별도 DB에 복원한다.

### 분반 제출 검토와 코드 실행 업데이트

기존 분리 설치에서는 두 VM의 저장소를 같은 리비전으로 맞춘 뒤 웹부터 갱신한다.
채점이 비어 있을 때 진행한다. 웹이 먼저 code_runs 테이블을 만들고 전용 API가 새 프로토콜을 읽는다.
기존 워커는 계속 정식 제출만 처리하므로 채점 VM까지 갱신해야 실행 테스트가 동작한다.

```bash
# oj-web
sudo bash deploy/update-web-ops.sh && sudo oj check
# oj-judge
sudo bash deploy/update-judge.sh && sudo systemctl is-active oj-judge
```

- 설치 후 일반 문제에서 공개 예제를 실행하고 실제 제출 번호와 점수가 그대로인지 확인한다.
  이어서 직접 입력과 정식 제출을 확인한다. 기존 VM의 인증서, 환경 파일, Isolate 설치는 유지한다.
- 실행 테스트는 채점 워커에서 Isolate로 격리하며 정식 작업을 먼저 가져온다.
  숨은 입력과 정답 파일은 전송하지 않는다. 시험 모드에서는 실행을 제공하지 않는다.
  계정당 진행 중 1건, 요청 간격 5초, 전체 대기·실행 32건까지다. 코드 64 KiB, 입력 16 KiB,
  컴파일 20초, 실행 최대 5초·512 MB이며 출력 12,000자와 표준 오류 4,000자까지만 전달한다.
- 대기 90초, 실행 120초, 결과 3분이 지나면 조회하거나 가져갈 수 없다.
  입력과 코드는 워커에 할당할 때 지우고 결과는 다음 실행으로 교체한다. 만료 행은 워커의
  heartbeat 또는 신규 실행 요청 시 정리한다. 워커가 꺼져 있으면 실제 정리가 늦어질 수 있다.
  관리자 ZIP과 운영 도구의 PostgreSQL 덤프에는 실행 데이터를 담지 않는다.
- 승인된 학교 분반 관리에서 학생별 제출 기록으로 들어간다. 분반에 직접 제출한 과제만 집계한다.
  개인 제출과 대회 제출은 제외한다. 같은 과제 문제에서 오답 또는 실행·컴파일 오류가 2회 이상이고
  정답이 없으면 도움 필요로 표시한다. 강제 비공개는 담당자에게도 코드를 숨긴다.
  담당자가 학생 코드를 열면 감사 기록을 남기며 일반 분반 담당자의 열람은 학생에게도 알린다.
  제출별 피드백은 학생의 메시지함에서 해당 제출로 연결된다.
- 편집기 의존성은 정적 파일로 제공한다. 버전을 바꿀 때만 개발 환경에서
  `bash tools/build-editor.sh`를 실행해 CodeMirror 번들과 라이선스를 함께 갱신한다.
