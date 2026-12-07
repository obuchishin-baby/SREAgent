"""Independent review metrics; model status is never inferred from publication."""

import hashlib
import json


def candidate_digest(candidate):
    return hashlib.sha256(json.dumps(candidate, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode()).hexdigest()


def score_review(answer, row):
    raw = row.get('raw_candidate') or {}
    events = row.get('events', [])
    hypotheses = [c for e in events if e.get('kind') == 'hypothesis' for c in e.get('hypotheses', [])]
    reviews = [e for e in events if e.get('kind') == 'evidence_review']
    skipped = [e.get('stop_reason') for e in events if e.get('kind') == 'review_skipped']
    complete = row.get('status') == 'completed'
    abstained = complete and raw.get('status') == 'insufficient_evidence'
    audit = answer.get('gap_audits', {}).get(candidate_digest(raw))
    explanation = audit.get('correct') if abstained and isinstance(audit, dict) and audit.get('reason') else None
    return {'initial_raw_status': hypotheses[0].get('status') if hypotheses else None,
            'reviewed_raw_status': raw.get('status') if reviews else None,
            'review_attempted': any(e.get('purpose') == 'initial' for e in reviews),
            'review_skipped_reason': skipped[-1] if skipped else None,
            'model_abstained': abstained,
            'publisher_blocked': complete and raw.get('status') == 'supported'
                                 and (row.get('report') or {}).get('status') == 'insufficient_evidence',
            'gap_explanation_correct': explanation,
            'review_recording': 'recorded' if reviews or skipped else 'not_recorded'}
