"""School-only marking and progress. Never write a Submission or change a judge verdict."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import case, func
from sqlalchemy.orm import Session, joinedload

from app.calendar_kst import utc_now, now, utc_to_kst
from app.class_actions import students
from app.classroom import attempts
from app.models import AlgorithmTag, Group, GroupPractice, GroupPracticeProblem, PracticeMark, Problem, Submission, User
from app.notifications import audit_log
from app.permissions import can_manage_school_group_members, is_approved_school_group
from app.problem_data import problem_tag_keys
from app.time_utils import local_to_utc


def participants(db, user, gid, selected=0, *, manage=False):
    group = db.get(Group, gid)
    if not is_approved_school_group(group):
        raise HTTPException(403)
    teacher = can_manage_school_group_members(user, group, db)
    roster = students(db, group)
    if not teacher:
        if manage or selected not in (0, user.id):
            raise HTTPException(403)
        roster = roster.filter(User.id == user.id)
    people = roster.order_by(User.username).all()
    person = next((p for p in people if not selected or p.id == selected), None)
    if not teacher and not person:
        raise HTTPException(403)
    if selected and not person:
        raise HTTPException(404)
    return group, teacher, people, person


def assignment(db, gid, pid, *, lock=False):
    q = db.query(GroupPractice).filter_by(id=pid, group_id=gid)
    practice = (q.with_for_update() if lock else q).first()
    if not practice:
        raise HTTPException(404)
    return practice


def grade_rows(db, practice, people):
    items = (db.query(GroupPracticeProblem).filter_by(practice_id=practice.id)
             .options(joinedload(GroupPracticeProblem.problem).load_only(Problem.title))
             .order_by(GroupPracticeProblem.order_index, GroupPracticeProblem.id).all())
    ids = [s.id for s in people]
    manual = {(m.student_id, m.item_id): m for m in db.query(PracticeMark).filter(
        PracticeMark.item_id.in_([i.id for i in items]), PracticeMark.student_id.in_(ids))}
    passed = (Submission.judge_status == "DONE") & (Submission.result == "AC")
    grouped = (attempts(db, practice.group_id)
               .filter(Submission.practice_id == practice.id, Submission.user_id.in_(ids))
               .with_entities(Submission.user_id, Submission.problem_id, func.min(Submission.created_at),
                              func.min(case((passed, Submission.created_at))),
                              func.max(case((Submission.judge_status.in_(("PENDING", "JUDGING")), 1), else_=0)),
                              func.max(Submission.created_at))
               .group_by(Submission.user_id, Submission.problem_id))
    stats = {(u,p): (first, ac, running, last) for u,p,first,ac,running,last in grouped}
    due = local_to_utc(practice.due_at) if practice.due_at else None
    for student in people:
        rows = []
        for item in items:
            first, ac, running, last = stats.get((student.id,item.problem_id), (None,None,False,None))
            mark = manual.get((student.id,item.id))
            auto = 100 if ac else 0
            state = '해결' if ac else '채점 중' if running else '미해결' if first else '미제출'
            timing = '미제출' if not first else '지각' if due and (ac or first)>due else '정시'
            rows.append(dict(item=item, state=state, timing=timing, auto=auto, mark=mark,
                             newer=mark and last and last > mark.updated_at,
                             points=mark.points if mark else auto))
        yield student, rows


def progress(db, group, student):
    # Count distinct problems, not attempts. Each problem contributes once per tag.
    q = (attempts(db, group.id).join(Problem, Submission.problem_id == Problem.id)
         .filter(Submission.user_id == student.id, Submission.judge_status == 'DONE',
                 Submission.result.in_(('AC','WA','TLE','RE','MLE','CE')),
                 Problem.is_public.is_(True), Problem.is_contest_only.is_(False)))
    solved = Submission.result == 'AC'
    data = q.with_entities(Problem, func.min(Submission.created_at),
                           func.min(case((solved, Submission.created_at))),
                           func.count(), func.max(Submission.created_at)).group_by(Problem.id)
    names = dict(db.query(AlgorithmTag.key, AlgorithmTag.name).all())
    tags = defaultdict(Counter)
    end = now().date()
    start = end - timedelta(days=end.weekday()+7*7)
    weeks = [dict(date=(start+timedelta(days=7*i)).strftime('%m.%d'), tried=0, solved=0) for i in range(8)]
    review, total, count = [], 0, 0
    for problem, first, ac, n, last in data:
        total += 1
        count += int(bool(ac))
        for stamp, key in [(first, 'tried'), (ac, 'solved')]:
            if stamp:
                week = (utc_to_kst(stamp).date()-start).days//7
                if 0 <= week < len(weeks):
                    weeks[week][key] += 1
        for tag in problem_tag_keys(problem):
            tags[tag]['tried'] += 1
            tags[tag]['solved'] += int(bool(ac))
        if not ac:
            review.append((n, last, problem))
    review.sort(key=lambda x: (x[0],x[1]), reverse=True)
    overview = [dict(name=names.get(k,k), tried=v['tried'], solved=v['solved'],
                     remaining=v['tried']-v['solved']) for k,v in tags.items()]
    overview.sort(key=lambda row: (-row['remaining'], -row['tried'], row['name']))
    return dict(total=total, solved=count, weeks=weeks, tags=overview, review=review[:5],
                peak=max(1,max(max(row['tried'],row['solved']) for row in weeks)))


def router(get_db, require_login, templates, csv_response):
    routes = APIRouter(prefix="/groups/{group_id}")
    root = "/practices/{practice_id}/assessment"

    @routes.get("/growth")
    def growth(group_id: int, request: Request, student: int = 0, db: Session = Depends(get_db)):
        user = require_login(request,db)
        group, teacher, people, person = participants(db,user,group_id,student)
        report = progress(db, group, person) if person else None
        return templates.TemplateResponse("growth.html", dict(request=request, user=user, group=group,
            teacher=teacher, people=people, person=person, report=report))

    @routes.get(root)
    def grades(group_id: int, practice_id: int, request: Request, student: int = 0, db: Session = Depends(get_db)):
        user = require_login(request,db)
        group, teacher, people, person = participants(db,user,group_id,student)
        practice = assignment(db,group_id,practice_id)
        if not teacher and not practice.grades_visible:
            raise HTTPException(403, "아직 평가를 공개하지 않았습니다.")
        rows = next(grade_rows(db,practice,[person]))[1] if person else []
        return templates.TemplateResponse("assessment.html", dict(request=request, user=user, group=group,
            practice=practice, teacher=teacher, people=people, person=person, rows=rows,
            total=sum(r['points'] for r in rows)))

    @routes.get(root+".csv")
    def export(group_id: int, practice_id: int, request: Request, db: Session = Depends(get_db)):
        user = require_login(request,db)
        group, _, people, _ = participants(db,user,group_id,manage=True)
        practice = assignment(db,group_id,practice_id)
        rows = [["아이디","문제 번호","상태","제출 시점","자동 점수","반영 점수","평가 방식","평가 후 재제출"]]
        for student, tasks in grade_rows(db,practice,people):
            for row in tasks:
                name = student.username
                rows.append(["'"+name if name.lstrip().startswith(('=','+','-','@')) else name,
                    row['item'].problem_id, row['state'], row['timing'], row['auto'], row['points'],
                    "수동" if row['mark'] else "자동", "예" if row['newer'] else ""])
        audit_log(db,request,user,"assessment_export","practice",practice.id)
        db.commit()
        result = csv_response(f"practice_{practice_id}_marks.csv", rows)
        result.headers['Cache-Control'] = 'private, no-store'
        return result

    @routes.post(root)
    def update(group_id: int, practice_id: int, request: Request, action: str = Form(...),
               student: int = Form(0), item_id: int = Form(0), points: int = Form(0, ge=0, le=100),
               note: str = Form("", max_length=500), version: str = Form(""), until: str = Form(""),
               db: Session = Depends(get_db)):
        user = require_login(request,db)
        group, _, _, person = participants(db,user,group_id,student,manage=True)
        practice = assignment(db,group_id,practice_id,lock=True)
        if action in ("mark","reset"):
            item = db.query(GroupPracticeProblem).filter_by(id=item_id,practice_id=practice.id).with_for_update().first()
            if not item or not student or not person:
                raise HTTPException(404)
            mark = db.get(PracticeMark,(item_id,student))
            if version != (mark.updated_at.isoformat() if mark else ""):
                raise HTTPException(409, "평가가 변경됐습니다. 새로고침 후 다시 확인하세요.")
            if action == "reset":
                if mark:
                    db.delete(mark)
            else:
                if not note.strip():
                    raise HTTPException(400,"점수와 함께 학생에게 보여 줄 평가 근거를 적어 주세요.")
                if not mark:
                    mark = PracticeMark(item_id=item_id,student_id=student)
                    db.add(mark)
                mark.points, mark.note, mark.updated_at = points, note.strip(), utc_now()
        elif action in ("release","hide"):
            practice.grades_visible = action == "release"
        elif action == "extend":
            try:
                end = datetime.strptime(until, "%Y-%m-%dT%H:%M")
            except ValueError:
                raise HTTPException(400, "추가 마감 시각을 확인하세요.")
            if not practice.end_time or end <= max(now(),practice.end_time):
                raise HTTPException(400,"기존 종료 시각과 현재 시각 이후로 지정하세요.")
            practice.due_at = practice.due_at or practice.end_time
            practice.end_time = end
        else:
            raise HTTPException(400)
        audit_log(db,request,user,"assessment_"+action,"practice",practice.id,
                  f"학생 {student} · 문항 {item_id}")
        db.commit()
        return RedirectResponse(f"/groups/{group_id}/practices/{practice_id}/assessment?student={student}&saved=1",303)

    return routes
