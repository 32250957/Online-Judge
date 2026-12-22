"""Read-only status pages. Keep contest aliases and group access in the server's control."""
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from sqlalchemy import case, tuple_
from sqlalchemy.orm import Session, joinedload, defer

from app.languages import SUPPORTED_LANGUAGES, normalize_language
from app.models import Submission, User, ContestProblem, Problem
from app.permissions import visible_submissions_query


def number(value, fallback):
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 10 else fallback


def page_data(request, db, user, mine, labels):
    args = request.query_params
    query = visible_submissions_query(db, user)
    if mine:
        query = query.filter(Submission.user_id == user.id)
    pid = args.get('problem_id', '').strip()
    who = '' if mine else args.get('username', '').strip()
    lang = normalize_language(args.get('language', ''))
    result = args.get('result', '').strip()
    scope = args.get('contest_scope', '')
    size = number(args.get('per_page', ''), 50)
    if size not in (25, 50, 100, 200):
        size = 50
    if pid:
        numeric_id = number(pid, -1)
        query = query.filter(Submission.problem_id == (numeric_id if numeric_id <= 2147483647 else -1))
    if who:
        query = query.join(User, Submission.user_id == User.id).filter(
            User.username.icontains(who, autoescape=True), User.is_deleted.is_(False))
    if lang:
        query = query.filter(Submission.language == lang)
    if result:
        # Rejudges may still carry an old result until the lease finishes.
        verdict = case({"PENDING": "WAITING", "JUDGING": "JUDGING", "FAILED": "SE"},
                       value=Submission.judge_status, else_=Submission.result)
        query = query.filter(verdict == result)
    if scope == "contest":
        query = query.filter(Submission.contest_id.isnot(None))
    elif scope == "practice":
        query = query.filter(Submission.practice_id.isnot(None))
    elif scope == "normal":
        query = query.filter(Submission.contest_id.is_(None), Submission.practice_id.is_(None))
    total = query.count()
    pages = max(1, (total+size-1)//size)
    page = min(pages, max(1, number(args.get('page', ''), 1)))
    items = (query.options(joinedload(Submission.user).load_only(User.id, User.is_deleted, User.username),
                           joinedload(Submission.problem).load_only(Problem.id, Problem.title, Problem.is_public, Problem.is_contest_only),
                           defer(Submission.code), defer(Submission.detail))
             .order_by(Submission.id.desc()).offset((page-1)*size).limit(size).all())
    pairs = {(s.contest_id, s.problem_id) for s in items if s.contest_id}
    aliases = {}
    if pairs:
        aliases = {(c,p):a for c,p,a in db.query(
            ContestProblem.contest_id, ContestProblem.problem_id, ContestProblem.label
        ).filter(tuple_(ContestProblem.contest_id, ContestProblem.problem_id).in_(pairs))}
    filters = dict(problem_id=pid, username=who, language=lang, result=result, contest_scope=scope, per_page=size)
    def href(n=1, personal=mine):
        values = {k:v for k,v in filters.items() if v and not (personal and k == 'username')}
        return ('/my-submissions' if personal else '/submissions') + '?' + urlencode(dict(values, page=n))
    return dict(request=request, user=user, submissions=items, aliases=aliases, only_mine=mine,
                filters=filters, result_options=labels, language_options=SUPPORTED_LANGUAGES,
                page=page, total_pages=pages, total_count=total, href=href,
                numbers=range(max(1,page-2), min(pages,page+2)+1))


def router(get_db, get_current_user, require_login, templates, labels):
    routes = APIRouter()

    @routes.get("/submissions")
    @routes.get("/my-submissions")
    def status(request: Request, db: Session = Depends(get_db)):
        mine = request.url.path.rstrip('/').endswith('/my-submissions')
        user = (require_login if mine else get_current_user)(request, db)
        context = page_data(request, db, user, mine, labels)
        name = "partials/status_rows.html" if request.headers.get('X-GOJ-View') == 'rows' else "submissions.html"
        return templates.TemplateResponse(name, context, headers={'Vary': 'X-GOJ-View'})
    return routes
