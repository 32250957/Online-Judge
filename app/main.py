from pathlib import Path
import os
import secrets
import json
import re
import html
import csv
import io
import shutil
import zipfile
import uuid
import time
import tempfile
from urllib.parse import quote, urlencode
from datetime import datetime, timedelta, timezone
from typing import Optional
from markupsafe import Markup, escape

from fastapi import (
    BackgroundTasks, FastAPI, Depends, Request, Form, HTTPException, UploadFile, File, Query,
)
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import func, or_, and_, text, case, DateTime
from sqlalchemy.exc import SQLAlchemyError

from app.database import SessionLocal, engine, Base
from app.schema import ensure_postgresql_schema, repair_serial_sequences
from app.time_utils import APP_TIMEZONE, local_to_utc, utc_naive
from app.models import (
    User, AlgorithmTag, Problem, ProblemExample, ProblemNote, ProblemHint, Submission, Contest,
    ContestProblem, ContestQuestion, Group, GroupMember, Message, GroupJoinRequest,
    GroupProblemSet, GroupContest, GroupPractice, GroupProblemSetProblem, GroupPracticeProblem,
    JudgeJob, JudgeLog, AuditLog, ContestEditorial, BoardPost, BoardComment, ProfileAsset,
)
from app import access
from app.security import hash_password, password_hash_needs_upgrade, verify_password
from app.models import PracticeMark, CodeRun, SiteAppearance, SignupChallenge, StudyEntry
from app import assessment, timing, status_board, signup, authoring, trials, classroom, class_actions, event_ops
from tools.oj_ops import latest_automatic
from sqlalchemy.exc import IntegrityError
from app.site_appearance import (
    THEMES, COLOR_MODES, appearance_snapshot, appearance_form, validate_appearance,
    save_appearance,
)
from app.queue import expired_filter, recover_expired
from app.languages import normalize_language, language_label, SUPPORTED_LANGUAGES
from app.services.domain import (
    create_contest_with_problems, create_group_contest as service_create_group_contest,
    create_group_practice_with_problems, delete_group_tree, ensure_group_owner_membership,
    link_existing_contest_to_group, parse_problem_id_list,
)
from fastapi.templating import Jinja2Templates
from fastapi.exception_handlers import http_exception_handler

from app.accounts import (
    ACCOUNT_ALLOWED_HINT, ACCOUNT_CHARACTERS, count_active_group_members, csv_display_username,
    next_username_change, validate_new_handle,
    deleted_username_for, display_username, validate_password_value, validate_username_value,
)
from app.calendar_kst import (
    default_event_times, format_datetime_local, format_kst, format_plain_time, now,
    parse_datetime_local, to_app_epoch_ms, utc_now,
)
from app.contest_scores import (
    RANKING_CACHE, RANKING_CACHE_TTL_SECONDS, build_contest_rankings, build_contest_score_rows,
    build_final_code_zip, contest_freeze_start_time, scoreboard_freeze_cutoff_for_user,
    zip_response,
)
from app.contests import (
    add_problem_to_contest, build_group_contest_problem_code, can_submit_in_contest,
    can_view_contest_problem_list, contest_has_started, contest_is_closed, contest_period,
    contest_phase_info, contest_status, format_seconds_korean, get_contest_link_for_submission,
    detach_problem, relabel_contest_problems, removal_blocks, require_contest_editable, resolve_contest_problem,
)
from app.grading import (
    enqueue_submission, normalize_rejudge_language_filters, rejudge_submission,
    rejudge_submissions_in_batches,
)
from app.notifications import (
    audit_log, contest_participant_users, create_message, create_messages_for_users,
    notify_group_members,
)
from app.permissions import (
    active_group_contest_ids, can_create_group_contest_problem, can_edit_problem,
    can_manage_contest, can_manage_problem_public_settings, can_manage_school_group_members,
    can_view_group, collect_permission_summary, ensure_exam_mode_allowed_for_group,
    ensure_site_contest_exam_mode_disabled, get_active_school_exam_lock, get_group_membership,
    group_practice_is_closed, group_practice_is_open, is_approved_school_group, is_group_member,
    is_group_owner_or_site_admin, require_contest_manager,
    require_exam_problem_configuration_editable, require_group_contest_access,
    require_group_contest_problem_create_allowed, require_group_owner_or_admin,
    require_group_owner_or_site_admin, require_school_group_member_admin,
    require_visible_submission, user_can_manage_group, validate_school_exam_contest_overlap,
    visible_submissions_query,
)
from app.practice_board import (
    build_practice_board, parse_id_list, practice_results, relabel_group_practice_items,
    relabel_group_problemset_items,
)
from app.problem_data import (
    normalize_algorithm_tag_key, problem_form_context, problem_tag_display_map, problem_tag_keys,
    problem_tag_names, selected_algorithm_tags, active_algorithm_tags, allowed_language_labels,
    append_problem_testcase, clean_problem_title, delete_problem_testcase,
    language_allowed_for_problem, language_options_for_problem, language_time_limit_summary,
    optional_time_limit, parse_allowed_languages, parse_io_pairs, problem_dir, problem_effective_time_limit,
    problem_status_badges, problem_title, read_problem_examples, read_problem_hints,
    read_problem_notes, read_problem_testcases, read_problem_tests, save_problem_examples,
    save_problem_files, save_problem_notes_and_hints, split_blocks, testcase_status_for_problem,
    update_problem_testcase, validate_submission_payload, write_problem_testcases,
)
from app.profiles import (
    build_user_profile_context, catalog_stats, current_solve_streak, profile_asset_earned,
    profile_calendar, profile_solve_stats, rating_progress_summary, rating_solved_count_bonus,
    recalculate_all_user_ratings, recalculate_user_rating, regular_submissions, streak_day_key,
    tier_badge_html, tier_group, tier_name, tier_short, user_rating_summary,
)
from app.visitors import (
    ACTIVE_VISITORS, ACTIVE_VISITOR_SESSION_KEY, active_guest_key, active_user_key,
    count_active_visitors, register_active_visitor, unregister_active_visitor,
)

SUBMIT_BAN_SECONDS_DEFAULT = 10
SESSION_MAX_AGE_SECONDS = int(os.getenv("SESSION_MAX_AGE_SECONDS", str(60 * 60 * 24 * 30)))
SESSION_NORMAL_SECONDS = int(os.getenv("SESSION_NORMAL_SECONDS", str(60 * 60 * 12)))
SESSION_REMEMBER_SECONDS = int(os.getenv("SESSION_REMEMBER_SECONDS", str(60 * 60 * 24 * 30)))
CSRF_SESSION_KEY = "csrf_token"
CSRF_FORM_FIELD = "csrf_token"
UNSAFE_HTTP_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
BACKUP_DIR = Path(os.getenv("OJ_BACKUP_DIR", "backups"))
BACKUP_MODEL_LIST = [
    User, AlgorithmTag, Problem, ProblemExample, ProblemNote, ProblemHint, Contest, ContestProblem,
    ContestEditorial, Submission, ContestQuestion, Group, GroupMember, GroupJoinRequest,
    GroupProblemSet, GroupProblemSetProblem, GroupPractice, GroupPracticeProblem,
    GroupContest, JudgeJob, JudgeLog, AuditLog, BoardPost, BoardComment, ProfileAsset, Message, SiteAppearance, StudyEntry, PracticeMark,
]
BACKUP_RESTORE_CONFIRM_TEXT = "복구합니다"
MAX_IMAGE_UPLOAD_BYTES = int(os.getenv("MAX_IMAGE_UPLOAD_BYTES", str(5 * 1024 * 1024)))
MAX_PRIVATE_ATTACHMENT_BYTES = int(os.getenv("MAX_PRIVATE_ATTACHMENT_BYTES", str(10 * 1024 * 1024)))
MAX_REQUEST_BODY_BYTES = int(os.getenv("MAX_REQUEST_BODY_BYTES", str(20 * 1024 * 1024)))
SUBMIT_INTERVAL_SECONDS = max(0, int(os.getenv("OJ_SUBMIT_INTERVAL_SECONDS", "2")))
MAX_PENDING_SUBMISSIONS = max(1, int(os.getenv("OJ_MAX_PENDING_SUBMISSIONS", "3")))


def read_limited_upload(file: UploadFile, max_bytes: int, label: str) -> bytes:
    data = file.file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(status_code=413, detail=f"{label} 파일은 {max_bytes // (1024 * 1024)}MB 이하만 업로드할 수 있습니다.")
    if not data:
        raise HTTPException(status_code=400, detail=f"비어 있는 {label} 파일은 업로드할 수 없습니다.")
    return data


def detect_image_suffix(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return None


def save_validated_image_upload(file: UploadFile | None, target_dir: Path, filename_prefix: str = "") -> str:
    if not file or not file.filename:
        return ""
    data = read_limited_upload(file, MAX_IMAGE_UPLOAD_BYTES, "이미지")
    suffix = detect_image_suffix(data)
    if suffix is None:
        raise HTTPException(status_code=400, detail="실제 PNG, JPG, GIF, WEBP 이미지 파일만 업로드할 수 있습니다.")
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{filename_prefix}{uuid.uuid4().hex}{suffix}"
    (target_dir / filename).write_bytes(data)
    return filename


def save_profile_asset_upload(file: UploadFile | None) -> str:
    filename = save_validated_image_upload(file, Path("uploads/profile_assets"))
    return f"/uploads/profile_assets/{filename}" if filename else ""

def save_user_profile_upload(file: UploadFile | None, kind: str) -> str:
    safe_kind = "background" if kind == "background" else "avatar"
    filename = save_validated_image_upload(file, Path("uploads/profiles"), f"{safe_kind}_")
    return f"/uploads/profiles/{filename}" if filename else ""


DANGEROUS_CONFIRM_TEXTS = {
    "delete_user": "탈퇴 처리하겠습니다",
    "reset_password": "초기화하겠습니다",
    "bulk_create": "일괄 생성하겠습니다",
    "bulk_reset": "일괄 초기화하겠습니다",
    "delete_problem": "문제를 삭제하겠습니다",
    "detach_problem": "대회에서 제외하겠습니다",
    "delete_submission": "제출을 삭제하겠습니다",
    "delete_testcase": "테스트케이스를 삭제하겠습니다",
    "rejudge": "재채점하겠습니다",
    "end_contest": "대회를 종료하겠습니다",
    "delete_contest": "대회를 삭제하겠습니다",
}


def require_confirm_text(confirm_text: str, action_key: str) -> None:
    expected = DANGEROUS_CONFIRM_TEXTS[action_key]
    if (confirm_text or "").strip() != expected:
        raise HTTPException(status_code=400, detail=f"확인 문구를 정확히 입력해야 합니다: {expected}")


templates_pending_globals = []

def delete_user_account(db: Session, target: User) -> None:
    # 소프트 탈퇴 처리: 제출/게시글/댓글은 유지하고, 아이디만 회수 가능하게 변경한다.
    # 화면 표시 이름은 템플릿 헬퍼에서 "탈퇴한 사용자"로 숨긴다.
    db.query(CodeRun).filter_by(user_id=target.id).delete()
    access.revoke_all(db, target.id)
    target.username = deleted_username_for(target.id)
    target.password_hash = hash_password(uuid.uuid4().hex + uuid.uuid4().hex)
    target.is_admin = False
    target.is_deleted = True
    target.deleted_at = now()
    target.submit_banned_until = None
    target.ban_reason = "탈퇴한 계정"
    target.must_change_password = False
    target.profile_background_url = ""
    target.profile_image_url = ""
    target.selected_profile_badge_id = 0
    target.selected_profile_background_id = 0
    target.email = target.guardian_email = None
    target.guardian_checked_by = target.guardian_checked_at = None
    target.email_verified_at = target.policy_version = target.policy_accepted_at = None
    target.profile_message = ""
    target.full_name = ""
    target.student_id = ""
    db.query(GroupJoinRequest).filter(GroupJoinRequest.user_id == target.id).delete(synchronize_session=False)
    db.query(PracticeMark).filter_by(student_id=target.id).delete(synchronize_session=False)
    db.query(StudyEntry).filter_by(user_id=target.id).delete(synchronize_session=False)
    db.query(Message).filter(Message.user_id == target.id).delete(synchronize_session=False)


DEFAULT_ALGORITHM_TAGS = [
    ("implementation", "구현"), ("math", "수학"), ("data_structures", "자료 구조"),
    ("string", "문자열"), ("sorting", "정렬"), ("greedy", "그리디 알고리즘"),
    ("bruteforcing", "브루트포스 알고리즘"), ("dp", "다이나믹 프로그래밍"),
    ("graphs", "그래프 이론"), ("graph_traversal", "그래프 탐색"),
    ("dfs", "깊이 우선 탐색"), ("bfs", "너비 우선 탐색"),
    ("binary_search", "이분 탐색"), ("prefix_sum", "누적 합"),
    ("backtracking", "백트래킹"), ("number_theory", "정수론"),
    ("geometry", "기하학"), ("simulation", "시뮬레이션"),
    ("shortest_path", "최단 경로"), ("dijkstra", "데이크스트라"),
    ("segtree", "세그먼트 트리"), ("priority_queue", "우선순위 큐"),
    ("trees", "트리"), ("combinatorics", "조합론"),
]


def seed_default_algorithm_tags() -> None:
    db = SessionLocal()
    try:
        if db.query(AlgorithmTag).count() == 0:
            for index, (key, name) in enumerate(DEFAULT_ALGORITHM_TAGS, start=1):
                db.add(AlgorithmTag(key=key, name=name, order_index=index, is_active=True))
            db.commit()
    finally:
        db.close()


ensure_postgresql_schema(engine)
seed_default_algorithm_tags()


app = FastAPI(title="Online Judge Contest MVP")
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
Path("uploads/editorials").mkdir(parents=True, exist_ok=True)
Path("uploads/school_group_requests").mkdir(parents=True, exist_ok=True)
Path("uploads/profile_assets").mkdir(parents=True, exist_ok=True)
Path("uploads/profiles").mkdir(parents=True, exist_ok=True)
app.mount("/uploads/profile_assets", StaticFiles(directory="uploads/profile_assets"), name="profile_asset_uploads")
app.mount("/uploads/profiles", StaticFiles(directory="uploads/profiles"), name="profile_uploads")


def site_appearance_context(request: Request) -> dict:
    preview = getattr(request.state, "appearance_preview", None)
    if preview is not None:
        return {"site_appearance": preview, "appearance_preview": True}
    appearance_db = getattr(request.state, "template_db", None)
    if appearance_db is not None:
        snapshot = appearance_snapshot(appearance_db.get(SiteAppearance, 1))
    else:
        # Error pages may render after the route's dependency has already closed.
        with SessionLocal() as appearance_db:
            snapshot = appearance_snapshot(appearance_db.get(SiteAppearance, 1))
    return {"site_appearance": snapshot, "appearance_preview": False}


def inbox_context(request: Request) -> dict:
    db = getattr(request.state, "template_db", None)
    uid = request.scope.get("session", {}).get("user_id")
    return {"unread_messages": unread_count(db, uid) if db is not None and uid else 0}


templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"), context_processors=[site_appearance_context, inbox_context])


def rich_text(value):
    """Safely render long text with preserved line breaks and MathJax support.

    HTML is escaped, so users can write text and LaTeX formulas without enabling
    arbitrary HTML/script injection.
    """
    if value and value.startswith(authoring.MARK):
        return authoring.render(value)
    escaped = escape(value or "")
    rendered = str(escaped).replace("\n", "<br>\n")
    return Markup(f'<div class="rich-text math-content">{rendered}</div>')


def statement_text(value):
    """Center standalone inline math without changing prose, math syntax or escaping."""
    if value and value.startswith(authoring.MARK):
        return authoring.render(value)
    lines = []
    for line in (value or "").splitlines():
        text = escape(line)
        if re.fullmatch(r"\s*(?:\$[^$\n]+\$|\\\((?:(?!\\\)).)+\\\))\s*", line):
            text = Markup('<span class="formula-line">{}</span>').format(text)
        lines.append(text)
    return Markup('<div class="rich-text math-content">{}</div>').format(Markup("<br>\n").join(lines))


templates.env.filters["md_summary"] = authoring.summary
templates.env.filters["statement_text"] = statement_text
templates.env.filters["rich_text"] = rich_text
templates.env.globals["language_label"] = language_label
templates.env.globals["display_username"] = display_username
templates.env.globals["count_active_group_members"] = count_active_group_members
templates.env.globals["tier_name"] = tier_name
templates.env.globals["tier_group"] = tier_group
templates.env.globals["tier_short"] = tier_short
templates.env.globals["tier_badge"] = tier_badge_html
templates.env.globals["user_rating_summary"] = user_rating_summary


def ensure_csrf_token(request: Request) -> str:
    token = request.session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        request.session[CSRF_SESSION_KEY] = token
    return token


def csrf_input(request: Request) -> Markup:
    token = ensure_csrf_token(request)
    return Markup(f'<input type="hidden" name="{CSRF_FORM_FIELD}" value="{escape(token)}">')


def csrf_token(request: Request) -> str:
    return ensure_csrf_token(request)


def session_expiry_at(seconds: int) -> str:
    # now()는 앱 화면/세션 기준 KST naive datetime을 반환한다.
    # 세션 만료 비교도 같은 기준으로 맞춰 timezone aware/naive 비교 오류를 막는다.
    return (now() + timedelta(seconds=seconds)).isoformat()


def parse_session_expiry(value: str | None) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(APP_TIMEZONE).replace(tzinfo=None)
    return parsed


templates.env.globals["csrf_input"] = csrf_input
templates.env.globals["has_otp"] = lambda user: access.factor_key(user) is not None
templates.env.globals["csrf_token"] = csrf_token

RESULT_LABELS = {
    "AC": "맞았습니다!!",
    "RE": "런타임 에러",
    "CE": "컴파일 에러",
    "TLE": "시간 초과",
    "MLE": "메모리 초과",
    "WA": "틀렸습니다",
    "WAITING": "채점 대기",
    "JUDGING": "채점 중",
    "SE": "시스템 에러",
}

# v37 performance helpers
SLOW_REQUEST_THRESHOLD_MS = 800
SLOW_REQUESTS: list[dict] = []


def result_label(result: str | None) -> str:
    if not result:
        return "채점 대기"
    return RESULT_LABELS.get(result, result)


def verdict_code(submission: Submission) -> str:
    # A queued rejudge must not display the previous verdict.
    return {"PENDING": "WAITING", "JUDGING": "JUDGING", "FAILED": "SE"}.get(
        submission.judge_status, submission.result
    )


templates.env.globals["verdict_code"] = verdict_code
templates.env.globals["result_label"] = result_label
templates.env.globals["banner_limit"] = MAX_IMAGE_UPLOAD_BYTES
templates.env.globals["account_hint"] = ACCOUNT_ALLOWED_HINT
templates.env.globals.update(policy_version=signup.VERSION, policies=signup.POLICIES, support_email=signup.CONTACT)
templates.env.globals["username_pattern"] = ACCOUNT_CHARACTERS + "{4,20}"


@app.middleware("http")
async def collect_slow_requests(request: Request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    response.headers["X-Response-Time-ms"] = str(elapsed_ms)
    if elapsed_ms >= SLOW_REQUEST_THRESHOLD_MS:
        SLOW_REQUESTS.append({
            "path": request.url.path,
            "method": request.method,
            "elapsed_ms": elapsed_ms,
            "created_at": now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        del SLOW_REQUESTS[:-50]
    return response

BOARD_TYPES = {
    "all": "전체",
    "notice": "공지",
    "free": "자유",
    "promo": "홍보",
    "question": "질문",
    "request": "요청",
}
GROUP_BOARD_TYPES = {
    "notice": "공지",
    "free": "자유",
    "promo": "홍보",
    "question": "질문",
    "request": "요청",
    "general": "일반",
}
GROUP_BOARD_TABS = {
    "all": "전체",
    "notice": "공지",
    "free": "자유",
    "promo": "홍보",
    "question": "질문",
}
GROUP_BOARD_WRITE_TYPES = {
    "notice": "공지",
    "free": "자유",
    "promo": "홍보",
    "question": "질문",
}
templates.env.globals["BOARD_TYPES"] = BOARD_TYPES
templates.env.globals["GROUP_BOARD_TYPES"] = GROUP_BOARD_TYPES
templates.env.globals["GROUP_BOARD_TABS"] = GROUP_BOARD_TABS
templates.env.globals["GROUP_BOARD_WRITE_TYPES"] = GROUP_BOARD_WRITE_TYPES


templates.env.filters["kst_time"] = format_kst
templates.env.filters["plain_time"] = format_plain_time


def get_db(request: Request):
    db = SessionLocal()
    # Template context processors reuse this connection rather than acquiring a
    # second one while a route still holds the first (pool starvation under load).
    request.state.template_db = db
    try:
        yield db
    finally:
        request.state.template_db = None
        db.close()


def cleanup_expired_submit_ban(user: Optional[User], db: Session) -> Optional[User]:
    if user and user.submit_banned_until and user.submit_banned_until <= now():
        user.submit_banned_until = None
        user.ban_reason = None
        db.commit()
        db.refresh(user)
    return user


def get_current_user(request: Request, db: Session):
    user_id = request.session.get("user_id")
    if user_id is None:
        return None
    expires_at = parse_session_expiry(request.session.get("login_expires_at"))
    if expires_at is None or expires_at <= now():
        request.session.clear()
        return None
    user = db.query(User).filter(User.id == user_id).first()
    if (not user or user.is_deleted or not access.current(db, request, user, utc_now())
            or not secrets.compare_digest(request.session.get("credential", ""), signup.credential(user))):
        request.session.clear()
        return None
    return cleanup_expired_submit_ban(user, db)


def require_login(request: Request, db: Session):
    user = get_current_user(request, db)
    if user is None:
        raise HTTPException(status_code=401, detail="Login required")
    return user


def require_admin(request: Request, db: Session):
    user = require_login(request, db)
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin required")
    return user


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    user = None
    try:
        db = SessionLocal()
        user = get_current_user(request, db)
    except Exception:
        pass
    finally:
        try:
            db.close()
        except Exception:
            pass
    if (request.method == "POST" and "text/html" in request.headers.get("accept", "")
            and user and exc.status_code in {400, 403, 409, 429}):
        path = request.url.path
        destination = None
        if path == "/account/username" and not user.is_admin:
            destination = f"/users/{quote(user.username, safe='')}#profile-settings"
        elif user.is_admin and (match := re.fullmatch(r"/admin/(security/)?users/(\d+)/username", path)):
            base = "/admin/security?account=" if match[1] else "/admin/users?member="
            destination = f"{base}{match[2]}#username"
        if destination:
            request.session["rename_error"] = str(exc.detail)
            return RedirectResponse(destination, 303)
    if exc.status_code == 404:
        return templates.TemplateResponse("404.html", {"request": request, "user": user}, status_code=404)
    return await http_exception_handler(request, exc)


def delete_submission_tree(db: Session, submission: Submission) -> None:
    db.query(JudgeJob).filter(JudgeJob.submission_id == submission.id).delete(synchronize_session=False)
    db.query(JudgeLog).filter(JudgeLog.submission_id == submission.id).delete(synchronize_session=False)
    db.delete(submission)


def delete_contest_tree(db: Session, contest: Contest) -> None:
    submissions = db.query(Submission).filter(Submission.contest_id == contest.id)
    submission_ids = submissions.with_entities(Submission.id)
    jobs = db.query(JudgeJob).filter(JudgeJob.submission_id.in_(submission_ids))
    if jobs.filter(JudgeJob.status.in_(("QUEUED", "RUNNING"))).first():
        raise HTTPException(status_code=409, detail="대기 중이거나 채점 중인 제출이 있어요. 채점이 끝난 뒤 다시 시도해 주세요.")
    affected = db.query(User).filter(User.id.in_(submissions.filter_by(result="AC").with_entities(Submission.user_id))).all()
    db.query(Message).filter(Message.related_submission_id.in_(submission_ids)).update(
        {Message.related_submission_id: None}, synchronize_session=False)
    db.query(Problem).filter_by(origin_contest_id=contest.id).update(
        {Problem.origin_contest_id: None}, synchronize_session=False)
    jobs.delete(synchronize_session=False)
    db.query(JudgeLog).filter(JudgeLog.submission_id.in_(submission_ids)).delete(synchronize_session=False)
    submissions.delete(synchronize_session=False)
    for target in affected:
        recalculate_user_rating(db, target)
    db.query(ContestQuestion).filter(ContestQuestion.contest_id == contest.id).delete(synchronize_session=False)
    db.query(ContestEditorial).filter(ContestEditorial.contest_id == contest.id).delete(synchronize_session=False)
    db.query(ContestProblem).filter(ContestProblem.contest_id == contest.id).delete(synchronize_session=False)
    db.query(GroupContest).filter(GroupContest.contest_id == contest.id).delete(synchronize_session=False)
    db.delete(contest)
    for key in tuple(RANKING_CACHE):
        if key[0] == contest.id:
            RANKING_CACHE.pop(key, None)


def delete_problem_tree(db: Session, problem: Problem) -> None:
    submission_ids = [row[0] for row in db.query(Submission.id).filter(Submission.problem_id == problem.id).all()]
    if submission_ids:
        db.query(JudgeJob).filter(JudgeJob.submission_id.in_(submission_ids)).delete(synchronize_session=False)
        db.query(JudgeLog).filter(JudgeLog.submission_id.in_(submission_ids)).delete(synchronize_session=False)
        db.query(Submission).filter(Submission.id.in_(submission_ids)).delete(synchronize_session=False)
    db.query(ContestEditorial).filter(ContestEditorial.problem_id == problem.id).delete(synchronize_session=False)
    db.query(ContestQuestion).filter(ContestQuestion.problem_id == problem.id).update({ContestQuestion.problem_id: None}, synchronize_session=False)
    db.query(ContestProblem).filter(ContestProblem.problem_id == problem.id).delete(synchronize_session=False)
    db.query(GroupProblemSetProblem).filter(GroupProblemSetProblem.problem_id == problem.id).delete(synchronize_session=False)
    db.query(GroupPracticeProblem).filter(GroupPracticeProblem.problem_id == problem.id).delete(synchronize_session=False)
    db.query(ProblemExample).filter(ProblemExample.problem_id == problem.id).delete(synchronize_session=False)
    pdir = problem_dir(problem.id)
    if pdir.exists():
        shutil.rmtree(pdir, ignore_errors=True)
    db.delete(problem)


templates.env.globals["problem_title"] = problem_title


templates.env.globals["contest_period"] = contest_period
templates.env.globals["contest_phase_info"] = contest_phase_info
templates.env.globals["format_seconds_korean"] = format_seconds_korean


def can_view_submission_code(viewer: Optional[User], submission: Submission) -> bool:
    if viewer is None:
        return False
    if viewer.is_admin:
        return True
    if submission.user_id == viewer.id:
        return True
    # 대회 제출은 항상 본인/관리자만 열람 가능
    if submission.contest_id is not None:
        return False
    # 문제 관리에서 강제 비공개가 켜져 있으면 유저 희망 공개와 무관하게 차단
    if submission.problem and submission.problem.force_private_submission:
        return False
    if submission.visibility == "public":
        return True
    if submission.visibility == "accepted_only" and submission.judge_status == "DONE" and submission.result == "AC":
        return True
    return False


def visibility_label(value: str) -> str:
    return {
        "private": "비공개",
        "public": "공개",
        "accepted_only": "맞았을 때만 공개",
    }.get(value, "비공개")


def contest_ranking_visible_to(user: Optional[User], contest: Contest) -> bool:
    if user and user.is_admin:
        return True
    if getattr(contest, "hide_ranking", False):
        return False
    return True


def can_view_submission_detail_message(viewer: Optional[User], submission: Submission) -> bool:
    # 상세 채점 메시지는 운영 모드와 무관하게 관리자에게만 노출한다.
    # 일반 사용자는 실행시간/메모리/최종 결과만 확인할 수 있다.
    return bool(viewer and viewer.is_admin)


templates.env.globals["allowed_language_labels"] = allowed_language_labels
templates.env.globals["language_time_limit_summary"] = language_time_limit_summary
templates.env.globals["problem_effective_time_limit"] = problem_effective_time_limit
templates.env.globals["language_options_for_problem"] = language_options_for_problem
templates.env.globals["testcase_status_for_problem"] = testcase_status_for_problem
templates.env.globals["problem_status_badges"] = problem_status_badges


def render_contest_404(request: Request, user: Optional[User], contest: Optional[Contest] = None):
    return templates.TemplateResponse("404.html", {
        "request": request,
        "user": user,
        "return_url": f"/contests/{contest.id}#problems" if contest else "/",
        "return_label": "해당 대회 문제 목록으로 돌아가기" if contest else "문제 목록으로 돌아가기",
    }, status_code=404)


def render_contest_form(request, user, db, start_time=None, end_time=None, error=None, private=None):
    default_start_dt, default_end_dt = default_event_times()
    return templates.TemplateResponse("contest_form.html", {
        "private": private == "on",
        "request": request,
        "user": user,
        "problems": db.query(Problem).order_by(Problem.is_contest_only.asc(), Problem.id.asc()).all(),
        "default_start": start_time or format_datetime_local(default_start_dt),
        "default_end": end_time or format_datetime_local(default_end_dt),
        "error": error,
    })


def next_site_contest_display_number(db: Session) -> int:
    group_contest_ids = db.query(GroupContest.contest_id).filter(GroupContest.contest_id.isnot(None))
    value = db.query(func.max(Contest.display_number)).filter(~Contest.id.in_(group_contest_ids)).scalar()
    if not value:
        value = db.query(func.count(Contest.id)).filter(~Contest.id.in_(group_contest_ids)).scalar()
    return int(value or 0) + 1


def next_group_contest_display_number(db: Session, group_id: int) -> int:
    value = db.query(func.max(GroupContest.display_number)).filter(GroupContest.group_id == group_id).scalar()
    if not value:
        value = db.query(func.count(GroupContest.id)).filter(GroupContest.group_id == group_id).scalar()
    return int(value or 0) + 1


def next_board_post_display_number(db: Session, *, board_scope: str, group_id: int | None = None) -> int:
    query = db.query(func.max(BoardPost.display_number)).filter(BoardPost.board_scope == board_scope)
    if board_scope == "group":
        query = query.filter(BoardPost.group_id == group_id)
    value = query.scalar()
    if not value:
        count_query = db.query(func.count(BoardPost.id)).filter(BoardPost.board_scope == board_scope)
        if board_scope == "group":
            count_query = count_query.filter(BoardPost.group_id == group_id)
        value = count_query.scalar()
    return int(value or 0) + 1


def safe_upload_filename(filename: str) -> str:
    raw = Path(filename or "attachment").name
    cleaned = re.sub(r"[^0-9A-Za-z가-힣._ -]", "_", raw).strip(" .")
    return cleaned or "attachment"


def save_editorial_image(file: UploadFile | None, contest_id: int, problem_id: int) -> str:
    target_dir = Path("uploads/editorials") / str(contest_id)
    filename = save_validated_image_upload(file, target_dir, f"problem_{problem_id}_")
    return f"/uploads/editorials/{contest_id}/{filename}" if filename else ""


def is_allowed_during_school_exam(lock: dict, path: str, method: str) -> bool:
    group_id = lock["group"].id
    contest_id = lock["contest"].id
    method = method.upper()

    allowed_prefixes = (
        "/static/",
        f"/contests/{contest_id}/problems/",
        "/submissions/",
        "/api/submissions/",
    )
    if path.startswith(allowed_prefixes):
        return True

    allowed_exact = {
        f"/contests/{contest_id}/banner",
        f"/contests/{contest_id}/live",
        "/api/worker-count",
        f"/groups/{group_id}",
        f"/contests/{contest_id}",
    }
    if path in allowed_exact:
        return True

    # 시험/평가 모드 중에도 현재 시험 대회 내부에서 이루어지는 제출과 질문은 허용한다.
    # 질문 등록은 POST 경로가 /contests/{id}/questions/new 형태라서,
    # 기존 허용 목록에 없으면 시험 외부 이동으로 오인되어 차단된다.
    if method == "POST":
        if path == "/submit":
            return True
        if path == f"/contests/{contest_id}/questions/new":
            return True
        if path.startswith("/admin/questions/") and path.endswith("/answer"):
            return True

    return False


@app.middleware("http")
async def school_exam_lock_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/static/") or path in {"/robots.txt", "/.well-known/security.txt"} or (
            request.method == "GET" and path in signup.POLICIES):
        return await call_next(request)
    db = SessionLocal()
    try:
        user = get_current_user(request, db)
        if user and user.is_admin:
            access.touch_admin(db, request, utc_now())
        if user and user.must_change_password and path not in {"/change-password", "/logout"}:
            if request.method.upper() == "GET":
                return RedirectResponse(url="/change-password", status_code=303)
            return HTMLResponse("비밀번호를 변경한 뒤 이용해 주세요.", status_code=403)
        lock = None if user and user.must_change_password else get_active_school_exam_lock(db, user)
        if lock is not None and not is_allowed_during_school_exam(lock, path, request.method):
            target = f"/contests/{lock['contest'].id}"
            if request.method.upper() == "GET":
                return RedirectResponse(url=target, status_code=303)
            return HTMLResponse("학교 분반 그룹 시험 모드 진행 중에는 해당 시험 대회 외부로 이동할 수 없습니다.", status_code=403)
    finally:
        db.close()
    return await call_next(request)


@app.middleware("http")
async def active_visitor_tracking_middleware(request: Request, call_next):
    path = request.url.path
    if not path.startswith(("/static/", "/uploads/", "/api/home-status", "/api/worker-count", "/api/front-status", "/api/messages/unread")):
        register_active_visitor(request)
    return await call_next(request)


@app.middleware("http")
async def no_store_private_pages_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    content_type = response.headers.get("content-type", "")
    if not path.startswith("/static/") and ("text/html" in content_type or path.startswith(("/admin/", "/account/")) or path == "/logout"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


@app.middleware("http")
async def csrf_protection_middleware(request: Request, call_next):
    if request.method.upper() in UNSAFE_HTTP_METHODS:
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > MAX_REQUEST_BODY_BYTES:
                    return HTMLResponse("요청 본문이 너무 큽니다.", status_code=413)
            except ValueError:
                return HTMLResponse("잘못된 Content-Length 헤더입니다.", status_code=400)
        expected = request.session.get(CSRF_SESSION_KEY)
        supplied = request.headers.get("X-CSRF-Token")

        # Starlette forwards the cached body once and preserves disconnect events
        # for streaming responses. Do not replace the ASGI receive function.
        if supplied is None:
            try:
                await request.body()
                async with request.form() as form:
                    supplied = form.get(CSRF_FORM_FIELD)
            except Exception:
                supplied = None

        if (not expected or not isinstance(supplied, str) or not supplied.isascii()
                or not secrets.compare_digest(expected, supplied)):
            return HTMLResponse("잘못된 요청입니다. 페이지를 새로고침한 뒤 다시 시도해 주세요.", status_code=403)
    return await call_next(request)


# SessionMiddleware must be registered after the custom HTTP middleware above so
# request.session is available inside school_exam_lock_middleware and
# csrf_protection_middleware. In FastAPI/Starlette, middleware added later wraps
# middleware added earlier.
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SESSION_SECRET_KEY") or secrets.token_urlsafe(64),
    max_age=SESSION_MAX_AGE_SECONDS,
    same_site="lax",
    https_only=os.getenv("SESSION_COOKIE_SECURE", "0").lower() in {"1", "true", "yes", "on"},
)


# Include CSRF failures and school redirects in the response policy.
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    path = request.url.path
    auth = path in {"/login", "/login/otp", "/register", "/register/send", "/change-password",
                    "/account/confirm", "/account/reset", "/account/email"}
    request.state.auth_page = auth
    nonce = request.state.script_nonce = secrets.token_urlsafe(24)
    response = await call_next(request)
    preview = getattr(request.state, "appearance_preview", None) is not None
    frame_source = "'self'" if path == "/admin/appearance" else "'none'"
    ancestors = "'self'" if preview else "'none'"
    scripts = f"'nonce-{nonce}'" + ("" if auth else " 'self'")
    response.headers["Content-Security-Policy"] = (
        f"default-src 'self'; script-src {scripts}; script-src-attr 'none'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
        f"frame-src {frame_source}; frame-ancestors {ancestors}"
    )
    response.headers["X-Frame-Options"] = "SAMEORIGIN" if preview else "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer" if auth else "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


@app.api_route("/.well-known/security.txt", methods=["GET", "HEAD"], include_in_schema=False)
def public_security_contact():
    address = signup.address(os.getenv("OJ_SECURITY_EMAIL", signup.CONTACT))
    if not address:
        raise HTTPException(503, "Security contact not configured")
    return PlainTextResponse(
        f"Contact: mailto:{quote(address, safe='@+')}\n"
        "Expires: 2027-12-20T00:00:00Z\n"
        "Preferred-Languages: ko, en\n",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
def crawler_policy():
    return PlainTextResponse(
        "User-agent: *\nDisallow: /admin\nDisallow: /api/\nDisallow: /account/\n"
        "Disallow: /messages\nDisallow: /login\nDisallow: /register\n"
    )


def today_start() -> datetime:
    """KST 기준 오늘 00:00을 DB 저장 기준인 UTC naive datetime으로 변환한다."""
    today_kst = datetime.now(APP_TIMEZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    return today_kst.astimezone(timezone.utc).replace(tzinfo=None)


def judgeable_problem_query(db: Session, user: Optional[User]):
    query = db.query(Problem).filter(Problem.is_contest_only == False, Problem.is_judge_ready == True)  # noqa: E712
    if not (user and user.is_admin):
        query = query.filter(Problem.is_public == True)
    return query


def home_today_submission_count(db: Session) -> int:
    return db.query(Submission).filter(Submission.created_at >= today_start()).count()


def home_recent_submission_logs(db: Session, user: Optional[User] = None, limit: int = 4) -> list[dict]:
    submissions = visible_submissions_query(db, user).options(joinedload(Submission.user), joinedload(Submission.problem)).order_by(Submission.id.desc()).limit(limit).all()
    logs = []
    for submission in submissions:
        username = display_username(submission.user) if submission.user else "guest"
        title = problem_title(submission.problem) if submission.problem else f"문제 {submission.problem_id}"
        code = verdict_code(submission)
        logs.append({
            "id": submission.id,
            "username": username,
            "user_profile_url": f"/users/{submission.user.username}" if submission.user and not getattr(submission.user, "is_deleted", False) else "",
            "problem_id": submission.problem_id,
            "problem_title": title,
            "language": language_label(submission.language),
            "time": format_kst(submission.created_at)[5:19],
            "result": result_label(code),
            "result_code": code,
        })
    return logs


def problem_statement_excerpt(problem: Problem, max_length: int = 180) -> str:
    text = authoring.summary(problem.description) or ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return "문제 지문이 아직 작성되지 않았습니다."
    if len(text) > max_length:
        return text[:max_length].rstrip() + "..."
    return text


def home_problem_tag_names(db: Session, problem: Problem) -> str:
    mapping = {tag.key: tag.name for tag in db.query(AlgorithmTag).filter(AlgorithmTag.is_active == True).all()}  # noqa: E712
    names = []
    for key in [token.strip() for token in (problem.tags or "").split(",") if token.strip()]:
        names.append(mapping.get(key, key))
    return ", ".join(names) if names else "태그 없음"


def recommended_home_problems(db: Session, user: Optional[User], limit: int = 4) -> list[dict]:
    base_query = judgeable_problem_query(db, user)
    solved_ids: set[int] = set()
    tag_score: dict[str, int] = {}
    max_allowed_tier = 2
    highest_solved_tier = 0

    if user:
        solved_rows = (
            db.query(Problem.id, Problem.tags, Problem.tier)
            .join(Submission, Submission.problem_id == Problem.id)
            .filter(Submission.user_id == user.id, Submission.result == "AC", Problem.is_contest_only == False)  # noqa: E712
            .distinct()
            .all()
        )
        solved_ids = {row.id for row in solved_rows}
        highest_solved_tier = max([int(row.tier or 0) for row in solved_rows] or [0])
        # 추천 난이도 상한: AC한 문제 중 최고 티어보다 1단계 높은 문제까지
        # AC 기록이 없으면 Bronze IV 수준까지 노출한다.
        max_allowed_tier = min(30, highest_solved_tier + 1) if highest_solved_tier > 0 else 2
        for row in solved_rows:
            for key in [token.strip() for token in (row.tags or "").split(",") if token.strip()]:
                tag_score[key] = tag_score.get(key, 0) + 1
        if solved_ids:
            base_query = base_query.filter(~Problem.id.in_(solved_ids))
    else:
        max_allowed_tier = 2

    base_query = base_query.filter(Problem.tier <= max_allowed_tier)
    candidates = base_query.order_by(Problem.id.desc()).limit(120).all()
    if not candidates:
        return []

    tag_name_map = {tag.key: tag.name for tag in db.query(AlgorithmTag).filter(AlgorithmTag.is_active == True).all()}  # noqa: E712

    def candidate_score(problem: Problem) -> tuple[int, int, int]:
        keys = [token.strip() for token in (problem.tags or "").split(",") if token.strip()]
        tag_points = max([tag_score.get(key, 0) for key in keys] or [0])
        if highest_solved_tier > 0 and problem.tier:
            tier_points = max(0, 10 - abs(int(problem.tier or 0) - min(max_allowed_tier, highest_solved_tier)))
        else:
            tier_points = max(0, int(problem.tier or 0))
        return (tag_points, tier_points, problem.id)

    selected = sorted(candidates, key=candidate_score, reverse=True)[:limit]
    result = []
    for problem in selected:
        keys = [token.strip() for token in (problem.tags or "").split(",") if token.strip()]
        first_tag = tag_name_map.get(keys[0], keys[0]) if keys else "태그 없음"
        if user and candidate_score(problem)[0] > 0:
            match = "자주 푼 태그"
        elif user and highest_solved_tier > 0 and int(problem.tier or 0) == max_allowed_tier:
            match = "최고 티어 +1 도전"
        elif user and highest_solved_tier > 0:
            match = "해결 티어 범위"
        else:
            match = "입문 추천"
        solved_count = (
            db.query(Submission.user_id)
            .filter(Submission.problem_id == problem.id, Submission.result == "AC")
            .distinct()
            .count()
        )
        result.append({"problem": problem, "tag": first_tag, "match": match, "solved_count": solved_count})
    return result


def active_home_contests(db: Session, user: Optional[User], limit: int = 2) -> list[Contest]:
    current = now()
    query = db.query(Contest).filter(Contest.end_time >= current, Contest.is_ended == False)  # noqa: E712
    if not (user and user.is_admin):
        query = query.filter(Contest.is_public == True)
    return query.order_by(Contest.start_time.asc(), Contest.end_time.asc()).limit(limit).all()


def home_learning(db: Session, user: Optional[User]):
    if not user:
        return None, 0
    # Match the profile's rated problem set and 06:00 KST day boundary.
    accepted = db.query(Submission).filter(
        Submission.user_id == user.id, Submission.problem.has(Problem.is_contest_only.is_(False)), Submission.result == "AC"
    )
    dates = {streak_day_key(t) for t, in accepted.with_entities(Submission.created_at) if t}
    today = (datetime.now(APP_TIMEZONE) - timedelta(hours=6)).date()
    # Resume only ordinary practice on currently public, judgeable problems.
    last = (
        db.query(Submission.problem_id, Submission.language, Submission.created_at, Problem.title, Problem.tier)
        .join(Problem, Submission.problem_id == Problem.id)
        .filter(Submission.user_id == user.id, Submission.contest_id.is_(None),
                Submission.practice_id.is_(None), Problem.is_public.is_(True),
                Problem.is_contest_only.is_(False), Problem.is_judge_ready.is_(True),
                ~Problem.id.in_(accepted.with_entities(Submission.problem_id)))
        .order_by(Submission.id.desc()).first()
    )
    return last, current_solve_streak(dates, today)


@app.get("/", response_class=HTMLResponse)
def site_home(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    recent_problems = judgeable_problem_query(db, user).order_by(Problem.id.desc()).limit(6).all()
    recommended_problems = recommended_home_problems(db, user, limit=4)
    recent_contests = active_home_contests(db, user, limit=2)
    notices = db.query(BoardPost).filter(BoardPost.board_scope == "site", BoardPost.board_type == "notice").order_by(BoardPost.is_pinned.desc(), BoardPost.id.desc()).limit(5).all()
    board_posts = db.query(BoardPost).filter(BoardPost.board_scope == "site", BoardPost.board_type != "notice").order_by(BoardPost.id.desc()).limit(5).all()
    queue_status = front_queue_status(db)
    profile_summary = user_rating_summary(db, user) if user else None
    profile_progress = rating_progress_summary(profile_summary["rating"]) if profile_summary else None
    resume, streak = home_learning(db, user)
    context = {
        "resume": resume,
        "streak": streak,
        "request": request,
        "user": user,
        "recent_problems": recent_problems,
        "recommended_problems": recommended_problems,
        "recent_contests": recent_contests,
        "notices": notices,
        "board_posts": board_posts,
        "recent_submission_logs": home_recent_submission_logs(db, user),
        "judgeable_problem_count": judgeable_problem_query(db, user).count(),
        "today_submission_count": home_today_submission_count(db),
        "online_user_count": count_active_visitors(),
        "queue_status": queue_status,
        "profile_summary": profile_summary,
        "profile_progress": profile_progress,
        "now": now(),
        "problem_statement_excerpt": problem_statement_excerpt,
    }
    return templates.TemplateResponse("home.html", context)


def front_queue_status(db: Session) -> dict:
    queued_judge = db.query(JudgeJob).filter(JudgeJob.job_type == "judge", JudgeJob.status == "QUEUED").count()
    running_judge = db.query(JudgeJob).filter(JudgeJob.job_type == "judge", JudgeJob.status == "RUNNING").count()
    queued_rejudge = db.query(JudgeJob).filter(JudgeJob.job_type == "rejudge", JudgeJob.status == "QUEUED").count()
    running_rejudge = db.query(JudgeJob).filter(JudgeJob.job_type == "rejudge", JudgeJob.status == "RUNNING").count()
    waiting_submissions = db.query(Submission).filter(Submission.result == "WAITING").count()
    active_workers = _active_worker_count(db)
    total = max(queued_judge + running_judge + queued_rejudge + running_rejudge + waiting_submissions, 1)
    return {
        "normal": {"queued": queued_judge, "running": running_judge, "width": min(100, round(((queued_judge + running_judge) / total) * 100))},
        "rejudge": {"queued": queued_rejudge, "running": running_rejudge, "width": min(100, round(((queued_rejudge + running_rejudge) / total) * 100))},
        "waiting": {"count": waiting_submissions, "width": min(100, round((waiting_submissions / total) * 100))},
        "active_workers": active_workers,
        "healthy": active_workers > 0,
    }


def active_front_contest(db: Session, user: Optional[User]) -> Optional[Contest]:
    current = now()
    query = db.query(Contest).filter(Contest.start_time <= current, Contest.end_time >= current, Contest.is_ended == False)  # noqa: E712
    if not (user and user.is_admin):
        query = query.filter(Contest.is_public == True)
    return query.order_by(Contest.end_time.asc(), Contest.id.desc()).first()


@app.get("/api/worker-count")
def worker_count(db: Session = Depends(get_db)):
    return {"queue": {"active_workers": _active_worker_count(db)}}


@app.get("/api/front-status")
def api_front_status(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    contest = active_front_contest(db, user)
    queue = front_queue_status(db)
    return {
        "queue": queue,
        "contest": {
            "exists": contest is not None,
            "title": contest.title if contest else "진행 중인 대회가 없습니다",
        },
    }


@app.get("/api/active-heartbeat")
def api_active_heartbeat(request: Request):
    return {"online_user_count": register_active_visitor(request)}

@app.get("/api/home-status")
def api_home_status(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    return {
        "judgeable_problem_count": judgeable_problem_query(db, user).count(),
        "today_submission_count": home_today_submission_count(db),
        "online_user_count": count_active_visitors(),
        "queue": front_queue_status(db),
        "recent_submissions": home_recent_submission_logs(db, user),
    }


@app.get("/study")
def study(request: Request, problem: int = Query(0, ge=0, le=2147483647), shelf: str = "",
          db: Session = Depends(get_db)):
    user = require_login(request, db)
    saved = db.query(StudyEntry, Problem).join(Problem).filter(
        StudyEntry.user_id == user.id, Problem.is_public.is_(True), Problem.is_contest_only.is_(False)
    ).order_by(StudyEntry.shelf, Problem.id).all()
    attempts = regular_submissions(db.query(
        Submission.problem_id, func.max(Submission.id),
        func.max(case((Submission.result == "AC", 1), else_=0)),
    )).filter(Submission.user_id == user.id).group_by(Submission.problem_id).all()
    solved = {pid for pid, _, ac in attempts if ac}
    latest = {pid: sid for pid, sid, ac in attempts if not ac}
    review = db.query(Problem).filter(Problem.id.in_(latest.keys())).all() if latest else []
    review.sort(key=lambda p: latest[p.id], reverse=True)
    selected = db.query(Problem).filter_by(id=problem, is_public=True, is_contest_only=False).first() if problem else None
    if problem and not selected:
        raise HTTPException(404)
    shelves = sorted({entry.shelf for entry, _ in saved})
    return templates.TemplateResponse("study.html", {
        "request": request, "user": user, "selected": selected, "shelves": shelves, "shelf": shelf,
        "saved": [(e, p) for e, p in saved if not shelf or e.shelf == shelf],
        "solved": solved, "review": review, "latest": latest,
    }, headers={"Cache-Control": "no-store"})


@app.post("/study")
def save_study(request: Request, problem_id: int = Form(..., ge=1, le=2147483647),
               shelf: str = Form(..., max_length=50), memo: str = Form("", max_length=4000),
               action: str = Form("add"), db: Session = Depends(get_db)):
    user = require_login(request, db)
    shelf = shelf.strip()
    if not shelf or action not in {"add", "remove", "save"}:
        raise HTTPException(400, "문제집 이름과 작업을 확인하세요.")
    if not db.query(Problem).filter_by(id=problem_id, is_public=True, is_contest_only=False).first():
        raise HTTPException(404)
    entry = db.get(StudyEntry, (user.id, problem_id, shelf))
    if action == "remove":
        if entry:
            db.delete(entry)
    elif entry:
        if action == "save":
            entry.memo = memo
        else:
            raise HTTPException(409, "이미 이 문제집에 있는 문제입니다. 기존 메모에서 수정해 주세요.")
    elif action == "add":
        db.add(StudyEntry(user_id=user.id, problem_id=problem_id, shelf=shelf, memo=memo))
    else:
        raise HTTPException(404)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "이미 등록했거나 삭제된 문제입니다.")
    return RedirectResponse("/study" if action == "remove" else "/study?" + urlencode({"shelf": shelf}), 303)


@app.get("/problems", response_class=HTMLResponse)
def index(request: Request, q: str = "", difficulty: str = "", tag: str = "", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    query = db.query(Problem).filter(Problem.is_contest_only == False)
    if not (user and user.is_admin):
        query = query.filter(Problem.is_public == True)
    if q.strip():
        raw_q = q.strip()
        keyword = f"%{raw_q}%"
        conditions = [Problem.title.ilike(keyword), Problem.tags.ilike(keyword), Problem.source.ilike(keyword), Problem.problem_author.ilike(keyword), Problem.error_finder.ilike(keyword), Problem.typo_finder.ilike(keyword)]
        if raw_q.isdigit():
            conditions.append(Problem.id == int(raw_q))
        query = query.filter(or_(*conditions))
    if tag.strip():
        tag_key = normalize_algorithm_tag_key(tag.strip())
        query = query.filter(Problem.tags.ilike(f"%{tag_key}%"))
    problems = query.order_by(Problem.id.asc()).all()
    problem_tags_display = problem_tag_display_map(db, problems)
    algorithm_tags = db.query(AlgorithmTag).filter(AlgorithmTag.is_active == True).order_by(AlgorithmTag.order_index.asc(), AlgorithmTag.name.asc()).all()  # noqa: E712
    queue_status = front_queue_status(db)
    states = {}
    if user:
        attempts = db.query(Submission.problem_id, Submission.result).filter(
            Submission.user_id == user.id
        ).distinct()
        for pid, verdict in attempts:
            if verdict == "AC":
                states[pid] = "solved"
            else:
                states.setdefault(pid, "tried")
    return templates.TemplateResponse("index.html", {
        "request": request,
        "user": user,
        "problems": problems,
        "q": q,
        "tag": tag,
        "algorithm_tags": algorithm_tags,
        "problem_tags_display": problem_tags_display,
        "queue_status": queue_status,
        "states": states,
        "stats": catalog_stats(db),
    })


def normalize_board_type(board_type: str, *, group: bool = False, allow_all: bool = False) -> str:
    allowed = GROUP_BOARD_WRITE_TYPES if group else BOARD_TYPES
    if allow_all and board_type == "all":
        return board_type
    if board_type not in allowed or board_type == "all":
        raise HTTPException(status_code=404, detail="Board not found")
    return board_type


def can_manage_board_post(user: Optional[User], post: BoardPost) -> bool:
    if user is None:
        return False
    if user.is_admin or post.author_id == user.id:
        return True
    return False


def can_manage_group_board_post(user: Optional[User], group: Group, post: BoardPost) -> bool:
    if user is None:
        return False
    return user.is_admin or post.author_id == user.id or user_can_manage_group(user, group)


@app.get("/boards", response_class=HTMLResponse)
def boards_redirect():
    return RedirectResponse(url="/boards/all", status_code=303)


def question_context(db, post, user):
    if post.board_type != "question" or not post.related_problem_id:
        return {}
    problem = db.query(Problem).filter_by(id=post.related_problem_id, is_public=True, is_contest_only=False).first()
    if not problem:
        return {}
    submission = public_question_submission(db, post.author_id, problem.id, post.related_submission_id)
    return {"linked_problem": problem, "linked_submission": submission if user else None}


def public_question_submission(db, author_id, problem_id, submission_id):
    if not submission_id:
        return None
    return db.query(Submission).join(Problem).filter(
        Submission.id == submission_id, Submission.problem_id == problem_id,
        Submission.user_id == author_id, Submission.contest_id.is_(None), Submission.practice_id.is_(None),
        Submission.visibility == "public", Submission.judge_status == "DONE",
        Problem.is_public.is_(True), Problem.is_contest_only.is_(False),
        Problem.force_private_submission.is_(False),
    ).first()


def set_question_links(db, post, user, problem_number, submission_number):
    if post.board_type != "question":
        post.related_problem_id = post.related_submission_id = post.accepted_comment_id = None
        return
    if post.author_id != user.id:
        return
    def number(value):
        if not value.strip():
            return None
        if not re.fullmatch(r"[1-9][0-9]{0,8}", value.strip()):
            raise HTTPException(400, "번호를 확인해 주세요.")
        return int(value)

    pid, sid = number(problem_number), number(submission_number)
    if pid and not db.query(Problem).filter_by(id=pid, is_public=True, is_contest_only=False).first():
        raise HTTPException(400, "공개된 일반 문제만 연결할 수 있습니다.")
    if sid and not public_question_submission(db, user.id, pid, sid):
        raise HTTPException(400, "해당 문제에 공개로 제출한 내 일반 제출만 연결할 수 있습니다.")
    if (pid, sid) != (post.related_problem_id, post.related_submission_id):
        post.accepted_comment_id = None
    post.related_problem_id, post.related_submission_id = pid, sid


@app.post("/boards/posts/{post_id}/answer")
def choose_answer(post_id: int, request: Request, comment_id: int = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    post = db.query(BoardPost).filter_by(id=post_id, board_type="question", author_id=user.id).with_for_update().first()
    if not post:
        raise HTTPException(403)
    url = f"/boards/posts/{post.id}"
    if post.board_scope == "group":
        group = db.get(Group, post.group_id)
        if not group or not (is_group_member(user, group) or user_can_manage_group(user, group)):
            raise HTTPException(403)
        url = f"/groups/{group.id}/board/{post.id}"
    if comment_id:
        answer = db.query(BoardComment).filter_by(id=comment_id, post_id=post.id).first()
        if not answer or answer.author_id == user.id:
            raise HTTPException(400, "다른 회원이 이 질문에 남긴 답변을 선택하세요.")
    post.accepted_comment_id = comment_id or None
    db.commit()
    return RedirectResponse(url, status_code=303)


@app.post("/writing/preview", response_class=HTMLResponse)
def preview_writing(request: Request, source: str = Form(""), blocks: bool = Form(False),
                    statement: bool = Form(False), db: Session = Depends(get_db)):
    require_login(request, db)
    if len(source) > authoring.LIMIT:
        raise HTTPException(413)
    render = statement_text if statement else rich_text
    parts = split_blocks(source) if blocks else [source]
    return HTMLResponse("<hr>".join(str(render(part)) for part in parts),
                        headers={"Cache-Control": "no-store"})


@app.get("/boards/{board_type}", response_class=HTMLResponse)
def board_list(board_type: str, request: Request, problem: str = "", unanswered: bool = False, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    board_type = normalize_board_type(board_type, allow_all=True)
    query = db.query(BoardPost).filter(BoardPost.board_scope == "site")
    if board_type != "all":
        query = query.filter(BoardPost.board_type == board_type)
    problem = int(problem) if re.fullmatch(r"[1-9][0-9]{0,8}", problem) else 0
    if board_type == "question":
        if problem:
            query = query.filter(BoardPost.related_problem_id == problem)
        if unanswered:
            query = query.filter(BoardPost.accepted_comment_id.is_(None))
    suggested = request.query_params.get("submission", "")
    linked = None
    if board_type == "question" and user and problem and re.fullmatch(r"[1-9][0-9]{0,8}", suggested):
        linked = public_question_submission(db, user.id, problem, int(suggested))
    posts = query.order_by(BoardPost.is_pinned.desc(), BoardPost.id.desc()).all()
    can_write = user is not None and board_type != "all" and (board_type != "notice" or user.is_admin)
    return templates.TemplateResponse("board_list.html", {"request": request, "user": user, "board_type": board_type, "board_name": BOARD_TYPES[board_type], "posts": posts, "problem_filter": problem, "suggested": linked, "unanswered": unanswered, "can_write": can_write, "board_types": BOARD_TYPES})


@app.post("/boards/{board_type}/new")
def create_board_post(board_type: str, request: Request, title: str = Form(...), content: str = Form(""), is_pinned: str | None = Form(None), problem_number: str = Form(""), submission_number: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    board_type = normalize_board_type(board_type)
    if board_type == "all":
        raise HTTPException(status_code=400, detail="전체 탭에는 글을 직접 작성할 수 없습니다.")
    if board_type == "notice" and not user.is_admin:
        raise HTTPException(status_code=403, detail="공지사항은 관리자만 작성할 수 있습니다.")
    post = BoardPost(board_scope="site", board_type=board_type, display_number=next_board_post_display_number(db, board_scope="site"), author_id=user.id, title=title.strip()[:200], content=content, is_pinned=(is_pinned == "on" and user.is_admin))
    db.add(post)
    set_question_links(db, post, user, problem_number, submission_number)
    db.commit()
    return RedirectResponse(url=f"/boards/posts/{post.id}", status_code=303)


@app.get("/boards/posts/{post_id}", response_class=HTMLResponse)
def board_post_detail(post_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "site").first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    comments = db.query(BoardComment).filter(BoardComment.post_id == post.id).order_by(BoardComment.id.asc()).all()
    return templates.TemplateResponse("board_post.html", {"request": request, "user": user, "post": post, "board_name": BOARD_TYPES.get(post.board_type, post.board_type), "can_manage_post": can_manage_board_post(user, post), "comments": comments, **question_context(db, post, user)})


@app.post("/boards/posts/{post_id}/edit")
def edit_board_post(post_id: int, request: Request, title: str = Form(...), content: str = Form(""), is_pinned: str | None = Form(None), problem_number: str = Form(""), submission_number: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "site").first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not can_manage_board_post(user, post):
        raise HTTPException(status_code=403, detail="Permission denied")
    if post.board_type == "notice" and not user.is_admin:
        raise HTTPException(status_code=403, detail="공지사항은 관리자만 수정할 수 있습니다.")
    post.title = title.strip()[:200]
    post.content = content
    if user.is_admin:
        post.is_pinned = is_pinned == "on"
    set_question_links(db, post, user, problem_number, submission_number)
    db.commit()
    return RedirectResponse(url=f"/boards/posts/{post.id}", status_code=303)


@app.post("/boards/posts/{post_id}/delete")
def delete_board_post(post_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "site").first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not can_manage_board_post(user, post):
        raise HTTPException(status_code=403, detail="Permission denied")
    board_type = post.board_type
    db.query(BoardComment).filter(BoardComment.post_id == post.id).delete()
    db.delete(post)
    db.commit()
    return RedirectResponse(url=f"/boards/{board_type}", status_code=303)


@app.post("/boards/posts/{post_id}/comments")
def create_board_comment(post_id: int, request: Request, content: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "site").first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not content.strip():
        return RedirectResponse(url=f"/boards/posts/{post.id}", status_code=303)
    db.add(BoardComment(post_id=post.id, author_id=user.id, content=content.strip()))
    db.commit()
    return RedirectResponse(url=f"/boards/posts/{post.id}", status_code=303)


@app.post("/boards/posts/{post_id}/comments/{comment_id}/delete")
def delete_board_comment(post_id: int, comment_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    comment = db.query(BoardComment).filter(BoardComment.id == comment_id, BoardComment.post_id == post_id).first()
    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "site").with_for_update().first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not (user.is_admin or comment.author_id == user.id):
        raise HTTPException(status_code=403, detail="Permission denied")
    if post.accepted_comment_id == comment.id:
        post.accepted_comment_id = None
    db.delete(comment)
    db.commit()
    return RedirectResponse(url=f"/boards/posts/{post_id}", status_code=303)


@app.get("/terms", response_class=HTMLResponse)
@app.get("/privacy", response_class=HTMLResponse)
@app.get("/rules", response_class=HTMLResponse)
def policy_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse("policy.html", {
        "request": request, "user": get_current_user(request, db), "policy": request.url.path,
    })


def signup_page(request, kind="normal", **fields):
    today = now().date()
    return templates.TemplateResponse("register.html", {
        "request": request, "user": None, "kind": kind, "today": today,
        "cutoff": signup.age_cutoff(today), **fields,
    })


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request, kind: str = "normal", db: Session = Depends(get_db)):
    if get_current_user(request, db):
        return RedirectResponse("/", status_code=303)
    return signup_page(request, kind if kind in {"guardian", "consent"} else "normal",
                       finish=kind == "guardian")


@app.post("/register/send")
def send_signup_code(request: Request, email: str = Form(""), kind: str = Form("normal"),
                     mail_consent: str = Form(""), birth_date: str = Form(""), db: Session = Depends(get_db)):
    if get_current_user(request, db) or kind not in {"normal", "consent"}:
        raise HTTPException(status_code=403)
    recipient = signup.address(email)
    if kind == "normal":
        age_group = signup.check_birth_date(birth_date, now().date())
        if age_group == "invalid":
            return signup_page(request, error="올바른 생년월일을 입력해 주세요.")
        if age_group == "guardian":
            return signup_page(request, "consent", error="만 14세 미만은 법정대리인과 함께 가입해 주세요.")
    if not recipient or mail_consent != signup.VERSION:
        return signup_page(request, kind, error="이메일 주소와 필수 확인 항목을 다시 확인해 주세요.")
    try:
        sent = signup.issue(db, recipient, request.client.host if request.client else "", kind, utc_now())
    except signup.DeliveryError:
        return signup_page(request, kind, error="메일을 보내지 못했어요. 잠시 후 다시 시도하거나 운영팀에 문의해 주세요.")
    if not sent:
        return signup_page(request, kind, email=recipient, error="메일 요청이 많아요. 1분 후 다시 시도해 주세요. 주소당 한 시간에 5회까지 보낼 수 있어요.")
    return signup_page(request, kind, email=recipient, finish=True)


@app.get("/admin/guardians", response_class=HTMLResponse)
def guardian_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse("guardians.html", {"request": request, "user": require_admin(request, db)})


@app.post("/admin/guardians")
def approve_guardian(request: Request, email: str = Form(""), reference: str = Form(""),
                     relationship: str = Form(""),
                     confirmed: str = Form(""), db: Session = Depends(get_db)):
    admin = require_admin(request, db)
    recipient = signup.address(email)
    now_utc = utc_now()
    if (not recipient or confirmed != "yes" or relationship not in {"school", "in_person"}
            or not signup.consume(db, recipient, "consent", reference, now_utc)):
        raise HTTPException(status_code=400, detail="회신 주소와 유효한 요청 번호, 확인 항목을 점검해 주세요.")
    audit_log(db, request, admin, "guardian_approval", "signup", None, f"법정대리인 회신 및 관계 확인 · {relationship} · {signup.VERSION}")
    try:
        signup.issue(db, recipient, request.client.host if request.client else "", "guardian", now_utc, admin.id)
    except signup.DeliveryError:
        raise HTTPException(status_code=503, detail="발송 실패. 메일 설정을 확인하고 새 동의 요청부터 진행해 주세요.")
    return RedirectResponse("/admin/guardians?sent=1", status_code=303)


@app.post("/register")
def register(request: Request, username: str = Form(...), password: str = Form(...),
             password_confirm: str = Form(""), email: str = Form(""), code: str = Form(""),
             kind: str = Form("normal"), age: str = Form(""), terms: str = Form(""), rules: str = Form(""),
             privacy: str = Form(""), db: Session = Depends(get_db)):
    if get_current_user(request, db) or kind not in {"normal", "guardian"}:
        raise HTTPException(status_code=403)
    username = username.strip()
    recipient = signup.address(email)

    def error(message):
        return signup_page(request, kind, finish=True, email=recipient, username=username, error=message)

    invalid = validate_username_value(username) or validate_password_value(password)
    if invalid:
        return error(invalid)
    if password != password_confirm:
        return error("비밀번호가 일치하지 않습니다.")
    if kind == "normal" and age != "14":
        return error("만 14세 이상임을 확인해야 일반 가입을 완료할 수 있어요.")
    if not all(value == signup.VERSION for value in (terms, rules, privacy)):
        return error("최신 약관, 개인정보 수집·이용 안내와 이용 규칙을 각각 확인해 주세요.")
    if not recipient or not code.strip():
        return error("이메일 주소와 인증 코드를 확인해 주세요.")
    stamp = utc_now()
    proof = signup.consume(db, recipient, kind, code, stamp)
    if not proof:
        return error("인증 코드가 올바르지 않거나 만료되었어요. 가장 최근에 받은 코드를 확인해 주세요.")
    if db.query(User).filter_by(username=username).first():
        db.rollback()
        return error("이미 존재하는 아이디입니다.")
    if kind == "normal" and db.query(User).filter(func.lower(User.email) == recipient).first():
        db.commit()
        return signup_page(request, error="이미 가입한 이메일입니다. 로그인하거나 운영팀에 문의해 주세요.")
    account = User(username=username, password_hash=hash_password(password), is_admin=False,
                   email_verified_at=stamp, policy_version=signup.VERSION, policy_accepted_at=stamp)
    if kind == "guardian":
        account.guardian_email = recipient
        account.guardian_checked_by = proof.checked_by
        account.guardian_checked_at = proof.created_at
    else:
        account.email = recipient
    db.add(account)
    access.revoke(db, request)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return error("아이디 또는 이메일이 이미 사용 중입니다.")
    request.session.clear()
    return RedirectResponse(url="/login?registered=1", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    if request.session.get("pending_login"):
        access.cancel_challenge(db, request)
        db.commit()
    return templates.TemplateResponse("login.html", {"request": request, "user": get_current_user(request, db), "error": request.query_params.get("error", "")})


def auth_error(request, wait, user=None):
    message = (f"로그인 시도가 많습니다. {wait}초 후에 다시 시도해 주세요." if wait else
               "본인 확인 정보를 확인해 주세요." if user else "아이디 또는 비밀번호를 확인해 주세요.")
    return templates.TemplateResponse("confirm_admin.html" if user else "login.html",
        {"request": request, "user": user, "error": message},
        status_code=429 if wait else 200,
        headers={"Retry-After": str(wait)} if wait else {})


@app.post("/login")
def login(request: Request, username: str = Form(..., max_length=128),
          password: str = Form(..., max_length=1024), remember_me: Optional[str] = Form(None),
          db: Session = Depends(get_db)):
    access.cancel_challenge(db, request)
    user, wait = access.password_check(db, request, username, password, utc_now())
    if not user:
        return auth_error(request, wait)
    if password_hash_needs_upgrade(user.password_hash):
        user.password_hash = hash_password(password)
    if access.factor_key(user) is not None:
        access.begin_challenge(db, request, user, utc_now())
        return templates.TemplateResponse("login.html", {"request": request, "user": None, "otp_step": True})
    return complete_login(db, request, user, remember_me)


@app.post("/login/otp")
def login_otp(request: Request, otp: str = Form("", max_length=16), db: Session = Depends(get_db)):
    user, retry = access.finish_challenge(db, request, otp.strip(), utc_now())
    if user:
        return complete_login(db, request, user, False)
    return templates.TemplateResponse("login.html", {
        "request": request, "user": None, "otp_step": retry,
        "error": "인증 앱의 새 코드를 확인해 주세요." if retry else "인증이 만료됐어요. 처음부터 다시 로그인해 주세요.",
    }, status_code=401)


def complete_login(db, request, user, remember_me):
    access.clear_failures(db, user)
    access.revoke(db, request)
    old_csrf_token = request.session.get(CSRF_SESSION_KEY)
    old_active_visitor_id = request.session.get(ACTIVE_VISITOR_SESSION_KEY)
    if old_active_visitor_id:
        ACTIVE_VISITORS.pop(active_guest_key(str(old_active_visitor_id)), None)
    request.session.clear()
    request.session[CSRF_SESSION_KEY] = old_csrf_token or secrets.token_urlsafe(32)
    request.session[ACTIVE_VISITOR_SESSION_KEY] = old_active_visitor_id or secrets.token_urlsafe(16)
    request.session["user_id"] = user.id
    request.session["credential"] = signup.credential(user)
    request.session["username"] = user.username
    request.session["is_admin"] = user.is_admin
    remember = bool(remember_me) and not user.is_admin
    lifetime = SESSION_REMEMBER_SECONDS if remember else SESSION_NORMAL_SECONDS
    request.session["remember_me"] = remember
    request.session["login_expires_at"] = session_expiry_at(lifetime)
    access.issue(db, request, user, utc_now(), lifetime)
    ACTIVE_VISITORS[active_user_key(user.id)] = time.time()
    audit_log(db, request, user, "login", "user", user.id, "로그인")
    db.commit()
    if getattr(user, "must_change_password", False):
        return RedirectResponse(url="/change-password", status_code=303)
    return RedirectResponse(url="/", status_code=303)


def require_fresh_admin(request, db):
    user = require_admin(request, db)
    stamp = utc_now()
    session = access.current(db, request, user, stamp)
    if not session or stamp - session.confirmed_at >= access.CONFIRM_FOR:
        raise HTTPException(303, headers={"Location": "/account/confirm"})
    return user


@app.get("/account/confirm")
def confirm_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse("confirm_admin.html", {"request": request, "user": require_admin(request, db)})


@app.post("/account/confirm")
def confirm_admin(request: Request, password: str = Form(..., max_length=1024),
                  otp: str = Form("", max_length=16), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    verified, wait = access.authenticate(db, request, user.username, password, otp, utc_now(), expected_id=user.id)
    if not verified:
        return auth_error(request, wait, user)
    # Rotate rather than elevating a copy of the original cookie.
    user = require_admin(request, db)
    stamp = utc_now()
    session = access.current(db, request, user, stamp)
    if not session:
        raise HTTPException(401)
    remaining = (session.expires_at - stamp).total_seconds()
    access.revoke(db, request)
    access.issue(db, request, user, stamp, remaining)
    audit_log(db, request, user, "admin_reauth", "user", user.id, "관리자 본인 확인")
    db.commit()
    return RedirectResponse("/account/email?confirmed=1", 303)


def account_page(request, user=None, **state):
    return templates.TemplateResponse("account.html", {
        "request": request, "user": user, "eligible": signup.verified_account(user), "has_factor": bool(user and access.factor_key(user)), **state},
        headers={"Cache-Control": "no-store"})


def send_reset_code(username, recipient, source):
    # Do not hold up the HTTP response for an account lookup or SMTP.
    with SessionLocal() as db:
        target = db.query(User).filter_by(username=username, email=recipient).first()
        if signup.verified_account(target):
            try:
                signup.issue(db, recipient, source, "reset", utc_now(), binding=signup.credential(target))
            except signup.DeliveryError:
                return


@app.get("/account/reset")
def reset_page(request: Request, db: Session = Depends(get_db)):
    if get_current_user(request, db):
        return RedirectResponse("/account/email", 303)
    return account_page(request)


@app.post("/account/reset")
def reset_password(request: Request, tasks: BackgroundTasks, username: str = Form(...), email: str = Form(...),
                   action: str = Form(...), code: str = Form(""), new_password: str = Form(""),
                   confirm: str = Form(""), db: Session = Depends(get_db)):
    if get_current_user(request, db):
        raise HTTPException(403)
    recipient = signup.address(email)
    if not recipient or len(username) > 50:
        return account_page(request, error="아이디와 이메일 형식을 확인해 주세요.")
    state = dict(username=username, email=recipient, finish=True)
    if action == "send":
        tasks.add_task(send_reset_code, username, recipient, request.client.host if request.client else "")
        return account_page(request, **state)
    error = validate_password_value(new_password)
    if error or new_password != confirm:
        return account_page(request, error=error or "비밀번호가 일치하지 않습니다.", **state)
    target = db.query(User).filter_by(username=username, email=recipient).with_for_update().first()
    if (action != "confirm" or not signup.verified_account(target) or not signup.consume(
            db, recipient, "reset", code, utc_now(), binding=signup.credential(target))):
        return account_page(request, error="계정 정보와 인증번호를 확인하거나 다시 요청해 주세요.", **state)
    access.revoke_all(db, target.id)
    access.revoke(db, request)
    target.password_hash = hash_password(new_password)
    audit_log(db, request, target, "password_recovered", "user", target.id, "이메일 인증 후 비밀번호 재설정")
    db.commit()
    request.session.clear()
    return RedirectResponse("/login?updated=1", 303)


@app.get("/account/email")
def email_page(request: Request, db: Session = Depends(get_db)):
    return account_page(request, require_login(request, db))


@app.post("/account/email")
def change_email(request: Request, action: str = Form(...), email: str = Form(...),
                 password: str = Form(...), code: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    if not signup.verified_account(user):
        raise HTTPException(403)
    recipient = signup.address(email)
    if not recipient or recipient == user.email:
        return account_page(request, user, error="새 이메일 주소를 확인해 주세요.")
    if action == "confirm":
        db.refresh(user, with_for_update=True)
    if (not signup.verified_account(user) or signup.credential(user) != request.session["credential"]
            or not verify_password(password, user.password_hash)):
        return account_page(request, user, error="현재 비밀번호를 확인해 주세요.")
    binding = signup.credential(user)
    if action == "send":
        try:
            if signup.issue(db, recipient, request.client.host if request.client else "",
                            "change_email", utc_now(), binding=binding):
                return account_page(request, user, email=recipient, finish=True)
        except signup.DeliveryError:
            pass
        return account_page(request, user, error="인증번호를 보내지 못했어요. 잠시 후 다시 시도해 주세요.")
    if action != "confirm" or not signup.consume(db, recipient, "change_email", code, utc_now(), binding=binding):
        return account_page(request, user, email=recipient, finish=True, error="인증번호가 잘못됐거나 만료됐어요.")
    if db.query(User).filter(func.lower(User.email) == recipient).first():
        db.commit()
        return account_page(request, user, error="이미 사용 중인 이메일입니다.")
    access.revoke_all(db, user.id)
    user.email, user.email_verified_at = recipient, utc_now()
    user.password_hash = hash_password(password)  # Rotate the session binding even on a later change back.
    audit_log(db, request, user, "email_changed", "user", user.id, "인증 이메일 변경")
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return account_page(request, user, error="이미 사용 중인 이메일입니다.")
    request.session.clear()
    return RedirectResponse("/login?updated=1", 303)


@app.get("/change-password", response_class=HTMLResponse)
def change_password_page(request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    return templates.TemplateResponse("change_password.html", {"request": request, "user": user})


@app.post("/change-password")
def change_password(request: Request, current_password: str = Form(""), new_password: str = Form(...), new_password_confirm: str = Form(...), terms: str = Form(""), rules: str = Form(""), privacy: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    if user.is_admin and not user.must_change_password:
        require_fresh_admin(request, db)
    password_error = validate_password_value(new_password)
    if password_error:
        return templates.TemplateResponse("change_password.html", {"request": request, "user": user, "error": password_error})
    if new_password != new_password_confirm:
        return templates.TemplateResponse("change_password.html", {"request": request, "user": user, "error": "새 비밀번호 확인이 일치하지 않습니다."})
    if not getattr(user, "must_change_password", False) and not verify_password(current_password, user.password_hash):
        return templates.TemplateResponse("change_password.html", {"request": request, "user": user, "error": "현재 비밀번호가 올바르지 않습니다."})
    if user.policy_version == "school-pending":
        if not all(value == signup.VERSION for value in (terms, rules, privacy)):
            return templates.TemplateResponse("change_password.html", {
                "request": request, "user": user, "error": "가입 안내와 약관을 모두 확인해 주세요."})
        user.policy_version = signup.VERSION
        user.policy_accepted_at = utc_now()
    access.revoke_all(db, user.id)
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    request.session["credential"] = signup.credential(user)
    remaining = (parse_session_expiry(request.session["login_expires_at"]) - now()).total_seconds()
    access.issue(db, request, user, utc_now(), max(0, remaining))
    db.commit()
    return RedirectResponse(url="/", status_code=303)


@app.post("/logout")
@app.post("/account/logout-all")
def logout(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    lock = get_active_school_exam_lock(db, user)
    if lock is not None:
        return RedirectResponse(url=f"/contests/{lock['contest'].id}", status_code=303)
    if user and request.url.path == "/account/logout-all":
        access.revoke_all(db, user.id)
        audit_log(db, request, user, "logout_all", "user", user.id, "모든 기기 로그아웃")
    else:
        access.revoke(db, request)
    db.commit()
    unregister_active_visitor(request)
    request.session.clear()
    response = RedirectResponse(url="/", status_code=303)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/problems/{problem_id}", response_class=HTMLResponse)
def problem_detail(problem_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    if problem.is_contest_only:
        raise HTTPException(status_code=404, detail="Problem not found")
    if not problem.is_public and not (user and user.is_admin):
        raise HTTPException(status_code=404, detail="Problem not found")
    return templates.TemplateResponse("problem.html", {"request": request, "user": user, "problem": problem, "contest": None, "link": None, "now": now(), "language_options": language_options_for_problem(problem), "problem_tag_names": problem_tag_names(db, problem)})


def validate_target(db, user, problem_id, language, code, contest_id, practice_id):
    if contest_id is not None and practice_id is not None:
        raise HTTPException(400, "대회와 과제는 함께 지정할 수 없습니다.")
    if not code.strip() or "\x00" in code:
        raise HTTPException(400, "실행할 코드를 확인해 주세요.")
    language = normalize_language(language)
    validate_submission_payload(language, code)
    current = now()
    if user.submit_banned_until is not None and user.submit_banned_until > current:
        raise HTTPException(status_code=403, detail=f"제출 제한 중입니다. 제한 종료: {user.submit_banned_until}")

    exam_lock = get_active_school_exam_lock(db, user)
    if exam_lock is not None and contest_id != exam_lock["contest"].id:
        raise HTTPException(status_code=403, detail="학교 분반 그룹 시험 모드 진행 중에는 해당 시험 대회에만 제출할 수 있습니다.")

    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")

    if not problem.is_judge_ready and not (user and user.is_admin):
        raise HTTPException(status_code=403, detail="채점 준비 중인 문제입니다.")
    if not language_allowed_for_problem(problem, language):
        raise HTTPException(status_code=400, detail="이 문제에서 허용되지 않은 언어입니다.")

    practice = None
    if practice_id is not None:
        if problem.is_contest_only and not user.is_admin:
            raise HTTPException(403)
        practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id).first()
        if practice is None:
            raise HTTPException(status_code=404, detail="Practice not found")
        group = practice.group
        if group is None or not is_group_member(user, group):
            raise HTTPException(status_code=403, detail="그룹 회원만 연습 문제를 제출할 수 있습니다.")
        if not group_practice_is_open(practice):
            raise HTTPException(status_code=403, detail="연습 시간이 아니거나 연습이 종료되어 제출할 수 없습니다.")
        if db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice.id, GroupPracticeProblem.problem_id == problem.id).first() is None:
            raise HTTPException(status_code=403, detail="연습에 포함되지 않은 문제입니다.")

    contest = None
    if contest_id is not None:
        contest = db.query(Contest).filter(Contest.id == contest_id).first()
        if contest is None:
            raise HTTPException(status_code=404, detail="Contest not found")
        require_group_contest_access(user, contest, db)
        if not can_submit_in_contest(contest):
            raise HTTPException(status_code=403, detail="대회 시간이 아니거나 대회가 종료되어 제출할 수 없습니다.")
        if not db.query(ContestProblem).filter(ContestProblem.contest_id == contest.id, ContestProblem.problem_id == problem.id).first():
            raise HTTPException(status_code=403, detail="대회에 포함되지 않은 문제입니다.")
    elif practice_id is None and (problem.is_contest_only or not problem.is_public):
        if not user.is_admin:
            raise HTTPException(status_code=403, detail="제출할 수 없는 문제입니다.")

    return problem, language, practice, contest


@app.get("/api/editor/history")
def editor_history(request: Request, problem_id: int, language: str, contest_id: int | None = None,
                   practice_id: int | None = None, db: Session = Depends(get_db)):
    user = require_login(request, db)
    _, language, _, contest = validate_target(db, user, problem_id, language, "history", contest_id, practice_id)
    if contest and contest.is_exam_mode:
        raise HTTPException(403)
    rows = (db.query(Submission.id, Submission.code, Submission.result, Submission.created_at)
            .filter_by(user_id=user.id, problem_id=problem_id, language=language,
                       contest_id=contest_id, practice_id=practice_id)
            .order_by(Submission.id.desc()).limit(10))
    return JSONResponse([{"id": row.id, "code": row.code, "result": result_label(row.result),
                          "time": format_kst(row.created_at)} for row in rows],
                        headers={"Cache-Control": "private, no-store"})


@app.post("/api/code-runs")
def start_code_run(request: Request, problem_id: int = Form(...), language: str = Form(...),
                   code: str = Form(...), stdin: str = Form(""), contest_id: int | None = Form(None),
                   practice_id: int | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    db.query(User).filter(User.id == user.id).with_for_update().one()
    problem, language, _, contest = validate_target(db, user, problem_id, language, code, contest_id, practice_id)
    if contest and contest.is_exam_mode:
        raise HTTPException(403, "시험에서는 실행할 수 없습니다.")
    run_id = trials.enqueue(db, user.id, language, code, stdin,
                            problem_effective_time_limit(problem, language), problem.memory_limit)
    db.commit()
    return JSONResponse({"run_id": run_id}, status_code=202, headers={"Cache-Control": "no-store"})


@app.post("/admin/problems/{problem_id}/reference")
def check_reference(problem_id: int, request: Request, language: str = Form(...),
                    code: str = Form(...), db: Session = Depends(get_db)):
    admin = require_admin(request, db)
    db.query(User).filter_by(id=admin.id).with_for_update().one()
    problem = db.get(Problem, problem_id)
    if not problem:
        raise HTTPException(404)
    language = normalize_language(language)
    validate_submission_payload(language, code)
    if not code.strip() or "\x00" in code or not language_allowed_for_problem(problem, language):
        raise HTTPException(400, "코드와 허용 언어를 확인하세요.")
    run = trials.enqueue(db, admin.id, language, code, "", problem_effective_time_limit(problem, language),
                         problem.memory_limit, reference=problem)
    audit_log(db, request, admin, "reference_check", "problem", problem.id, language)
    db.commit()
    return JSONResponse({"run_id":run}, status_code=202, headers={"Cache-Control":"no-store"})


@app.get("/api/code-runs/{run_id}")
def code_run_status(run_id: str, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    row = db.query(CodeRun).filter_by(user_id=user.id, run_id=run_id).filter(CodeRun.expires > utc_now()).first()
    if not row or (row.reference_problem_id is not None and not user.is_admin):
        return JSONResponse({}, 404, headers={"Cache-Control": "no-store"})
    return JSONResponse(dict(status=row.status, stdout=row.stdout, stderr=row.stderr,
                             runtime_ms=row.runtime_ms, memory_kb=row.memory_kb, truncated=row.truncated),
                        headers={"Cache-Control": "no-store"})


@app.post("/submit")
def submit(request: Request, problem_id: int = Form(...), language: str = Form(...), code: str = Form(...), visibility: str = Form("private"), contest_id: int | None = Form(None), practice_id: int | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    # Lock the account so simultaneous requests cannot bypass per-user limits.
    db.query(User).filter(User.id == user.id).with_for_update().one()
    if not user.is_admin:
        pending = db.query(Submission).filter(Submission.user_id == user.id, Submission.judge_status.in_(["PENDING", "JUDGING"])).count()
        latest = db.query(Submission.created_at).filter(Submission.user_id == user.id).order_by(Submission.id.desc()).first()
        if pending >= MAX_PENDING_SUBMISSIONS:
            raise HTTPException(status_code=429, detail="대기 중인 제출이 많습니다. 채점 완료 후 다시 제출해 주세요.")
        if latest and (utc_now() - utc_naive(latest[0])).total_seconds() < SUBMIT_INTERVAL_SECONDS:
            raise HTTPException(status_code=429, detail="제출 간격이 너무 짧습니다. 잠시 후 다시 제출해 주세요.")
    problem, language, practice, contest = validate_target(db, user, problem_id, language, code, contest_id, practice_id)
    if contest_id is not None:
        event_ops.check_submission(db, contest_id, problem_id)
    if visibility not in {"private", "public", "accepted_only"}:
        visibility = "private"
    # 대회 제출은 타인이 볼 수 없도록 항상 비공개 처리
    if contest_id is not None:
        visibility = "private"

    submission = Submission(
        user_id=user.id,
        problem_id=problem_id,
        contest_id=contest_id,
        practice_id=practice_id,
        language=language,
        code=code,
        result="WAITING",
        judge_status="PENDING",
        detail="채점 대기 중입니다.",
        visibility=visibility,
        created_at=utc_now(),
    )
    db.add(submission)
    db.flush()
    enqueue_submission(submission, "채점 대기 중입니다.", db=db, job_type="judge")
    db.commit()
    db.refresh(submission)
    if practice is not None:
        return RedirectResponse(url=f"/groups/{practice.group_id}#practice", status_code=303)
    return RedirectResponse(url=f"/submissions/{submission.id}", status_code=303)


app.include_router(status_board.router(get_db, get_current_user, require_login, templates, RESULT_LABELS))


def _active_worker_count(db: Session) -> int:
    heartbeat_cutoff = utc_now() - timedelta(minutes=2)
    return db.query(func.count(func.distinct(JudgeLog.worker_name))).filter(
        JudgeLog.event == "heartbeat", JudgeLog.created_at >= heartbeat_cutoff
    ).scalar()


def _job_queue_position(db: Session, job: JudgeJob) -> int | None:
    if job.status != "QUEUED":
        return None
    ahead = (
        db.query(JudgeJob)
        .filter(JudgeJob.status == "QUEUED")
        .filter(or_(JudgeJob.priority > job.priority, and_(JudgeJob.priority == job.priority, JudgeJob.id < job.id)))
        .count()
    )
    return ahead + 1


def _latest_job_id_subquery(db: Session):
    return (
        db.query(
            JudgeJob.submission_id.label("submission_id"),
            func.max(JudgeJob.id).label("latest_id"),
        )
        .group_by(JudgeJob.submission_id)
        .subquery()
    )


def current_failed_jobs_query(db: Session):
    """제출별 최신 job이 FAILED인 경우만 현재 실패로 본다."""
    latest = _latest_job_id_subquery(db)
    return (
        db.query(JudgeJob)
        .join(latest, JudgeJob.id == latest.c.latest_id)
        .filter(JudgeJob.status == "FAILED")
    )


def current_failed_job_count(db: Session) -> int:
    return current_failed_jobs_query(db).count()


def active_queue_jobs_query(db: Session):
    """사용자/관리자 큐 화면에서 현재 의미 있는 작업만 조회한다."""
    latest = _latest_job_id_subquery(db)
    return (
        db.query(JudgeJob)
        .outerjoin(latest, JudgeJob.id == latest.c.latest_id)
        .filter(or_(
            JudgeJob.status.in_(["QUEUED", "RUNNING"]),
            and_(JudgeJob.status == "FAILED", latest.c.latest_id.isnot(None)),
        ))
    )


@app.get("/queue", response_class=HTMLResponse)
def user_judge_queue_page(request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    statuses = ["QUEUED", "RUNNING", "DONE", "FAILED", "CANCELED"]
    counts = {key: (current_failed_job_count(db) if key == "FAILED" else db.query(JudgeJob).filter(JudgeJob.status == key).count()) for key in statuses}
    active_workers = _active_worker_count(db)
    user_jobs = (
        active_queue_jobs_query(db)
        .join(Submission, JudgeJob.submission_id == Submission.id)
        .options(joinedload(JudgeJob.submission).joinedload(Submission.problem))
        .filter(Submission.user_id == user.id)
        .order_by(JudgeJob.id.desc())
        .limit(50)
        .all()
    )
    recent_user_jobs = (
        db.query(JudgeJob)
        .join(Submission, JudgeJob.submission_id == Submission.id)
        .options(joinedload(JudgeJob.submission).joinedload(Submission.problem))
        .filter(Submission.user_id == user.id)
        .filter(JudgeJob.status.in_(["DONE", "CANCELED"]))
        .order_by(JudgeJob.id.desc())
        .limit(20)
        .all()
    )
    positions = {job.id: _job_queue_position(db, job) for job in user_jobs}
    return templates.TemplateResponse("queue_status.html", {
        "request": request,
        "user": user,
        "counts": counts,
        "active_workers": active_workers,
        "queued_count": counts.get("QUEUED", 0),
        "running_count": counts.get("RUNNING", 0),
        "user_jobs": user_jobs,
        "recent_user_jobs": recent_user_jobs,
        "positions": positions,
    })


@app.get("/api/queue/status")
def api_user_judge_queue_status(request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    counts = {key: (current_failed_job_count(db) if key == "FAILED" else db.query(JudgeJob).filter(JudgeJob.status == key).count()) for key in ["QUEUED", "RUNNING", "FAILED"]}
    jobs = (
        active_queue_jobs_query(db)
        .join(Submission, JudgeJob.submission_id == Submission.id)
        .filter(Submission.user_id == user.id)
        .order_by(JudgeJob.id.desc())
        .limit(20)
        .all()
    )
    return {
        "active_workers": _active_worker_count(db),
        "queued_count": counts.get("QUEUED", 0),
        "running_count": counts.get("RUNNING", 0),
        "failed_count": counts.get("FAILED", 0),
        "jobs": [
            {
                "id": job.id,
                "submission_id": job.submission_id,
                "status": job.status,
                "priority": job.priority,
                "position": _job_queue_position(db, job),
                "worker_name": job.worker_name if job.status == "RUNNING" else "",
                "created_at": format_kst(job.created_at),
                "started_at": format_kst(job.started_at, "") if job.started_at else "",
            }
            for job in jobs
        ],
    }

@app.get("/submissions/{submission_id}", response_class=HTMLResponse)
def submission_detail(submission_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    submission = require_visible_submission(db, user, submission_id)
    exam_lock = get_active_school_exam_lock(db, user)
    if exam_lock is not None and submission.contest_id != exam_lock["contest"].id:
        raise HTTPException(status_code=403, detail="학교 분반 그룹 시험 모드 진행 중에는 해당 시험 제출만 확인할 수 있습니다.")
    code_visible = can_view_submission_code(user, submission)
    contest_link = get_contest_link_for_submission(db, submission)
    if code_visible and user and not user.is_admin and submission.user_id and submission.user_id != user.id:
        create_message(db, submission.user_id, "제출 코드 열람 알림", f"{user.username}님이 제출 #{submission.id} 코드를 확인했습니다.", "code_view", related_submission_id=submission.id)
        db.commit()
    detail_message_visible = can_view_submission_detail_message(user, submission)
    return templates.TemplateResponse("submission.html", {"request": request, "user": user, "submission": submission, "contest_link": contest_link, "code_visible": code_visible, "snippet": authoring.Renderer().block_code(submission.code, submission.language) if code_visible else None, "exam": bool(exam_lock),
        "previous": timing.previous_accepted(db, user, submission),
        "detail_message_visible": detail_message_visible, "visibility_label": visibility_label})


def requeue_stuck_judging_submissions(db: Session, minutes: int = 10, actor: str = "system") -> int:
    count = recover_expired(db, utc_now(), minutes, actor)
    if count:
        db.commit()
    return count


def requeue_failed_judge_jobs(db: Session, actor: str = "admin") -> int:
    failed_jobs = current_failed_jobs_query(db).all()
    count = 0
    for job in failed_jobs:
        submission = db.query(Submission).filter(Submission.id == job.submission_id).first()
        if submission is None:
            continue
        enqueue_submission(submission, "실패한 채점 작업이 다시 대기열에 등록되었습니다.", db=db, job_type="rejudge")
        db.add(JudgeLog(submission_id=submission.id, worker_name=actor, event="manual_requeue_failed", message=f"failed judge job #{job.id} requeued", created_at=utc_now()))
        count += 1
    if count:
        db.commit()
    return count


def requeue_single_judge_job(db: Session, job_id: int, actor: str = "admin") -> bool:
    job = db.query(JudgeJob).filter(JudgeJob.id == job_id).first()
    if job is None:
        return False
    submission = db.query(Submission).filter(Submission.id == job.submission_id).first()
    if submission is None:
        job.status = "FAILED"
        job.finished_at = utc_now()
        job.error_message = "연결된 제출을 찾을 수 없습니다."
        db.commit()
        return False
    enqueue_submission(submission, f"채점 작업 #{job.id}이 다시 대기열에 등록되었습니다.", db=db, job_type="rejudge")
    db.add(JudgeLog(submission_id=submission.id, worker_name=actor, event="manual_requeue_job", message=f"judge job #{job.id} requeued", created_at=utc_now()))
    db.commit()
    return True


def cancel_single_judge_job(db: Session, job_id: int, actor: str = "admin") -> bool:
    job = db.query(JudgeJob).filter(JudgeJob.id == job_id).first()
    if job is not None:
        db.query(Submission).filter(Submission.id == job.submission_id).with_for_update().first()
        db.refresh(job, with_for_update=True)
    if job is None or job.status not in {"QUEUED", "RUNNING"}:
        return False
    job.status = "CANCELED"
    job.finished_at = utc_now()
    job.error_message = "관리자에 의해 취소됨"
    submission = db.query(Submission).filter(Submission.id == job.submission_id).first()
    if submission is not None and submission.judge_status in {"PENDING", "JUDGING"}:
        submission.judge_status = "FAILED"
        submission.result = "SE"
        submission.detail = "채점 작업이 관리자에 의해 취소되었습니다."
    db.add(JudgeLog(submission_id=job.submission_id, worker_name=actor, event="manual_cancel_job", message=f"judge job #{job.id} canceled", created_at=utc_now()))
    db.commit()
    return True

def count_stuck_running_judge_jobs(db: Session, minutes: int = 10) -> int:
    return db.query(JudgeJob).filter(expired_filter(utc_now(), minutes)).count()


def submission_status_payload(submission: Submission, detail_visible: bool = False) -> dict:
    code = verdict_code(submission)
    return {
        "id": submission.id,
        "judge_status": submission.judge_status,
        "verdict": code,
        "verdict_label": result_label(code),
        "result": submission.result,
        "runtime_ms": submission.runtime_ms,
        "cpu_peak_ms": submission.cpu_peak_ms,
        "memory_kb": submission.memory_kb,
        "detail": submission.detail if detail_visible else "",
        "done": submission.judge_status in {"DONE", "FAILED"},
    }


@app.get("/api/submissions/status-bulk")
def api_submission_status_bulk(ids: str, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    requeue_stuck_judging_submissions(db, actor="api")
    wanted = []
    for token in ids.replace(" ", ",").split(","):
        if token.isascii() and token.isdigit() and len(token) <= 10 and int(token) <= 2147483647:
            wanted.append(int(token))
    wanted = wanted[:100]
    if not wanted:
        return {"submissions": []}
    submissions = visible_submissions_query(db, user).filter(Submission.id.in_(wanted)).all()
    exam_lock = get_active_school_exam_lock(db, user)
    rows = []
    for submission in submissions:
        if exam_lock is not None and submission.contest_id != exam_lock["contest"].id:
            continue
        detail_visible = can_view_submission_detail_message(user, submission)
        rows.append(submission_status_payload(submission, detail_visible))
    return {"submissions": rows}


@app.get("/api/submissions/{submission_id}/events")
def api_submission_events(submission_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    submission = require_visible_submission(db, user, submission_id)
    exam_lock = get_active_school_exam_lock(db, user)
    if exam_lock is not None and submission.contest_id != exam_lock["contest"].id:
        raise HTTPException(status_code=403, detail="학교 분반 그룹 시험 모드 진행 중에는 해당 시험 제출만 확인할 수 있습니다.")
    detail_visible = can_view_submission_detail_message(user, submission)

    db.close()  # Streaming responses must not retain the dependency connection.

    def event_stream():
        last_payload = None
        for _ in range(180):
            local_db = SessionLocal()
            try:
                current = visible_submissions_query(local_db, get_current_user(request, local_db)).filter(Submission.id == submission_id).first()
                if current is None:
                    yield "event: error\ndata: {\"error\": \"not_found\"}\n\n"
                    break
                payload = submission_status_payload(current, detail_visible)
                encoded = json.dumps(payload, ensure_ascii=False)
                if encoded != last_payload:
                    yield f"data: {encoded}\n\n"
                    last_payload = encoded
                if payload["done"]:
                    break
            finally:
                local_db.close()
            time.sleep(1)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/submissions/{submission_id}/status")
def api_submission_status(submission_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    submission = require_visible_submission(db, user, submission_id)
    exam_lock = get_active_school_exam_lock(db, user)
    if exam_lock is not None and submission.contest_id != exam_lock["contest"].id:
        raise HTTPException(status_code=403, detail="학교 분반 그룹 시험 모드 진행 중에는 해당 시험 제출만 확인할 수 있습니다.")
    detail_visible = can_view_submission_detail_message(user, submission)
    return submission_status_payload(submission, detail_visible)


def build_worker_operation_rows(db: Session) -> list[dict]:
    heartbeat_cutoff = utc_now() - timedelta(minutes=2)
    heartbeat_rows = db.query(JudgeLog).filter(JudgeLog.event == "heartbeat").order_by(JudgeLog.id.desc()).limit(200).all()
    workers = {}
    for log in heartbeat_rows:
        row = workers.setdefault(log.worker_name, {
            "worker_name": log.worker_name,
            "last_heartbeat": log.created_at,
            "active": bool(log.created_at and log.created_at >= heartbeat_cutoff),
            "current_jobs": [],
            "recent_done": 0,
            "recent_failed": 0,
            "avg_runtime_ms": 0,
        })
        if row["last_heartbeat"] is None or (log.created_at and log.created_at > row["last_heartbeat"]):
            row["last_heartbeat"] = log.created_at
            row["active"] = bool(log.created_at and log.created_at >= heartbeat_cutoff)
    running_jobs = db.query(JudgeJob).filter(JudgeJob.status == "RUNNING").order_by(JudgeJob.started_at.asc()).all()
    for job in running_jobs:
        row = workers.setdefault(job.worker_name or "-", {
            "worker_name": job.worker_name or "-",
            "last_heartbeat": None,
            "active": False,
            "current_jobs": [],
            "recent_done": 0,
            "recent_failed": 0,
            "avg_runtime_ms": 0,
        })
        row["current_jobs"].append(job)
    recent_cutoff = utc_now() - timedelta(hours=1)
    finished_jobs = db.query(JudgeJob).filter(JudgeJob.finished_at.isnot(None), JudgeJob.finished_at >= recent_cutoff).all()
    runtime_by_worker: dict[str, list[int]] = {}
    for job in finished_jobs:
        name = job.worker_name or "-"
        row = workers.setdefault(name, {
            "worker_name": name,
            "last_heartbeat": None,
            "active": False,
            "current_jobs": [],
            "recent_done": 0,
            "recent_failed": 0,
            "avg_runtime_ms": 0,
        })
        if job.status == "DONE":
            row["recent_done"] += 1
        elif job.status == "FAILED":
            row["recent_failed"] += 1
        if job.started_at and job.finished_at:
            runtime_by_worker.setdefault(name, []).append(max(int((job.finished_at - job.started_at).total_seconds() * 1000), 0))
    for name, values in runtime_by_worker.items():
        if values and name in workers:
            workers[name]["avg_runtime_ms"] = int(sum(values) / len(values))
    return sorted(workers.values(), key=lambda row: (not row["active"], row["worker_name"]))


def worker_operation_payload(db: Session) -> list[dict]:
    rows = []
    for row in build_worker_operation_rows(db):
        rows.append({
            "worker_name": row["worker_name"],
            "last_heartbeat": format_kst(row["last_heartbeat"]),
            "active": row["active"],
            "current_jobs": [job.submission_id for job in row["current_jobs"]],
            "recent_done": row["recent_done"],
            "recent_failed": row["recent_failed"],
            "avg_runtime_ms": row["avg_runtime_ms"],
        })
    return rows


@app.get("/api/worker/status")
def api_worker_status(request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    auto_requeued = requeue_stuck_judging_submissions(db, actor="worker-status")
    stuck_cutoff = utc_now() - timedelta(minutes=10)
    recent_heartbeats = db.query(JudgeLog).filter(JudgeLog.event == "heartbeat").order_by(JudgeLog.id.desc()).limit(5).all()
    active_workers = _active_worker_count(db)
    return {
        "pending": db.query(Submission).filter(Submission.judge_status == "PENDING").count(),
        "judging": db.query(Submission).filter(Submission.judge_status == "JUDGING").count(),
        "queued_jobs": db.query(JudgeJob).filter(JudgeJob.status == "QUEUED").count(),
        "running_jobs": db.query(JudgeJob).filter(JudgeJob.status == "RUNNING").count(),
        "failed_jobs": current_failed_job_count(db),
        "stuck": count_stuck_running_judge_jobs(db),
        "failed": db.query(Submission).filter(Submission.judge_status == "FAILED").count(),
        "auto_requeued": auto_requeued,
        "active_workers": active_workers,
        "worker_rows": worker_operation_payload(db),
        "recent_heartbeats": [
            {"time": format_kst(log.created_at), "worker": log.worker_name, "message": log.message}
            for log in recent_heartbeats[:5]
        ],
        "recent_logs": [
            {"time": format_kst(log.created_at), "worker": log.worker_name, "event": log.event, "submission_id": log.submission_id, "message": log.message}
            for log in db.query(JudgeLog).order_by(JudgeLog.id.desc()).limit(20).all()
        ],
    }


@app.get("/admin/worker", response_class=HTMLResponse)
def admin_worker_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    requeue_stuck_judging_submissions(db, actor="worker-page")
    stuck_cutoff = utc_now() - timedelta(minutes=10)
    recent_heartbeats = db.query(JudgeLog).filter(JudgeLog.event == "heartbeat").order_by(JudgeLog.id.desc()).limit(5).all()
    active_workers = _active_worker_count(db)
    pending = db.query(Submission).filter(Submission.judge_status == "PENDING").count()
    judging = db.query(Submission).filter(Submission.judge_status == "JUDGING").count()
    queued_jobs = db.query(JudgeJob).filter(JudgeJob.status == "QUEUED").count()
    running_jobs = db.query(JudgeJob).filter(JudgeJob.status == "RUNNING").count()
    failed_jobs = current_failed_job_count(db)
    stuck = count_stuck_running_judge_jobs(db)
    failed = db.query(Submission).filter(Submission.judge_status == "FAILED").count()
    logs = db.query(JudgeLog).order_by(JudgeLog.id.desc()).limit(100).all()
    recent_jobs = db.query(JudgeJob).order_by(JudgeJob.id.desc()).limit(100).all()
    worker_rows = build_worker_operation_rows(db)
    return templates.TemplateResponse("worker_status.html", {"request": request, "user": user, "pending": pending, "judging": judging, "stuck": stuck, "failed": failed, "queued_jobs": queued_jobs, "running_jobs": running_jobs, "failed_jobs": failed_jobs, "recent_jobs": recent_jobs, "logs": logs, "active_workers": active_workers, "recent_heartbeats": recent_heartbeats[:5], "worker_rows": worker_rows})


@app.post("/admin/worker/requeue-stuck")
def admin_requeue_stuck_submissions(request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    requeue_stuck_judging_submissions(db, actor="admin")
    return RedirectResponse(url="/admin/worker", status_code=303)


@app.get("/admin/judge-queue", response_class=HTMLResponse)
def admin_judge_queue_page(request: Request, status: str = Query(""), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    statuses = ["QUEUED", "RUNNING", "DONE", "FAILED", "CANCELED"]
    if status == "FAILED":
        query = current_failed_jobs_query(db).order_by(JudgeJob.id.desc())
    else:
        query = db.query(JudgeJob)
        if status in statuses:
            query = query.filter(JudgeJob.status == status)
            if status == "QUEUED":
                query = query.order_by(JudgeJob.priority.desc(), JudgeJob.id.asc())
            else:
                query = query.order_by(JudgeJob.id.desc())
        else:
            query = query.order_by(JudgeJob.id.desc())
            status = ""
    jobs = query.limit(300).all()
    counts = {key: (current_failed_job_count(db) if key == "FAILED" else db.query(JudgeJob).filter(JudgeJob.status == key).count()) for key in statuses}
    stuck_cutoff = utc_now() - timedelta(minutes=10)
    stuck_count = count_stuck_running_judge_jobs(db)
    active_workers = _active_worker_count(db)
    return templates.TemplateResponse("judge_queue.html", {"request": request, "user": user, "jobs": jobs, "counts": counts, "status": status, "statuses": statuses, "stuck_count": stuck_count, "active_workers": active_workers})


@app.post("/admin/judge-queue/requeue-stuck")
def admin_judge_queue_requeue_stuck(request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    requeue_stuck_judging_submissions(db, actor="admin-queue")
    return RedirectResponse(url="/admin/judge-queue", status_code=303)


@app.post("/admin/judge-queue/requeue-failed")
def admin_judge_queue_requeue_failed(request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    requeue_failed_judge_jobs(db, actor="admin-queue")
    return RedirectResponse(url="/admin/judge-queue?status=QUEUED", status_code=303)


@app.post("/admin/judge-queue/jobs/{job_id}/requeue")
def admin_judge_queue_requeue_job(job_id: int, request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    requeue_single_judge_job(db, job_id, actor="admin-queue")
    return RedirectResponse(url="/admin/judge-queue", status_code=303)


@app.post("/admin/judge-queue/jobs/{job_id}/cancel")
def admin_judge_queue_cancel_job(job_id: int, request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    cancel_single_judge_job(db, job_id, actor="admin-queue")
    return RedirectResponse(url="/admin/judge-queue", status_code=303)


@app.get("/admin/permissions", response_class=HTMLResponse)
def admin_permissions(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    rows = collect_permission_summary(db)
    return templates.TemplateResponse("admin_permissions.html", {"request": request, "user": user, "rows": rows})


@app.get("/admin/judge-logs/{log_id}", response_class=HTMLResponse)
def judge_log_detail(log_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    log = db.query(JudgeLog).filter(JudgeLog.id == log_id).first()
    if log is None:
        raise HTTPException(status_code=404, detail="Judge log not found")
    related_logs = []
    if log.submission_id:
        related_logs = db.query(JudgeLog).filter(JudgeLog.submission_id == log.submission_id).order_by(JudgeLog.id.asc()).all()
    return templates.TemplateResponse("judge_log_detail.html", {"request": request, "user": user, "log": log, "related_logs": related_logs})


@app.get("/admin/system", response_class=HTMLResponse)
def admin_system_status(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    db_ok = True
    db_error = ""
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        db_ok = False
        db_error = f"{exc.__class__.__name__}: {exc}"

    pending = db.query(Submission).filter(Submission.judge_status == "PENDING").count()
    judging = db.query(Submission).filter(Submission.judge_status == "JUDGING").count()
    queued_jobs = db.query(JudgeJob).filter(JudgeJob.status == "QUEUED").count()
    running_jobs = db.query(JudgeJob).filter(JudgeJob.status == "RUNNING").count()
    failed_jobs = current_failed_job_count(db)
    recent_se = db.query(Submission).filter(Submission.result == "SE").order_by(Submission.id.desc()).limit(10).all()
    recent_logs = db.query(JudgeLog).order_by(JudgeLog.id.desc()).limit(20).all()
    return templates.TemplateResponse("system_status.html", {
        "request": request, "user": user, "db_ok": db_ok, "db_error": db_error,
        "active_workers": _active_worker_count(db),
        "pending": pending, "judging": judging, "recent_se": recent_se, "recent_logs": recent_logs,
    })


app.include_router(event_ops.router(get_db, require_login, get_current_user))


@app.get("/ranking", response_class=HTMLResponse)
@app.get("/contests", response_class=HTMLResponse)
def contests(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    rankings_only = request.url.path == "/ranking"
    group_contest_ids = {row[0] for row in db.query(GroupContest.contest_id).filter(GroupContest.contest_id.isnot(None)).all()}
    query = db.query(Contest)
    if rankings_only:
        # The public index always uses guest permissions, even for administrators.
        query = query.filter(Contest.is_public.is_(True), Contest.is_exam_mode.is_(False),
                             Contest.start_time <= now(), Contest.hide_ranking.is_(False))
    elif not (user and user.is_admin):
        query = query.filter(Contest.is_public.is_(True))
    if group_contest_ids:
        query = query.filter(~Contest.id.in_(group_contest_ids))
    events = query.options(selectinload(Contest.problem_links)).order_by(Contest.start_time.desc(), Contest.id.desc()).all()
    groups = {"진행 중": [], "종료": []} if rankings_only else {"진행 중": [], "시작 전": [], "종료": []}
    for event in events:
        groups[contest_status(event)].append(event)
    if not rankings_only:
        groups["시작 전"].reverse()
    selected = request.query_params.get("phase", "")
    return templates.TemplateResponse("contests.html", {
        "request": request, "user": user, "contests": events, "sections": groups,
        "rankings_only": rankings_only,
        "selected": selected if selected in groups else "", "contest_status": contest_status,
    })


BANNER_PRESETS = {"auto", "cubes", "winter"}


def banner_path(contest_id: int, key: str | None) -> Path | None:
    if not re.fullmatch(r"[0-9a-f]{32}\.(?:png|jpg|webp|gif)", key or ""):
        return None
    return Path("uploads/contest_banners") / str(contest_id) / key


def banner_style(contest: Contest) -> str:
    path = banner_path(contest.id, contest.banner_key)
    if path and path.is_file():
        return "custom"
    if contest.banner_key in {"winter", "cubes"}:
        return contest.banner_key
    if not contest.is_exam_mode and re.search("christmas|크리스마스|겨울", contest.title, re.I):
        return "winter"
    return "cubes"


def commit_contest_banner(db, request, user, contest, mode, image):
    previous = banner_path(contest.id, contest.banner_key)
    uploaded = None
    if image and image.filename:
        mode = "custom"
        key = save_validated_image_upload(image, Path("uploads/contest_banners") / str(contest.id))
        uploaded = banner_path(contest.id, key)
    elif mode in BANNER_PRESETS:
        key = None if mode == "auto" else mode
    elif mode == "custom" and previous and previous.is_file():
        key = contest.banner_key
    else:
        raise HTTPException(status_code=400, detail="배너 이미지를 선택해 주세요.")
    try:
        contest.banner_key = key
        audit_log(db, request, user, "contest.banner", "contest", contest.id, f"대회 배너 변경 ({mode})")
        db.commit()
    except Exception:
        db.rollback()
        if uploaded:
            uploaded.unlink(missing_ok=True)
        raise
    if previous and previous.name != key:
        previous.unlink(missing_ok=True)


@app.post("/admin/contests/{contest_id}/banner")
def set_contest_banner(contest_id: int, request: Request, banner_mode: str = Form("auto"),
                       banner_image: UploadFile | None = File(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).with_for_update().first()
    if not contest:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    commit_contest_banner(db, request, user, contest, banner_mode, banner_image)
    return RedirectResponse(url=f"/contests/{contest_id}/manage?saved=banner", status_code=303)


@app.get("/contests/{contest_id}/banner")
def get_contest_banner(contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    contest = db.get(Contest, contest_id)
    if not contest or (not contest.is_public and not can_manage_contest(user, contest, db)):
        raise HTTPException(status_code=404, detail="Banner not found")
    require_group_contest_access(user, contest, db)
    path = banner_path(contest_id, contest.banner_key)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="Banner not found")
    return FileResponse(path, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@app.get("/uploads/editorials/{contest_id}/{filename}")
def editorial_image(contest_id: int, filename: str, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    contest = db.get(Contest, contest_id)
    if not contest or not re.fullmatch(r"[\w.-]+\.(?:jpg|jpeg|png|gif|webp)", filename, re.I):
        raise HTTPException(status_code=404)
    require_group_contest_access(user, contest, db)
    path = Path("uploads/editorials") / str(contest_id) / filename
    linked = db.query(ContestEditorial.id).filter_by(contest_id=contest_id, image_path="/" + path.as_posix()).first()
    if not linked or not path.is_file() or not (contest_is_closed(contest) or can_manage_contest(user, contest, db)):
        raise HTTPException(status_code=404)
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})


@app.get("/contests/{contest_id}", response_class=HTMLResponse)
def contest_detail(contest_id: int, request: Request, db: Session = Depends(get_db)):
    return render_contest(request, db, contest_id, managing=False)


@app.get("/contests/{contest_id}/manage", response_class=HTMLResponse)
def manage_contest(contest_id: int, request: Request, db: Session = Depends(get_db)):
    return render_contest(request, db, contest_id, managing=True)


def render_contest(request, db, contest_id, *, managing):
    user = require_login(request, db) if managing else get_current_user(request, db)
    contest = db.get(Contest, contest_id)
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_group_contest_access(user, contest, db)
    if managing:
        require_contest_manager(user, contest, db)
    manager = can_manage_contest(user, contest, db)
    group_contest = db.query(GroupContest).filter_by(contest_id=contest.id).first()
    preview = not managing and manager and request.query_params.get("preview") == "1"
    viewer = None if preview else user
    problem_list_visible = managing or can_view_contest_problem_list(viewer, contest)
    problem_editable = managing and not contest_is_closed(contest) and not (
        contest.is_exam_mode and contest_has_started(contest) and not user.is_admin)
    ranking_visible = (not managing and problem_list_visible and contest_ranking_visible_to(viewer, contest)
                       and (not contest.is_exam_mode or contest_is_closed(contest) or (manager and not preview)))
    tabs = {"overview": "기본 설정", "problems": "문제 관리"} if managing else {"problems": "문제"}
    if problem_editable:
        tabs["add-problem"] = "문제 추가"
    if ranking_visible:
        tabs["ranking"] = "최종 순위" if contest_is_closed(contest) else "현재 순위"
    stats = []
    if problem_list_visible:
        attempts = {}
        if user:
            rows = db.query(Submission.problem_id, func.count(Submission.id),
                            func.sum(case((Submission.result == "AC", 1), else_=0))).filter(
                Submission.user_id == user.id, Submission.contest_id == contest.id).group_by(Submission.problem_id)
            attempts = {pid: (total, accepted) for pid, total, accepted in rows}
        links = db.query(ContestProblem).options(joinedload(ContestProblem.problem)).filter_by(
            contest_id=contest.id).order_by(ContestProblem.order_index, ContestProblem.problem_id).all()
        for link in links:
            total, accepted = attempts.get(link.problem_id, (0, 0))
            stats.append({"link": link, "problem": link.problem, "total": total, "solved": bool(accepted)})

    questions_query = db.query(ContestQuestion).filter(ContestQuestion.contest_id == contest.id)
    if not managing:
        if user:
            questions_query = questions_query.filter((ContestQuestion.is_public == True) | (ContestQuestion.user_id == user.id))
        else:
            questions_query = questions_query.filter(ContestQuestion.is_public == True)
    questions = questions_query.order_by(ContestQuestion.id.desc()).all()
    freeze_cutoff = scoreboard_freeze_cutoff_for_user(viewer, contest)
    rankings = build_contest_rankings(db, contest, freeze_cutoff=freeze_cutoff) if ranking_visible else []
    editorial_rows = db.query(ContestEditorial).filter(ContestEditorial.contest_id == contest.id).all()
    editorial_map = {row.problem_id: row for row in editorial_rows}
    editorial_count = sum(1 for row in editorial_rows if (row.content or row.image_path))
    editorial_visible = managing or (contest_is_closed(contest) and editorial_count > 0)
    tabs["questions"] = "질문 관리" if managing else "질문"
    if editorial_visible:
        tabs["editorials"] = "해설 관리" if managing else "해설"
    if managing:
        tabs["operations"] = "운영 및 자료"
    tab = request.query_params.get("tab", "")
    if tab not in tabs:
        tab = next(iter(tabs))
    need_catalog = tab == "add-problem" and problem_editable
    operations = managing and tab == "operations"
    catalog = []
    if need_catalog:
        query = db.query(Problem).filter(~Problem.id.in_(
            db.query(ContestProblem.problem_id).filter_by(contest_id=contest.id)))
        if group_contest and not user.is_admin:
            available = and_(Problem.is_public.is_(True), Problem.is_contest_only.is_(False))
            if can_create_group_contest_problem(user, group_contest.group, db):
                available = or_(available, and_(Problem.origin_type == "group_contest",
                    Problem.origin_contest_id == contest.id, Problem.origin_group_id == group_contest.group_id))
            query = query.filter(available)
        catalog = query.order_by(Problem.is_contest_only, Problem.id).all()

    return templates.TemplateResponse("contest_manage.html" if managing else "contest_detail.html", {
        "tabs": tabs, "tab": tab, "managing": managing, "problem_editable": problem_editable,
        "manager": manager, "can_manage_contest": managing, "preview": preview,
        "preflight": event_ops.preflight(contest, stats) if operations else None,
        "monitor": event_ops.monitoring(db, contest) if operations else None,
        "workers": _active_worker_count(db) if operations else None,
        "banner_style": banner_style(contest) if contest.is_public or manager else "cubes",
        "request": request,
        "user": user,
        "contest": contest,
        "group_contest": group_contest,
        "now": now(),
        "server_now_ms": to_app_epoch_ms(now()),
        "contest_start_ms": to_app_epoch_ms(contest.start_time),
        "contest_end_ms": to_app_epoch_ms(contest.end_time),
        "stats": stats,
        "problem_list_visible": problem_list_visible,
        "questions": questions,
        "rankings": rankings,
        "scoreboard_frozen": freeze_cutoff is not None,
        "scoreboard_freeze_start": contest_freeze_start_time(contest),
        "ranking_links": sorted([link for link in contest.problem_links if not link.exclude_from_ranking], key=lambda link: (link.order_index, link.problem_id)),
        "score_mode": bool(getattr(contest, "score_enabled", False)),
        "ranking_visible": ranking_visible,
        "contest_closed": contest_is_closed(contest),
        "contest_started": contest_has_started(contest),
        "contest_status": contest_status,
        "phase_info": contest_phase_info(contest),
        "editorial_map": editorial_map,
        "editorial_visible": editorial_visible,
        "editorial_count": editorial_count,
        "can_create_new_contest_problem": can_create_group_contest_problem(user, group_contest.group, db) if group_contest else bool(user and user.is_admin),
        "public_problems": catalog,
        "removal_blocks": removal_blocks(db, contest.id) if problem_editable and tab == "problems" else {},
    })


@app.get("/contests/{contest_id}/problems/{label_or_id}", response_class=HTMLResponse)
def contest_problem(contest_id: int, label_or_id: str, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    link = resolve_contest_problem(db, contest_id, label_or_id)
    if contest is None or link is None:
        raise HTTPException(status_code=404, detail="Problem not in contest")
    require_group_contest_access(user, contest, db)
    # 시작 전에는 일반 사용자에게 대회 문제 목록/지문을 숨긴다.
    if not contest_has_started(contest) and not (user and user.is_admin):
        return render_contest_404(request, user, contest)
    # 종료 후 대회 전용 문제가 아직 일반 문제로 전환되지 않았다면 숨긴다.
    # 전환된 문제이거나 기존 일반 문제라면 일반 문제 페이지로 보낸다.
    if contest_is_closed(contest):
        if link.problem.is_contest_only:
            return render_contest_404(request, user, contest)
        return RedirectResponse(url=f"/problems/{link.problem.id}", status_code=303)
    return templates.TemplateResponse("problem.html", {
        "request": request,
        "user": user,
        "problem": link.problem,
        "contest": contest,
        "link": link,
        "now": now(),
        "contest_start_ms": to_app_epoch_ms(contest.start_time),
        "contest_end_ms": to_app_epoch_ms(contest.end_time),
        "server_now_ms": to_app_epoch_ms(now()),
        "phase_info": contest_phase_info(contest),
        "language_options": language_options_for_problem(link.problem),
        "problem_tag_names": problem_tag_names(db, link.problem),
    })


@app.get("/groups/{group_id}/practices/{practice_id}/problems/{problem_id}", response_class=HTMLResponse)
def group_practice_problem(group_id: int, practice_id: int, problem_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id, GroupPractice.group_id == group_id).first()
    item = db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice_id, GroupPracticeProblem.problem_id == problem_id).first()
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if group is None or practice is None or item is None or problem is None:
        raise HTTPException(status_code=404, detail="Practice problem not found")
    if not is_group_member(user, group):
        raise HTTPException(status_code=403, detail="그룹 회원만 연습 문제를 볼 수 있습니다.")
    if problem.is_contest_only and not (user and user.is_admin):
        raise HTTPException(status_code=404, detail="Problem not found")
    return templates.TemplateResponse("problem.html", {"request": request, "user": user, "problem": problem, "contest": None, "link": None, "practice": practice, "group": group, "now": now(), "language_options": language_options_for_problem(problem), "problem_tag_names": problem_tag_names(db, problem)})


@app.post("/admin/contests/{contest_id}/editorials/{problem_id}")
def update_contest_editorial(contest_id: int, problem_id: int, request: Request, content: str = Form(""), image: UploadFile = File(None), clear_image: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).with_for_update(read=True).first()
    link = db.query(ContestProblem).filter(ContestProblem.contest_id == contest_id, ContestProblem.problem_id == problem_id).first()
    if contest is None or link is None:
        raise HTTPException(status_code=404, detail="대회 문제를 찾을 수 없습니다.")
    require_contest_manager(user, contest, db)
    editorial = db.query(ContestEditorial).filter(ContestEditorial.contest_id == contest_id, ContestEditorial.problem_id == problem_id).first()
    if editorial is None:
        editorial = ContestEditorial(contest_id=contest_id, problem_id=problem_id)
        db.add(editorial)
    editorial.content = content.strip()
    if clear_image == "on":
        editorial.image_path = ""
    new_image_path = save_editorial_image(image, contest_id, problem_id)
    if new_image_path:
        editorial.image_path = new_image_path
    editorial.updated_at = now()
    db.commit()
    return RedirectResponse(url=f"/contests/{contest_id}/manage?tab=editorials", status_code=303)


@app.post("/contests/{contest_id}/questions/new")
def create_question(contest_id: int, request: Request, problem_id: str = Form(""), content: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).with_for_update(read=True).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_group_contest_access(user, contest, db)
    require_contest_editable(contest)
    pid = int(problem_id) if problem_id.strip().isdigit() else None
    if pid is not None and (not can_view_contest_problem_list(user, contest)
                            or not db.get(ContestProblem, (contest.id, pid))):
        raise HTTPException(status_code=400, detail="목록에 있는 문제를 선택해 주세요.")
    db.add(ContestQuestion(contest_id=contest.id, problem_id=pid, user_id=user.id, content=content, is_public=False))
    db.commit()
    return RedirectResponse(url=f"/contests/{contest.id}?tab=questions", status_code=303)


@app.post("/admin/questions/{question_id}/answer")
def answer_question(question_id: int, request: Request, answer: str = Form(...), is_public: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    question = db.query(ContestQuestion).filter(ContestQuestion.id == question_id).first()
    if question is None:
        raise HTTPException(status_code=404, detail="Question not found")
    contest = db.query(Contest).filter(Contest.id == question.contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    question.answer = answer
    question.is_public = is_public == "on"
    question.answered_at = now()
    if question.user_id != user.id and answer.strip():
        create_message(db, question.user_id, f"[질문 답변] {contest.title}"[:200],
                       "대회의 질문 탭에서 답변을 확인해 주세요.", "contest_notice")
    db.commit()
    return RedirectResponse(url=f"/contests/{question.contest_id}/manage?tab=questions", status_code=303)


def get_table_columns_for_check(db: Session, table_name: str) -> list[str]:
    try:
        rows = db.execute(text("""
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = :table_name
            ORDER BY ordinal_position
        """), {"table_name": table_name}).fetchall()
        if rows:
            return [row[0] for row in rows]
    except Exception:
        pass
    try:
        rows = db.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
        return [row[1] for row in rows]
    except Exception:
        return []


def problem_file_check_rows(db: Session) -> list[dict]:
    rows = []
    for problem in db.query(Problem).order_by(Problem.id.asc()).all():
        p_dir = problem_dir(problem.id)
        tests_dir = p_dir / "tests"
        input_files = sorted(tests_dir.glob("*.in")) if tests_dir.exists() else []
        output_files = sorted(tests_dir.glob("*.out")) if tests_dir.exists() else []
        missing_outputs = [path.name for path in input_files if not path.with_suffix(".out").exists()]
        missing_inputs = [path.name for path in output_files if not path.with_suffix(".in").exists()]
        empty_outputs = [path.name for path in output_files if path.exists() and path.stat().st_size == 0]
        issues = []
        if not p_dir.exists():
            issues.append("문제 폴더 없음")
        if not tests_dir.exists():
            issues.append("tests 폴더 없음")
        if tests_dir.exists() and not input_files:
            issues.append("입력 테스트케이스 없음")
        if len(input_files) != len(output_files):
            issues.append("입출력 파일 수 불일치")
        if missing_outputs:
            issues.append("출력 파일 누락: " + ", ".join(missing_outputs[:5]))
        if missing_inputs:
            issues.append("입력 파일 누락: " + ", ".join(missing_inputs[:5]))
        if empty_outputs:
            issues.append("빈 출력 파일: " + ", ".join(empty_outputs[:5]))
        if p_dir.exists() and not (p_dir / "meta.json").exists():
            issues.append("meta.json 없음")
        rows.append({
            "problem": problem,
            "input_count": len(input_files),
            "output_count": len(output_files),
            "pair_count": len([path for path in input_files if path.with_suffix(".out").exists()]),
            "empty_output_count": len(empty_outputs),
            "status": "OK" if not issues else "WARN",
            "issues": issues,
        })
    return rows


def collect_system_checks(db: Session) -> dict:
    expected_columns = {
        "problems": ["origin_type", "origin_group_id", "origin_contest_id", "review_status", "display_code"],
        "groups": ["home_practice_id", "is_school_group", "school_group_request_status", "school_group_request_file_path", "school_group_request_file_name"],
        "contests": ["display_number", "is_ended"],
        "group_contests": ["display_number", "group_id", "contest_id"],
        "board_posts": ["display_number", "board_scope", "group_id"],
        "judge_jobs": ["submission_id", "job_type", "status", "attempts", "worker_name", "created_at", "started_at", "finished_at"],
    }
    schema_checks = []
    for table_name, columns in expected_columns.items():
        existing = set(get_table_columns_for_check(db, table_name))
        missing = [column for column in columns if column not in existing]
        schema_checks.append({"table": table_name, "status": "OK" if not missing else "WARN", "missing": missing})

    file_rows = problem_file_check_rows(db)
    known_problem_ids = {str(row[0]) for row in db.query(Problem.id).all()}
    problems_root = Path("problems")
    orphan_dirs = []
    if problems_root.exists():
        for child in sorted(problems_root.iterdir(), key=lambda p: p.name):
            if child.is_dir() and child.name.isdigit() and child.name not in known_problem_ids:
                orphan_dirs.append(child.name)

    broken_contest_links = db.query(ContestProblem).outerjoin(Problem, ContestProblem.problem_id == Problem.id).filter(Problem.id == None).count()  # noqa: E711
    broken_submission_problem_links = db.query(Submission).outerjoin(Problem, Submission.problem_id == Problem.id).filter(Problem.id == None).count()  # noqa: E711
    group_contests_without_group = db.query(GroupContest).filter(GroupContest.group_id == None).count()  # noqa: E711
    group_contests_without_contest = db.query(GroupContest).filter(GroupContest.contest_id == None).count()  # noqa: E711
    queued_jobs = db.query(JudgeJob).filter(JudgeJob.status == "QUEUED").count()
    running_jobs = db.query(JudgeJob).filter(JudgeJob.status == "RUNNING").count()
    failed_jobs = current_failed_job_count(db)
    recent_24h = utc_now() - timedelta(hours=24)
    active_worker_count = _active_worker_count(db)
    operational_checks = {
        "db_connection": "OK",
        "automatic_backup": latest_automatic(BACKUP_DIR),
        "free_mib": shutil.disk_usage(Path.cwd()).free // 1024**2,
        "problems_dir_exists": Path("problems").exists(),
        "active_worker_count": active_worker_count,
        "queued_jobs": queued_jobs,
        "running_jobs": running_jobs,
        "failed_jobs": failed_jobs,
        "stuck_jobs": count_stuck_running_judge_jobs(db),
        "problem_file_warning_count": sum(1 for row in file_rows if row["issues"]),
        "deleted_user_count": db.query(User).filter(User.is_deleted == True).count(),  # noqa: E712
        "recent_24h_submissions": db.query(Submission).filter(Submission.created_at >= recent_24h).count(),
    }

    warnings = []
    warnings.extend(f"{row['problem'].id}번 문제: {', '.join(row['issues'])}" for row in file_rows if row["issues"])
    if orphan_dirs:
        warnings.append("DB에 없는 문제 폴더: " + ", ".join(orphan_dirs[:20]))
    if broken_contest_links:
        warnings.append(f"존재하지 않는 문제를 가리키는 대회-문제 연결 {broken_contest_links}개")
    if broken_submission_problem_links:
        warnings.append(f"존재하지 않는 문제를 가리키는 제출 {broken_submission_problem_links}개")
    if group_contests_without_contest:
        warnings.append(f"대회 정보가 없는 그룹 대회 연결 {group_contests_without_contest}개")
    if active_worker_count == 0:
        warnings.append("최근 2분 안에 heartbeat를 보낸 채점 worker가 없습니다.")

    return {
        "schema_checks": schema_checks,
        "problem_file_rows": file_rows,
        "orphan_problem_dirs": orphan_dirs,
        "operational_checks": operational_checks,
        "link_checks": {
            "broken_contest_links": broken_contest_links,
            "broken_submission_problem_links": broken_submission_problem_links,
            "group_contests_without_group": group_contests_without_group,
            "group_contests_without_contest": group_contests_without_contest,
            "queued_jobs": queued_jobs,
            "running_jobs": running_jobs,
            "failed_jobs": failed_jobs,
        },
        "warning_count": len(warnings),
        "warnings": warnings,
        "checked_at": now(),
    }


def serialize_model_rows(db: Session, model):
    rows = []
    query = db.query(model)
    if model is JudgeJob:
        from sqlalchemy.orm import undefer
        query = query.options(undefer(JudgeJob.timing_json))
    if model is JudgeLog:
        # Restoring liveness would make stopped workers look online.
        query = query.filter(JudgeLog.event != "heartbeat")
    for obj in query.yield_per(1000):
        row = {}
        for column in obj.__table__.columns:
            value = getattr(obj, column.name)
            if isinstance(value, datetime):
                value = value.isoformat(sep=" ")
            row[column.name] = value
        rows.append(row)
    return rows


def coerce_model_value(column, value):
    if value is None:
        return None
    if isinstance(column.type, DateTime):
        if isinstance(value, datetime):
            return value
        return datetime.fromisoformat(str(value))
    return value


def add_directory_to_zip(zf: zipfile.ZipFile, directory: Path, prefix: str) -> None:
    if not directory.exists():
        return
    for path in directory.rglob("*"):
        if path.is_file():
            zf.write(path, arcname=str(Path(prefix) / path.relative_to(directory)))


def safe_extract_prefix(zf: zipfile.ZipFile, prefix: str, target: Path) -> None:
    target = target.resolve()
    for member in zf.infolist():
        name = member.filename
        if not name.startswith(prefix + "/"):
            continue
        relative = Path(name).relative_to(prefix)
        if str(relative) in {".", ""}:
            continue
        destination = (target / relative).resolve()
        if target not in destination.parents and destination != target:
            raise ValueError("백업 파일 경로가 올바르지 않습니다.")
        if member.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(destination, "wb") as dst:
                shutil.copyfileobj(src, dst)


def build_backup_zip(db: Session) -> bytes:
    buffer = io.BytesIO()
    created_at = now().strftime("%Y%m%d_%H%M%S")
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        manifest = {
            "created_at": now().isoformat(sep=" "),
            "type": "online_judge_full_backup",
            "version": "v38_6_13",
            "note": "DB JSON data plus problems/uploads files. This archive can be restored from the admin backup page.",
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for model in BACKUP_MODEL_LIST:
            zf.writestr(f"db/{model.__tablename__}.json", json.dumps(serialize_model_rows(db, model), ensure_ascii=False, indent=2))
        checks = collect_system_checks(db)
        diagnostic_payload = {
            "checked_at": checks["checked_at"].isoformat(sep=" "),
            "warning_count": checks["warning_count"],
            "warnings": checks["warnings"],
            "schema_checks": checks["schema_checks"],
            "orphan_problem_dirs": checks["orphan_problem_dirs"],
            "link_checks": checks["link_checks"],
        }
        zf.writestr("diagnostics.json", json.dumps(diagnostic_payload, ensure_ascii=False, indent=2))
        add_directory_to_zip(zf, Path("problems"), "problems")
        add_directory_to_zip(zf, Path("uploads"), "uploads")
    buffer.seek(0)
    return buffer.getvalue()


def list_saved_backups():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backups = []
    for path in BACKUP_DIR.glob("online_judge_backup_*.zip"):
        if path.is_file():
            backups.append({
                "name": path.name,
                "size_mb": round(path.stat().st_size / (1024 * 1024), 2),
                "modified_at": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
    return sorted(backups, key=lambda item: item["name"], reverse=True)


def replace_directory_contents(source: Path, target: Path) -> None:
    """Keep bind mount roots in place; replace only their children."""
    target.mkdir(parents=True, exist_ok=True)
    for child in target.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(source, target, dirs_exist_ok=True)


def _insert_backup_rows(db, table, rows, progress=None):
    # Old ZIPs can omit columns. Only batch contiguous rows with matching
    # keys, preserving defaults, explicit NULLs and self-reference order.
    start = 0
    stmt = table.insert()
    while start < len(rows):
        end = start + 1
        while (end < min(start + 500, len(rows))
               and rows[end].keys() == rows[start].keys()):
            end += 1
        db.execute(stmt, rows[start:end])
        if progress and (end == len(rows) or end // 10000 != start // 10000):
            progress(f"{table.name}: {end}/{len(rows)}")
        start = end


def restore_backup_zip(db: Session, backup_bytes: bytes, *, progress=None) -> None:
    # Validate JSON and archive paths completely before touching DB or live files.
    with tempfile.TemporaryDirectory(prefix="oj-restore-") as temp, zipfile.ZipFile(io.BytesIO(backup_bytes), "r") as zf:
        if "manifest.json" not in zf.namelist():
            raise ValueError("manifest.json이 없는 백업 파일입니다.")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        if manifest.get("type") not in {"online_judge_full_backup", "online_judge_basic_backup"}:
            raise ValueError("지원하지 않는 백업 형식입니다.")
        # Guard against expansion of a small ZIP into an unbounded restore tree.
        if sum(info.file_size for info in zf.infolist()) > 1024 * 1024 * 1024:
            raise ValueError("압축 해제한 백업은 1GB 이하여야 합니다.")
        model_by_table = {model.__tablename__: model for model in BACKUP_MODEL_LIST}
        restored = {}
        for table in Base.metadata.sorted_tables:
            if table.name in {SignupChallenge.__tablename__, CodeRun.__tablename__, *access.TRANSIENT}:
                restored[table.name] = []
                continue
            model = model_by_table[table.name]
            table_path = f"db/{table.name}.json"
            # Older archives omit optional tables added later.
            if table.name in {SiteAppearance.__tablename__, StudyEntry.__tablename__, PracticeMark.__tablename__} and table_path not in zf.namelist():
                restored[table.name] = []
                continue
            if progress:
                progress(f"Reading {table.name} ...")
            raw_rows = json.loads(zf.read(table_path))
            if not isinstance(raw_rows, list) or any(not isinstance(row, dict) for row in raw_rows):
                raise ValueError(f"잘못된 테이블 데이터: {table.name}")
            if model is JudgeLog:
                before = len(raw_rows)
                raw_rows = [row for row in raw_rows if row.get("event") != "heartbeat"]
                if progress:
                    progress(f"Skipped stale worker heartbeats: {before - len(raw_rows)}")
            restored[table.name] = [
                {column.name: coerce_model_value(column, row[column.name])
                 for column in table.columns if column.name in row}
                for row in raw_rows
            ]
        staged = Path(temp)
        folders = ("problems", "uploads")
        for name in folders:
            (staged / name).mkdir()
            safe_extract_prefix(zf, name, staged / name)

        # Do not restore while workers can write results or read changing test files.
        heartbeat_cutoff = utc_now() - timedelta(minutes=2)
        if db.query(JudgeLog.id).filter(JudgeLog.event == "heartbeat", JudgeLog.created_at >= heartbeat_cutoff).first():
            raise ValueError("채점 워커를 모두 중지한 뒤 마지막 heartbeat에서 2분 후 복구해 주세요.")
        safety = BACKUP_DIR / ("before_restore_files_" + uuid.uuid4().hex)
        safety.mkdir(parents=True)
        for name in folders:
            Path(name).mkdir(parents=True, exist_ok=True)
            shutil.copytree(Path(name), safety / name)
        changed = []
        try:
            table_names = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
            # Preserve old sequences until data insertion and file replacement succeed.
            db.execute(text(f"TRUNCATE {table_names} CONTINUE IDENTITY CASCADE"))
            for table in Base.metadata.sorted_tables:
                _insert_backup_rows(db, table, restored[table.name], progress)
            for name in folders:
                changed.append(name)
                replace_directory_contents(staged / name, Path(name))
            repair_serial_sequences(db.connection())
            db.commit()
        except BaseException:
            db.rollback()
            for name in reversed(changed):
                replace_directory_contents(safety / name, Path(name))
            raise
        db.expire_all()
        RANKING_CACHE.clear()


@app.get("/admin/timing", response_class=HTMLResponse)
def admin_timing(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    context = timing.report(db, request.query_params)
    return templates.TemplateResponse("admin_timing.html", dict(request=request, user=user, **context),
                                      headers={"Cache-Control": "no-store"})


@app.get("/admin/diagnostics", response_class=HTMLResponse)
def admin_diagnostics(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    checks = collect_system_checks(db)
    return templates.TemplateResponse("admin_diagnostics.html", {"request": request, "user": user, "checks": checks})


@app.get("/admin/diagnostics.json")
def admin_diagnostics_json(request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    checks = collect_system_checks(db)
    payload = {
        "checked_at": checks["checked_at"].isoformat(sep=" "),
        "warning_count": checks["warning_count"],
        "warnings": checks["warnings"],
        "schema_checks": checks["schema_checks"],
        "orphan_problem_dirs": checks["orphan_problem_dirs"],
        "link_checks": checks["link_checks"],
        "operational_checks": checks.get("operational_checks", {}),
        "problem_file_rows": [
            {
                "problem_id": row["problem"].id,
                "title": row["problem"].title,
                "input_count": row["input_count"],
                "output_count": row["output_count"],
                "pair_count": row.get("pair_count", 0),
                "empty_output_count": row.get("empty_output_count", 0),
                "status": row["status"],
                "issues": row["issues"],
            }
            for row in checks["problem_file_rows"]
        ],
    }
    return payload


@app.get("/admin/backups", response_class=HTMLResponse)
def admin_backups(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    checks = collect_system_checks(db)
    counts = {
        "users": db.query(User).filter(User.is_admin == False, User.is_deleted == False).count(),  # noqa: E712
        "problems": db.query(Problem).count(),
        "submissions": db.query(Submission).count(),
        "contests": db.query(Contest).count(),
        "groups": db.query(Group).count(),
        "board_posts": db.query(BoardPost).count(),
        "warnings": checks["warning_count"],
    }
    message = request.query_params.get("message", "")
    error = request.query_params.get("error", "")
    return templates.TemplateResponse("admin_backups.html", {
        "request": request,
        "user": user,
        "counts": counts,
        "now": now(),
        "backups": list_saved_backups(),
        "message": message,
        "error": error,
        "restore_confirm_text": BACKUP_RESTORE_CONFIRM_TEXT,
    })


@app.post("/admin/backups/download")
def download_full_backup(request: Request, db: Session = Depends(get_db)):
    require_fresh_admin(request, db)
    created_at = now().strftime("%Y%m%d_%H%M%S")
    filename = f"online_judge_backup_{created_at}.zip"
    return StreamingResponse(
        io.BytesIO(build_backup_zip(db)),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/admin/backups/create")
def create_saved_backup(request: Request, db: Session = Depends(get_db)):
    require_fresh_admin(request, db)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    created_at = now().strftime("%Y%m%d_%H%M%S")
    filename = f"online_judge_backup_{created_at}.zip"
    (BACKUP_DIR / filename).write_bytes(build_backup_zip(db))
    return RedirectResponse(f"/admin/backups?message={urlencode({'': '서버에 백업을 저장했습니다.'})[1:]}", status_code=303)


@app.post("/admin/backups/files/{filename}")
def download_saved_backup(filename: str, request: Request, db: Session = Depends(get_db)):
    require_fresh_admin(request, db)
    if not re.fullmatch(r"online_judge_backup_\d{8}_\d{6}\.zip", filename):
        raise HTTPException(status_code=400, detail="Invalid backup filename")
    path = (BACKUP_DIR / filename).resolve()
    if not path.exists() or path.parent != BACKUP_DIR.resolve():
        raise HTTPException(status_code=404, detail="Backup not found")
    return StreamingResponse(
        open(path, "rb"),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/admin/backups/restore")
async def restore_backup(request: Request, backup_file: UploadFile = File(...), confirm_text: str = Form(""), db: Session = Depends(get_db)):
    require_fresh_admin(request, db)
    if confirm_text.strip() != BACKUP_RESTORE_CONFIRM_TEXT:
        return RedirectResponse(f"/admin/backups?error={urlencode({'': '확인 문구가 일치하지 않아 복구를 취소했습니다.'})[1:]}", status_code=303)
    if not backup_file.filename.lower().endswith(".zip"):
        return RedirectResponse(f"/admin/backups?error={urlencode({'': 'ZIP 백업 파일만 복구할 수 있습니다.'})[1:]}", status_code=303)
    try:
        backup_bytes = await backup_file.read()
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        safety_name = f"before_restore_db_files_{now().strftime('%Y%m%d_%H%M%S')}.zip"
        (BACKUP_DIR / safety_name).write_bytes(build_backup_zip(db))
        restore_backup_zip(db, backup_bytes)
    except Exception as exc:
        db.rollback()
        return RedirectResponse(f"/admin/backups?error={urlencode({'': '복구 실패: ' + str(exc)})[1:]}", status_code=303)
    request.session.clear()
    return RedirectResponse("/login?error=백업 복구가 완료되었습니다. 다시 로그인해주세요.", status_code=303)


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    today_start = local_to_utc(now().replace(hour=0, minute=0, second=0, microsecond=0))
    recent_submissions = db.query(Submission).order_by(Submission.id.desc()).limit(10).all()
    result_rows = db.query(Submission.result, func.count(Submission.id)).group_by(Submission.result).all()
    public_review_problems = db.query(Problem).filter(Problem.origin_type == "group_contest", Problem.review_status == "review_pending").order_by(Problem.id.asc()).all()
    active_ids = active_group_contest_ids(db)
    active_groups = db.query(Group).filter(Group.id.in_(active_ids)).order_by(Group.id.desc()).all() if active_ids else []
    admin_group_contests = db.query(GroupContest).outerjoin(Contest, GroupContest.contest_id == Contest.id).order_by(GroupContest.id.desc()).all()
    return templates.TemplateResponse("admin.html", {
        "request": request,
        "user": user,
        "problem_count": db.query(Problem).count(),
        "user_count": db.query(User).filter(User.is_admin == False, User.is_deleted == False).count(),  # noqa: E712
        "submission_count": db.query(Submission).count(),
        "today_submission_count": db.query(Submission).filter(Submission.created_at >= today_start).count(),
        "contest_count": db.query(Contest).count(),
        "group_count": db.query(Group).count(),
        "school_group_pending": db.query(Group).filter(Group.school_group_request_status == "pending").order_by(Group.id.asc()).all(),
        "public_review_problems": public_review_problems,
        "active_groups": active_groups,
        "admin_group_contests": admin_group_contests,
        "contest_status": contest_status,
        "recent_submissions": recent_submissions,
        "result_rows": result_rows,
        "judge_queue_counts": {key: (current_failed_job_count(db) if key == "FAILED" else db.query(JudgeJob).filter(JudgeJob.status == key).count()) for key in ["QUEUED", "RUNNING", "FAILED"]},
        "active_worker_count": _active_worker_count(db),
        "ranking_cache_size": len(RANKING_CACHE),
        "slow_request_count": len(SLOW_REQUESTS),
        "recent_audit_logs": db.query(AuditLog).order_by(AuditLog.id.desc()).limit(8).all(),
    })


@app.get("/api/site-appearance")
def api_site_appearance(db: Session = Depends(get_db)):
    return JSONResponse(appearance_snapshot(db.get(SiteAppearance, 1)), headers={"Cache-Control": "no-store"})


def render_appearance_admin(request, db, user, values=None, error="", saved=False):
    row = db.get(SiteAppearance, 1)
    return templates.TemplateResponse("admin_appearance.html", {
        "request": request, "user": user, "values": values if values is not None else appearance_form(row),
        "appearance_status": appearance_snapshot(row), "themes": THEMES, "color_modes": COLOR_MODES,
        "error": error, "saved": saved,
    }, status_code=422 if error else 200)


@app.get("/admin/appearance", response_class=HTMLResponse)
def admin_appearance_page(request: Request, saved: bool = False, db: Session = Depends(get_db)):
    return render_appearance_admin(request, db, require_admin(request, db), saved=saved)


@app.post("/admin/appearance", response_class=HTMLResponse)
def admin_save_appearance(
    request: Request, theme: str = Form("default"), color_mode: str = Form("light"),
    starts_at: str = Form(""), ends_at: str = Form(""), no_end: bool = Form(False),
    motion_enabled: bool = Form(False), db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    values = dict(theme=theme, color_mode=color_mode, starts_at=starts_at, ends_at=ends_at,
                  no_end=no_end, motion_enabled=motion_enabled)
    try:
        validated = validate_appearance(values)
    except ValueError as exc:
        return render_appearance_admin(request, db, user, values, error=str(exc))
    save_appearance(db, validated)
    audit_log(db, request, user, "site_appearance_update", "site_appearance", 1,
              f"사이트 디자인: {THEMES[theme]} / {COLOR_MODES[color_mode]} / "
              f"시작(KST): {starts_at or '즉시'} / 종료(KST): {ends_at if not no_end else '무기한'}")
    db.commit()
    return RedirectResponse("/admin/appearance?saved=true", status_code=303)


@app.get("/admin/appearance/preview", response_class=HTMLResponse)
def admin_appearance_preview(
    request: Request, theme: str = "pepero", color_mode: str = "light", motion_enabled: bool = True,
    db: Session = Depends(get_db),
):
    require_admin(request, db)
    if theme not in THEMES or color_mode not in COLOR_MODES:
        raise HTTPException(status_code=422, detail="지원하지 않는 디자인입니다.")
    request.state.appearance_preview = appearance_snapshot(SiteAppearance(
        theme=theme, color_mode=color_mode, motion_enabled=motion_enabled,
    ))
    return site_home(request, db)


@app.get("/admin/algorithm-tags", response_class=HTMLResponse)
def admin_algorithm_tags_page(request: Request, message: str = "", error: str = "", db: Session = Depends(get_db)):
    user = require_admin(request, db)
    tags = db.query(AlgorithmTag).order_by(AlgorithmTag.order_index.asc(), AlgorithmTag.name.asc(), AlgorithmTag.id.asc()).all()
    return templates.TemplateResponse("admin_algorithm_tags.html", {"request": request, "user": user, "tags": tags, "message": message, "error": error})


@app.post("/admin/algorithm-tags")
def admin_create_algorithm_tag(request: Request, name: str = Form(...), key: str = Form(""), description: str = Form(""), order_index: int = Form(0), is_active: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    name = name.strip()[:100]
    key = normalize_algorithm_tag_key(key or name)
    if not name or not key:
        return RedirectResponse("/admin/algorithm-tags?error=태그 이름과 키를 입력해야 합니다.", status_code=303)
    if db.query(AlgorithmTag).filter(AlgorithmTag.key == key).first() is not None:
        return RedirectResponse("/admin/algorithm-tags?error=이미 존재하는 태그 키입니다.", status_code=303)
    tag = AlgorithmTag(key=key, name=name, description=description.strip()[:500], order_index=order_index, is_active=is_active == "on")
    db.add(tag)
    audit_log(db, request, user, "algorithm_tag_create", "algorithm_tag", None, f"알고리즘 태그 생성: {name} ({key})")
    db.commit()
    return RedirectResponse("/admin/algorithm-tags?message=태그를 추가했습니다.", status_code=303)


@app.post("/admin/algorithm-tags/{tag_id}/edit")
def admin_edit_algorithm_tag(tag_id: int, request: Request, name: str = Form(...), description: str = Form(""), order_index: int = Form(0), is_active: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    tag = db.query(AlgorithmTag).filter(AlgorithmTag.id == tag_id).first()
    if tag is None:
        raise HTTPException(status_code=404, detail="Algorithm tag not found")
    tag.name = name.strip()[:100]
    tag.description = description.strip()[:500]
    tag.order_index = order_index
    tag.is_active = is_active == "on"
    audit_log(db, request, user, "algorithm_tag_update", "algorithm_tag", tag.id, f"알고리즘 태그 수정: {tag.name}")
    db.commit()
    return RedirectResponse("/admin/algorithm-tags?message=태그를 수정했습니다.", status_code=303)


@app.post("/admin/algorithm-tags/{tag_id}/delete")
def admin_delete_algorithm_tag(tag_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    tag = db.query(AlgorithmTag).filter(AlgorithmTag.id == tag_id).first()
    if tag is None:
        raise HTTPException(status_code=404, detail="Algorithm tag not found")
    summary = f"알고리즘 태그 삭제: {tag.name} ({tag.key})"
    db.delete(tag)
    audit_log(db, request, user, "algorithm_tag_delete", "algorithm_tag", tag_id, summary)
    db.commit()
    return RedirectResponse("/admin/algorithm-tags?message=태그를 삭제했습니다.", status_code=303)


@app.get("/admin/ratings", response_class=HTMLResponse)
def admin_ratings_page(request: Request, message: str = "", db: Session = Depends(get_db)):
    user = require_admin(request, db)
    users = db.query(User).filter(User.is_deleted == False).order_by(User.ac_rating.desc(), User.id.asc()).all()  # noqa: E712
    return templates.TemplateResponse("admin_ratings.html", {"request": request, "user": user, "users": users, "message": message})


@app.post("/admin/ratings/recalculate-all")
def admin_recalculate_all_ratings(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    count = recalculate_all_user_ratings(db)
    audit_log(db, request, user, "rating_recalculate_all", "user", None, f"전체 유저 레이팅 재계산: {count}명")
    db.commit()
    return RedirectResponse(f"/admin/ratings?message={count}명의 레이팅을 재계산했습니다.", status_code=303)


@app.post("/admin/ratings/users/{user_id}/recalculate")
def admin_recalculate_user_rating(user_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    target = db.query(User).filter(User.id == user_id, User.is_deleted == False).first()  # noqa: E712
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    summary = recalculate_user_rating(db, target)
    audit_log(db, request, user, "rating_recalculate", "user", target.id, f"{target.username} 레이팅 재계산: {summary['rating']}")
    db.commit()
    return RedirectResponse(f"/admin/ratings?message={target.username}의 레이팅을 재계산했습니다.", status_code=303)


@app.get("/admin/security", response_class=HTMLResponse)
def admin_security_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    admins = db.query(User).filter(User.is_admin == True, User.is_deleted == False).order_by(User.id.asc()).all()  # noqa: E712
    all_users = db.query(User).filter(User.is_deleted == False).order_by(User.id.asc()).all()
    return templates.TemplateResponse("admin_security.html", {
        "request": request,
        "user": user,
        "admins": admins,
        "users": all_users,
        "admin_count": len(admins),
    })


@app.post("/admin/security/create-admin")
def admin_security_create_admin(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    full_name: str = Form(""),
    student_id: str = Form(""),
    db: Session = Depends(get_db),
):
    admin = require_fresh_admin(request, db)
    username = username.strip()
    username_error = validate_username_value(username)
    if username_error:
        raise HTTPException(status_code=400, detail=username_error)
    password_error = validate_password_value(password)
    if password_error:
        raise HTTPException(status_code=400, detail=password_error)
    if db.query(User).filter(User.username == username).first() is not None:
        raise HTTPException(status_code=400, detail="이미 사용 중인 아이디입니다.")
    target = User(
        username=username,
        password_hash=hash_password(password),
        is_admin=True,
        full_name=full_name.strip()[:100],
        student_id=student_id.strip()[:50],
        must_change_password=True,
    )
    db.add(target)
    db.flush()
    audit_log(db, request, admin, "admin_create", "user", target.id, f"관리자 계정 생성: {target.username}")
    db.commit()
    return RedirectResponse(url="/admin/security", status_code=303)


def rename_account(db, request, actor, target, username, *, self_service):
    new_name = username.strip()
    error = validate_new_handle(new_name)
    if error:
        raise HTTPException(400, error)
    old_name = target.username
    if new_name == old_name:
        raise HTTPException(400, "현재 아이디와 다른 아이디를 입력해 주세요.")
    if db.query(User.id).filter(User.username == new_name).first():
        raise HTTPException(409, "이미 사용 중인 아이디입니다.")
    if self_service:
        stamp = now()
        if target.username_change_after and stamp < target.username_change_after:
            raise HTTPException(409, f"{format_plain_time(target.username_change_after)} KST부터 변경할 수 있어요.")
        target.username_change_after = next_username_change(stamp)
    target.username = new_name
    try:
        db.flush()  # Unique constraint also handles concurrent claims.
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "이미 사용 중인 아이디입니다.")
    access.revoke_all(db, target.id)
    audit_log(db, request, actor, "username_change" if self_service else "admin_username_change",
              "user", target.id, f"아이디 변경: {old_name} → {new_name}")
    create_message(db, target.id, "아이디 변경 안내",
                   f"{'본인 요청으로' if self_service else '관리자가'} 아이디를 {old_name}에서 {new_name}(으)로 변경했습니다. 다음 로그인부터 새 아이디를 사용하세요.",
                   "username_change")
    db.commit()
    RANKING_CACHE.clear()
    if target.id == actor.id:
        request.session.clear()
        return RedirectResponse("/login?updated=1", status_code=303)
    if target.is_admin:
        return RedirectResponse(f"/admin/security?account={target.id}#username", 303)
    return RedirectResponse(f"/admin/users?member={target.id}#username", 303)


@app.post("/account/username")
def change_my_username(request: Request, username: str = Form(..., max_length=50),
                       password: str = Form(..., max_length=1024), db: Session = Depends(get_db)):
    user = require_login(request, db)
    if user.is_admin:
        raise HTTPException(403, "관리자 보안 설정에서 변경해 주세요.")
    verified, wait = access.authenticate(db, request, user.username, password, "", utc_now(), expected_id=user.id)
    if not verified:
        if wait:
            raise HTTPException(429, f"{wait}초 후 다시 시도해 주세요.", headers={"Retry-After": str(wait)})
        raise HTTPException(403, "현재 비밀번호를 확인해 주세요.")
    target = db.query(User).filter_by(id=user.id).populate_existing().with_for_update().one()
    if target.is_admin or target.is_deleted or not get_current_user(request, db):
        raise HTTPException(403, "다시 로그인해 주세요.")
    return rename_account(db, request, target, target, username, self_service=True)


@app.post("/admin/security/users/{user_id}/username")
@app.post("/admin/users/{user_id}/username")
def admin_security_update_username(user_id: int, request: Request, username: str = Form(..., max_length=50),
                                   db: Session = Depends(get_db)):
    admin = require_fresh_admin(request, db)
    target = db.query(User).filter_by(id=user_id, is_deleted=False).populate_existing().with_for_update().first()
    if not target:
        raise HTTPException(404, "활성 회원을 찾을 수 없습니다.")
    if target.is_admin != request.url.path.startswith("/admin/security/"):
        raise HTTPException(403, "계정 유형에 맞는 관리 화면을 이용해 주세요.")
    return rename_account(db, request, admin, target, username, self_service=False)


@app.post("/admin/security/users/{user_id}/password")
def admin_security_update_password(
    user_id: int,
    request: Request,
    new_password: str = Form(...),
    force_change: str | None = Form(None),
    db: Session = Depends(get_db),
):
    admin = require_fresh_admin(request, db)
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    password_error = validate_password_value(new_password)
    if password_error:
        raise HTTPException(status_code=400, detail=password_error)
    access.revoke_all(db, target.id)
    target.password_hash = hash_password(new_password)
    target.must_change_password = bool(force_change)
    if target.id != admin.id:
        create_message(db, target.id, "비밀번호 변경 안내", "OJ 관리자가 비밀번호를 변경했습니다.", "notice")
    audit_log(db, request, admin, "admin_password_change", "user", target.id, f"비밀번호 변경: {target.username}")
    db.commit()
    return RedirectResponse(url="/admin/security", status_code=303)


@app.post("/admin/security/users/{user_id}/admin-role")
def admin_security_update_admin_role(user_id: int, request: Request, is_admin: str | None = Form(None), db: Session = Depends(get_db)):
    admin = require_fresh_admin(request, db)
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    make_admin = bool(is_admin)
    if target.is_admin and not make_admin:
        admin_count = db.query(User).filter(User.is_admin == True).count()  # noqa: E712
        if admin_count <= 1:
            raise HTTPException(status_code=400, detail="마지막 관리자 권한은 회수할 수 없습니다.")
        if target.id == admin.id:
            raise HTTPException(status_code=400, detail="현재 로그인한 본인의 관리자 권한은 여기서 회수할 수 없습니다.")
    old = target.is_admin
    target.is_admin = make_admin
    if old != target.is_admin:
        access.revoke_all(db, target.id)
        audit_log(db, request, admin, "admin_role_change", "user", target.id, f"관리자 권한 변경: {target.username} -> {'관리자' if target.is_admin else '일반'}")
    db.commit()
    return RedirectResponse(url="/admin/security", status_code=303)


@app.get("/admin/audit-logs", response_class=HTMLResponse)
def admin_audit_logs(
    request: Request,
    action: str = Query(""),
    actor: str = Query(""),
    target_type: str = Query(""),
    page: int = Query(1),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    page = max(page, 1)
    per_page = 50
    query = db.query(AuditLog)
    if action.strip():
        query = query.filter(AuditLog.action.ilike(f"%{action.strip()}%"))
    if actor.strip():
        query = query.filter(AuditLog.actor_username.ilike(f"%{actor.strip()}%"))
    if target_type.strip():
        query = query.filter(AuditLog.target_type == target_type.strip())
    total = query.count()
    logs = query.order_by(AuditLog.id.desc()).offset((page - 1) * per_page).limit(per_page).all()
    actions = [row[0] for row in db.query(AuditLog.action).group_by(AuditLog.action).order_by(AuditLog.action.asc()).all()]
    target_types = [row[0] for row in db.query(AuditLog.target_type).filter(AuditLog.target_type != "").group_by(AuditLog.target_type).order_by(AuditLog.target_type.asc()).all()]
    return templates.TemplateResponse("admin_audit_logs.html", {
        "request": request,
        "user": user,
        "logs": logs,
        "actions": actions,
        "target_types": target_types,
        "filters": {"action": action, "actor": actor, "target_type": target_type},
        "page": page,
        "per_page": per_page,
        "total": total,
    })

@app.get("/admin/performance", response_class=HTMLResponse)
def admin_performance_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    table_counts = [
        {"name": "users", "label": "회원", "count": db.query(User).filter(User.is_admin == False, User.is_deleted == False).count()},  # noqa: E712
        {"name": "problems", "label": "문제", "count": db.query(Problem).count()},
        {"name": "submissions", "label": "제출", "count": db.query(Submission).count()},
        {"name": "contests", "label": "대회", "count": db.query(Contest).count()},
        {"name": "judge_jobs", "label": "채점 작업", "count": db.query(JudgeJob).count()},
    ]
    heavy_contests = (
        db.query(Contest.id, Contest.title, func.count(Submission.id).label("submission_count"))
        .outerjoin(Submission, Submission.contest_id == Contest.id)
        .group_by(Contest.id, Contest.title)
        .order_by(text("submission_count DESC"))
        .limit(10)
        .all()
    )
    queued_jobs = db.query(JudgeJob).filter(JudgeJob.status == "QUEUED").count()
    running_jobs = db.query(JudgeJob).filter(JudgeJob.status == "RUNNING").count()
    failed_jobs = current_failed_job_count(db)
    return templates.TemplateResponse("admin_performance.html", {
        "request": request,
        "user": user,
        "table_counts": table_counts,
        "heavy_contests": heavy_contests,
        "slow_requests": list(reversed(SLOW_REQUESTS)),
        "ranking_cache_size": len(RANKING_CACHE),
        "ranking_cache_ttl": RANKING_CACHE_TTL_SECONDS,
        "queue_counts": {"queued": queued_jobs, "running": running_jobs, "failed": failed_jobs},
    })

@app.get("/admin/notifications", response_class=HTMLResponse)
def admin_notifications_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    recent_messages = db.query(Message).order_by(Message.id.desc()).limit(30).all()
    recent_notices = db.query(BoardPost).filter(BoardPost.board_scope == "site", BoardPost.board_type == "notice").order_by(BoardPost.id.desc()).limit(10).all()
    groups = db.query(Group).order_by(Group.id.desc()).limit(100).all()
    contests = db.query(Contest).order_by(Contest.id.desc()).limit(100).all()
    return templates.TemplateResponse("admin_notifications.html", {
        "request": request,
        "user": user,
        "recent_messages": recent_messages,
        "recent_notices": recent_notices,
        "groups": groups,
        "contests": contests,
    })


@app.post("/admin/notifications/site")
def admin_send_site_notification(
    request: Request,
    title: str = Form(...),
    content: str = Form(""),
    create_board_notice: str | None = Form(None),
    pin_notice: str | None = Form(None),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    title = title.strip()[:200]
    if not title:
        raise HTTPException(status_code=400, detail="제목을 입력해야 합니다.")
    targets = db.query(User).order_by(User.id.asc()).all()
    count = create_messages_for_users(db, targets, title, content, "site_notice")
    if create_board_notice == "on":
        post = BoardPost(
            board_scope="site",
            board_type="notice",
            display_number=next_board_post_display_number(db, board_scope="site"),
            author_id=user.id,
            title=title,
            content=content,
            is_pinned=pin_notice == "on",
        )
        db.add(post)
    db.commit()
    return RedirectResponse(url=f"/admin/notifications?sent={count}", status_code=303)


@app.post("/admin/notifications/group")
def admin_send_group_notification(
    request: Request,
    group_id: int = Form(...),
    title: str = Form(...),
    content: str = Form(""),
    create_board_notice: str | None = Form(None),
    pin_notice: str | None = Form(None),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    title = title.strip()[:200]
    if not title:
        raise HTTPException(status_code=400, detail="제목을 입력해야 합니다.")
    count = notify_group_members(db, group, title, content, "group_notice")
    if create_board_notice == "on":
        post = BoardPost(
            board_scope="group",
            board_type="notice",
            group_id=group.id,
            display_number=next_board_post_display_number(db, board_scope="group", group_id=group.id),
            author_id=user.id,
            title=title,
            content=content,
            is_pinned=pin_notice == "on",
        )
        db.add(post)
    db.commit()
    return RedirectResponse(url=f"/admin/notifications?sent={count}", status_code=303)


@app.post("/admin/notifications/contest")
def admin_send_contest_notification(
    request: Request,
    contest_id: int = Form(...),
    title: str = Form(...),
    content: str = Form(""),
    db: Session = Depends(get_db),
):
    require_admin(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    title = title.strip()[:200]
    if not title:
        raise HTTPException(status_code=400, detail="제목을 입력해야 합니다.")
    targets = contest_participant_users(db, contest.id)
    count = create_messages_for_users(db, targets, title, content, "contest_notice")
    db.commit()
    return RedirectResponse(url=f"/admin/notifications?sent={count}", status_code=303)


def build_admin_problem_query(
    db: Session,
    problem_id: str = "",
    registration_type: str = "all",
    keyword: str = "",
    difficulty: str = "",
    tag: str = "",
    source: str = "",
):
    query = db.query(Problem)

    problem_id = (problem_id or "").strip()
    if problem_id:
        if problem_id.isdigit():
            query = query.filter(Problem.id == int(problem_id))
        else:
            query = query.filter(Problem.display_code.ilike(f"%{problem_id}%"))

    allowed_types = {"all", "regular", "contest_only", "group_contest", "review_pending", "public", "private", "judge_ready", "judge_not_ready", "testcase_warning"}
    if registration_type not in allowed_types:
        registration_type = "all"

    if registration_type == "regular":
        query = query.filter(Problem.is_contest_only == False, Problem.origin_type != "group_contest")  # noqa: E712
    elif registration_type == "contest_only":
        query = query.filter(Problem.is_contest_only == True)  # noqa: E712
    elif registration_type == "group_contest":
        query = query.filter(Problem.origin_type == "group_contest")
    elif registration_type == "review_pending":
        query = query.filter(Problem.review_status == "review_pending")
    elif registration_type == "public":
        query = query.filter(Problem.is_public == True)  # noqa: E712
    elif registration_type == "private":
        query = query.filter(Problem.is_public == False)  # noqa: E712
    elif registration_type == "judge_ready":
        query = query.filter(Problem.is_judge_ready == True)  # noqa: E712
    elif registration_type == "judge_not_ready":
        query = query.filter(Problem.is_judge_ready == False)  # noqa: E712

    keyword = (keyword or "").strip()
    if keyword:
        like = f"%{keyword}%"
        query = query.filter(or_(
            Problem.title.ilike(like),
            Problem.description.ilike(like),
            Problem.tags.ilike(like),
            Problem.source.ilike(like),
            Problem.problem_author.ilike(like),
        ))

    tag = (tag or "").strip()
    if tag:
        query = query.filter(Problem.tags.ilike(f"%{tag}%"))

    source = (source or "").strip()
    if source:
        query = query.filter(Problem.source.ilike(f"%{source}%"))

    return query


@app.get("/admin/problems", response_class=HTMLResponse)
def admin_problem_list(
    request: Request,
    problem_id: str = Query(""),
    registration_type: str = Query("all"),
    keyword: str = Query(""),
    difficulty: str = Query(""),
    tag: str = Query(""),
    source: str = Query(""),
    page: int = Query(1),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    page = max(page, 1)
    per_page = 50
    query = build_admin_problem_query(db, problem_id, registration_type, keyword, difficulty, tag, source)
    if registration_type == "testcase_warning":
        all_candidates = query.order_by(Problem.id.asc()).all()
        filtered = [problem for problem in all_candidates if not testcase_status_for_problem(problem.id)["ok"]]
        total_count = len(filtered)
        total_pages = max((total_count + per_page - 1) // per_page, 1)
        if page > total_pages:
            page = total_pages
        problems = filtered[(page - 1) * per_page: page * per_page]
    else:
        total_count = query.count()
        total_pages = max((total_count + per_page - 1) // per_page, 1)
        if page > total_pages:
            page = total_pages
        problems = query.order_by(Problem.id.asc()).offset((page - 1) * per_page).limit(per_page).all()

    problem_tags_display = problem_tag_display_map(db, problems)

    return templates.TemplateResponse("admin_problems.html", {
        "request": request,
        "user": user,
        "problems": problems,
        "problem_tags_display": problem_tags_display,
        "total_count": total_count,
        "problem_id": (problem_id or "").strip(),
        "registration_type": registration_type if registration_type else "all",
        "keyword": (keyword or "").strip(),
        "tag": (tag or "").strip(),
        "source": (source or "").strip(),
        "page": page,
        "per_page": per_page,
        "total_pages": total_pages,
        "language_options": [{"value": key, "label": language_label(key)} for key in SUPPORTED_LANGUAGES],
    })


@app.post("/admin/problems/bulk-rejudge")
def admin_bulk_rejudge_problems(
    request: Request,
    problem_id: str = Form(""),
    registration_type: str = Form("all"),
    keyword: str = Form(""),
    difficulty: str = Form(""),
    tag: str = Form(""),
    source: str = Form(""),
    confirm_text: str = Form(""),
    rejudge_languages: list[str] = Form([]),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    require_confirm_text(confirm_text, "rejudge")
    selected_languages = normalize_rejudge_language_filters(rejudge_languages)
    query = build_admin_problem_query(db, problem_id, registration_type, keyword, difficulty, tag, source)
    problem_ids = [row[0] for row in query.with_entities(Problem.id).all()]
    if not problem_ids:
        return templates.TemplateResponse("rejudge_result.html", {"request": request, "user": user, "problem": None, "count": 0, "message": "조건에 맞는 문제가 없습니다."})

    submissions = db.query(Submission).filter(Submission.problem_id.in_(problem_ids)).order_by(Submission.id.asc()).all()
    count = rejudge_submissions_in_batches(db, submissions, selected_languages)
    language_note = f" / 언어: {', '.join(language_label(lang) for lang in selected_languages)}" if selected_languages else ""
    create_message(db, user.id, "대량 재채점 등록 완료", f"검색 조건에 해당하는 {len(problem_ids)}개 문제의 제출 {count}건을 재채점 큐에 등록했습니다.{language_note}", "rejudge_notice")
    audit_log(db, request, user, "bulk_rejudge", "problem", None, f"{len(problem_ids)}개 문제, {count}건 재채점 등록{language_note}")
    db.commit()
    return templates.TemplateResponse("rejudge_result.html", {
        "request": request,
        "user": user,
        "problem": None,
        "count": count,
        "message": f"검색 조건에 해당하는 {len(problem_ids)}개 문제의 제출을 재채점 큐에 등록했습니다.{language_note}",
    })


@app.post("/admin/problems/{problem_id}/copy")
def copy_problem(
    problem_id: int,
    request: Request,
    new_problem_id: int = Form(...),
    title: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    source_problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if source_problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    if db.query(Problem).filter(Problem.id == new_problem_id).first():
        raise HTTPException(status_code=400, detail="이미 존재하는 문제 번호입니다.")

    copied = Problem(
        id=new_problem_id,
        title=(title.strip() or f"{source_problem.title} 복사본"),
        description=source_problem.description,
        input_description=source_problem.input_description,
        output_description=source_problem.output_description,
        time_limit=source_problem.time_limit,
        memory_limit=source_problem.memory_limit,
        python_time_limit=getattr(source_problem, "python_time_limit", None),
        c_time_limit=getattr(source_problem, "c_time_limit", None),
        cpp_time_limit=getattr(source_problem, "cpp_time_limit", None),
        java_time_limit=getattr(source_problem, "java_time_limit", None),
        is_contest_only=False,
        is_public=False,
        force_private_submission=source_problem.force_private_submission,
        is_judge_ready=source_problem.is_judge_ready,
        difficulty=source_problem.difficulty,
        tags=source_problem.tags,
        source=source_problem.source,
        problem_author=source_problem.problem_author,
        error_finder=source_problem.error_finder,
        typo_finder=source_problem.typo_finder,
        allowed_languages=source_problem.allowed_languages,
        origin_type="regular",
        review_status="none",
        display_code=None,
    )
    db.add(copied)
    db.flush()

    for example in source_problem.examples:
        db.add(ProblemExample(problem_id=copied.id, input_text=example.input_text, output_text=example.output_text, order_index=example.order_index))
    for note in source_problem.notes:
        db.add(ProblemNote(problem_id=copied.id, content=note.content, order_index=note.order_index))
    for hint in source_problem.hints:
        db.add(ProblemHint(problem_id=copied.id, content=hint.content, order_index=hint.order_index))

    src_dir = problem_dir(source_problem.id)
    dst_dir = problem_dir(copied.id)
    if src_dir.exists():
        if dst_dir.exists():
            shutil.rmtree(dst_dir, ignore_errors=True)
        shutil.copytree(src_dir, dst_dir)
        meta_path = dst_dir / "meta.json"
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                meta["id"] = copied.id
                meta["title"] = copied.title
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass

    audit_log(db, request, user, "problem_copy", "problem", copied.id, f"{source_problem.id}번 문제를 {copied.id}번으로 복제")
    db.commit()
    return RedirectResponse(url=f"/admin/problems/{copied.id}/edit", status_code=303)


@app.get("/admin/problems/new", response_class=HTMLResponse)
def new_problem_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    return templates.TemplateResponse("problem_form.html", problem_form_context(db, request=request, user=user, problem=None, test_inputs="1 2\n---\n10 20", test_outputs="3\n---\n30", testcases=[], sample_inputs="1 2", sample_outputs="3", action="/admin/problems/new", notes_text="", hints_text=""))


@app.post("/admin/problems/new")
def create_problem(request: Request, problem_id: int = Form(...), title: str = Form(...), description: str = Form(...), input_description: str = Form(...), output_description: str = Form(...), time_limit: int = Form(...), memory_limit: int = Form(...), python_time_limit: str = Form(""), c_time_limit: str = Form(""), cpp_time_limit: str = Form(""), java_time_limit: str = Form(""), difficulty: str = Form(""), tier: int = Form(0), judge_priority: int = Form(0), algorithm_tags: list[str] = Form([]), source: str = Form(""), problem_author: str = Form(""), error_finder: str = Form(""), typo_finder: str = Form(""), test_inputs: str = Form(""), test_outputs: str = Form(...), sample_inputs: str = Form(""), sample_outputs: str = Form(""), notes_text: str = Form(""), hints_text: str = Form(""), is_public: str | None = Form(None), is_judge_ready: str | None = Form(None), force_private_submission: str | None = Form(None), allowed_languages: str = Form("python,c,cpp,java"), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if db.query(Problem).filter(Problem.id == problem_id).first():
        return templates.TemplateResponse("problem_form.html", problem_form_context(db, request=request, user=user, error="이미 존재하는 문제 번호입니다.", problem=None, test_inputs=test_inputs, test_outputs=test_outputs, testcases=[], sample_inputs=sample_inputs, sample_outputs=sample_outputs, action="/admin/problems/new", notes_text=notes_text, hints_text=hints_text, selected_tag_keys=set(algorithm_tags or [])))
    try:
        if time_limit < 1 or time_limit > 60 or memory_limit < 16 or memory_limit > 4096:
            raise ValueError("시간 제한은 1~60초, 메모리 제한은 16~4096MB 범위여야 합니다.")
        title = clean_problem_title(title)
        if not title:
            raise ValueError("문제 제목을 입력해 주세요.")
        examples = parse_io_pairs(sample_inputs, sample_outputs, examples=True)
        save_problem_files(problem_id, title, description, input_description, output_description, time_limit, memory_limit, test_inputs, test_outputs, ",".join(parse_allowed_languages(allowed_languages)))
    except ValueError as e:
        return templates.TemplateResponse("problem_form.html", problem_form_context(db, request=request, user=user, error=str(e), problem=None, test_inputs=test_inputs, test_outputs=test_outputs, testcases=[], sample_inputs=sample_inputs, sample_outputs=sample_outputs, action="/admin/problems/new", notes_text=notes_text, hints_text=hints_text, selected_tag_keys=set(algorithm_tags or [])))
    problem = Problem(
        id=problem_id,
        title=title,
        description=description,
        input_description=input_description,
        output_description=output_description,
        time_limit=time_limit,
        memory_limit=memory_limit,
        python_time_limit=optional_time_limit(python_time_limit),
        c_time_limit=optional_time_limit(c_time_limit),
        cpp_time_limit=optional_time_limit(cpp_time_limit),
        java_time_limit=optional_time_limit(java_time_limit),
        difficulty=tier_name(tier),
        tier=max(0, min(30, int(tier or 0))),
        judge_priority=max(-100, min(100, int(judge_priority or 0))),
        tags=selected_algorithm_tags(db, algorithm_tags),
        source=source.strip(),
        problem_author=problem_author.strip(),
        error_finder=error_finder.strip(),
        typo_finder=typo_finder.strip(),
        allowed_languages=",".join(parse_allowed_languages(allowed_languages)),
        is_contest_only=False,
        is_public=is_public == "on",
        is_judge_ready=is_judge_ready == "on",
        force_private_submission=force_private_submission == "on",
    )
    db.add(problem)
    db.flush()
    try:
        save_problem_examples(db, problem, examples)
        save_problem_notes_and_hints(db, problem, notes_text, hints_text)
    except ValueError as e:
        db.rollback()
        return templates.TemplateResponse("problem_form.html", problem_form_context(db, request=request, user=user, error=str(e), problem=None, test_inputs=test_inputs, test_outputs=test_outputs, testcases=[], sample_inputs=sample_inputs, sample_outputs=sample_outputs, action="/admin/problems/new", notes_text=notes_text, hints_text=hints_text, selected_tag_keys=set(algorithm_tags or [])))
    audit_log(db, request, user, "problem_create", "problem", problem.id, f"문제 생성: {problem.title}")
    db.commit()
    return RedirectResponse(url="/", status_code=303)


@app.get("/admin/problems/{problem_id}/edit", response_class=HTMLResponse)
def edit_problem_page(problem_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    if not can_edit_problem(user, problem, db):
        raise HTTPException(status_code=403, detail="문제 수정 권한이 없습니다.")
    test_inputs, test_outputs = read_problem_tests(problem.id)
    sample_inputs, sample_outputs = read_problem_examples(problem)
    return templates.TemplateResponse("problem_form.html", problem_form_context(db, request=request, user=user, problem=problem, test_inputs=test_inputs, test_outputs=test_outputs, testcases=read_problem_testcases(problem.id), sample_inputs=sample_inputs, sample_outputs=sample_outputs, action=f"/admin/problems/{problem.id}/edit", notes_text=read_problem_notes(problem), hints_text=read_problem_hints(problem), can_manage_public_settings=can_manage_problem_public_settings(user, problem)))


@app.post("/admin/problems/{problem_id}/edit")
def edit_problem(problem_id: int, request: Request, title: str = Form(...), description: str = Form(...), input_description: str = Form(...), output_description: str = Form(...), time_limit: int = Form(...), memory_limit: int = Form(...), python_time_limit: str = Form(""), c_time_limit: str = Form(""), cpp_time_limit: str = Form(""), java_time_limit: str = Form(""), difficulty: str = Form(""), tier: int = Form(0), judge_priority: int = Form(0), algorithm_tags: list[str] = Form([]), source: str = Form(""), problem_author: str = Form(""), error_finder: str = Form(""), typo_finder: str = Form(""), test_inputs: str = Form(""), test_outputs: str = Form(...), sample_inputs: str = Form(""), sample_outputs: str = Form(""), notes_text: str = Form(""), hints_text: str = Form(""), is_public: str | None = Form(None), is_judge_ready: str | None = Form(None), force_private_submission: str | None = Form(None), allowed_languages: str = Form("python,c,cpp,java"), promote: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    if not can_edit_problem(user, problem, db):
        raise HTTPException(status_code=403, detail="문제 수정 권한이 없습니다.")
    try:
        if time_limit < 1 or time_limit > 60 or memory_limit < 16 or memory_limit > 4096:
            raise ValueError("시간 제한은 1~60초, 메모리 제한은 16~4096MB 범위여야 합니다.")
        title = clean_problem_title(title)
        if not title:
            raise ValueError("문제 제목을 입력해 주세요.")
        examples = parse_io_pairs(sample_inputs, sample_outputs, examples=True)
        save_problem_files(problem_id, title, description, input_description, output_description, time_limit, memory_limit, test_inputs, test_outputs, ",".join(parse_allowed_languages(allowed_languages)))
    except ValueError as e:
        return templates.TemplateResponse("problem_form.html", problem_form_context(db, request=request, user=user, error=str(e), problem=problem, test_inputs=test_inputs, test_outputs=test_outputs, testcases=read_problem_testcases(problem.id), sample_inputs=sample_inputs, sample_outputs=sample_outputs, action=f"/admin/problems/{problem.id}/edit", notes_text=read_problem_notes(problem), hints_text=read_problem_hints(problem), selected_tag_keys=set(algorithm_tags or [])))
    problem.title = title
    problem.description = description
    problem.input_description = input_description
    problem.output_description = output_description
    problem.time_limit = time_limit
    problem.memory_limit = memory_limit
    problem.python_time_limit = optional_time_limit(python_time_limit)
    problem.c_time_limit = optional_time_limit(c_time_limit)
    problem.cpp_time_limit = optional_time_limit(cpp_time_limit)
    problem.java_time_limit = optional_time_limit(java_time_limit)
    problem.tier = max(0, min(30, int(tier or 0)))
    problem.judge_priority = max(-100, min(100, int(judge_priority or 0)))
    problem.difficulty = tier_name(problem.tier)
    problem.tags = selected_algorithm_tags(db, algorithm_tags)
    problem.source = source.strip()
    problem.problem_author = problem_author.strip()
    problem.error_finder = error_finder.strip()
    problem.typo_finder = typo_finder.strip()
    problem.allowed_languages = ",".join(parse_allowed_languages(allowed_languages))
    if can_manage_problem_public_settings(user, problem):
        problem.is_public = is_public == "on"
        problem.force_private_submission = force_private_submission == "on"
    problem.is_judge_ready = is_judge_ready == "on"
    try:
        save_problem_examples(db, problem, examples)
        save_problem_notes_and_hints(db, problem, notes_text, hints_text)
    except ValueError as e:
        db.rollback()
        return templates.TemplateResponse("problem_form.html", problem_form_context(db, request=request, user=user, error=str(e), problem=problem, test_inputs=test_inputs, test_outputs=test_outputs, testcases=read_problem_testcases(problem.id), sample_inputs=sample_inputs, sample_outputs=sample_outputs, action=f"/admin/problems/{problem.id}/edit", notes_text=read_problem_notes(problem), hints_text=read_problem_hints(problem), selected_tag_keys=set(algorithm_tags or [])))
    promoted = False
    if promote == "on" and can_manage_problem_public_settings(user, problem):
        promoted = True
        problem.is_contest_only = False
        problem.is_public = True
        problem.force_private_submission = False
        problem.review_status = "approved"
        problem.display_code = None
    audit_log(db, request, user, "problem_promote" if promoted else "problem_edit", "problem", problem.id, f"문제 수정: {problem.title}")
    db.commit()
    return RedirectResponse(url=f"/admin/problems/{problem.id}/edit", status_code=303)


@app.post("/admin/problems/{problem_id}/rejudge")
def rejudge_problem(problem_id: int, request: Request, confirm_text: str = Form(""), rejudge_languages: list[str] = Form([]), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    require_confirm_text(confirm_text, "rejudge")
    selected_languages = normalize_rejudge_language_filters(rejudge_languages)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")

    submissions = db.query(Submission).filter(Submission.problem_id == problem.id).order_by(Submission.id.asc()).all()
    count = rejudge_submissions_in_batches(db, submissions, selected_languages, commit_every=50)
    language_note = f" / 언어: {', '.join(language_label(lang) for lang in selected_languages)}" if selected_languages else ""
    create_message(db, user.id, "문제 재채점 등록 완료", f"{problem.id}번 문제의 제출 {count}건을 재채점 큐에 등록했습니다.{language_note}", "rejudge_notice")
    audit_log(db, request, user, "problem_rejudge", "problem", problem.id, f"{count}건 재채점 등록{language_note}")
    db.commit()
    return templates.TemplateResponse("rejudge_result.html", {
        "request": request,
        "user": user,
        "problem": problem,
        "count": count,
        "message": f"{problem.id}번 문제의 제출을 재채점 큐에 등록했습니다.{language_note}",
    })


@app.post("/admin/submissions/rejudge-after")
def rejudge_submissions_after(
    request: Request,
    start_submission_id: int = Form(...),
    confirm_text: str = Form(""),
    rejudge_languages: list[str] = Form([]),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    require_confirm_text(confirm_text, "rejudge")
    selected_languages = normalize_rejudge_language_filters(rejudge_languages)
    submissions = db.query(Submission).filter(Submission.id >= start_submission_id).order_by(Submission.id.asc()).all()
    count = rejudge_submissions_in_batches(db, submissions, selected_languages)
    language_note = f" / 언어: {', '.join(language_label(lang) for lang in selected_languages)}" if selected_languages else ""
    create_message(db, user.id, "범위 재채점 등록 완료", f"제출 #{start_submission_id} 이후 제출 {count}건을 재채점 큐에 등록했습니다.{language_note}", "rejudge_notice")
    audit_log(db, request, user, "submission_range_rejudge", "submission", start_submission_id, f"제출 #{start_submission_id} 이후 {count}건 재채점 등록{language_note}")
    db.commit()
    return templates.TemplateResponse("rejudge_result.html", {
        "request": request,
        "user": user,
        "problem": None,
        "count": count,
        "message": f"제출 #{start_submission_id} 이후 제출을 재채점 큐에 등록했습니다.{language_note}",
    })


@app.post("/admin/submissions/{submission_id}/rejudge")
def rejudge_single_submission(submission_id: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    require_confirm_text(confirm_text, "rejudge")
    submission = db.query(Submission).filter(Submission.id == submission_id).first()
    if submission is None:
        raise HTTPException(status_code=404, detail="Submission not found")
    rejudge_submission(submission, db=db)
    audit_log(db, request, user, "submission_rejudge", "submission", submission.id, f"제출 #{submission.id} 재채점 등록")
    db.commit()
    return RedirectResponse(url=f"/submissions/{submission.id}", status_code=303)


@app.post("/admin/submissions/{submission_id}/delete")
def delete_submission_admin(submission_id: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    require_confirm_text(confirm_text, "delete_submission")
    submission = db.query(Submission).filter(Submission.id == submission_id).first()
    if submission is None:
        raise HTTPException(status_code=404, detail="Submission not found")
    audit_log(db, request, user, "submission_delete", "submission", submission.id, f"제출 삭제: #{submission.id}")
    delete_submission_tree(db, submission)
    db.commit()
    return RedirectResponse(url="/submissions", status_code=303)


@app.post("/admin/problems/{problem_id}/delete")
def delete_problem_admin(problem_id: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_fresh_admin(request, db)
    require_confirm_text(confirm_text, "delete_problem")
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    audit_log(db, request, user, "problem_delete", "problem", problem.id, f"문제 삭제: {problem.title}")
    delete_problem_tree(db, problem)
    db.commit()
    return RedirectResponse(url="/", status_code=303)


@app.post("/admin/problems/{problem_id}/testcases/add")
def add_testcase_route(problem_id: int, request: Request, input_text: str = Form(""), output_text: str = Form(""), db: Session = Depends(get_db)):
    require_admin(request, db)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    append_problem_testcase(problem.id, input_text, output_text)
    return RedirectResponse(url=f"/admin/problems/{problem.id}/edit#testcases", status_code=303)


@app.post("/admin/problems/{problem_id}/testcases/{case_index}/edit")
def edit_testcase_route(problem_id: int, case_index: int, request: Request, input_text: str = Form(""), output_text: str = Form(""), db: Session = Depends(get_db)):
    require_admin(request, db)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    try:
        update_problem_testcase(problem.id, case_index, input_text, output_text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=f"/admin/problems/{problem.id}/edit#testcases", status_code=303)


@app.post("/admin/problems/{problem_id}/testcases/{case_index}/delete")
def delete_testcase_route(problem_id: int, case_index: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    require_admin(request, db)
    require_confirm_text(confirm_text, "delete_testcase")
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    try:
        delete_problem_testcase(problem.id, case_index)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=f"/admin/problems/{problem.id}/edit#testcases", status_code=303)


@app.post("/admin/contests/{contest_id}/rejudge")
def rejudge_contest(contest_id: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    require_confirm_text(confirm_text, "rejudge")
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    submissions = db.query(Submission).filter(Submission.contest_id == contest.id).order_by(Submission.id.asc()).all()
    count = 0
    for submission in submissions:
        rejudge_submission(submission, db=db)
        count += 1
        db.commit()
    return templates.TemplateResponse("rejudge_result.html", {"request": request, "user": user, "problem": None, "contest": contest, "count": count})


@app.post("/admin/group-practices/{practice_id}/rejudge")
def rejudge_group_practice(practice_id: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    require_confirm_text(confirm_text, "rejudge")
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id).first()
    if practice is None:
        raise HTTPException(status_code=404, detail="Practice not found")
    group = db.query(Group).filter(Group.id == practice.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    submissions = db.query(Submission).filter(Submission.practice_id == practice.id).order_by(Submission.id.asc()).all()
    for submission in submissions:
        rejudge_submission(submission, db=db)
        db.commit()
    return RedirectResponse(url=f"/groups/{practice.group_id}#practice", status_code=303)


@app.get("/groups", response_class=HTMLResponse)
def groups_page(request: Request, q: str = "", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    query = db.query(Group).options(joinedload(Group.owner), selectinload(Group.members).joinedload(GroupMember.user))
    if not user or not user.is_admin:
        query = query.filter(Group.is_public.is_(True) if not user else (
            Group.is_public.is_(True) | (Group.owner_id == user.id) | Group.members.any(user_id=user.id)))
    if q.strip():
        query = query.filter(Group.name.ilike(f"%{q.strip()}%"))
    active_ids = active_group_contest_ids(db) if user and user.is_admin else set()
    groups = query.order_by(Group.id.desc()).all()
    roles = {m.group_id: m.role for group in groups for m in group.members if user and m.user_id == user.id}
    roles.update({group.id: "owner" for group in groups if user and group.owner_id == user.id})
    groups.sort(key=lambda g: (g.id not in active_ids, g.id not in roles, -g.id))
    scope = request.query_params.get("scope", "all")
    if scope == "mine" and user:
        groups = [g for g in groups if g.id in roles]
    elif scope == "school":
        groups = [g for g in groups if is_approved_school_group(g)]
    else:
        scope = "all"
    return templates.TemplateResponse("groups.html", dict(request=request, user=user, groups=groups, q=q,
        active_group_ids=active_ids, roles=roles, scope=scope, school_group=is_approved_school_group))


@app.get("/groups/new", response_class=HTMLResponse)
def new_group_page(request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    return templates.TemplateResponse("group_form.html", {"request": request, "user": user, "error": None})


@app.post("/groups/new")
def create_group(request: Request, name: str = Form(""), description: str = Form(""), is_public: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    name = name.strip()
    error = None
    if not name or len(name) > 100:
        error = "그룹명은 1자 이상 100자 이하로 입력해 주세요."
    elif db.query(Group).filter(Group.name == name).first():
        error = "이미 존재하는 그룹 이름입니다."
    if error:
        return templates.TemplateResponse("group_form.html", {
            "request": request, "user": user, "error": error, "group_name": name,
            "description": description, "public": is_public == "on",
        })
    group = Group(name=name, description=description, owner_id=user.id, is_public=is_public == "on")
    db.add(group)
    db.flush()
    ensure_group_owner_membership(db, group, user)
    db.commit()
    db.refresh(group)
    return RedirectResponse(url=f"/groups/{group.id}#overview", status_code=303)


def group_practice_cards(db: Session, group: Group, user: User):
    """Build personal progress without loading other members' submissions."""
    practices = db.query(GroupPractice).filter_by(group_id=group.id).order_by(GroupPractice.id.desc()).all()
    if not practices:
        return [], None
    items_by_id = {p.id: [] for p in practices}
    items = db.query(GroupPracticeProblem).options(joinedload(GroupPracticeProblem.problem)).filter(
        GroupPracticeProblem.practice_id.in_(list(items_by_id))
    ).order_by(GroupPracticeProblem.order_index, GroupPracticeProblem.id).all()
    for item in items:
        items_by_id[item.practice_id].append(item)
    cards = []
    for practice in practices:
        entries = items_by_id[practice.id]
        row = practice_results(db, practice, [user], entries)[0]
        total, solved = len(entries), row["solved_count"]
        state = "종료" if group_practice_is_closed(practice) else "진행 중" if group_practice_is_open(practice) else "시작 전"
        pending = [cell for cell in row["cells"] if not cell["solved"] and cell["problem"]]
        next_cell = next((c for c in pending if c["attempts"]), pending[0] if pending else None)
        cards.append(dict(item=practice, state=state, total=total, solved=solved, cells=row["cells"],
                          remaining=total - solved, next_cell=next_cell, percent=round(100 * solved / total) if total else 0))

    # Only an open, non-empty assignment may be featured, even after a class is disabled.
    pinned = group.home_practice_id if is_approved_school_group(group) else None
    choices = [c for c in cards if c["state"] == "진행 중" and c["total"]]
    featured = min(choices, key=lambda c: (
        c["item"].id != pinned, not c["remaining"], c["item"].end_time or datetime.max, -c["item"].id
    ), default=None)
    return cards, featured


def group_schedule(cards, contests):
    events = []
    current = now()
    for card in cards:
        practice = card["item"]
        if card["state"] == "종료":
            continue
        upcoming = card["state"] == "시작 전"
        date = practice.start_time if upcoming else practice.end_time
        if date and date > current:
            events.append((date, practice.title, "시작" if upcoming else "마감",
                           f"/groups/{practice.group_id}/practices/{practice.id}"))
    for link in contests:
        contest = link.contest
        if not contest or contest.is_ended or contest.end_time <= current:
            continue
        upcoming = contest.start_time > current
        events.append((contest.start_time if upcoming else contest.end_time, link.title,
                       "대회 시작" if upcoming else "대회 종료", f"/contests/{contest.id}"))
    return sorted(events)[:4]


def group_content(db: Session, group: Group, user: User, tab: str, managing: bool) -> dict:
    data = {}
    if tab in ("home", "practice"):
        cards, featured = group_practice_cards(db, group, user)
        data.update(cards=cards, featured=featured)
    if tab in ("home", "contests"):
        links = db.query(GroupContest).options(joinedload(GroupContest.contest)).filter_by(
            group_id=group.id).order_by(GroupContest.id.desc()).all()
        if not managing:
            links = [link for link in links if link.contest and link.contest.is_public]
        data["group_contests"] = links
        if tab == "contests":
            data["contest_counts"] = dict(db.query(ContestProblem.contest_id, func.count(ContestProblem.problem_id))
                .filter(ContestProblem.contest_id.in_([link.contest_id for link in links]))
                .group_by(ContestProblem.contest_id).all())
    if tab == "home":
        data["events"] = group_schedule(cards, links)
    if tab == "problemsets":
        sets = db.query(GroupProblemSet).filter_by(group_id=group.id).order_by(GroupProblemSet.id.desc()).all()
        sets_items = {ps.id: [] for ps in sets}
        for item in db.query(GroupProblemSetProblem).options(joinedload(GroupProblemSetProblem.problem)).filter(
            GroupProblemSetProblem.problem_set_id.in_(list(sets_items))
        ).order_by(GroupProblemSetProblem.order_index, GroupProblemSetProblem.id):
            sets_items[item.problem_set_id].append(item)
        data.update(problem_sets=sets, problem_set_items=sets_items)
    return data


def group_members(group):
    return sorted((m for m in group.members if m.user and not m.user.is_deleted and not m.user.is_admin),
                  key=lambda m: (m.role != "owner", m.role != "admin", m.user.username.lower()))


def load_group(db, group_id, user):
    group = db.query(Group).options(joinedload(Group.owner), selectinload(Group.members).joinedload(
        GroupMember.user)).filter_by(id=group_id).first()
    if not group or not can_view_group(user, group):
        raise HTTPException(status_code=404, detail="그룹을 찾을 수 없습니다.")
    return group


@app.get("/groups/{group_id}", response_class=HTMLResponse)
def group_detail(group_id: int, request: Request, tab: str = "home", board_type: str = "", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    group = load_group(db, group_id, user)
    membership = get_group_membership(db, user, group)
    can_manage = user_can_manage_group(user, group)
    access = bool(membership or can_manage)
    if board_type:
        tab = "board"
    if not access or tab not in ("practice", "contests", "problemsets", "board", "members"):
        tab = "home"
    context = dict(request=request, user=user, group=group, membership=membership, tab=tab,
                   can_manage=can_manage, access=access, school=is_approved_school_group(group))
    if access:
        context.update(group_content(db, group, user, tab, False))
        if tab == "members":
            context["members"] = group_members(group)
        if tab in ("board", "home"):
            posts = db.query(BoardPost).options(joinedload(BoardPost.author)).filter_by(
                board_scope="group", group_id=group.id).order_by(BoardPost.is_pinned.desc(), BoardPost.id.desc())
            if tab == "home":
                context["notices"] = posts.filter_by(board_type="notice").limit(3).all()
                context["recent"] = posts.filter(BoardPost.board_type != "notice").limit(4).all()
            else:
                kind = board_type if board_type in GROUP_BOARD_TABS else "all"
                context["active_group_board_type"] = kind
                context["group_posts"] = (posts if kind == "all" else posts.filter_by(board_type=kind)).limit(30).all()
    elif user:
        context["pending_request"] = db.query(GroupJoinRequest).filter_by(
            group_id=group.id, user_id=user.id, status="pending").first()
    return templates.TemplateResponse("group_detail.html", context)


@app.get("/groups/{group_id}/admin", response_class=HTMLResponse)
def group_admin(group_id: int, request: Request, tab: str = "overview", invite_error: str = "",
                invite_message: str = "", db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = load_group(db, group_id, user)
    require_group_owner_or_admin(user, group)
    if tab not in ("members", "join", "practice", "problemsets", "contests", "notify", "settings"):
        tab = "overview"
    requests = db.query(GroupJoinRequest).options(joinedload(GroupJoinRequest.user)).filter_by(
        group_id=group.id, status="pending").order_by(GroupJoinRequest.id).all()
    school = is_approved_school_group(group)
    start, end = default_event_times()
    context = dict(request=request, user=user, group=group, tab=tab, school=school, join_requests=requests,
                   can_manage_members=is_group_owner_or_site_admin(user, group), members=group_members(group),
                   can_school_group_member_admin=can_manage_school_group_members(user, group, db),
                   default_start=format_datetime_local(start), default_end=format_datetime_local(end),
                   invite_error=invite_error, invite_message=invite_message)
    if tab == "overview":
        context.update(practice_count=db.query(GroupPractice).filter_by(group_id=group.id).count(),
                       set_count=db.query(GroupProblemSet).filter_by(group_id=group.id).count(),
                       contest_count=db.query(GroupContest).filter_by(group_id=group.id).count())
    else:
        context.update(group_content(db, group, user, tab, True))
    return templates.TemplateResponse("group_admin.html", context)


@app.post("/groups/{group_id}/home-practice")
def select_home_practice(group_id: int, request: Request, practice_id: int = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = load_group(db, group_id, user)
    require_group_owner_or_admin(user, group)
    if not is_approved_school_group(group):
        raise HTTPException(status_code=403, detail="승인된 학교 분반에서만 대표 과제를 지정할 수 있습니다.")
    if practice_id:
        practice = db.query(GroupPractice).filter_by(group_id=group.id, id=practice_id).first()
        if not practice or group_practice_is_closed(practice):
            raise HTTPException(status_code=400, detail="진행 중이거나 예정된 분반 과제를 선택해 주세요.")
    group.home_practice_id = practice_id or None
    db.commit()
    return RedirectResponse(f"/groups/{group.id}/admin?tab=practice", status_code=303)


@app.get("/groups/{group_id}/classroom", response_class=HTMLResponse)
def class_history(request: Request, group_id: int, practice: int = 0, student: int = 0,
                  problem: int = 0, verdict: str = "", page: int = Query(1, ge=1, le=100000),
                  submission: int = 0, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.get(Group, group_id)
    if not can_manage_school_group_members(user, group, db):
        raise HTTPException(403)
    selected, snippet = None, None
    if submission:
        selected = classroom.attempts(db, group.id).filter(Submission.id == submission).first()
        if not selected or (student and selected.user_id != student) or (
                practice and practice != selected.practice_id) or (problem and selected.problem_id != problem):
            raise HTTPException(404)
        if user.is_admin or selected.user_id == user.id or not (
                selected.problem.force_private_submission or selected.problem.is_contest_only):
            snippet = authoring.Renderer().block_code(selected.code, selected.language)
            if user.id != selected.user_id:
                audit_log(db, request, user, "class_code_view", "submission", selected.id, f"분반 {group.id}")
                if not user.is_admin:
                    create_message(db, selected.user_id, "과제 코드 열람 알림",
                                   f"{group.name} 담당자 {user.username}님이 제출 #{selected.id} 코드를 확인했습니다.",
                                   "code_view", related_group_id=group.id, related_submission_id=selected.id)
                db.commit()
    context = classroom.dashboard(db, group.id, practice, student, problem, verdict, page)
    return templates.TemplateResponse("classroom.html", dict(
        request=request, user=user, group=group, practice=practice, student=student, problem=problem,
        verdict=verdict, page=page, selected=selected, snippet=snippet, **context),
        headers={"Cache-Control": "private, no-store"})


@app.post("/groups/{group_id}/practices/{practice_id}/feedback")
def practice_feedback(group_id: int, practice_id: int, request: Request, student: int = Form(...),
                      submission_id: int = Form(0), line: int = Form(0, ge=0),
                      content: str = Form(..., max_length=32000), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.get(Group, group_id)
    if not can_manage_school_group_members(user, group, db):
        raise HTTPException(403)
    practice = db.query(GroupPractice).filter_by(id=practice_id, group_id=group.id).first()
    recipient = db.query(User).join(GroupMember, GroupMember.user_id == User.id).filter(
        GroupMember.group_id == group.id, User.id == student, User.is_deleted.is_(False)).first()
    if not practice or not recipient or user.id == student:
        raise HTTPException(404)
    if not content.removeprefix(authoring.MARK).strip():
        raise HTTPException(400, "피드백을 입력하세요.")
    title = f"[과제 피드백] {group.name} · {practice.title} · {user.username}"
    if submission_id:
        attempt = classroom.attempts(db, group.id).filter(
            Submission.id == submission_id, Submission.user_id == student,
            Submission.practice_id == practice.id).first()
        if not attempt:
            raise HTTPException(404)
        if line and (not user.is_admin and (attempt.problem.force_private_submission or attempt.problem.is_contest_only)):
            raise HTTPException(403)
        if line and line > len(attempt.code.splitlines()):
            raise HTTPException(400, "제출 코드의 줄 번호를 확인하세요.")
        where = f" · {line}행" if line else ""
        title = f"[과제 피드백] 제출 #{attempt.id}{where} · {attempt.problem_id}번 · {practice.title} · {user.username}"
    create_message(db, student, title[:200], content, "feedback", related_group_id=group.id,
                   related_submission_id=submission_id or None)
    audit_log(db, request, user, "practice_feedback", "practice", practice.id, f"수신 회원 번호 {student}")
    db.commit()
    if submission_id:
        return RedirectResponse(f"/groups/{group.id}/classroom?practice={practice.id}&student={student}&sent={submission_id}#attempts", 303)
    return RedirectResponse(f"/groups/{group.id}/practices/{practice.id}?sent=1#feedback", 303)


@app.get("/groups/{group_id}/practices/{practice_id}", response_class=HTMLResponse)
def group_practice_detail(group_id: int, practice_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id, GroupPractice.group_id == group_id).first()
    if group is None or practice is None or not can_view_group(user, group):
        raise HTTPException(status_code=404, detail="Practice not found")
    if not (user and (is_group_member(user, group) or user_can_manage_group(user, group))):
        raise HTTPException(status_code=403, detail="그룹 회원만 연습을 볼 수 있습니다.")
    can_manage = user_can_manage_group(user, group)
    items = db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice.id).order_by(GroupPracticeProblem.order_index.asc(), GroupPracticeProblem.id.asc()).all()
    members = list(group.members)
    board = build_practice_board(db, practice, members, items)
    progress_rows = build_group_problem_progress(db, members, [item.problem_id for item in items], practice_id=practice.id) if can_manage else []
    return templates.TemplateResponse("group_practice_detail.html", {
        "request": request,
        "user": user,
        "group": group,
        "practice": practice,
        "school": is_approved_school_group(group),
        "items": items,
        "board": board,
        "can_feedback": can_manage_school_group_members(user, group, db),
        "membership": get_group_membership(db, user, group),
        "progress_rows": progress_rows,
        "can_manage": can_manage,
        "practice_is_closed": group_practice_is_closed,
        "practice_is_open": group_practice_is_open,
    })


@app.post("/groups/{group_id}/board/new")
def create_group_board_post(group_id: int, request: Request, board_type: str = Form("general"), title: str = Form(...), content: str = Form(""), is_pinned: str | None = Form(None), problem_number: str = Form(""), submission_number: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    if not (is_group_member(user, group) or user_can_manage_group(user, group)):
        raise HTTPException(status_code=403, detail="Permission denied")
    board_type = normalize_board_type(board_type, group=True)
    if board_type == "notice" and not user_can_manage_group(user, group):
        raise HTTPException(status_code=403, detail="그룹 공지는 그룹 관리자 이상만 작성할 수 있습니다.")
    post = BoardPost(board_scope="group", board_type=board_type, display_number=next_board_post_display_number(db, board_scope="group", group_id=group.id), group_id=group.id, author_id=user.id, title=title.strip()[:200], content=content, is_pinned=(is_pinned == "on" and user_can_manage_group(user, group)))
    db.add(post)
    set_question_links(db, post, user, problem_number, submission_number)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/board/{post.id}", status_code=303)


@app.post("/groups/{group_id}/notifications/send")
def send_group_notification_from_group(
    group_id: int,
    request: Request,
    title: str = Form(...),
    content: str = Form(""),
    create_board_notice: str | None = Form(None),
    pin_notice: str | None = Form(None),
    db: Session = Depends(get_db),
):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    if not user_can_manage_group(user, group):
        raise HTTPException(status_code=403, detail="그룹 알림은 그룹 관리자 이상만 보낼 수 있습니다.")
    title = title.strip()[:200]
    if not title:
        raise HTTPException(status_code=400, detail="제목을 입력해야 합니다.")
    notify_group_members(db, group, title, content, "group_notice")
    if create_board_notice == "on":
        db.add(BoardPost(
            board_scope="group",
            board_type="notice",
            group_id=group.id,
            display_number=next_board_post_display_number(db, board_scope="group", group_id=group.id),
            author_id=user.id,
            title=title,
            content=content,
            is_pinned=pin_notice == "on",
        ))
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=notify&sent=1", status_code=303)


@app.get("/groups/{group_id}/board/{post_id}", response_class=HTMLResponse)
def group_board_post_detail(group_id: int, post_id: int, request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None or not can_view_group(user, group):
        raise HTTPException(status_code=404, detail="Group not found")
    if not (user and (is_group_member(user, group) or user_can_manage_group(user, group))):
        raise HTTPException(status_code=403, detail="그룹 게시판은 그룹 회원만 볼 수 있습니다.")
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "group", BoardPost.group_id == group.id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    comments = db.query(BoardComment).filter(BoardComment.post_id == post.id).order_by(BoardComment.id.asc()).all()
    return templates.TemplateResponse("group_board_post.html", {"request": request, "user": user, "group": group, "post": post, "board_name": GROUP_BOARD_TYPES.get(post.board_type, post.board_type), "can_manage_post": can_manage_group_board_post(user, group, post), "can_pin_post": user_can_manage_group(user, group), "comments": comments, **question_context(db, post, user)})


@app.post("/groups/{group_id}/board/{post_id}/edit")
def edit_group_board_post(group_id: int, post_id: int, request: Request, board_type: str = Form("general"), title: str = Form(...), content: str = Form(""), is_pinned: str | None = Form(None), problem_number: str = Form(""), submission_number: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "group", BoardPost.group_id == group.id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not can_manage_group_board_post(user, group, post):
        raise HTTPException(status_code=403, detail="Permission denied")
    board_type = normalize_board_type(board_type, group=True)
    if board_type == "notice" and not user_can_manage_group(user, group):
        raise HTTPException(status_code=403, detail="그룹 공지는 그룹 관리자 이상만 사용할 수 있습니다.")
    post.board_type = board_type
    post.title = title.strip()[:200]
    post.content = content
    if user_can_manage_group(user, group):
        post.is_pinned = is_pinned == "on"
    set_question_links(db, post, user, problem_number, submission_number)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/board/{post.id}", status_code=303)


@app.post("/groups/{group_id}/board/{post_id}/delete")
def delete_group_board_post(group_id: int, post_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "group", BoardPost.group_id == group.id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if not can_manage_group_board_post(user, group, post):
        raise HTTPException(status_code=403, detail="Permission denied")
    group_id_value = group.id
    db.query(BoardComment).filter(BoardComment.post_id == post.id).delete()
    db.delete(post)
    db.commit()
    return RedirectResponse(url=f"/groups/{group_id_value}#board", status_code=303)


@app.post("/groups/{group_id}/board/{post_id}/comments")
def create_group_board_comment(group_id: int, post_id: int, request: Request, content: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None or not can_view_group(user, group):
        raise HTTPException(status_code=404, detail="Group not found")
    if not (is_group_member(user, group) or user_can_manage_group(user, group)):
        raise HTTPException(status_code=403, detail="Permission denied")
    post = db.query(BoardPost).filter(BoardPost.id == post_id, BoardPost.board_scope == "group", BoardPost.group_id == group.id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if content.strip():
        db.add(BoardComment(post_id=post.id, author_id=user.id, content=content.strip()))
        db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/board/{post.id}", status_code=303)


@app.post("/groups/{group_id}/board/{post_id}/comments/{comment_id}/delete")
def delete_group_board_comment(group_id: int, post_id: int, comment_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    post = db.query(BoardPost).filter_by(id=post_id, board_scope="group", group_id=group_id).with_for_update().first()
    if not post or not (is_group_member(user, group) or user_can_manage_group(user, group)):
        raise HTTPException(404)
    comment = db.query(BoardComment).filter(BoardComment.id == comment_id, BoardComment.post_id == post_id).first()
    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    if not (user.is_admin or user_can_manage_group(user, group) or comment.author_id == user.id):
        raise HTTPException(status_code=403, detail="Permission denied")
    if post.accepted_comment_id == comment.id:
        post.accepted_comment_id = None
    db.delete(comment)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/board/{post_id}", status_code=303)


@app.post("/groups/{group_id}/join")
def join_group(group_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    if not group.is_public:
        raise HTTPException(status_code=404, detail="Group not found")
    if is_group_member(user, group):
        return RedirectResponse(url=f"/groups/{group.id}#overview", status_code=303)

    pending = db.query(GroupJoinRequest).filter(
        GroupJoinRequest.group_id == group.id,
        GroupJoinRequest.user_id == user.id,
        GroupJoinRequest.status == "pending",
    ).first()
    if pending is None:
        db.add(GroupJoinRequest(group_id=group.id, user_id=user.id, status="pending"))
        create_message(
            db,
            group.owner_id,
            "그룹 가입 신청",
            f"{user.username}님이 {group.name} 그룹 가입을 신청했습니다. 그룹 관리의 가입 및 초대에서 승인/거절할 수 있습니다.",
            "notice",
            related_group_id=group.id,
        )
        db.commit()
    return RedirectResponse(url=f"/groups/{group.id}#overview", status_code=303)


@app.post("/groups/{group_id}/leave")
def leave_group(group_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    membership = db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.user_id == user.id).first()
    if membership and membership.role != "owner":
        db.delete(membership)
        db.commit()
    return RedirectResponse(url="/groups", status_code=303)


@app.post("/groups/{group_id}/delete")
def delete_group(group_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_site_admin(user, group)

    group_name = group.name
    audit_log(db, request, user, "group_delete", "group", group.id, f"그룹 삭제: {group_name}")
    # 서비스 계층에서 하위 항목/연습 제출 참조까지 안전하게 정리한다.
    delete_group_tree(db, group)
    db.commit()
    return RedirectResponse(url="/groups", status_code=303)


@app.post("/groups/{group_id}/transfer-owner")
def transfer_group_owner(group_id: int, request: Request, username: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_site_admin(user, group)

    target = db.query(User).filter(User.username == username).first()
    if target is None or getattr(target, "is_deleted", False):
        raise HTTPException(status_code=404, detail="User not found")

    target_membership = db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.user_id == target.id).first()
    if target_membership is None:
        raise HTTPException(status_code=400, detail="그룹 회원에게만 소유권을 양도할 수 있습니다.")

    old_owner_membership = db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.user_id == group.owner_id).first()
    if old_owner_membership:
        old_owner_membership.role = "member"
    target_membership.role = "owner"
    group.owner_id = target.id
    create_message(db, target.id, "그룹 소유권 양도", f"{group.name} 그룹의 소유자가 되었습니다.", "notice", related_group_id=group.id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}#overview", status_code=303)


def unread_count(db: Session, user_id: int) -> int:
    return db.query(Message).filter_by(user_id=user_id, is_read=False).count()


@app.get("/api/messages/unread")
def message_count(request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    return JSONResponse({"unread": unread_count(db, user.id)}, headers={"Cache-Control": "no-store"})


@app.get("/messages", response_class=HTMLResponse)
def messages_page(request: Request, view: str = "", page: int = Query(1, ge=1, le=1000000),
                  db: Session = Depends(get_db)):
    user = require_login(request, db)
    inbox = db.query(Message).filter_by(user_id=user.id)
    pending = inbox.filter_by(message_type="group_invite", action_status="pending")
    filters = {"unread": inbox.filter_by(is_read=False), "pending": pending,
               "class": inbox.filter(Message.message_type.in_(["feedback", "code_view", "reminder", "group_notice"])),
               "events": inbox.filter_by(message_type="contest_notice")}
    if view not in filters:
        view = ""
    query = filters.get(view, inbox)
    size = 25
    pages = max(1, (query.count() + size - 1) // size)
    page = min(page, pages)
    last_id = inbox.with_entities(func.max(Message.id)).scalar() or 0
    messages = query.filter(Message.id <= last_id).order_by(Message.id.desc()).offset((page - 1) * size).limit(size).all()
    return templates.TemplateResponse("messages.html", {
        "request": request, "user": user, "messages": messages, "view": view,
        "page": page, "mail_pages": pages, "last_id": last_id, "pending": pending.count(),
    })


@app.post("/messages/read-all")
def read_all_messages(request: Request, through: int = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    # Leave any messages received since this page was rendered unread.
    db.query(Message).filter_by(user_id=user.id, is_read=False).filter(Message.id <= through).update(
        {Message.is_read: True}, synchronize_session=False)
    db.commit()
    return RedirectResponse(url="/messages", status_code=303)


@app.post("/messages/{message_id}/read")
def read_message(message_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    message = db.query(Message).filter_by(user_id=user.id, id=message_id).first()
    if not message:
        raise HTTPException(status_code=404, detail="Message not found")
    message.is_read = True
    db.commit()
    return {"unread": unread_count(db, user.id)}


@app.post("/messages/{message_id}/group-invite/{action}")
def respond_group_invite(message_id: int, action: str, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    message = db.query(Message).filter(Message.id == message_id, Message.user_id == user.id).first()
    if message is None or message.message_type != "group_invite" or message.action_status != "pending" or message.related_group_id is None:
        raise HTTPException(status_code=404, detail="Message not found")
    if action not in {"accept", "reject"}:
        raise HTTPException(status_code=400, detail="Invalid action")
    message.is_read = True
    if action == "accept":
        exists = db.query(GroupMember).filter(GroupMember.group_id == message.related_group_id, GroupMember.user_id == user.id).first()
        if exists is None:
            db.add(GroupMember(group_id=message.related_group_id, user_id=user.id, role="member"))
        message.action_status = "accepted"
    else:
        message.action_status = "rejected"
    db.commit()
    return RedirectResponse(url="/messages", status_code=303)


@app.post("/groups/{group_id}/invite")
def invite_group_member(group_id: int, request: Request, username: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    username = username.strip()
    target = db.query(User).filter(User.username == username).first()
    if target is None or getattr(target, "is_deleted", False):
        query = urlencode({"invite_error": f"존재하지 않는 사용자입니다: {username}"})
        return RedirectResponse(url=f"/groups/{group.id}/admin?tab=join&{query}", status_code=303)
    exists = db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.user_id == target.id).first()
    if exists is None:
        create_message(db, target.id, "그룹 초대", f"{group.name} 그룹에 초대되었습니다. 수락하면 그룹 회원이 됩니다.", "group_invite", related_group_id=group.id, action_status="pending")
        db.commit()
        query = urlencode({"invite_message": f"{target.username} 사용자에게 그룹 초대 메세지를 보냈습니다."})
        return RedirectResponse(url=f"/groups/{group.id}/admin?tab=join&{query}", status_code=303)
    query = urlencode({"invite_message": f"{target.username} 사용자는 이미 그룹 회원입니다."})
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=join&{query}", status_code=303)


@app.post("/groups/{group_id}/members/bulk-add")
def bulk_add_existing_group_members(group_id: int, request: Request, csv_text: str = Form(""), csv_file: UploadFile | None = File(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    require_school_group_member_admin(user, group, db)
    added_members = 0
    skipped = 0
    member_ids = {m.user_id for m in group.members}
    for row in parse_user_bulk_csv(read_csv_text(csv_text, csv_file)):
        target = db.query(User).filter(User.username == row["username"]).first()
        if target is None or getattr(target, "is_deleted", False):
            skipped += 1
            continue
        if target.id in member_ids:
            skipped += 1
            continue
        db.add(GroupMember(group_id=group.id, user_id=target.id, role="member"))
        member_ids.add(target.id)
        added_members += 1
    db.commit()
    query = urlencode({"invite_message": f"회원 {added_members}명 추가 · {skipped}건 건너뜀"})
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=join&{query}", status_code=303)


@app.post("/groups/{group_id}/members/bulk-create")
def bulk_create_group_members(group_id: int, request: Request, csv_text: str = Form(""), csv_file: UploadFile | None = File(None), confirm_text: str = Form(""), school_consent: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    require_confirm_text(confirm_text, "bulk_create")
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    require_school_group_member_admin(user, group, db)
    if school_consent != signup.VERSION:
        raise HTTPException(status_code=400, detail="학생 계정 생성에 필요한 사전 절차를 확인해 주세요.")
    audit_log(db, request, user, "school_consent", "group", group.id, f"학생 계정 생성 사전 절차 확인 · {signup.VERSION}")
    created_users = 0
    added_members = 0
    skipped = 0
    member_ids = {m.user_id for m in group.members}
    for row in parse_user_bulk_csv(read_csv_text(csv_text, csv_file)):
        username_error = validate_username_value(row["username"])
        password_error = validate_password_value(row["password"])
        if username_error or password_error:
            skipped += 1
            continue
        target = db.query(User).filter(User.username == row["username"]).first()
        if target is None:
            target = User(username=row["username"], password_hash=hash_password(row["password"]), full_name=row["full_name"], student_id=row["student_id"], must_change_password=True, policy_version="school-pending")
            db.add(target)
            db.flush()
            created_users += 1
        elif getattr(target, "is_deleted", False):
            skipped += 1
            continue
        if target.id in member_ids:
            skipped += 1
            continue
        db.add(GroupMember(group_id=group.id, user_id=target.id, role="member"))
        member_ids.add(target.id)
        added_members += 1
    db.commit()
    query = urlencode({"invite_message": f"계정 {created_users}개 생성 · 회원 {added_members}명 추가 · {skipped}건 건너뜀"})
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=join&{query}", status_code=303)


@app.post("/groups/{group_id}/join-requests/{request_id}/{action}")
def handle_group_join_request(group_id: int, request_id: int, action: str, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    join_request = db.query(GroupJoinRequest).filter(GroupJoinRequest.id == request_id, GroupJoinRequest.group_id == group.id, GroupJoinRequest.status == "pending").first()
    if join_request is None:
        raise HTTPException(status_code=404, detail="Join request not found")
    if action == "approve":
        join_request.status = "approved"
        exists = db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.user_id == join_request.user_id).first()
        if exists is None:
            db.add(GroupMember(group_id=group.id, user_id=join_request.user_id, role="member"))
        create_message(db, join_request.user_id, "그룹 가입 승인", f"{group.name} 그룹 가입 신청이 승인되었습니다.", "notice", related_group_id=group.id)
    elif action == "reject":
        join_request.status = "rejected"
        create_message(db, join_request.user_id, "그룹 가입 거절", f"{group.name} 그룹 가입 신청이 거절되었습니다.", "notice", related_group_id=group.id)
    else:
        raise HTTPException(status_code=400, detail="Invalid action")
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=join", status_code=303)


@app.get("/groups/{group_id}/school-group/attachment")
def download_school_group_attachment(group_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_site_admin(user, group)
    stored_value = group.school_group_request_file_path or ""
    # Compatibility with rows created before private attachment routing was added.
    if stored_value.startswith("/uploads/school_group_requests/"):
        stored_value = stored_value.lstrip("/")
    stored_path = Path(stored_value)
    allowed_root = Path("uploads/school_group_requests").resolve()
    try:
        resolved_path = stored_path.resolve(strict=True)
        resolved_path.relative_to(allowed_root)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Attachment not found")
    return FileResponse(
        resolved_path,
        filename=group.school_group_request_file_name or resolved_path.name,
        media_type="application/octet-stream",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )


@app.post("/groups/{group_id}/school-group/apply")
def apply_school_group(group_id: int, request: Request, reason: str = Form(""), attachment: UploadFile | None = File(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_site_admin(user, group)
    if group.is_school_group:
        return RedirectResponse(url=f"/groups/{group.id}/admin?tab=settings", status_code=303)
    group.school_group_request_status = "pending"
    group.school_group_request_reason = reason.strip()
    if attachment is not None and attachment.filename:
        safe_name = safe_upload_filename(attachment.filename)
        stored_name = f"group_{group.id}_{uuid.uuid4().hex}_{safe_name}"
        stored_path = Path("uploads/school_group_requests") / stored_name
        stored_path.write_bytes(read_limited_upload(attachment, MAX_PRIVATE_ATTACHMENT_BYTES, "첨부"))
        group.school_group_request_file_path = str(stored_path)
        group.school_group_request_file_name = safe_name
    admins = db.query(User).filter(User.is_admin == True).all()  # noqa: E712
    for admin in admins:
        create_message(db, admin.id, "학교 분반 그룹 신청", f"{group.name} 그룹에서 학교 분반 그룹 활성화를 신청했습니다.", "notice", related_group_id=group.id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=settings", status_code=303)


@app.post("/admin/groups/{group_id}/school-group/{action}")
def review_school_group(group_id: int, action: str, request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    if action == "approve":
        group.is_school_group = True
        group.school_group_request_status = "approved"
        create_message(db, group.owner_id, "학교 분반 그룹 승인", f"{group.name} 그룹이 학교 분반 그룹으로 승인되었습니다.", "notice", related_group_id=group.id)
    elif action == "reject":
        group.is_school_group = False
        group.school_group_request_status = "rejected"
        create_message(db, group.owner_id, "학교 분반 그룹 거절", f"{group.name} 그룹의 학교 분반 그룹 신청이 거절되었습니다.", "notice", related_group_id=group.id)
    elif action == "disable":
        group.is_school_group = False
        group.school_group_request_status = "none"
        group.home_practice_id = None
        group.school_group_request_reason = ""
        group.school_group_request_file_path = ""
        group.school_group_request_file_name = ""
        create_message(db, group.owner_id, "학교 분반 그룹 해제", f"{group.name} 그룹의 학교 분반 그룹 설정이 해제되었습니다.", "notice", related_group_id=group.id)
    else:
        raise HTTPException(status_code=400, detail="Invalid action")
    db.commit()
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/groups/{group_id}/members/{member_user_id}/role")
def update_group_member_role(group_id: int, member_user_id: int, request: Request, role: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_site_admin(user, group)
    membership = db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.user_id == member_user_id).first()
    if membership is None:
        raise HTTPException(status_code=404, detail="Member not found")
    if membership.user_id == group.owner_id:
        raise HTTPException(status_code=400, detail="소유자 역할은 이 화면에서 변경할 수 없습니다.")
    if role not in {"member", "admin"}:
        raise HTTPException(status_code=400, detail="Invalid role")
    membership.role = role
    if role == "admin":
        create_message(db, member_user_id, "그룹 관리자 지정", f"{group.name} 그룹의 관리자로 지정되었습니다.", "notice", related_group_id=group.id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=members", status_code=303)


@app.post("/groups/{group_id}/edit-description")
def edit_group_description(group_id: int, request: Request, description: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    group.description = description
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=settings", status_code=303)


@app.post("/groups/{group_id}/visibility")
def update_group_visibility(group_id: int, request: Request, is_public: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    group.is_public = is_public == "on"
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=settings", status_code=303)


@app.post("/groups/{group_id}/problemsets/{problem_set_id}/edit-description")
def edit_group_problemset_description(group_id: int, problem_set_id: int, request: Request, description: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    problem_set = db.query(GroupProblemSet).filter(GroupProblemSet.id == problem_set_id, GroupProblemSet.group_id == group_id).first()
    if group is None or problem_set is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    problem_set.description = description
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=problemsets", status_code=303)


@app.post("/admin/group-contests/{group_contest_id}/rejudge")
def rejudge_group_contest(group_contest_id: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    require_confirm_text(confirm_text, "rejudge")
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id).first()
    if group_contest is None or group_contest.contest_id is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    group = db.query(Group).filter(Group.id == group_contest.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    submissions = db.query(Submission).filter(Submission.contest_id == group_contest.contest_id).order_by(Submission.id.asc()).all()
    for submission in submissions:
        rejudge_submission(submission, db=db)
        db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=contests", status_code=303)


@app.post("/groups/{group_id}/contests/{group_contest_id}/edit-description")
def edit_group_contest_description(group_id: int, group_contest_id: int, request: Request, description: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id, GroupContest.group_id == group_id).first()
    if group is None or group_contest is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    group_contest.description = description
    if group_contest.contest:
        group_contest.contest.description = description
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=contests", status_code=303)


@app.post("/groups/{group_id}/practices/{practice_id}/edit-description")
def edit_group_practice_description(group_id: int, practice_id: int, request: Request, description: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id, GroupPractice.group_id == group_id).first()
    if group is None or practice is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    practice.description = description
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/practices/{practice.id}", status_code=303)


@app.post("/groups/{group_id}/problemsets/new")
def create_group_problemset(group_id: int, request: Request, title: str = Form(...), description: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    db.add(GroupProblemSet(group_id=group.id, title=title, description=description))
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=problemsets", status_code=303)


@app.post("/groups/{group_id}/contests/new")
def create_group_contest_shell(group_id: int, request: Request, title: str = Form(...), description: str = Form(""), start_time: str = Form(""), end_time: str = Form(""), problem_order: str = Form(""), contest_id: str = Form(""), is_exam_mode: str | None = Form(None), hide_ranking: str | None = Form(None), is_public: str | None = Form(None), score_enabled: str | None = Form(None), scoreboard_freeze_enabled: str | None = Form(None), scoreboard_freeze_minutes: int = Form(0), result_display_mode: str = Form("full"), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)

    try:
        linked_contest_id = int(contest_id) if contest_id.strip().isdigit() else None
        exam_enabled = is_exam_mode == "on"
        ensure_exam_mode_allowed_for_group(group, exam_enabled)
        if linked_contest_id is not None:
            linked_contest = db.query(Contest).filter(Contest.id == linked_contest_id).first()
            if linked_contest is None:
                raise HTTPException(status_code=404, detail="Contest not found")
            if not user.is_admin:
                existing = db.query(GroupContest).filter(GroupContest.contest_id == linked_contest_id, GroupContest.group_id == group.id).first()
                if existing is None:
                    raise HTTPException(status_code=403, detail="기존 대회 연결은 OJ 관리자만 할 수 있습니다.")
            other = db.query(GroupContest).filter(GroupContest.contest_id == linked_contest_id, GroupContest.group_id != group.id).first()
            if other is not None:
                raise HTTPException(status_code=400, detail="이미 다른 그룹에 연결된 대회입니다.")
            group_contest = link_existing_contest_to_group(db, group=group, contest_id=linked_contest_id, title=title, description=description)
            if not getattr(group_contest, "display_number", 0):
                group_contest.display_number = next_group_contest_display_number(db, group.id)
            linked_contest = db.query(Contest).filter(Contest.id == linked_contest_id).first()
            if linked_contest is None:
                raise LookupError("Contest not found")
            if exam_enabled:
                validate_school_exam_contest_overlap(db, group, linked_contest.start_time, linked_contest.end_time, exclude_contest_id=linked_contest.id)
            linked_contest.is_exam_mode = exam_enabled
            linked_contest.hide_ranking = hide_ranking == "on"
            linked_contest.is_public = is_public == "on"
            linked_contest.score_enabled = score_enabled == "on"
            linked_contest.scoreboard_freeze_enabled = scoreboard_freeze_enabled == "on"
            linked_contest.scoreboard_freeze_minutes = max(0, int(scoreboard_freeze_minutes or 0))
            linked_contest.result_display_mode = "full"
            db.commit()
            return RedirectResponse(url=f"/groups/{group.id}/admin?tab=contests", status_code=303)

        if not start_time.strip() or not end_time.strip():
            raise ValueError("새 그룹 대회를 만들려면 시작/종료 시각이 필요합니다.")
        start_dt = parse_datetime_local(start_time)
        end_dt = parse_datetime_local(end_time)
        if exam_enabled:
            validate_school_exam_contest_overlap(db, group, start_dt, end_dt)
        problem_ids = parse_problem_id_list(problem_order)
        group_contest = service_create_group_contest(
            db,
            group=group,
            title=title,
            description=description,
            start_time=start_dt,
            end_time=end_dt,
            problem_ids=problem_ids,
            now=now(),
            is_exam_mode=exam_enabled,
            hide_ranking=(hide_ranking == "on"),
            is_public=(is_public == "on"),
            score_enabled=(score_enabled == "on"),
        )
        group_contest.contest.scoreboard_freeze_enabled = scoreboard_freeze_enabled == "on"
        group_contest.contest.scoreboard_freeze_minutes = max(0, int(scoreboard_freeze_minutes or 0))
        if not getattr(group_contest, "display_number", 0):
            group_contest.display_number = next_group_contest_display_number(db, group.id)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"그룹 대회 생성 중 DB 오류가 발생했습니다: {exc.__class__.__name__}") from exc
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"그룹 대회 생성 중 오류가 발생했습니다: {exc.__class__.__name__}: {exc}") from exc
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=contests", status_code=303)


@app.post("/groups/{group_id}/contests/{group_contest_id}/visibility")
def update_group_contest_visibility(group_id: int, group_contest_id: int, request: Request, is_public: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id, GroupContest.group_id == group_id).first()
    if group is None or group_contest is None or group_contest.contest_id is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    require_group_owner_or_admin(user, group)
    contest = db.query(Contest).filter(Contest.id == group_contest.contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    contest.is_public = is_public == "on"
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=contests", status_code=303)


@app.post("/groups/{group_id}/contests/{group_contest_id}/delete")
def delete_group_contest_route(group_id: int, group_contest_id: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    require_confirm_text(confirm_text, "delete_contest")
    group = db.query(Group).filter(Group.id == group_id).first()
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id, GroupContest.group_id == group_id).first()
    if group is None or group_contest is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    require_group_owner_or_admin(user, group)
    contest = db.query(Contest).filter(Contest.id == group_contest.contest_id).first() if group_contest.contest_id else None
    old_banner = banner_path(contest.id, contest.banner_key) if contest is not None else None
    if contest is not None:
        delete_contest_tree(db, contest)
    else:
        db.delete(group_contest)
    db.commit()
    if old_banner:
        old_banner.unlink(missing_ok=True)
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=contests", status_code=303)


@app.post("/groups/{group_id}/contests/{group_contest_id}/add-problem")
def add_problem_to_group_contest(group_id: int, group_contest_id: int, request: Request, problem_ids: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id, GroupContest.group_id == group_id).first()
    if group is None or group_contest is None or group_contest.contest_id is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    require_group_owner_or_admin(user, group)
    contest = db.query(Contest).filter(Contest.id == group_contest.contest_id).with_for_update().first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_editable(contest)
    require_exam_problem_configuration_editable(user, contest, db)
    try:
        ids = parse_id_list(problem_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    for pid in ids:
        query = db.query(Problem).filter(Problem.id == pid)
        if not user.is_admin:
            query = query.filter(Problem.is_contest_only == False, Problem.is_public == True)  # noqa: E712
        problem = query.first()
        if problem is None:
            continue
        add_problem_to_contest(db, contest, problem)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=contests", status_code=303)


@app.post("/groups/{group_id}/practices/new")
def create_group_practice(group_id: int, request: Request, title: str = Form(...), description: str = Form(""), start_time: str = Form(""), end_time: str = Form(""), problem_order: str = Form(""), db: Session = Depends(get_db), late_until: str = Form("")):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    try:
        start_dt = parse_datetime_local(start_time) if start_time.strip() else None
        end_dt = parse_datetime_local(end_time) if end_time.strip() else None
        problem_ids = parse_problem_id_list(problem_order)
        late_dt = parse_datetime_local(late_until) if late_until.strip() else None
        if late_dt and (not can_manage_school_group_members(user, group, db) or not end_dt or late_dt <= end_dt):
            raise ValueError("승인된 학교 분반에서만 정시 마감 이후의 추가 기한을 정할 수 있습니다.")
        practice = create_group_practice_with_problems(
            db,
            group=group,
            title=title,
            description=description,
            start_time=start_dt,
            end_time=end_dt,
            problem_ids=problem_ids,
        )
        if late_dt:
            practice.due_at, practice.end_time = end_dt, late_dt
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=practice", status_code=303)


@app.post("/groups/{group_id}/problemsets/{problem_set_id}/add-problem")
def add_problem_to_group_problemset(group_id: int, problem_set_id: int, request: Request, problem_ids: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    problem_set = db.query(GroupProblemSet).filter(GroupProblemSet.id == problem_set_id, GroupProblemSet.group_id == group_id).first()
    if group is None or problem_set is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    try:
        ids = parse_id_list(problem_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    for pid in ids:
        problem = db.query(Problem).filter(Problem.id == pid, Problem.is_contest_only == False).first()
        if problem is None:
            continue
        exists = db.query(GroupProblemSetProblem).filter(GroupProblemSetProblem.problem_set_id == problem_set.id, GroupProblemSetProblem.problem_id == problem.id).first()
        if exists is None:
            order_index = db.query(GroupProblemSetProblem).filter(GroupProblemSetProblem.problem_set_id == problem_set.id).count()
            db.add(GroupProblemSetProblem(problem_set_id=problem_set.id, problem_id=problem.id, order_index=order_index))
            db.flush()
    relabel_group_problemset_items(db, problem_set.id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=problemsets", status_code=303)


@app.post("/groups/{group_id}/problemsets/{problem_set_id}/items/{item_id}/delete")
def remove_problem_from_group_problemset(group_id: int, problem_set_id: int, item_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    item = db.query(GroupProblemSetProblem).filter(GroupProblemSetProblem.id == item_id, GroupProblemSetProblem.problem_set_id == problem_set_id).first()
    if group is None or item is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    db.delete(item)
    db.flush()
    relabel_group_problemset_items(db, problem_set_id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=problemsets", status_code=303)


@app.post("/groups/{group_id}/practices/{practice_id}/add-problem")
def add_problem_to_group_practice(group_id: int, practice_id: int, request: Request, problem_ids: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id, GroupPractice.group_id == group_id).first()
    if group is None or practice is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    if group_practice_is_closed(practice):
        raise HTTPException(status_code=403, detail="종료된 연습은 문제 추가 또는 순서 변경을 할 수 없습니다.")
    try:
        ids = parse_id_list(problem_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    for pid in ids:
        problem = db.query(Problem).filter(Problem.id == pid, Problem.is_contest_only == False).first()
        if problem is None:
            continue
        exists = db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice.id, GroupPracticeProblem.problem_id == problem.id).first()
        if exists is None:
            order_index = db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice.id).count()
            db.add(GroupPracticeProblem(practice_id=practice.id, problem_id=problem.id, order_index=order_index))
            db.flush()
    relabel_group_practice_items(db, practice.id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/practices/{practice.id}", status_code=303)


@app.post("/groups/{group_id}/practices/{practice_id}/items/{item_id}/delete")
def remove_problem_from_group_practice(group_id: int, practice_id: int, item_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    item = db.query(GroupPracticeProblem).filter(GroupPracticeProblem.id == item_id, GroupPracticeProblem.practice_id == practice_id).first()
    if group is None or item is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id, GroupPractice.group_id == group_id).first()
    if not practice:
        raise HTTPException(404)
    if group_practice_is_closed(practice):
        raise HTTPException(status_code=403, detail="종료된 연습은 문제를 제거할 수 없습니다.")
    if db.query(PracticeMark).filter_by(item_id=item.id).first():
        raise HTTPException(409, "수동 평가가 남아 있는 문제입니다. 먼저 평가를 확인하세요.")
    db.delete(item)
    db.flush()
    relabel_group_practice_items(db, practice_id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/practices/{practice.id}", status_code=303)


@app.post("/groups/{group_id}/problemsets/{problem_set_id}/reorder")
def reorder_group_problemset(group_id: int, problem_set_id: int, request: Request, ordered_problem_ids: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    problem_set = db.query(GroupProblemSet).filter(GroupProblemSet.id == problem_set_id, GroupProblemSet.group_id == group_id).first()
    if group is None or problem_set is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    try:
        ids = parse_id_list(ordered_problem_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    items = db.query(GroupProblemSetProblem).filter(GroupProblemSetProblem.problem_set_id == problem_set.id).all()
    by_pid = {item.problem_id: item for item in items}
    if set(ids) != set(by_pid) or len(ids) != len(by_pid):
        raise HTTPException(status_code=400, detail="현재 문제집에 포함된 문제 번호를 빠짐없이 한 번씩 입력해야 합니다.")
    for index, pid in enumerate(ids):
        by_pid[pid].order_index = index
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=problemsets", status_code=303)


@app.post("/groups/{group_id}/practices/{practice_id}/reorder")
def reorder_group_practice(group_id: int, practice_id: int, request: Request, ordered_problem_ids: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id, GroupPractice.group_id == group_id).first()
    if group is None or practice is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    if group_practice_is_closed(practice):
        raise HTTPException(status_code=403, detail="종료된 연습은 문제 추가 또는 순서 변경을 할 수 없습니다.")
    try:
        ids = parse_id_list(ordered_problem_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    items = db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice.id).all()
    by_pid = {item.problem_id: item for item in items}
    if set(ids) != set(by_pid) or len(ids) != len(by_pid):
        raise HTTPException(status_code=400, detail="현재 연습에 포함된 문제 번호를 빠짐없이 한 번씩 입력해야 합니다.")
    for index, pid in enumerate(ids):
        by_pid[pid].order_index = index
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/practices/{practice.id}", status_code=303)


@app.post("/groups/{group_id}/practices/{practice_id}/end")
def end_group_practice(group_id: int, practice_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id, GroupPractice.group_id == group_id).first()
    if group is None or practice is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    practice.end_time = now()
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/practices/{practice.id}", status_code=303)


@app.get("/admin/contests/new", response_class=HTMLResponse)
def new_contest_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    return render_contest_form(request, user, db)


@app.post("/admin/contests/new")
def create_contest(request: Request, banner_mode: str = Form("auto"), banner_image: UploadFile | None = File(None), title: str = Form(...), description: str = Form(...), start_time: str = Form(...), end_time: str = Form(...), problem_ids: list[int] = Form(default=[]), problem_order: str = Form(""), is_exam_mode: str | None = Form(None), hide_ranking: str | None = Form(None), score_enabled: str | None = Form(None), scoreboard_freeze_enabled: str | None = Form(None), scoreboard_freeze_minutes: int = Form(0), result_display_mode: str = Form("full"), private: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    title = title.strip()
    if not title or len(title) > 200 or not title.isprintable():
        return render_contest_form(request, user, db, start_time, end_time, "대회 제목을 1~200자로 입력해 주세요.", private=private)
    if is_exam_mode == "on":
        return render_contest_form(request, user, db, start_time, end_time, "시험/평가 모드는 학교 분반 승인 그룹의 그룹 대회에서만 사용할 수 있습니다.", private=private)
    try:
        final_problem_ids = parse_problem_id_list(problem_order) if problem_order.strip() else parse_problem_id_list(problem_ids)
        contest = create_contest_with_problems(
            db,
            title=title,
            description=description,
            start_time=parse_datetime_local(start_time),
            end_time=parse_datetime_local(end_time),
            problem_ids=final_problem_ids,
            now=now(),
            score_enabled=(score_enabled == "on"),
        )
        contest.is_public = private != "on"
        contest.display_number = next_site_contest_display_number(db)
        contest.is_exam_mode = is_exam_mode == "on"
        contest.hide_ranking = hide_ranking == "on"
        contest.scoreboard_freeze_enabled = scoreboard_freeze_enabled == "on"
        contest.scoreboard_freeze_minutes = max(0, int(scoreboard_freeze_minutes or 0))
        contest.result_display_mode = "full"
        if banner_mode != "auto" or (banner_image and banner_image.filename):
            commit_contest_banner(db, request, user, contest, banner_mode, banner_image)
        else:
            db.commit()
        db.refresh(contest)
    except HTTPException:
        db.rollback()
        raise
    except ValueError as exc:
        db.rollback()
        return render_contest_form(request, user, db, start_time, end_time, str(exc), private=private)
    except SQLAlchemyError as exc:
        db.rollback()
        return render_contest_form(request, user, db, start_time, end_time, f"대회 생성 중 DB 오류가 발생했습니다: {exc.__class__.__name__}", private=private)
    except Exception as exc:
        db.rollback()
        return render_contest_form(request, user, db, start_time, end_time, f"대회 생성 중 오류가 발생했습니다: {exc.__class__.__name__}: {exc}", private=private)
    return RedirectResponse(url=f"/contests/{contest.id}", status_code=303)


@app.post("/admin/contests/{contest_id}/title")
def rename_contest(contest_id: int, request: Request, title: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter_by(id=contest_id).with_for_update().first()
    if not contest:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    title = title.strip()
    if not title or len(title) > 200 or not title.isprintable():
        raise HTTPException(status_code=400, detail="대회 제목은 한 줄로 1~200자까지 입력해 주세요.")
    previous = contest.title
    contest.title = title
    db.query(GroupContest).filter_by(contest_id=contest_id).update(
        {GroupContest.title: title}, synchronize_session=False)
    audit_log(db, request, user, "contest_title", "contest", contest.id, f"{previous} → {title}")
    db.commit()
    return RedirectResponse(f"/contests/{contest_id}/manage?saved=title", status_code=303)


@app.post("/admin/contests/{contest_id}/settings")
def update_contest_settings(
    contest_id: int, request: Request, is_exam_mode: str | None = Form(None),
    hide_ranking: str | None = Form(None), is_public: str | None = Form(None),
    score_enabled: str | None = Form(None), scoreboard_freeze_enabled: str | None = Form(None),
    scoreboard_freeze_minutes: int = Form(0), start_time: str = Form(""), end_time: str = Form(""),
    prior_start: str = Form(""), prior_end: str = Form(""), schedule_only: bool = Form(False),
    db: Session = Depends(get_db),
):
    user = require_login(request, db)
    contest = db.query(Contest).filter_by(id=contest_id).populate_existing().with_for_update().first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    if (schedule_only or prior_start or prior_end) and (
        prior_start != contest.start_time.isoformat() or prior_end != contest.end_time.isoformat()
    ):
        raise HTTPException(409, "대회 일정이 변경되었습니다. 새로고침 후 다시 확인해 주세요.")

    if schedule_only or start_time.strip() or end_time.strip():
        if schedule_only and not (start_time.strip() and end_time.strip()):
            raise HTTPException(400, "시작과 종료 시각을 모두 입력해 주세요.")
        new_start = event_ops.schedule_time(start_time, contest.start_time)
        new_end = event_ops.schedule_time(end_time, contest.end_time)
        previous = contest_period(contest)
        live = contest_has_started(contest)
        event_ops.reschedule(db, contest, new_start, new_end)
        audit_log(db, request, user, "contest_schedule", "contest", contest.id,
                  f"{previous} → {contest_period(contest)}")
        # Legacy pre-start forms submitted schedule and scoring options together.
        if schedule_only or live:
            db.commit()
            return RedirectResponse(f"/contests/{contest_id}/manage?saved=schedule#schedule", status_code=303)

    group_contest = db.query(GroupContest).filter(GroupContest.contest_id == contest.id).first()
    if group_contest is None:
        exam_enabled = is_exam_mode == "on"
        ensure_site_contest_exam_mode_disabled(exam_enabled)
        contest.is_exam_mode = exam_enabled
        contest.hide_ranking = hide_ranking == "on"
    else:
        # 그룹 대회의 시험 모드는 생성 시에만 결정한다. 이후에는 공개 여부/순위표 숨김만 조정한다.
        contest.hide_ranking = hide_ranking == "on"
        contest.is_public = is_public == "on"
    contest.score_enabled = score_enabled == "on"
    contest.scoreboard_freeze_enabled = scoreboard_freeze_enabled == "on"
    contest.scoreboard_freeze_minutes = max(0, int(scoreboard_freeze_minutes or 0))
    contest.result_display_mode = "full"
    audit_log(db, request, user, "contest_settings", "contest", contest.id, f"대회 설정 변경: {contest.title}")
    db.commit()
    return RedirectResponse(url=f"/contests/{contest.id}/manage?saved=settings", status_code=303)


def site_contest_for_update(db: Session, contest_id: int) -> Contest:
    contest = db.query(Contest).filter_by(id=contest_id).with_for_update().first()
    if not contest or db.query(GroupContest.id).filter_by(contest_id=contest_id).first():
        raise HTTPException(status_code=404, detail="일반 대회를 찾을 수 없습니다.")
    return contest


@app.post("/admin/contests/{contest_id}/visibility")
def set_contest_visibility(contest_id: int, request: Request, visibility: str = Form(...),
                           db: Session = Depends(get_db)):
    user = require_admin(request, db)
    contest = site_contest_for_update(db, contest_id)
    if visibility not in {"public", "private"}:
        raise HTTPException(status_code=400, detail="공개 범위를 선택해 주세요.")
    contest.is_public = visibility == "public"
    audit_log(db, request, user, "contest_visibility", "contest", contest.id, f"{contest.title} ({visibility})")
    db.commit()
    return RedirectResponse(url=f"/contests/{contest_id}/manage?tab=operations", status_code=303)


@app.post("/admin/contests/{contest_id}/delete")
def delete_site_contest(contest_id: int, request: Request, confirm_text: str = Form(""),
                        db: Session = Depends(get_db)):
    user = require_fresh_admin(request, db)
    require_confirm_text(confirm_text, "delete_contest")
    contest = site_contest_for_update(db, contest_id)
    old_banner = banner_path(contest.id, contest.banner_key)
    audit_log(db, request, user, "delete_contest", "contest", contest.id, f"대회 삭제 · {contest.title}")
    delete_contest_tree(db, contest)
    db.commit()
    if old_banner:
        old_banner.unlink(missing_ok=True)
    return RedirectResponse(url="/contests", status_code=303)


@app.post("/admin/contests/{contest_id}/end")
def end_contest(contest_id: int, request: Request, confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    require_confirm_text(confirm_text, "end_contest")
    contest = db.query(Contest).filter_by(id=contest_id).populate_existing().with_for_update().first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    contest.is_ended = True
    contest.end_time = now()
    audit_log(db, request, user, "contest_end", "contest", contest.id, f"대회 종료: {contest.title}")
    db.commit()
    return RedirectResponse(url=f"/contests/{contest.id}/manage?tab=operations", status_code=303)


@app.post("/admin/contests/{contest_id}/add-existing-problem")
def add_existing_problem(contest_id: int, request: Request, problem_id: int = Form(...), score: int = Form(100), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).with_for_update().first()
    if contest is not None:
        require_contest_manager(user, contest, db)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if contest is None or problem is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_contest_editable(contest)
    require_exam_problem_configuration_editable(user, contest, db)
    group_contest = db.query(GroupContest).filter(GroupContest.contest_id == contest.id).first()
    if group_contest is not None and not user.is_admin and (problem.is_contest_only or not problem.is_public):
        if not (problem.origin_type == "group_contest" and problem.origin_contest_id == contest.id
                and problem.origin_group_id == group_contest.group_id
                and can_create_group_contest_problem(user, group_contest.group, db)):
            raise HTTPException(status_code=403, detail="이 대회에 추가할 수 없는 문제입니다.")
    add_problem_to_contest(db, contest, problem)
    link = db.query(ContestProblem).filter(ContestProblem.contest_id == contest.id, ContestProblem.problem_id == problem.id).first()
    if link:
        link.score = max(0, min(int(score), 100000))
    db.commit()
    return RedirectResponse(url=f"/contests/{contest.id}/manage?tab=problems", status_code=303)


@app.post("/admin/contests/{contest_id}/add-new-problem")
def add_new_contest_problem(contest_id: int, request: Request, problem_id: str = Form(""), title: str = Form(...), description: str = Form(...), input_description: str = Form(...), output_description: str = Form(...), time_limit: int = Form(2), memory_limit: int = Form(256), python_time_limit: str = Form(""), c_time_limit: str = Form(""), cpp_time_limit: str = Form(""), java_time_limit: str = Form(""), score: int = Form(100), sample_inputs: str = Form(""), sample_outputs: str = Form(""), test_inputs: str = Form(""), test_outputs: str = Form(...), is_judge_ready: str | None = Form("on"), publish_notice_agree: str | None = Form(None), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).with_for_update().first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    require_contest_editable(contest)
    require_exam_problem_configuration_editable(user, contest, db)
    group_contest = require_group_contest_problem_create_allowed(user, contest, db)

    if group_contest is not None and not user.is_admin and publish_notice_agree != "on":
        raise HTTPException(status_code=400, detail="문제 공개 가능성 및 저작권 고지에 동의해야 등록할 수 있습니다.")

    if problem_id.strip():
        if group_contest is not None and not user.is_admin:
            raise HTTPException(status_code=403, detail="그룹 대회용 문제는 내부 문제 ID를 직접 지정할 수 없습니다.")
        new_problem_id = int(problem_id)
        if db.query(Problem).filter(Problem.id == new_problem_id).first():
            raise HTTPException(status_code=400, detail="이미 존재하는 내부 문제 ID입니다. 비워두면 자동으로 생성됩니다.")
    else:
        max_id = db.query(Problem.id).order_by(Problem.id.desc()).first()
        new_problem_id = (max_id[0] if max_id else 0) + 1

    title = clean_problem_title(title)
    if not title:
        raise HTTPException(status_code=400, detail="문제 제목을 입력해 주세요.")
    try:
        examples = parse_io_pairs(sample_inputs, sample_outputs, examples=True)
        save_problem_files(new_problem_id, title, description, input_description, output_description, time_limit, memory_limit, test_inputs, test_outputs)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    problem = Problem(
        id=new_problem_id,
        title=title,
        description=description,
        input_description=input_description,
        output_description=output_description,
        time_limit=time_limit,
        memory_limit=memory_limit,
        python_time_limit=optional_time_limit(python_time_limit),
        c_time_limit=optional_time_limit(c_time_limit),
        cpp_time_limit=optional_time_limit(cpp_time_limit),
        java_time_limit=optional_time_limit(java_time_limit),
        difficulty="미지정",
        tier=0,
        is_contest_only=True,
        is_public=False,
        is_judge_ready=is_judge_ready == "on",
        force_private_submission=True,
        origin_type="group_contest" if group_contest is not None else "regular",
        origin_group_id=group_contest.group_id if group_contest is not None else None,
        origin_contest_id=contest.id if group_contest is not None else None,
        review_status="group_only" if group_contest is not None else "none",
    )
    db.add(problem)
    db.flush()
    save_problem_examples(db, problem, examples)
    add_problem_to_contest(db, contest, problem)
    link = db.query(ContestProblem).filter(ContestProblem.contest_id == contest.id, ContestProblem.problem_id == problem.id).first()
    if link:
        link.score = max(0, min(int(score), 100000))
        if group_contest is not None:
            problem.display_code = build_group_contest_problem_code(group_contest.group_id, contest.id, link.label)
    db.commit()
    return RedirectResponse(url=f"/contests/{contest.id}/manage?tab=problems", status_code=303)


@app.post("/groups/{group_id}/problems/{problem_id}/request-public-review")
def request_group_problem_public_review(group_id: int, problem_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if group is None or problem is None:
        raise HTTPException(status_code=404, detail="Not found")
    require_group_owner_or_admin(user, group)
    if problem.origin_type != "group_contest" or problem.origin_group_id != group.id:
        raise HTTPException(status_code=403, detail="이 그룹에서 만든 그룹 대회 문제가 아닙니다.")
    if problem.review_status == "approved":
        raise HTTPException(status_code=400, detail="이미 일반 문제로 공개된 문제입니다.")
    problem.review_status = "review_pending"
    admins = db.query(User).filter(User.is_admin == True).all()  # noqa: E712
    for admin in admins:
        create_message(db, admin.id, "그룹 대회 문제 공개 검토 요청", f"{group.name} 그룹에서 만든 '{problem.title}' 문제의 일반 공개 검토를 요청했습니다.", "notice", related_group_id=group.id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=contests", status_code=303)


@app.post("/admin/problems/{problem_id}/approve-public")
def approve_group_problem_as_public(problem_id: int, request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    if problem.origin_type != "group_contest":
        raise HTTPException(status_code=400, detail="그룹 대회에서 만든 문제가 아닙니다.")
    problem.is_contest_only = False
    problem.is_public = True
    problem.force_private_submission = False
    problem.review_status = "approved"
    problem.display_code = None
    if problem.origin_group_id:
        group = db.query(Group).filter(Group.id == problem.origin_group_id).first()
        if group:
            create_message(db, group.owner_id, "그룹 대회 문제 공개 승인", f"'{problem.title}' 문제가 OJ 일반 문제로 공개 승인되었습니다.", "notice", related_group_id=group.id)
    db.commit()
    return RedirectResponse(url=f"/problems/{problem.id}", status_code=303)


@app.post("/admin/problems/{problem_id}/reject-public")
def reject_group_problem_public_review(problem_id: int, request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    problem = db.query(Problem).filter(Problem.id == problem_id).first()
    if problem is None:
        raise HTTPException(status_code=404, detail="Problem not found")
    if problem.origin_type != "group_contest":
        raise HTTPException(status_code=400, detail="그룹 대회에서 만든 문제가 아닙니다.")
    problem.review_status = "rejected"
    if problem.origin_group_id:
        group = db.query(Group).filter(Group.id == problem.origin_group_id).first()
        if group:
            create_message(db, group.owner_id, "그룹 대회 문제 공개 반려", f"'{problem.title}' 문제의 OJ 일반 공개 요청이 반려되었습니다.", "notice", related_group_id=group.id)
    db.commit()
    return RedirectResponse(url=f"/admin/problems/{problem.id}/edit", status_code=303)


@app.post("/admin/contests/{contest_id}/problems/{problem_id}/remove")
def remove_contest_problem(contest_id: int, problem_id: int, request: Request,
                           confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter_by(id=contest_id).populate_existing().with_for_update().first()
    if not contest:
        raise HTTPException(404, "대회를 찾을 수 없습니다.")
    require_contest_manager(user, contest, db)
    require_contest_editable(contest)
    if contest.is_exam_mode and contest_has_started(contest) and not user.is_admin:
        raise HTTPException(403, "시험이 시작된 뒤에는 OJ 관리자만 문제를 삭제할 수 있습니다.")
    require_confirm_text(confirm_text, "detach_problem")
    label = detach_problem(db, contest, problem_id)
    audit_log(db, request, user, "contest_problem_remove", "contest", contest.id,
              f"대회에서 {label}번 문제 제거 · 문제 #{problem_id}")
    db.commit()
    for key in tuple(RANKING_CACHE):
        if key[0] == contest_id:
            RANKING_CACHE.pop(key, None)
    return RedirectResponse(f"/contests/{contest_id}/manage?tab=problems&saved=removed", status_code=303)


@app.post("/admin/contests/{contest_id}/problems/{problem_id}/score")
def update_contest_problem_score(contest_id: int, problem_id: int, request: Request, score: int = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    link = db.query(ContestProblem).filter(ContestProblem.contest_id == contest_id, ContestProblem.problem_id == problem_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Contest problem not found")
    link.score = max(0, min(int(score), 100000))
    db.commit()
    return RedirectResponse(url=f"/contests/{contest_id}/manage?tab=problems", status_code=303)


@app.post("/admin/contests/{contest_id}/problems/{problem_id}/toggle-ranking")
def toggle_contest_problem_ranking(contest_id: int, problem_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    link = db.query(ContestProblem).filter(ContestProblem.contest_id == contest_id, ContestProblem.problem_id == problem_id).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Contest problem not found")
    link.exclude_from_ranking = not link.exclude_from_ranking
    db.commit()
    return RedirectResponse(url=f"/contests/{contest_id}/manage?tab=problems", status_code=303)


@app.post("/admin/contests/{contest_id}/reorder-problems")
def reorder_contest_problems(contest_id: int, request: Request, ordered_problem_ids: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).with_for_update().first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    require_contest_editable(contest)
    require_exam_problem_configuration_editable(user, contest, db)

    try:
        wanted_ids = [int(value.strip()) for value in ordered_problem_ids.replace("\n", ",").split(",") if value.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="문제 ID는 쉼표 또는 줄바꿈으로 구분된 숫자여야 합니다.")

    links = db.query(ContestProblem).filter(ContestProblem.contest_id == contest.id).all()
    link_by_problem_id = {link.problem_id: link for link in links}
    if len(wanted_ids) != len(set(wanted_ids)) or set(wanted_ids) != set(link_by_problem_id):
        raise HTTPException(status_code=400, detail="현재 대회에 포함된 문제 ID를 빠짐없이 한 번씩만 입력해야 합니다.")

    for index, problem_id in enumerate(wanted_ids):
        link_by_problem_id[problem_id].order_index = index
    db.flush()
    relabel_contest_problems(db, contest.id)
    db.commit()
    return RedirectResponse(url=f"/contests/{contest.id}/manage?tab=problems", status_code=303)


def member_display_name(user: User | None) -> str:
    if user is None:
        return ""
    if getattr(user, "is_deleted", False):
        return "탈퇴한 사용자"
    if user.full_name:
        return f"{user.full_name}({user.username})"
    return user.username


def build_group_problem_progress(db: Session, members: list[GroupMember], problem_ids: list[int], contest_id: int | None = None, practice_id: int | None = None) -> list[dict]:
    rows = []
    for problem_id in problem_ids:
        problem = db.query(Problem).filter(Problem.id == problem_id).first()
        solved = []
        unsolved = []
        not_submitted = []
        for member in members:
            user = member.user
            if user is None:
                continue
            query = db.query(Submission).filter(Submission.user_id == user.id, Submission.problem_id == problem_id)
            if contest_id is not None:
                query = query.filter(Submission.contest_id == contest_id)
            if practice_id is not None:
                query = query.filter(Submission.practice_id == practice_id)
            submissions = query.order_by(Submission.id.asc()).all()
            if not submissions:
                not_submitted.append(user)
            elif any(s.result == "AC" for s in submissions):
                solved.append(user)
            else:
                unsolved.append(user)
        rows.append({
            "problem_id": problem_id,
            "problem": problem,
            "solved": solved,
            "unsolved": unsolved,
            "not_submitted": not_submitted,
        })
    return rows


def progress_csv_rows(progress_rows: list[dict]) -> list[list]:
    rows = [["problem_id", "title", "ac_count", "unsolved_count", "not_submitted_count", "ac_users", "unsolved_users", "not_submitted_users"]]
    for row in progress_rows:
        rows.append([
            row["problem_id"],
            row["problem"].title if row.get("problem") else "",
            len(row["solved"]),
            len(row["unsolved"]),
            len(row["not_submitted"]),
            ", ".join(member_display_name(user) for user in row["solved"]),
            ", ".join(member_display_name(user) for user in row["unsolved"]),
            ", ".join(member_display_name(user) for user in row["not_submitted"]),
        ])
    return rows


@app.get("/groups/{group_id}/members.csv")
def export_group_members_csv(group_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    members = db.query(GroupMember).filter(GroupMember.group_id == group.id).join(User, User.id == GroupMember.user_id).filter(User.is_deleted == False, User.is_admin == False).order_by(User.student_id.asc(), User.username.asc()).all()
    rows = [["username", "full_name", "student_id", "role", "joined_at"]]
    for member in members:
        rows.append([csv_display_username(member.user) if member.user else member.user_id, "" if (member.user and member.user.is_deleted) else (member.user.full_name if member.user else ""), "" if (member.user and member.user.is_deleted) else (member.user.student_id if member.user else ""), member.role, member.joined_at])
    return csv_response(f"group_{group.id}_members.csv", rows)


@app.post("/groups/{group_id}/members/bulk-delete")
def bulk_delete_group_members(group_id: int, request: Request, member_ids: list[int] = Form([]), confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    require_confirm_text(confirm_text, "delete_user")
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    for member_user_id in member_ids:
        if member_user_id == group.owner_id:
            continue
        query = db.query(GroupMember).filter_by(group_id=group.id, user_id=member_user_id)
        if not is_group_owner_or_site_admin(user, group):
            query = query.filter_by(role="member")
        query.delete(synchronize_session=False)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=members", status_code=303)


@app.post("/groups/{group_id}/members/bulk-role")
def bulk_update_group_member_roles(group_id: int, request: Request, member_ids: list[int] = Form([]), role: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_site_admin(user, group)
    if role not in {"member", "admin"}:
        raise HTTPException(status_code=400, detail="Invalid role")
    for member_user_id in member_ids:
        if member_user_id == group.owner_id:
            continue
        membership = db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.user_id == member_user_id).first()
        if membership:
            membership.role = role
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=members", status_code=303)


@app.post("/groups/{group_id}/members/bulk-reset-password")
def bulk_reset_group_member_passwords(group_id: int, request: Request, member_ids: list[int] = Form([]), new_password: str = Form(...), confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_login(request, db)
    require_confirm_text(confirm_text, "bulk_reset")
    group = db.query(Group).filter(Group.id == group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    require_school_group_member_admin(user, group, db)
    password_error = validate_password_value(new_password)
    if password_error:
        raise HTTPException(status_code=400, detail=password_error)
    member_user_ids = {member.user_id for member in db.query(GroupMember).filter(GroupMember.group_id == group.id, GroupMember.role == "member", GroupMember.user_id != group.owner_id).all()}
    for member_user_id in member_ids:
        if member_user_id not in member_user_ids:
            continue
        target = db.query(User).filter(User.id == member_user_id).first()
        if target and not target.is_admin and not target.is_deleted:
            access.revoke_all(db, target.id)
            target.password_hash = hash_password(new_password)
            target.must_change_password = True
            create_message(db, target.id, "비밀번호 초기화", f"{group.name} 그룹 관리자가 비밀번호를 초기화했습니다. 로그인 후 새 비밀번호로 변경해 주세요.", "notice", related_group_id=group.id)
    db.commit()
    return RedirectResponse(url=f"/groups/{group.id}/admin?tab=members", status_code=303)


@app.get("/admin/group-practices/{practice_id}/progress.csv")
def export_group_practice_progress_csv(practice_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id).first()
    if practice is None:
        raise HTTPException(status_code=404, detail="Practice not found")
    group = db.query(Group).filter(Group.id == practice.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    members = db.query(GroupMember).filter(GroupMember.group_id == group.id).join(User, User.id == GroupMember.user_id).filter(User.is_deleted == False, User.is_admin == False).all()
    problem_ids = [item.problem_id for item in db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice.id).order_by(GroupPracticeProblem.order_index.asc(), GroupPracticeProblem.id.asc()).all()]
    return csv_response(f"group_practice_{practice.id}_progress.csv", progress_csv_rows(build_group_problem_progress(db, members, problem_ids, practice_id=practice.id)))


@app.get("/admin/group-contests/{group_contest_id}/progress", response_class=HTMLResponse)
def group_contest_progress_page(group_contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id).first()
    if group_contest is None or group_contest.contest is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    group = db.query(Group).filter(Group.id == group_contest.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    members = db.query(GroupMember).filter(GroupMember.group_id == group.id).join(User, User.id == GroupMember.user_id).filter(User.is_deleted == False, User.is_admin == False).all()
    links = db.query(ContestProblem).filter(ContestProblem.contest_id == group_contest.contest_id).order_by(ContestProblem.order_index.asc(), ContestProblem.problem_id.asc()).all()
    progress_rows = build_group_problem_progress(db, members, [link.problem_id for link in links], contest_id=group_contest.contest_id)
    return templates.TemplateResponse("group_contest_progress.html", {"request": request, "user": user, "group": group, "group_contest": group_contest, "contest": group_contest.contest, "progress_rows": progress_rows})


@app.get("/admin/group-contests/{group_contest_id}/progress.csv")
def export_group_contest_progress_csv(group_contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id).first()
    if group_contest is None or group_contest.contest is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    group = db.query(Group).filter(Group.id == group_contest.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    members = db.query(GroupMember).filter(GroupMember.group_id == group.id).join(User, User.id == GroupMember.user_id).filter(User.is_deleted == False, User.is_admin == False).all()
    problem_ids = [link.problem_id for link in db.query(ContestProblem).filter(ContestProblem.contest_id == group_contest.contest_id).order_by(ContestProblem.order_index.asc(), ContestProblem.problem_id.asc()).all()]
    return csv_response(f"group_contest_{group_contest.id}_progress.csv", progress_csv_rows(build_group_problem_progress(db, members, problem_ids, contest_id=group_contest.contest_id)))

def csv_response(filename: str, rows: list[list]) -> StreamingResponse:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerows(rows)
    data = buffer.getvalue().encode("utf-8-sig")
    return StreamingResponse(io.BytesIO(data), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename={filename}"})


app.include_router(assessment.router(get_db, require_login, templates, csv_response))
app.include_router(class_actions.router(get_db, require_login, csv_response))


@app.get("/admin/export/submissions.csv")
def export_submissions_csv(request: Request, db: Session = Depends(get_db)):
    require_admin(request, db)
    rows = [["id", "username", "problem_id", "contest_id", "language", "result", "runtime_ms", "memory_kb", "created_at", "cpu_peak_ms", "runtime_basis"]]
    for s in db.query(Submission).order_by(Submission.id.asc()).all():
        rows.append([s.id, csv_display_username(s.user) if s.user else "", s.problem_id, s.contest_id or "", s.language, s.result, s.runtime_ms, s.memory_kb, s.created_at, s.cpu_peak_ms, "cpu_total" if s.cpu_peak_ms is not None else ("wall_total" if s.runtime_ms or s.result == "AC" else "")])
    return csv_response("submissions.csv", rows)


@app.get("/admin/contests/{contest_id}/ranking.csv")
def export_contest_ranking_csv(contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    return csv_response(f"contest_{contest.id}_ranking.csv", build_contest_score_rows(db, contest))


@app.get("/admin/contests/{contest_id}/submissions.csv")
def export_contest_submissions_csv(contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    rows = [["id", "username", "problem_id", "label", "language", "result", "runtime_ms", "memory_kb", "created_at", "cpu_peak_ms", "runtime_basis"]]
    for s in db.query(Submission).filter(Submission.contest_id == contest.id).order_by(Submission.id.asc()).all():
        link = get_contest_link_for_submission(db, s)
        rows.append([s.id, csv_display_username(s.user) if s.user else "", s.problem_id, link.label if link else "", s.language, s.result, s.runtime_ms, s.memory_kb, s.created_at, s.cpu_peak_ms, "cpu_total" if s.cpu_peak_ms is not None else ("wall_total" if s.runtime_ms or s.result == "AC" else "")])
    return csv_response(f"contest_{contest.id}_submissions.csv", rows)


@app.get("/admin/contests/{contest_id}/scores", response_class=HTMLResponse)
def contest_score_page(contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    if not contest.score_enabled:
        raise HTTPException(status_code=403, detail="이 대회는 배점 기능을 사용하지 않습니다.")
    return templates.TemplateResponse("score_table.html", {"request": request, "user": user, "contest": contest, "rows": build_contest_score_rows(db, contest)})


@app.get("/admin/contests/{contest_id}/scores.csv")
def export_contest_scores_csv(contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    if not contest.score_enabled:
        raise HTTPException(status_code=403, detail="이 대회는 배점 기능을 사용하지 않습니다.")
    return csv_response(f"contest_{contest.id}_scores.csv", build_contest_score_rows(db, contest))


@app.get("/admin/contests/{contest_id}/final-codes.zip")
def export_contest_final_codes_zip(contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    contest = db.query(Contest).filter(Contest.id == contest_id).first()
    if contest is None:
        raise HTTPException(status_code=404, detail="Contest not found")
    require_contest_manager(user, contest, db)
    return zip_response(f"contest_{contest.id}_final_codes.zip", build_final_code_zip(contest, db))


@app.get("/admin/group-contests/{group_contest_id}/ranking.csv")
def export_group_contest_ranking_csv(group_contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id).first()
    if group_contest is None or group_contest.contest is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    group = db.query(Group).filter(Group.id == group_contest.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    return csv_response(f"group_contest_{group_contest.id}_ranking.csv", build_contest_score_rows(db, group_contest.contest))


@app.get("/admin/group-contests/{group_contest_id}/scores", response_class=HTMLResponse)
def group_contest_score_page(group_contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id).first()
    if group_contest is None or group_contest.contest is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    group = db.query(Group).filter(Group.id == group_contest.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    if not group_contest.contest.score_enabled:
        raise HTTPException(status_code=403, detail="이 대회는 배점 기능을 사용하지 않습니다.")
    return templates.TemplateResponse("score_table.html", {"request": request, "user": user, "contest": group_contest.contest, "group_contest": group_contest, "group": group, "rows": build_contest_score_rows(db, group_contest.contest)})


@app.get("/admin/group-contests/{group_contest_id}/scores.csv")
def export_group_contest_scores_csv(group_contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id).first()
    if group_contest is None or group_contest.contest is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    group = db.query(Group).filter(Group.id == group_contest.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    if not group_contest.contest.score_enabled:
        raise HTTPException(status_code=403, detail="이 대회는 배점 기능을 사용하지 않습니다.")
    return csv_response(f"group_contest_{group_contest.id}_scores.csv", build_contest_score_rows(db, group_contest.contest))


@app.get("/admin/group-contests/{group_contest_id}/final-codes.zip")
def export_group_contest_final_codes_zip(group_contest_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    group_contest = db.query(GroupContest).filter(GroupContest.id == group_contest_id).first()
    if group_contest is None or group_contest.contest is None:
        raise HTTPException(status_code=404, detail="Group contest not found")
    group = db.query(Group).filter(Group.id == group_contest.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    return zip_response(f"group_contest_{group_contest.id}_final_codes.zip", build_final_code_zip(group_contest.contest, db))


@app.get("/admin/group-practices/{practice_id}/board.csv")
def export_group_practice_board_csv(practice_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_login(request, db)
    practice = db.query(GroupPractice).filter(GroupPractice.id == practice_id).first()
    if practice is None:
        raise HTTPException(status_code=404, detail="Practice not found")
    group = db.query(Group).filter(Group.id == practice.group_id).first()
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    require_group_owner_or_admin(user, group)
    members = db.query(GroupMember).filter(GroupMember.group_id == practice.group_id).join(User, User.id == GroupMember.user_id).filter(User.is_deleted == False, User.is_admin == False).order_by(GroupMember.user_id.asc()).all()
    items = db.query(GroupPracticeProblem).filter(GroupPracticeProblem.practice_id == practice.id).order_by(GroupPracticeProblem.order_index.asc(), GroupPracticeProblem.id.asc()).all()
    board = build_practice_board(db, practice, members, items)
    header = ["username", "solved_count"] + [str(item.problem_id) for item in items]
    rows = [header]
    for row in board:
        rows.append([csv_display_username(row["user"]) if row["user"] else "", row["solved_count"]] + [f"AC/{cell['attempts']}" if cell["solved"] else (f"TRY/{cell['attempts']}" if cell["attempts"] else "") for cell in row["cells"]])
    return csv_response(f"group_practice_{practice.id}_board.csv", rows)


@app.get("/admin/profile-assets", response_class=HTMLResponse)
def admin_profile_assets_page(request: Request, message: str = "", error: str = "", db: Session = Depends(get_db)):
    user = require_admin(request, db)
    assets = db.query(ProfileAsset).order_by(ProfileAsset.asset_type.asc(), ProfileAsset.id.desc()).all()
    return templates.TemplateResponse("admin_profile_assets.html", {"request": request, "user": user, "assets": assets, "message": message, "error": error})


@app.post("/admin/profile-assets")
def admin_create_profile_asset(
    request: Request,
    asset_type: str = Form("badge"),
    title: str = Form(...),
    description: str = Form(""),
    image_file: UploadFile | None = File(None),
    icon_text: str = Form(""),
    condition_type: str = Form("single"),
    condition_problem_ids: str = Form(""),
    condition_value: str = Form(""),
    is_default: str | None = Form(None),
    is_active: str | None = Form(None),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    asset_type = asset_type if asset_type in {"badge", "background"} else "badge"
    condition_type = condition_type if condition_type in {"single", "all", "any", "default", "period_solve", "streak", "tag_rating"} else "single"
    asset = ProfileAsset(
        asset_type=asset_type,
        title=title.strip(),
        description=description.strip(),
        image_url=save_profile_asset_upload(image_file),
        icon_text=icon_text.strip(),
        condition_type=condition_type,
        condition_problem_ids=condition_problem_ids.strip(),
        condition_value=condition_value.strip(),
        is_default=bool(is_default) or condition_type == "default",
        is_active=bool(is_active),
    )
    db.add(asset)
    db.commit()
    audit_log(db, request, user, "profile_asset_create", "profile_asset", asset.id, f"프로필 {asset_type} 생성: {asset.title}")
    return RedirectResponse("/admin/profile-assets?message=프로필 보상을 추가했습니다.", status_code=303)


@app.post("/admin/profile-assets/{asset_id}/edit")
def admin_edit_profile_asset(
    asset_id: int,
    request: Request,
    asset_type: str = Form("badge"),
    title: str = Form(...),
    description: str = Form(""),
    image_file: UploadFile | None = File(None),
    icon_text: str = Form(""),
    condition_type: str = Form("single"),
    condition_problem_ids: str = Form(""),
    condition_value: str = Form(""),
    is_default: str | None = Form(None),
    is_active: str | None = Form(None),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    asset = db.query(ProfileAsset).filter(ProfileAsset.id == asset_id).first()
    if not asset:
        raise HTTPException(status_code=404, detail="프로필 보상을 찾을 수 없습니다.")
    asset.asset_type = asset_type if asset_type in {"badge", "background"} else "badge"
    asset.title = title.strip()
    asset.description = description.strip()
    new_image_path = save_profile_asset_upload(image_file)
    if new_image_path:
        asset.image_url = new_image_path
    asset.icon_text = icon_text.strip()
    asset.condition_type = condition_type if condition_type in {"single", "all", "any", "default", "period_solve", "streak", "tag_rating"} else "single"
    asset.condition_problem_ids = condition_problem_ids.strip()
    asset.condition_value = condition_value.strip()
    asset.is_default = bool(is_default) or asset.condition_type == "default"
    asset.is_active = bool(is_active)
    db.commit()
    audit_log(db, request, user, "profile_asset_update", "profile_asset", asset.id, f"프로필 보상 수정: {asset.title}")
    return RedirectResponse("/admin/profile-assets?message=프로필 보상을 수정했습니다.", status_code=303)


@app.post("/admin/profile-assets/{asset_id}/delete")
def admin_delete_profile_asset(asset_id: int, request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    asset = db.query(ProfileAsset).filter(ProfileAsset.id == asset_id).first()
    if not asset:
        raise HTTPException(status_code=404, detail="프로필 보상을 찾을 수 없습니다.")
    title = asset.title
    db.delete(asset)
    db.commit()
    audit_log(db, request, user, "profile_asset_delete", "profile_asset", asset_id, f"프로필 보상 삭제: {title}")
    return RedirectResponse("/admin/profile-assets?message=프로필 보상을 삭제했습니다.", status_code=303)

@app.get("/users/{username}", response_class=HTMLResponse)
def user_profile(username: str, request: Request, db: Session = Depends(get_db)):
    viewer = get_current_user(request, db)
    target = db.query(User).filter(User.username == username).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    return templates.TemplateResponse("user_profile.html", build_user_profile_context(db, request, viewer, target, local_now=now(), rename_error=request.session.pop("rename_error", None) if viewer and target.id == viewer.id else None))


@app.post("/users/{username}/profile/edit")
def edit_user_profile(
    username: str,
    request: Request,
    profile_message: str = Form(""),
    selected_profile_badge_id: int = Form(0),
    selected_profile_background_id: int = Form(0),
    profile_image: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    user = require_login(request, db)
    target = db.query(User).filter(User.username == username).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id != target.id and not user.is_admin:
        raise HTTPException(status_code=403, detail="프로필을 수정할 권한이 없습니다.")
    target.profile_message = profile_message.strip()[:256]
    if profile_image and profile_image.filename:
        target.profile_image_url = save_user_profile_upload(profile_image, "avatar")
    solved_ids = {row[0] for row in db.query(Submission.problem_id).filter(Submission.user_id == target.id, Submission.result == "AC").all()}
    solved_dates = {}
    for submission in db.query(Submission).filter(Submission.user_id == target.id, Submission.result == "AC").all():
        if submission.created_at:
            key = streak_day_key(submission.created_at)
            solved_dates[key] = solved_dates.get(key, 0) + 1
    today_key_dt = (datetime.now(APP_TIMEZONE) - timedelta(hours=6)).date()
    longest_for_asset = 0
    current_run_for_asset = 0
    for i in range(371):
        day = today_key_dt - timedelta(days=370 - i)
        if solved_dates.get(day.isoformat(), 0) > 0:
            current_run_for_asset += 1
            longest_for_asset = max(longest_for_asset, current_run_for_asset)
        else:
            current_run_for_asset = 0
    solved_problems_for_asset = db.query(Problem).filter(Problem.id.in_(solved_ids)).all() if solved_ids else []
    tag_rating_for_asset = {}
    for tag in active_algorithm_tags(db):
        values = [max(0, min(30, int(problem.tier or 0))) for problem in solved_problems_for_asset if tag.key in problem_tag_keys(problem)]
        if values:
            tag_rating_for_asset[tag.key] = sum(sorted(values, reverse=True)[:100]) + rating_solved_count_bonus(len(values))
    if selected_profile_badge_id:
        badge = db.query(ProfileAsset).filter(ProfileAsset.id == selected_profile_badge_id, ProfileAsset.asset_type == "badge", ProfileAsset.is_active == True).first()  # noqa: E712
        if badge and profile_asset_earned(badge, solved_ids, solved_dates=solved_dates, longest_streak=longest_for_asset, tag_ratings=tag_rating_for_asset):
            target.selected_profile_badge_id = badge.id
        else:
            target.selected_profile_badge_id = 0
    else:
        target.selected_profile_badge_id = 0
    if selected_profile_background_id:
        background = db.query(ProfileAsset).filter(ProfileAsset.id == selected_profile_background_id, ProfileAsset.asset_type == "background", ProfileAsset.is_active == True).first()  # noqa: E712
        if background and profile_asset_earned(background, solved_ids, solved_dates=solved_dates, longest_streak=longest_for_asset, tag_ratings=tag_rating_for_asset):
            target.selected_profile_background_id = background.id
            target.profile_background_url = ""
        else:
            target.selected_profile_background_id = 0
    else:
        target.selected_profile_background_id = 0
    db.commit()
    return RedirectResponse(f"/users/{target.username}?message=프로필을 수정했습니다.", status_code=303)


@app.post("/users/{username}/delete")
def delete_my_account(username: str, request: Request, password: str = Form(...), confirm_text: str = Form(...), db: Session = Depends(get_db)):
    user = require_login(request, db)
    target = db.query(User).filter(User.username == username).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id != target.id:
        raise HTTPException(status_code=403, detail="본인 계정만 탈퇴할 수 있습니다.")
    if target.is_admin and db.query(User).filter(User.is_admin == True, User.id != target.id).count() == 0:  # noqa: E712
        raise HTTPException(status_code=400, detail="마지막 관리자 계정은 탈퇴할 수 없습니다.")
    if confirm_text.strip() != "탈퇴하겠습니다.":
        return templates.TemplateResponse("user_profile.html", build_user_profile_context(db, request, user, target, local_now=now(), delete_error="확인 문구를 정확히 입력해야 합니다. 문구: 탈퇴하겠습니다."))
    if not verify_password(password, target.password_hash):
        raise HTTPException(status_code=400, detail="비밀번호가 올바르지 않습니다.")
    audit_log(db, request, user, "delete_account", "user", target.id, f"사용자 탈퇴: {target.username}")
    delete_user_account(db, target)
    db.commit()
    request.session.clear()
    return RedirectResponse(url="/", status_code=303)


@app.get("/admin/users", response_class=HTMLResponse)
def admin_users(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    users = db.query(User).order_by(User.id.asc()).all()
    for item in users:
        cleanup_expired_submit_ban(item, db)
    return templates.TemplateResponse("admin_users.html", {"request": request, "user": user, "users": users, "now": now()})


@app.post("/admin/users/{user_id}/profile")
def admin_update_user_profile(user_id: int, request: Request, full_name: str = Form(""), student_id: str = Form(""), db: Session = Depends(get_db)):
    require_admin(request, db)
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if getattr(target, "is_deleted", False):
        raise HTTPException(status_code=400, detail="탈퇴한 계정은 수정할 수 없습니다.")
    target.full_name = full_name.strip()[:100]
    target.student_id = student_id.strip()[:50]
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=303)


@app.post("/admin/users/{user_id}/reset-password")
def admin_reset_user_password(user_id: int, request: Request, new_password: str = Form(...), confirm_text: str = Form(""), db: Session = Depends(get_db)):
    admin = require_fresh_admin(request, db)
    require_confirm_text(confirm_text, "reset_password")
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if getattr(target, "is_deleted", False):
        raise HTTPException(status_code=400, detail="탈퇴한 계정은 수정할 수 없습니다.")
    if target.id == admin.id:
        raise HTTPException(status_code=400, detail="본인 비밀번호는 이 화면에서 초기화하지 않습니다.")
    password_error = validate_password_value(new_password)
    if password_error:
        raise HTTPException(status_code=400, detail=password_error)
    access.revoke_all(db, target.id)
    target.password_hash = hash_password(new_password)
    target.must_change_password = True
    create_message(db, target.id, "비밀번호 초기화", "관리자가 비밀번호를 초기화했습니다. 로그인 후 비밀번호를 변경해 주세요.", "notice")
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=303)


def read_csv_text(csv_text: str = "", csv_file: UploadFile | None = None) -> str:
    if csv_file is not None and csv_file.filename:
        raw = csv_file.file.read()
        for encoding in ("utf-8-sig", "utf-8", "cp949"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise HTTPException(status_code=400, detail="CSV 파일 인코딩을 읽을 수 없습니다. UTF-8 또는 CP949로 저장해 주세요.")
    return csv_text or ""


def parse_user_bulk_csv(csv_text: str) -> list[dict]:
    rows = []
    if not csv_text.strip():
        return rows
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    for row in reader:
        username = (row.get("username") or row.get("아이디") or "").strip()
        password = (row.get("password") or row.get("비밀번호") or "").strip()
        full_name = (row.get("full_name") or row.get("name") or row.get("이름") or "").strip()
        student_id = (row.get("student_id") or row.get("학번") or "").strip()
        if username:
            rows.append({"username": username, "password": password, "full_name": full_name, "student_id": student_id})
    return rows


@app.post("/admin/users/bulk-create")
def admin_bulk_create_users(request: Request, school_consent: str = Form(""), csv_text: str = Form(""), csv_file: UploadFile | None = File(None), confirm_text: str = Form(""), db: Session = Depends(get_db)):
    user = require_fresh_admin(request, db)
    require_confirm_text(confirm_text, "bulk_create")
    if school_consent != signup.VERSION:
        raise HTTPException(status_code=400, detail="학생 정보 처리 근거와 사전 동의를 확인해 주세요.")
    audit_log(db, request, user, "school_consent", "user", None, f"학생 계정 생성 사전 절차 확인 · {signup.VERSION}")
    created = 0
    skipped = 0
    seen = set()
    for row in parse_user_bulk_csv(read_csv_text(csv_text, csv_file)):
        if validate_username_value(row["username"]) or validate_password_value(row["password"]):
            skipped += 1
            continue
        if row["username"] in seen or db.query(User).filter(User.username == row["username"]).first():
            skipped += 1
            continue
        seen.add(row["username"])
        db.add(User(username=row["username"], password_hash=hash_password(row["password"]), full_name=row["full_name"], student_id=row["student_id"], must_change_password=True, policy_version="school-pending"))
        created += 1
    db.commit()
    users = db.query(User).order_by(User.id.asc()).all()
    return templates.TemplateResponse("admin_users.html", {"request": request, "user": user, "users": users, "now": now(), "message": f"일괄 생성 완료: 생성 {created}명, 건너뜀 {skipped}명"})


@app.post("/admin/users/bulk-update-profile")
def admin_bulk_update_user_profiles(request: Request, csv_text: str = Form(""), csv_file: UploadFile | None = File(None), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    updated = 0
    skipped = 0
    for row in parse_user_bulk_csv(read_csv_text(csv_text, csv_file)):
        target = db.query(User).filter(User.username == row["username"]).first()
        if target is None or getattr(target, "is_deleted", False):
            skipped += 1
            continue
        target.full_name = row["full_name"]
        target.student_id = row["student_id"]
        updated += 1
    db.commit()
    users = db.query(User).order_by(User.id.asc()).all()
    return templates.TemplateResponse("admin_users.html", {"request": request, "user": user, "users": users, "now": now(), "message": f"이름/학번 일괄 등록 완료: 수정 {updated}명, 건너뜀 {skipped}명"})


@app.post("/admin/users/bulk-reset-password")
def admin_bulk_reset_user_passwords(request: Request, user_ids: list[int] = Form([]), new_password: str = Form(...), confirm_text: str = Form(""), db: Session = Depends(get_db)):
    admin = require_fresh_admin(request, db)
    require_confirm_text(confirm_text, "bulk_reset")
    password_error = validate_password_value(new_password)
    if password_error:
        raise HTTPException(status_code=400, detail=password_error)
    for user_id in user_ids:
        if user_id == admin.id:
            continue
        target = db.query(User).filter(User.id == user_id).first()
        if target and not getattr(target, "is_deleted", False):
            access.revoke_all(db, target.id)
            target.password_hash = hash_password(new_password)
            target.must_change_password = True
            create_message(db, target.id, "비밀번호 초기화", "관리자가 비밀번호를 초기화했습니다. 로그인 후 비밀번호를 변경해 주세요.", "notice")
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=303)


@app.post("/admin/users/{user_id}/toggle-admin")
def toggle_admin(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = require_fresh_admin(request, db)
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if getattr(target, "is_deleted", False):
        raise HTTPException(status_code=400, detail="탈퇴한 계정은 수정할 수 없습니다.")
    if target.id != admin.id:
        target.is_admin = not target.is_admin
        access.revoke_all(db, target.id)
        audit_log(db, request, admin, "admin_role_change", "user", target.id, "관리자 권한 변경")
        db.commit()
    return RedirectResponse(url="/admin/users", status_code=303)


def submission_limit_target(db, admin, user_id):
    if user_id == admin.id:
        raise HTTPException(403, "본인 계정의 제출 제한은 변경할 수 없습니다.")
    target = db.query(User).filter_by(id=user_id, is_deleted=False).with_for_update().first()
    if not target:
        raise HTTPException(404, "활성 회원을 찾을 수 없습니다.")
    return target


@app.post("/admin/users/{user_id}/ban-submit")
def ban_submit(user_id: int, request: Request, seconds: int = Form(..., ge=1, le=31536000),
               reason: str = Form("", max_length=300), db: Session = Depends(get_db)):
    admin = require_admin(request, db)
    target = submission_limit_target(db, admin, user_id)
    target.submit_banned_until = now() + timedelta(seconds=seconds)
    target.ban_reason = reason.strip() or "사유 없음"
    summary = f"{format_plain_time(target.submit_banned_until)} KST까지 제출 제한 · {target.ban_reason}"
    create_message(db, target.id, "제출 제한 안내", summary, "submit_ban")
    audit_log(db, request, admin, "submit_ban", "user", target.id, summary)
    db.commit()
    return RedirectResponse(f"/admin/users?member={user_id}#limits", 303)


@app.post("/admin/users/{user_id}/unban-submit")
def unban_submit(user_id: int, request: Request, db: Session = Depends(get_db)):
    admin = require_admin(request, db)
    target = submission_limit_target(db, admin, user_id)
    if target.submit_banned_until and target.submit_banned_until > now():
        create_message(db, target.id, "제출 제한 해제", "다시 코드를 제출할 수 있습니다.", "submit_ban")
        audit_log(db, request, admin, "submit_unban", "user", target.id, "제출 제한 해제")
    target.submit_banned_until = None
    target.ban_reason = None
    db.commit()
    return RedirectResponse(f"/admin/users?member={user_id}#limits", 303)


@app.post("/admin/users/{user_id}/delete")
def admin_delete_user(user_id: int, request: Request, confirm_text: str = Form(...), db: Session = Depends(get_db)):
    admin = require_fresh_admin(request, db)
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if getattr(target, "is_deleted", False):
        raise HTTPException(status_code=400, detail="이미 탈퇴 처리된 계정입니다.")
    if target.id == admin.id:
        raise HTTPException(status_code=400, detail="본인 계정은 회원 관리 화면에서 삭제할 수 없습니다.")
    if target.is_admin and db.query(User).filter(User.is_admin == True, User.id != target.id).count() == 0:  # noqa: E712
        raise HTTPException(status_code=400, detail="마지막 관리자 계정은 삭제할 수 없습니다.")
    if confirm_text.strip() != target.username:
        raise HTTPException(status_code=400, detail="삭제 확인을 위해 대상 아이디를 정확히 입력해야 합니다.")
    audit_log(db, request, admin, "admin_delete_user", "user", target.id, f"관리자 회원 삭제: {target.username}")
    delete_user_account(db, target)
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=303)


