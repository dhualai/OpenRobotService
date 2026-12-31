"""工单元数据的字段归属。只处理已知的服务端字段，其余扩展字段按顶层键更新。"""

# 这些键有专有写入入口，普通编辑不能从历史快照恢复已清除的值。
_MANAGED_KEYS = {
    "dispatch_return_owner", "dispatch_waiting_start",
    "dispatch_version", "dispatch_start_version", "dispatch_retry_at", "prev_assignee", "preferred_assignee",
    "preferred_assignee_remark", "dispatch_hint", "assign_mode", "ticket_kind",
    "ai_participation_mode", "diagnosis", "diag_summary", "session_id", "ticket_ai_id",
    "usp_version", "usp_version_pending", "draft_assigned_to", "quick_intake",
    "solution_indexed", "solution_index_status", "archive_sink_status",
    "requirement_docs", "requirement_doc_url", "requirement_supplements",
    "waiting_external_reason", "waiting_predecessor_reason", "waiting_step_at",
    "pause_reason", "pause_reason_at", "reject_reason", "reject_reason_at",
    "unsolvable_reason", "unsolvable_reason_at",
}
_RESOLUTION_KEYS = {
    "resolution_summary", "resolution_summary_at", "resolution_draft", "resolution_gen_state",
    "resolution_requested_at", "resolution_request_id", "resolution_empty_at", "resolution_status",
    "resolution_claimed", "resolution_claim_token", "resolution_claim_until",
}
_REVIEW_KEYS = {"review_feedbacks", "review_settled", "review_need_supplement", "review_phase", "review_avg_score"}


def editable_metadata(patch):
    return {key: value for key, value in (patch or {}).items()
            if key not in _MANAGED_KEYS and key not in _RESOLUTION_KEYS and key not in _REVIEW_KEYS
            and not key.startswith(("ai_summary", "ai_proactive_"))}


def invalidate_resolution(meta):
    """仅移除自动生成的草稿和请求；无状态的历史人工解决方式也要保留。"""
    if meta.get("resolution_gen_state") in ("pending", "done", "empty", "failed"):
        for key in _RESOLUTION_KEYS:
            meta.pop(key, None)


def final_resolution(meta):
    if meta.get("resolution_gen_state") not in (None, "confirmed"):
        return ""
    text = meta.get("resolution_summary")
    return text if isinstance(text, str) else ""
