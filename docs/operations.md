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
