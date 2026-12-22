"""Profile, tier, tag and public problem statistics."""
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from fastapi import Request
from markupsafe import Markup, escape
from sqlalchemy import case, func
from sqlalchemy.orm import Session
from app.calendar_kst import APP_TIMEZONE
from app.languages import language_label
from app.models import Problem, ProfileAsset, Submission, User
from app.permissions import visible_submissions_query
from app.problem_data import active_algorithm_tags, problem_tag_keys, problem_tag_display_map


SOLVED_AC_TIER_NAMES = {
    0: "Unrated",
    1: "Bronze V", 2: "Bronze IV", 3: "Bronze III", 4: "Bronze II", 5: "Bronze I",
    6: "Silver V", 7: "Silver IV", 8: "Silver III", 9: "Silver II", 10: "Silver I",
    11: "Gold V", 12: "Gold IV", 13: "Gold III", 14: "Gold II", 15: "Gold I",
    16: "Platinum V", 17: "Platinum IV", 18: "Platinum III", 19: "Platinum II", 20: "Platinum I",
    21: "Diamond V", 22: "Diamond IV", 23: "Diamond III", 24: "Diamond II", 25: "Diamond I",
    26: "Ruby V", 27: "Ruby IV", 28: "Ruby III", 29: "Ruby II", 30: "Ruby I",
    31: "Master",
}


SOLVED_AC_TIER_THRESHOLDS = [
    (3000, 31),
    (2950, 30), (2900, 29), (2850, 28), (2800, 27), (2700, 26),
    (2600, 25), (2500, 24), (2400, 23), (2300, 22), (2200, 21),
    (2100, 20), (2000, 19), (1900, 18), (1750, 17), (1600, 16),
    (1400, 15), (1250, 14), (1100, 13), (950, 12), (800, 11),
    (650, 10), (500, 9), (400, 8), (300, 7), (200, 6),
    (150, 5), (120, 4), (90, 3), (60, 2), (30, 1),
]


def tier_name(tier: int | None) -> str:
    try:
        value = int(tier or 0)
    except (TypeError, ValueError):
        value = 0
    return SOLVED_AC_TIER_NAMES.get(value, "Unrated")


def tier_group(tier: int | None) -> str:
    try:
        value = int(tier or 0)
    except (TypeError, ValueError):
        value = 0
    if value >= 31:
        return "master"
    if value >= 26:
        return "ruby"
    if value >= 21:
        return "diamond"
    if value >= 16:
        return "platinum"
    if value >= 11:
        return "gold"
    if value >= 6:
        return "silver"
    if value >= 1:
        return "bronze"
    return "unrated"


def tier_short(tier: int | None) -> str:
    name = tier_name(tier)
    if name == "Unrated":
        return "UR"
    roman_to_arabic = {"V": "5", "IV": "4", "III": "3", "II": "2", "I": "1"}
    parts = name.split()
    if len(parts) == 2:
        return f"{parts[0][0]}{roman_to_arabic.get(parts[1], parts[1])}"
    return name


def tier_badge_html(tier: int | None, *, small: bool = False) -> Markup:
    name = tier_name(tier)
    cls = f"tier-text tier-{tier_group(tier)}"
    if small:
        cls += " tier-small"
    return Markup(f'<span class="{cls}">{escape(name)}</span>')


def rating_solved_count_bonus(solved_count: int) -> int:
    if solved_count <= 0:
        return 0
    return round(200 * (1 - (0.997 ** solved_count)))


def tier_from_rating(rating: int) -> int:
    for threshold, tier in SOLVED_AC_TIER_THRESHOLDS:
        if rating >= threshold:
            return tier
    return 0


def user_rating_summary(db: Session, user_or_id) -> dict:
    user_id = user_or_id.id if hasattr(user_or_id, "id") else int(user_or_id)
    ac_rows = (
        db.query(Problem.id, Problem.tier)
        .join(Submission, Submission.problem_id == Problem.id)
        .filter(Submission.user_id == user_id, Submission.result == "AC", Problem.is_contest_only == False)  # noqa: E712
        .distinct()
        .all()
    )
    tier_values = sorted([max(0, min(30, int(row[1] or 0))) for row in ac_rows], reverse=True)
    top100 = tier_values[:100]
    problem_rating = sum(top100)
    solved_count = len(tier_values)
    solved_bonus = rating_solved_count_bonus(solved_count)
    rating = problem_rating + solved_bonus
    tier = tier_from_rating(rating)
    distribution = {key: 0 for key in ["Bronze", "Silver", "Gold", "Platinum", "Diamond", "Ruby", "Unrated"]}
    for value in tier_values:
        if value >= 26:
            distribution["Ruby"] += 1
        elif value >= 21:
            distribution["Diamond"] += 1
        elif value >= 16:
            distribution["Platinum"] += 1
        elif value >= 11:
            distribution["Gold"] += 1
        elif value >= 6:
            distribution["Silver"] += 1
        elif value >= 1:
            distribution["Bronze"] += 1
        else:
            distribution["Unrated"] += 1
    return {
        "rating": rating,
        "tier": tier,
        "tier_name": tier_name(tier),
        "problem_rating": problem_rating,
        "solved_bonus": solved_bonus,
        "solved_count": solved_count,
        "top100_count": len(top100),
        "distribution": distribution,
    }


def rating_progress_summary(rating: int) -> dict:
    rating = max(0, int(rating or 0))
    current_threshold = 0
    next_threshold = None
    next_tier = None
    # thresholds are sorted high -> low, so reverse to walk upward.
    for threshold, tier in sorted(SOLVED_AC_TIER_THRESHOLDS, key=lambda item: item[0]):
        if rating >= threshold:
            current_threshold = threshold
        elif next_threshold is None:
            next_threshold = threshold
            next_tier = tier
            break
    if next_threshold is None:
        return {
            "percent": 100,
            "remaining": 0,
            "next_tier_name": "Master",
            "current_threshold": current_threshold,
            "next_threshold": current_threshold,
        }
    span = max(1, next_threshold - current_threshold)
    percent = round(((rating - current_threshold) / span) * 100)
    percent = max(0, min(100, percent))
    return {
        "percent": percent,
        "remaining": max(0, next_threshold - rating),
        "next_tier_name": tier_name(next_tier),
        "current_threshold": current_threshold,
        "next_threshold": next_threshold,
    }


def recalculate_user_rating(db: Session, target: User) -> dict:
    summary = user_rating_summary(db, target)
    target.ac_rating = summary["rating"]
    target.ac_tier = summary["tier"]
    target.ac_rating_problem_sum = summary["problem_rating"]
    target.ac_rating_solved_bonus = summary["solved_bonus"]
    target.solved_count = summary["solved_count"]
    return summary


def recalculate_all_user_ratings(db: Session) -> int:
    users = db.query(User).filter(User.is_deleted == False).order_by(User.id.asc()).all()  # noqa: E712
    for target in users:
        recalculate_user_rating(db, target)
    return len(users)


def tier_color_hex(group: str) -> str:
    return {
        "master": "#9563dc",
        "ruby": "#d91e63",
        "diamond": "#4f6fff",
        "platinum": "#2bb8a5",
        "gold": "#d18d16",
        "silver": "#7c8799",
        "bronze": "#8c4d16",
        "unrated": "#5f6980",
    }.get(group, "#5f6980")


def streak_day_key(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    kst = value.astimezone(APP_TIMEZONE) - timedelta(hours=6)
    return kst.date().isoformat()


def profile_asset_problem_ids(asset: ProfileAsset) -> set[int]:
    result = set()
    for raw in (asset.condition_problem_ids or "").replace("\n", ",").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            result.add(int(raw))
        except ValueError:
            continue
    return result


def profile_asset_earned(asset: ProfileAsset, solved_ids: set[int], *, solved_dates: dict[str, int] | None = None, longest_streak: int = 0, tag_ratings: dict[str, int] | None = None) -> bool:
    condition_type = asset.condition_type or "single"
    required = profile_asset_problem_ids(asset)
    if getattr(asset, "is_default", False) or condition_type == "default":
        return True
    if condition_type == "all":
        return bool(required) and required.issubset(solved_ids)
    if condition_type in {"single", "any"}:
        return bool(required & solved_ids)
    if condition_type == "period_solve":
        # condition_value: days,count  예) 7,5 => 최근 7일 동안 5문제 이상 해결
        try:
            days_raw, count_raw = (asset.condition_value or "0,0").split(",", 1)
            days = max(1, int(days_raw.strip()))
            need_count = max(1, int(count_raw.strip()))
        except Exception:
            return False
        solved_dates = solved_dates or {}
        today = (datetime.now(APP_TIMEZONE) - timedelta(hours=6)).date()
        total = 0
        for i in range(days):
            total += solved_dates.get((today - timedelta(days=i)).isoformat(), 0)
        return total >= need_count
    if condition_type == "streak":
        try:
            need_days = max(1, int(asset.condition_value or "0"))
        except Exception:
            return False
        return longest_streak >= need_days
    if condition_type == "tag_rating":
        # condition_value: count,rating  예) 3,800 => 태그 레이팅 800 이상이 3개 이상
        try:
            count_raw, rating_raw = (asset.condition_value or "0,0").split(",", 1)
            need_count = max(1, int(count_raw.strip()))
            need_rating = max(1, int(rating_raw.strip()))
        except Exception:
            return False
        tag_ratings = tag_ratings or {}
        return sum(1 for rating in tag_ratings.values() if rating >= need_rating) >= need_count
    return False


def profile_asset_condition_text(asset: ProfileAsset) -> str:
    condition_type = asset.condition_type or "single"
    ids = sorted(profile_asset_problem_ids(asset))
    joined = ", ".join(map(str, ids))
    if getattr(asset, "is_default", False) or condition_type == "default":
        return "기본 지급"
    if condition_type == "all":
        return f"문제 {joined} 모두 해결" if ids else "조건 미설정"
    if condition_type == "any":
        return f"문제 {joined} 중 하나 이상 해결" if ids else "조건 미설정"
    if condition_type == "period_solve":
        return f"최근 {asset.condition_value.replace(',', '일 동안 ')}문제 이상 해결" if asset.condition_value else "기간 해결 조건 미설정"
    if condition_type == "streak":
        return f"스트릭 {asset.condition_value}일 이상" if asset.condition_value else "스트릭 조건 미설정"
    if condition_type == "tag_rating":
        return f"태그 레이팅 조건 {asset.condition_value}" if asset.condition_value else "태그 레이팅 조건 미설정"
    return f"문제 {joined} 해결" if ids else "조건 미설정"


def profile_calendar(ac_dates, today):
    first_sunday = today - timedelta(weeks=52, days=(today.weekday() + 1) % 7)
    days, months = [], []
    longest = run = 0
    for offset in range(370, -1, -1):
        day = today - timedelta(days=offset)
        count = ac_dates.get(day.isoformat(), 0)
        run = run + 1 if count else 0
        longest = max(longest, run)
        if day < first_sunday:
            continue
        if day.day == 1:
            months.append({"column": len(days) // 7 + 1, "month": day.month})
        level = sum(count >= threshold for threshold in (1, 3, 5, 9))
        days.append({"date": day.isoformat(), "count": count, "level": level})
    return days, months, longest


def build_user_profile_context(db: Session, request: Request, viewer: User | None, target: User, **extra) -> dict:
    # Count visible attempts in the language breakdown. Only ordinary problems
    # contribute to rating, solved lists, streaks and tag progress.
    visible = db.query(Submission) if viewer and viewer.id == target.id else visible_submissions_query(db, viewer)
    visible = visible.filter(Submission.user_id == target.id)
    attempts = visible.join(Problem, Submission.problem_id == Problem.id).filter(Problem.is_contest_only.is_(False))
    if not viewer or (viewer.id != target.id and not viewer.is_admin):
        attempts = attempts.filter(Problem.is_public.is_(True))
    submissions = attempts.with_entities(Submission.problem_id, Submission.result, Submission.created_at).all()
    solved_ids = sorted({s.problem_id for s in submissions if s.result == "AC"})
    solved_set = set(solved_ids)
    tried_ids = sorted({s.problem_id for s in submissions})
    tried_only_ids = sorted(set(tried_ids) - solved_set)
    wrong_count = sum(1 for s in submissions if s.result not in {"AC", "JUDGING", "WAITING"})
    ac_count = sum(1 for s in submissions if s.result == "AC")
    result_rows = list(Counter(s.result for s in submissions).items())
    solved_problems = db.query(Problem).filter(Problem.id.in_(solved_ids)).order_by(Problem.tier.desc(), Problem.id.asc()).all() if solved_ids else []
    tried_only_problems = db.query(Problem).filter(Problem.id.in_(tried_only_ids)).order_by(Problem.id.asc()).all() if tried_only_ids else []
    rating_summary = user_rating_summary(db, target)

    # The summary and detail views must describe the same solved problems, even after a contest.
    tier_counts = Counter(int(problem.tier or 0) for problem in solved_problems)
    group_counts = Counter(tier_group(problem.tier) for problem in solved_problems)
    tier_order = ["Ruby", "Diamond", "Platinum", "Gold", "Silver", "Bronze", "Unrated"]
    if group_counts["master"]:
        tier_order.insert(0, "Master")
    difficulty_rows = []
    total_solved = max(1, len(solved_ids))
    donut_parts = []
    start_deg = 0.0
    for name in tier_order:
        count = group_counts[name.lower()]
        percent = round(count * 100 / total_solved, 1) if solved_ids else 0
        group = name.lower()
        color = tier_color_hex(group)
        difficulty_rows.append({"name": name, "count": count, "percent": percent, "group": group, "color": color})
        if count > 0 and solved_ids:
            end_deg = start_deg + (count / total_solved) * 360
            donut_parts.append(f"{color} {start_deg:.2f}deg {end_deg:.2f}deg")
            start_deg = end_deg
    difficulty_donut_style = "conic-gradient(" + ", ".join(donut_parts) + ")" if donut_parts else "conic-gradient(rgba(255,255,255,.08) 0 360deg)"

    solved_problem_by_id = {p.id: p for p in solved_problems}
    tag_counts = []
    for tag in active_algorithm_tags(db):
        count = 0
        tier_values = []
        for problem in solved_problem_by_id.values():
            if tag.key in problem_tag_keys(problem):
                count += 1
                # 태그 레이팅은 해결한 문제의 티어 값을 그대로 누적한다.
                tier_values.append(max(0, min(30, int(problem.tier or 0))))
        if count:
            tag_rating = sum(sorted(tier_values, reverse=True)[:100]) + rating_solved_count_bonus(count)
            tag_counts.append({"tag": tag, "count": count, "percent": round(count * 100 / total_solved, 1), "rating": tag_rating, "tier": tier_from_rating(tag_rating)})
    tag_counts.sort(key=lambda row: (-row["rating"], -row["count"], row["tag"].name))

    # Fixed radar axes: 12 o'clock math, then clockwise.
    radar_axes = [
        ("math", "수학"), ("implementation", "구현"), ("greedy", "그리디"),
        ("string", "문자열"), ("data_structures", "자료 구조"), ("graphs", "그래프"),
        ("dp", "DP"), ("geometry", "기하학"),
    ]
    tag_rating_by_key = {row["tag"].key: row["rating"] for row in tag_counts}
    max_tag_rating = max((tag_rating_by_key.get(key, 0) for key, _ in radar_axes), default=0)
    radar_points = []
    radar_labels = []
    import math
    for index, (key, label) in enumerate(radar_axes):
        angle = -math.pi / 2 + (2 * math.pi * index / len(radar_axes))
        dx, dy = math.cos(angle), math.sin(angle)
        rating = tag_rating_by_key.get(key, 0)
        radius = 110 * max(0.12, rating / max_tag_rating) if rating else 0
        x, y = round(180 + dx * radius, 1), round(140 + dy * radius, 1)
        radar_points.append(f"{x},{y}")
        radar_labels.append({
            "label": label, "rating": rating, "x": x, "y": y,
            "lx": round(180 + dx * 145, 1), "ly": round(140 + dy * 128, 1),
        })
    tag_radar_points = " ".join(radar_points)

    difficulty_detail_rows = []
    for value in range(0, 32):
        count = tier_counts.get(value, 0)
        difficulty_detail_rows.append({
            "name": tier_name(value),
            "group": tier_group(value),
            "count": count,
            "percent": "-" if not solved_ids else f"{round(count * 100 / total_solved, 1)}%",
        })

    solved_problem_tag_map = problem_tag_display_map(db, solved_problems) if solved_problems else {}

    rating_tiles = []
    for problem in sorted(solved_problems, key=lambda item: int(item.tier or 0), reverse=True)[:100]:
        rating_tiles.append({
            "short": tier_short(problem.tier),
            "group": tier_group(problem.tier),
        })

    # Keep reward calculations on the existing 371-day window. Align the visible calendar to Sunday.
    ac_dates = {}
    for submission in submissions:
        if submission.result == "AC" and submission.created_at:
            key = streak_day_key(submission.created_at)
            ac_dates[key] = ac_dates.get(key, 0) + 1
    today_key_dt = (datetime.now(APP_TIMEZONE) - timedelta(hours=6)).date()
    current_streak = current_solve_streak(ac_dates, today_key_dt)
    streak_days, streak_months, longest_streak = profile_calendar(ac_dates, today_key_dt)

    language_order = ["python", "cpp", "java", "c"]
    language_counts = visible.with_entities(Submission.language, Submission.result, func.count(Submission.id)).group_by(
        Submission.language, Submission.result).all()
    raw_language_rows = {}
    for language, result, count in language_counts:
        raw_language_rows.setdefault(language or "unknown", []).append((result, count))
    language_result_rows = {}
    for language in language_order:
        rows = raw_language_rows.pop(language, [])
        if rows:
            language_result_rows[language_label(language)] = rows
    for language, rows in raw_language_rows.items():
        if rows:
            language_result_rows[language_label(language)] = rows

    assets = db.query(ProfileAsset).filter(ProfileAsset.is_active == True).order_by(ProfileAsset.id.desc()).all()  # noqa: E712
    badge_preview_items = []
    background_preview_items = []
    earned_badges = []
    earned_backgrounds = []
    selected_badge = None
    selected_background = None
    for asset in assets:
        earned_bool = profile_asset_earned(asset, solved_set, solved_dates=ac_dates, longest_streak=longest_streak, tag_ratings=tag_rating_by_key)
        item = {
            "id": asset.id,
            "icon": asset.icon_text or "★",
            "image": asset.image_url,
            "title": asset.title,
            "description": profile_asset_condition_text(asset),
            "earned": "획득" if earned_bool else "미획득",
            "earned_bool": earned_bool,
        }
        if asset.asset_type == "background":
            background_preview_items.append(item)
            if earned_bool:
                earned_backgrounds.append(item)
            if asset.id == getattr(target, "selected_profile_background_id", 0) and earned_bool:
                selected_background = item
        else:
            badge_preview_items.append(item)
            if earned_bool:
                earned_badges.append(item)
            if asset.id == getattr(target, "selected_profile_badge_id", 0) and earned_bool:
                selected_badge = item
    if not badge_preview_items:
        badge_preview_items = [
            {"icon": "★", "title": "첫걸음", "description": "첫 문제를 해결했습니다", "earned": "-", "earned_bool": False},
            {"icon": "AC", "title": "정답의 시작", "description": "맞았습니다!!를 달성했습니다", "earned": "-", "earned_bool": False},
        ]
    if not background_preview_items:
        background_preview_items = []

    solved_stats = profile_solve_stats(db, solved_ids) if solved_ids else {}

    context = {
        "request": request,
        "user": viewer,
        "target": target,
        "solved_ids": solved_ids,
        "tried_ids": tried_ids,
        "tried_only_ids": tried_only_ids,
        "wrong_count": wrong_count,
        "ac_count": ac_count,
        "result_rows": result_rows,
        "rating_summary": rating_summary,
        "rating_progress": rating_progress_summary(rating_summary["rating"]),
        "accuracy_percent": round((ac_count * 100 / max(1, len(submissions))), 1) if submissions else 0,
        "solved_problems": solved_problems,
        "tried_only_problems": tried_only_problems,
        "difficulty_rows": difficulty_rows,
        "difficulty_donut_style": difficulty_donut_style,
        "tag_rows": tag_counts,
        "tag_radar_points": tag_radar_points,
        "radar_labels": radar_labels,
        "difficulty_detail_rows": difficulty_detail_rows,
        "solved_problem_tag_map": solved_problem_tag_map,
        "rating_problem_tiles": rating_tiles,
        "language_result_rows": language_result_rows,
        "badge_preview_items": badge_preview_items,
        "background_preview_items": background_preview_items,
        "earned_badges": earned_badges,
        "earned_backgrounds": earned_backgrounds,
        "selected_badge": selected_badge,
        "selected_background": selected_background,
        "streak_days": streak_days,
        "current_streak": current_streak,
        "longest_streak": longest_streak,
        "streak_months": streak_months,
        "solved_stats": solved_stats,
    }
    context.update(extra)
    return context


def current_solve_streak(dates, today):
    check_day = today
    while check_day.isoformat() in dates:
        check_day -= timedelta(days=1)
    return (today - check_day).days


def regular_submissions(query):
    """Use the public problem list's scope for both catalog and profile aggregates."""
    return query.join(Problem, Submission.problem_id == Problem.id).filter(
        Problem.is_public.is_(True), Problem.is_contest_only.is_(False),
        Submission.contest_id.is_(None), Submission.practice_id.is_(None),
        Submission.judge_status == "DONE", Submission.result.in_(("AC", "WA", "TLE", "MLE", "RE", "CE")),
    )


def profile_solve_stats(db: Session, problem_ids):
    """Count each solver's attempts through their first accepted regular submission."""
    attempts = regular_submissions(db.query(
        Submission.problem_id, Submission.user_id, Submission.result,
        func.row_number().over(partition_by=(Submission.problem_id, Submission.user_id),
                               order_by=Submission.id).label("attempt"),
    )).filter(Submission.problem_id.in_(problem_ids), Submission.user_id.is_not(None)).subquery()
    first_ac = db.query(
        attempts.c.problem_id, func.min(attempts.c.attempt).label("tries")
    ).filter(attempts.c.result == "AC").group_by(attempts.c.problem_id, attempts.c.user_id).subquery()
    rows = db.query(first_ac.c.problem_id, func.count(), func.avg(first_ac.c.tries)).group_by(first_ac.c.problem_id)
    return {pid: {"solvers": count, "average": f"{avg:.2f}"} for pid, count, avg in rows}


def catalog_stats(db: Session) -> dict[int, dict]:
    accepted = Submission.result == "AC"
    rows = regular_submissions(db.query(
        Submission.problem_id,
        func.count(func.distinct(case((accepted, Submission.user_id)))),
        func.count(Submission.id),
        func.sum(case((accepted, 1), else_=0)),
    )).group_by(Submission.problem_id)
    return {
        pid: {"solvers": solvers, "total": total, "rate": f"{ac / total:.1%}"}
        for pid, solvers, total, ac in rows
    }
