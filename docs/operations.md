# 단일 VM 운영 가이드

Ubuntu, Python 3.10 이상, Docker Compose v2, 기본 PostgreSQL과 일반 워커 3개 및 재채점 워커 1개를 쓰는 구성용이다.
저장소 소유자 계정으로 저장소 루트에서 실행한다. Docker 소켓에 접근할 수 없으면 도구가 Docker 명령에만 sudo를 사용한다.
다른 VM의 워커, 별도 관리 프로그램, 예약 작업이 데이터를 쓴다면 먼저 해당 작업을 중지한다.

## 어떤 파일을 관리하는가

- PostgreSQL의 기존 명명된 볼륨을 유지한다. 계정, 제출, 문제 설정 등은 DB에 있다.
- 최초 분리 후 저장소가 ~/Online-Judge라면 ~/Online-Judge-ops/live 아래의 problems, uploads, backups를 사용한다.
  관리자 화면에서 만든 기존 ZIP도 복사한다. judge_work는 임시 영역이다.
- .env는 저장소 루트에 남고 분리 시 OJ_DATA_ROOT의 절대 경로와 OJ_CREATE_HOST_PATH=false가 추가된다.
  운영 디렉터리가 없을 때 빈 폴더로 자동 대체하지 않는다. 저장소 이름, Compose 프로젝트, 경로를 임의로 변경하지 않는다.
- 기존 폴더는 삭제하지 않는다. 분리 이후 그 안의 데이터는 과거 사본이다.
  .gitignore는 새 파일의 실수로 인한 커밋을 줄인다. 기존 Git 추적 파일과 공개 이력은 남는다.
  공개된 적 있는 테스트는 비밀 테스트로 간주하지 않는다.
- init_db.py는 외부 경로가 없는 최초 빈 문제 DB에만 예제 문제를 등록한다. 운영 중 문제 추가는 관리자 화면을 사용한다.

## 최초 전환

이 패치를 받기 전 관리자 화면에서 전체 백업을 내려받고 .env도 별도 안전한 위치에 보관한다.
기존 저장소에서 변경 파일을 먼저 검토한다. 운영 경로에 변경이 있으면 병합 전에 중지하고 차이를 보존한다.
git clean, 강제 초기화, DB 볼륨 삭제, git add . 사용을 피한다.

```sh
git status --short --branch
git fetch origin main
git diff --name-status HEAD FETCH_HEAD -- problems uploads backups .env
```

변경 대상에 운영 파일이 없고 로컬 코드 변경이 없다면 검토한 버전으로 fast-forward한다.
그 다음 아래 읽기 전용 점검을 실행한다.

```sh
python3 tools/oj_ops.py check
```

DB와 5개 서비스가 작동해야 한다. 파일만 있는 문제, DB만 있는 문제, 채점 가능한 문제의 입출력 쌍 누락을 살펴본다.
점검 결과가 예상과 다르면 관리자 진단 화면에서도 확인한다. 디스크에 DB 덤프, 문제와 업로드 두 벌, 기존 관리자 백업 한 벌,
이미지 빌드에 필요한 여유 공간을 확보한다. 원본 파일은 현재 계정이 읽을 수 있어야 한다.

**점검 시간에만 실행한다.** 분리는 웹과 워커를 잠시 중지한다. 빌드는 중지 전에 진행한다.

```sh
python3 tools/oj_ops.py separate
```

큐가 비어 있지 않거나 원본에 심볼릭 링크가 있거나 목적지가 이미 있으면 진행하지 않는다.
웹을 닫고 큐를 다시 확인한 후 워커를 정지한다. DB 덤프와 파일 백업을 검증하고, 검증한 파일을 별도 경로에 복사한다.
.env를 교체하고 init, db, judge-images를 재생성하지 않고 웹과 워커만 다시 띄운다.
로그인 페이지 응답, 실제 마운트, DB 볼륨, 기존 문제 ID, 테스트 입출력 쌍을 확인한다.
이후 관리자 페이지에서 문제·해설을 열고 정답 제출과 재채점으로 직접 확인한다.

## 다음 업데이트

변경 적용 전 백업과 업데이트는 각각 서비스 중단을 수반한다. 운영 경로가 분리된 후에만 deploy를 쓴다.
새 버전의 DB 변경이나 채점 이미지 변경은 별도로 검토한다. deploy는 현재 체크아웃을 사용한다.

```sh
python3 tools/oj_ops.py backup
git fetch origin main
git diff --stat HEAD FETCH_HEAD
```

검토가 끝나면 아래와 같이 실행한다.

```sh
git merge --ff-only FETCH_HEAD && python3 tools/oj_ops.py deploy
```

## 보관과 복구

backup, separate, deploy는 저장소 옆의 소유자 전용 -ops 디렉터리에 UTC 시각으로 시작하는 폴더를 만든다.
manifest.json이 없거나 verify가 실패한 폴더는 사용하지 않는다. DB 덤프는 생성 시 pg_restore로 전체 스트림을 읽고
verify는 SHA-256으로 파일을 대조한다. 해시만으로 복구 가능성을 보장할 수 없어 별도 DB에서 복구 연습이 필요하다.
백업에는 .env와 개인정보, 제출 코드가 포함된다. 암호화된 외부 저장소에 복사하고, 저장 공간과 보존 기간은 별도 관리한다.
기존 관리자 ZIP은 중첩 백업하지 않는다. VM 스냅샷과 외부 백업은 자동으로 만들지 않는다.

```sh
# SNAP은 출력된 백업 폴더의 절대 경로로 설정한다.
python3 tools/oj_ops.py verify "${SNAP:?}"
# 아래는 운영 DB와 분리된 PostgreSQL 16 복구 연습 서버에서 oj 역할로 실행한다.
createdb -U oj oj_restore_test &&
pg_restore -U oj --exit-on-error -d oj_restore_test "$SNAP/database.dump"
psql -U oj -d oj_restore_test -c 'SELECT count(*) FROM problems'
```

복구 연습용 별도 VM에서 새 데이터 디렉터리에 같은 시점의 problems와 uploads를 복사하고 backups를 만든다.
백업 .env의 경로와 DB 접속 정보를 새 환경에 맞게 설정한다. 분리 전 백업이라면 외부 경로 설정 두 항목을 추가한다.
복구한 DB를 연결하고 문제·해설·제출·권한 및 채점 결과를 확인한다. 운영 DB에 덤프를 바로 덮어쓰지 않는다.
이 백업 폴더와 관리자 화면에서 복구할 수 있는 ZIP은 형식이 다르다.

## 중단 시

- 백업이나 복사 중 실패하면 도구는 기존 컨테이너의 재시작을 시도한다. 전원 장애나 강제 종료 후에는 수동 확인한다.
- 전환 후 오류가 나면 sudo docker compose ps -a 및 sudo docker compose logs --tail=60 web worker로 확인한다.
  새 데이터가 쓰였을 수 있어 자동으로 과거 경로로 되돌리지 않는다. 필요한 경우 웹·워커를 중지하고 양쪽 사본을 보존한다.
- 경로와 데이터가 맞고 기동만 실패했다면 sudo docker compose up -d --no-deps web worker worker-2 worker-3 rejudge-worker 로 재시도한다.
  전환 전으로 돌아가려면 신규 쓰기가 없음을 먼저 확인한 뒤 최초 백업의 .env와 원래 디렉터리, 그 시점의 코드와 DB를 함께 사용한다.
  새로 들어온 데이터가 있으면 복구용 환경에서 먼저 대조한다.
