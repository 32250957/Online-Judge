SUPPORTED_LANGUAGES = {
    "python": {"label": "Python 3"},
    "c": {"label": "C"},
    "cpp": {"label": "C++17"},
    "java": {"label": "Java 17"},
}
LANGUAGE_ALIASES = {"py": "python", "python3": "python", "c++": "cpp", "cpp17": "cpp", "cxx": "cpp", "java17": "java"}


def normalize_language(language: str) -> str:
    value = (language or "").strip().lower()
    return LANGUAGE_ALIASES.get(value, value)


def language_label(language: str) -> str:
    language = normalize_language(language)
    return SUPPORTED_LANGUAGES.get(language, {}).get("label", language)


def effective_time_limit_for_language(base_time_limit, language: str, python_time_limit=None, c_time_limit=None, cpp_time_limit=None, java_time_limit=None) -> int:
    """문제 기본 시간 제한과 언어별 보정/개별 제한을 합쳐 실제 채점 제한을 계산한다."""
    base = max(1, int(base_time_limit or 1))
    lang = normalize_language(language)
    overrides = {
        "python": python_time_limit,
        "c": c_time_limit,
        "cpp": cpp_time_limit,
        "java": java_time_limit,
    }
    override = overrides.get(lang)
    try:
        if override is not None and str(override).strip() != "":
            return max(1, int(override))
    except (TypeError, ValueError):
        pass
    if lang == "java":
        return base * 2 + 1
    if lang == "python":
        return base * 3 + 2
    return base
