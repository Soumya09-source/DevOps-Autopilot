from agents.approval_agent import apply_after_approval

def test_unvalidated_candidate_cannot_be_applied():
    result = apply_after_approval({"status":"unresolved", "validation":{"passed":False}, "changes":[{}], "diff":"patch"})
    assert not result["applied"]

def test_validated_empty_patch_cannot_be_applied():
    result = apply_after_approval({"status":"validated", "validation":{"passed":True}, "changes":[], "diff":""})
    assert not result["applied"]
