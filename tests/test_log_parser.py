from tools.log_parser import extract_errors, redact

def test_error_extraction_and_redaction():
    lines = extract_errors("ok\nERROR token=ghp_abcdefghijklmnopqrstuvwxyz1234567890\nDone")
    assert len(lines) == 1
    assert "[REDACTED]" in lines[0]

def test_redacts_api_key_assignment():
    assert "secret-value" not in redact("api_key=secret-value")
