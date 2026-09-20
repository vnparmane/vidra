import re
from datetime import datetime, timezone


def parse_query(query):
    text = query.lower().strip()
    filters = {}
    if not text:
        return filters
    if re.search(r"\b(near|within|km|forest|forests|protected|before|between|after|latest|first|not|or|except)\b", text):
        raise ValueError("Unsupported constraint. Use type, persistent/confirmed, and 'since YYYY'; use the site filter for location.")
    if re.search(r"\b(construction|built.?up|urban)\b", text):
        filters["event_type"] = "built_up_signal"
    if re.search(r"\b(vegetation|deforestation)\b", text):
        if "event_type" in filters:
            raise ValueError("Search one change type at a time")
        filters["event_type"] = "vegetation_loss"
    if re.search(r"\b(persistent|confirmed)\b", text):
        filters["status"] = "confirmed"
    since = re.search(r"\bsince\s+(\d{4})\b", text)
    if since:
        year = int(since.group(1))
        if year < 1970 or year > datetime.now(timezone.utc).year:
            raise ValueError("Year must be between 1970 and the current year")
        filters["since"] = f"{year:04d}-01-01T00:00:00+00:00"
        text = text[:since.start()] + text[since.end():]
    allowed = {"show", "find", "all", "me", "events", "event", "changes", "change", "areas", "with", "of", "and", "persistent", "confirmed", "construction", "urban", "built", "up", "vegetation", "loss", "deforestation", "signal"}
    unknown = set(re.findall(r"[\w]+", text.replace("_", " "))) - allowed
    if unknown or not filters:
        raise ValueError("Try 'persistent construction since 2025', 'vegetation loss', or 'confirmed events'. Unknown constraints are not ignored.")
    return filters