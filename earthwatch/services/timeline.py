from datetime import datetime, timezone


def temporal_selection(scenes, operation, timestamp=None, end=None):
    ordered = sorted(scenes, key=lambda scene: datetime.fromisoformat(scene["acquired_at"]))
    if operation == "all":
        return ordered
    if operation in {"first", "latest"}:
        return ordered[:1] if operation == "first" else ordered[-1:]
    if timestamp is None or timestamp.tzinfo is None:
        raise ValueError("This temporal operation requires a timezone-aware timestamp")
    timestamp = timestamp.astimezone(timezone.utc)
    timed = [(datetime.fromisoformat(scene["acquired_at"]), scene) for scene in ordered]
    if operation == "nearest":
        return [min(timed, key=lambda item: abs((item[0] - timestamp).total_seconds()))[1]] if timed else []
    if operation == "before":
        return [scene for time, scene in timed if time < timestamp]
    if operation == "after":
        return [scene for time, scene in timed if time > timestamp]
    if operation == "between":
        if end is None or end.tzinfo is None or end < timestamp:
            raise ValueError("between requires a timezone-aware end at or after timestamp")
        return [scene for time, scene in timed if timestamp <= time <= end]
    if operation == "pair":
        before = [scene for time, scene in timed if time < timestamp]
        after = [scene for time, scene in timed if time >= timestamp]
        return before[-1:] + after[:1]
    raise ValueError("Unsupported temporal operation")