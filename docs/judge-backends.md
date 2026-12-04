# 채점 실행 방식

Docker Compose로 배포하면 Docker 워커가 실행된다. C, C++, Java는 격리된 컴파일 컨테이너에서 제출당 한 번 빌드한다. 각 테스트케이스는 새 컨테이너에서 읽기 전용 빌드 볼륨을 사용한다. Python은 케이스마다 소스와 표준 입력으로 실행한다. 채점 후에는 임시 컨테이너와 빌드 볼륨을 정리한다.

## Isolate 워커

Isolate 워커는 전용 Linux VM의 일반 사용자 서비스로 실행한다. 다음 구성은 Ubuntu 24.04와 [IOI Isolate 2.7](https://github.com/ioi/isolate/tree/v2.7)을 기준으로 한다.

- 호스트에 cgroup v2, GCC 13, G++ 13, OpenJDK 17, Python 3을 설치한다. Isolate를 설치하고 공식 `isolate.service`를 활성화한다. 설정 파일의 sandbox UID/GID 범위를 다른 서비스 계정과 겹치지 않게 할당한다.
- Isolate의 `box_root`에는 용량을 제한한 전용 파일시스템 또는 tmpfs를 사용한다. 동시에 실행할 워커 수와 컴파일 작업의 최대 저장량을 고려해 크기를 정한다.
- 이 저장소와 일치하는 문제 파일을 워커 VM에 배치한다. 웹 서버에서 테스트케이스를 바꾸면 워커에도 같은 파일을 배포한다. 워커가 접속할 수 있는 사설 주소로 PostgreSQL을 제공한다.
- 저장소 루트에서 프로젝트의 Python 가상환경으로 `python worker.py`를 실행한다. 배포 서비스의 환경에 아래 값을 주입한다.

| 환경변수 | 값 |
| --- | --- |
| `OJ_JUDGE_BACKEND` | `isolate` |
| `DATABASE_URL` | 워커가 접속할 PostgreSQL 주소 |
| `OJ_WORKER_NAME` | 워커별 고유 이름 |
| `OJ_WORKER_JOB_TYPES` | 일반 채점 `judge`, 재채점 `rejudge` |
| `OJ_ISOLATE_BOX_ID` | 같은 VM의 각 워커에 할당한 고유 박스 번호 |
| `OJ_ISOLATE_LOCK_DIR` | 워커 전용 공유 잠금 디렉터리. 기본값 `/var/lib/online-judge/isolate-locks` |
| `OJ_ISOLATE_PYTHON` | 샌드박스의 Python 경로. 기본값 `/usr/bin/python3` |
| `OJ_ISOLATE_JAVA_HOME` | 샌드박스의 JDK 17 경로. 기본값은 `/usr/lib/jvm/java-17-openjdk-*` 탐색 |

워커들은 동일한 OS 사용자와 잠금 경로를 사용한다. 잠금 디렉터리는 그 사용자 소유의 `0700`으로 생성한다. 런타임은 Isolate의 읽기 전용 시스템 경로에 설치한다. Isolate는 케이스마다 작업 디렉터리를 새로 초기화하고 벽시계 시간과 cgroup 전체 메모리를 기록한다. 채점 제한에 가까운 문제와 Java 제출은 전환 전에 판정을 대조한다.

전환할 때는 운영 DB를 사용하는 워커의 작업을 비운 뒤 해당 Docker 워커를 중지하고 준비된 Isolate 워커를 시작한다. Isolate 중지 후 기존 Compose 워커를 다시 시작하면 Docker 방식으로 돌아간다. 웹과 DB의 Compose 서비스는 그대로 사용한다.

## 성능 비교

두 백엔드를 사용할 수 있는 한 Linux 머신에서 실행한다. 운영 워커와 박스 번호가 겹치지 않게 지정한다.

```sh
python -m tools.benchmark_judge --submissions 36 --cases 8 --workers 3 --box-id 20
```

벤치마크는 임시 테스트케이스와 네 언어의 소규모 프로그램을 사용한다. 가상 대기열이 모두 비는 시간, p95 대기 시간, p95 실제 채점 시간, 제출부터 판정까지의 p95를 기록한다. 운영 DB에는 연결하지 않는다. CI의 Python은 Docker 이미지와 다른 버전일 수 있다. 운영 성능을 비교할 때는 런타임 버전과 하드웨어를 맞추고 실제 문제 구성으로 다시 측정한다.
