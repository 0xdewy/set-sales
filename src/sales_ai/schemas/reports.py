from pydantic import BaseModel


class RepEodMetrics(BaseModel):
    meetings_scheduled: int
    meetings_completed: int
    meetings_canceled: int
    call_cards: int
    sends_approved: int
    approvals_pending: int


class CeoBriefInputs(BaseModel):
    report_date: str
    rep_eods: list[dict]
    close_activity_report: dict
    stale_approvals: list[dict]
    cold_deals_by_bucket: dict[str, int]
    weekly_feedback_tags: dict[str, int]
