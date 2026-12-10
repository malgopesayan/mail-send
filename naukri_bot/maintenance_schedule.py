import re


def supports_preflight(version):
    return bool(isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+", version)
                and tuple(map(int, version.split("."))) >= (1, 2, 0))


def due_tasks(now, settings, attempted, has_resume):
    """At most one resume attempt per day and one preference attempt per morning/evening slot."""
    if settings.get("dry_run") or now.hour < 9:
        return {}
    day = now.date().isoformat()
    tasks = {}
    if settings.get("refresh_resume_daily") and has_resume and attempted.get("resume") != day:
        tasks["resume"] = day
    slot = day + ("-pm" if now.hour >= 18 else "-am")
    if settings.get("resave_preferences_twice_daily") and attempted.get("preferences") != slot:
        tasks["preferences"] = slot
    return tasks
