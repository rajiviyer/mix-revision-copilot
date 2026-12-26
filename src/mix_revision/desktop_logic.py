"""UI-independent validation for the first desktop workflow."""

from decimal import Decimal, InvalidOperation

from .tools import seconds_to_frame


def resolved_edit(project, stem_id, start_seconds, end_seconds, gain_text):
    stems = project["stems"]
    stem = next((item for item in stems if item["id"] == stem_id), None)
    if stem is None:
        raise ValueError("Select a stem in the open project.")
    start = seconds_to_frame(start_seconds, stem["sample_rate"])
    end = seconds_to_frame(end_seconds, stem["sample_rate"])
    try:
        if not isinstance(gain_text, str) or len(gain_text) > 100:
            raise ValueError("Enter a gain between -24 and 24 dB.")
        gain = Decimal(gain_text)
        if not gain.is_finite() or not -24 <= gain <= 24:
            raise ValueError("Enter a gain between -24 and 24 dB.")
    except InvalidOperation as exc:
        raise ValueError("Enter a gain between -24 and 24 dB.") from exc
    ramp = max(1, (stem["sample_rate"] * 5 + 500) // 1000)
    if not 0 <= start < end <= stem["frame_count"] or end - start < 2 * ramp + 1:
        raise ValueError("Choose a range within the project long enough for both 5 ms fades.")
    for region in project["protected_regions"]:
        if region["stem_id"] in (None, stem_id) and start < region["end_frame"] and region["start_frame"] < end:
            raise ValueError("This edit overlaps a protected region. Choose an unprotected range.")
    return {"project_id": project["project_id"], "project_revision": project["revision_id"],
            "stem_id": stem_id, "start_frame": start, "end_frame": end,
            "gain_db": float(gain)}
