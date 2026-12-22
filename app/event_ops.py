"""Read-only contest reports and manager-only, audited live controls."""
from datetime import timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.calendar_kst import to_app_epoch_ms
from app.contests import can_submit_in_contest, contest_has_started, contest_is_closed
from app.contest_scores import contest_scoreboard_frozen_now
from app.models import Contest, ContestProblem, ContestQuestion, GroupContest, Submission
from app.notifications import audit_log
from app.permissions import (require_contest_manager, require_group_contest_access,
                             validate_school_exam_contest_overlap)
from app.problem_data import testcase_status_for_problem, language_time_limit_summary


def preflight(contest, stats):
    warnings = []
    if not contest.is_public:
        warnings.append("비공개 대회입니다. 공개 범위를 확인하세요.")
    if not stats or all(item["link"].exclude_from_ranking for item in stats):
        warnings.append("순위 대상 문제가 없습니다.")
    if contest.end_time <= contest.start_time:
        warnings.append("종료 시간을 확인하세요.")
    if contest.scoreboard_freeze_enabled and not (
            0 < contest.scoreboard_freeze_minutes * 60 < (contest.end_time-contest.start_time).total_seconds()):
        warnings.append("순위 동결 시간이 대회 길이에 맞지 않습니다.")
    points = 0
    for item in stats:
        problem, link = item["problem"], item["link"]
        try:
            files = testcase_status_for_problem(problem.id)
            issues = list(files["issues"])
            item["pairs"] = files["pair_count"]
        except OSError:
            item["pairs"], issues = 0, ["테스트 파일 읽기 실패"]
        if not problem.is_judge_ready:
            issues.append("채점 준비 중")
        if problem.time_limit <= 0 or problem.memory_limit <= 0:
            issues.append("자원 제한 확인")
        if contest.score_enabled and not link.exclude_from_ranking and link.score <= 0:
            issues.append("배점 확인")
        if not link.exclude_from_ranking:
            points += link.score
        if link.submission_paused:
            issues.append("제출 중지")
        item.update(issues=issues, limits=language_time_limit_summary(problem))
    return {"warnings": warnings, "points": points, "flagged": sum(bool(i["issues"]) for i in stats)}


def monitoring(db, contest):
    submissions = db.query(Submission).filter_by(contest_id=contest.id)
    total, participants, pending = submissions.with_entities(
        func.count(), func.count(func.distinct(Submission.user_id)),
        func.count(case((Submission.judge_status.in_(["PENDING", "JUDGING"]), 1)))).one()
    accepted = Submission.result == "AC"
    grouped = submissions.with_entities(
        Submission.problem_id, func.count(), func.count(case((accepted, 1))),
        func.count(func.distinct(case((accepted, Submission.user_id)))),
        func.min(case((accepted, Submission.created_at)))
    ).group_by(Submission.problem_id)
    rows = {pid:dict(count=count, accepted=ac, solvers=solvers, first=first)
            for pid, count, ac, solvers, first in grouped}
    unanswered = db.query(ContestQuestion).filter_by(contest_id=contest.id).filter(
        func.coalesce(ContestQuestion.answer, "") == "").count()
    return dict(total=total, participants=participants, pending=pending, rows=rows, unanswered=unanswered)


def check_submission(db, contest_id, problem_id):
    # Share the same lock ordering as the live controls until the submission commits.
    contest = db.query(Contest).filter_by(id=contest_id).populate_existing().with_for_update(read=True).first()
    link = db.query(ContestProblem).filter_by(contest_id=contest_id, problem_id=problem_id).populate_existing().with_for_update(read=True).first()
    if not contest or not link or not can_submit_in_contest(contest) or contest.submission_paused or link.submission_paused:
        raise HTTPException(409, "현재 제출할 수 없습니다. 대회 공지와 종료 시간을 확인하세요.")


def router(get_db, require_login, get_current_user):
    routes = APIRouter()

    @routes.get("/contests/{contest_id}/live")
    def live(contest_id: int, request: Request, db: Session = Depends(get_db)):
        user = get_current_user(request, db)
        contest = db.get(Contest, contest_id)
        if not contest:
            raise HTTPException(404)
        require_group_contest_access(user, contest, db)
        paused = []
        if contest_has_started(contest):
            paused = [link.label for link in contest.problem_links if link.submission_paused]
        return JSONResponse(dict(notice=contest.announcement, paused=contest.submission_paused,
                                 problems=paused, end=to_app_epoch_ms(contest.end_time),
                                 closed=contest_is_closed(contest)), headers={"Cache-Control":"no-store"})

    @routes.post("/admin/contests/{contest_id}/control")
    def control(contest_id: int, request: Request, action: str = Form(...), problem_id: int = Form(0),
                minutes: int = Form(0), notice: str = Form("", max_length=500),
                prior_end: str = Form(""), db: Session = Depends(get_db)):
        user = require_login(request, db)
        contest = db.query(Contest).filter_by(id=contest_id).populate_existing().with_for_update().first()
        if not contest:
            raise HTTPException(404)
        require_contest_manager(user, contest, db)
        if contest_is_closed(contest) or (action != "notice" and not can_submit_in_contest(contest)):
            raise HTTPException(409, "대회 상태가 변경되었습니다.")
        if action == "notice":
            contest.announcement = notice.strip()
        elif action in ("pause", "resume"):
            target = db.get(ContestProblem, (contest.id, problem_id), populate_existing=True, with_for_update=True) if problem_id else contest
            if not target:
                raise HTTPException(404)
            target.submission_paused = action == "pause"
        elif action == "extend":
            if prior_end != contest.end_time.isoformat() or not 1 <= minutes <= 180:
                raise HTTPException(409, "종료 시간을 새로 확인하세요. 한 번에 1~180분 연장할 수 있습니다.")
            end = contest.end_time + timedelta(minutes=minutes)
            if contest.is_exam_mode:
                group_event = db.query(GroupContest).filter_by(contest_id=contest.id).first()
                if not group_event or not group_event.group:
                    raise HTTPException(409)
                validate_school_exam_contest_overlap(db, group_event.group, contest.start_time, end,
                                                     exclude_contest_id=contest.id)
            if contest_scoreboard_frozen_now(contest):
                contest.scoreboard_freeze_minutes += minutes
            contest.end_time = end
        else:
            raise HTTPException(400)
        audit_log(db, request, user, "contest_"+action, "contest", contest.id,
                  f"문제 {problem_id or '전체'} · 연장 {minutes}분")
        db.commit()
        return RedirectResponse(f"/contests/{contest.id}/manage?tab=operations&updated=1", 303)
    return routes
