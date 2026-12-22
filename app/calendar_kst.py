"""Korean wall clock and display of UTC timestamps."""
from datetime import datetime, timedelta, timezone
from app.time_utils import APP_TIMEZONE


def utc_now() -> datetime:
    """DB에 저장하고 내부 비교에 사용할 UTC 기준 naive datetime."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_to_kst(value: datetime | None) -> datetime | None:
    """UTC naive/aware datetime을 화면 표시용 KST datetime으로 변환한다."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.astimezone(APP_TIMEZONE)


def format_kst(value: datetime | None, default: str = "-") -> str:
    converted = utc_to_kst(value)
    if converted is None:
        return default
    return converted.strftime("%Y.%m.%d %H:%M:%S KST")


def format_plain_time(value: datetime | None, default: str = "-") -> str:
    """앱 로컬 시간으로 저장된 값을 초 단위까지만 표시한다.

    대회/연습 시작·종료 시각처럼 사용자가 KST 기준으로 입력해 저장한
    timezone-naive datetime은 UTC 변환 없이 그대로 표시해야 한다.
    """
    if value is None:
        return default
    return value.strftime("%Y.%m.%d %H:%M:%S")


def now():
    """앱 화면/입력용 현재 시각.

    대회/연습 생성 폼처럼 사용자가 한국 시간으로 입력하는 영역은 KST naive 값을 사용한다.
    채점 큐, worker heartbeat, stuck job 판정 같은 내부 런타임 비교는 utc_now()를 사용한다.
    """
    return datetime.now(APP_TIMEZONE).replace(tzinfo=None)


def parse_datetime_local(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M")


def format_datetime_local(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M")


def to_app_epoch_ms(value: datetime) -> int:
    """Convert an app-local naive datetime to JavaScript epoch milliseconds.

    The app stores contest/practice times as timezone-naive Asia/Seoul local
    datetimes.  Contest pages need epoch milliseconds for browser-side timers,
    so attach the app timezone before calling timestamp().
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=APP_TIMEZONE)
    else:
        value = value.astimezone(APP_TIMEZONE)
    return int(value.timestamp() * 1000)


def default_event_times() -> tuple[datetime, datetime]:
    """폼을 여는 시점 기준 기본 시작/종료 시각을 만든다.

    시작: 현재 시스템 시각 + 5분
    종료: 기본 시작 시각 + 2시간
    초/마이크로초는 datetime-local 입력에 맞춰 버린다.
    """
    start = (now() + timedelta(minutes=5)).replace(second=0, microsecond=0)
    end = start + timedelta(hours=2)
    return start, end
